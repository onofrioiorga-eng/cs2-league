"""教练卡 (2026-11-20, user decisions): real head coaches mixed into the normal card draw.

* Draw: after the tier roll (S/A/B/C; legends stay players), COACH_RATE of the draws give a coach of that tier
  instead of a player.  Tier rates and pity are unchanged.
* Effect: one fielded coach per manager.  A good coach costs nothing, a weak one takes attribute points off all five
  starters (PENALTY), no coach at all takes the most.  Every manager gets one free C coach, fielded at once.
* AI sides (real teams, trainees, group-event fill-ins) count as well coached: no penalty.
* Coaches have their own inventory and slot. Spare copies can be listed on the transfer market.
"""
import json
import logging
import secrets
from pathlib import Path

from . import economy as eco

PATH = Path(__file__).with_name('coaches.json')
COACH_RATE = 0.08                 # share of S/A/B/C draws that give a coach
PENALTY = {'S': 0.0, 'A': 0.125, 'B': 0.25, 'C': 0.5, None: 0.75}   # attribute points off every starter (scale 1-20)
TIER_ZH = {'S': 'S', 'A': 'A', 'B': 'B', 'C': 'C'}
SCHEMA = '''
CREATE TABLE IF NOT EXISTS league_coach_inv(gid TEXT,uid TEXT,cid TEXT,qty INTEGER NOT NULL CHECK(qty>0),PRIMARY KEY(gid,uid,cid));
CREATE TABLE IF NOT EXISTS league_coach_pick(gid TEXT,uid TEXT,cid TEXT NOT NULL,picked REAL NOT NULL,PRIMARY KEY(gid,uid));
CREATE TABLE IF NOT EXISTS league_coach_starter(gid TEXT,uid TEXT,cid TEXT NOT NULL,at REAL NOT NULL,PRIMARY KEY(gid,uid));
'''


def _load():
    try:
        rows = json.loads(PATH.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return []
    return [c for c in rows if isinstance(c, dict) and c.get('id') and c.get('tier') in PENALTY]


COACHES = _load()
BY_ID = {c['id']: c for c in COACHES}


def by_tier(tier):
    return [c for c in COACHES if c['tier'] == tier]


def resolve(name):
    """A coach by id or name (case-insensitive), else ValueError."""
    key = name.strip().casefold()
    for c in COACHES:
        if key in (c['id'].casefold(), c['name'].casefold(), c['id'].casefold().removeprefix('coach-')):
            return c
    raise ValueError(f'没有叫“{name.strip()}”的教练。#教练 查看你的教练。')


def tag(cid):
    c = BY_ID[cid]
    return f'【{c["tier"]}·教练】{c["name"]}'


def penalty_of(cid):
    return PENALTY[BY_ID[cid]['tier']] if cid in BY_ID else PENALTY[None]


# ---- storage
def init(db):
    db.executescript(SCHEMA)


def qty(db, gid, uid, cid):
    r = db.execute('SELECT qty FROM league_coach_inv WHERE gid=? AND uid=? AND cid=?', (gid, uid, cid)).fetchone()
    return r[0] if r else 0


def give(db, gid, uid, cid, n=1):
    db.execute('INSERT INTO league_coach_inv VALUES(?,?,?,?) ON CONFLICT(gid,uid,cid) DO UPDATE SET qty=qty+excluded.qty', (gid, uid, cid, n))


def picked(db, gid, uid):
    r = db.execute('SELECT cid FROM league_coach_pick WHERE gid=? AND uid=?', (gid, uid)).fetchone()
    return r[0] if r and r[0] in BY_ID else None


def ensure_starter(db, gid, uid, now, rng=None):
    """The free C coach, once per manager and group; fielded when the slot is empty.  Returns the cid or None."""
    if not COACHES or db.execute('SELECT 1 FROM league_coach_starter WHERE gid=? AND uid=?', (gid, uid)).fetchone():
        return None
    pool = by_tier('C') or COACHES
    c = (rng or secrets.SystemRandom()).choice(pool)
    if not db.execute('INSERT OR IGNORE INTO league_coach_starter VALUES(?,?,?,?)', (gid, uid, c['id'], now)).rowcount:
        return None
    give(db, gid, uid, c['id'])
    db.execute('INSERT OR IGNORE INTO league_coach_pick VALUES(?,?,?,?)', (gid, uid, c['id'], now))
    return c['id']


def backfill(db, now):
    """Startup: every existing manager gets the free coach (idempotent)."""
    n = 0
    for gid, uid in db.execute('SELECT gid,uid FROM league_wallet UNION SELECT gid,uid FROM league_lineup').fetchall():
        n += bool(ensure_starter(db, gid, uid, now))
    return n


def roll(tier, rng):
    """The coach a draw of this tier gives instead of a player, or None."""
    pool = by_tier(tier) if tier in ('S', 'A', 'B', 'C') else []
    if pool and rng.random() < COACH_RATE:
        return rng.choice(pool)
    return None


def pick(db, gid, uid, cid, now):
    if cid is None:
        db.execute('DELETE FROM league_coach_pick WHERE gid=? AND uid=?', (gid, uid))
        return
    have = qty(db, gid, uid, cid)
    if cid not in BY_ID or have < 1:
        raise ValueError('你没有这名教练。')
    if have <= eco.listed_copies(db, gid, uid, cid):
        raise ValueError('这名教练的库存已全部挂牌，请先取消挂牌再上阵。')
    db.execute('INSERT INTO league_coach_pick VALUES(?,?,?,?) ON CONFLICT(gid,uid) DO UPDATE SET cid=excluded.cid,picked=excluded.picked', (gid, uid, cid, now))


def spare(db, gid, uid, cid):
    return qty(db, gid, uid, cid) - (picked(db, gid, uid) == cid) - eco.listed_copies(db, gid, uid, cid)


def take(db, gid, uid, cid, n):
    key = (gid, uid, cid, n)
    if not db.execute('DELETE FROM league_coach_inv WHERE gid=? AND uid=? AND cid=? AND qty=?', key).rowcount:
        if not db.execute('UPDATE league_coach_inv SET qty=qty-? WHERE gid=? AND uid=? AND cid=? AND qty>?',
                          (n, *key)).rowcount:
            raise ValueError('教练库存不足。')


def decompose(db, gid, uid, cid, n):
    available = spare(db, gid, uid, cid)
    if not isinstance(n, int) or n < 1 or n > available:
        raise ValueError(f'{BY_ID[cid]["name"]} 可分解 {max(0, available)} 份（上阵和挂牌的份数已预留）。')
    take(db, gid, uid, cid, n)
    return eco.DECOMPOSE[BY_ID[cid]['tier']] * n


def owned(db, gid, uid):
    return [(c, n) for c, n in db.execute('SELECT cid,qty FROM league_coach_inv WHERE gid=? AND uid=?', (gid, uid)) if c in BY_ID]


# ---- matches
def apply(db, gid, uid, roster):
    """Take the coach penalty off a human dream team (match roster from MatchStore._roster).  AI sides: no call."""
    if not uid:
        return roster
    try:
        d = penalty_of(picked(db, gid, uid))
    except Exception as exc:   # no coach tables (old fixture db) / data problem: never break a match over the coach
        logging.getLogger(__name__).warning('coach penalty skipped for %s/%s: %r', gid, uid, exc)
        return roster
    for p in roster:
        attrs = p.get('attributes')
        if d and isinstance(attrs, dict):
            p['attributes'] = {k: max(1.0, float(v) - d) for k, v in attrs.items()}
            p['fire'] = 5 * p['attributes'].get('Skill', 10.0)
        p['coach_penalty'] = d       # 0 with an S coach: the match page shows "S 档，不扣" (absent = old match / AI side)
    return roster


# ---- display
def penalty_rules():
    labels = []
    for tier, points in PENALTY.items():
        effect = f'-{points:g}' if points else '不扣'
        labels.append(f'{tier or "不上教练"} {effect}')
    return '、'.join(labels)


def card(cid, n=0, fielded=False, reserved=0):
    c = BY_ID[cid]
    return {'cid': cid, 'name': c['name'], 'team': c.get('team') or '', 'tier': c['tier'], 'qty': n, 'fielded': fielded,
            'penalty': PENALTY[c['tier']], 'reserved': reserved, 'spare': max(0, n - fielded - reserved), 'value': eco.DECOMPOSE[c['tier']],
            'photo': f'/cs-league/coach-photo/{cid}', 'story': c.get('story') or '', 'source': SOURCE if c.get('story') else '',
            'score': c.get('score', 0), 'honors': dict(c.get('honors') or {})}


SOURCE = '生涯资料：Liquipedia（CC BY-SA 3.0）'


def state(db, gid, uid, reserved=None):
    pick_ = picked(db, gid, uid)
    mine = owned(db, gid, uid)
    if reserved is None:
        reserved = eco.listed_inventory(db,gid,uid)
    cards = sorted((card(c, n, c == pick_, reserved.get(c,0)) for c, n in mine),
                   key=lambda x: ('SABC'.index(x['tier']), x['name'].casefold()))
    return {'picked': pick_, 'penalty': penalty_of(pick_), 'penalties': {k or 'none': v for k, v in PENALTY.items()},
            'rate': COACH_RATE, 'cards': cards, 'pool': len(COACHES)}


def text(db, gid, uid):
    st = state(db, gid, uid)
    head = (f'当前教练：{tag(st["picked"])}' if st['picked'] else '当前没有上阵教练') + \
           (f'，五名首发每项属性 -{st["penalty"]:g}' if st['penalty'] else '，不扣属性')
    lines = [head, '你的教练：' + ('、'.join(f'{tag(c["cid"])}×{c["qty"]}' + ('（上阵）' if c['fielded'] else '') for c in st['cards']) or '无')]
    lines.append(f'教练档位：{penalty_rules()}（满分 20）；抽卡时 S/A/B/C 档有 '
                 f'{COACH_RATE * 100:g}% 出教练。#教练 上阵 名字；#教练介绍 名字；#分解 教练 名字 数量；#挂牌 教练 名字 底价')
    return '\n'.join(lines)
