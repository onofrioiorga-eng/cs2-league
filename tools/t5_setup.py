"""Tournament scenario on a copy: one group, one 公开杯 started at its real schedule time.  The start draws the
seeds, so every run starts from this same database.  Usage: t5_setup.py STATE"""
import json, sys, time
from datetime import datetime, timedelta, timezone
from t5_common import tourney_stores, save_json

if __name__ == '__main__':
    state = sys.argv[1]
    league, ms, ts, bets = tourney_stores(state)
    ts.sync = True
    with league.connect() as db:
        # the group with the most full five-man lineups
        gid = db.execute("""SELECT gid FROM league_lineup WHERE gid NOT LIKE 'academy:%' GROUP BY gid
                            ORDER BY count(*) DESC LIMIT 1""").fetchone()[0]
        db.execute('DELETE FROM league_groups WHERE gid<>?', (gid,))
        db.execute('DELETE FROM academy_clubs')
        # sign-ups of the copy hold no state: delete them (a cancelled row would block the INSERT OR IGNORE of the schedule)
        db.execute("DELETE FROM cs_tourneys WHERE status='signup'")
        db.execute("UPDATE cs_tourneys SET status='cancelled',next_at=NULL WHERE status='running'")
        last = db.execute("SELECT max(start) FROM cs_tourneys WHERE gid=? AND kind='daily'", (gid,)).fetchone()[0]
    start = last + 86400                                    # the next 公开杯 (20:40 Beijing) after the group's last one
    ts.tick(start - 3600)                                   # creates this evening's sign-ups
    with league.connect() as db:
        rows = db.execute("SELECT id,kind,start FROM cs_tourneys WHERE status='signup' AND gid=?", (gid,)).fetchall()
        keep = [r for r in rows if r[1] == 'daily' and r[2] == start]
        assert keep, rows
        db.execute("UPDATE cs_tourneys SET status='cancelled',next_at=NULL WHERE status='signup' AND id<>?", (keep[0][0],))
    notes = ts.tick(start)                                  # start: entries, seeds, first round computed (sync)
    with league.connect() as db:
        tid, status, raw = db.execute('SELECT id,status,state FROM cs_tourneys WHERE id=?', (keep[0][0],)).fetchone()
        st = json.loads(raw)
        bettors = [u for u, in db.execute("""SELECT w.uid FROM league_wallet w JOIN league_members m USING(gid,uid)
            WHERE w.gid=? AND m.active AND w.balance>2000000 ORDER BY w.uid LIMIT 5""", (gid,))]
    assert status == 'running', status
    save_json(f'{state}/t5.json', {'gid': gid, 'tid': tid, 'start': start, 'bettors': bettors,
                                    'teams': len(st['teams']), 'humans': sum(1 for t in st['teams'] if t['uid']),
                                    'start_notes': [str(n) for _, n in notes]})
    print(json.dumps({'gid': gid, 'tid': tid, 'teams': len(st['teams']), 'humans': sum(1 for t in st['teams'] if t['uid']),
                      'bettors': len(bettors), 'phase': st['phase']['type'], 'notes': len(notes)}, ensure_ascii=False))
    ts.stop()
