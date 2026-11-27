"""Personal manager messages. Call record inside the transaction that produces the event."""
import time

SCHEMA = """
CREATE TABLE IF NOT EXISTS league_messages(
    id INTEGER PRIMARY KEY AUTOINCREMENT, gid TEXT NOT NULL, uid TEXT NOT NULL,
    event TEXT NOT NULL, ref INTEGER NOT NULL, title TEXT NOT NULL, body TEXT NOT NULL,
    target TEXT NOT NULL, target_id INTEGER NOT NULL, created REAL NOT NULL, is_read INTEGER NOT NULL DEFAULT 0,
    UNIQUE(gid,uid,event,ref));
CREATE INDEX IF NOT EXISTS league_messages_page ON league_messages(gid,uid,id DESC);
CREATE INDEX IF NOT EXISTS league_messages_unread ON league_messages(gid,uid,id) WHERE is_read=0;
"""


def record(db, gid, uid, event, ref, title, body, target, target_id=None):
    db.execute("""INSERT INTO league_messages(gid,uid,event,ref,title,body,target,target_id,created)
        VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(gid,uid,event,ref) DO NOTHING""",
        (gid,uid,event,ref,title,body,target,ref if target_id is None else target_id,time.time()))


def manager_name(db, gid, uid):
    row=db.execute("SELECT coalesce(nullif(card,''),nullif(nickname,''),uid) FROM league_members WHERE gid=? AND uid=?",(gid,uid)).fetchone()
    return row[0] if row else uid


def read(db, gid, uid, before=None, summary=False):
    params=(gid,uid)
    unread=db.execute('SELECT count(*) FROM league_messages WHERE gid=? AND uid=? AND is_read=0',params).fetchone()[0]
    if summary:return {'unread':unread}
    cur=db.execute("""SELECT id,title,body,target,target_id,created,is_read FROM league_messages
        WHERE gid=? AND uid=? AND id<=? ORDER BY id DESC LIMIT 26""",(*params,2**63-1 if before is None else before-1))
    keys=[col[0] for col in cur.description]
    items=[dict(zip(keys,row)) for row in cur]
    return {'items':items[:25],'unread':unread,'next':items[24]['id'] if len(items)>25 else None}


def mark(db, gid, uid, action, message_id):
    if action=='read':
        db.execute('UPDATE league_messages SET is_read=1 WHERE gid=? AND uid=? AND id=? AND is_read=0',(gid,uid,message_id))
    elif action=='read_all':
        # A message arriving after the manager opened the list stays unread.
        db.execute('UPDATE league_messages SET is_read=1 WHERE gid=? AND uid=? AND id<=? AND is_read=0',(gid,uid,message_id))
    else:raise ValueError('消息操作无效。')
