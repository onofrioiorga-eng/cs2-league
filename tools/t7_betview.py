"""Betting board (6190 GET betting/{gid}) of Rust vs Python, after every tick of tonight's real schedule on a copy.
Python sync ticks with scripted bettors as t6_driver; after each tick both views of every group are compared exactly
(json with types).  Usage: t7_betview.py STATE RUST_BIN [CLOCK0 CLOCK1]"""
import json, subprocess, sys
from t5_common import tourney_stores

def canon(v):
    return json.dumps(v, sort_keys=True, ensure_ascii=False)

if __name__ == '__main__':
    state, rust = sys.argv[1:3]
    sc = json.load(open(f'{state}/t6.json')) if len(sys.argv) <= 4 else {}
    league, ms, ts, bets = tourney_stores(state)
    ts.sync = True
    log = open(f'{state}/betview.log', 'a', buffering=1)
    with league.connect() as db:
        groups = [g for g, in db.execute('SELECT gid FROM league_groups ORDER BY gid')]
    seen = set(); stats = {'ticks': 0, 'views': 0, 'diff': 0, 'markets': 0, 'phases': {}}
    def keys(db):
        out = []
        for gid in groups:
            rich = [u for u, in db.execute("""SELECT w.uid FROM league_wallet w JOIN league_members m USING(gid,uid)
                WHERE w.gid=? AND m.active AND w.balance>500000 ORDER BY w.balance DESC, w.uid LIMIT 2""", (gid,))]
            quiet = [u for u, in db.execute("""SELECT uid FROM league_members WHERE gid=? AND active AND uid NOT IN
                (SELECT uid FROM cs_bets WHERE gid=?) ORDER BY uid LIMIT 1""", (gid, gid))]
            out += [gid] + [f'{gid}:{u}' for u in rich + quiet + ['999999999']]
        return out
    clock = float(sys.argv[3]) if len(sys.argv) > 4 else sc['clock0'] + 9 * 3600   # default: from 17:50 of the t6 window
    if len(sys.argv) > 4: sc['clock1'] = float(sys.argv[4])
    while clock <= sc['clock1']:
        with league.connect() as db:
            rows = db.execute("SELECT id,gid,state FROM cs_tourneys WHERE status='running' ORDER BY id").fetchall()
        for tid, gid, raw in rows:
            st = json.loads(raw)
            for m in bets.markets(st):
                key = (tid, m['market'])
                if key in seen:
                    continue
                seen.add(key)
                with league.connect() as db:
                    uids = [u for u, in db.execute("""SELECT w.uid FROM league_wallet w JOIN league_members m USING(gid,uid)
                        WHERE w.gid=? AND m.active AND w.balance>500000 ORDER BY w.balance DESC, w.uid LIMIT 2""", (gid,))]
                for k, uid in enumerate(uids):
                    body = {'tid': tid, 'market': m['market'], 'pick': m['picks'][k % len(m['picks'])],
                            'stake': 10_000 * (k + 1), 'request_id': f'req-{tid:012d}-{m["market"]}-{k}'}
                    try:
                        with league.connect() as db:
                            db.execute('BEGIN IMMEDIATE'); bets.web_place(db, gid, uid, body)
                    except ValueError as exc:
                        stats['refused'] = stats.get('refused', 0) + 1
                    else:
                        stats['placed'] = stats.get('placed', 0) + 1
        ts.tick(clock)
        with league.connect() as db:
            db.execute('BEGIN')
            ks = keys(db)
            py = {}
            for k in ks:
                gid, _, uid = k.partition(':')
                py[k] = bets.web_view(db, gid, uid or None)
            db.execute('COMMIT')
            for tid, raw in db.execute("SELECT id,state FROM cs_tourneys WHERE status='running'"):
                st = json.loads(raw); p = (st.get('phase') or {}).get('type')
                stats['phases'][f"{st['kind']}/{p}"] = stats['phases'].get(f"{st['kind']}/{p}", 0) + 1
        rs = json.loads(subprocess.run([rust, 'betting-view', '--db', f'{state}/dream_team.db', *ks],
                                       capture_output=True, text=True, check=True).stdout)
        stats['ticks'] += 1
        for k in ks:
            stats['views'] += 1
            stats['markets'] += sum(len(e['markets']) for e in py[k]['events'])
            if canon(py[k]) != canon(rs[k]):
                stats['diff'] += 1
                if stats['diff'] <= 5:
                    log.write(f'DIFF {clock} {k}\npy {canon(py[k])[:3000]}\nrs {canon(rs[k])[:3000]}\n')
        if stats['ticks'] % 60 == 0:
            log.write(json.dumps(stats, ensure_ascii=False) + '\n')
        clock += 30
    log.write('FINAL ' + json.dumps(stats, ensure_ascii=False) + '\n')
    ts.stop()
