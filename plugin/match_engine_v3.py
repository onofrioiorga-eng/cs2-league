"""Deterministic, event-driven CS-style BO3 simulation. No network or database I/O."""
import copy
import hashlib
import math
import random
from collections import deque

VERSION = '3.0.0'
ROLES = ('IGL', 'AWPer', 'Entry', 'Lurker', 'Support')
TACTICS = ('default', 'rush', 'eco', 'force', 'anti')
MAP_NAMES = ('Dust2', 'Mirage', 'Inferno', 'Nuke', 'Ancient', 'Anubis', 'Overpass')
BASE_NODES = {'T': [50,90], 'CT': [50,9], 'mid':[50,49], 'Aentry':[23,65],
              'Bentry':[78,66], 'A':[22,25], 'B':[80,27], 'link':[51,26]}
BASE_EDGES = [('T','Aentry'),('T','Bentry'),('T','mid'),('mid','Aentry'),('mid','Bentry'),
              ('Aentry','A'),('Bentry','B'),('A','link'),('B','link'),('link','CT'),('mid','link')]
MAPS = {}
for i, name in enumerate(MAP_NAMES):
    nodes = copy.deepcopy(BASE_NODES)
    nodes['mid'] = [43+(i*7)%20, 43+(i*5)%18]
    nodes['Aentry'][1] = 54+(i*3)%18
    nodes['Bentry'][0] = 68+(i*4)%18
    edges = list(BASE_EDGES)
    if name in ('Inferno','Nuke'): edges.remove(('mid','Bentry'))
    if name in ('Anubis','Overpass'): edges.append(('Aentry','Bentry'))
    if name == 'Ancient': edges.remove(('mid','Aentry'))
    MAPS[name] = {'nodes': nodes, 'edges': edges, 'long': ['mid','Aentry'] if i%2==0 else ['Bentry','link'],
                  'label': '原创区域示意图 · '+name}
WEAPONS = {
    'pistol': {'price':0, 'damage':27, 'aim':-.07, 'reward':300, 'value':0},
    'heavy': {'price':700, 'damage':48, 'aim':-.13, 'reward':300, 'value':1},
    'smg': {'price':1250, 'damage':29, 'aim':.03, 'reward':600, 'value':2},
    'rifle': {'price':2900, 'damage':40, 'aim':.05, 'reward':300, 'value':3},
    'awp': {'price':4750, 'damage':115, 'aim':-.10, 'reward':100, 'value':4},
}
LOSS = [1400,1900,2400,2900,3400]


def rng_for(seed, *parts):
    return random.Random(int.from_bytes(hashlib.sha256((seed+'|'+':'.join(map(str,parts))).encode()).digest(),'big'))


def player(pid, name, role, percentile=None):
    p=percentile or {k:50 for k in ('kills','damage','first_kills','assists','trade_kills','survival')}
    scaled={k:55+.30*float(p.get(k,50)) for k in ('kills','damage','first_kills','assists','trade_kills','survival')}
    return {'id':pid,'name':name,'role':role,'fire':(scaled['kills']+scaled['damage'])/2,
            'opening':scaled['first_kills'],'support':scaled['assists'],'trade':scaled['trade_kills'],
            'survival':scaled['survival'],'money':800,'weapon':'pistol','armor':False,'utility':0,
            'stats':{'kills':0,'deaths':0,'assists':0,'damage':0,'first':0,'trades':0,'plants':0,'defuses':0}}


def start_map(rosters, name, ct_team=0):
    teams=copy.deepcopy(rosters)
    for squad in teams:
        for p in squad:
            p.update(money=800,weapon='pistol',armor=False,utility=0)
            p['stats']={k:0 for k in p['stats']}
    return {'name':name,'teams':teams,'score':[0,0],'round':0,'start_ct':ct_team,
            'loss':[1,1],'winner':None,'history':[]}


def phase(rounds):
    if rounds<24:return rounds//12
    return 2+(rounds-24)//3


def ct_side(m):
    return (m['start_ct']+phase(m['round']))%2


def reset_economy(m):
    n=m['round']
    if n in (0,12) or (n>=24 and (n-24)%3==0):
        amount=800 if n<24 else 10000
        m['loss']=[1,1]
        for squad in m['teams']:
            for p in squad:p.update(money=amount,weapon='pistol',armor=False,utility=0)


def buy(p,tactic,pistol_round,focused=False):
    before=p['money']
    budget=min(before,300) if tactic=='eco' else before
    if tactic not in ('eco','force') and not pistol_round and before<2400 and p['weapon']=='pistol' and not focused:
        budget=min(before,300)
    def spend(amount):
        nonlocal budget
        if amount>budget:return False
        budget-=amount;p['money']-=amount;return True
    if not pistol_round and tactic!='eco':
        choices=['awp','rifle','smg','heavy'] if p['role']=='AWPer' else ['rifle','smg','heavy']
        if tactic=='anti' and p['role']!='AWPer':choices=['smg','rifle','heavy']
        for w in choices:
            if WEAPONS[w]['value']>WEAPONS[p['weapon']]['value'] and WEAPONS[w]['price']+ (650 if not p['armor'] else 0)<=budget:
                spend(WEAPONS[w]['price']);p['weapon']=w;break
    if not p['armor'] and spend(650):p['armor']=True
    desired=2 if p['role']=='Support' else 1
    while p['utility']<desired and spend(200):p['utility']+=1
    return before-p['money']


def route(graph,start,end):
    if start==end:return []
    queue=deque([(start,[])])
    seen={start}
    while queue:
        at,path=queue.popleft()
        for a,b in graph['edges']:
            other=b if a==at else a if b==at else None
            if other is None or other in seen:continue
            if other==end:return path+[other]
            seen.add(other);queue.append((other,path+[other]))
    return []


def simulate_round(m, commands, seed, map_number):
    """Advance one round in-place. Each casualty and stat is backed by an event."""
    if m['winner'] is not None:raise ValueError('地图已结束')
    reset_economy(m)
    round_no=m['round']+1;ct=ct_side(m);terror=1-ct
    rng=rng_for(seed,map_number,round_no)
    graph=MAPS[m['name']];events=[];actors=[];drops=[];first=False;last_deaths=[]
    def event(t,kind,**details):events.append({'t':t,'kind':kind,**details})
    cmds=[]
    for cmd in commands:
        cmd=dict(cmd or {})
        if cmd.get('tactic') not in TACTICS:cmd['tactic']='default'
        if cmd.get('site') not in ('A','B','auto'):cmd['site']='auto'
        if cmd.get('pace') not in ('slow','balanced','fast'):cmd['pace']='balanced'
        if cmd.get('save') not in ('never','normal','early'):cmd['save']='normal'
        if cmd.get('utility') not in ('early','balanced','late'):cmd['utility']='balanced'
        cmds.append(cmd)
    target=cmds[terror]['site'] if cmds[terror]['site']!='auto' else rng.choice(['A','B'])
    starts=[]
    for team,squad in enumerate(m['teams']):
        for i,p in enumerate(squad):
            spent=buy(p,cmds[team]['tactic'],m['round'] in (0,12),p['id']==cmds[team].get('focus'))
            aid=f'{team}:{i}';node='CT' if team==ct else 'T'
            if team==terror:
                end=target
                if p['role']=='Lurker' and cmds[team]['tactic'] not in ('rush','anti'):end='mid'
                elif cmds[team]['tactic']=='default' and p['role']=='AWPer':end='mid'
            else:
                end=('A' if i<2 else 'B' if i<4 else 'link')
                if cmds[team]['site'] in ('A','B') and i<4:end=cmds[team]['site']
                if cmds[team]['tactic']=='rush':end='mid' if i<3 else end
            a={'aid':aid,'p':p,'team':team,'hp':100,'node':node,'route':route(graph,node,end),'next_move':2+i,
               'damage_by':{},'saving':False,'last_shot':-10}
            actors.append(a);starts.append({'aid':aid,'name':p['name'],'role':p['role'],'team':team,'node':node,'hp':100,'weapon':p['weapon']})
            event(0,'buy',actor=aid,weapon=p['weapon'],spent=spent,armor=p['armor'],utility=p['utility'])
    bomb=None;plant_start=None;defuse_start=None;winner=None;reason=None;spotted={}
    def alive(team):return [a for a in actors if a['team']==team and a['hp']>0]
    def kill(victim,killer,t,kind='kill'):
        nonlocal first
        victim['hp']=0;victim['p']['stats']['deaths']+=1
        drops.append({'node':victim['node'],'weapon':victim['p']['weapon']})
        assistant=None;traded=False;opening=False
        if killer:
            stats=killer['p']['stats'];stats['kills']+=1
            if not first:stats['first']+=1;first=True;opening=True
            helpers=[(damage,aid) for aid,damage in victim['damage_by'].items() if aid!=killer['aid'] and damage>=30]
            if helpers:
                assistant=max(helpers)[1]
                next(a for a in actors if a['aid']==assistant)['p']['stats']['assists']+=1
            traded=any(t-d['t']<=5 and d['killer']==victim['aid'] and d['team']==killer['team'] for d in last_deaths)
            if traded:stats['trades']+=1
            killer['p']['money']=min(16000,killer['p']['money']+WEAPONS[killer['p']['weapon']]['reward'])
            last_deaths.append({'t':t,'killer':killer['aid'],'team':victim['team']})
        event(t,kind,actor=killer['aid'] if killer else None,target=victim['aid'],node=victim['node'],
              weapon=killer['p']['weapon'] if killer else None,assist=assistant,first=opening,trade=traded)
    for t in range(2,158,2):
        for site in ('A','B'):
            if site not in spotted and any(a['node']==site for a in alive(ct)) and any(a['node']==site for a in alive(terror)):spotted[site]=t
        order=[a for a in actors if a['hp']>0];rng.shuffle(order)
        for a in order:
            if a['hp']<=0:continue
            team=a['team'];cmd=cmds[team];enemies=alive(1-team)
            if not enemies:continue
            if cmd['save']!='never' and t>50 and len(alive(team))<=1 and len(enemies)>=3:
                late=bomb and team==ct and t-bomb['at']> (22 if cmd['save']=='early' else 32)
                hopeless=not bomb and team==terror and t> (78 if cmd['save']=='early' else 96)
                if (late or hopeless) and WEAPONS[a['p']['weapon']]['value']>=2 and not a['saving']:
                    a['saving']=True;a['route']=route(graph,a['node'],'CT' if team==ct else 'T');event(t,'save',actor=a['aid'])
            if bomb and not a['saving'] and a['node']!=bomb['site']:
                a['route']=route(graph,a['node'],bomb['site'])
            elif team==ct and not a['saving'] and not bomb and t>=8:
                # Defenders hear a committed approach; rotate through connectors
                # before the bomb is planted, rather than waiting in the far site.
                threats={site:sum(b['node'] in (site,site+'entry') for b in enemies) for site in ('A','B')}
                hot=max(threats,key=threats.get)
                threshold=2 if cmd['pace']=='fast' else 4 if cmd['pace']=='slow' else 3
                reaction=2 if threats[hot]>=4 else 8
                rotate=a['aid'].endswith(':4') or hot in spotted and t-spotted[hot]>=reaction
                if threats[hot]>=threshold and rotate and a['node']!=hot:a['route']=route(graph,a['node'],hot)
            elif team==terror and t>=12 and a['node']=='mid' and not a['route']:
                a['route']=route(graph,a['node'],target)
            nearby=[v for v in enemies if v['node']==a['node']]
            if not nearby and a['route'] and t>=a['next_move']:
                old=a['node'];a['node']=a['route'].pop(0)
                distance=math.dist(graph['nodes'][old],graph['nodes'][a['node']])
                speed=5 if cmd['tactic']=='rush' else 4
                speed+=.5 if cmd['pace']=='fast' else -.5 if cmd['pace']=='slow' else 0
                a['next_move']=t+max(2,int(distance/speed))
                event(t,'move',actor=a['aid'],source=old,node=a['node'])
                nearby=[v for v in enemies if v['node']==a['node']]
            for drop in list(drops):
                if drop['node']==a['node'] and WEAPONS[drop['weapon']]['value']>WEAPONS[a['p']['weapon']]['value']:
                    old=a['p']['weapon'];a['p']['weapon']=drop['weapon'];drops.remove(drop)
                    drops.append({'node':a['node'],'weapon':old});event(t,'pickup',actor=a['aid'],weapon=a['p']['weapon']);break
            # Exchanges occur only in a shared zone, so every event is spatially plausible.
            if not nearby:continue
            v=rng.choice(nearby);weapon=WEAPONS[a['p']['weapon']]
            utility_time={'early':8,'balanced':24,'late':54}[cmd['utility']]
            flash=False
            if a['p']['utility']>0 and t>=utility_time:
                a['p']['utility']-=1;flash=True;event(t,'utility',actor=a['aid'],node=a['node'],target=v['aid'])
            friends=sum(b['hp']>0 and b['team']==team and b['node']==a['node'] for b in actors)-1
            aim=.46+(a['p']['fire']-v['p']['fire'])/150+weapon['aim']+min(2,friends)*.025
            aim+=(.08+(a['p']['support']-70)/400) if flash else 0
            if any(t-d['t']<=5 and d['team']==team for d in last_deaths):aim+=(a['p']['trade']-70)/350
            aim-=(v['p']['survival']-70)/500
            aim+=.065 if team==ct and a['last_shot']<0 and cmd['tactic']!='rush' else 0
            if a['p']['role']=='AWPer' and a['p']['weapon']=='awp' and a['node'] in graph['long']:aim+=.10
            if not first and a['p']['role']=='Entry':aim+=(a['p']['opening']-70)/250+.02
            if cmd['tactic']=='rush' and t>30:aim-=.035
            if cmd['pace']=='slow':aim+=.015
            if cmd['tactic']=='anti' and v['p']['weapon'] in ('pistol','heavy'):aim+=.03
            a['last_shot']=t
            if rng.random()<max(.16,min(.80,aim)):
                damage=int(weapon['damage']*rng.uniform(.85,1.15)*( .82 if v['p']['armor'] else 1))
                actual=min(v['hp'],damage);v['hp']-=actual;a['p']['stats']['damage']+=actual
                v['damage_by'][a['aid']]=v['damage_by'].get(a['aid'],0)+actual
                event(t,'hit',actor=a['aid'],target=v['aid'],damage=actual,hp=v['hp'],node=a['node'])
                if v['hp']<=0:kill(v,a,t)
        ta,ca=alive(terror),alive(ct)
        if not ca:winner=terror;reason='elimination';break
        if not ta and not bomb:winner=ct;reason='elimination';break
        if not bomb:
            planters=[a for a in ta if a['node'] in ('A','B') and not any(c['node']==a['node'] for c in ca)]
            if planters and t<=110:
                p=planters[0]
                if plant_start is None or plant_start['actor']!=p['aid']:plant_start={'at':t,'actor':p['aid']}
                if t-plant_start['at']>=4:
                    bomb={'site':p['node'],'at':t};p['p']['stats']['plants']+=1
                    p['p']['money']=min(16000,p['p']['money']+300);event(t,'plant',actor=p['aid'],node=p['node'],explode_at=t+40)
            else:plant_start=None
            if not bomb and t>=110:winner=ct;reason='timeout';break
        else:
            defusers=[a for a in ca if a['node']==bomb['site'] and not any(b['node']==a['node'] for b in ta)]
            if defusers:
                a=defusers[0]
                if defuse_start is None or defuse_start['actor']!=a['aid']:
                    defuse_start={'at':t,'actor':a['aid']};event(t,'defusing',actor=a['aid'],node=a['node'])
                if t-defuse_start['at']>=8:
                    a['p']['stats']['defuses']+=1;winner=ct;reason='defuse';event(t,'defuse',actor=a['aid'],node=a['node']);break
            else:defuse_start=None
            if t-bomb['at']>=40:
                for a in actors:
                    if a['hp']>0 and a['node']==bomb['site']:kill(a,None,t,'bomb_death')
                winner=terror;reason='explosion';event(t,'explode',node=bomb['site']);break
    assert winner in (0,1),'Round must have a concrete terminal condition'
    end_time=t
    economy=[]
    for team in (0,1):
        won=team==winner
        income=3500 if won and reason in ('defuse','explosion') else 3250 if won else LOSS[min(4,m['loss'][team])]
        for a in [x for x in actors if x['team']==team]:
            earned=income
            if not won and team==terror and reason=='timeout' and a['hp']>0:earned=0
            if not won and team==terror and bomb:earned+=800
            a['p']['money']=min(16000,a['p']['money']+earned)
            if a['hp']<=0:a['p'].update(weapon='pistol',armor=False,utility=0)
            economy.append({'actor':a['aid'],'money':a['p']['money'],'income':earned,'alive':a['hp']>0,'weapon':a['p']['weapon']})
        m['loss'][team]=max(0,m['loss'][team]-1) if won else min(4,m['loss'][team]+1)
    m['score'][winner]+=1;m['round']+=1
    score=m['score'];n=m['round']
    if n<=24:
        if max(score)>=13:m['winner']=winner
    else:
        completed=(n-24)//6;within=(n-24)%6;base=12+3*(completed if within else completed-1)
        if score[winner]-base>=4:m['winner']=winner
        # Continue full MR3 blocks: never decide a BO3 map by a coin flip or draw.
    event(end_time,'round_end',winner=winner,reason=reason,score=list(score))
    result={'number':round_no,'ct':ct,'winner':winner,'reason':reason,'score':list(score),'duration':end_time,
            'start':starts,'events':events,'economy':economy,'commands':copy.deepcopy(cmds)}
    m['history'].append(result)
    return result


def summary(m):
    rows=[]
    for team,squad in enumerate(m['teams']):
        for p in squad:
            s=p['stats'];rating=s['kills']+.003*s['damage']+.5*s['first']+.35*s['trades']+.2*s['assists']+.5*s['defuses']
            rows.append({'team':team,'id':p['id'],'name':p['name'],'role':p['role'],**s,
                         'adr':round(s['damage']/max(1,m['round']),1),'rating':round(rating,2)})
    rows.sort(key=lambda x:x['rating'],reverse=True)
    return rows
