"""iamgri mod 4.1.1 attributes for the card pool (mod-ratings.json) and the v7 radar model.

Shared by emsim_adapter (3D), emquick_adapter (quick), radar.py (QQ card) and league_web.py (web radar).

Radar dimensions (0-20 each) are weighted means of the 20 attributes.  The weights are taken from the mod's own
per-role aim weights Growth.W (iamgri/src/EMSkinCore/Growth.cs:162-196, identical to emquick.players._W) -
the same table RoleStars.OfRole uses for a player's star rating:

    role      Awp Rifle Pistol Gren Creat Clutch Tactic Leader Teamw React Eyes Str End
    IGL         .     .      .   10    15      .     30     30    15     .    .   .   .
    AWPer      35    10      5    .     .     10      .      .     5    15   15   2   3
    Support     .    20      .   25     5      5      .      .    20    10   10   2   3
    Lurker      .    25      5    .    15     20      .      .     5    10   15   2   3
    Rifler      .    30      5    5    10     10      .      .    10    15   10   2   3
    Entry       .    30      5    .    15      5      .      .     5    20   15   2   3

Each dimension groups attributes that the table always weights together and reuses the table's ratios:
  rifle     Rifle 30 : Pistol 5 (Rifler/Entry rows) + Skill 10 (Skill is the mod's own weighted aim level,
            rewritten weekly by Growth.Step, so it is kept as a small summary term)
  awp       Awp (AWPer row: 35, the only Awp weight)
  reflex    Reaction 20 : Eyesight 15 (Entry row)
  tactics   Tactic 30 : Leader 30 : Creativity 15 (IGL row)
  utility   Grenades 25 : Teamwork 20 (Support row)
  clutch    Clutch 20 (Lurker row) + StressResistance 10 + Morale 5.  The mod does not star-weight the hidden
            mental five (they are redrawn per career by HiddenTraits.DrawFive); they enter at a lower weight
            as a plugin display choice.
  physical  Endurance 3 : Strength 2 (every non-IGL row) + Immunity 2 (plugin display choice: physical status)
Stars: RoleStars.Of (emquick.players.stars_of), shown /4 on the mod's 0-5 star scale.
"""
import json
from functools import lru_cache
from pathlib import Path

from .emquick import players as _qp

PATH = Path(__file__).with_name('mod-ratings.json')
ATTRS = _qp.ATTR_NAMES
DIMENSIONS = (
    ('rifle', '步枪枪法', {'Rifle': 30, 'Pistol': 5, 'Skill': 10}),
    ('awp', '狙击', {'Awp': 35}),
    ('reflex', '反应与视野', {'Reaction': 20, 'Eyesight': 15}),
    ('tactics', '战术与指挥', {'Tactic': 30, 'Leader': 30, 'Creativity': 15}),
    ('utility', '道具与配合', {'Grenades': 25, 'Teamwork': 20}),
    ('clutch', '残局与心态', {'Clutch': 20, 'StressResistance': 10, 'Morale': 5}),
    ('physical', '身体素质', {'Endurance': 3, 'Strength': 2, 'Immunity': 2}),
)
ATTR_ZH = {'Skill': '综合技术', 'Awp': '狙击', 'Rifle': '步枪', 'Pistol': '手枪', 'Grenades': '道具', 'Creativity': '创造力',
           'Clutch': '残局', 'Tactic': '战术', 'Leader': '领导力', 'Teamwork': '团队配合', 'Morale': '士气', 'Conflict': '冲突',
           'Productivity': '效率', 'StressResistance': '抗压', 'Loyalty': '忠诚', 'Reaction': '反应', 'Eyesight': '视力',
           'Immunity': '免疫', 'Strength': '力量', 'Endurance': '耐力'}
ATTR_GROUPS = (('枪法与技术', ('Skill', 'Rifle', 'Pistol', 'Awp', 'Reaction', 'Eyesight', 'Grenades', 'Clutch')),
               ('头脑与配合', ('Tactic', 'Leader', 'Creativity', 'Teamwork')),
               ('心理与身体', ('Morale', 'Conflict', 'Productivity', 'StressResistance', 'Loyalty', 'Immunity', 'Strength', 'Endurance')))
ROLE_ZH = {'IGL': '指挥', 'AWPer': '狙击手', 'Entry': '突破手', 'Lurker': '自由人', 'Support': '辅助', 'Rifler': '步枪手'}
# plugin dream-team position -> original DataPlayer roles (main role, secondary role, IsIGL); same as v6 adapter
POSITION_ROLES = {'IGL': ('rifler', '', True), 'AWPer': ('sniper', '', False), 'Entry': ('rifler', 'entry', False),
                  'Lurker': ('rifler', 'lurker', False), 'Support': ('rifler', 'support', False)}
SOURCE = 'iamgri mod 4.1.1 选手数据库'


@lru_cache(maxsize=1)
def load():
    doc = json.loads(PATH.read_text(encoding='utf8'))
    from . import card_overrides   # admin-approved attribute edits from the web (图鉴 → 提建议)
    card_overrides.apply_attributes(doc['players'])
    return doc


def players():
    return load()['players']


def get(pid):
    return players().get(pid)


def neutral():
    return dict.fromkeys(ATTRS, 10.)


def attributes(pid):
    row = get(pid)
    return dict(row['attributes']) if row else neutral()


def dimension_values(attrs):
    return {key: round(sum(w * float(attrs.get(a, 10.)) for a, w in ws.items()) / sum(ws.values()), 2)
            for key, _, ws in DIMENSIONS}


def _card(row):
    """emquick-style role flags for the card's own (natural) role from the mod database."""
    main_awp, flags, igl, entry = _qp._roles(row['role'], row['secondary'], row['is_igl'],
                                             row.get('pot_role') == 'Entry')
    return {'main_awp': main_awp, 'sec_flags': flags, 'is_igl': igl, 'is_entry': entry}


def natural_role(row):
    """Display role: potentials.csv growth role, which the mod itself uses (spec/iamgri_db.md §5.3)."""
    return row.get('pot_role') or ('AWPer' if row['role'] == 'sniper' else 'Rifler')


def _position_card(position):
    role, sec, igl = POSITION_ROLES.get(position, ('rifler', '', False))
    main_awp, flags, igl, entry = _qp._roles(role, sec, igl, None)
    return {'main_awp': main_awp, 'sec_flags': flags, 'is_igl': igl, 'is_entry': entry}


def calling_stars(row):
    """IGL slot display uses AsIgl, including the adjustment for the caller's gun skill."""
    attrs = row['attributes'] if row else neutral()
    return round(_qp.as_igl(_position_card('IGL'), attrs) / 4.0, 2)


def stars(row, position=None):
    """RoleStars.Of on the 0-5 scale.  position: plugin slot (IGL/AWPer/...) or None for the natural role."""
    attrs = row['attributes'] if row else neutral()
    card = _position_card(position) if position else _card(row)
    return round(_qp.stars_of(card, attrs) / 4.0, 2)


@lru_cache(maxsize=1)
def table():
    """{pid: {dims, pct, stars, role}} for all cards.  Percentiles and the per-role averages use the whole-database
    baseline (in-team players of mod-players-db.json, see mod_players.baseline), not the 107 cards."""
    from . import mod_players
    rows = players()
    base = mod_players.baseline()
    out = {}
    for pid, r in rows.items():
        d = dimension_values(r['attributes'])
        entry = mod_players.for_card(pid)
        out[pid] = {'dims': d, 'pct': mod_players.percentiles(d, bool(entry and entry['in_team'])),
                    'stars': stars(r), 'role': natural_role(r), 'is_igl': bool(r['is_igl'])}
    return {'players': out, 'role_avg': base['role_avg'], 'role_count': base['role_count'], 'count': base['count'],
            'cards': len(rows)}


def public(pid):
    """JSON block for the web page (league_web public_players[pid]['mod_rating'])."""
    row = get(pid)
    if not row:
        return None
    t = table()
    info = t['players'][pid]
    return {'source': SOURCE, 'db_nick': row['db_nick'], 'name': row['name'], 'birth': row['birth_iso'],
            'country': row.get('country_zh') or row['country'], 'mod_team': row['mod_team'],
            'attributes': dict(row['attributes']), 'role': info['role'], 'role_zh': ROLE_ZH.get(info['role'], info['role']),
            'is_igl': info['is_igl'], 'stars': info['stars'], 'calling_stars': calling_stars(row), 'potential': row.get('potential'),
            'dims': info['dims'], 'pct': info['pct'], 'role_avg': t['role_avg'].get(info['role']),
            'low_confidence': bool(row.get('low_confidence'))}


def dimension_meta():
    return [{'key': k, 'label': label, 'weights': ws} for k, label, ws in DIMENSIONS]
