"""(1) How often live maps start with both sides manual; (2) the same first round of such a map simulated in a
process with the admin overrides (AstrBot main) and in one without (pool worker).  Usage: s4_pathdemo.py DB OUT [overrides]"""
import copy, json, sqlite3, sys, hashlib
sys.path.insert(0, '/plugins')
from astrbot_plugin_daily_player import matches as M, league as L, economy as eco, card_overrides
from collections import Counter
db = sqlite3.connect(f'file:{sys.argv[1]}?mode=ro', uri=True)
if len(sys.argv) > 3:
    players = json.load(open('/plugins/astrbot_plugin_daily_player/players.json'))
    st = L.LeagueStore.__new__(L.LeagueStore); st.players, st.by_id = players, {p['id']: p for p in players}
    g = eco.build_grades(players); st.tiers, st.positions, st.fit, st.cuts = g['tier'], g['position'], g['fit'], g['cuts']
    class C:
        def __enter__(self): return db
        def __exit__(self, *a): return False
    st.connect = C; card_overrides.migrate = lambda d: None; card_overrides.init(st, players)
else:
    c = Counter()
    for mode, raw in db.execute("SELECT json_extract(state,'$.mode'),state FROM cs_matches WHERE status='finished' AND json_extract(state,'$.engine')='emsim-1.0'"):
        for m in json.loads(raw).get('completed', []):
            first = (m.get('history') or [{}])[0].get('commands') or [{}, {}]
            c[(mode, 'both-manual' if not any(x.get('auto') for x in first) else 'auto')] += 1
    print('maps by mode / round-1 control:', dict(c))
ov = {pid for pid, in db.execute("SELECT pid FROM card_overrides WHERE attrs IS NOT NULL AND attrs != ''")}
# a ranked match whose rosters contain a non-IGL player with an attribute override
for mid, raw in db.execute("SELECT id,state FROM cs_matches WHERE status='finished' AND json_extract(state,'$.engine')='emsim-1.0' AND json_extract(state,'$.mode') IN ('ranked','friendly','training','world') ORDER BY id DESC"):
    s = json.loads(raw)
    hit = [p['id'] for r in s['rosters'] for p in r if p['id'].split('~')[0] in ov and p['role'] != 'IGL' and 'base_fit' not in p]
    if hit:
        break
else:
    raise SystemExit('no match with an overridden player')
ms = M.MatchStore.__new__(M.MatchStore)
s['map_index'] = 0; s['auto'] = [False, False]; s['completed'] = []; s.pop('current', None)
ms._start_map(s, 0.0)                       # fresh first-round state, as at map start (both sides manual)
args = (dict(s['current'], history=[]), M._round_commands(s), s['seed'], 0, M.smart_teams(s))
current, replay = M._simulate_live_round(*args)
# play the whole map from this first round (both sides on the original AI from round 2: commands None)
m = current
rounds = [m['history'][-1]['winner']]
while m['winner'] is None and len(rounds) < 60:
    m, _ = M._simulate_live_round(m, [None, None], s['seed'], 0, (False, False))
    rounds.append(m['history'][-1]['winner'])
fit = current['balance']['fit']
out = {'match': mid, 'overridden_players': hit, 'fit': {k: fit[k] for k in hit},
       'map_score': m['score'], 'round_winners': ''.join(map(str, rounds)),
       'sha_current': hashlib.sha256(json.dumps(current, sort_keys=True).encode()).hexdigest()[:16],
       'sha_replay': hashlib.sha256(replay or b'').hexdigest()[:16]}
json.dump(out, open(sys.argv[2], 'w')); print(json.dumps(out, ensure_ascii=False))
