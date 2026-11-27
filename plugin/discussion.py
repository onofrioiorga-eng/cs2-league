"""Group proposals with votes and emoji reactions."""
import time


SCHEMA = """
CREATE TABLE IF NOT EXISTS discussion_posts (
    id INTEGER PRIMARY KEY,
    gid TEXT NOT NULL, uid TEXT NOT NULL,
    title TEXT NOT NULL, body TEXT NOT NULL, created REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS discussion_posts_group ON discussion_posts(gid, id DESC);
CREATE TABLE IF NOT EXISTS discussion_votes (
    post INTEGER NOT NULL REFERENCES discussion_posts(id),
    uid TEXT NOT NULL, vote INTEGER NOT NULL CHECK(vote IN (-1, 1)),
    PRIMARY KEY(post, uid)
);
CREATE TABLE IF NOT EXISTS discussion_monkey_reactions (
    post INTEGER NOT NULL REFERENCES discussion_posts(id),
    uid TEXT NOT NULL,
    PRIMARY KEY(post, uid)
);
CREATE TABLE IF NOT EXISTS discussion_resolutions (
    post INTEGER PRIMARY KEY REFERENCES discussion_posts(id),
    resolved_by TEXT NOT NULL, resolved_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS discussion_moderation (
    post INTEGER PRIMARY KEY REFERENCES discussion_posts(id),
    state TEXT NOT NULL CHECK(state IN ('pinned', 'ignored')),
    moderated_by TEXT NOT NULL, moderated_at REAL NOT NULL
);
"""
PAGE_SIZE = 20


def view(db, gid, uid, before=None, *, can_resolve=False):
    priority, post = before if isinstance(before, tuple) else (None, before)
    rows = db.execute("""
        WITH ranked AS (
            SELECT p.*, r.resolved_at, m.state,
                   CASE WHEN r.resolved_at IS NOT NULL THEN 0 WHEN m.state='ignored' THEN 1
                        WHEN m.state='pinned' THEN 3 ELSE 2 END AS priority
            FROM discussion_posts p LEFT JOIN discussion_resolutions r ON r.post=p.id
            LEFT JOIN discussion_moderation m ON m.post=p.id WHERE p.gid=?
        ), page AS (
            SELECT * FROM ranked WHERE ? IS NULL OR (priority,id) < (
                coalesce(?, (SELECT priority FROM ranked WHERE id=?)), ?
            ) ORDER BY priority DESC,id DESC LIMIT ?
        )
        SELECT p.id, p.title, p.body, p.created,
               coalesce(nullif(m.card,''), nullif(m.nickname,''), '经理') AS author,
               count(CASE WHEN v.vote=1 THEN 1 END) AS likes,
               count(CASE WHEN v.vote=-1 THEN 1 END) AS dislikes,
               coalesce(max(CASE WHEN v.uid=? THEN v.vote END),0) AS mine,
               p.resolved_at, p.state,
               (SELECT count(*) FROM discussion_monkey_reactions WHERE post=p.id) AS monkey_count,
               EXISTS(SELECT 1 FROM discussion_monkey_reactions WHERE post=p.id AND uid=?) AS monkey_mine,
               p.priority
        FROM page p LEFT JOIN discussion_votes v ON v.post=p.id
        LEFT JOIN league_members m ON m.gid=p.gid AND m.uid=p.uid
        GROUP BY p.id ORDER BY p.priority DESC,p.id DESC
    """, (gid, post, priority, post, post, PAGE_SIZE+1, uid, uid)).fetchall()
    keys = ('id', 'title', 'body', 'created', 'author', 'likes', 'dislikes', 'mine', 'resolved_at', 'state',
            'monkey_count', 'monkey_mine')
    posts = [dict(zip(keys, row)) for row in rows[:PAGE_SIZE]]
    for proposal in posts:
        proposal['monkey_mine'] = bool(proposal['monkey_mine'])
    return {'posts': posts,
            'before': f'{rows[PAGE_SIZE-1][-1]}:{rows[PAGE_SIZE-1][0]}' if len(rows)>PAGE_SIZE else None,
            'can_resolve': can_resolve}


def apply(db, gid, uid, data, *, can_resolve=False):
    action = data.get('action')
    if action == 'post':
        title, body = data.get('title'), data.get('body', '')
        if not isinstance(title,str) or not 1 <= len(title.strip()) <= 80:
            raise ValueError('请填写 1 至 80 字的标题。')
        if not isinstance(body,str) or len(body.strip()) > 500:
            raise ValueError('说明最多 500 字。')
        db.execute('INSERT INTO discussion_posts(gid,uid,title,body,created) VALUES(?,?,?,?,?)',
                   (gid,uid,title.strip(),body.strip(),time.time()))
    elif action in ('resolve', 'pin', 'unpin', 'ignore', 'restore'):
        if not can_resolve:
            raise PermissionError('仅管理员可以管理提议。')
        post = data.get('post')
        if type(post) is not int or not 0 < post < 2**63:
            raise ValueError('提议编号无效。')
        row = db.execute('''SELECT r.resolved_at, m.state FROM discussion_posts p
            LEFT JOIN discussion_resolutions r ON r.post=p.id
            LEFT JOIN discussion_moderation m ON m.post=p.id WHERE p.gid=? AND p.id=?''', (gid,post)).fetchone()
        if row is None:
            raise ValueError('提议不存在或不属于本群。')
        resolved_at, state = row
        if action == 'resolve':
            if resolved_at is None:
                resolved_at = time.time()
                db.execute('INSERT INTO discussion_resolutions VALUES(?,?,?)',(post,uid,resolved_at))
                db.execute('DELETE FROM discussion_moderation WHERE post=?',(post,))
            return {'id':post, 'resolved_at':resolved_at}
        if resolved_at is not None:
            raise ValueError('提议已采纳并解决。')
        if action in ('unpin', 'restore'):
            db.execute('DELETE FROM discussion_moderation WHERE post=? AND state=?',
                       (post,'pinned' if action=='unpin' else 'ignored'))
        else:
            if action == 'pin' and state == 'ignored':
                raise ValueError('请先恢复已忽略的提议。')
            db.execute('''INSERT INTO discussion_moderation VALUES(?,?,?,?) ON CONFLICT(post) DO UPDATE
                SET state=excluded.state, moderated_by=excluded.moderated_by, moderated_at=excluded.moderated_at
                WHERE discussion_moderation.state<>excluded.state''',
                (post,'pinned' if action=='pin' else 'ignored',uid,time.time()))
        return {'id':post}
    elif action in ('vote', 'react'):
        post = data.get('post')
        if type(post) is not int or not 0 < post < 2**63:
            raise ValueError('提议编号无效。')
        if not db.execute('SELECT 1 FROM discussion_posts WHERE gid=? AND id=?', (gid, post)).fetchone():
            raise ValueError('提议不存在或不属于本群。')
        if action == 'react':
            enabled = data.get('enabled')
            if type(enabled) is not bool:
                raise ValueError('表情回应无效。')
            if enabled:
                db.execute('INSERT INTO discussion_monkey_reactions(post,uid) VALUES(?,?) ON CONFLICT(post,uid) DO NOTHING',
                           (post, uid))
            else:
                db.execute('DELETE FROM discussion_monkey_reactions WHERE post=? AND uid=?', (post, uid))
            count = db.execute('SELECT count(*) FROM discussion_monkey_reactions WHERE post=?', (post,)).fetchone()[0]
            return {'id': post, 'monkey_count': count, 'monkey_mine': enabled}
        vote = data.get('vote')
        if type(vote) is not int or vote not in (-1, 0, 1):
            raise ValueError('投票无效。')
        if vote:
            db.execute('INSERT INTO discussion_votes VALUES(?,?,?) ON CONFLICT(post,uid) DO UPDATE SET vote=excluded.vote',
                       (post,uid,vote))
        else:
            db.execute('DELETE FROM discussion_votes WHERE post=? AND uid=?',(post,uid))
        likes, dislikes = db.execute('SELECT count(CASE WHEN vote=1 THEN 1 END), count(CASE WHEN vote=-1 THEN 1 END) FROM discussion_votes WHERE post=?',(post,)).fetchone()
        return {'id': post, 'likes': likes, 'dislikes': dislikes, 'mine': vote}
    else:
        raise ValueError('讨论区操作无效。')
    return view(db,gid,uid,can_resolve=can_resolve)
