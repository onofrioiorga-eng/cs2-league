"""Position training on individual card copies. One integer point is one credited map."""
import json
import math
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import card_overrides, card_versions, economy, mod_ratings
from .emquick import players as ratings

SCALE = 400
LEGEND_SCALE = 800
LEGEND_BUDGET = 96
LEGEND_ATTRIBUTE_GAIN = 4.0
WEEK_LIMIT = 40
PRACTICE_LIMIT = 6
NEXT = {'C': 'B', 'B': 'A', 'A': 'S'}
BEIJING = timezone(timedelta(hours=8))
ROLES = economy.POSITIONS
CARDS = {role: mod_ratings._position_card(role) for role in ROLES}
TRAINED = {role: tuple(k for k, _ in ratings._WIDX[ratings.role_of(card)]) for role, card in CARDS.items()}
# iamgri potentials.csv, unique (db_nick, birth) matches; differences <= 0.10 always use the tier floor.
POTENTIAL = json.loads(Path(__file__).with_name('training-potential.json').read_text(encoding='utf8'))
SCHEMA = '''
CREATE TABLE IF NOT EXISTS player_training_limits(tier TEXT, role TEXT, stars REAL NOT NULL, PRIMARY KEY(tier,role));
CREATE TABLE IF NOT EXISTS player_training_maps(mid INTEGER, map_index INTEGER, PRIMARY KEY(mid,map_index)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS player_training(gid TEXT,uid TEXT,pid TEXT,role TEXT,day INTEGER,
  points INTEGER NOT NULL,practice INTEGER NOT NULL,PRIMARY KEY(gid,uid,pid,role,day)) WITHOUT ROWID;
'''


def limits(store):
    floors = {}
    for card in store.drawable:
        pid = card['id']
        tier, role = store.tier(pid), store.position(pid)
        if tier in NEXT.values():
            key = (tier, role)
            floors[key] = min(floors.get(key, 5), store.lineup_fit(pid)[role])
    # A missing next-tier reference closes that slot until a new season supplies a reference.
    return {(tier, role): min(5, round(floors[upper, role] + .02, 2)) if (upper, role) in floors else 0
            for tier, upper in NEXT.items() for role in ROLES}


def season_start(store):
    """Freeze the tier lines once, after all admin overrides have loaded."""
    with store.connect() as db:
        db.execute('BEGIN IMMEDIATE')
        rows = db.execute('SELECT tier,role,stars FROM player_training_limits').fetchall()
        if not rows:
            rows = [(tier, role, cap) for (tier, role), cap in limits(store).items()]
            db.executemany('INSERT INTO player_training_limits VALUES(?,?,?)', rows)
        store.training_limits = {(tier, role): cap for tier, role, cap in rows}
    store.training_plans.clear()


def score(role, attrs):
    fn = ratings.as_igl if role == 'IGL' else ratings.stars_of
    return fn(CARDS[role], attrs) / 4


def raised(role, attrs, amount):
    return {**attrs, **{k: min(20., attrs[k] + amount) for k in TRAINED[role]}}


def plan(store, pid):
    tier = store.tier(pid)
    if tier not in ('L', 'S', 'A', 'B', 'C') or pid not in store.by_id:
        return None
    # The override code replaces the fit dict on every edit, including position / attributes / tier.
    fit = store.fit.get(pid)
    cached = store.training_plans.get(pid)
    if cached and cached[0] is fit and cached[1] == tier:
        return cached[2]
    base = store.lineup_fit(pid)
    if not base:
        return None
    attrs = mod_ratings.attributes(pid)
    if tier == 'L':
        caps = {}
        for role in ROLES:
            ceiling = min(5., score(role, raised(role, attrs, LEGEND_ATTRIBUTE_GAIN)))
            available = math.floor((ceiling - base[role]) * LEGEND_SCALE + 1e-8)
            maps = max(0, min(LEGEND_BUDGET, available))
            caps[role] = base[role] + maps / LEGEND_SCALE
        result = dict(base=base, caps=caps, budget=LEGEND_BUDGET, scale=LEGEND_SCALE,
                      max_attribute_gain=LEGEND_ATTRIBUTE_GAIN)
    else:
        lo, hi = (10, 20) if tier == 'S' else (15, 30)
        potential = 0 if pid in card_overrides._POS else POTENTIAL.get(pid, 0)
        budget = 4 * max(lo, min(hi, potential))
        caps = {role: store.training_limits.get((tier, role), 5) for role in ROLES}
        # The gun adjustment can keep a caller below five even with all trainable stats at 20.
        caps['IGL'] = min(caps['IGL'], round(score('IGL', raised('IGL', attrs, 20)), 2))
        result = dict(base=base, caps=caps, budget=budget, scale=SCALE)
    store.training_plans[pid] = (fit, tier, result)
    return result


def room(profile, role):
    return max(0, round((profile['caps'][role] - profile['base'][role]) * profile['scale']))


def lineup_progress(store, db, gid, uid, lineup):
    progress = read(db, gid, uid).get(uid, {})
    return lineup_slots(store, lineup, progress)


def lineup_slots(store, lineup, progress):
    slots = {}
    for role, pid in lineup.items():
        profile = plan(store, pid)
        if profile is None:
            continue
        player = progress.get(pid, {})
        capacity = room(profile, role)
        # Each position has its own scale. Points earned at another position never light these stars.
        target = min(profile['budget'], capacity)
        settled = min(capacity, player.get('roles', {}).get(role, 0))
        pending = player.get('pending', {}).get(role, 0)
        stars = min(3, 3 * settled // target) if target else 0
        slots[role] = {
            'rating': profile['base'][role] + settled / profile['scale'],
            'target': target, 'settled': settled, 'pending': pending, 'stars': stars,
            'legend': store.tier(pid) == 'L',
        }
    return slots


def training_text(slot):
    if not slot['target']:
        return ('本位已达巅峰' if slot.get('legend') else '本位无可练涨幅'), ''
    stars = slot['stars']
    detail = f"已结 {slot['settled']}/{slot['target']} 图"
    if slot['pending']:
        detail += f" · 待结 {slot['pending']} 图"
    return '培养 ' + '★' * stars + '☆' * (3 - stars), detail


def version_label(store,pid,card):
    if not card['roles'] and not card['pending']:
        return '普通副本'
    profile=plan(store,pid)
    labels=[]
    for role in ROLES:
        points=card['roles'].get(role,0)
        pending=card['pending'].get(role,0)
        if points or pending:
            target=min(profile['budget'],room(profile,role)) if profile else 0
            stars=min(3,points*3//target) if target else 0
            labels.append(f"{economy.POSITION_ZH[role]} {stars}星（已结{points}图"+(f'，待结{pending}图' if pending else '')+'）')
    return '培养版 · '+' / '.join(labels)


def public_versions(store,pid,copies):
    return [dict(v,label=version_label(store,pid,v)) for v in copies]


def boosted(profile, role, attrs, points):
    points = min(points, room(profile, role))
    if not points:
        return attrs
    raw = score(role, attrs)
    # Fade the panel's rounding difference over the first 0.01 star.
    base = profile['base'][role]
    gain = points / profile['scale']
    target = min(profile['caps'][role], base + gain + (raw - base) * max(0, 1 - gain * 100))
    low, high = 0., profile.get('max_attribute_gain', 20.)
    for _ in range(28):
        mid = (low + high) / 2
        if score(role, raised(role, attrs, mid)) < target:
            low = mid
        else:
            high = mid
    return raised(role, attrs, high)


def manager_totals(db, gid, uid=None, now=None):
    """Bulk progress for a group or manager. Historical progress survives both calendar resets."""
    day = datetime.fromtimestamp(time.time() if now is None else now, BEIJING).date()
    today = day.toordinal()
    monday = today - day.weekday()
    where = 'gid=?' if uid is None else 'gid=? AND uid=?'
    bind = (gid,) if uid is None else (gid, uid)
    out = {}
    for owner, pid, role, settled, pending, weekly, practice in db.execute(f'''
        SELECT uid,pid,role,sum(CASE WHEN day<? THEN points ELSE 0 END),
               sum(CASE WHEN day=? THEN points ELSE 0 END),sum(CASE WHEN day BETWEEN ? AND ? THEN points ELSE 0 END),
               sum(CASE WHEN day=? THEN practice ELSE 0 END)
        FROM player_training WHERE {where} AND day<=? GROUP BY uid,pid,role''',
            (today, today, monday, monday+6, today, *bind, today)):
        p = out.setdefault(owner, {}).setdefault(pid, {'roles': {}, 'pending': {}, 'week': 0, 'practice': 0})
        if settled:
            p['roles'][role] = settled
        if pending:
            p['pending'][role] = pending
        p['week'] += weekly
        p['practice'] += practice
    return out


def read(db, gid, uid=None, now=None, versions=None):
    versions = card_versions.cards(db,gid,uid,now) if versions is None else versions
    quotas = manager_totals(db,gid,uid,now)
    out = {}
    for owner, inventory in versions.items():
        for pid, copies in inventory.items():
            card = copies[0]
            quota = quotas.get(owner,{}).get(pid,{})
            if not card['active']:
                continue
            if card['roles'] or card['pending'] or quota.get('week') or quota.get('practice'):
                out.setdefault(owner,{})[pid] = dict(roles=card['roles'],pending=card['pending'],
                    week=max(card['week'],quota.get('week',0)),practice=max(card['practice'],quota.get('practice',0)))
    return out


def apply(store, db, gid, uid, roster, now):
    versions = card_versions.cards(db,gid,uid,now).get(uid,{})
    for p in roster:
        role, pid = p['role'], p['id']
        copies = versions.get(pid,[])
        if not copies or not copies[0]['active'] or not p.get('training_owned'):
            continue
        card = copies[0]
        p['training_copy'] = card['id']
        points = card['roles'].get(role, 0)
        if points and p.get('training_owned'):
            profile = plan(store, pid)
            if profile:
                p['attributes'] = boosted(profile, role, p['attributes'], points)


def attribute_preview(store, db, gid, uid, pid):
    profile = plan(store, pid)
    if not profile or not db.execute('SELECT 1 FROM league_inventory WHERE gid=? AND uid=? AND pid=?',
                                     (gid, uid, pid)).fetchone():
        return None
    progress = read(db, gid, uid).get(uid, {}).get(pid, {})
    attrs = mod_ratings.attributes(pid)
    out = {}
    for role in ROLES:
        points = progress.get('roles', {}).get(role, 0)
        pending = progress.get('pending', {}).get(role, 0)
        current = boosted(profile, role, attrs, points)
        after = boosted(profile, role, attrs, points + pending) if pending else current
        out[role] = [[mod_ratings.ATTR_ZH[k], attrs[k], round(current[k], 3), round(after[k], 3)]
                     for k in TRAINED[role]]
    return out



RESET_FEES = {'L': 500_000, 'S': 500_000, 'A': 200_000, 'B': 50_000, 'C': 10_000}
_UNQUOTED = object()


def reset(store, gid, uid, cid, expected, nonce, youth=False, *, quoted_fee=_UNQUOTED):
    """Erase one copy's growth; preserve maps already charged against this week and day."""
    from . import academy
    if type(cid) is not int or not 0 < cid < 2**63 or type(expected) is not int or expected <= 0:
        raise ValueError('请选择已有培养进度的卡牌版本。')
    if not isinstance(nonce,str) or len(nonce)!=32 or any(c not in '0123456789abcdef' for c in nonce):
        raise ValueError('请求编号无效，请刷新后重试。')
    scope = academy.PREFIX + gid if youth else gid
    ref = f'{cid}:{nonce}'
    with store.connect() as db:
        db.execute('BEGIN IMMEDIATE')
        if db.execute("SELECT 1 FROM league_ledger WHERE gid=? AND uid=? AND kind='training_reset' AND ref=?",
                      (gid,uid,ref)).fetchone():
            return
        row = db.execute('SELECT pid FROM player_copies WHERE id=? AND gid=? AND uid=?',(cid,scope,uid)).fetchone()
        if not row:
            raise ValueError('这张卡已不在你的仓库。')
        if db.execute('SELECT 1 FROM open_copy_listings WHERE copy_id=?',(cid,)).fetchone():
            raise ValueError('该版本正在挂牌，请先撤单。')
        if db.execute("SELECT 1 FROM swap_copies c JOIN league_swaps s ON s.id=c.sid WHERE s.status='open' AND s.expires>? AND (c.offered_id=? OR c.wanted_id=?)",
                      (time.time(),cid,cid)).fetchone():
            raise ValueError('该版本有待处理的换卡报价，请先处理。')
        fielded = db.execute('SELECT 1 FROM league_lineup WHERE gid=? AND uid=? AND pid=?',(scope,uid,row[0])).fetchone()
        if fielded and card_versions.selected(db,scope,uid,row[0])==cid:
            store._match_free(db,scope,uid)
        if academy.event_locked(db,scope,uid,cid):
            raise ValueError('该卡正在参加赛事，结算后可洗点。')
        points = db.execute('SELECT coalesce(sum(points),0) FROM copy_training WHERE id=?',(cid,)).fetchone()[0]
        if points!=expected:
            raise ValueError('培养进度已变动，请刷新后重新确认。')
        fee = RESET_FEES.get(store.tier(row[0]))
        if fee is None:
            raise ValueError('该品质的卡牌无法洗点。')
        if quoted_fee is not _UNQUOTED and (type(quoted_fee) is not int or quoted_fee != fee):
            raise ValueError('洗点费用已变动，请刷新后重新确认。')
        balance, held = store._funds(db,gid,uid)
        if balance-held < fee:
            raise ValueError(f'洗点需要 {fee // 10_000} 万可用资金。')
        now = time.time()
        today = datetime.fromtimestamp(now,BEIJING).date()
        monday = today.toordinal()-today.weekday()
        db.execute('DELETE FROM copy_spent_maps WHERE id=? AND day<?',(cid,monday))
        db.execute('''INSERT INTO copy_spent_maps(id,day,points,practice)
                      SELECT id,day,sum(points),sum(practice) FROM copy_training WHERE id=? AND day>=? GROUP BY id,day
                      ON CONFLICT(id,day) DO UPDATE SET points=points+excluded.points,practice=practice+excluded.practice''',
                   (cid,monday))
        db.execute('DELETE FROM copy_training WHERE id=?',(cid,))
        db.execute("INSERT INTO league_ledger(gid,uid,delta,kind,ref,created) VALUES(?,?,?,'training_reset',?,?)",
                   (gid,uid,-fee,ref,now))
        db.execute('UPDATE league_wallet SET balance=balance-? WHERE gid=? AND uid=?',(fee,gid,uid))


def credit(store, db, match, indices, now):
    """Called inside the same write transaction that commits the map or publishes the series."""
    mode = match['mode']
    if mode not in ('academy_friendly', 'friendly', 'ranked', 'training', 'world', 'tourney'):
        return
    owners = match['tourney']['uids'] if mode == 'tourney' else match['uids']
    if not any(owners):
        return
    count = sum(db.execute('INSERT OR IGNORE INTO player_training_maps VALUES(?,?)',
                           (match['id'], index)).rowcount for index in indices)
    if not count:
        return
    gid = match.get('roster_gid', match['gid'])
    day = datetime.fromtimestamp(now, BEIJING).date().toordinal()
    practice = mode in ('training', 'world')
    sides = match.get('side_gids')           # a friendly of a main team against an unlimited academy team
    for side, (uid, roster) in enumerate(zip(owners, match['rosters'])):
        if not uid:
            continue
        gid = sides[side] if sides else match.get('roster_gid', match['gid'])
        quotas = manager_totals(db,gid,uid,now).get(uid,{})
        versions = card_versions.cards(db,gid,uid,now).get(uid,{})
        for player in roster:
            if player.get('temporary') or not player.get('training_owned'):
                continue
            pid, role = player['id'].split('~')[0], player['role']
            profile = plan(store, pid)
            if not profile:
                continue
            copies = versions.get(pid,[])
            cid = player.get('training_copy')
            p = next((v for v in copies if v['id']==cid),None) if cid else next(iter(copies),None)
            if not p or p['listing']:
                continue
            quota = quotas.get(pid,{})
            earned = p.get('roles', {})
            pending = p.get('pending', {})
            gain = min(count, WEEK_LIMIT - max(p['week'],quota.get('week',0)),
                       profile['budget'] - sum(earned.values()) - sum(pending.values()),
                       room(profile, role) - earned.get(role, 0) - pending.get(role, 0))
            if practice:
                gain = min(gain, PRACTICE_LIMIT - max(p['practice'],quota.get('practice',0)))
            if gain > 0:
                db.execute('''INSERT INTO copy_training VALUES(?,?,?,?,?)
                    ON CONFLICT(id,role,day) DO UPDATE SET points=points+excluded.points,practice=practice+excluded.practice''',
                    (p['id'],role,day,gain,gain if practice else 0))
                db.execute('''INSERT INTO player_training VALUES(?,?,?,?,?,?,?)
                    ON CONFLICT(gid,uid,pid,role,day) DO UPDATE SET
                    points=points+excluded.points,practice=practice+excluded.practice''',
                    (gid, uid, pid, role, day, gain, gain if practice else 0))
