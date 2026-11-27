"""Which path computed the first round of each live map (AstrBot main process with the admin card overrides,
or a pool worker without them)?  Read-only on a copy.  Usage: s4_fitcheck.py DB"""
import copy, json, sqlite3, sys
sys.path.insert(0, '/plugins')
from astrbot_plugin_daily_player import emsim_adapter as A, mod_ratings, card_overrides, league as L
from collections import Counter

db = sqlite3.connect(f'file:{sys.argv[1]}?mode=ro', uri=True)
ov = {pid: (json.loads(a), up) for pid, a, up in db.execute('SELECT pid,attrs,updated FROM card_overrides WHERE attrs IS NOT NULL AND attrs != ""')}
print('attribute overrides:', len(ov))

def fits(players):
    return {str(p['id']): A.position_fit(p) for p in players}

rows = db.execute("SELECT id,created,state FROM cs_matches WHERE status='finished' AND json_extract(state,'$.engine')='emsim-1.0' ORDER BY id").fetchall()
maps = []
for mid, created, raw in rows:
    s = json.loads(raw)
    for i, m in enumerate(s.get('completed', [])):
        rec = (m.get('balance') or {}).get('fit')
        if not rec:
            continue
        ps = [p for squad in m['teams'] for p in squad if p['id'].split('~')[0] in ov and ov[p['id'].split('~')[0]][1] <= created
              and 'base_fit' not in p and not (p.get('role') == 'IGL' and 'igl_fit' in p)]
        if ps:
            first = (m.get('history') or [{}])[0].get('commands') or [{}, {}]
            manual = not any(c.get('auto') for c in first)
            maps.append((mid, i, s['mode'] + ('/both-manual' if manual else '/auto'), ps, rec))
without = [fits(copy.deepcopy(ps)) for *_, ps, _ in maps]            # this process: no overrides loaded yet
players = json.load(open('/plugins/astrbot_plugin_daily_player/players.json'))
store = L.LeagueStore.__new__(L.LeagueStore)
store.players, store.by_id = players, {p['id']: p for p in players}
from astrbot_plugin_daily_player import economy as eco
g = eco.build_grades(players); store.tiers, store.positions, store.fit, store.cuts = g['tier'], g['position'], g['fit'], g['cuts']
class C:
    def __enter__(self): return db
    def __exit__(self, *a): return False
store.connect = C
card_overrides.migrate = lambda d: None
card_overrides.init(store, players)
with_ = [fits(copy.deepcopy(ps)) for *_, ps, _ in maps]
verdict = Counter(); examples = {}
for (mid, i, mode, ps, rec), a, b in zip(maps, without, with_):
    for pid in a:
        r = rec.get(pid)
        if a[pid] == b[pid]:
            k = 'override does not change the fit'
        elif r == b[pid]:
            k = 'recorded = WITH overrides (main process)'
        elif r == a[pid]:
            k = 'recorded = WITHOUT overrides (pool worker)'
        else:
            k = 'recorded matches neither'
        verdict[(k, mode.split('/')[1])] += 1
        examples.setdefault((k, mode.split('/')[1]), (mid, i, mode, pid, r, a[pid], b[pid]))
print(f'maps with an overridden (non-frozen) player: {len(maps)} in {len({m[0] for m in maps})} matches')
for k, v in verdict.items():
    print(f'  {v:5d} player-maps [{k[1]} at round 1]: {k[0]}; e.g. match/map/mode/pid/recorded/without/with = {examples[k]}')

manual = [m for m in maps if m[2].endswith('both-manual')]
print('both-manual first rounds among affected maps:', len(manual), 'in matches', sorted({m[0] for m in manual})[:20])
