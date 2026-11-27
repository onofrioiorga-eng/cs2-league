"""Manager-style round resolution. This module does not call the v4 combat loop.

Ratings are frozen career-save observations. Phase and matchup weights below
are independent game rules, not the commercial game's executable or equations.
"""
import copy
import hashlib
import json
import math
import random
from pathlib import Path
from . import equipment, map_rules

VERSION='5.0.0'
ROLES=('IGL','AWPer','Entry','Lurker','Support')
MAPS=map_rules.MAPS
MAP_NAMES=tuple(MAPS)
LOSS=(1400,1900,2400,2900,3400)
TACTICS=('default','execute','split','fake','contact','rush','push','stack','retake','eco','force','anti')
RATINGS=json.loads(Path(__file__).with_name('manager-ratings.json').read_text(encoding='utf8'))['players']
ATTRS=tuple(next(iter(RATINGS.values()))['attributes'])

def rng_for(seed,*parts):
    return random.Random(int.from_bytes(hashlib.sha256((seed+'|'+':'.join(map(str,parts))).encode()).digest(),'big'))

def player(pid,name,role,percentile=None,profile=None):
    row=RATINGS.get(pid)
    a=dict(row['attributes']) if row else dict.fromkeys(ATTRS,10.)
    p=dict(id=pid,name=name,role=role,attributes=a,rating_source=row['alias'] if row else None,
           fire=5*a['Skill'],stats=dict.fromkeys(('kills','deaths','damage','assists','first','trades','plants','defuses'),0))
    equipment.clear(p,800)
    return p

def phase(n):return n//12 if n<24 else 2+(n-24)//3
def ct_side(m):return (m['start_ct']+phase(m['round']))%2
def reset_economy(m):
    n=m['round']
    if n in (0,12) or n>=24 and (n-24)%3==0:
        m['loss']=[1,1]
        for p in sum(m['teams'],[]):equipment.clear(p,800 if n<24 else 10000)

def start_map(rosters,name,ct_team=0):
    teams=copy.deepcopy(rosters)
    for p in sum(teams,[]):
        equipment.clear(p,800);p['stats']=dict.fromkeys(p['stats'],0)
    return dict(teams=teams,name=name,start_ct=ct_team,score=[0,0],loss=[1,1],round=0,winner=None,history=[])

def command(c):
    choices=dict(tactic=TACTICS,site=('auto','A','B'),pace=('balanced','fast','slow'),
                 save=('normal','early','never'),utility=('balanced','early','late'),budget=equipment.BUYS,loadout=equipment.LOADOUTS)
    out={k:c.get(k) if c.get(k) in opts else opts[0] for k,opts in choices.items()}
    if c.get('focus'):out['focus']=c['focus']
    if out['tactic'] in ('force','eco','anti'):out['budget'],out['tactic']=out['tactic'],'default'
    return out

def simulate_round(m,commands,seed,map_number):
    if m['winner'] is not None:raise ValueError('地图已结束')
    reset_economy(m)
    n=m['round'];ct=ct_side(m);att=1-ct
    rng=rng_for(seed,'manager-v1',map_number,m['name'],n)
    # A shared good/bad map and a smaller individual variation. Both are
    # seeded once per map; neither depends on the score nor changes the card.
    form_rng=rng_for(seed,'match-day-form',map_number,m['name'])
    form=[]
    for squad in m['teams']:
        day=form_rng.uniform(-.20,.20)
        form.append([day+form_rng.uniform(-.10,.10) for _ in squad])
    cmds=[command(c) for c in commands]
    for t,c in enumerate(cmds):
        valid=('default','push','stack','retake') if t==ct else ('default','execute','split','fake','contact','rush')
        if c['tactic'] not in valid:c['tactic']='default'
    sites=[c['site'] if c['site']!='auto' else rng.choice(('A','B')) for c in cmds]
    site=sites[att];attack=cmds[att]['tactic'];defense=cmds[ct]['tactic'];graph=MAPS[m['name']]
    lane=rng.choice(graph['approach'][site]);opening='mid' if attack in ('split','default','fake') else lane
    events=[];actors=[[],[]];starts=[];clock=0;first=True;last=None
    def event(kind,**kw):events.append(dict(t=clock,kind=kind,**kw))
    for t,team in enumerate(m['teams']):
        cmd=cmds[t];side='CT' if t==ct else 'T'
        for p in team:
            pol='force' if p['id']==cmd.get('focus') and cmd['budget']=='auto' else cmd['budget']
            equipment.buy(p,pol,n in (0,12),side,cmd['loadout'],p['id']==cmd.get('focus'))
        equipment.team_drops(team,cmd['budget'],side)
        event('tactic',team=t,tactic=cmd['tactic'],site=sites[t])
        for i,p in enumerate(team):
            a=dict(aid=f'{t}:{i}',team=t,p=p,hp=100,node=side,damage={},form=form[t][i])
            actors[t].append(a)
            starts.append(dict(aid=a['aid'],team=t,node=side,hp=100,**{k:copy.deepcopy(p[k]) for k in ('name','role','weapon','kit','armor','helmet','grenades')}))
    def live(t):return [a for a in actors[t] if a['hp']>0]
    def attr(a,k):return a['p']['attributes'][k]
    def crew(t,k):
        ls=live(t);return sum(attr(a,k) for a in ls)/len(ls)
    def odds(delta):return 1/(1+math.exp(-max(-4,min(4,delta))))
    def move(a,node):
        if a['node']!=node:event('move',actor=a['aid'],source=a['node'],node=node);a['node']=node
    def choose(t,stage):
        ls=live(t)
        roles={'opening':{'Entry':1.9,'AWPer':1.5},'control':{'Lurker':1.6,'Entry':1.35},'site':{'Entry':1.3,'Support':1.35},'retake':{'Support':1.35}}
        return rng.choices(ls,[roles[stage].get(a['p']['role'],1.) for a in ls])[0]
    def skill(a,stage):
        w=a['p']['weapon'];weapon='Awp' if w=='awp' else 'Pistol' if w in ('pistol','heavy') else 'Rifle'
        score=.42*attr(a,weapon)+.22*attr(a,'Skill')+.16*attr(a,'Reaction')+.10*attr(a,'Eyesight')+.10*attr(a,'Clutch' if len(live(a['team']))<3 else 'Teamwork')
        gear={'pistol':-.30,'heavy':-.14,'ak47':.14,'m4a4':.14,'awp':.22,'mp9':.02,'mac10':.02}[w]+.10*a['p']['armor']
        return score*.105+gear+a['form']+(a['hp']-100)*.006
    def hit(a,b,amt):
        nonlocal first,last
        amt=min(b['hp'],amt);b['hp']-=amt;p=a['p'];p['stats']['damage']+=amt
        b['damage'][a['aid']]=b['damage'].get(a['aid'],0)+amt
        event('hit',actor=a['aid'],target=b['aid'],node=b['node'],hp=b['hp'],damage=amt,weapon=p['weapon'])
        if b['hp']:return
        helpers=[v for v in actors[a['team']] if v is not a and b['damage'].get(v['aid'],0)>=30]
        helper=max(helpers,key=lambda v:b['damage'][v['aid']]) if helpers else None
        if helper:helper['p']['stats']['assists']+=1
        trade=bool(last and last[0]==b['aid'] and clock-last[1]<=5)
        p['stats']['kills']+=1;p['stats']['first']+=int(first);p['stats']['trades']+=trade;b['p']['stats']['deaths']+=1
        p['money']=min(16000,p['money']+equipment.WEAPONS[p['weapon']]['reward'])
        event('kill',actor=a['aid'],target=b['aid'],weapon=p['weapon'],node=b['node'],first=first,trade=trade,assist=helper['aid'] if helper else None)
        first=False;last=(a['aid'],clock)
    def exchange(stage,node,edge): # edge is relative to T
        nonlocal clock
        clock+=rng.randint(2,4);a=choose(att,stage);b=choose(ct,stage);move(a,node);move(b,node)
        chance=odds(skill(a,stage)-skill(b,stage)+edge+.09*(len(live(att))-len(live(ct))))
        w,l=(a,b) if rng.random()<chance else (b,a)
        if rng.random()<.55 and w['hp']>1:hit(l,w,min(w['hp']-1,rng.randint(12,54)))
        # Encounters are short exchanges, not one instantaneous damage packet.
        if l['hp']>45 and w['p']['weapon']!='awp':
            hit(w,l,rng.randint(25,43));clock+=1
        hit(w,l,l['hp'])
    def use(t,stage,node):
        ls=[a for a in live(t) if a['p']['grenades']]
        if not ls:return 0.
        a=rng.choice(ls);p=a['p'];g=p['grenades'].pop(0);p['utility']=len(p['grenades'])
        event('grenade',actor=a['aid'],node=node,grenade=g,until=clock+4)
        return (.06+.009*attr(a,'Grenades'))*(1.15 if g in ('flash','smoke') else .9)
    def coord(t):
        lead=actors[t][0]
        return (.32*attr(lead,'Leader')+.33*crew(t,'Tactic')+.35*crew(t,'Teamwork')) if lead['hp'] else (.5*crew(t,'Tactic')+.5*crew(t,'Teamwork'))
    # Map approach and return lengths affect space/time, not a preset side win rate.
    def distance(start,end):
        import heapq
        q=[(0,start)];seen=set()
        while q:
            cost,node=heapq.heappop(q)
            if node==end:return cost
            if node in seen:continue
            seen.add(node)
            for x,y in graph['edges']:
                if node in (x,y):heapq.heappush(q,(cost+map_rules.travel_time(graph,x,y),y if x==node else x))
        raise ValueError('disconnected map')
    clock=max(5,int(distance('T',opening))+rng.randint(0,4)+{'fast':-3,'slow':4,'balanced':0}[cmds[att]['pace']])
    # A set defense has time to prepare; an aggressive push gives that up.
    setup=0 if defense=='push' else .15 if defense=='retake' else .23
    pace={'fast':-.06,'slow':.06,'balanced':0.}[cmds[att]['pace']]
    # Coordination matters most at the team decision, rather than counting
    # the same IGL advantage at full weight in every individual encounter.
    pressure=.012*(coord(att)-coord(ct))-setup+pace*(1 if defense=='push' else -1 if defense=='retake' else 0)
    matchup={('rush','push'):.18,('contact','push'):.22,('fake','stack'):.33,('split','stack'):.18,('rush','stack'):-.30,('execute','retake'):.18}
    edge=pressure+matchup.get((attack,defense),0.)
    if defense=='stack':edge+=-.32 if site==sites[ct] else .32
    for stage,node in [('opening',opening),('control',lane)]:
        utility=[use(t,stage,node) if cmds[t]['utility']=='early' or (stage=='control' and cmds[t]['utility']=='balanced') else 0 for t in (0,1)]
        exchange(stage,node,edge+utility[att]-utility[ct])
    clock+=rng.randint(3,6)
    site_edge=edge+max(-.23,min(.23,(distance('CT',site)-distance('T',site))*.012))
    site_edge+=use(att,'site',site)-use(ct,'site',site)
    exchange('site',site,site_edge)
    prob=odds(.43+.50*(len(live(att))-len(live(ct)))+site_edge+(.28 if defense=='retake' else 0))
    planted=rng.random()<prob
    if not planted:
        exchange('site',site,site_edge)
        if live(att) and live(ct):planted=rng.random()<odds(.4+.55*(len(live(att))-len(live(ct)))+site_edge)
    if planted:
        clock+=4;a=choose(att,'site');move(a,site);a['p']['stats']['plants']+=1;a['p']['money']=min(16000,a['p']['money']+300)
        plant_time=clock;event('plant',actor=a['aid'],node=site,explode_at=clock+40)
    reason=None
    while live(att) and live(ct):
        t=ct if planted else att
        if len(live(t))==1 and len(live(1-t))>=3 and cmds[t]['save']!='never':
            a=live(t)[0]
            if equipment.WEAPONS[a['p']['weapon']]['value']>=2 and rng.random()<(.88 if cmds[t]['save']=='early' else .57):
                event('save',actor=a['aid']);move(a,'CT' if t==ct else 'T')
                reason='explosion' if planted else 'timeout';break
        exchange('retake' if planted else 'site',site,.10+.012*(coord(att)-coord(ct)) if planted else site_edge)
    if reason=='explosion':clock=plant_time+40;event('explode',node=site);winner=att
    elif reason=='timeout':clock=max(clock,110);winner=ct
    elif not live(ct):winner=att;reason='elimination'
    elif not planted:winner=ct;reason='elimination'
    else:
        a=min(live(ct),key=lambda a:not a['p']['kit']);duration=5 if a['p']['kit'] else 10;move(a,site)
        event('defusing',actor=a['aid'],node=site,duration=duration)
        if clock+duration<=plant_time+40:
            clock+=duration;event('defuse',actor=a['aid'],node=site);a['p']['stats']['defuses']+=1;a['p']['money']=min(16000,a['p']['money']+300);winner=ct;reason='defuse'
        else:clock=plant_time+40;event('explode',node=site);winner=att;reason='explosion'
    economy=[]
    for t in (0,1):
        win=t==winner
        for a in actors[t]:
            p=a['p'];income=(3500 if reason in ('explosion','defuse') else 3250) if win else LOSS[m['loss'][t]]
            if not win and t==att:income=income+800 if planted else 0 if reason=='timeout' and a['hp'] else income
            p['money']=min(16000,p['money']+income)
            if not a['hp']:equipment.clear(p)
            economy.append(dict(actor=a['aid'],money=p['money'],income=income,alive=bool(a['hp']),weapon=p['weapon']))
        m['loss'][t]=max(0,m['loss'][t]-1) if win else min(4,m['loss'][t]+1)
    m['round']+=1;m['score'][winner]+=1;score=list(m['score'])
    base=0 if n<24 else 12+3*((n-24)//6)
    if score[winner]>=base+(13 if n<24 else 4):m['winner']=winner
    event('round_end',winner=winner,reason=reason,score=score)
    result=dict(number=n+1,winner=winner,reason=reason,ct=ct,score=score,duration=clock,start=starts,events=events,economy=economy,commands=cmds)
    m['history'].append(result);return result

def summary(m):
    rows=[dict(team=t,id=p['id'],name=p['name'],role=p['role'],**p['stats'],adr=round(p['stats']['damage']/max(m['round'],1),1)) for t,s in enumerate(m['teams']) for p in s]
    return sorted(rows,key=lambda r:(r['kills'],r['damage']),reverse=True)
