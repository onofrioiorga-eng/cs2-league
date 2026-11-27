"""Edge-case fixture: a mutated copy of the stage-2 fixtures that reaches the branches the live data
does not (open/closed/live/refund markets, invited/unavailable managers, unrated and historic-tier rows,
ambiguous and mismatching quotes).  Usage: stage2_edge.py FX EDGE_DIR  (prints the clocks to use)"""
import json, shutil, sqlite3, sys
from pathlib import Path
fx, edge = Path(sys.argv[1]), Path(sys.argv[2])
if edge.exists(): shutil.rmtree(edge)
shutil.copytree(fx, edge)
db = sqlite3.connect(edge / 'league.db')
seen = db.execute('SELECT max(seen) FROM cs_sg26_schedule').fetchone()[0]
up = db.execute("""SELECT f.stage,f.slot,s.id,f.start FROM cs_sg26_schedule f JOIN cs_sg26_series s ON s.id=f.market_id
                   WHERE f.status='upcoming' AND s.locked=0 ORDER BY f.start,f.slot""").fetchall()
assert len(up) >= 5, up
db.execute('UPDATE cs_sg26_series SET locked=1 WHERE id=?', (up[0][2],))                         # closed
db.execute("UPDATE cs_sg26_schedule SET status='live' WHERE stage=? AND slot=?", up[1][:2])        # live
db.execute("UPDATE cs_sg26_series SET result='refund' WHERE id=?", (up[2][2],))                    # refund (result)
db.execute("UPDATE cs_sg26_schedule SET status='cancelled' WHERE stage=? AND slot=?", up[3][:2])   # refund (status)
db.execute('UPDATE cs_sg26_schedule SET seen=? WHERE status=?', (seen, 'upcoming'))               # the rest: open
gid = db.execute('SELECT gid FROM cs_match_locks LIMIT 1').fetchone()[0]
db.execute("INSERT INTO cs_matches(id,gid,status,created,updated,state) VALUES(999001,?,'invite',0,0,'{}')", (gid,))
db.execute("INSERT INTO cs_matches(id,gid,status,created,updated,state) VALUES(999002,?,'finished',0,0,'{}')", (gid,))
db.executemany('INSERT INTO cs_match_locks VALUES(?,?,?)', [(gid, 'edge-invited', 999001), (gid, 'edge-finished', 999002), (gid, 'edge-gone', 999999)])
# historic tier and a trainee in a tournament with cached stats
cache = sqlite3.connect(edge / 'standings-v1.db')
mids = {m for m, in cache.execute('SELECT mid FROM cs_tourney_player_stats')}
tid = None
for t, raw in db.execute("SELECT id,state FROM cs_tourneys WHERE status IN ('running','finished') ORDER BY id DESC"):
    st = json.loads(raw or '{}')
    hit = [m for r in st.get('rounds', []) for m in r['matches'] if m.get('mid') in mids]
    if hit:
        tid, match = t, hit[0]; break
parts = json.loads(cache.execute('SELECT stats FROM cs_tourney_player_stats WHERE mid=?', (match['mid'],)).fetchone()[0])
team = st['teams'][match['a']]
team.setdefault('card_tiers', {})[parts[0]['pid']] = 'EDGE-S'
db.execute('UPDATE cs_tourneys SET state=? WHERE id=?', (json.dumps(st), tid))
parts[0]['rated_rounds'] -= 1          # unrated row (rating None)
parts[0]['damage'] = parts[0]['damage'] + 0.5   # float total
parts.append(dict(parts[-1], pid='trainee-edge'))
cache.execute('UPDATE cs_tourney_player_stats SET stats=? WHERE mid=?', (json.dumps(parts), match['mid']))
cache.commit(); db.commit()
q = json.loads((edge / 'sg26-quotes/latest.json').read_text())
now_open = seen + 10
q['seen'] = int(now_open - 30)
if len(q['markets']) >= 3:
    q['markets'].append(dict(q['markets'][0]))             # ambiguous: same market twice -> neither attaches
    q['markets'][1]['stage'] = 9                            # stage mismatch
(edge / 'sg26-quotes/latest.json').write_text(json.dumps(q))
late = up[-1][3] + 1
(edge / 'nows.txt').write_text(f'{now_open!r} {late}.0 {now_open + 200!r}')
print('edge', gid, tid, (edge / 'nows.txt').read_text())
