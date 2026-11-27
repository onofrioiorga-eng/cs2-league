"""Acquisition of each currently held player copy, private to its owner."""
from collections import Counter, defaultdict

SCHEMA = """
CREATE TABLE IF NOT EXISTS copy_origins(
    copy_id INTEGER PRIMARY KEY, kind TEXT NOT NULL, peer TEXT, amount INTEGER, other_pid TEXT);
CREATE INDEX IF NOT EXISTS trade_purchase_history ON league_trades(gid,buyer,pid,id);
CREATE TRIGGER IF NOT EXISTS origin_removed AFTER DELETE ON player_copies BEGIN
    DELETE FROM copy_origins WHERE copy_id=old.id;
END;
CREATE TRIGGER IF NOT EXISTS origin_moved AFTER UPDATE OF uid ON player_copies WHEN old.uid<>new.uid BEGIN
    DELETE FROM copy_origins WHERE copy_id=new.id;
END;
"""


def record(db, cid, kind, peer=None, amount=None, other_pid=None):
    if cid is not None:
        db.execute('INSERT OR REPLACE INTO copy_origins VALUES(?,?,?,?,?)',
                   (cid, kind, peer, amount, other_pid))


def minted(db, gid, uid, pid, kind, count=1):
    # Inventory triggers assign increasing IDs before returning to the minting transaction.
    db.execute('''INSERT INTO copy_origins(copy_id,kind)
        SELECT id,? FROM player_copies WHERE gid=? AND uid=? AND pid=? ORDER BY id DESC LIMIT ?''',
        (kind,gid,uid,pid,count))


def backfill(db):
    if db.execute("SELECT 1 FROM migrations WHERE name='copy_origins_v1'").fetchone():
        return
    # Older receipts without a copy number are interchangeable only if all acquisitions
    # have identical terms and their total accounts for the entire current stock.
    arrivals = defaultdict(Counter)
    exact = {}
    unbound = {}
    for table,kind in [('league_draw_log','draw'),('league_tradeup_log','tradeup')]:
        for gid,uid,pid,n in db.execute(f'SELECT gid,uid,pid,count(*) FROM {table} GROUP BY gid,uid,pid'):
            arrivals[gid,uid,pid][(kind,None,None,None)] += n
    for gid,uid,pid,n in db.execute('''SELECT c.gid,c.uid,i.player_id,i.draw_count FROM league_legacy_claim c
        JOIN collection i ON i.user_id=c.uid WHERE i.draw_count>0'''):
        arrivals[gid,uid,pid][('legacy',None,None,None)] += n

    transfers = db.execute("""SELECT t.gid,t.buyer,t.pid,l.copy_id,t.created,'purchase',t.seller,t.amount,NULL
        FROM league_trades t LEFT JOIN copy_listings l ON l.lid=t.listing_id
        UNION ALL SELECT s.gid,s.sender,s.wanted,c.wanted_id,s.closed,'swap',s.recipient,s.cash,s.offered
        FROM league_swaps s LEFT JOIN swap_copies c ON c.sid=s.id WHERE s.status='accepted'
        UNION ALL SELECT s.gid,s.recipient,s.offered,c.offered_id,s.closed,'swap',s.sender,-s.cash,s.wanted
        FROM league_swaps s LEFT JOIN swap_copies c ON c.sid=s.id WHERE s.status='accepted'
        ORDER BY 5""")
    for gid,uid,pid,cid,at,kind,peer,amount,other in transfers:
        key = gid,uid,pid
        terms = kind,peer,amount,other
        arrivals[key][terms] += 1
        if cid is None:
            unbound[key] = at
        else:
            exact[cid] = key,at,terms

    copies = defaultdict(list)
    for gid,uid,pid,cid in db.execute('SELECT gid,uid,pid,id FROM player_copies'):
        copies[gid,uid,pid].append(cid)
    for key,ids in copies.items():
        sources = arrivals[key]
        uniform = next(iter(sources)) if len(sources)==1 and sum(sources.values())==len(ids) else None
        for cid in ids:
            receipt = exact.get(cid)
            terms = uniform
            if receipt and receipt[0]==key and receipt[1] is not None and receipt[1]>unbound.get(key,0):
                terms = receipt[2]
            if terms:
                record(db,cid,*terms)
    db.execute("INSERT INTO migrations VALUES('copy_origins_v1')")


def for_owner(store, db, gid, uid):
    from . import coaches
    from .league import quote_money
    result = {}
    for cid,kind,peer,amount,other in db.execute("""SELECT c.id,o.kind,
        coalesce(nullif(m.card,''),nullif(m.nickname,''),o.peer),o.amount,o.other_pid
        FROM player_copies c JOIN copy_origins o ON o.copy_id=c.id
        LEFT JOIN league_members m ON m.gid=c.gid AND m.uid=o.peer WHERE c.gid=? AND c.uid=?""",(gid,uid)):
        if kind=='purchase':
            label = f'以 {quote_money(amount)} 游戏币从 {peer} 买入'
        elif kind=='swap':
            name = (store.by_id.get(other) or coaches.BY_ID.get(other) or {}).get('name',other)
            label = f'用 {name} 与 {peer} 换得'
            if amount:
                label += f'，{"另付" if amount>0 else "收到"}补款 {quote_money(abs(amount))} 游戏币'
        else:
            label = {'draw':'开箱获取','tradeup':'汰换获取','legacy':'从旧收藏迁入'}[kind]
        result[cid] = label
    return result


def purchases(store,gid,uid,pid,before=None):
    if pid not in store.by_id:
        raise ValueError('选手不存在。')
    limit = 20
    with store.connect() as db:
        rows = db.execute("""SELECT t.id,t.amount,t.created,coalesce(nullif(m.card,''),nullif(m.nickname,''),t.seller)
            FROM league_trades t LEFT JOIN league_members m ON m.gid=t.gid AND m.uid=t.seller
            WHERE t.gid=? AND t.buyer=? AND t.pid=? AND t.id<? ORDER BY t.id DESC LIMIT ?""",
            (gid,uid,pid,before or 2**63-1,limit+1)).fetchall()
    return dict(items=[dict(amount=a,at=at,seller=s) for _,a,at,s in rows[:limit]],
                before=rows[limit-1][0] if len(rows)>limit else None)
