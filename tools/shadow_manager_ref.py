"""Manager-view reference of the read endpoints (production Python code), read-only on the database.
No constructor of the stores runs (they create tables).  Usage: shadow_manager_ref.py DB CACHE QUOTES TIERS NOW > ref.json"""
import json, sqlite3, sys
from contextlib import closing, contextmanager
from pathlib import Path
sys.path[:0] = ['/plugins', '/app']
from standalone import major_betting, wallet as W                          # noqa: E402
from reads import tourney_players                                           # noqa: E402
DB, CACHE, QUOTES, TIERS, NOW = sys.argv[1], sys.argv[2], Path(sys.argv[3]), json.load(open(sys.argv[4])), float(sys.argv[5])

class League:
    path = DB
    @contextmanager
    def connect(self):
        db = sqlite3.connect(f'file:{DB}?mode=ro', uri=True, timeout=5)
        try:
            yield db
        finally:
            db.close()
    def _funds(self, db, gid, uid):
        from astrbot_plugin_daily_player.league import LeagueStore
        return LeagueStore._funds(self, db, gid, uid)

league = League()
wallet = W.Wallet.__new__(W.Wallet); wallet.league = league
book = major_betting.MajorBook.__new__(major_betting.MajorBook); book.bets = wallet; book.price_path = QUOTES
major_betting.time.time = lambda: NOW
out = {}
with league.connect() as db:
    groups = [g for g, in db.execute('SELECT gid FROM league_groups ORDER BY gid')]
    for gid in groups:
        uids = [u for u, in db.execute('SELECT DISTINCT uid FROM cs_sg26_tickets WHERE gid=? ORDER BY uid', (gid,))]
        uids += [u for u, in db.execute('''SELECT uid FROM league_members WHERE gid=? AND active AND uid NOT IN
            (SELECT uid FROM cs_sg26_tickets WHERE gid=?) ORDER BY uid LIMIT 3''', (gid, gid))]
        uids += ['999999999']
        for uid in [None] + uids:
            db.execute('BEGIN')
            out[f'major|{NOW}|{gid}|{uid or ""}'] = book.web_view(db, gid, uid)
            db.execute('COMMIT')
with closing(sqlite3.connect(f'file:{CACHE}?mode=ro', uri=True)) as c:
    c.execute('ATTACH DATABASE ? AS live', (f'file:{DB}?mode=ro',))
    for gid in groups:
        busy = {}
        for uid, status in c.execute('''SELECT l.uid, m.status FROM live.cs_match_locks l
                LEFT JOIN live.cs_matches m ON m.id=l.mid AND m.gid=l.gid WHERE l.gid=?''', (gid,)):
            busy[uid] = 'invited' if status == 'invite' else 'unavailable' if status in (None, 'finished', 'cancelled') else 'playing'
        out[f'availability|{gid}'] = {'busy': busy}
        events = tourney_players.events(c, gid)
        out[f'events|{gid}'] = events
        for e in events:
            for phase in ('all', 'early', 'playoff'):
                out[f"standings|{gid}|{e['id']}|{phase}"] = tourney_players.standings(c, gid, e['id'], phase, TIERS, cached_only=True)
json.dump(out, sys.stdout, ensure_ascii=False, sort_keys=True)
