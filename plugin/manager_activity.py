"""Last observed manager interaction in a group, separate from membership sync and game ticks."""
import time

WINDOW = 12 * 3600


def init(db):
    db.execute('''CREATE TABLE IF NOT EXISTS manager_activity(
        gid TEXT NOT NULL,uid TEXT NOT NULL,last_at REAL NOT NULL,PRIMARY KEY(gid,uid)) WITHOUT ROWID''')
    if db.execute("SELECT 1 FROM migrations WHERE name='manager_activity_v1'").fetchone():
        return
    # Use only the initiator's timestamp. Joining a scheduled bracket, passively receiving
    # a payment, being invited, and the membership sync are not evidence of a visit.
    tables = {name for name, in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    for table,user,clock in (
        ('league_draw_log','uid','at'),('league_tradeup_log','uid','at'),
        ('league_listings','seller','created'),('league_offers','buyer','created'),
        ('league_wants','buyer','created'),('league_swaps','sender','created'),
        ('cs_match_actions','uid','created'),('cs_bets','uid','created'),
        ('cs_sessions','uid','expires-86400'),('card_suggestions','uid','created'),
    ):
        if table in tables:
            db.execute(f'''INSERT INTO manager_activity SELECT gid,{user},max({clock}) FROM {table}
                WHERE {user} IS NOT NULL AND {clock}>0 GROUP BY gid,{user}
                ON CONFLICT(gid,uid) DO UPDATE SET last_at=max(last_at,excluded.last_at)''')
    db.execute("INSERT INTO migrations VALUES('manager_activity_v1')")


def touch(db,gid,uid,now=None):
    at = time.time() if now is None else now
    db.execute('''INSERT INTO manager_activity VALUES(?,?,?) ON CONFLICT(gid,uid)
        DO UPDATE SET last_at=excluded.last_at WHERE excluded.last_at>last_at''',(gid,uid,at))


def report(db,gid,now=None):
    at = time.time() if now is None else now
    rows = db.execute("""SELECT m.uid,coalesce(nullif(m.card,''),nullif(m.nickname,''),m.uid),a.last_at
        FROM league_members m LEFT JOIN manager_activity a ON a.gid=m.gid AND a.uid=m.uid
        WHERE m.gid=? AND m.active<>0 AND (a.last_at IS NOT NULL OR EXISTS
            (SELECT 1 FROM league_wallet w WHERE w.gid=m.gid AND w.uid=m.uid))
        ORDER BY a.last_at DESC,m.uid""",(gid,))
    members = [dict(uid=u,name=n,at=t) for u,n,t in rows]
    return dict(as_of=at,count=sum(1 for m in members if m['at'] is not None and at-WINDOW<=m['at']<=at),
                members=members)
