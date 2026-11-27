"""Advance the scenario on a virtual clock; may be SIGKILLed at any point and started again.

Usage: restart_driver.py STATE_DIR MODE   (MODE: control | shift | noshift)
Scripted managers act on their own elapsed time ("active" seconds), which does not run while the
service is down.  On a restart the virtual wall clock jumps DOWNTIME seconds past the last heartbeat.
"""
import json, sys, time, uuid
from restart_common import stores, load_json, save_json
from astrbot_plugin_daily_player import maintenance
if __name__ == "__main__":

    state, mode = sys.argv[1], sys.argv[2]
    DOWNTIME = 90.0
    LIMIT = 40000          # virtual seconds
    scenario = load_json(f'{state}/scenario.json', None)
    h = load_json(f'{state}/harness.json', None)
    league, ms = stores(state)
    log = open(f'{state}/driver.log', 'a', buffering=1)
    if h is None:
        h = {'clock': scenario['t0'], 'active': 0, 'phase': {}, 'starts': 1, 'actions': []}
    else:
        last = max(h['clock'], maintenance.last_beat(state) or 0)
        h['clock'] = last + DOWNTIME
        h['starts'] += 1
        if mode == 'shift':
            gap, shifted = ms.resume_after_downtime(now=h['clock'])
            log.write(f'restart {h["starts"]}: shift gap={gap:.1f} shifted={shifted}\n')
        else:
            log.write(f'restart {h["starts"]}: no shift\n')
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
                turn = (0, 1, 0, 1, 0, 1)[len(s['veto'])]
                once('veto', turn, {'action': 'veto', 'map': s['remaining'][-1]}, 20)
            elif s['status'] == 'side':
                chooser = 1 - s['maps'][s['side_index']]['picker']
                once('side', chooser, {'action': 'side', 'side': 'T'}, 20)
            elif s['status'] == 'prep':
                once('cmd', 0, {'action': 'command', 'command': {'pace': 'fast', 'save': 'early'}}, 6)
                once('ready0', 0, {'action': 'ready'}, 9)
                once('ready1', 1, {'action': 'ready'}, 11)


    while h['active'] < LIMIT:
        humans()
        ms.tick(now=h['clock'])
        h['clock'] += 1; h['active'] += 1
        save_json(f'{state}/harness.json', h)
        with league.connect() as db:
            left = db.execute(f"SELECT count(*) FROM cs_matches WHERE id IN ({','.join(map(str, ids))}) AND status NOT IN ('finished','cancelled')").fetchone()[0]
        if left == 0:
            break
    log.write(f'done active={h["active"]} left={left}\n')
    ms.close()
    open(f'{state}/DONE', 'w').write(str(h['active']))
