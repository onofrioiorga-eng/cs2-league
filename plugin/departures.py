"""退群拆队 (2026-11-20, user: "退群的 自动把他们队伍删掉"; chose "只拆队伍").

A manager who has left the QQ group loses their dream team in that group, so they no longer count as a full lineup
(tournaments, ranked pairing) and stop paying salaries:
  * the five starters are cleared (contracts follow, no salary is charged afterwards);
  * the fielded coach is taken off the slot (the coach cards stay owned);
  * open listings are cancelled (buyers' frozen offers released), own active offers withdrawn, open wants cancelled;
  * the custom team name / emblem / logo is deleted.
Cards, coaches, money, ratings and history stay: a manager who comes back can build a team again.

Called by main.sync_group_members right after LeagueStore.sync_members has refreshed league_members.active.
Guards against a bad member list: a manager is only handled once they have been missing from the list for GRACE
seconds (league_members.updated is refreshed for every member present in a sync), and a sweep that would disband an
implausible share of the group's managers does nothing (logged).  A manager in a match (cs_match_locks) is skipped and
handled by a later sync.
"""
import logging
import time

GRACE = 1800             # missing from the member list for 30 min (the list is synced every 15 min)
MAX_SHARE = 0.25         # a sweep may disband at most this share of the group's managers ...
MAX_ABS = 10             # ... unless the count is at most this (the first sweep handles the backlog)

log = logging.getLogger(__name__)


def candidates(db, gid, now):
    """Managers (wallet holders) of the group missing from the member list for GRACE, with something to disband."""
    rows = db.execute(
        'SELECT m.uid FROM league_members m JOIN league_wallet w ON w.gid=m.gid AND w.uid=m.uid '
        'WHERE m.gid=? AND m.active=0 AND coalesce(m.updated,0)<? ORDER BY m.uid', (gid, now - GRACE)).fetchall()
    return [u for u, in rows if _has_team(db, gid, u)]


def _table(db, name):
    return bool(db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone())


def _has_team(db, gid, uid):
    q = [("SELECT 1 FROM league_lineup WHERE gid=? AND uid=? LIMIT 1", 'league_lineup'),
         ("SELECT 1 FROM league_reserves WHERE gid=? AND uid=? LIMIT 1", 'league_reserves'),
         ("SELECT 1 FROM league_listings WHERE gid=? AND seller=? AND status='open' LIMIT 1", 'league_listings'),
         ("SELECT 1 FROM league_offers WHERE gid=? AND buyer=? AND status='active' LIMIT 1", 'league_offers'),
         ("SELECT 1 FROM league_wants WHERE gid=? AND buyer=? AND status='open' LIMIT 1", 'league_wants'),
         ("SELECT 1 FROM league_coach_pick WHERE gid=? AND uid=? LIMIT 1", 'league_coach_pick'),
         ("SELECT 1 FROM league_teams WHERE gid=? AND uid=? LIMIT 1", 'league_teams')]
    if _table(db, 'league_swaps') and db.execute("SELECT 1 FROM league_swaps WHERE gid=? AND (sender=? OR recipient=?) AND status='open' AND expires>? LIMIT 1", (gid, uid, uid, time.time())).fetchone():
        return True
    return any(_table(db, t) and db.execute(sql, (gid, uid)).fetchone() for sql, t in q)


def disband(store, db, gid, uid, now):
    """Clear one departed manager's team inside the caller's transaction.  Returns what was removed, or None when the
    manager is in a match right now (try again later)."""
    if db.execute('SELECT 1 FROM cs_match_locks WHERE gid=? AND uid=?', (gid, uid)).fetchone():
        return None
    out = {'lineup': db.execute('DELETE FROM league_lineup WHERE gid=? AND uid=?', (gid, uid)).rowcount}
    if _table(db,'league_reserves'):
        out['lineup'] += db.execute('DELETE FROM league_reserves WHERE gid=? AND uid=?',(gid,uid)).rowcount
    store._sync_contracts(db, gid, uid, charge=False)          # contracts mirror the (now empty) lineup
    lids = [i for i, in db.execute("SELECT id FROM league_listings WHERE gid=? AND seller=? AND status='open'", (gid, uid))]
    for lid in lids:                                            # as LeagueStore.cancel_listing
        db.execute("UPDATE league_listings SET status='cancelled' WHERE id=? AND status='open'", (lid,))
        db.execute("UPDATE league_offers SET status='closed' WHERE listing_id=? AND status='active'", (lid,))
    out['listings'] = len(lids)
    out['offers'] = db.execute("UPDATE league_offers SET status='withdrawn' WHERE gid=? AND buyer=? AND status='active'", (gid, uid)).rowcount
    if _table(db, 'league_swaps'):
        db.execute("UPDATE league_swaps SET status='cancelled',closed=? WHERE gid=? AND (sender=? OR recipient=?) AND status='open'", (now, gid, uid, uid))
    out['wants'] = db.execute("UPDATE league_wants SET status='cancelled',closed=? WHERE gid=? AND buyer=? AND status='open'", (now, gid, uid)).rowcount
    out['coach'] = db.execute('DELETE FROM league_coach_pick WHERE gid=? AND uid=?', (gid, uid)).rowcount if _table(db, 'league_coach_pick') else 0
    out['team'] = db.execute('DELETE FROM league_teams WHERE gid=? AND uid=?', (gid, uid)).rowcount if _table(db, 'league_teams') else 0
    return out


def sweep(store, gid, now=None):
    """Disband the teams of the group's departed managers.  Returns the group notice, or None."""
    gid, now = str(gid), now or time.time()
    with store.connect() as db:
        db.execute('BEGIN IMMEDIATE')
        uids = candidates(db, gid, now)
        if not uids:
            return None
        managers = db.execute('SELECT count(*) FROM league_wallet WHERE gid=?', (gid,)).fetchone()[0]
        if len(uids) > max(MAX_ABS, MAX_SHARE * managers):
            log.warning('退群拆队：群 %s 有 %d/%d 名经理不在成员列表里，数量异常，本轮不处理', gid, len(uids), managers)
            return None
        done = []
        for uid in uids:
            res = disband(store, db, gid, uid, now)
            if res is None:
                continue
            row = db.execute('SELECT nickname,card FROM league_members WHERE gid=? AND uid=?', (gid, uid)).fetchone()
            done.append((row and (row[1] or row[0])) or uid)
            log.info('退群拆队：群 %s 经理 %s %s', gid, uid, res)
    if not done:
        return None
    return ('【退群拆队】以下经理已退群，梦之队已解散（首发、上阵教练、挂牌/报价/求购和队名队徽已清除；卡牌和资金保留，重新进群可再组队）：'
            + '、'.join(done))
