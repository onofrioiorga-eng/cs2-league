"""Exact table-by-table digest of a rehearsal copy plus its announcements.  Usage: t6_compare.py STATE"""
import hashlib, json, sqlite3, sys
state = sys.argv[1]
db = sqlite3.connect(f'file:{state}/dream_team.db?mode=ro', uri=True)
SKIP = {'league_core_outbox'}
out = {'tables': {}}
for name, sql in db.execute("SELECT name,sql FROM sqlite_master WHERE type='table' ORDER BY name"):
    if name in SKIP:
        continue
    h = hashlib.sha256(); n = 0
    order = 'rowid' if 'WITHOUT ROWID' not in (sql or '').upper() else '1'
    for row in db.execute(f'SELECT * FROM "{name}" ORDER BY {order}'):
        h.update(repr(row).encode()); n += 1
    out['tables'][name] = [n, h.hexdigest()[:16]]
notes = []
try:
    notes = [json.loads(l) for l in open(f'{state}/py-notes.jsonl')]
except OSError:
    pass
if db.execute("SELECT 1 FROM sqlite_master WHERE name='league_core_outbox'").fetchone():
    notes += [{'gid': g, 'text': t, 'short': s, 'card': c is not None} for g, t, s, c in
              db.execute('SELECT gid,text,short,card FROM league_core_outbox ORDER BY id')]
out['notes'] = [len(notes), hashlib.sha256(json.dumps(notes, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:16]]
out['integrity'] = db.execute('PRAGMA integrity_check').fetchone()[0]
print(json.dumps(out, ensure_ascii=False, indent=0))
