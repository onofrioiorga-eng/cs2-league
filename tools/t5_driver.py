"""Advance the tournament scenario on a virtual clock (30 s per tick, as main.run_tourneys); scripted bettors
bet on every market when it opens.  May be SIGKILLed and started again (clock + DOWNTIME).
Usage: t5_driver.py STATE LOOP MODE   LOOP: python | rust   MODE: sync | async | outage (async + AstrBot down)"""
import json, subprocess, sys, time, uuid
from t5_common import tourney_stores, load_json, save_json
from astrbot_plugin_daily_player import maintenance

if __name__ == '__main__':
    state, loop, mode = sys.argv[1:4]
    DOWNTIME = 90.0
    sc = load_json(f'{state}/t5.json', None)
    h = load_json(f'{state}/t5h.json', None)
    league, ms, ts, bets = tourney_stores(state)
    ts.sync = mode == 'sync'
    log = open(f'{state}/driver.log', 'a', buffering=1)
    rust = None
    if loop == 'rust':
        rust = subprocess.Popen(['/lc/league-core', 'loop', '--clock', 'stdin', '--db', f'{state}/dream_team.db', '--state', state,
                                 '--plugin-root', '/plugins', '--worker', '/lc/league_worker.py', '--python', 'python', '--sim-workers', '1']
                                + (['--astrbot-grace', '3'] if mode == 'outage' else []),
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=open(f'{state}/rust.log', 'a'), text=True, bufsize=1)
    def rust_cmd(line):
        rust.stdin.write(line + '\n'); rust.stdin.flush()
        reply = rust.stdout.readline().strip()
        if not reply.startswith('done'):
            raise SystemExit(f'league-core: {reply!r}')
        return reply[5:]
    if h is None:
        h = {'clock': sc['start'] + 30, 'starts': 1, 'bet': [], 'n': 0}
    else:
        h['clock'] += DOWNTIME; h['starts'] += 1
        log.write(f'restart {h["starts"]} at clock {h["clock"]}\n')
    notes_file = open(f'{state}/py-notes.jsonl', 'a', buffering=1)

    def bettors():
        with league.connect() as db:
            row = db.execute("SELECT status,state FROM cs_tourneys WHERE id=?", (sc['tid'],)).fetchone()
        if row[0] != 'running':
            return row[0]
        st = json.loads(row[1])
        for m in bets.markets(st):
            if m['market'] in h['bet']:
                continue
            h['bet'].append(m['market'])
            for k, uid in enumerate(sc['bettors']):
                body = {'tid': sc['tid'], 'market': m['market'], 'pick': m['picks'][k % len(m['picks'])],
                        'stake': 10_000 * (k + 1) * (3 if m['market'] == 'CHAMP' else 1), 'request_id': uuid.uuid4().hex}
                try:
                    with league.connect() as db:
                        db.execute('BEGIN IMMEDIATE'); bets.web_place(db, sc['gid'], uid, body)
                except ValueError as exc:
                    log.write(f'bet refused {m["market"]} {uid}: {exc}\n')
        return 'running'

    while h['n'] < 4000:
        status = bettors()
        outage = mode == 'outage' and 40 <= h['n'] % 200 < 48          # AstrBot down 4 minutes every 100 minutes
        if loop == 'rust' and not outage:
            maintenance.astrbot_beat(state, h['clock'])
        if loop == 'python':
            for gid, note in ts.tick(h['clock']):
                notes_file.write(json.dumps({'gid': gid, 'text': str(note), 'short': getattr(note, 'short', None) or None,
                                             'card': bool(getattr(note, 'card', None))}, ensure_ascii=False) + '\n')
        else:
            rust_cmd(f"tourney {h['clock']!r}{' sync' if mode == 'sync' else ''}")
        h['clock'] += 30; h['n'] += 1
        save_json(f'{state}/t5h.json', h)
        if status == 'finished':
            break
        if mode != 'sync':
            time.sleep(0.3)        # background series compute in real time
    log.write(f'done n={h["n"]} status={status}\n')
    if rust:
        rust.stdin.close(); rust.wait(60)
    ts.stop()
    open(f'{state}/DONE', 'w').write(str(h['n']))
