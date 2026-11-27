"""league-core sim worker with / without the card_overrides rows vs the plugin's own in-process result.
Usage: s4_simcheck.py DB"""
import json, sqlite3, subprocess, sys
sys.path.insert(0, '/plugins')
from astrbot_plugin_daily_player import matches as M, league as L, economy as eco, card_overrides
db = sqlite3.connect(f'file:{sys.argv[1]}?mode=ro', uri=True)
s = json.loads(db.execute('SELECT state FROM cs_matches WHERE id=4375').fetchone()[0])
ms = M.MatchStore.__new__(M.MatchStore)
s['map_index'] = 0; s['auto'] = [False, False]; s['completed'] = []; s.pop('current', None)
ms._start_map(s, 0.0)
state = json.dumps(s)
rows = [list(r) for r in db.execute('SELECT pid,tier,attrs,pos,updated FROM card_overrides ORDER BY pid')]
w = subprocess.Popen(['python', '-B', '-u', '/lc/league_worker.py', '/plugins', '/tmp', 'emsim-1.0'], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
def call(req):
    w.stdin.write(json.dumps(req) + '\n'); w.stdin.flush(); return json.loads(w.stdout.readline())
call({'op': 'hello'})
def local():
    args = (dict(s['current'], history=[]), M._round_commands(s), s['seed'], 0, M.smart_teams(s))
    cur, rep = M._simulate_live_round(*args)
    return json.loads(json.dumps(cur)), rep
import base64
def worker(ov):
    r = call({'op': 'sim', 'state': state, 'overrides': ov})['ok']
    return json.loads(r['current']), base64.b64decode(r['replay'])
plain_local = local()
plain_worker = worker(None)
with_worker = worker(rows)
players = json.load(open('/plugins/astrbot_plugin_daily_player/players.json'))
st = L.LeagueStore.__new__(L.LeagueStore); st.players, st.by_id = players, {p['id']: p for p in players}
g = eco.build_grades(players); st.tiers, st.positions, st.fit, st.cuts = g['tier'], g['position'], g['fit'], g['cuts']
class C:
    def __enter__(self): return db
    def __exit__(self, *a): return False
st.connect = C; card_overrides.migrate = lambda d: None; card_overrides.init(st, players)
with_local = local()
changed = [list(r) for r in rows]; target = next(r for r in changed if r[0] == 'twistzz'); target[2] = None   # drop twistzz's attribute override
changed_worker = worker(changed)
print('worker without overrides == plugin process without :', plain_worker == plain_local)
print('worker with overrides    == plugin process with    :', with_worker == with_local)
print('the two paths differ (fit twistzz)                 :', plain_local[0]['balance']['fit']['twistzz'], with_local[0]['balance']['fit']['twistzz'], plain_local != with_local)
print('changed overrides reloaded (twistzz fit back)       :', changed_worker[0]['balance']['fit']['twistzz'] == plain_local[0]['balance']['fit']['twistzz'])
