"""AstrBot adapter for the original Esports Manager process on this host."""
import copy
import json
import secrets
import re
import urllib.error
import urllib.request
from pathlib import Path

VERSION='em2026-1.1.6'
ALIASES=json.loads(Path(__file__).with_name('native_aliases.json').read_text())
REVERSE={v:k for k,v in ALIASES.items()}

class Unavailable(Exception):pass

def club_catalog(players):
    groups={}
    for p in players.values():groups.setdefault(p.get('team',''),[]).append({'id':p['id'],'name':p['name']})
    clubs=[]
    for name,roster in sorted(groups.items(),key=lambda x:x[0].casefold()):
        missing=[p['name'] for p in roster if p['id'] not in ALIASES]
        reason=f'当前卡池仅有 {len(roster)} 名选手' if len(roster)!=5 else ('原游戏未匹配：'+', '.join(missing) if missing else '')
        clubs.append({'id':name,'name':name,'players':roster,'available':not reason,'reason':reason})
    return clubs

def resolve_club(value,clubs):
    if not isinstance(value,str):raise ValueError('请选择两支战队。')
    aliases={'天禄':'TYLOO','lvg':'Lynn Vision','navi':'Natus Vincere','蒙古队':'The MongolZ','蒙古':'The MongolZ','100t':'100 Thieves'}
    value=aliases.get(value.casefold(),value)
    key=lambda s:re.sub(r'[^a-z0-9\u4e00-\u9fff]','',s.casefold())
    club=next((c for c in clubs if key(c['id'])==key(value)),None)
    if not club:raise ValueError('未找到战队，发送 #模拟战队 查看可用名单。')
    if not club['available']:raise ValueError(club['name']+' 暂不可用：'+club['reason'])
    return club

def request(path,body=None,key=''):
    try:
        config=json.loads(Path(__file__).with_name('native_connection.json').read_text())
        headers={'Authorization':'Bearer '+config['token']}
        if key:headers['Idempotency-Key']=key
        raw=json.dumps(body).encode() if body is not None else None
        if raw is not None:headers['Content-Type']='application/json'
        req=urllib.request.Request(config['url'].rstrip('/')+path,data=raw,headers=headers)
        opener=urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(req,timeout=3) as response:return json.load(response)
    except (OSError,ValueError,KeyError,urllib.error.URLError) as exc:
        raise Unavailable('原游戏模拟服务暂不可用，正在等待恢复。') from exc

def ensure_ready():
    health=request('/health')
    if not health.get('can_simulate') or not health.get('verified',{}).get('bo3'):raise Unavailable('原游戏 BO3 服务尚未就绪。')

def lineups(teams,players,make_player,training=False):
    result=copy.deepcopy(teams)
    occupied={p['id'] for t in teams for p in t if not p['id'].startswith('trainee-')}
    pool=[p for p in players if p in ALIASES and p not in occupied]
    for team in result:
        for i,p in enumerate(team):
            if p['id'].startswith('trainee-') and training:
                pid=secrets.choice(pool);pool.remove(pid)
                team[i]=make_player(pid,players[pid]['name'],p['role']);team[i]['temporary']=True
            elif p['id'] not in ALIASES:raise ValueError(f"原游戏尚未匹配选手 {p['name']}，请先调整阵容。")
    if len({p['id'] for t in result for p in t})!=10:raise ValueError('原游戏需要双方十名不同的选手。')
    return result

def submit(s):
    return request('/v1/matches',{'teams':[[p['id'] for p in t] for t in s['rosters']],'best_of':3,
        'maps':[m['name'] for m in s['maps']],'ct':[m['ct'] for m in s['maps']],'pace':s.get('native_pace','standard')},f"qq-league:{s['gid']}:{s['id']}")

def update(s,job):
    s['native_job']=job['id'];s['native_stage']=job.get('stage',job['status'])
    s['status']='native_queued' if job['status'] in ('queued','starting') else 'native_running'
    if job['status']=='running' and isinstance(job.get('started'),(int,float)):
        s['deadline']=job['started']+4500
    s.pop('native_error',None)
    if job.get('telemetry',{}).get('source')=='original-game-events':
        s['native_details']=job['telemetry']
    progress=job.get('progress')
    if progress:
        s['native_progress']=progress;s['map_index']=progress['current_map']
        s.setdefault('native_map_stats',{})[str(progress['current_map'])]=progress['teams']
        series=[0,0]
        for m in progress['maps'][:progress['current_map']]:
            if m['score'][0]!=m['score'][1]:series[int(m['score'][1]>m['score'][0])]+=1
        s['series']=series
    if job['status']=='completed':
        result=job['result']
        if result.get('origin')!='original-game' or result.get('engine_version')!='1.1.6':raise ValueError('原游戏来源校验失败。')
        if result.get('pace','standard')!=s.get('native_pace','standard'):raise ValueError('原游戏模拟速度与请求不符。')
        expected=[[ALIASES[p['id']] for p in t] for t in s['rosters']]
        if len(result['maps']) not in (2,3) or max(result['score'])!=2:raise ValueError('原游戏返回的 BO3 结果不完整。')
        wins=[0,0]
        for i,m in enumerate(result['maps']):
            if max(m['score'])<13 or abs(m['score'][0]-m['score'][1])<2:raise ValueError('原游戏地图尚未结束。')
            wins[int(m['score'][1]>m['score'][0])]+=1
            if m['name']!=s['maps'][i]['name']:raise ValueError('原游戏结果地图与禁选不符。')
            if any(len(m['players'][t])!=5 or {p['alias'] for p in m['players'][t]}!=set(expected[n]) for n,t in enumerate(result['teams'])):raise ValueError('原游戏结果阵容与冻结阵容不符。')
        if wins!=result['score']:raise ValueError('原游戏系列赛比分校验失败。')
        s['native_result']=result;s['series']=result['score'];s['map_index']=len(result['maps'])-1

def public(s,out,detail):
    out['native']={'engine':'Esports Manager 2026 1.1.6','headless':True,'stage':s.get('native_stage'),
        'job':s.get('native_job'),'error':s.get('native_error'),'pace':s.get('native_pace','standard')}
    out['coach_status']=['original','original']
    out['completed']=[]
    lookup={p['id']:dict(p,team=i) for i,t in enumerate(s['rosters']) for p in t}
    result=s.get('native_result');progress=s.get('native_progress',{})
    if detail:
        team_ids=result['teams'] if result else [t['id'] for t in progress.get('teams',[])]
        def team_index(value):return team_ids.index(value) if value in team_ids else None
        def actor(value):return lookup.get(REVERSE.get(value),{})
        def loadouts(teams):
            rows=[]
            for row in teams:
                data=row.get('data',row);idx=team_index(data.get('id'))
                players=[]
                for p in data.get('players',[]):
                    who=actor(p['id'])
                    players.append(dict(p,id=who.get('id'),name=who.get('name','未匹配选手')))
                rows.append({'team':idx,'side':row.get('side'),'call':row.get('call'),'tactic':row.get('tactic'),'players':players})
            return rows
        details=copy.deepcopy(s.get('native_details'))
        if details:
            for r in details['rounds']:
                r['attack']=team_index(r.get('attack'));r['defence']=team_index(r.get('defence'))
                for key in ('initial','loadouts','end_loadouts'):
                    r[key]=loadouts(r.get(key,[]))
                for e in r['events']:
                    if 'team_id' in e:e['team']=team_index(e.pop('team_id'))
                    for field in ('actor','target','assist'):
                        if field in e and e[field]:
                            who=actor(e[field]);e[field]=who.get('id');e[field+'_name']=who.get('name','未匹配选手');e[field+'_team']=who.get('team')
            out['native']['details']=details
        live=progress.get('live')
        if live:
            live=copy.deepcopy(live);live['teams']=loadouts(live.get('teams',[]));live['map_index']=progress['current_map']
            if 0<=live['map_index']<len(progress['maps']):live['round']=progress['maps'][live['map_index']]['rounds']
            out['native']['live']=live
    maps=result['maps'] if result else progress.get('maps',[])[:s.get('map_index',0)+1]
    for i,m in enumerate(maps):
        score=m['score'];rounds=sum(score);stats=[]
        if result:
            players=[dict(p,team=t) for t,tid in enumerate(result['teams']) for p in m['players'][tid]]
        else:
            players=[dict(p,alias=p['id'],team=t) for t,tm in enumerate(s.get('native_map_stats',{}).get(str(i),[])) for p in tm['players']]
        for p in players:
            who=lookup.get(REVERSE.get(p['alias']))
            if not who:continue
            stats.append({'id':who['id'],'name':who['name'],'role':who['role'],'team':p['team'],
                **{k:p[k] for k in ('kills','deaths','assists','damage')},
                'adr':round(p['damage']/rounds,1) if rounds else 0,'hp':p.get('hp'),'money':p.get('money')})
        winner=int(score[1]>score[0]) if result or i<s.get('map_index',0) else None
        out['completed'].append({'name':s['maps'][i]['name'],'score':score,'round':rounds,'winner':winner,
            'ct':None,'stats':stats,'history':[]})
    if maps:out['score']=maps[-1]['score'];out['map_name']=s['maps'][len(maps)-1]['name']
    if not detail:out.pop('completed',None)
    return out
