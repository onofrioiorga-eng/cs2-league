"""Direct offers to trade one player or coach card and cash for another manager's card."""
import time

from . import academy, anti_alt, card_versions, card_origins, coaches, economy as eco, inbox
from . import teams as team_profiles

SCHEMA = """
CREATE TABLE IF NOT EXISTS league_swaps(
    id INTEGER PRIMARY KEY, gid TEXT NOT NULL, sender TEXT NOT NULL, recipient TEXT NOT NULL,
    offered TEXT NOT NULL, wanted TEXT NOT NULL, cash INTEGER NOT NULL CHECK(cash>=0),
    created REAL NOT NULL, expires REAL NOT NULL, status TEXT NOT NULL DEFAULT 'open',
    closed REAL, equivalent INTEGER, CHECK(sender<>recipient), CHECK(offered<>wanted));
CREATE INDEX IF NOT EXISTS league_swaps_sender ON league_swaps(gid,sender,status,expires);
CREATE INDEX IF NOT EXISTS league_swaps_recipient ON league_swaps(gid,recipient,status,expires);
CREATE TABLE IF NOT EXISTS swap_copies(sid INTEGER PRIMARY KEY,offered_id INTEGER,wanted_id INTEGER,
    offered_label TEXT,wanted_label TEXT);
CREATE TABLE IF NOT EXISTS swap_starters(sid INTEGER PRIMARY KEY,offered INTEGER NOT NULL,wanted INTEGER NOT NULL);
CREATE INDEX IF NOT EXISTS swap_offered_copy ON swap_copies(offered_id);
CREATE INDEX IF NOT EXISTS swap_wanted_copy ON swap_copies(wanted_id);
CREATE VIEW IF NOT EXISTS league_trade_values AS
 SELECT gid,seller,buyer,pid,amount,created FROM league_trades
 UNION ALL
 SELECT gid,recipient,sender,wanted,equivalent,closed FROM league_swaps WHERE status='accepted';
"""


def describe(store, offered, wanted, cash):
    from .league import money
    return f'{store.tag(offered)} ×1 + {money(cash)}，换 {store.tag(wanted)} ×1'


def resolve_card(store, name):
    from .dream_team import resolve_player
    if name.startswith(('教练 ', '教练:', '教练：')):
        return coaches.resolve(name[3:].strip())['id']
    if name in coaches.BY_ID:
        return name
    try:
        return resolve_player(name, store.players)['id']
    except ValueError as exc:
        try:return coaches.resolve(name)['id']
        except ValueError:raise exc


def spare_coaches(db, gid):
    """Available coach types for the swap form, excluding fielded and listed units."""
    result = {}
    for uid, cid, spare in db.execute("""
        SELECT i.uid,i.cid,i.qty-(p.cid IS NOT NULL)-(
            SELECT count(*) FROM league_listings l WHERE l.gid=i.gid AND l.seller=i.uid AND l.pid=i.cid AND l.status='open')
        FROM league_coach_inv i LEFT JOIN league_coach_pick p ON p.gid=i.gid AND p.uid=i.uid AND p.cid=i.cid
        WHERE i.gid=? ORDER BY i.uid,i.cid""",(gid,)):
        if spare > 0 and cid in coaches.BY_ID:
            result.setdefault(uid,[]).append({'pid':cid,'spare':spare})
    return result


def minimum_cash(offered_tier, wanted_tier):
    if eco.TIERS.index(offered_tier) < eco.TIERS.index(wanted_tier):
        raise ValueError(f'{eco.TIER_ZH[offered_tier]} 换 {eco.TIER_ZH[wanted_tier]} 属于高档换低档，无法报价。请由持低档卡的经理发起并补差价。')
    return eco.PRICE_BAND[wanted_tier][0] - eco.PRICE_BAND[offered_tier][0]


def validate(store, db, gid, sender, recipient, offered, wanted, cash, offered_copy=None, wanted_copy=None):
    from .league import money
    offered_tier, wanted_tier = store.tier(offered), store.tier(wanted)
    minimum = minimum_cash(offered_tier, wanted_tier)
    if cash < minimum:
        raise ValueError(f'{eco.TIER_ZH[offered_tier]} 换 {eco.TIER_ZH[wanted_tier]} 至少补款 {money(minimum)}'
                         f'（两档市场底价 {money(eco.PRICE_BAND[wanted_tier][0])} − {money(eco.PRICE_BAND[offered_tier][0])}）。')
    ids = []
    for uid, pid, cid in ((sender, offered, offered_copy), (recipient, wanted, wanted_copy)):
        if not db.execute('SELECT 1 FROM league_members WHERE gid=? AND uid=? AND active<>0',
                          (gid, uid)).fetchone():
            raise ValueError('双方都须是本群经理。')
        if pid in coaches.BY_ID:
            if store._spare(db, gid, uid, pid) < 1:
                raise ValueError(f'QQ {uid} 没有可交换的闲置教练 {store.tag(pid)}。')
            if cid is not None:raise ValueError('教练卡没有培养版本，请清除版本号。')
            ids.append(None)
        else:
            ids.append(card_versions.available(db,gid,uid,pid,cid,allow_fielded=True,allow_listed=True))
    balance, held = store._funds(db, gid, sender)
    if cash > balance - held:
        raise ValueError('发起方的可用资金不足以支付补款。')
    equivalent = anti_alt.FAIR[offered_tier] + cash
    store.band(wanted, equivalent, '换卡总报价（付出卡的参考价加补款）')
    anti_alt.check_trade(db, gid, recipient, sender, wanted, equivalent, store.tier)
    return equivalent, *ids


def propose(store, gid, sender, recipient, offered, wanted, cash, offered_copy=None, wanted_copy=None, *, listing_id=None):
    if sender == recipient or offered == wanted:
        raise ValueError('请选择另一位经理和两张不同的卡牌。')
    if any(not isinstance(pid,str) or (pid not in store.by_id and pid not in coaches.BY_ID) for pid in (offered,wanted)):
        raise ValueError('请选择有效的选手卡或教练卡。')
    if type(cash) is not int or not 0 <= cash <= 10**12:
        raise ValueError('补款须为非负整数游戏币。')
    with store.connect() as db:
        db.execute('BEGIN IMMEDIATE')
        now = time.time()
        if listing_id is not None:
            if type(listing_id) is not int or not 0 < listing_id < 2**63:
                raise ValueError('挂牌编号无效。')
            listing = db.execute('''SELECT l.seller,l.pid,c.copy_id FROM league_listings l JOIN copy_listings c ON c.lid=l.id
                WHERE l.id=? AND l.gid=? AND l.status='open' ''',(listing_id,gid)).fetchone()
            if not listing or tuple(listing) not in ((recipient,wanted,wanted_copy),(sender,offered,offered_copy)):
                raise ValueError('这条选手挂牌已结束或版本已变更，请刷新市场。')
        _, give, take = validate(store, db, gid, sender, recipient, offered, wanted, cash, offered_copy, wanted_copy)
        sides = ((sender, offered, give), (recipient, wanted, take))
        starters = tuple(cid is not None and cid == card_versions.fielded_copy(db,gid,uid,pid)
                         for uid, pid, cid in sides)
        params = (gid, sender, recipient, offered, wanted, cash)
        existing = db.execute("""SELECT id FROM league_swaps JOIN swap_copies ON swap_copies.sid=id
                              LEFT JOIN swap_starters f ON f.sid=id
                              WHERE gid=? AND sender=? AND recipient=? AND league_swaps.offered=? AND league_swaps.wanted=? AND cash=?
                              AND status='open' AND expires>? AND offered_id IS ? AND wanted_id IS ?
                              AND coalesce(f.offered,0)=? AND coalesce(f.wanted,0)=?""",
                              (*params, now, give, take, *starters)).fetchone()
        if existing:
            return existing[0]
        sid = db.execute("""INSERT INTO league_swaps(gid,sender,recipient,offered,wanted,cash,created,expires)
                          VALUES(?,?,?,?,?,?,?,?)""", (*params, now, now + 7 * 86400)).lastrowid
        from .player_training import version_label
        labels = []
        for (uid, pid, cid), fielded in zip(sides, starters):
            if pid in coaches.BY_ID:
                labels.append(None)
                continue
            card = next(c for c in card_versions.cards(db,gid,uid)[uid][pid] if c['id']==cid)
            origin = f" · 报价时挂牌 #{card['listing']}" if card['listing'] else ' · 报价时首发' if fielded else ''
            labels.append(f'#{cid} '+version_label(store,pid,card)+origin)
        db.execute('INSERT INTO swap_copies VALUES(?,?,?,?,?)',(sid,give,take,*labels))
        if any(starters):
            db.execute('INSERT INTO swap_starters VALUES(?,?,?)', (sid,*starters))
        inbox.record(db,gid,recipient,'swap',sid,'收到换卡报价',f'{inbox.manager_name(db,gid,sender)} 用 '+describe(store,offered,wanted,cash),'swap')
        return sid


def transfer_copy(db, gid, giver, receiver, pid, copy_id=None, *, accepted_swap=None):
    if pid in coaches.BY_ID:
        coaches.take(db,gid,giver,pid,1)
        coaches.give(db,gid,receiver,pid)
        return
    cid = card_versions.available(db,gid,giver,pid) if copy_id is None else copy_id
    card_versions.move(db,gid,giver,receiver,pid,cid)
    db.execute('''UPDATE league_swaps SET status='unavailable',closed=?
        WHERE gid=? AND status='open' AND id IS NOT ? AND id IN (
            SELECT sid FROM swap_copies WHERE offered_id=? OR wanted_id=?)''',
        (time.time(),gid,accepted_swap,cid,cid))
    if not db.execute('DELETE FROM league_inventory WHERE gid=? AND uid=? AND pid=? AND qty=1',
                      (gid, giver, pid)).rowcount:
        if not db.execute('UPDATE league_inventory SET qty=qty-1 WHERE gid=? AND uid=? AND pid=? AND qty>1',
                          (gid, giver, pid)).rowcount:
            raise ValueError('换卡库存已变动。')
    db.execute('INSERT INTO league_inventory VALUES(?,?,?,1) ON CONFLICT(gid,uid,pid) DO UPDATE SET qty=qty+1',
               (gid, receiver, pid))
    return cid


def respond(store, gid, uid, sid, action):
    if type(sid) is not int or not 0 < sid <= 2**63 - 1:
        raise ValueError('换卡编号无效。')
    with store.connect() as db:
        db.execute('BEGIN IMMEDIATE')
        now = time.time()
        row = db.execute("""SELECT sender,recipient,offered,wanted,cash FROM league_swaps
                         WHERE gid=? AND id=? AND status='open' AND expires>?""", (gid, sid, now)).fetchone()
        if not row:
            raise ValueError('换卡报价不存在、已处理或已过期。')
        sender, recipient, offered, wanted, cash = row
        if action not in ('accept', 'reject', 'withdraw') or uid != (sender if action == 'withdraw' else recipient):
            raise ValueError('只有收件人能接受或拒绝，发起人可以撤回。')
        if action != 'accept':
            status, label = ('withdrawn', '撤回') if action == 'withdraw' else ('rejected', '拒绝')
            db.execute('UPDATE league_swaps SET status=?,closed=? WHERE id=?', (status, now, sid))
            if action=='reject':
                inbox.record(db,gid,sender,'swap_rejected',sid,'对方拒绝了你的换卡报价',describe(store,offered,wanted,cash),'current')
            return f'已{label}换卡报价 #{sid}。'
        for member in (sender, recipient):
            store._match_free(db, gid, member)
        ids = db.execute('SELECT offered_id,wanted_id FROM swap_copies WHERE sid=?',(sid,)).fetchone() or (None,None)
        equivalent,give,take = validate(store, db, gid, sender, recipient, offered, wanted, cash,*ids)
        approved = db.execute('SELECT offered,wanted FROM swap_starters WHERE sid=?',(sid,)).fetchone() or (0,0)
        sides = ((sender,recipient,offered,give), (recipient,sender,wanted,take))
        events = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='cs_tourneys'").fetchone()
        changes = []
        for (giver,receiver,pid,cid), allow_starter in zip(sides,approved):
            fielded = cid is not None and cid == card_versions.fielded_copy(db,gid,giver,pid)
            if fielded and not allow_starter:
                raise ValueError('报价中的闲置卡已改为首发。请按当前阵容重新发起换卡，或先将该版本下阵。')
            if events and cid is not None and academy.event_locked(db,gid,giver,cid):
                raise ValueError('这张卡正在参加群赛事，请在赛事结束后接受报价。')
            transfer_copy(db,gid,giver,receiver,pid,cid,accepted_swap=sid)
            if cid is not None:
                store._close_copy_listing(db,gid,giver,cid)
            if fielded:
                if card_versions.selected(db,gid,giver,pid) is None:
                    db.execute('DELETE FROM league_lineup WHERE gid=? AND uid=? AND pid=?',(gid,giver,pid))
                    db.execute('DELETE FROM league_contracts WHERE gid=? AND uid=? AND pid=?',(gid,giver,pid))
                    result = '已下阵，请补齐空位'
                else:
                    result = '已由同名副本接替首发'
                giver_name=team_profiles.display_name(db,gid,giver,fallback=f'QQ {giver}')
                changes.append(f'{giver_name} 的 {store.tag(pid)}{result}。')
        card_origins.record(db,take,'swap',recipient,cash,offered)
        card_origins.record(db,give,'swap',sender,-cash,wanted)
        if cash:
            for member, delta in ((sender, -cash), (recipient, cash)):
                if not db.execute('UPDATE league_wallet SET balance=balance+? WHERE gid=? AND uid=?',
                                  (delta, gid, member)).rowcount:
                    raise ValueError('交易一方的钱包不存在。')
                db.execute('INSERT INTO league_ledger(gid,uid,delta,kind,ref,created) VALUES(?,?,?,?,?,?)',
                           (gid, member, delta, 'swap', str(sid), now))
        db.execute("UPDATE league_swaps SET status='accepted',closed=?,equivalent=? WHERE id=?",
                   (now, equivalent, sid))
        details = describe(store,offered,wanted,cash)+'。'+''.join(changes)
        inbox.record(db,gid,sender,'swap_accepted',sid,'对方接受了你的换卡报价',details,'swaps')
        sender_name=team_profiles.display_name(db,gid,sender,fallback=f'QQ {sender}')
    return f'换卡 #{sid} 已成交。{sender_name} 用 {details}'


def recent(db, gid, uid):
    cur = db.execute("""SELECT id,sender,recipient,offered,wanted,cash,offered_label,wanted_label,status
                     FROM league_swaps LEFT JOIN swap_copies ON sid=id
                     WHERE gid=? AND (sender=? OR recipient=?) AND (status='accepted' OR (status='open' AND expires>?))
                     ORDER BY (status='open') DESC,id DESC""", (gid, uid, uid, time.time()))
    keys = [c[0] for c in cur.description]
    result = []
    completed = 0
    for row in cur:
        if row[-1] == 'accepted':
            completed += 1
            if completed > 10:
                break
        result.append(dict(zip(keys, row)))
    return result
