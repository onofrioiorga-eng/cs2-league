"""One same-division series for each full main lineup without a cup appearance that evening."""
import json
import random
import secrets
from datetime import datetime

from . import economy, inbox, world_teams

FINISH_AWARD = 120_000


def start(store, db, tid, gid, scheduled, now):
    from .tournaments import ROUND_GAP
    evening = datetime.fromtimestamp(scheduled, economy.TZ)
    midnight = evening.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
    if db.execute("""SELECT 1 FROM cs_tourneys WHERE gid=? AND start>=? AND start<?
                      AND kind<>'fixture' AND status='signup' LIMIT 1""", (gid, midnight, scheduled)).fetchone():
        return []  # Catch-up after downtime: wait for all higher-priority check-ins.

    played = {uid for uid, in db.execute("""SELECT json_extract(team.value,'$.uid')
        FROM cs_tourneys t, json_each(t.state,'$.teams') team
        WHERE t.gid=? AND t.start>=? AND t.start<? AND t.status IN ('running','finished')
        AND json_extract(team.value,'$.uid') IS NOT NULL""", (gid, midnight, scheduled))}
    candidates = db.execute('''SELECT l.uid FROM league_lineup l JOIN league_members m
        ON m.gid=l.gid AND m.uid=l.uid AND m.active=1 WHERE l.gid=? AND NOT EXISTS
        (SELECT 1 FROM cs_tourney_withdrawals w WHERE w.tid=? AND w.uid=l.uid)
        GROUP BY l.uid HAVING count(DISTINCT l.role)=5 ORDER BY l.uid''', (gid, tid))
    bands = {'open': [], 'middle': [], 'high': []}
    ratings = store._division_ratings(db, gid, scheduled, now)
    for uid, in candidates:
        if uid in played:
            continue
        try:
            team = store._human_team(db, gid, uid, now)
        except ValueError:
            continue  # Same lineup validity check as cup check-in.
        band = store._division(db, gid, uid, scheduled, now, ratings)
        bands[band].append(team)

    rng = random.Random(f'{gid}:{scheduled}:fixture')
    teams = []
    for band, group in bands.items():
        rng.shuffle(group)
        # Established teams by VRS, newcomers by their five starters' strength.
        group.sort(key=lambda team: (team['uid'] in ratings[1], ratings[1].get(team['uid'], team['power'])))
        if len(group) % 2:
            lone = group.pop(rng.randrange(len(group)))
            world = min(world_teams.teams(), key=lambda row: abs(row['stars'] - lone['power']))
            group.extend((lone, store._ai_team(world)))
        for team in group:
            team['division'] = band
            team['seed'] = len(teams) + 1
            teams.append(team)
    if not teams:
        db.execute("UPDATE cs_tourneys SET status='cancelled',next_at=NULL WHERE id=?", (tid,))
        return []
    entrants = [team['uid'] for team in teams if team['uid']]
    st = dict(kind='fixture', tier='同档', name=f'同档对阵 {evening:%m-%d}', format='pairs',
              circuit=1, size=len(teams), teams=teams, prize=len(entrants)*FINISH_AWARD,
              finish_award=FINISH_AWARD, rounds=[], place={}, phase={'type':'pairs'}, seed=secrets.token_hex(16))
    store._choose_reserves(db, gid, tid, st, now)
    db.executemany('INSERT INTO cs_tourney_entries(tid,gid,uid,joined) VALUES(?,?,?,?)',
                   [(tid, gid, uid, now) for uid in entrants])
    db.execute("UPDATE cs_tourneys SET status='running',next_at=?,state=? WHERE id=?",
               (now + ROUND_GAP, json.dumps(st, ensure_ascii=False), tid))
    return []


def finish(store, db, tid, gid, st, matches, now):
    # Published match, result, wallet credit and notification share one transaction.
    day = db.execute("SELECT date(start,'unixepoch','+8 hours') FROM cs_tourneys WHERE id=?", (tid,)).fetchone()[0]
    award = st['finish_award']
    for match in matches:
        for side, other in ((match['a'], match['b']), (match['b'], match['a'])):
            team = st['teams'][side]
            uid = team['uid']
            if not uid:
                continue
            result = '胜' if side == match['winner'] else '负'
            store.league._account(db, gid, uid)
            if db.execute('INSERT OR IGNORE INTO league_ledger(gid,uid,delta,kind,ref,created) VALUES(?,?,?,?,?,?)',
                          (gid, uid, award, 'tourney', str(tid), now)).rowcount:
                db.execute('UPDATE league_wallet SET balance=balance+? WHERE gid=? AND uid=?', (award, gid, uid))
            db.execute('INSERT OR IGNORE INTO cs_tourney_results(tid,gid,uid,kind,place,best,prize,points,day) VALUES(?,?,?,?,?,0,?,0,?)',
                       (tid, gid, uid, 'fixture', result, award, day))
            db.execute('INSERT OR IGNORE INTO league_payroll_qual VALUES(?,?,?)', (gid, uid, day))
            inbox.record(db, gid, uid, 'tourney_result', tid, '同档对阵已结束',
                         f'对阵{st["teams"][other]["name"]}：{result}。完赛奖 {award//10000} 万已到账。', 'tourneys')
    db.execute("UPDATE cs_tourneys SET status='finished',next_at=NULL,state=? WHERE id=?",
               (json.dumps(st, ensure_ascii=False), tid))
