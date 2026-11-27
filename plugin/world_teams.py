"""Real mod teams for `#挑战战队` / `#战队列表` / `#战队` (dream team vs a real iamgri mod 4.1.1 roster).

Catalog: world-teams.json (tools/build_world_teams.py): the 206 emquick world.json teams (ERS > 0, five active
starters), then the few teams with five in-team players in roster_order.json.  Starters are listed in roster order.
Attributes, roles, stars, countries and photos come from mod-players-db.json (mod database values, never adjusted).
The historical Astralis lineup follows the current teams and uses the legend card ratings at its five fixed positions.

Opponent players get the id 'w-<mod-players-db id>' so they never collide with a card of the dream team (the same
real player may be on both sides: a ZywOo card vs Vitality).

Position derivation (plugin IGL / AWPer / Entry / Lurker / Support from the mod roles of the five starters):
  1. IGL    Teams.StartIGL when he is one of the five; otherwise the first starter (roster order) flagged IGL in the
            database (is_igl: Role1-3 "In-game leader" / StartIGL / potentials IGL); otherwise nobody is flagged and
            the best caller (Tactic + Leader) among the non-AWPers calls (mod Lineups.PickCaller idea, simplified).
  2. AWPer  among the other four: main role sniper (several -> highest Awp); none -> secondary role sniper; none ->
            highest Awp ("X takes the AWP", as the mod AI does for a team without AWPer).
  3. Entry / Lurker / Support for the remaining three: the assignment (of the 6 possible) that gives the most
            players their own secondary role (entry / lurker / support); ties -> the highest sum of mod RoleStars at
            the slot (mod_ratings.stars(row, slot)), then roster order.  Riflers without a secondary role therefore
            fill the slots they are best at.
"""
import difflib
import itertools
import json
import re
import urllib.parse
from functools import lru_cache
from pathlib import Path

from . import emsim_adapter, mod_players, mod_ratings, player_photos

PATH = Path(__file__).with_name('world-teams.json')
ROLES = emsim_adapter.ROLES  # ('IGL', 'AWPer', 'Entry', 'Lurker', 'Support')
SLOTS = ('Entry', 'Lurker', 'Support')
ID_PREFIX = 'w-'
PAGE_SIZE = 15
ASTRALIS_2018 = '巅峰Astralis(2018)'
ASTRALIS_STARTERS = (
    ('IGL', 'gla1ve', 'gla1ve_2018'),
    ('AWPer', 'dev1ce', 'dev1ce_2018'),
    ('Entry', 'dupreeh', 'dupreeh_2018'),
    ('Lurker', 'Magisk', 'magisk_2019'),
    ('Support', 'Xyp9x', 'xyp9x_2018'),
)
# Common names (normalized with mod_players.norm) -> team id of world-teams.json.  Full names / short names match
# without an alias; these cover abbreviations and Chinese nicknames.
ALIASES = {
    'navi': 'NAVI', 'natusvincere': 'NAVI', '天生赢家': 'NAVI',
    'faze': 'FaZe', 'fazeclan': 'FaZe',
    'g2': 'G2', 'g2esports': 'G2', 'g2esport': 'G2',
    'vitality': 'Vitality', 'vit': 'Vitality', 'teamvitality': 'Vitality', '小蜜蜂': 'Vitality', '蜜蜂': 'Vitality',
    'spirit': 'Spirit', 'teamspirit': 'Spirit', '绿龙': 'Spirit',
    'mouz': 'MOUZ', 'mousesports': 'MOUZ', '老鼠': 'MOUZ',
    'liquid': 'Liquid', 'teamliquid': 'Liquid', 'tl': 'Liquid', '液体': 'Liquid',
    'falcons': 'Falcons', '猎鹰': 'Falcons', 'furia': 'FURIA', '黑豹': 'FURIA',
    'nip': 'NiP', 'ninjas': 'NiP', 'ninjasinpyjamas': 'NiP', '忍者': 'NiP',
    'astralis': 'Astralis', 'a队': 'Astralis', 'fnatic': 'Fnatic', 'f队': 'Fnatic',
    'astralis2018': ASTRALIS_2018, '2018astralis': ASTRALIS_2018, '巅峰astralis': ASTRALIS_2018,
    '巅峰a队': ASTRALIS_2018, '2018a队': ASTRALIS_2018, 'a队2018': ASTRALIS_2018,
    'heroic': 'HEROIC', 'pari': 'PARI', 'parivision': 'PARI', 'gl': 'GL', 'gamerlegion': 'GL',
    'mongolz': 'The MongolZ', 'themongolz': 'The MongolZ', '蒙古': 'The MongolZ', '蒙古队': 'The MongolZ',
    'tyloo': 'TYLOO', '天禄': 'TYLOO', 'lvg': 'Lynn Vision', 'lynnvision': 'Lynn Vision',
    '100t': '100 Thieves', '100thieves': '100 Thieves', 'ef': 'Eternal Fire', 'eternalfire': 'Eternal Fire',
    'bcgame': 'BC.Game', 'betboom': 'BetBoom', 'aurora': 'Aurora', 'mibr': 'MIBR',
    'big': 'BIG', 'complexity': None, 'vp': None, 'virtuspro': None,
}
_DROP = re.compile(r'^(team)|(esports?|gaming|clan|team)$')


def key(value):
    return mod_players.norm(value)


def _short(k):
    """'teamspirit' -> 'spirit', 'vitalityesports' -> 'vitality' (second-level key)."""
    prev = None
    while k and k != prev:
        prev, k = k, _DROP.sub('', k)
    return k or prev


def _astralis_2018():
    five = []
    for slot, nick, card in ASTRALIS_STARTERS:
        row = mod_ratings.get(card)
        if row is None:
            raise ValueError(f'历史阵容 {ASTRALIS_2018} 缺少传奇卡 {card}')
        stars = mod_ratings.calling_stars(row) if slot == 'IGL' else mod_ratings.stars(row, slot)
        entry = dict(id=card, card=card, nick=nick, slot=slot, role=mod_ratings.natural_role(row),
                     attributes=row['attributes'], stars=stars, birth=row['birth_iso'], country=row['country_zh'],
                     rating_source=f"{row['era']} 传奇卡")
        five.append((entry, row['country']))
    return dict(id=ASTRALIS_2018, name=ASTRALIS_2018, source='historical', entries=five, start_igl='gla1ve_2018',
                country='Denmark', ers=0, rank=None, stars=round(sum(e['stars'] for e, _ in five) / len(five), 2))


@lru_cache(maxsize=1)
def load():
    doc = json.loads(PATH.read_text(encoding='utf-8'))
    country_zh = {}
    teams = []
    for t in doc['teams']:
        five = []
        for pid, cen in t['players']:
            e = mod_players.get(pid)
            if e is None or not e['in_team']:
                raise RuntimeError(f'world-teams.json: {pid} is not an in-team player of mod-players-db.json')
            five.append((e, cen))
            if cen:
                country_zh.setdefault(cen, e['country'])
        teams.append(dict(t, entries=five, stars=round(sum(e['stars'] for e, _ in five) / 5, 2)))
    teams.append(_astralis_2018())
    for no, t in enumerate(teams, 1):
        t['no'] = no
        t['country_zh'] = country_zh.get(t['country'], t['country'])
    by_key = {}
    for t in teams:
        for k in (key(t['id']), key(t['name'])):
            by_key.setdefault(k, t)
    for alias, tid in ALIASES.items():
        hit = next((t for t in teams if t['id'] == tid), None)
        if hit:
            by_key.setdefault(alias, hit)
    short = {}
    for t in teams:
        for k in (key(t['id']), key(t['name'])):
            short.setdefault(_short(k), []).append(t)
    return {'doc': doc, 'teams': teams, 'by_id': {t['id']: t for t in teams}, 'by_key': by_key,
            'short': {k: v for k, v in short.items() if len({t['id'] for t in v}) == 1}}


def teams():
    return load()['teams']


def get(tid):
    return load()['by_id'].get(tid)


def find(query):
    """Team for a user-typed name: exact (case/punctuation-insensitive) id / full name / alias, then 'team'/'esports'
    stripped, then a unique substring, then the #战队列表 number.  Otherwise ValueError with candidates."""
    q = str(query or '').strip()
    if not q:
        raise ValueError('请写战队名，例如 #挑战战队 Vitality；#战队列表 查看可挑战的战队。')
    data = load()
    k = key(q)
    if k in data['by_key']:
        return data['by_key'][k]
    if k in ALIASES and ALIASES[k] is None:
        raise ValueError(f'{q} 目前不在 mod 数据库可挑战的战队中（需有五名在队首发）。#战队列表 查看全部。')
    sk = _short(k)
    if sk in data['short']:
        return data['short'][sk][0]
    if q.lstrip('#').isdigit() and 1 <= int(q.lstrip('#')) <= len(data['teams']):
        return data['teams'][int(q.lstrip('#')) - 1]
    if not k:
        raise ValueError('请写战队名，例如 #挑战战队 Vitality。')
    hits = []
    for t in data['teams']:
        names = (key(t['id']), key(t['name']))
        if any(n.startswith(k) for n in names):
            hits.append((0, t))
        elif len(k) >= 2 and any(k in n for n in names):
            hits.append((1, t))
    hits.sort(key=lambda x: (x[0], x[1]['no']))
    if len(hits) == 1:
        return hits[0][1]
    if hits:
        # 'natus' -> NAVI rather than NAVI Junior: the best prefix hit whose name begins every other hit's name
        first = hits[0][1]
        fk = key(first['name'])
        if hits[0][0] == 0 and all(key(t['name']).startswith(fk) or key(t['id']).startswith(key(first['id'])) for _, t in hits[1:]):
            return first
        cand = [t for _, t in hits]
    else:
        pool = {}
        for t in data['teams']:
            for n in (key(t['id']), key(t['name']), _short(key(t['name']))):
                pool.setdefault(n, t)
        for a, tid in ALIASES.items():
            if tid and get(tid):
                pool.setdefault(a, get(tid))
        close = difflib.get_close_matches(k, list(pool), n=8, cutoff=0.6)
        cand = []
        for n in close:
            if pool[n] not in cand:
                cand.append(pool[n])
    if not cand:
        raise ValueError(f'未找到战队“{q}”。#战队列表 查看可挑战的战队（共 {len(data["teams"])} 支）。')
    names = '、'.join(f"{t['id']}（#{t['no']}）" for t in cand[:6])
    raise ValueError(f'没有唯一匹配“{q}”的战队，你是不是要找：{names}？请写完整队名或用 #战队列表 里的编号。')


# ---------------------------------------------------------------- positions

def _stars_at(e, slot):
    return mod_ratings.stars({'attributes': e['attributes']}, slot)


def positions(team):
    """{position: (entry, how)} for the five starters; see the module docstring for the rules."""
    five = [e for e, _ in team['entries']]
    if team['source'] == 'historical':
        return {e['slot']: (e, e['rating_source']) for e in five}
    left = list(five)
    out = {}
    igl = next((e for e in left if e['id'] == team.get('start_igl')), None)
    how = 'StartIGL'
    if igl is None:
        igl = next((e for e in left if e['igl']), None)
        how = 'mod 指挥'
    if igl is None:
        pool = [e for e in left if e['main'] != 's'] or left
        igl = max(pool, key=lambda e: (e['attributes']['Tactic'] + e['attributes']['Leader'], -five.index(e)))
        how = '补位：战术+领导力最高'
    out['IGL'] = (igl, how)
    left.remove(igl)
    snipers = [e for e in left if e['main'] == 's']
    how = '主角色狙击'
    if not snipers:
        snipers = [e for e in left if e['sec'] == 'sniper']
        how = '副角色狙击'
    if not snipers:
        snipers = left
        how = '补位：狙击属性最高'
    awp = max(snipers, key=lambda e: (e['attributes']['Awp'], -five.index(e)))
    out['AWPer'] = (awp, how)
    left.remove(awp)
    best = None
    for perm in itertools.permutations(range(3)):
        assign = {SLOTS[i]: left[j] for i, j in enumerate(perm)}
        own = sum(1 for slot, e in assign.items() if e['sec'] == slot.lower())
        stars = sum(_stars_at(e, slot) for slot, e in assign.items())
        score = (own, round(stars, 4))
        if best is None or score > best[0]:
            best = (score, assign)
    for slot, e in best[1].items():
        out[slot] = (e, f'副角色 {e["sec"]}' if e['sec'] == slot.lower() else '补位：该位置星级最高')
    return {r: out[r] for r in ROLES}


def photo(p, cards=(), state=None):
    """Web photo of a match roster player, plugin photo logic: a card has its local photo (/cs-league/photo/<card>);
    another mod player uses his cached db portrait (player_photos cache, filled by #选手雷达 / #战队 / #挑战战队) when
    present; otherwise None and the page draws the silhouette (no request that would 404)."""
    card = p.get('card') if p.get('world') else p.get('id')
    if card and card in cards:
        return '/cs-league/photo/' + card
    if p.get('world') and state:
        e = mod_players.get(p.get('db_id'))
        if e and e['photo'] and player_photos.cache_paths(state, e)[0].is_file():
            return '/cs-league/players/photo?' + urllib.parse.urlencode({'id': e['id']})
    return None


def roster(team):
    """Plugin roster (ROLES order) of a real team: mod database attributes, original roles via the position."""
    cen = {e['id']: c for e, c in team['entries']}
    out = []
    for role, (e, how) in positions(team).items():
        p = emsim_adapter.player(ID_PREFIX + e['id'], e['nick'], role)
        p['attributes'] = {k: float(v) for k, v in e['attributes'].items()}
        p['fire'] = 5 * p['attributes']['Skill']
        p['rating_source'] = f"{e.get('rating_source', mod_ratings.SOURCE)} · {e['id']}"
        p['rating_version'] = emsim_adapter.VERSION
        p.update(world=True, db_id=e['id'], db_nick=e['nick'], birth=e['birth'], country=e['country'], country_en=cen[e['id']],
                 stars=e['stars'], natural_role=e['role'], position_from=how, card=e['card'] or None)
        out.append(p)
    return out


def entries_of(team):
    return [e for e, _ in team['entries']]


# ---------------------------------------------------------------- QQ texts

def _role_zh(role):
    return mod_ratings.ROLE_ZH.get(role, role)


def list_text(page=1):
    rows = teams()
    pages = max(1, -(-len(rows) // PAGE_SIZE))
    page = max(1, min(int(page), pages))
    lines = [f'可挑战的真实战队（现役按 ERS 排序，历史阵容附后）第 {page}/{pages} 页，共 {len(rows)} 支：']
    for t in rows[(page - 1) * PAGE_SIZE: page * PAGE_SIZE]:
        ers = '历史阵容' if t['source'] == 'historical' else (f"ERS {t['ers']}" if t['ers'] else '无 ERS')
        lines.append(f"{t['no']}. {t['id']} · {ers} · 平均★{t['stars']:.2f} · " + '/'.join(e['nick'] for e, _ in t['entries']))
    lines.append(f'#战队列表 {page + 1 if page < pages else 1} 翻页；#战队 队名或编号 看首发；#挑战战队 队名 开打。')
    return '\n'.join(lines)


def team_text(query):
    t = find(query)
    head = f"#{t['no']} {t['id']}" + (f"（{t['name']}）" if t['name'] != t['id'] else '')
    head += f" · {t['country_zh']}" + (f" · ERS {t['ers']}" if t['ers'] else '') + f" · 平均★{t['stars']:.2f}"
    if t['source'] == 'historical':
        lines = [head, '历史首发 · 位置星级 · 属性来源']
        for role, (e, source) in positions(t).items():
            lines.append(f"{_role_zh(role)}　{e['nick']} · ★{e['stars']:.2f} · {source}")
        lines.append(f"#挑战战队 {t['id']}")
        return '\n'.join(lines)
    lines = [head, '首发（mod 首发顺序：' + '、'.join(e['nick'] for e, _ in t['entries']) + '）→ 比赛位置：']
    for role, (e, how) in positions(t).items():
        lines.append(f"{role}：{e['nick']} · {e['country']} · ★{e['stars']:.2f}（{_role_zh(e['role'])}）· 依据 {how}")
    lines.append(f"#挑战战队 {t['id']}（3D 逐回合）。属性为 mod 数据库原值，3D 模式对手由智能托管指挥。")
    return '\n'.join(lines)
