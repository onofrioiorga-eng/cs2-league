"""PGL Singapore 2026 schedule, group-scoped pools and result settlement."""
import asyncio
import logging
import re
import time
from decimal import Decimal, ROUND_HALF_UP
from datetime import datetime, timedelta, timezone

from aiohttp import ClientSession, ClientTimeout

from .wallet import MAX_STAKE, MIN_STAKE, RAKE
from . import major_prices


API = 'https://news.pglesports.com/api/'
PATHS = [f'groupStageEndpoint?stage={stage}' for stage in range(1, 4)] + ['playoffsEndpoint']
SGT = timezone(timedelta(hours=8))
FRESH = 180
SYSTEM_STAKE = 10_000_000
SEED_LEAD = 15 * 60
PLAYOFFS = ['quarter final match ' + str(i) for i in range(1, 5)] + [
    'semi-final match 1', 'semi-final match 2', 'third place decider', 'final']
SCHEMA = '''
CREATE TABLE IF NOT EXISTS cs_sg26_schedule(
  stage INTEGER, slot INTEGER, round TEXT, start INTEGER, format TEXT, title TEXT,
  market_id INTEGER, status TEXT, score TEXT, seen REAL, last_market INTEGER, PRIMARY KEY(stage,slot));
CREATE TABLE IF NOT EXISTS cs_sg26_series(
  id INTEGER PRIMARY KEY, stage INTEGER, round TEXT, a TEXT, b TEXT, name_a TEXT, name_b TEXT,
  cutoff INTEGER, locked INTEGER DEFAULT 0, result TEXT, UNIQUE(stage,round,a,b));
CREATE TABLE IF NOT EXISTS cs_sg26_system_pool(
  market_id INTEGER PRIMARY KEY REFERENCES cs_sg26_series(id), stake_a INTEGER NOT NULL CHECK(stake_a>0),
  stake_b INTEGER NOT NULL CHECK(stake_b>0), price_a TEXT NOT NULL, price_b TEXT NOT NULL,
  quote_seen INTEGER NOT NULL, placed REAL NOT NULL, CHECK(stake_a+stake_b=10000000));
'''


def parse_stage(stage, rows):
    # PGL's endpoint is shared across events. Validate the Singapore event window and bracket.
    if not isinstance(rows, list) or len(rows) != (33 if stage < 4 else 8):
        raise ValueError('Unexpected Singapore bracket size')
    fixtures, pairs = [], set()
    rounds = []
    for slot, row in enumerate(rows, 1):
        label = row['round'].strip().lower()
        if stage < 4:
            number = 1 if label.startswith('opening round') else int(re.fullmatch(r'round ([1-5])(?: .*)?', label)[1])
            rnd, title = str(number), f'第 {number} 轮'
        else:
            number = PLAYOFFS.index(label)
            rnd, title = label, (['四分之一决赛']*4 + ['半决赛']*2 + ['季军赛', '决赛'])[number]
        rounds.append(number)
        stamp = datetime.strptime(row['date'] + ' ' + row['time'], '%d.%m.%Y %H:%M').replace(tzinfo=SGT)
        if row['timeZone'] != 'SGT' or not '2026-11-24' <= stamp.date().isoformat() <= '2026-12-16':
            raise ValueError('Unexpected Singapore event date or timezone')
        sides = [(str(row[p+'TeamKey'] or '').strip().lower(), str(row[p+'Team'] or '').strip()) for p in ('left','right')]
        known = all(key not in ('','tbd','tba','unknown') and name and name.upper() not in ('TBD','TBA') for key,name in sides)
        fmt, status = row['format'].upper(), row['status'].lower().strip()
        if fmt not in ('BO1', 'BO3', 'BO5'):
            raise ValueError('Unexpected series format')
        scores = [int(row[p+'Score']) for p in ('left','right')]
        if min(scores) < 0: raise ValueError('Negative score')
        played = any(scores) or any(int(m.get('leftScore') or 0) + int(m.get('rightScore') or 0) > 0 for m in row.get('maps', []))
        if status == 'upcoming' and played: status = 'live'
        result = None
        if status in ('cancelled', 'canceled', 'void'): result = 'refund'
        if known:
            if sides[0][0] == sides[1][0]: raise ValueError('Duplicate team')
            if sides[0][0] > sides[1][0]: sides.reverse(); scores.reverse()
            pair = (rnd, sides[0][0], sides[1][0])
            if pair in pairs: raise ValueError('Duplicate fixture')
            pairs.add(pair)
            # PGL's bracket credits the leading side of an ended series, including forfeits.
            if status == 'end' and scores[0] != scores[1]:
                result = sides[scores.index(max(scores))][0]
        fixtures.append(dict(stage=stage,slot=slot,rnd=rnd,title=title,start=int(stamp.timestamp()),fmt=fmt,
                             sides=sides if known else None,status=status,score=' : '.join(map(str,scores)),result=result))
    expected = [1]*8+[2]*8+[3]*8+[4]*6+[5]*3 if stage < 4 else list(range(8))
    if sorted(rounds) != expected: raise ValueError('Unexpected Singapore round structure')
    return fixtures


def apply_stage(db, bets, stage, fixtures, now):
    # A series follows the unordered pair within its round, independently of stream, array order and side.
    previous = {(rnd,slot):mid for rnd,slot,mid in db.execute(
        'SELECT round,slot,last_market FROM cs_sg26_schedule WHERE stage=? AND last_market IS NOT NULL',(stage,))}
    active, replacements = set(), set()
    for f in fixtures:
        mid, result = None, f['result']
        if f['sides']:
            (a,na),(b,nb) = f['sides']
            db.execute('''INSERT INTO cs_sg26_series(stage,round,a,b,name_a,name_b,cutoff) VALUES(?,?,?,?,?,?,?)
                ON CONFLICT(stage,round,a,b) DO UPDATE SET name_a=excluded.name_a,name_b=excluded.name_b''',
                (stage,f['rnd'],a,b,na,nb,f['start']))
            mid, cutoff, locked, settled = db.execute('SELECT id,cutoff,locked,result FROM cs_sg26_series WHERE stage=? AND round=? AND a=? AND b=?',
                (stage,f['rnd'],a,b)).fetchone()
            active.add(mid)
            locked = locked or now >= cutoff or f['status'] in ('live','end') or now >= f['start']
            if result and not settled:
                settle(db, bets, mid, {0 if result == a else 1}, now, refund=result=='refund', cutoff=f['start'])
                settled = result
            db.execute('UPDATE cs_sg26_series SET cutoff=?,locked=?,result=? WHERE id=?',
                       (f['start'],int(locked),settled,mid))
        old = previous.get((f['rnd'], f['slot']))
        if old and (mid or result == 'refund'): replacements.add(old)
        db.execute('INSERT OR REPLACE INTO cs_sg26_schedule VALUES(?,?,?,?,?,?,?,?,?,?,?)',
                   (stage,f['slot'],f['rnd'],f['start'],f['fmt'],f['title'],mid,f['status'],f['score'],now,mid or old))
    complete_rounds = {f['rnd'] for f in fixtures if f['result']} - {f['rnd'] for f in fixtures if not f['result']}
    # A temporary TBD suspends a market. A confirmed replacement or completed round voids the old tickets.
    for mid,rnd in db.execute('SELECT id,round FROM cs_sg26_series WHERE stage=? AND result IS NULL',(stage,)).fetchall():
        if mid not in active and (mid in replacements or rnd in complete_rounds):
            settle(db,bets,mid,set(),now,refund=True)
            db.execute("UPDATE cs_sg26_series SET result='refund',locked=1 WHERE id=?",(mid,))


def settle(db, bets, mid, winners, now, refund=False, cutoff=None):
    # Tickets and their wallet references belong to the Major. Each group has its own pool.
    system_stakes = db.execute('SELECT stake_a,stake_b FROM cs_sg26_system_pool WHERE market_id=? AND placed<?',
                               (mid,cutoff if cutoff is not None else now)).fetchone() or ()
    if cutoff is not None:
        for bid,gid,uid,stake in db.execute("SELECT id,gid,uid,stake FROM cs_sg26_tickets WHERE tid=? AND status='open' AND created>=?",(-mid,cutoff)).fetchall():
            db.execute("UPDATE cs_sg26_tickets SET status='refund',payout=stake,settled=? WHERE id=?",(now,bid))
            bets.transfer(db,gid,uid,bid,stake,'bet_refund',now)
    for gid, in db.execute("SELECT DISTINCT market FROM cs_sg26_tickets WHERE tid=? AND status='open'",(-mid,)).fetchall():
        bets._settle(db,-mid,gid,winners,now,force_refund=refund,system_stakes=system_stakes)


def market_state(status, start, seen, mid, locked, result, now):
    if result: return 'refund' if result=='refund' else 'finished'
    if status in ('cancelled','canceled','void'): return 'refund'
    if not mid: return 'tbd'
    if status=='live': return 'live'
    if locked or now>=start or status!='upcoming': return 'closed'
    return 'open' if now-seen < FRESH else 'stale'


class MajorBook:
    def __init__(self, bets):
        self.bets = bets
        self.price_path = bets.league.state / 'sg26-quotes' / 'latest.json'
        with bets.league.connect() as db: db.executescript(SCHEMA)

    def sync(self, stage, rows):
        fixtures = parse_stage(stage, rows)
        with self.bets.league.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            apply_stage(db,self.bets,stage,fixtures,time.time())

    def seed_due(self):
        # Each group's independent pool starts with the same two immutable system bets.
        with self.bets.league.connect() as db:
            sql='''SELECT f.market_id,f.stage,f.start,f.format,s.name_a,s.name_b,f.seen
                FROM cs_sg26_schedule f JOIN cs_sg26_series s ON s.id=f.market_id
                LEFT JOIN cs_sg26_system_pool p ON p.market_id=s.id
                WHERE f.status='upcoming' AND s.locked=0 AND s.result IS NULL AND p.market_id IS NULL AND f.start>?'''
            now=time.time()
            due=db.execute('SELECT min(start) FROM ('+sql+')',(now,)).fetchone()[0]
            if due is None: return 60
            if due-now>SEED_LEAD: return min(60,due-SEED_LEAD-now)
            snapshot=major_prices.load(self.price_path)
            db.execute('BEGIN IMMEDIATE')
            now=time.time()
            pending=[dict(id=mid,stage=stage,start=start,format=fmt,teams=[{'name':a},{'name':b}],
                          state='open',schedule_seen=seen) for mid,stage,start,fmt,a,b,seen in db.execute(sql,(now,))]
            major_prices.attach(pending,snapshot,now)
            wait=60
            for f in pending:
                until=f['start']-SEED_LEAD-now
                if until>0:
                    wait=min(wait,until)
                    continue
                quote=f.get('polymarket')
                if now-f['schedule_seen']>=FRESH or not quote or quote['stale']: continue
                values=quote['prices']
                if not all(type(v) in (int,float) and 0<v<1 for v in values): continue
                a,b=(Decimal(str(v)) for v in values)
                stake_a=int((SYSTEM_STAKE*a/(a+b)).to_integral_value(rounding=ROUND_HALF_UP))
                stake_a=max(1,min(SYSTEM_STAKE-1,stake_a))
                db.execute('''INSERT INTO cs_sg26_system_pool(market_id,stake_a,stake_b,price_a,price_b,quote_seen,placed)
                              VALUES(?,?,?,?,?,?,?) ON CONFLICT(market_id) DO NOTHING''',
                           (f['id'],stake_a,SYSTEM_STAKE-stake_a,str(a),str(b),quote['seen'],now))
            return wait

    async def seed_worker(self):
        while True:
            try: delay=await asyncio.to_thread(self.seed_due)
            except Exception:
                logging.getLogger(__name__).exception('Singapore Major system bets failed')
                delay=60
            await asyncio.sleep(delay)

    async def lifecycle(self, app):
        async def poll():
            if await asyncio.to_thread(self.complete): return
            async with ClientSession(timeout=ClientTimeout(total=15),trust_env=True) as client:
                async def one(stage, path):
                    try:
                        async with client.get(API+path) as response:
                            response.raise_for_status()
                            rows = await response.json(content_type=None)
                        await asyncio.to_thread(self.sync,stage,rows)
                    except Exception:
                        logging.getLogger(__name__).exception('Singapore Major stage %d sync failed',stage)
                while True:
                    await asyncio.gather(*(one(i,p) for i,p in enumerate(PATHS,1)))
                    # Once the entire event is resolved, keep the archived board without polling the next event.
                    if await asyncio.to_thread(self.complete): return
                    await asyncio.sleep(60)
        task=asyncio.create_task(poll())
        seed_task=asyncio.create_task(self.seed_worker())
        task.add_done_callback(lambda _:seed_task.cancel())
        try: yield
        finally:
            task.cancel(); seed_task.cancel()
            await asyncio.gather(task,seed_task,return_exceptions=True)

    def complete(self):
        with self.bets.league.connect() as db:
            return db.execute('''SELECT count(*)=107 AND count(s.result)=107 FROM cs_sg26_schedule f
                LEFT JOIN cs_sg26_series s ON s.id=f.market_id''').fetchone()[0]

    def web_place(self, db, gid, uid, body):
        mid, team, amount, key = (body.get(k) for k in ('id','team','stake','request_id'))
        if type(mid) is not int or not 0<mid<2**63 or not isinstance(team,str) or type(amount) is not int:
            raise ValueError('请选择场次、队伍和有效金额。')
        if not isinstance(key,str) or not re.fullmatch(r'[a-zA-Z0-9-]{16,64}',key): raise ValueError('注单编号无效。')
        rec = db.execute('SELECT a,b,locked,result FROM cs_sg26_series WHERE id=?',(mid,)).fetchone()
        if not rec or team not in rec[:2]: raise ValueError('对阵已更新，请刷新。')
        pick=rec[:2].index(team)
        old=db.execute('''SELECT b.id,b.tid,b.pick,b.stake FROM cs_sg26_requests r JOIN cs_sg26_tickets b ON b.id=r.bet_id
            WHERE r.gid=? AND r.uid=? AND r.request_id=?''',(gid,uid,key)).fetchone()
        if old:
            if tuple(old[1:])!=(-mid,pick,amount): raise ValueError('此请求已用于另一张注单。')
            return {'id':old[0]}
        f=db.execute('SELECT status,start,seen FROM cs_sg26_schedule WHERE market_id=?',(mid,)).fetchone()
        now=time.time()
        if not f or market_state(*f,mid,*rec[2:],now)!='open': raise ValueError('该场竞猜已暂停或封盘，请刷新。')
        bid,_=self.bets._stake(db,gid,uid,-mid,gid,pick,amount,now)
        db.execute('INSERT INTO cs_sg26_requests VALUES(?,?,?,?)',(gid,uid,key,bid))
        return {'id':bid}

    def web_view(self, db, gid, uid=None):
        now=time.time()
        pools={}
        for mid,pick,amount in db.execute('SELECT -tid,pick,sum(stake) FROM cs_sg26_tickets WHERE gid=? AND tid<0 GROUP BY tid,pick',(gid,)):
            pools.setdefault(mid,{})[pick]=amount
        fixtures=[]
        for stage,slot,title,start,fmt,status,score,seen,mid,a,b,na,nb,locked,result,stake_a,stake_b in db.execute('''
            SELECT f.stage,f.slot,f.title,f.start,f.format,f.status,f.score,f.seen,s.id,s.a,s.b,s.name_a,s.name_b,s.locked,s.result,
                   coalesce(p.stake_a,0),coalesce(p.stake_b,0)
            FROM cs_sg26_schedule f LEFT JOIN cs_sg26_series s ON s.id=f.market_id
            LEFT JOIN cs_sg26_system_pool p ON p.market_id=s.id AND p.placed<f.start ORDER BY f.stage,f.start,f.slot'''):
            pool=pools.get(mid,{})
            amounts=[pool.get(0,0)+stake_a,pool.get(1,0)+stake_b]
            teams=[dict(key=k,name=n,amount=amount,systemStake=system,odds=self.bets.odds(sum(amounts),amount))
                   for (k,n),amount,system in zip(((a,na),(b,nb)),amounts,(stake_a,stake_b))] if mid else []
            fixtures.append(dict(stage=stage,slot=slot,title=title,start=start,format=fmt,id=mid,teams=teams,seen=seen,
                        state=market_state(status,start,seen,mid,locked,result,now),score=score,winner=result))
        major_prices.attach(fixtures,major_prices.load(self.price_path),now)
        mine=None
        if uid:
            bal,held=self.bets.league._funds(db,gid,uid)
            tickets=[dict(id=bid,team=name,stake=stake,status=status,payout=payout) for bid,name,stake,status,payout in db.execute('''
                SELECT b.id,CASE b.pick WHEN 0 THEN s.name_a ELSE s.name_b END,b.stake,b.status,b.payout
                FROM cs_sg26_tickets b JOIN cs_sg26_series s ON s.id=-b.tid WHERE b.gid=? AND b.uid=? ORDER BY b.id DESC''',(gid,uid))]
            mine=dict(uid=uid,available=bal-held,tickets=tickets)
        return dict(fixtures=fixtures,mine=mine,minimum=MIN_STAKE,maximum=MAX_STAKE,rake=RAKE,now=now)
