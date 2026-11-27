"""Reference outputs of the read endpoints from the production Python code at fixed clocks.
Runs in the AstrBot image with /plugins, /app/standalone (league-major), /app/reads (league-reads) and /fx (fixtures).
Usage: stage2_ref.py NOW... > ref.json"""
import json, sqlite3, sys
from contextlib import closing
from pathlib import Path
sys.path[:0] = ['/plugins', '/app']
from standalone import major_betting, service as major_service          # noqa: E402
from reads import tourney_players                                        # noqa: E402

FX = Path('/fx')
league = major_service.WalletAccounts.__new__(major_service.WalletAccounts)
league.state = FX; league.path = FX / 'league.db'; league.by_id = {}
# The Major book reads quotes from <state>/sg26-quotes/latest.json.
book = major_betting.MajorBook(major_service.Wallet(league))
tiers = json.loads((FX / 'tiers.json').read_text())
out = {}
db = sqlite3.connect(FX / 'league.db')
groups = [g for g, in db.execute('SELECT gid FROM league_groups ORDER BY gid')]
for now in map(float, sys.argv[1:]):
    major_betting.time.time = lambda now=now: now
    for gid in groups:
        uids = [u for u, in db.execute('SELECT DISTINCT uid FROM cs_sg26_tickets WHERE gid=? ORDER BY uid', (gid,))]
        uids += [u for u, in db.execute('''SELECT uid FROM league_members WHERE gid=? AND active AND uid NOT IN
            (SELECT uid FROM cs_sg26_tickets WHERE gid=?) ORDER BY uid LIMIT 3''', (gid, gid))]
        uids += ['999999999']  # no wallet row: balance falls back to INITIAL
        for uid in [None] + uids:
            with league.connect() as c:
                c.execute('BEGIN')
                out[f'major|{now}|{gid}|{uid or ""}'] = book.web_view(c, gid, uid)
for gid in groups:
    with closing(sqlite3.connect(f'file:{FX}/standings-v1.db?mode=ro', uri=True)) as c:
        c.execute('ATTACH DATABASE ? AS live', (f'file:{FX}/league.db?mode=ro',))
        busy = {}
        for uid, status in c.execute('''SELECT l.uid, m.status FROM live.cs_match_locks l
                LEFT JOIN live.cs_matches m ON m.id=l.mid AND m.gid=l.gid WHERE l.gid=?''', (gid,)):
            busy[uid] = 'invited' if status == 'invite' else 'unavailable' if status in (None, 'finished', 'cancelled') else 'playing'
        out[f'availability|{gid}'] = {'busy': busy}
        events = tourney_players.events(c, gid)
        out[f'events|{gid}'] = events
        for e in events:
            for phase in ('all', 'early', 'playoff'):
                out[f"standings|{gid}|{e['id']}|{phase}"] = tourney_players.standings(c, gid, e['id'], phase, tiers, cached_only=True)
json.dump(out, sys.stdout, ensure_ascii=False, sort_keys=True)
