"""v7 3D engine (emsim-1.0): the plugin's manager_engine interface on top of emsim.

emsim (a headless re-implementation of the Esports Manager 2026 round
simulation) owns every rule that decides a round.  This module only
translates: plugin rosters -> emsim players, plugin commands -> original
buy types and tactic ids, RoundReport -> the round format that matches.py,
coach.py and the web page already read.  It does not adjust any outcome.
"""
import copy
import json
import logging
import re
from pathlib import Path

from . import manager_engine as v5
from . import mod_ratings, seven_map_coach, team_style

# State engine string of v7 3D matches (unique; never reused by older engines).
VERSION = 'emsim-1.0'
_log = logging.getLogger(__name__)
# emsim package build this adapter was validated against (emsim.VERSION).
EMSIM_BUILD = '6.0.0'
ROLES = v5.ROLES
LOSS = v5.LOSS
RATINGS = v5.RATINGS
ATTRS = v5.ATTRS
rng_for = v5.rng_for
phase = v5.phase
TACTICS = ('default', 'execute', 'split', 'fake', 'contact', 'rush', 'push', 'stack', 'retake', 'eco', 'force', 'anti')
T_TACTICS = ('default', 'execute', 'split', 'fake', 'contact', 'rush')
CT_TACTICS = ('default', 'push', 'stack', 'retake')
# Plugin map pool (veto order unchanged) -> original map id.
EMSIM_MAP = {'Dust2': 'dust', 'Mirage': 'mirage', 'Inferno': 'inferno', 'Nuke': 'nuke',
             'Ancient': 'ancient', 'Anubis': 'anubis', 'Overpass': 'overpass'}
MAP_NAMES = tuple(EMSIM_MAP)
# Web graph descriptor: the page draws the static layout file, not a zone graph.
MAPS = {name: {'schema': 6, 'emsim': mid, 'layout': '/cs-league/static/emsim_layouts.json',
               'label': '电竞经理 2026 原版节点图 · ' + mid} for name, mid in EMSIM_MAP.items()}
# Plugin roles -> original DataPlayer roles.  Only "sniper" changes buying
# (AWP priority, maxSnipers); secondaryRole "lurker" changes customStart order.
ROLE_MAP = mod_ratings.POSITION_ROLES
# Plugin budget -> original BuyType.  "auto" keeps the original recommendation.
BUY_MAP = {'auto': None, 'full': 'FullBuy', 'half': 'SemiBuy', 'force': 'Force', 'eco': 'Eco', 'anti': 'SemiBuy'}
REASON = {'AttackKilledAll': 'elimination', 'DefenceKilledAll': 'elimination', 'AttackKilledAllBombPlanted': 'elimination',
          'BombExploded': 'explosion', 'AttackKilledAllBombExploaded': 'explosion', 'AttackKilledAllBombExploded': 'explosion',
          'BombDefused': 'defuse', 'TimeUp': 'timeout'}
GRENADE = {'smokegrenade': 'smoke', 'smoke': 'smoke', 'flashbang': 'flash', 'flash': 'flash', 'hegrenade': 'he', 'he': 'he',
           'molotov': 'molotov', 'incgrenade': 'incendiary', 'incendiary': 'incendiary', 'decoy': 'decoy'}
ARMOR = ('armor', 'armor_helmet', 'helmet', 'defuser')
BUY_ZH = {'Pistol': '手枪局', 'FullBuy': '全装', 'SemiBuy': '半起', 'Force': '强起', 'Eco': '经济局'}
_TACTIC_TABLE = None
_CATALOG = None
_CATALOG_BY_ID = None
_LAYOUTS = None
_FRAME_SCALE = 1000  # normalized map coordinates are stored as ints 0..1000


def _emsim():
    from . import emsim
    if getattr(emsim, 'VERSION', None) != EMSIM_BUILD:
        raise RuntimeError(f'emsim {getattr(emsim, "VERSION", "?")} does not match adapter build {EMSIM_BUILD}')
    return emsim


def tactic_table():
    global _TACTIC_TABLE
    if _TACTIC_TABLE is None:
        _TACTIC_TABLE = json.loads(Path(__file__).with_name('emsim_tactics.json').read_text(encoding='utf8'))
    return _TACTIC_TABLE


def catalog():
    """emsim_tactic_catalog.json (tools/build_tactic_catalog.py): numbered original tactics of the 7 maps."""
    global _CATALOG, _CATALOG_BY_ID
    if _CATALOG is None:
        _CATALOG = json.loads(Path(__file__).with_name('emsim_tactic_catalog.json').read_text(encoding='utf8'))
        _CATALOG_BY_ID = {r['id']: dict(r, map=mp, side=side) for mp, sides in _CATALOG['maps'].items()
                          for side, rows in sides.items() for r in rows}
    return _CATALOG


def tactic_info(tid):
    """Catalog row (with map/side) of an original tactic id; None for 'default', unknown ids and unused maps."""
    catalog()
    return _CATALOG_BY_ID.get(tid) if tid else None


def tactic_zh(tid):
    if not tid or tid == 'default':
        return '默认（未指定战术）'
    row = tactic_info(tid)
    if row:
        return row['zh']
    return seven_map_coach.tactic_names().get(tid, tid) if str(tid).startswith('demo_mirage_') else tid


def tactics_for(map_id, side):
    return catalog()['maps'].get(map_id, {}).get(side, [])


def _norm(text):
    return re.sub(r'[\s·+\-_/（）()]+', '', str(text)).lower()


def find_tactics(map_id, side, token):
    """Number (1..36, '#3'), original id, Chinese or English name -> matching catalog rows (may be several)."""
    rows = tactics_for(map_id, side)
    tok = str(token).strip().lstrip('#＃')
    if tok.isdigit():
        return [r for r in rows if r['no'] == int(tok)]
    key = _norm(tok)
    if not key:
        return []
    exact = [r for r in rows if key in (_norm(r['id']), _norm(r['zh']), _norm(r['en']))]
    if exact:
        return exact
    return [r for r in rows if key in _norm(r['zh']) or key in _norm(r['en'])]


def side_of(m, team):
    return 'CT' if ct_side(m) == team else 'T'


def preview_buy(m, team):
    """Buy type the engine will use for `team` next round when the plugin passes buy=None.

    Read-only replica of the play_round prelude (DoNextRound: settle_round / half_reset on copies, then
    economy.recommend); the round seed draw and rA/rD come from the same per-round rng.  A team with orders
    never gets the decisive Eco->Force upgrade (that applies to the AI side only), so none is applied here.
    """
    _emsim()
    from .emsim import economy as E
    from .emsim import match as EM
    state = m.get('sim')
    r = m['round'] + 1
    if state is None or E.half_number(r) != -1 and r <= 2 * E.H:
        return 'Pistol'
    played = r - 1
    att_i = EM.attack_team_for_round(state, r)
    def_i = 1 - att_i
    sim_rng, _ = EM._round_rngs(state, r)
    sim_rng.Next(0, 10_000_000)
    ts = copy.deepcopy(state['tstate'])
    att = {'handicap': ts[att_i]['handicap'], 'loseBonus': ts[att_i]['loseBonus'], 'players': copy.deepcopy(state['pstate'][att_i])}
    dfn = {'handicap': ts[def_i]['handicap'], 'loseBonus': ts[def_i]['loseBonus'], 'players': copy.deepcopy(state['pstate'][def_i])}
    if E.half_number(r) != -1:
        E.half_reset(att, dfn, played)
    else:
        rA = sim_rng.range_f(0.03, 0.12)
        rD = sim_rng.range_f(0.06, 0.12)
        E.settle_round(att, dfn, copy.deepcopy(state['pstate'][att_i]), copy.deepcopy(state['pstate'][def_i]), state['last_result'], played, rA, rD)
    side = 0 if team == att_i else 1
    return E.BT_NAMES[E.recommend(att if side == 0 else dfn, side, played, state['last_result'])]


def round_buy(m, team, budget='auto'):
    """(buy type of the next round, source): pistol round, the team's #经济 choice, or the original recommendation."""
    r = m['round'] + 1
    if r in (1, 13):
        return 'Pistol', 'pistol'
    buy = BUY_MAP.get(budget or 'auto')
    if buy:
        return buy, 'manual'
    return preview_buy(m, team), 'recommended'


def tactic_warning(row, buy, note=''):
    """Hint when an original tactic is used outside its own buy types (the engine still runs it)."""
    if row is None or buy in row['buys']:
        return None
    msg = f"该战术属于「{BUY_ZH[row['buy']]}」，本回合买枪为「{BUY_ZH[buy]}{note}」。照样执行：站位、前压与进攻规则按该战术，买枪仍按{BUY_ZH[buy]}。"
    if row.get('zero_buy'):
        msg += '注意：它带原版 zeroBuy 规则，本回合全队不买任何东西（枪、护甲、道具、拆弹器都不买），只用身上现有装备。'
    return msg


def tactic_menu(m, team, cmd):
    """Web/QQ data for the original-tactic picker of `team` in the coming round."""
    side = side_of(m, team)
    buy, source = round_buy(m, team, (cmd or {}).get('budget'))
    rows = [{k: r[k] for k in ('no', 'id', 'zh', 'en', 'desc', 'plan', 'buy', 'zero_buy', 'src')} for r in tactics_for(m['emsim_map'], side)]
    recommended = buy if source == 'recommended' else round_buy(m, team, 'auto')[0]
    return {'map': m['emsim_map'], 'side': side, 'buy': buy, 'buy_source': source, 'recommended': recommended, 'buckets': list(BUY_ZH),
            'buy_names': dict(BUY_ZH), 'tactics': rows}


def layouts():
    """Static export of emsim.map_layout (web/emsim_layouts.json), incl. the world->layout transform."""
    global _LAYOUTS
    if _LAYOUTS is None:
        path = Path(__file__).parent / 'web' / 'emsim_layouts.json'
        _LAYOUTS = json.loads(path.read_text(encoding='utf8')) if path.is_file() else {}
    return _LAYOUTS


# ---------------------------------------------------------------- roster

def player(pid, name, role, percentile=None, profile=None):
    """Same card shape as v5, attributes from the iamgri mod database (mod-ratings.json); neutral 10 when unmatched."""
    p = v5.player(pid, name, role, percentile, profile)
    row = mod_ratings.get(pid)
    p['attributes'] = mod_ratings.attributes(pid)
    p['rating_source'] = f"{mod_ratings.SOURCE} · {row['db_nick']}" if row else None
    p['fire'] = 5 * p['attributes']['Skill']
    p['emsim_role'] = list(ROLE_MAP.get(role, ('rifler', '', False)))
    if role == 'IGL' and row:
        # Spawned workers lack the parent's admin overrides. Freeze fit before the coach edits attributes.
        p['igl_fit'] = position_fit(p)
    return p


# Plugin balance (2026-11-16, user decision; deviates from the original game, 3D mode only, new maps only):
#  * scoped_close: AWP/scoped x0.15 close-range hit penalty applies under 7 map units instead of the original 18,
#    so the AWPer slot is no longer a handicap (tuned with rtprobe/awp_tune.py: ZywOo AWP 1.84 vs rifle 1.71 K/D).
#  * position fit: attributes x clamp(stars at the slot / best slot stars, 0.7, 1) (mod RoleStars per position).
#  * mod_on (2026-11-17, user decision; spec/DIAG_HOLD.md, hold_proto): holdflash = CT holders flash a T they see on
#    their site (as stacking CTs already do); turnflash = a player who saw a flash coming may turn away (shorter
#    blind, target lock dropped), both sides.  Remove a name to roll that switch back (new maps only; a map keeps
#    the rules it started with).  If SMART_COACH is switched back to the original AI, remove both (DEPLOY plan).
#  * mod_on v2 (spec/PROTO_AIM.md): ctrot = a CT's instant rotation on a T split waits for real CT information (a
#    lock / a CT death / the plant at that site); holdaim = a set player (stationary, not blind, facing within 30 deg)
#    who first sees an enemy reacts x0.6 and is already aimed, both sides, before and after the plant; ctpre = after
#    the plant the CT lose the side bonus (reaction x0.88, turning x1.15).  These three work together: remove all
#    three to go back to v1 (turnflash + holdflash), never one alone.  With SMART_COACH off, remove all five.
#  * mod_on v3 (spec/PROTO_TINFO.md): ctkill = the CT team rotation after a death goes to the death site only when
#    the CTs have information there (else the original 40% individual move / no rotation); topen_now = T that
#    opened a site before the commit (>= 2 CT kills there, none lost, +2 players) execute it at once.  Each can be
#    removed alone (both need the five above); with SMART_COACH off remove all seven (DEPLOY_HOLD_PLAN_V3).
#  * mod_on v4 (spec/PROTO_V4.md, user decision "上三项"): ctanchor = the Ancient A/B site anchor stands on a listed
#    node facing the listed entry.  Removable alone.  ctlean and default_dust_70 live in smart_coach.py (smart coach
#    only).  'nukefix' is in sim.py but stays off (missed its gate).  With SMART_COACH off remove all eight.
BALANCE_RULES = {'scoped_close': 7.0, 'tactics': 'mod', 'igl_rating': 'composite_v1',
                 'mod_on': ['turnflash', 'holdflash', 'ctrot', 'holdaim', 'ctpre', 'ctkill', 'topen_now', 'ctanchor']}  # engine phases 1-4B + nadecap + switches; remove 'tactics' to roll back
POS_FIT_FLOOR = 0.7
POSITIONS = ('IGL', 'AWPer', 'Entry', 'Lurker', 'Support')


def position_fit(p):
    if 'base_fit' in p:
        return p['base_fit']
    if p.get('role') == 'IGL' and 'igl_fit' in p:
        return p['igl_fit']
    # cards: mod-ratings.json row; real-team opponents (#挑战战队, p['world']): their mod database attributes
    row = mod_ratings.get(str(p['id']).split('~')[0]) or ({'attributes': p['attributes']} if p.get('world') else None)  # '<pid>~2' alias
    if not row or p.get('role') not in POSITIONS:
        return 1.0
    best = max(mod_ratings.stars(row, pos) for pos in POSITIONS)
    cur = mod_ratings.stars(row, p['role'])
    return round(max(POS_FIT_FLOOR, min(1.0, cur / best)), 3) if best > 0 else 1.0


def _emsim_player(em, p, fit=1.0):
    role, secondary, igl = ROLE_MAP.get(p['role'], ('rifler', '', False))
    attrs = {k: min(20.0, max(0.0, float(p['attributes'].get(k, 10.)) * fit)) for k in ATTRS}
    return em.new_player(str(p['id']), p['name'], attrs, role=role, secondary_role=secondary, is_igl=igl)


def ct_side(m):
    from .emsim.match import attack_team_for_round

    # A finished map displays its recorded final round, including archived matches.
    if m.get('winner') is not None and m.get('history'):
        last = m['history'][-1]
        if last['number'] == m['round']:
            return last['ct']
    state = m.get('sim') or {'first_attack': 1 - m['start_ct']}
    return 1 - attack_team_for_round(state, m['round'] + 1)


def player_stars(p):
    if p.get('stars'):
        return p['stars']
    try:
        return mod_ratings.stars({'attributes': p['attributes']}, p.get('role'))
    except (KeyError, TypeError, ValueError):
        return 3.0


def roster_stars(roster):
    return round(sum(player_stars(p) for p in roster) / 5, 3)


def reaction_weights(ratings, signed_gap):
    """Apply a fraction of the team adjustment, based on locked role stars."""
    result = []
    for team, roster in enumerate(ratings):
        own_gap = signed_gap if team == 0 else -signed_gap
        mean = sum(roster.values()) / len(roster)
        weights = {}
        for pid, stars in roster.items():
            weight = 1 + (stars - mean) / own_gap if own_gap else 0
            weights[pid] = min(1.0, max(0.0, weight))
        result.append(weights)
    return result


def lock_calibration(series, powers=None):
    if powers is None:
        powers = [roster_stars(roster) for roster in series['rosters']]
        if series.get('world'):
            powers[1] = series['world']['stars']
    series['coach_revision'] = seven_map_coach.CALIBRATED_COACH
    series['team_stars_milli'] = [round(value * 1000) for value in powers]
    home, away = series['team_stars_milli']
    if abs(home - away) > 50:
        ratings = [{str(p['id']): round(player_stars(p) * 1000) for p in roster} for roster in series['rosters']]
        series['star_reaction_weights'] = reaction_weights(ratings, home - away)


def start_map(rosters, name, ct_team=0):
    if name not in EMSIM_MAP:
        raise ValueError(f'3D 引擎没有地图 {name}')
    em = _emsim()
    teams = copy.deepcopy(rosters)
    for p in sum(teams, []):
        v5.equipment.clear(p, 800)
        p['stats'] = dict.fromkeys(('kills', 'deaths', 'damage', 'assists', 'first', 'trades', 'plants', 'defuses', 'headshots', 'clutches'), 0)
    # The emsim state is created on the first round, when the series seed is known.
    return dict(engine=VERSION, teams=teams, name=name, emsim_map=EMSIM_MAP[name], start_ct=ct_team, score=[0, 0],
                teamplay_revision=seven_map_coach.REVISION, coach_revision=seven_map_coach.CLASSIC_COACH,
                loss=[1, 1], round=0, winner=None, history=[], sim=None)


def _seed_sim(m, seed, map_number):
    """Create the engine state once; start_map has no seed argument (same signature as v5)."""
    if m.get('sim') is not None:
        return
    em = _emsim()
    fits = {str(p['id']): position_fit(p) for squad in m['teams'] for p in squad}
    roster = [{'id': str(t), 'name': f'team{t}', 'players': [_emsim_player(em, p, fits[str(p['id'])]) for p in squad]}
              for t, squad in enumerate(m['teams'])]
    m['balance'] = {'scoped_close': BALANCE_RULES['scoped_close'], 'pos_fit_floor': POS_FIT_FLOOR, 'fit': fits}
    rules = BALANCE_RULES
    if seven_map_coach.enabled(m):
        rules = dict(BALANCE_RULES, mod_on=[*BALANCE_RULES['mod_on'], *seven_map_coach.FLAGS])
    if m.get('coach_revision') in seven_map_coach.CALIBRATED_COACHES:
        rules = dict(rules, rifler_awp_neutral=True, team_star_gap_milli=m['team_star_gap_milli'],
                     star_reaction_amplitude=seven_map_coach.star_reaction_amplitude(m['coach_revision'], m['team_star_gap_milli']))
        if m['coach_revision'] == seven_map_coach.CALIBRATED_COACH:
            rules['all_roles_awp_neutral'] = True
            rules['close_star_reaction'] = seven_map_coach.CLOSE_STAR_REACTION
            if abs(m['team_star_gap_milli']) > 50:
                rules['star_reaction_weights'] = m['star_reaction_weights']
    m['sim'] = em.new_match(m['emsim_map'], roster, seed=f'{seed}|map{map_number}', first_attack=1 - m['start_ct'],
                            rules=rules)


def reset_economy(m):
    """Display only: mirrors the half/overtime reset the engine performs itself."""
    n = m['round']
    if n in (0, 12) or n >= 24 and (n - 24) % 3 == 0:
        m['loss'] = [1, 1]
        for p in sum(m['teams'], []):
            v5.equipment.clear(p, 800 if n < 24 else 10000)


# ---------------------------------------------------------------- commands

def command(c):
    out = v5.command(c or {})
    if out['budget'] == 'eco' and (c or {}).get('tactic') == 'eco':
        out['tactic'] = 'default'
    return out


def _bucket_guess(m, team, buy):
    if buy:
        return buy
    n = m['round']
    if n in (0, 12):
        return 'Pistol'
    cash = sum(p.get('money', 0) for p in m['teams'][team]) / 5
    rifles = sum(1 for p in m['teams'][team] if p.get('weapon') not in (None, 'pistol', 'glock', 'usp_silencer', 'hkp2000', 'p2000'))
    if cash + 1000 * rifles >= 4500:
        return 'FullBuy'
    if cash >= 2500:
        return 'SemiBuy'
    return 'Eco'


def order_for(m, cmd, team, seed, map_number):
    """Plugin command -> (orders entry, record).  None means the original AI decides (托管)."""
    if cmd is None or cmd.get('auto'):
        return None, {'auto': True, 'tactic': 'auto', 'site': None, 'budget': 'auto', 'buy': None, 'tactic_id': None}
    c = command(cmd)
    ct = ct_side(m)
    side = 'CT' if team == ct else 'T'
    picked = tactic_info(cmd.get('tactic_id'))
    if picked and picked['map'] == m['emsim_map'] and picked['side'] == side:
        # A concrete original tactic (#战术 编号/名称): passed to the engine as is.  A non-"default" id
        # skips the original 34% re-draw; the buy type is still the team's #经济 choice / recommendation.
        buy = BUY_MAP.get(c['budget'])
        record = dict(c, site=None, buy=buy, tactic_id=picked['id'], tactic_name=picked['en'], tactic_zh=picked['zh'],
                      tactic_no=picked['no'], picked=True, auto=False)
        return {'buy': buy, 'tactic': picked['id']}, record
    valid = CT_TACTICS if side == 'CT' else T_TACTICS
    if c['tactic'] not in valid:
        c['tactic'] = 'default'
    buy = BUY_MAP.get(c['budget'])
    site = c['site'] if c['site'] in ('A', 'B') else rng_for(seed, 'v6-site', map_number, m['name'], m['round'], team).choice(('A', 'B'))
    tactic_id = 'default'
    entry = None
    if c['tactic'] != 'default':
        row = tactic_table()['maps'][m['emsim_map']][side][c['tactic']][site]
        entry = row.get(_bucket_guess(m, team, buy)) or row.get('FullBuy')
        tactic_id = entry['id'] if entry else 'default'
    record = dict(c, site=site, buy=buy, tactic_id=tactic_id, tactic_name=entry['name'] if entry else None, auto=False)
    if entry:
        record['tactic_zh'] = tactic_zh(tactic_id)
    return {'buy': buy, 'tactic': tactic_id}, record


# ---------------------------------------------------------------- smart auto-coach (智能托管)
# The coach (smart_coach.py) only ever receives the views built by observation.py: pre_round_view before a round
# (public scoreboard + own economy) and observe_round after it (what the team saw / heard + kill feed + result).
# Its memory lives in the map state (m['coach'][team], plain JSON) and is updated every round for human teams, so
# switching 托管 on mid-map starts from everything the team has observed so far.

def _coach():
    from . import observation, smart_coach
    return observation, smart_coach


def coach_seed(seed, map_number):
    return f'{seed}|map{map_number}'


def coach_memory(m, team, seed, map_number):
    _, sc = _coach()
    store = m.get('coach')
    if not isinstance(store, list) or len(store) != 2:
        store = m['coach'] = [None, None]
    mem = store[team]
    if not (isinstance(mem, dict) and mem.get('v') == sc.MEMORY_VERSION and mem.get('map') == m['emsim_map'] and mem.get('team') == team):
        mem = store[team] = sc.new_memory(team, m['emsim_map'], coach_seed(seed, map_number))
    return mem


def smart_decision(m, team, seed, map_number, memory=None):
    """The smart coach's order for the coming round, or None when the map is over.  `memory` defaults to the
    stored one (updated in place: decide() records the pending decision)."""
    ob, sc = _coach()
    _seed_sim(m, seed, map_number)
    mem = memory if memory is not None else coach_memory(m, team, seed, map_number)
    cfg = None
    if seven_map_coach.uses_demo_coach(m):
        if m['sim'].get('winner') is not None:
            return None
        side = side_of(m, team)
        cfg = m.get('manager_styles', [{}, {}])[team].get(side)
        weights = team_style.weights(m['name'], side, cfg['style'], cfg['pick']) if cfg else None
        dec = seven_map_coach.decide(m['sim'], team, mem, weights)
    else:
        view = ob.pre_round_view(m['sim'], team)
        if view.get('finished'):
            return None
        dec = sc.decide(mem, view)
    dec['tactic_zh'] = tactic_zh(dec['tactic_id'])
    dec['text'] = sc.explain(dec, dec['tactic_zh'])
    if cfg:
        team_style.annotate(dec, cfg, m['name'], side)
    return dec


def smart_preview(m, team, seed, map_number):
    """Prep-phase preview for the team's own page: the decision the round will take (same memory, same view,
    same seeded RNG), computed on a copy of the memory."""
    mem = copy.deepcopy(coach_memory(m, team, seed, map_number))
    return smart_decision(m, team, seed, map_number, mem)


def _smart_order(m, team, seed, map_number, rec):
    _, sc = _coach()
    try:
        dec = smart_decision(m, team, seed, map_number)
    except Exception:   # never block a round: fall back to the original AI
        _log.exception('smart coach decision failed (team %s); original AI used', team)
        return None
    if not dec:
        return None
    rec.update(smart=True, buy=dec['buy'], tactic_id=dec['tactic_id'], tactic_zh=dec['tactic_zh'], coach=dec['text'],
               hard_save=bool(dec.get('hard_save')))
    if 'style_result' in dec:
        rec['style_result'] = dec['style_result']
    return sc.order(dec)


def _smart_observe(m, report, team, seed, map_number):
    ob, sc = _coach()
    try:
        mem = coach_memory(m, team, seed, map_number)
        sc.observe(mem, ob.observe_round(report, team, m['emsim_map'], coach_seed(seed, map_number)))
    except Exception:
        _log.exception('smart coach observation failed (team %s); memory reset', team)
        m.setdefault('coach', [None, None])[team] = None


# ---------------------------------------------------------------- reports

def _layout_xy(m, raw_world=False):
    lay = layouts().get(m['emsim_map']) or {}
    # emsim already emits frames in the map_layout u/v space (0..1, see emsim/match.py
    # play_round). Only raw map-world coordinates may go through world_to_layout;
    # applying it to u/v squeezed every player onto the map centre (v7.0.0 bug).
    tf = lay.get('world_to_layout') if raw_world else None  # [ax, bx, ay, by]

    def conv(x, y):
        if x is None or y is None:
            return None, None
        if tf:
            x, y = tf[0] * x + tf[1], tf[2] * y + tf[3]
        return int(round(x * _FRAME_SCALE)), int(round(y * _FRAME_SCALE))
    return conv


def _frames(m, frames):
    if not frames:
        return None
    vals = [abs(v) for row in (frames.get('x') or [])[:4] for v in row if v is not None]
    raw_world = bool(vals) and max(vals) > 2.0   # u/v stays within ~0..1
    conv = _layout_xy(m, raw_world)
    xs, ys = [], []
    for fx, fy in zip(frames.get('x', []), frames.get('y', [])):
        row = [conv(a, b) for a, b in zip(fx, fy)]
        xs.append([r[0] for r in row])
        ys.append([r[1] for r in row])
    hp = [[int(round(v or 0)) for v in r] for r in frames.get('hp', [])]
    out = {k: copy.deepcopy(v) for k, v in frames.items() if k not in ('x', 'y', 'hp')}
    out.update(x=xs, y=ys, hp=hp, scale=_FRAME_SCALE, space='layout' if layouts().get(m['emsim_map'], {}).get('world_to_layout') else 'engine')
    return out


def _raw_events(m, events):
    conv = _layout_xy(m)
    out = []
    for e in events:
        e = dict(e)
        if 'x' in e and 'y' in e and isinstance(e['x'], (int, float)) and isinstance(e['y'], (int, float)):
            e['lx'], e['ly'] = conv(e['x'], e['y'])
        out.append(e)
    return out


def _site(v):
    return {0: 'A', 1: 'B', '0': 'A', '1': 'B', 'a': 'A', 'b': 'B'}.get(v, v)


def _compact_events(report, records, ct):
    """Plugin/v5-style event list kept in the match state (coach + kill log)."""
    out = []
    for team in (0, 1):
        rec = records[team]
        out.append(dict(t=0, kind='tactic', team=team, tactic=rec['tactic'], site=rec['site'] or '', tactic_id=report.get('tactic', [None, None])[team],
                        buy=report.get('buy', [None, None])[team], auto=rec['auto'], smart=bool(rec.get('smart'))))
    first = True
    last_kill = {}
    for e in report.get('events', []):
        k = e.get('kind')
        t = round(float(e.get('t', 0)), 2)
        if k == 'kill':
            trade = any(v == e.get('target') and t - tt <= 5 for v, tt in last_kill.items())
            out.append(dict(t=t, kind='kill', actor=e.get('actor'), target=e.get('target'), weapon=e.get('weapon'), headshot=bool(e.get('headshot')),
                            assist=e.get('assist'), flash=e.get('flash'), wallbang=bool(e.get('wallbang')), first=first, trade=trade, node=None))
            last_kill[e.get('actor')] = t
            first = False
        elif k == 'plant':
            s = _site(e.get('site'))
            out.append(dict(t=t, kind='plant', actor=e.get('actor'), node=s, site=s, explode_at=round(t + 40, 2)))
        elif k == 'defuse_start':
            out.append(dict(t=t, kind='defusing', actor=e.get('actor'), node=None, duration=e.get('duration')))
        elif k in ('defuse', 'explode'):
            out.append(dict(t=t, kind=k, actor=e.get('actor'), node=None))
        elif k == 'grenade':
            out.append(dict(t=t, kind='grenade', actor=e.get('actor'), grenade=GRENADE.get(e.get('type'), e.get('type')), node=None))
        elif k == 'blind':
            out.append(dict(t=t, kind='blind', target=e.get('target'), by=e.get('by'), until=round(t + float(e.get('sec', 0) or 0), 2)))
    return out


def _economy_rows(report):
    return {r.get('aid'): r for r in report.get('economy', []) if isinstance(r, dict)}


def _start_rows(m, report, ct):
    eco = _economy_rows(report)
    rows = []
    for t, squad in enumerate(m['teams']):
        for i, p in enumerate(squad):
            aid = f'{t}:{i}'
            e = eco.get(aid, {})
            items = list(e.get('items') or [])
            rows.append(dict(aid=aid, team=t, node='CT' if t == ct else 'T', hp=100, name=p['name'], role=p['role'],
                             weapon=e.get('weapon') or e.get('pistol') or 'pistol', pistol=e.get('pistol'),
                             kit='defuser' in items or bool(e.get('kit')), armor=bool(e.get('armor')), helmet='armor_helmet' in items or 'helmet' in items or bool(e.get('helmet')),
                             grenades=[GRENADE[x] for x in items if x in GRENADE], money=e.get('money')))
    return rows


def _sync_players(m, report, compact):
    """Mirror engine state onto plugin cards (economy panel, stats table)."""
    eco = _economy_rows(report)
    for t, squad in enumerate(m['teams']):
        for i, p in enumerate(squad):
            e = eco.get(f'{t}:{i}')
            if e:
                items = list(e.get('items') or [])
                p.update(weapon=e.get('weapon') or e.get('pistol') or 'pistol', armor=bool(e.get('armor')),
                         armor_hp=int(e.get('armor') or 0) if not isinstance(e.get('armor'), bool) else (100 if e.get('armor') else 0),
                         helmet='armor_helmet' in items or 'helmet' in items, kit='defuser' in items,
                         grenades=[GRENADE[x] for x in items if x in GRENADE])
                p['utility'] = len(p['grenades'])
                if isinstance(e.get('money'), (int, float)):
                    p['money'] = int(e['money'])
    # Authoritative end-of-round money, when the engine state exposes players.
    for t, squad in enumerate(m['teams']):
        sim_players = _sim_players(m['sim'], t)
        for p, q in zip(squad, sim_players or []):
            for key in ('money', 'currentMoney'):
                if isinstance(q.get(key), (int, float)):
                    p['money'] = int(q[key])
                    break
    em = _emsim()
    rows = em.summary(m['sim'])
    by = {}
    for r in rows:
        if r.get('aid'):
            by[r['aid']] = r
        if r.get('pid') is not None:
            by.setdefault(('pid', str(r['pid'])), r)
    trades = {}
    for e in compact:
        if e['kind'] == 'kill' and e.get('trade'):
            trades[e['actor']] = trades.get(e['actor'], 0) + 1
    for t, squad in enumerate(m['teams']):
        for i, p in enumerate(squad):
            aid = f'{t}:{i}'
            r = by.get(aid) or by.get(('pid', str(p['id']))) or {}
            st = p['stats']
            for dst, src in (('kills', 'kills'), ('deaths', 'deaths'), ('assists', 'assists'), ('damage', 'damage'), ('first', 'first_kills'),
                             ('plants', 'plants'), ('defuses', 'defuses'), ('headshots', 'hs'), ('clutches', 'clutches')):
                if isinstance(r.get(src), (int, float)):
                    st[dst] = int(round(r[src]))
            st['trades'] = st.get('trades', 0) + trades.get(aid, 0)


def _sim_players(sim, team):
    ps = sim.get('pstate') if isinstance(sim, dict) else None  # emsim 6.0.0: per-player round state
    if isinstance(ps, list) and len(ps) == 2 and isinstance(ps[team], list):
        return ps[team]
    teams = sim.get('teams') if isinstance(sim, dict) else None
    if isinstance(teams, list) and len(teams) == 2:
        t = teams[team]
        ps = t.get('players') if isinstance(t, dict) else t
        if isinstance(ps, list) and all(isinstance(x, dict) for x in ps):
            return ps
    return None


def _update_loss(m, winner):
    for t in (0, 1):
        m['loss'][t] = max(0, m['loss'][t] - 1) if t == winner else min(4, m['loss'][t] + 1)


def simulate_round(m, commands, seed, map_number, smart=(False, False)):
    """smart[team]: the team is a human manager's team - its 托管 uses the smart coach (otherwise the original AI)
    and the coach memory follows every round of the map."""
    if m['winner'] is not None:
        raise ValueError('地图已结束')
    em = _emsim()
    _seed_sim(m, seed, map_number)
    n = m['round']
    if n in (0, 12) or n >= 24 and (n - 24) % 3 == 0:
        m['loss'] = [1, 1]
    ct = ct_side(m)
    orders, records = [], []
    for team in (0, 1):
        o, rec = order_for(m, commands[team] if commands else None, team, seed, map_number)
        if rec['auto'] and smart[team]:
            o = _smart_order(m, team, seed, map_number, rec)
        orders.append(o)
        records.append(rec)
    if seven_map_coach.enabled(m):
        demo_coach = seven_map_coach.uses_demo_coach(m)
        memories = [coach_memory(m, t, seed, map_number) if demo_coach and smart[t] else None for t in range(2)]
        state, report, observed = seven_map_coach.play(m['sim'], orders, memories)
        m['sim'] = state
        for t in (0, 1):
            if smart[t]:
                if demo_coach:
                    m['coach'][t] = observed[t]
                else:
                    _smart_observe(m, report, t, seed, map_number)
        report['teamplay_revision'] = seven_map_coach.REVISION
    else:
        report = em.play_round(m['sim'], tuple(orders))
        for team in (0, 1):
            if smart[team]:
                _smart_observe(m, report, team, seed, map_number)
    if m.get('manager_styles'):
        team_style.count_round(m, report, records)
    attack = report.get('attack', 1 - ct)
    ct = 1 - attack
    winner = report['winner']
    compact = _compact_events(report, records, ct)
    reason = REASON.get(report.get('result'), 'elimination')
    compact.append(dict(t=round(float(report.get('duration', 0)), 2), kind='round_end', winner=winner, reason=reason, score=list(report['score'])))
    start = _start_rows(m, report, ct)
    _sync_players(m, report, compact)
    _update_loss(m, winner)
    for i, rec in enumerate(records):
        if rec['auto'] or rec.get('picked'):
            rec['site'] = next((e['site'] for e in compact if e['kind'] == 'plant'), None) if i == attack else None
    m['round'] = report['number']
    m['score'] = list(report['score'])
    sim_winner = m['sim'].get('winner') if isinstance(m['sim'], dict) else None
    m['winner'] = sim_winner
    result = dict(number=report['number'], winner=winner, reason=reason, ct=ct, score=list(report['score']),
                  duration=round(float(report.get('duration', 0)), 2), start=start, events=compact, commands=records,
                  economy=report.get('economy'), attack=attack, result=report.get('result'), buy=report.get('buy'),
                  tactic=report.get('tactic'), handicap=report.get('handicap'),
                  frames=_frames(m, report.get('frames')), raw_events=_raw_events(m, report.get('events', [])))
    for k, v in report.items():  # keep any further engine fields verbatim
        if k not in result and k not in ('events', 'frames'):
            result[k] = v
    m['history'].append(result)
    return result


def summary(m):
    rows = [dict(team=t, id=p['id'], name=p['name'], role=p['role'], **{k: p['stats'].get(k, 0) for k in ('kills', 'deaths', 'damage', 'assists', 'first', 'trades', 'plants', 'defuses', 'headshots', 'clutches')},
                 adr=round(p['stats'].get('damage', 0) / max(m['round'], 1), 1)) for t, s in enumerate(m['teams']) for p in s]
    return sorted(rows, key=lambda r: (r['kills'], r['damage']), reverse=True)
