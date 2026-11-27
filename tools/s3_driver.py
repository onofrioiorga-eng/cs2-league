"""Stage 3 reconciliation driver: the stage-1 scenario, ticked by league-core's Rust loop.

Usage: s3_driver.py STATE MODE   MODE: rust | rust-reload | handover
Restarts (the container killed and started again) jump the virtual clock DOWNTIME seconds; the Rust loop
then shifts deadlines itself (`resume`).  Scripted managers act as in restart_driver.py.
"""
import json, subprocess, sys, uuid
from restart_common import stores, load_json, save_json
from astrbot_plugin_daily_player import maintenance

if __name__ == '__main__':
    state, mode = sys.argv[1], sys.argv[2]
    DOWNTIME, LIMIT = 90.0, 40000
    scenario = load_json(f'{state}/scenario.json', None)
    h = load_json(f'{state}/harness.json', None)
    league, ms = stores(state)
    log = open(f'{state}/driver.log', 'a', buffering=1)
    rust = subprocess.Popen(['/lc/league-core', 'loop', '--clock', 'stdin', '--db', f'{state}/dream_team.db', '--state', state,
                             '--plugin-root', '/plugins', '--worker', '/lc/league_worker.py', '--python', 'python',
                             '--sim-workers', '3', '--timeout', '120'] + (['--astrbot-grace', '3'] if mode == 'outage' else [])
                            + (['--runner', '/lc/coach-seven-serve', '--runner-equiv', '/lc/runner-equivalence.json'] if mode.startswith('serve') else []),
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=open(f'{state}/rust.log', 'a'), text=True, bufsize=1)
    def rust_cmd(line):
        rust.stdin.write(line + '\n'); rust.stdin.flush()
        reply = rust.stdout.readline().strip()
        if not reply.startswith('done'):
            raise SystemExit(f'league-core: {reply!r}')
        return reply
    if h is None:
        h = {'clock': scenario['t0'], 'active': 0, 'phase': {}, 'starts': 1, 'actions': [], 'owner': 'rust'}
    else:
        h['clock'] = max(h['clock'], maintenance.last_beat(state) or 0) + DOWNTIME
        h['starts'] += 1
        log.write(f'restart {h["starts"]}: rust resume -> {rust_cmd("resume " + repr(h["clock"]))}\n')
    manual = [m for m in scenario['matches'] if m['kind'] == 'friendly-manual']
    ids = [m['id'] for m in scenario['matches']]

    def phase_key(s):
        cur = s.get('current') or {}
        return f"{s['status']}|{s.get('map_index')}|{cur.get('round')}|{len(s.get('veto', []))}|{s.get('side_index')}"

    def act(m, team, payload):
        try:
            ms.action(m['gid'], m['uids'][team], dict(payload, id=m['id']), uuid.uuid4().hex, now=h['clock'])
            h['actions'].append([h['active'], m['id'], team, payload.get('action'), 'ok'])
        except ValueError as exc:
            h['actions'].append([h['active'], m['id'], team, payload.get('action'), str(exc)])

    def humans():
        with league.connect() as db:
            states = {mid: json.loads(raw) for mid, raw in db.execute(
                f"SELECT id,state FROM cs_matches WHERE id IN ({','.join(str(m['id']) for m in manual)})")}
        for m in manual:
            s = states[m['id']]
            if s['status'] in ('finished', 'cancelled'):
                continue
            key = phase_key(s); rec = h['phase'].setdefault(str(m['id']), {})
            if rec.get('key') != key:
                rec.update(key=key, since=h['active'], done=[])
            age = h['active'] - rec['since']
            def once(tag, team, payload, at):
                if age >= at and tag not in rec['done']:
                    rec['done'].append(tag); act(m, team, payload)
            if s['status'] == 'invite':
                once('accept', 1, {'action': 'accept'}, 20)
            elif s['status'] == 'veto':
                once('veto', (0, 1, 0, 1, 0, 1)[len(s['veto'])], {'action': 'veto', 'map': s['remaining'][-1]}, 20)
            elif s['status'] == 'side':
                once('side', 1 - s['maps'][s['side_index']]['picker'], {'action': 'side', 'side': 'T'}, 20)
            elif s['status'] == 'prep':
                once('cmd', 0, {'action': 'command', 'command': {'pace': 'fast', 'save': 'early'}}, 6)
                once('ready0', 0, {'action': 'ready'}, 9)
                once('ready1', 1, {'action': 'ready'}, 11)

    errors = 0
    outage = 0
    while h['active'] < LIMIT:
        if mode == 'outage' and h['active'] in (150, 450) and outage == 0 and not h.get(f"out{h['active']}"):
            h[f"out{h['active']}"] = True; outage = 60      # AstrBot down 60 s: no managers, no heartbeat
            log.write(f'active {h["active"]}: AstrBot outage 60 s\n')
        if outage:
            outage -= 1
            errors += int(rust_cmd('tick ' + repr(h['clock'])).split()[1])
            h['clock'] += 1; save_json(f'{state}/harness.json', h)
            continue
        if mode == 'outage':
            maintenance.astrbot_beat(state, h['clock'])
        humans()
        if mode == 'handover' and h['active'] % 100 == 0 and h['active']:
            h['owner'] = 'python' if h['owner'] == 'rust' else 'rust'
            log.write(f'active {h["active"]}: loop owner -> {h["owner"]}\n')
        if mode == 'rust-reload' and h['active'] % 120 == 0 and h['active']:
            rust_cmd('reload')
        if mode == 'both':
            # both loops at once on the same clock (the overlap window of a hand-over), really concurrent
            import threading
            th = threading.Thread(target=ms.tick, kwargs={'now': h['clock']}); th.start()
            errors += int(rust_cmd('tick ' + repr(h['clock'])).split()[1]); th.join()
        elif h.get('owner', 'rust') == 'python':
            ms.tick(now=h['clock'])
        else:
            errors += int(rust_cmd('tick ' + repr(h['clock'])).split()[1])
        h['clock'] += 1; h['active'] += 1
        save_json(f'{state}/harness.json', h)
        with league.connect() as db:
            left = db.execute(f"SELECT count(*) FROM cs_matches WHERE id IN ({','.join(map(str, ids))}) AND status NOT IN ('finished','cancelled')").fetchone()[0]
        if left == 0:
            break
    log.write(f'done active={h["active"]} left={left} tick_errors={errors} stats={rust_cmd("stats")} runner={rust_cmd("runner-stats")}\n')
    rust.stdin.close(); rust.wait(30); ms.close()
    open(f'{state}/DONE', 'w').write(str(h['active']))
