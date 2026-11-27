"""Trimmed copy of the live league database for tests, without holding long locks on it.

Every chunk is its own short read transaction (rowid ranges); writers on the live database wait at most
one chunk.  cs_matches keeps every unfinished match plus the newest KEEP finished ones; cs_match_replays
only the rows of kept unfinished matches.  The copy is not a single point-in-time snapshot (tables are
read a few milliseconds apart), which is fine for tests.  Usage: snapshot_db.py SRC DST
"""
import sqlite3, sys, time

SRC, DST = sys.argv[1], sys.argv[2]
KEEP = 1500
CHUNK = 100   # 2026-11-26: a 400-row chunk held the live database 577 ms on a busy morning

src = sqlite3.connect(f'file:{SRC}?mode=ro', uri=True, timeout=5, isolation_level=None)
dst = sqlite3.connect(DST, isolation_level=None)
dst.execute('PRAGMA journal_mode=OFF'); dst.execute('PRAGMA synchronous=OFF')
objs = src.execute("SELECT type,name,tbl_name,sql FROM sqlite_master WHERE sql IS NOT NULL").fetchall()
tables = [(n, sql) for t, n, _, sql in objs if t == 'table' and not n.startswith('sqlite_')]
dst.execute('BEGIN')
for n, sql in tables:
    dst.execute(sql)
dst.execute('COMMIT')

max_id = src.execute('SELECT max(id) FROM cs_matches').fetchone()[0]
live = [r[0] for r in src.execute("SELECT id FROM cs_matches WHERE status NOT IN ('finished','cancelled')")]
filters = {
    'cs_matches': (f"(id > {max_id - KEEP} OR id IN ({','.join(map(str, live)) or 'NULL'}))"),
    'cs_match_replays': f"mid IN ({','.join(map(str, live)) or 'NULL'})",
}
t0 = time.time(); longest = 0.0
for n, sql in tables:
    cols = [r[1] for r in src.execute(f'PRAGMA table_info("{n}")')]
    marks = ','.join('?' * len(cols))
    where = filters.get(n, '1')
    without_rowid = 'WITHOUT ROWID' in sql.upper()
    copied = 0
    if without_rowid:
        t = time.time(); rows = src.execute(f'SELECT * FROM "{n}" WHERE {where}').fetchall(); longest = max(longest, time.time() - t)
        dst.execute('BEGIN'); dst.executemany(f'INSERT INTO "{n}" VALUES({marks})', rows); dst.execute('COMMIT'); copied = len(rows)
    else:
        last = -1 << 62
        while True:
            t = time.time()
            rows = src.execute(f'SELECT rowid,* FROM "{n}" WHERE rowid > ? AND {where} ORDER BY rowid LIMIT {CHUNK}', (last,)).fetchall()
            longest = max(longest, time.time() - t)
            if not rows:
                break
            last = rows[-1][0]
            dst.execute('BEGIN')
            dst.executemany(f'INSERT INTO "{n}"(rowid,{",".join(chr(34)+c+chr(34) for c in cols)}) VALUES(?,{marks})', rows)
            dst.execute('COMMIT'); copied += len(rows)
    print(f'{n}: {copied}', flush=True)
seq = src.execute('SELECT name,seq FROM sqlite_sequence').fetchall()
dst.execute('BEGIN'); dst.execute('DELETE FROM sqlite_sequence'); dst.executemany('INSERT INTO sqlite_sequence VALUES(?,?)', seq)
for t, n, _, sql in objs:
    if t in ('index', 'trigger', 'view'):
        dst.execute(sql)
dst.execute('COMMIT')
dst.execute('PRAGMA journal_mode=DELETE')
print('integrity:', dst.execute('PRAGMA integrity_check').fetchone()[0])
print(f'live matches kept: {live}; total {time.time()-t0:.1f}s; longest single read {longest*1000:.0f} ms')
