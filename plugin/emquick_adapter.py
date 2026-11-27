"""v7 quick mode (emquick-1.0): a whole BO3 resolved at once by emquick in mode="mod"
(iamgri mod 4.1.1 + Increased Realism Pack quick-match model).

The adapter only translates plugin rosters (dream-team positions, frozen mod attributes) into emquick players,
loads / stores the per-team emquick state (recent results, join dates, form...) and turns the series result
into the plugin's public format.  It never adjusts an outcome.
"""
import copy
from datetime import datetime, date
from zoneinfo import ZoneInfo

from . import mod_ratings

VERSION = 'emquick-1.0'
EMQUICK_BUILD = 'q1.0.0'
MODE = 'mod'
TZ = ZoneInfo('Asia/Shanghai')
MAP_ID = {'Dust2': 'dust', 'Mirage': 'mirage', 'Inferno': 'inferno', 'Nuke': 'nuke', 'Ancient': 'ancient',
          'Anubis': 'anubis', 'Overpass': 'overpass'}
STATE_TABLE = '''CREATE TABLE IF NOT EXISTS cs_quick_teams(gid TEXT NOT NULL,team TEXT NOT NULL,state TEXT NOT NULL,
updated REAL NOT NULL,PRIMARY KEY(gid,team))'''


def _emquick():
    from . import emquick
    if getattr(emquick, 'VERSION', None) != EMQUICK_BUILD:
        raise RuntimeError(f'emquick {getattr(emquick, "VERSION", "?")} does not match adapter build {EMQUICK_BUILD}')
    return emquick


def day_of(now):
    return datetime.fromtimestamp(now, TZ).date()


def _player(em, p, career_seed):
    role, secondary, igl = mod_ratings.POSITION_ROLES.get(p['role'], ('rifler', '', False))
    row = mod_ratings.get(str(p['id']).split('~')[0]) or {}  # '<pid>~2': same card fielded by both sides
    attrs = {k: float(v) for k, v in p['attributes'].items()}
    extra = {}
    if row:
        extra = dict(birth=row.get('birth'), db_nick=row.get('db_nick'), country=row.get('country'))
    elif p.get('world'):  # real-team opponent (#挑战战队): mod database identity, as emquick world_team() passes it
        extra = dict(birth=p.get('birth'), db_nick=p.get('db_nick'), country=p.get('country_en'))
    return em.new_player(str(p['id']), p['name'], attrs, role=role, secondary_role=secondary, is_igl=igl,
                         career_seed=career_seed, **extra)


def team_key(s, i):
    """Persistent emquick team-state key of side i (None: not persisted, e.g. the training AI)."""
    if s['mode'] == 'exhibition':
        return 'club:' + s['names'][i]
    if s['mode'] == 'world' and i == 1:
        return 'world:' + s['world']['id']  # the real team keeps its own state (form, join dates) per group
    uid = s['uids'][i]
    return 'uid:' + uid if uid else None


def build_teams(s):
    em = _emquick()
    seed = 'qq-league:' + s['gid']
    teams = []
    for i, squad in enumerate(s['rosters']):
        key = team_key(s, i) or f"ai:{s['id']}"
        teams.append({'id': key, 'name': s['names'][i], 'players': [_player(em, p, seed) for p in squad]})
    return teams


def prepare_state(state, squad, today):
    """Join dates: a player new to an existing team state joined when he was placed in the dream team
    (league_lineup.placed), not before the state existed; first sight of a team keeps everyone a veteran."""
    if not state.get('created'):
        return state
    created = date.fromisoformat(state['created'])
    for p in squad:
        if p['id'] in state['players']:
            continue
        placed = p.get('placed')
        joined = day_of(placed) if isinstance(placed, (int, float)) else today
        state['players'][p['id']] = {'join': max(created, min(joined, today)).isoformat()}
    return state


def play(s, states, now):
    """Resolve the series.  states: [state0|None, state1|None], updated in place (None -> a throwaway state)."""
    em = _emquick()
    teams = build_teams(s)
    today = day_of(now)
    st = [copy.deepcopy(x) if x is not None else em.new_team_state(t['id']) for x, t in zip(states, teams)]
    for x, squad in zip(st, s['rosters']):
        prepare_state(x, squad, today)
    maps = [MAP_ID[m['name']] for m in s['maps']]
    res = em.play_series(teams, st, maps, 3, seed=f"{s['seed']}|quick", date=today, mode=MODE,
                         match_id=f"{s['gid']}:{s['id']}", career_seed='qq-league:' + s['gid'], timeline=False)
    return res, st


def _round2(v):
    return round(float(v), 2)


def compact(res, s):
    """What the match state keeps: everything the page and the QQ summary need (no per-round timeline)."""
    names = {p['id']: p['name'] for squad in s['rosters'] for p in squad}
    maps = []
    for m in res['maps']:
        maps.append({'map': m['map'], 'name': s['maps'][m['index']]['name'], 'winner': m['winner'], 'score': m['score'],
                     'halves': m['halves'], 'overtimes': m['overtimes'], 'side_a_first': m['side_a_first'],
                     'rounds': m['rounds'], 'mvp': m['mvp'], 'chance': _round2(m['chance']),
                     'players': [{k: p[k] for k in ('id', 'nick', 'team', 'kills', 'deaths', 'assists', 'adr', 'kast', 'hs_pct',
                                                    'first_kills', 'clutches_won', 'multikills', 'rating')} for p in m['players']]})
    return {'version': res['version'], 'mode': res['mode'], 'date': res['date'], 'event': res['event'],
            'score': res['score'], 'winner': res['winner'], 'mvp': res.get('mvp'), 'mvp_name': names.get(res.get('mvp')),
            'chances': {'series': _round2(res['chances']['series']), 'maps': [_round2(c) for c in res['chances']['maps']]},
            'players': res.get('players', []), 'maps': maps,
            'form_delta': (res.get('odds') or {}).get('form_delta')}


def completed(s):
    """Plugin `completed` rows (one per played map) for _public / list views."""
    q = s.get('quick_result')
    if not q:
        return []
    out = []
    names = {p['id']: (p['name'], p['role']) for squad in s['rosters'] for p in squad}
    for m in q['maps']:
        stats = []
        for p in sorted(m['players'], key=lambda r: (-r['rating'], -r['kills'])):
            name, role = names.get(p['id'], (p['nick'], ''))
            stats.append(dict(team=p['team'], id=p['id'], name=name, role=role, kills=p['kills'], deaths=p['deaths'],
                              assists=p['assists'], adr=p['adr'], kast=p['kast'], hs_pct=p['hs_pct'], first=p['first_kills'],
                              clutches=p['clutches_won'], rating=p['rating']))
        out.append({'name': m['name'], 'score': m['score'], 'round': sum(m['score']), 'winner': m['winner'], 'ct': None,
                    'halves': m['halves'], 'overtimes': m['overtimes'], 'mvp': m['mvp'], 'mvp_name': names.get(m['mvp'], ('',))[0],
                    'stats': stats, 'history': [], 'quick': True})
    return out


def text(s):
    """QQ summary of a finished quick series."""
    q = s.get('quick_result')
    if not q:
        return ''
    names = {p['id']: p['name'] for squad in s['rosters'] for p in squad}
    lines = [f"快速模式 BO3 #{s['id']}：{s['names'][0]} {q['score'][0]}:{q['score'][1]} {s['names'][1]}"
             f"（赛前胜率 {s['names'][0]} {q['chances']['series'] * 100:.0f}%）"]
    for m in q['maps']:
        (h1, h2) = m['halves']
        ot = ''.join(f" 加时{a}-{b}" for a, b in m['overtimes'])
        mvp = names.get(m['mvp'], '')
        lines.append(f"{m['name']} {m['score'][0]}:{m['score'][1]}（上半场 {h1[0]}-{h1[1]}，下半场 {h2[0]}-{h2[1]}{ot}）MVP {mvp}")
    rows = sorted(q['players'], key=lambda r: -r['rating'])
    lines.append('系列赛数据（K-D · ADR · Rating）：')
    for team in (0, 1):
        lines.append(s['names'][team] + '：' + '；'.join(
            f"{names.get(r['id'], r['nick'])} {r['kills']}-{r['deaths']} · {r['adr']:.0f} · {r['rating']:.2f}" for r in rows if r['team'] == team))
    if q.get('mvp'):
        lines.append(f"系列赛 MVP：{names.get(q['mvp'], q['mvp'])}")
    return '\n'.join(lines)
