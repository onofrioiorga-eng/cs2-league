"""Stage 1 unit checks on a copy: drain switch, shift idempotence, first-start fallback.  Usage: stage1_unit.py STATE"""
import json, os, sys, uuid
from pathlib import Path
from restart_common import stores, load_json
from astrbot_plugin_daily_player import maintenance

if __name__ == '__main__':
    state = Path(sys.argv[1]); sc = load_json(state / 'scenario.json', None); T0 = sc['t0']
    league, ms = stores(state)
    gid = sc['matches'][0]['gid']; maker = sc['matches'][1]['uids'][0]
    def deadlines():
        with league.connect() as db:
            return {mid: json.loads(raw).get('deadline') for mid, raw in db.execute(
                "SELECT id,state FROM cs_matches WHERE status NOT IN ('finished','cancelled') ORDER BY id")}
    ok = True
    def check(name, cond, detail=''):
        global ok
        ok &= bool(cond); print(('PASS ' if cond else 'FAIL ') + name, detail)
    # 1. drain blocks creation, running matches still advance
    (state / maintenance.DRAIN_FILE).touch()
    try:
        ms.action(gid, maker, {'action': 'create', 'mode': 'training'}, uuid.uuid4().hex, now=T0); refused = None
    except ValueError as exc:
        refused = str(exc)
    check('drain refuses new match', refused == maintenance.DRAIN_MESSAGE, refused)
    before = deadlines(); ms.tick(now=T0 + 40)
    check('drain: running matches still advance', deadlines() != before)
    (state / maintenance.DRAIN_FILE).unlink()
    # 2. shift once, second call is a no-op; summary deadline moved too
    maintenance.beat(state, T0 + 40)
    d0 = deadlines()
    gap, n = ms.resume_after_downtime(now=T0 + 140)
    d1 = deadlines()
    check('shift by downtime', gap == 100 and n > 0 and all(d1[k] == d0[k] + 100 for k in d0 if d0[k] and d0[k] > T0 + 40), (gap, n))
    gap2, n2 = ms.resume_after_downtime(now=T0 + 141)
    check('second start without downtime does not shift again', n2 == 0 and deadlines() == d1, (gap2, n2))
    with league.connect() as db:
        bad = [mid for mid, st, su in db.execute("SELECT id,state,summary FROM cs_matches WHERE status NOT IN ('finished','cancelled')")
               if json.loads(st).get('deadline') != json.loads(su).get('deadline')]
    check('summary deadline (used by the playback query) shifted too', not bad, bad)
    # 3. expired deadlines are left alone
    maintenance.beat(state, T0 + 10_000)
    gap3, n3 = ms.resume_after_downtime(now=T0 + 10_100)
    check('deadlines already past at stop time are not shifted', n3 == 0, (gap3, n3))
    # 4. first start (no heartbeat): falls back to the last match update
    os.remove(state / maintenance.HEARTBEAT_FILE)
    with league.connect() as db:
        last = db.execute('SELECT max(updated) FROM cs_matches').fetchone()[0]
    import time
    gap4, _ = ms.resume_after_downtime(now=time.time())
    check('no heartbeat: gap from last cs_matches.updated', abs(gap4 - (time.time() - last)) < 5, round(gap4, 1))
    check('heartbeat written after resume', maintenance.last_beat(state) is not None)
    ms.close(); print('ALL PASS' if ok else 'SOME FAILED')
