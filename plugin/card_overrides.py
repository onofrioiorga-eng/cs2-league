"""Card suggestions (图鉴 → 提建议) and admin-approved card overrides.

Logged-in managers suggest a card's tier (S/A/B/C), main position and/or its 20 mod attributes on the league page; an
AstrBot admin (admins_id in AstrBot's cmd_config.json) approves - optionally after editing - or rejects.  An approved
suggestion becomes the card's override and takes effect at once:
  - attributes: mod_ratings.load() merges them in (apply_attributes hook), so match engines, stars and radars use them;
    matches already running keep the attributes they froze at kick-off;
  - main position: the position where the card plays at its own tier (league.grade_at grades it elsewhere);
  - the card is re-graded at its main position against the current cuts (economy.grade_at), so no other card changes
    tier - also after a restart, since overrides are re-applied the same way; an approved tier pins the card at that tier;
  - legend cards (pool 'legend') stay tier L; their position and attributes can change.
Tables live in the league DB: card_suggestions (every suggestion and its decision) and card_overrides (current state).
"""
import copy
import json
import time
from pathlib import Path

from . import economy as eco
from . import mod_ratings
from . import coaches as coach_cards   # 教练卡 tier suggestions (2026-11-20)

TIERS = ('S', 'A', 'B', 'C')
MAX_PENDING = 5          # open suggestions per manager
REASON_MIN, REASON_MAX = 2, 200
ATTR_MIN, ATTR_MAX = 1, 20
MIN_S = 5                # S cards that must stay in the draw pool (an empty tier breaks league.draw)

SCHEMA = '''
CREATE TABLE IF NOT EXISTS card_suggestions(id INTEGER PRIMARY KEY AUTOINCREMENT,gid TEXT NOT NULL,uid TEXT NOT NULL,pid TEXT NOT NULL,
  tier TEXT,attrs TEXT,reason TEXT NOT NULL,status TEXT NOT NULL DEFAULT 'pending',created REAL NOT NULL,
  decided REAL,decided_by TEXT,note TEXT,applied TEXT,pos TEXT);
CREATE INDEX IF NOT EXISTS card_suggestions_status ON card_suggestions(status,id);
CREATE INDEX IF NOT EXISTS card_suggestions_user ON card_suggestions(uid,id);
CREATE TABLE IF NOT EXISTS card_overrides(pid TEXT PRIMARY KEY,tier TEXT,attrs TEXT,updated REAL NOT NULL,by TEXT,suggestion INTEGER,pos TEXT);
'''

_ATTRS = {}   # pid -> {attr: value}   approved attribute overrides (read by mod_ratings.load)
_TIERS = {}   # pid -> tier            approved (pinned) tiers
_POS = {}     # pid -> main position   approved main positions
_COACH = {}   # coach id -> tier        approved coach tiers (coaches.BY_ID follows; the starters' penalty follows the tier)
_S = {'store': None, 'by_id': {}, 'legend': set(), 'base': None, 'admins_path': None, 'admins': (None, frozenset()),
      'on_change': [], 'updated': {}, 'coach_base': {}}


class Rejected(ValueError):
    """User-facing validation error."""


def migrate(db):
    """Create the tables; add the pos columns to tables made before position suggestions existed (2026-11-19)."""
    db.executescript(SCHEMA)
    for table in ('card_suggestions', 'card_overrides'):
        if 'pos' not in [r[1] for r in db.execute(f'PRAGMA table_info({table})')]:
            db.execute(f'ALTER TABLE {table} ADD COLUMN pos TEXT')


# ------------------------------------------------------------------ hook + activation
def apply_attributes(players):
    """mod_ratings.load() hook: merge the approved attribute overrides into the freshly loaded card rows."""
    for pid, attrs in _ATTRS.items():
        row = players.get(pid)
        if row:
            row['attributes'] = {**row['attributes'], **attrs}


def _has(pid):
    return pid in _ATTRS or pid in _TIERS or pid in _POS or pid in _COACH


# ---- 教练卡 (2026-11-20, user: coaches get suggestions too; tier only, the starters' penalty follows the tier)
def is_coach(pid):
    return pid in coach_cards.BY_ID


def _coach_tier(cid):
    return coach_cards.BY_ID[cid]['tier']


def _set_coach(cid, tier, updated):
    """Make `tier` the coach's override (None: back to coaches.json) and apply it to coaches.BY_ID."""
    _COACH.pop(cid, None)
    _S['updated'].pop(cid, None)
    if tier:
        _COACH[cid] = tier
        _S['updated'][cid] = updated
    coach_cards.BY_ID[cid]['tier'] = tier or _S['coach_base'].get(cid, coach_cards.BY_ID[cid]['tier'])
    for fn in _S['on_change']:
        fn([cid])


def card_name(pid):
    if is_coach(pid):
        return coach_cards.BY_ID[pid]['name'] + '（教练）'
    return _S['by_id'].get(pid, {}).get('name', pid)


def _pen(tier):
    v = coach_cards.PENALTY.get(tier, 0)
    return '不扣' if not v else f'-{v:g}'


def init(store, players, admins_path=None, on_change=None):
    """Load the overrides from the league DB and apply them (called once, when the web server starts)."""
    _S.update(store=store, by_id={p['id']: p for p in players}, legend={p['id'] for p in players if p.get('pool') == 'legend'},
              admins_path=Path(admins_path) if admins_path else None)
    if on_change:
        _S['on_change'].append(on_change)
    # grades as built by LeagueStore (no overrides yet): the baseline a reverted card returns to
    _S['base'] = {k: copy.deepcopy(getattr(store, k)) for k in ('tiers', 'positions', 'fit')}
    with store.connect() as db:
        migrate(db)
        rows = db.execute('SELECT pid,tier,attrs,pos,updated FROM card_overrides').fetchall()
    _ATTRS.clear(); _TIERS.clear(); _POS.clear(); _COACH.clear(); _S['updated'].clear()
    _S['coach_base'] = {c['id']: c['tier'] for c in coach_cards._load()}   # coaches.json, before any override
    for cid, tier in _S['coach_base'].items():
        if cid in coach_cards.BY_ID:
            coach_cards.BY_ID[cid]['tier'] = tier
    for pid, tier, attrs, pos, updated in rows:
        if is_coach(pid):
            if tier in TIERS:
                _COACH[pid] = coach_cards.BY_ID[pid]['tier'] = tier
                _S['updated'][pid] = updated
            continue
        if pid not in _S['by_id']:
            continue
        if attrs:
            _ATTRS[pid] = json.loads(attrs)
        if tier:
            _TIERS[pid] = tier
        if pos in eco.POSITIONS:
            _POS[pid] = pos
        _S['updated'][pid] = updated
    _refresh([pid for pid, *_ in rows if pid in _S['by_id']])


def _refresh(pids):
    mod_ratings.load.cache_clear()
    mod_ratings.table.cache_clear()
    for pid in pids:
        _regrade(pid)
    for fn in _S['on_change']:
        fn(pids)


def _regrade(pid):
    store, base = _S['store'], _S['base']
    if not _has(pid):   # no override: back to the startup grading
        for k in ('tiers', 'positions', 'fit'):
            if pid in base[k]:
                getattr(store, k)[pid] = copy.deepcopy(base[k][pid])
        return
    row = mod_ratings.get(pid)
    fit = {r: mod_ratings.stars(row, r) for r in eco.POSITIONS}
    pos = _POS.get(pid) or eco.main_position(row or {}, fit)
    store.fit[pid], store.positions[pid] = fit, pos
    if pid in _S['legend']:
        store.tiers[pid] = 'L'
    elif pid in _TIERS:
        store.tiers[pid] = _TIERS[pid]
    else:
        store.tiers[pid] = eco.grade_at(fit[pos], store.cuts[pos])


# ------------------------------------------------------------------ views
def admins():
    path = _S['admins_path']
    if not path:
        return frozenset()
    try:
        mtime = path.stat().st_mtime
    except OSError:
        return frozenset()
    if _S['admins'][0] != mtime:
        try:
            ids = json.loads(path.read_text(encoding='utf-8-sig')).get('admins_id') or []
        except (OSError, ValueError):
            ids = []
        _S['admins'] = (mtime, frozenset(str(i) for i in ids))
    return _S['admins'][1]


def is_admin(uid):
    return str(uid) in admins()


def _base_attrs(pid):
    raw = _base_rows().get(pid)
    return dict(raw['attributes']) if raw else None


_BASE_ROWS = {}


def _base_rows():
    if not _BASE_ROWS:
        _BASE_ROWS.update(json.loads(mod_ratings.PATH.read_text(encoding='utf8'))['players'])
    return _BASE_ROWS


def current(pid):
    """Effective tier and attributes of a card right now (a coach: its tier, no attributes)."""
    if is_coach(pid):
        return _coach_tier(pid), None
    row = mod_ratings.get(pid)
    return _S['store'].tiers.get(pid, 'C'), (dict(row['attributes']) if row else None)


def current_pos(pid):
    if is_coach(pid):
        return None
    return _S['store'].positions.get(pid, 'Entry')


def public(pid):
    """What the card page shows about an override: {'tier': [base, now], 'pos': [base, now], 'attrs': {attr: [base, now]}, 'updated'}."""
    if not _has(pid):
        return None
    if is_coach(pid):
        base, now = _S['coach_base'].get(pid), _coach_tier(pid)
        return {'tier': [base, now], 'attrs': {}, 'updated': _S['updated'].get(pid)} if base != now else None
    base_tier, now_tier = _S['base']['tiers'].get(pid), _S['store'].tiers.get(pid)
    base_pos, now_pos = _S['base']['positions'].get(pid), _S['store'].positions.get(pid)
    base = _base_attrs(pid) or {}
    out = {'attrs': {k: [base.get(k), v] for k, v in _ATTRS.get(pid, {}).items() if base.get(k) != v}, 'updated': _S['updated'].get(pid)}
    if base_tier != now_tier:
        out['tier'] = [base_tier, now_tier]
    if base_pos != now_pos:
        out['pos'] = [base_pos, now_pos]
    return out


def _name(db, gid, uid):
    row = db.execute('SELECT nickname,card FROM league_members WHERE gid=? AND uid=?', (gid, uid)).fetchone()
    return (row and (row[1] or row[0])) or uid


COLS = 'id,gid,uid,pid,tier,attrs,reason,status,created,decided,decided_by,note,applied,pos'


def _item(db, r, admin):
    sid, gid, uid, pid, tier, attrs, reason, status, created, decided, decided_by, note, applied, pos = r
    cur_tier, cur_attrs = current(pid)
    attrs = json.loads(attrs) if attrs else {}
    out = {'id': sid, 'pid': pid, 'card': card_name(pid), 'kind': 'coach' if is_coach(pid) else 'player', 'status': status, 'reason': reason, 'created': created,
           'decided': decided, 'note': note, 'mine': False,
           'tier': [cur_tier, tier] if tier else None,
           'pos': [current_pos(pid), pos] if pos else None,
           'attrs': {k: [(cur_attrs or {}).get(k), v] for k, v in attrs.items()},
           'applied': json.loads(applied) if applied else None}
    if admin and is_coach(pid):   # coach holdings (league_coach_inv); a tier change moves the penalty and the decompose value
        own = db.execute('SELECT coalesce(sum(qty),0) FROM league_coach_inv WHERE gid=? AND uid=? AND cid=?', (gid, uid, pid)).fetchone()[0]
        total = db.execute('SELECT coalesce(sum(qty),0),count(DISTINCT gid||uid) FROM league_coach_inv WHERE cid=?', (pid,)).fetchone()
        out.update(gid=gid, uid=uid, by=_name(db, gid, uid), held=own, copies=total[0], holders=total[1])
    elif admin:   # holdings: a tier change moves salary / decompose / buyout prices, so the reviewer sees who profits
        own = db.execute('SELECT coalesce(sum(qty),0) FROM league_inventory WHERE gid=? AND uid=? AND pid=?', (gid, uid, pid)).fetchone()[0]
        total = db.execute('SELECT coalesce(sum(qty),0),count(DISTINCT gid||uid) FROM league_inventory WHERE pid=?', (pid,)).fetchone()
        out.update(gid=gid, uid=uid, by=_name(db, gid, uid), held=own, copies=total[0], holders=total[1])
    return out


def state(db, gid, uid):
    admin = is_admin(uid)
    mine = [dict(_item(db, r, False), mine=True) for r in db.execute(
        f'SELECT {COLS} FROM card_suggestions WHERE gid=? AND uid=? ORDER BY id DESC LIMIT 30', (gid, uid))]
    out = {'admin': admin, 'mine': mine, 'limit': MAX_PENDING}
    if admin:
        out['queue'] = [_item(db, r, True) for r in db.execute(f"SELECT {COLS} FROM card_suggestions WHERE status='pending' ORDER BY id")]
        out['recent'] = [_item(db, r, True) for r in db.execute(
            f"SELECT {COLS} FROM card_suggestions WHERE status IN ('approved','rejected') ORDER BY decided DESC LIMIT 20")]
        out['overrides'] = [dict(public(pid) or {}, pid=pid, card=card_name(pid), kind='coach' if is_coach(pid) else 'player')
                            for pid in sorted(set(_ATTRS) | set(_TIERS) | set(_POS) | set(_COACH))]
    return out


# ------------------------------------------------------------------ actions
def _clean(pid, tier, attrs, pos=None):
    """Validate a proposal; returns (tier or None, {attr: value}, pos or None) holding only real changes."""
    if is_coach(pid):
        if attrs or pos not in (None, ''):
            raise Rejected('教练卡只能建议档位（S / A / B / C），首发扣分跟着档位走。')
        if tier not in (None, '') and tier not in TIERS:
            raise Rejected('档位只能是 S / A / B / C。')
        return (tier if tier and tier != _coach_tier(pid) else None), {}, None
    if pid not in _S['by_id']:
        raise Rejected('没有这张卡。')
    cur_tier, cur_attrs = current(pid)
    if cur_attrs is None and attrs:
        raise Rejected('这张卡没有 mod 面板数据，暂时只能建议评级和位置。')
    if tier not in (None, ''):
        if pid in _S['legend']:
            raise Rejected('传说卡固定为传说级，只能建议位置和面板。')
        if tier not in TIERS:
            raise Rejected('评级只能是 S / A / B / C。')
    tier = tier if tier and tier != cur_tier else None
    if pos not in (None, '') and pos not in eco.POSITIONS:
        raise Rejected('位置只能是 指挥 / 狙击 / 突破 / 自由人 / 辅助。')
    pos = pos if pos and pos != current_pos(pid) else None
    out = {}
    if attrs:
        if not isinstance(attrs, dict) or len(attrs) > len(mod_ratings.ATTRS):
            raise Rejected('面板数据无效。')
        for k, v in attrs.items():
            if k not in mod_ratings.ATTRS:
                raise Rejected(f'未知属性 {k}。')
            if isinstance(v, bool) or not isinstance(v, (int, float)) or v != int(v) or not ATTR_MIN <= v <= ATTR_MAX:
                raise Rejected(f'{mod_ratings.ATTR_ZH.get(k, k)} 必须是 {ATTR_MIN}–{ATTR_MAX} 的整数。')
            if float(v) != float(cur_attrs.get(k, 10.)):
                out[k] = float(v)
    return tier, out, pos


def submit(db, gid, uid, pid, tier=None, attrs=None, reason='', pos=None):
    reason = (reason or '').strip()
    if not REASON_MIN <= len(reason) <= REASON_MAX:
        raise Rejected(f'请写明理由（{REASON_MIN}–{REASON_MAX} 字）。')
    tier, attrs, pos = _clean(pid, tier, attrs, pos)
    if not tier and not attrs and not pos:
        raise Rejected('没有改动：评级、位置和面板都和现在一样。')
    now = time.time()
    a = json.dumps(attrs) if attrs else None
    old = db.execute("SELECT id FROM card_suggestions WHERE uid=? AND gid=? AND pid=? AND status='pending'", (uid, gid, pid)).fetchone()
    if old:   # one open suggestion per card and manager: a new one replaces it
        db.execute('UPDATE card_suggestions SET tier=?,attrs=?,pos=?,reason=?,created=? WHERE id=?', (tier, a, pos, reason, now, old[0]))
        return {'id': old[0], 'replaced': True}
    n = db.execute("SELECT count(*) FROM card_suggestions WHERE uid=? AND status='pending'", (uid,)).fetchone()[0]
    if n >= MAX_PENDING:
        raise Rejected(f'你已有 {n} 条建议在等待审核，处理后再提交新的。')
    cur = db.execute('INSERT INTO card_suggestions(gid,uid,pid,tier,attrs,pos,reason,created) VALUES(?,?,?,?,?,?,?,?)',
                     (gid, uid, pid, tier, a, pos, reason, now))
    return {'id': cur.lastrowid, 'replaced': False}


def withdraw(db, gid, uid, sid):
    n = db.execute("UPDATE card_suggestions SET status='withdrawn',decided=? WHERE id=? AND gid=? AND uid=? AND status='pending'",
                   (time.time(), sid, gid, uid)).rowcount
    if not n:
        raise Rejected('这条建议已处理或不存在。')
    return {'ok': True}


def _require_admin(uid):
    if not is_admin(uid):
        raise PermissionError('只有机器人管理员可以审核建议。')


def decide(db, uid, sid, approve, tier=None, attrs=None, note='', edited=False, pos=None):
    """Approve (optionally with the admin's own edits) or reject a pending suggestion. Returns the changed pid list."""
    _require_admin(uid)
    row = db.execute("SELECT pid,tier,attrs,pos FROM card_suggestions WHERE id=? AND status='pending'", (sid,)).fetchone()
    if not row:
        raise Rejected('这条建议已处理或不存在。')
    pid = row[0]
    note = (note or '').strip()[:REASON_MAX]
    now = time.time()
    if not approve:
        db.execute("UPDATE card_suggestions SET status='rejected',decided=?,decided_by=?,note=? WHERE id=?", (now, uid, note, sid))
        return []
    if not edited:
        tier, attrs, pos = row[1], json.loads(row[2]) if row[2] else {}, row[3]
    tier, attrs, pos = _clean(pid, tier, attrs, pos)
    applied = _apply(db, pid, tier, attrs, pos, now, uid, sid)
    db.execute("UPDATE card_suggestions SET status='approved',decided=?,decided_by=?,note=?,applied=? WHERE id=?",
               (now, uid, note, json.dumps(applied), sid))
    gid, by = db.execute('SELECT gid,uid FROM card_suggestions WHERE id=?', (sid,)).fetchone()
    if is_coach(pid):
        a, b = applied['tier']
        _announce(gid, f'【教练调整】管理员采纳了 {_name(db, gid, by)} 的建议：教练 {coach_cards.BY_ID[pid]["name"]} 档位 {a}→{b}，'
                       f'上阵时首发每项属性 {_pen(a)}→{_pen(b)}。新开的比赛和抽卡按新档位生效。')
        return [pid]
    _announce(gid, f'【卡牌调整】管理员采纳了 {_name(db, gid, by)} 的建议：{_S["by_id"][pid]["name"]} ' + describe(applied) + '。新比赛和抽卡已按新数据生效。')
    return [pid]


def _apply(db, pid, tier, attrs, pos, now, by, sid=None):
    """Merge a cleaned change into the card's override, apply it (raises Rejected and rolls back if the draw pool
    would break) and store it. Returns the applied diff {'tier': [old, new], 'pos': [old, new], 'attrs': {k: [old, new]}}."""
    if is_coach(pid):
        applied = {'tier': [_coach_tier(pid), tier] if tier else None, 'pos': None, 'attrs': {}}
        new_tier = tier or _COACH.get(pid)
        if new_tier == _S['coach_base'].get(pid):
            new_tier = None
        _set_coach(pid, new_tier, now)
        if new_tier:
            db.execute('INSERT OR REPLACE INTO card_overrides(pid,tier,attrs,pos,updated,by,suggestion) VALUES(?,?,?,?,?,?,?)',
                       (pid, new_tier, None, None, now, by, sid))
        else:
            db.execute('DELETE FROM card_overrides WHERE pid=?', (pid,))
        return applied
    cur_tier, cur_attrs = current(pid)
    applied = {'tier': [cur_tier, tier] if tier else None, 'pos': [current_pos(pid), pos] if pos else None,
               'attrs': {k: [cur_attrs.get(k), v] for k, v in attrs.items()}}
    base = _base_attrs(pid) or {}
    new_attrs = {k: v for k, v in dict(_ATTRS.get(pid, {}), **attrs).items() if float(base.get(k, -1)) != v}   # back at base: no override
    new_pos = pos or _POS.get(pid)
    if new_pos and new_pos == _S['base']['positions'].get(pid):
        new_pos = None
    new_tier = tier or _TIERS.get(pid)
    if new_tier and new_tier == _S['base']['tiers'].get(pid) and not new_attrs and not new_pos:
        new_tier = None
    _set(pid, new_tier, new_attrs, new_pos, now)
    if new_attrs or new_tier or new_pos:
        db.execute('INSERT OR REPLACE INTO card_overrides(pid,tier,attrs,pos,updated,by,suggestion) VALUES(?,?,?,?,?,?,?)',
                   (pid, new_tier, json.dumps(new_attrs) if new_attrs else None, new_pos, now, by, sid))
    else:
        db.execute('DELETE FROM card_overrides WHERE pid=?', (pid,))
    return applied


def admin_set(db, uid, pid, tier=None, attrs=None, pos=None):
    """Direct admin adjustment without a suggestion (same rules and storage as an approved suggestion)."""
    _require_admin(uid)
    tier, attrs, pos = _clean(pid, tier, attrs, pos)
    if not tier and not attrs and not pos:
        raise Rejected('没有改动。')
    return _apply(db, pid, tier, attrs, pos, time.time(), uid)


def describe(applied):
    """'评级 B→A，位置 辅助→自由人，步枪 15→17' from an applied/diff record."""
    parts = []
    if applied.get('tier'):
        parts.append('评级 %s→%s' % tuple(applied['tier']))
    if applied.get('pos'):
        parts.append('位置 %s→%s' % tuple(eco.POSITION_ZH.get(p, p) for p in applied['pos']))
    for k, (a, b) in (applied.get('attrs') or {}).items():
        parts.append('%s %s→%s' % (mod_ratings.ATTR_ZH.get(k, k), _num(a), _num(b)))
    return '，'.join(parts) or '无改动'


def _num(v):
    return '—' if v is None else str(int(v)) if float(v).is_integer() else str(v)


def _announce(gid, text):
    try:
        from . import gacha_web   # main.py posts gacha_web.ANNOUNCE lines to the group
        gacha_web.ANNOUNCE.append((gid, text))
    except Exception:   # announcements are best effort
        pass


def revert(db, uid, pid):
    _require_admin(uid)
    if not db.execute('SELECT 1 FROM card_overrides WHERE pid=?', (pid,)).fetchone():
        raise Rejected('这张卡没有调整记录。')
    if is_coach(pid):
        _set_coach(pid, None, None)
        db.execute('DELETE FROM card_overrides WHERE pid=?', (pid,))
        return [pid]
    _set(pid, None, {}, None, None)   # raises (and keeps the override) if the draw pool would break
    db.execute('DELETE FROM card_overrides WHERE pid=?', (pid,))
    return [pid]


def _pool_problem():
    """The draw picks a tier first and then a card of that tier in the draw pool (league.draw); an empty tier would
    fall back to the whole pool, so every S/A/B/C tier must keep cards there, and S at least MIN_S.  Every lineup
    position also keeps at least one legend card."""
    store = _S['store']
    pool = [p['id'] for p in getattr(store, 'drawable', []) if p['id'] not in _S['legend']]
    if not pool:
        return None
    n = {t: sum(1 for pid in pool if store.tiers.get(pid) == t) for t in TIERS}
    empty = [t for t in TIERS if not n[t]]
    if empty:
        return f'这样改会让卡池里的 {"/".join(empty)} 档没有卡，抽卡会出错，不能批准。'
    if n['S'] < MIN_S:
        return f'这样改后卡池 S 档只剩 {n["S"]} 张（至少要 {MIN_S} 张），不能批准。'
    if _S['legend']:
        bare = [p for p in eco.POSITIONS if not any(store.positions.get(pid) == p for pid in _S['legend'])]
        if bare:
            return '这样改后 ' + '/'.join(eco.POSITION_ZH[p] for p in bare) + ' 位置没有传说卡了，不能批准。'
    return None


def _set(pid, tier, attrs, pos, updated):
    """Make (tier, attrs, pos) the card's override and apply it; rolls back and raises Rejected if the pool breaks."""
    saved = (_TIERS.get(pid), _ATTRS.get(pid), _POS.get(pid), _S['updated'].get(pid))

    def put(t, a, p, u):
        _ATTRS.pop(pid, None); _TIERS.pop(pid, None); _POS.pop(pid, None); _S['updated'].pop(pid, None)
        if a:
            _ATTRS[pid] = a
        if t:
            _TIERS[pid] = t
        if p:
            _POS[pid] = p
        if a or t or p:
            _S['updated'][pid] = u
        mod_ratings.load.cache_clear()
        mod_ratings.table.cache_clear()
        _regrade(pid)
    put(tier, attrs, pos, updated)
    problem = _pool_problem()
    if problem:
        put(*saved)
        raise Rejected(problem)
    for fn in _S['on_change']:
        fn([pid])


def pending_count(db):
    return db.execute("SELECT count(*) FROM card_suggestions WHERE status='pending'").fetchone()[0]
