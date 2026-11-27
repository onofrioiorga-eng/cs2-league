"""Identities for individual inventory copies. Training and listing reservations follow the copy ID."""
from datetime import datetime, timezone, timedelta

TZ = timezone(timedelta(hours=8))
SCHEMA = '''
CREATE TABLE IF NOT EXISTS player_copies(id INTEGER PRIMARY KEY AUTOINCREMENT,gid TEXT,uid TEXT,pid TEXT,preferred INTEGER DEFAULT 0);
CREATE INDEX IF NOT EXISTS copies_owner ON player_copies(gid,uid,pid,preferred DESC,id);
CREATE TABLE IF NOT EXISTS copy_training(id INTEGER,role TEXT,day INTEGER,points INTEGER,practice INTEGER,
    PRIMARY KEY(id,role,day)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS copy_spent_maps(id INTEGER,day INTEGER,points INTEGER,practice INTEGER,
    PRIMARY KEY(id,day)) WITHOUT ROWID;
CREATE TRIGGER IF NOT EXISTS spent_maps_cleanup AFTER DELETE ON player_copies BEGIN
    DELETE FROM copy_spent_maps WHERE id=old.id;
END;
CREATE TABLE IF NOT EXISTS copy_listings(lid INTEGER PRIMARY KEY,copy_id INTEGER NOT NULL);
CREATE INDEX IF NOT EXISTS copy_listing_id ON copy_listings(copy_id,lid);
CREATE VIEW IF NOT EXISTS open_copy_listings AS SELECT c.lid,c.copy_id FROM copy_listings c
    JOIN league_listings l ON l.id=c.lid WHERE l.status='open';
CREATE TRIGGER IF NOT EXISTS copy_cleanup AFTER DELETE ON player_copies BEGIN
    DELETE FROM copy_training WHERE id=old.id;
END;
'''


def init(db):
    db.executescript(SCHEMA)
    if not db.in_transaction:
        db.execute('BEGIN IMMEDIATE')
    if not db.execute("SELECT 1 FROM migrations WHERE name='player_copies_v1'").fetchone():
        for gid,uid,pid,qty in db.execute('SELECT gid,uid,pid,qty FROM league_inventory').fetchall():
            db.executemany('INSERT INTO player_copies(gid,uid,pid) VALUES(?,?,?)', ((gid,uid,pid) for _ in range(qty)))
        # Attach old listings to separate copies first. Keep old shared growth on a single free copy if available.
        for lid,gid,uid,pid in db.execute("SELECT id,gid,seller,pid FROM league_listings WHERE status='open' ORDER BY id").fetchall():
            cid = selected(db,gid,uid,pid)
            if cid:
                db.execute('INSERT INTO copy_listings VALUES(?,?)',(lid,cid))
        db.execute('''INSERT INTO copy_training
            SELECT coalesce((SELECT c.id FROM player_copies c WHERE c.gid=t.gid AND c.uid=t.uid AND c.pid=t.pid
                         ORDER BY c.id DESC LIMIT 1),0),role,day,points,practice
            FROM player_training t WHERE EXISTS(SELECT 1 FROM player_copies c WHERE c.gid=t.gid AND c.uid=t.uid AND c.pid=t.pid)''')
        db.execute('''UPDATE player_copies SET preferred=1 WHERE EXISTS(SELECT 1 FROM copy_training t WHERE t.id=player_copies.id)''')
        db.execute("INSERT INTO migrations VALUES('player_copies_v1')")
    # Triggers and backfill commit together. Stock is also changed by draw, swap, departure and legacy import paths.
    for event in ('INSERT','UPDATE OF qty'):
        name = 'copy_inventory_' + event.split()[0].lower()
        db.execute(f'''CREATE TRIGGER IF NOT EXISTS {name} AFTER {event} ON league_inventory BEGIN
            INSERT INTO player_copies(gid,uid,pid)
            WITH RECURSIVE missing(n) AS (
                SELECT new.qty-count(*) FROM player_copies WHERE gid=new.gid AND uid=new.uid AND pid=new.pid
                UNION ALL SELECT n-1 FROM missing WHERE n>1)
            SELECT new.gid,new.uid,new.pid FROM missing WHERE n>0;
            DELETE FROM player_copies WHERE id IN (
                SELECT c.id FROM player_copies c WHERE gid=new.gid AND uid=new.uid AND pid=new.pid
                ORDER BY EXISTS(SELECT 1 FROM open_copy_listings l WHERE l.copy_id=c.id) ASC,
                EXISTS(SELECT 1 FROM copy_training t WHERE t.id=c.id) ASC,c.preferred ASC,c.id DESC
                LIMIT max(0,(SELECT count(*) FROM player_copies WHERE gid=new.gid AND uid=new.uid AND pid=new.pid)-new.qty));
        END''')
    db.execute('''CREATE TRIGGER IF NOT EXISTS copy_inventory_delete AFTER DELETE ON league_inventory BEGIN
        DELETE FROM player_copies WHERE gid=old.gid AND uid=old.uid AND pid=old.pid;
    END''')


def selected(db,gid,uid,pid):
    row=db.execute('''SELECT c.id FROM player_copies c WHERE c.gid=? AND c.uid=? AND c.pid=?
        AND NOT EXISTS(SELECT 1 FROM open_copy_listings l WHERE l.copy_id=c.id)
        ORDER BY c.preferred DESC,c.id LIMIT 1''',(gid,uid,pid)).fetchone()
    return row[0] if row else None


def choose(db,gid,uid,pid,cid):
    if type(cid) is not int or not db.execute('''SELECT 1 FROM player_copies c WHERE gid=? AND uid=? AND pid=? AND id=?
        AND NOT EXISTS(SELECT 1 FROM open_copy_listings l WHERE l.copy_id=c.id)''',(gid,uid,pid,cid)).fetchone():
        raise ValueError('该版本已挂牌或不在你的库存。')
    db.execute('UPDATE player_copies SET preferred=(id=?) WHERE gid=? AND uid=? AND pid=?',(cid,gid,uid,pid))


def fielded_copy(db,gid,uid,pid):
    if db.execute('SELECT 1 FROM league_lineup WHERE gid=? AND uid=? AND pid=?',(gid,uid,pid)).fetchone():
        return selected(db,gid,uid,pid)
    return None


def bench_copy(db,gid,uid,pid):
    if db.execute('SELECT 1 FROM league_reserves WHERE gid=? AND uid=? AND pid=?',(gid,uid,pid)).fetchone():
        return selected(db,gid,uid,pid)
    return None


def available(db,gid,uid,pid,cid=None,*,allow_fielded=False,allow_listed=False):
    """Prefer an ordinary bench copy. A trained card must be named explicitly."""
    active=fielded_copy(db,gid,uid,pid) or 0
    bench=bench_copy(db,gid,uid,pid) or 0
    if cid is not None and (type(cid) is not int or not 0<cid<2**63):
        raise ValueError('卡牌版本编号无效。')
    row=db.execute('''SELECT c.id FROM player_copies c WHERE gid=? AND uid=? AND pid=? AND c.id NOT IN (?,?)
        AND ((? AND c.id=?) OR NOT EXISTS(SELECT 1 FROM open_copy_listings l WHERE l.copy_id=c.id))
        AND ((? IS NULL AND NOT EXISTS(SELECT 1 FROM copy_training t WHERE t.id=c.id)) OR c.id=?)
        ORDER BY (c.id=?),preferred,id DESC LIMIT 1''',(gid,uid,pid,0 if allow_fielded else active,bench,allow_listed,cid,cid,cid,active)).fetchone()
    if not row:
        if allow_fielded:
            raise ValueError('没有可交换的普通副本，或所选版本已被占用、转手。培养卡和挂牌卡请指定版本号。')
        raise ValueError('没有可用的普通副本或所选版本已被占用。可在仓库选择要出售的培养版本，上阵卡需先下阵。')
    return row[0]


def move(db,gid,seller,buyer,pid,cid):
    # Preserve the buyer's existing selection. A new owner with no free copies uses the incoming card.
    prior=selected(db,gid,buyer,pid)
    if prior:
        choose(db,gid,buyer,pid,prior)
    if not db.execute('UPDATE player_copies SET uid=?,preferred=? WHERE id=? AND gid=? AND uid=? AND pid=?',
                      (buyer,int(not prior),cid,gid,seller,pid)).rowcount:
        raise ValueError('卡牌版本已变动，未成交。')


def consume(db,gid,uid,pid,n):
    keep=fielded_copy(db,gid,uid,pid) or bench_copy(db,gid,uid,pid) or 0
    removed=db.execute('''DELETE FROM player_copies WHERE id IN (SELECT c.id FROM player_copies c
        WHERE c.gid=? AND c.uid=? AND c.pid=? AND c.id<>? AND NOT EXISTS
        (SELECT 1 FROM open_copy_listings l WHERE l.copy_id=c.id)
        ORDER BY EXISTS(SELECT 1 FROM copy_training t WHERE t.id=c.id),c.preferred,c.id DESC LIMIT ?)''',
        (gid,uid,pid,keep or 0,n)).rowcount
    if removed!=n:raise ValueError('可用版本数量已变动，请刷新库存。')


def is_ordinary(copy):
    return not (copy['fielded'] or copy.get('bench') or copy['listing'] or copy['roles'] or copy['pending'])


def ordinary_count(copies):
    return sum(is_ordinary(copy) for copy in copies)


def cards(db,gid,uid=None,now=None):
    """All variants and their actual earned points, in one group/manager query."""
    day=(datetime.now(TZ) if now is None else datetime.fromtimestamp(now,TZ)).date()
    today=day.toordinal()
    monday=today-day.weekday()
    where='c.gid=?' if uid is None else 'c.gid=? AND c.uid=?'
    bind=(gid,) if uid is None else (gid,uid)
    out={}
    spent = {cid:(week,practice) for cid,week,practice in db.execute(f'''
        SELECT c.id,sum(s.points),sum(CASE WHEN s.day=? THEN s.practice ELSE 0 END)
        FROM copy_spent_maps s JOIN player_copies c ON c.id=s.id
        WHERE {where} AND s.day BETWEEN ? AND ? GROUP BY c.id''',(today,*bind,monday,today))}
    for owner,pid,cid,lid,fielded,bench,role,settled,pending,weekly,practice in db.execute(f'''
        SELECT c.uid,c.pid,c.id,l.lid,lu.pid,b.pid,t.role,sum(CASE WHEN t.day<? THEN t.points ELSE 0 END),
        sum(CASE WHEN t.day=? THEN t.points ELSE 0 END),sum(CASE WHEN t.day>=? THEN t.points ELSE 0 END),
        sum(CASE WHEN t.day=? THEN t.practice ELSE 0 END)
        FROM player_copies c LEFT JOIN open_copy_listings l ON l.copy_id=c.id
        LEFT JOIN league_lineup lu ON lu.gid=c.gid AND lu.uid=c.uid AND lu.pid=c.pid
        LEFT JOIN league_reserves b ON b.gid=c.gid AND b.uid=c.uid AND b.pid=c.pid
        LEFT JOIN copy_training t ON t.id=c.id AND t.day<=? WHERE {where}
        GROUP BY c.id,t.role ORDER BY c.uid,c.pid,(l.lid IS NOT NULL),c.preferred DESC,c.id''',
        (today,today,monday,today,today,*bind)):
        copies=out.setdefault(owner,{}).setdefault(pid,[])
        if not copies or copies[-1]['id']!=cid:
            active=not copies and not lid
            prior_week, prior_practice = spent.get(cid,(0,0))
            copies.append(dict(id=cid,listing=lid,active=active,fielded=bool(active and fielded),bench=bool(active and bench),
                               roles={},pending={},week=prior_week,practice=prior_practice))
        v=copies[-1]
        if settled:v['roles'][role]=settled
        if pending:v['pending'][role]=pending
        v['week']+=weekly
        v['practice']+=practice
    return out
