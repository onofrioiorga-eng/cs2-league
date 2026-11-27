"""Dress rehearsal of tonight's real schedule on a fresh copy: nothing is deleted; record the clock window and the
events in it.  Usage: t6_setup.py STATE CLOCK0 CLOCK1"""
import datetime, json, sqlite3, sys
state, c0, c1 = sys.argv[1], float(sys.argv[2]), float(sys.argv[3])
db = sqlite3.connect(f'{state}/dream_team.db')
f = lambda t: datetime.datetime.fromtimestamp(t, datetime.timezone(datetime.timedelta(hours=8))).strftime('%m-%d %H:%M')
ev = db.execute("SELECT id,gid,kind,start,status FROM cs_tourneys WHERE status IN ('signup','running') AND start<? ORDER BY start", (c1,)).fetchall()
kinds = {}
for _, _, k, s, _ in ev:
    kinds.setdefault(f'{k}@{f(s)}', 0); kinds[f'{k}@{f(s)}'] += 1
json.dump({'clock0': c0, 'clock1': c1, 'tids': [e[0] for e in ev], 'min_tid': min(e[0] for e in ev)}, open(f'{state}/t6.json', 'w'))
print(json.dumps({'events': len(ev), 'by_kind': kinds, 'entries': db.execute(
    f"SELECT count(*) FROM cs_tourney_entries WHERE tid IN ({','.join(str(e[0]) for e in ev)})").fetchone()[0]}, ensure_ascii=False))
