"""Group standings adapted from ValveSoftware/counter-strike_regional_standings, model at f8c55f2.

Events here are online. One group Major pool (80 million game coins) represents the top stakes.
Only the compact, immutable sporting results are read when rebuilding a ranking edition.
"""
from collections import Counter, defaultdict
import json
import math

DAY = 86400
WINDOW = 180 * DAY
GRACE = 30 * DAY
POOL_CAP = 80_000_000
Q = math.log(10) / 400
RD = 75
G = 1 / math.sqrt(1 + 3 * (Q * RD / math.pi) ** 2)
SCHEMA = """
CREATE TABLE IF NOT EXISTS cs_vrs_events(tid INTEGER PRIMARY KEY,gid TEXT NOT NULL,ended REAL NOT NULL,results TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS cs_vrs_window ON cs_vrs_events(gid,ended);
CREATE TABLE IF NOT EXISTS cs_vrs_results(tid INTEGER NOT NULL,uid TEXT NOT NULL,total REAL NOT NULL,ranked INTEGER NOT NULL,
    PRIMARY KEY(tid,uid)) WITHOUT ROWID;
"""


def time_weight(at, cutoff):
    return max(0., min(1., (at - cutoff + WINDOW) / (WINDOW - GRACE)))


def head_to_head(winner, loser, weight=1.):
    expected = 1 / (1 + 10 ** ((loser - winner) * G / 400))
    variance = 1 / (1 / RD**2 + (Q * G * weight)**2 * expected * (1 - expected))
    return Q * variance * G * (1 - expected) * weight


def curve(x):
    return 1 / (1 + abs(math.log10(x))) if x > 0 else 0.


def normalized(values):
    ordered = sorted(values.values(), reverse=True)
    ref = ordered[min(5,len(ordered))-1]
    return {k:min(1.,v/ref) if ref else float(v>0) for k,v in values.items()}


def compact(tid, start, state, prizes, link):
    teams = [t['key'] for t in state['teams']]
    matches = [[rnd['at'],m['a'],m['b'],m['winner']] for rnd in state['rounds'] for m in rnd['matches']]
    if not matches or set(teams)!=set(prizes) or len(teams)!=len(prizes):
        raise ValueError(f'incomplete standings input for event {tid}')
    return dict(id=tid,kind=state['kind'],start=start,end=matches[-1][0],pool=state['prize'],
                teams=teams,prizes=[prizes[t] for t in teams],matches=matches,link=link)


def calculate(events, cutoff, detail_tid=None):
    """Rank a complete edition; optional match attribution uses the same unrounded replay."""
    active = [e for e in events if cutoff-WINDOW <= e['end'] <= cutoff]
    schedule = {(e['kind'],e['start']):e for e in active}
    winnings, wins, meetings = defaultdict(list),defaultdict(list),Counter()
    played = []
    for e in active:
        # Only a completed target contributes. The terminal linked pool is discounted once per qualification step.
        linked=e
        depth=0
        while linked.get('link') and tuple(linked['link']) in schedule:
            linked=schedule[tuple(linked['link'])]
            depth+=1
            if depth>2:
                raise ValueError('cyclic qualification chain')
        pool=e['pool']+(min(POOL_CAP,linked['pool'])*0.5**depth if depth else 0)
        # $1 minimum and $1m maximum in Valve's curve, mapped to game currency.
        stakes=curve(max(1e-6,min(1.,pool/POOL_CAP)))
        participants=set()
        for idx,(at,a,b,w) in enumerate(e['matches']):
            if at < cutoff-WINDOW:
                continue
            if w not in (a,b) or a==b:
                raise ValueError('invalid tournament winner')
            home,away=e['teams'][a],e['teams'][b]
            winner,loser=(home,away) if w==a else (away,home)
            weight=time_weight(at,cutoff)
            meetings.update((home,away))
            wins[winner].append((loser,weight,stakes))
            participants.update((a,b))
            played.append((at,e['id'],idx,winner,loser,w==a,weight))
        for i in participants:
            winnings[e['teams'][i]].append(e['prizes'][i]*time_weight(e['end'],cutoff))
    if not played:
        return {},[]
    bounty=normalized({t:sum(sorted(winnings[t],reverse=True)[:10]) for t in meetings})
    network={}
    for t in meetings:
        latest={}
        for opponent,weight,_ in wins[t]:
            latest[opponent]=max(weight,latest.get(opponent,0))
        network[t]=sum(latest.values())
    breadth=normalized(network)
    def bucket(team,metric):
        terms=(metric[opp]*weight*stakes for opp,weight,stakes in wins[team])
        return sum(sorted(terms,reverse=True)[:10])/10
    # LAN factor is identically zero. Own network contributes through beaten opponents only.
    seeds={t:(curve(bounty[t])+curve(bucket(t,bounty))+bucket(t,breadth))/4 for t in meetings}
    lo,hi=min(seeds.values()),max(seeds.values())
    base={t:400+1600*(value-lo)/(hi-lo) if hi>lo else 1200. for t,value in seeds.items()}
    rating=base.copy()
    detail=[]
    for at,tid,idx,winner,loser,home_won,weight in sorted(played):
        wr,lr=rating[winner],rating[loser]
        delta=head_to_head(wr,lr,weight)
        if tid==detail_tid:
            detail.append((idx,wr if home_won else lr,lr if home_won else wr,delta if home_won else -delta))
        rating[winner]=wr+delta
        rating[loser]=lr-delta
    return {t:dict(rating=rating[t],seed=base[t],matches=n,wins=len(wins[t]),ranked=n>=5 and network[t]>0)
            for t,n in meetings.items()},detail


def window(db,gid,at):
    return [json.loads(raw) for raw, in db.execute(
        'SELECT results FROM cs_vrs_events WHERE gid=? AND ended BETWEEN ? AND ? ORDER BY ended,tid',(gid,at-WINDOW,at))]


def settle(db,gid,state,event):
    """Insert the source facts and reproduce the edition available at this event's finish, in the caller's transaction."""
    t=event['end']
    db.execute('INSERT INTO cs_vrs_events VALUES(?,?,?,?)',
               (event['id'],gid,t,json.dumps(event,separators=(',',':'))))
    standings,matches=calculate(window(db,gid,t),t,event['id'])
    flat=[m for rnd in state['rounds'] for m in rnd['matches']]
    totals=Counter()
    for idx,home,away,delta in matches:
        m=flat[idx]
        m['vrs_before']=[round(home,4),round(away,4)]
        m['points_delta']=[round(delta,4),round(-delta,4)]
        totals[m['a']]+=delta
        totals[m['b']]-=delta
    for i,team in enumerate(state['teams']):
        team.pop('points_strength',None)
        team['event_points']=round(totals[i],4)
        row=standings[team['key']]
        team['vrs_total']=round(row['rating'],4)
        if team['uid']:
            db.execute('INSERT INTO cs_vrs_results VALUES(?,?,?,?)',(event['id'],team['uid'],team['vrs_total'],row['ranked']))
    state['vrs_version']=1
