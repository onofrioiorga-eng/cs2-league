"""Build the stage-2 fixture set from the base copy (no live database access).  Usage: stage2_fixtures.py BASE_DB OUT_DIR
Keeps only the tables the read endpoints use; cs_matches rows are kept with empty state (only id/gid/status are read)."""
import sqlite3, sys
src, out = sys.argv[1], sys.argv[2]
TABLES = ['league_groups', 'league_members', 'cs_sessions', 'league_wallet', 'league_offers', 'league_wants',
          'cs_sg26_schedule', 'cs_sg26_series', 'cs_sg26_system_pool', 'cs_sg26_tickets', 'cs_sg26_requests',
          'cs_match_locks', 'cs_matches', 'cs_tourneys', 'cs_tourney_matches']
s = sqlite3.connect(f'file:{src}?mode=ro', uri=True)
d = sqlite3.connect(f'{out}/league.db'); d.execute('PRAGMA journal_mode=DELETE')
for t in TABLES:
    sql, = s.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (t,)).fetchone()
    d.execute(sql)
    cols = [r[1] for r in s.execute(f'PRAGMA table_info({t})')]
    sel = ','.join("'{}'" if (t == 'cs_matches' and c in ('state', 'summary')) else c for c in cols)
    rows = s.execute(f'SELECT {sel} FROM {t}').fetchall()
    d.executemany(f"INSERT INTO {t} VALUES({','.join('?'*len(cols))})", rows)
    print(t, len(rows))
for (sql,) in s.execute("SELECT sql FROM sqlite_master WHERE type='index' AND sql IS NOT NULL AND tbl_name IN (%s)" % ','.join('?'*len(TABLES)), TABLES):
    d.execute(sql)
d.commit(); print('integrity', d.execute('PRAGMA integrity_check').fetchone()[0])
