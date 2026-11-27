"""Deterministic, event-driven CS-style BO3 simulation. No network or database I/O."""
import copy
import hashlib
import math
import random
from collections import deque

from . import duels, equipment, map_rules
import heapq

VERSION = '4.1.0'
ROLES = ('IGL', 'AWPer', 'Entry', 'Lurker', 'Support')
TACTICS = ('default','execute','split','fake','contact','rush','push','stack','retake','eco','force','anti')
MAP_NAMES = ('Dust2', 'Mirage', 'Inferno', 'Nuke', 'Ancient', 'Anubis', 'Overpass')
MAPS = map_rules.MAPS
WEAPONS = equipment.WEAPONS
LOSS = [1400,1900,2400,2900,3400]


def rng_for(seed, *parts):
    return random.Random(int.from_bytes(hashlib.sha256((seed+'|'+':'.join(map(str,parts))).encode()).digest(),'big'))


def player(pid, name, role, percentile=None, profile=None):
    p=percentile or {k:50 for k in ('kills','damage','first_kills','assists','trade_kills','survival')}
    scaled={k:55+.30*float(p.get(k,50)) for k in ('kills','damage','first_kills','assists','trade_kills','survival')}
    fire=(scaled['kills']+scaled['damage'])/2
    # Preserve measured gaps at the top of the pool, where percentile ranks compress.
    # This is a bounded game calibration, not an official ability or duel probability.
    raw=(profile or {}).get('raw',{});rounds=max(0,(profile or {}).get('rounds',0))
    if rounds and all(k in raw for k in ('kills','damage')):
        confidence=rounds/(rounds+200)
        measured=70+60*(raw['kills']-.68)+.35*(raw['damage']-75)
        fire=max(50,min(92,70+(measured-70)*confidence))
    return {'id':pid,'name':name,'role':role,'fire':fire,
            'opening':scaled['first_kills'],'support':scaled['assists'],'trade':scaled['trade_kills'],
            'survival':scaled['survival'],'money':800,'weapon':'pistol','armor':False,'armor_hp':0,'helmet':False,'kit':False,'grenades':[],'utility':0,
            'stats':{'kills':0,'deaths':0,'assists':0,'damage':0,'first':0,'trades':0,'plants':0,'defuses':0}}


def start_map(rosters, name, ct_team=0):
    teams=copy.deepcopy(rosters)
    for squad in teams:
        for p in squad:
            equipment.clear(p,800)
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
            for p in squad:equipment.clear(p,amount)


def buy(p,tactic,pistol_round,focused=False,side='T',loadout='balanced'):
    policy=tactic if tactic in equipment.BUYS else 'auto'
    needed=WEAPONS['m4a4' if side=='CT' else 'ak47']['price']+(650 if p.get('armor_hp',0)<50 else 0)
    if policy=='auto' and not pistol_round and not focused and p['weapon']=='pistol' and p['money']<needed:
        policy='eco'
    return equipment.buy(p,policy,pistol_round,side,loadout,focused)


def command(cmd):
    cmd=dict(cmd or {})
    choices={'tactic':TACTICS,'site':('auto','A','B'),'pace':('balanced','slow','fast'),
             'save':('normal','never','early'),'utility':('balanced','early','late'),
             'budget':equipment.BUYS,'loadout':equipment.LOADOUTS}
    for k,values in choices.items():
        if cmd.get(k) not in values:cmd[k]=values[0]
    if cmd['tactic'] in ('eco','force','anti'):
        cmd['budget']=cmd['tactic'];cmd['tactic']='default'
    return cmd


def initial_target(p,index,team,ct,cmd,target):
    tactic=cmd['tactic']
    if team!=ct:
        if tactic=='fake' and index<2:return ('B' if target=='A' else 'A')+'entry'
        if tactic=='split' and index in (2,3):return 'mid'
        if tactic in ('default','contact') and p['role']=='Lurker':return 'mid'
        return target+'entry' if tactic in ('default','execute','fake','contact') else target
    if tactic=='push' and index<3:return 'mid' if index<2 else target+'entry'
    if tactic=='retake':return 'link' if index in (1,3,4) else 'A' if index==0 else 'B'
    if tactic=='stack' and index<4:return target
    if cmd['site'] in ('A','B') and index in (1,4):return cmd['site']
    return 'A' if index<2 else 'B' if index<4 else 'link'


def route(graph,start,end):
    if start==end:return []
    queue=[(0,start,[])];seen={}
    while queue:
        cost,at,path=heapq.heappop(queue)
        if at in seen:continue
        seen[at]=cost
        if at==end:return path
        for a,b in graph['edges']:
            other=b if a==at else a if b==at else None
            if other is None or other in seen:continue
            heapq.heappush(queue,(cost+map_rules.travel_time(graph,at,other),other,path+[other]))
    return []


def simulate_round(m, commands, seed, map_number):
    """Advance one round in-place. Each casualty and stat is backed by an event."""
    if m['winner'] is not None:raise ValueError('地图已结束')
    reset_economy(m)
    round_no=m['round']+1;ct=ct_side(m);terror=1-ct
    rng=rng_for(seed,map_number,round_no)
    graph=MAPS[m['name']];events=[];actors=[];drops=[];first=False;last_deaths=[]
    def event(t,kind,**details):events.append({'t':t,'kind':kind,**details})
    cmds=[command(c) for c in commands]
    for team,cmd in enumerate(cmds):
        if team==ct:
            if cmd['tactic']=='rush':cmd['tactic']='push'
            if cmd['tactic'] not in ('default','push','stack','retake'):cmd['tactic']='default'
        elif cmd['tactic'] in ('push','stack','retake'):cmd['tactic']='default'
    target=cmds[terror]['site'] if cmds[terror]['site']!='auto' else rng.choice(['A','B'])
    starts=[];effects=[];observed=[{},{}]
    for team,squad in enumerate(m['teams']):
        cmd=cmds[team];side='CT' if team==ct else 'T'
        for i,p in enumerate(squad):
            spent=buy(p,cmd['budget'],m['round'] in (0,12),p['id']==cmd.get('focus'),side,cmd['loadout'])
            event(0,'buy',actor=f'{team}:{i}',weapon=p['weapon'],spent=spent,armor=p['armor'],utility=p['utility'],items=p['last_buy'])
        if m['round'] not in (0,12):
            for drop in equipment.team_drops(squad,cmd['budget'],side):
                event(0,'team_drop',actor=f"{team}:{drop['from']}",target=f"{team}:{drop['to']}",weapon=drop['weapon'],spent=drop['spent'])
        defend_target=cmd['site'] if cmd['site']!='auto' else rng.choice(['A','B'])
        event(0,'tactic',team=team,tactic=cmd['tactic'],site=target if team==terror else defend_target)
        for i,p in enumerate(squad):
            aid=f'{team}:{i}';node='CT' if team==ct else 'T'
            end=initial_target(p,i,team,ct,cmd,target if team==terror else defend_target)
            a={'aid':aid,'p':p,'team':team,'index':i,'hp':100,'node':node,'route':route(graph,node,end),'next_move':2+i,
               'travel_to':None,'pocket':i%3,'weapon_ready':0,'damage_by':{},'saving':False,'last_shot':-10,'last_hurt':-10,'blind_until':0,'next_grenade':8,'committed':False}
            actors.append(a);starts.append({'aid':aid,'name':p['name'],'role':p['role'],'team':team,'node':node,'hp':100,
                'weapon':p['weapon'],'grenades':list(p['grenades']),'kit':p['kit'],'armor':p['armor'],'helmet':p['helmet']})
    bomb=None;plant_start=None;defuse_start=None;winner=None;reason=None;spotted={}
    def alive(team):return [a for a in actors if a['team']==team and a['hp']>0]
    def kill(victim,killer,t,kind='kill'):
        nonlocal first
        victim['hp']=0;victim['p']['stats']['deaths']+=1
        drops.append({'node':victim['node'],'weapon':victim['p']['weapon'],'kit':victim['p']['kit'],'grenades':list(victim['p']['grenades'])})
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
            killer['p']['money']=min(16000,killer['p']['money']+(300 if kind=='grenade_kill' else WEAPONS[killer['p']['weapon']]['reward']))
            last_deaths.append({'t':t,'killer':killer['aid'],'team':victim['team']})
        event(t,kind,actor=killer['aid'] if killer else None,target=victim['aid'],node=victim['node'],
              weapon=('grenade' if kind=='grenade_kill' else killer['p']['weapon']) if killer else None,assist=assistant,first=opening,trade=traded)
    def hurt(v,a,amount,t,weapon,hitgroup=None):
        actual=min(v['hp'],max(0,int(amount)))
        v['hp']-=actual;v['last_hurt']=t;a['p']['stats']['damage']+=actual
        v['damage_by'][a['aid']]=v['damage_by'].get(a['aid'],0)+actual
        event(t,'hit',actor=a['aid'],target=v['aid'],damage=actual,hp=v['hp'],node=v['node'],weapon=weapon,hitgroup=hitgroup)
        if v['hp']<=0:kill(v,a,t,'grenade_kill' if weapon in equipment.GRENADES else 'kill')
    def active(kind,node,t):return [e for e in effects if e['kind']==kind and e['node']==node and e['until']>t]
    def use(a,kind,node,t):
        # Three abstract cover pockets per region; a grenade cannot cover the
        # whole bombsite. These are not measured world coordinates or hitboxes.
        targets=[v for v in alive(1-a['team']) if v['node']==node]
        pocket=rng.choice(targets)['pocket'] if targets else rng.randrange(3)
        a['weapon_ready']=t+1
        event(t,'utility_area',actor=a['aid'],node=node,pocket=pocket,grenade=kind)
        a['p']['grenades'].remove(kind);a['p']['utility']=len(a['p']['grenades']);a['next_grenade']=t+3
        observed[1-a['team']][node]=t
        duration={'smoke':18,'molotov':7,'incendiary':5.5,'flash':2,'he':0,'decoy':12}[kind]
        if kind=='smoke':
            for f in active('fire',node,t):f['until']=t;event(t,'extinguish',node=node,actor=a['aid'])
            effects.append({'kind':'smoke','node':node,'until':t+duration,'actor':a,'clear_until':0})
        elif kind in ('molotov','incendiary'):
            if not active('smoke',node,t):effects.append({'kind':'fire','node':node,'until':t+duration,'actor':a,'pocket':pocket})
            else:duration=0;event(t,'extinguish',node=node,actor=a['aid'])
        elif kind=='flash':
            for v in alive(1-a['team']):
                if v['node']==node and v['pocket']==pocket:
                    blind=1.5+max(0,min(1,(a['p']['support']-55)/30))
                    blind*=.35 if rng.random()<.35 else 1
                    v['blind_until']=max(v['blind_until'],t+blind);event(t,'blind',actor=a['aid'],target=v['aid'],until=t+blind,node=node)
        elif kind=='he':
            for e in active('smoke',node,t):e['clear_until']=t+3;event(t,'smoke_gap',node=node,until=t+3)
            for v in list(alive(1-a['team'])):
                if v['node']==node and v['pocket']==pocket:hurt(v,a,rng.randint(22,45)*(.7 if v['p']['armor'] else 1),t,'he')
        event(t,'grenade',actor=a['aid'],node=node,grenade=kind,until=t+duration)
    for t in range(1,156):
        burned=set()
        for f in effects:
            if f['kind']=='fire' and f['until']>t:
                for v in list(alive(1-f['actor']['team'])):
                    if v['node']==f['node'] and v['pocket']==f['pocket'] and v['aid'] not in burned:
                        hurt(v,f['actor'],8,t,'molotov');burned.add(v['aid'])
                        # Step out of the burning patch instead of standing in it forever.
                        v['pocket']=(v['pocket']+1)%3;event(t,'take_cover',actor=v['aid'],node=v['node'])
        # Defenders rotate on locally seen/heard contacts, not hidden enemy counts.
        for team in (0,1):
            for a in alive(team):
                for v in alive(1-team):
                    adjacent=(a['node'],v['node']) in graph['edges'] or (v['node'],a['node']) in graph['edges']
                    same_level=graph.get('levels',{}).get(a['node'],0)==graph.get('levels',{}).get(v['node'],0)
                    visible=a['node']==v['node'] or (same_level and adjacent and v['node'] in sum(graph['approach'].values(),[]) and not active('smoke',v['node'],t))
                    if visible:observed[team][v['node']]=t
        order=[a for a in actors if a['hp']>0];rng.shuffle(order)
        for a in order:
            if a['hp']<=0:continue
            team=a['team'];cmd=cmds[team];enemies=alive(1-team)
            if not enemies and not bomb:continue
            if cmd['save']!='never' and t>50 and len(alive(team))<=1 and len(enemies)>=3:
                late=bomb and team==ct and t-bomb['at']> (22 if cmd['save']=='early' else 32)
                hopeless=not bomb and team==terror and t> (78 if cmd['save']=='early' else 96)
                if (late or hopeless) and WEAPONS[a['p']['weapon']]['value']>=2 and not a['saving']:
                    a['saving']=True;a['route']=route(graph,a['node'],'CT' if team==ct else 'T');event(t,'save',actor=a['aid'])
            if bomb and not a['saving'] and a['node']!=bomb['site']:
                a['route']=route(graph,a['node'],bomb['site'])
            elif team==ct and not a['saving'] and not bomb and t>=8:
                report_zones=tuple(['A','B']+sum(graph['approach'].values(),[])) if a['index'] in (1,3,4) or cmd['tactic']=='retake' else ('A','B')
                reports=[(when,node) for node,when in observed[ct].items() if t-when<=12 and node in report_zones]
                if reports:
                    _,hot=max(reports);site=hot if hot in ('A','B') else next(site for site,entries in graph['approach'].items() if hot in entries)
                    delay=2 if cmd['tactic']=='retake' or a['index']==4 else 8
                    first_report=spotted.setdefault(hot,t)
                    if t-first_report>=delay and a['node']!=site:a['route']=route(graph,a['node'],site)
            elif team==terror and not a['saving'] and not bomb:
                go={'default':28,'execute':22,'split':12,'fake':36,'contact':35,'rush':0}.get(cmd['tactic'],24)
                go+=5 if cmd['pace']=='slow' else -4 if cmd['pace']=='fast' else 0
                if t>=go and not a['committed']:
                    flanking=(cmd['tactic']=='split' and a['index'] in (2,3)) or (cmd['tactic'] in ('default','contact') and a['p']['role']=='Lurker')
                    via=graph['flank'][target] if flanking else target
                    a['route']=route(graph,a['node'],via)+route(graph,via,target);a['committed']=True
                    if cmd['tactic']=='fake':event(t,'rotate',actor=a['aid'],node=target)
            # Utility is thrown at the next contested region before crossing it.
            utility_time={'early':7,'balanced':14,'late':40}[cmd['utility']]
            if cmd['tactic']=='rush':utility_time=min(utility_time,7)
            throw_node=a['route'][0] if a['route'] else a['node']
            if team==ct and a['node'] in ('A','B') and not bomb:throw_node=graph['approach'][a['node']][0]
            local_contact=any(v['node']==a['node'] for v in enemies)
            if local_contact:throw_node=a['node']
            if team==ct and cmd['utility']=='balanced':utility_time=8
            inv=a['p']['grenades']
            if a['blind_until']<=t and t>=a['next_grenade'] and inv and t>=utility_time and throw_node not in ('T','CT'):
                choices=[]
                if active('fire',throw_node,t) and 'smoke' in inv:choices=['smoke']
                elif local_contact:choices=['flash','he','molotov','incendiary']
                elif a['route'] and (team==terror or throw_node in observed[team]):choices=['smoke','flash','molotov','incendiary','he']
                elif team==ct and t-observed[ct].get(throw_node,-100)<8:choices=['incendiary','smoke','flash','he']
                elif cmd['tactic']=='fake' and a['index']<2 and t<30:choices=['smoke','flash','he','molotov']
                for g in choices:
                    if g not in inv:continue
                    if g=='smoke' and active('smoke',throw_node,t):continue
                    if g in ('molotov','incendiary') and active('smoke',throw_node,t):continue
                    use(a,g,throw_node,t);break
            if a['hp']<=0:continue
            enemies=alive(1-team)
            nearby=[v for v in enemies if v['node']==a['node']]
            if not nearby and a['route']:
                # Arrive only after traversing the edge; drawing distance never sets speed.
                if a['travel_to'] is None:
                    dest=a['route'][0]
                    burning=active('fire',dest,t)
                    if burning and not a['saving']:continue
                    pace=1.25 if cmd['tactic'] in ('rush','push') else .75 if cmd['tactic']=='contact' else 1
                    pace*=1.12 if cmd['pace']=='fast' else .88 if cmd['pace']=='slow' else 1
                    a['travel_to']=dest;a['next_move']=t+max(1,math.ceil(map_rules.travel_time(graph,a['node'],dest)/pace))
                if t>=a['next_move']:
                    old=a['node'];dest=a['travel_to'];a['travel_to']=None
                    if active('fire',dest,t) and not a['saving']:continue
                    goal=a['route'][-1];a['node']=dest;a['pocket']=rng.randrange(3)
                    if a['route'][0]==dest:a['route'].pop(0)
                    else:a['route']=route(graph,dest,goal)
                    event(t,'move',actor=a['aid'],source=old,node=a['node'])
                    if cmd['tactic']!='contact':
                        if any(v['node']==a['node'] or (v['node'],a['node']) in graph['edges'] or (a['node'],v['node']) in graph['edges'] for v in enemies):observed[1-team][a['node']]=t
                    nearby=[v for v in enemies if v['node']==a['node']]
            elif nearby:a['travel_to']=None
            for drop in list(drops):
                if drop['node']==a['node']:
                    if team==ct and drop.get('kit') and not a['p']['kit']:
                        a['p']['kit']=True;drop['kit']=False;event(t,'kit_pickup',actor=a['aid'])
                    for g in list(drop.get('grenades',[])):
                        if equipment.can_carry(a['p']['grenades'],g):a['p']['grenades'].append(g);drop['grenades'].remove(g);event(t,'grenade_pickup',actor=a['aid'],grenade=g)
                    a['p']['utility']=len(a['p']['grenades'])
                if drop['node']==a['node'] and WEAPONS[drop['weapon']]['value']>WEAPONS[a['p']['weapon']]['value']:
                    old=a['p']['weapon'];a['p']['weapon']=drop['weapon'];drop['weapon']='pistol'
                    drops.append({'node':a['node'],'weapon':old});event(t,'pickup',actor=a['aid'],weapon=a['p']['weapon']);break
            # Shared-zone exchanges remain a regional approximation, not precise sightlines.
            if not nearby:continue
            if a['blind_until']>t or t<a['weapon_ready']:continue
            obscured=any(e.get('clear_until',0)<=t for e in active('smoke',a['node'],t))
            noisy=(defuse_start if team==terror else plant_start)
            audible=next((v for v in nearby if noisy and v['aid']==noisy['actor']),None)
            if obscured and audible is None:continue
            if t-a['last_shot']<(2 if a['p']['weapon']=='awp' else 1):continue
            v=audible if obscured else rng.choice(nearby);weapon=WEAPONS[a['p']['weapon']]
            friends=sum(b['hp']>0 and b['team']==team and b['node']==a['node'] for b in actors)-1
            aim=.46+(a['p']['fire']-v['p']['fire'])/150+(.04 if a['p']['weapon']=='awp' else weapon['aim'])+min(2,friends)*.025
            ev=duels.evidence(m.get('duels',{}),a['p']['id'],v['p']['id'],m['name'],.5+(a['p']['fire']-v['p']['fire'])/150)
            aim+=ev['adjustment']
            if any(t-d['t']<=5 and d['team']==team for d in last_deaths):aim+=(a['p']['trade']-70)/350
            aim-=(v['p']['survival']-70)/500
            aim+=.065 if team==ct and a['last_shot']<0 and cmd['tactic']!='rush' else 0
            if a['p']['role']=='AWPer' and a['p']['weapon']=='awp' and a['node'] in graph['long']:aim+=.10
            if not first and a['p']['role']=='Entry':aim+=(a['p']['opening']-70)/250+.02
            if cmd['pace']=='slow':aim+=.015
            if obscured:aim*=.45  # local plant/defuse sound allows inaccurate smoke spam
            a['last_shot']=t;observed[1-team][a['node']]=t
            event(t,'shot',actor=a['aid'],target=v['aid'],node=a['node'],h2h=ev['adjustment'],samples=ev['samples'])
            if rng.random()<max(.16,min(.80,aim)):
                # AWP torso hits are lethal through armor; only explicit leg hits are not.
                # The former random multiplier made a torso hit arbitrarily do 94 HP.
                hitgroup='leg' if a['p']['weapon']=='awp' and rng.random()<.20 else 'body'
                damage=(85 if hitgroup=='leg' else 115) if a['p']['weapon']=='awp' else int(weapon['damage']*rng.uniform(.85,1.15)*(.82 if v['p']['armor'] else 1))
                if a['p']['weapon']!='awp' and rng.random()<.18:
                    damage=int(damage*(1.15 if v['p']['helmet'] and a['p']['weapon']!='ak47' else 1.8))
                if v['p']['armor']:
                    v['p']['armor_hp']=max(0,v['p']['armor_hp']-int(damage*.25));v['p']['armor']=v['p']['armor_hp']>0
                hurt(v,a,damage,t,a['p']['weapon'],hitgroup)
        ta,ca=alive(terror),alive(ct)
        if not ca:winner=terror;reason='elimination';break
        if not ta and not bomb:winner=ct;reason='elimination';break
        if not bomb:
            planters=[a for a in ta if a['node'] in ('A','B') and a['last_hurt']<t-1 and (not any(c['node']==a['node'] for c in ca) or any(f.get('clear_until',0)<=t for f in active('smoke',a['node'],t)))]
            if planters and t<=110:
                p=planters[0]
                if plant_start is None or plant_start['actor']!=p['aid']:plant_start={'at':t,'actor':p['aid']}
                if t-plant_start['at']>=3.2:
                    bomb={'site':p['node'],'at':t};p['p']['stats']['plants']+=1
                    p['p']['money']=min(16000,p['p']['money']+300);event(t,'plant',actor=p['aid'],node=p['node'],explode_at=t+40)
            else:plant_start=None
            if not bomb and t>=110:winner=ct;reason='timeout';break
        else:
            defusers=sorted([a for a in ca if a['node']==bomb['site'] and a['last_hurt']<t-1 and (not any(b['node']==a['node'] for b in ta) or any(f.get('clear_until',0)<=t for f in active('smoke',a['node'],t)))],key=lambda a:(not a['p']['kit'],a['aid']))
            if defusers:
                a=defusers[0]
                if defuse_start is None or defuse_start['actor']!=a['aid']:
                    defuse_start={'at':t,'actor':a['aid']};event(t,'defusing',actor=a['aid'],node=a['node'],duration=5 if a['p']['kit'] else 10)
                if t-defuse_start['at']>=(5 if a['p']['kit'] else 10):
                    a['p']['stats']['defuses']+=1;a['p']['money']=min(16000,a['p']['money']+300);winner=ct;reason='defuse';event(t,'defuse',actor=a['aid'],node=a['node']);break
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
            if a['hp']<=0:equipment.clear(a['p'])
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
