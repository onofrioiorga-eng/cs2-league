"""Auditable 2026 opponent evidence. Missing evidence is neutral, never imputed."""
import copy
import json
from pathlib import Path

MAP_KEYS={'Dust2':'de_dust2','Mirage':'de_mirage','Inferno':'de_inferno','Nuke':'de_nuke',
          'Ancient':'de_ancient','Anubis':'de_anubis','Overpass':'de_overpass'}

def load(path=None):
    path=Path(path) if path else Path(__file__).with_name('duel-data.json')
    if not path.exists():return {'version':'unavailable','pairs':{},'sources':{}}
    return json.loads(path.read_text(encoding='utf8'))

def snapshot(data,rosters):
    out={k:copy.deepcopy(data.get(k)) for k in ('version','year','from','through','source','fetched_at','scope')}
    out['coverage']={'maps':len(data.get('sources',{})),'pairs':len(data.get('pairs',{})),'failed':len(data.get('failed',[]))}
    out['pairs']={}
    people={p['id']:p for squad in rosters for p in squad}
    for attacker in rosters[0]:
        for defender in rosters[1]:
            a,b=sorted((attacker['id'],defender['id']));key=a+'|'+b
            rows=data.get('pairs',{}).get(key,[]) if a!=b else []
            record={'a':a,'b':b,'kills_a':0,'kills_b':0,'maps':0,'by_map':{},'weapons_a':{},'weapons_b':{},'sources':[]}
            seen=set()
            for row in rows:
                gid=str(row['game']);src=data.get('sources',{}).get(gid)
                if not src or gid in seen or not '2026-01-01'<=src.get('played_at','')<'2027-01-01':continue
                seen.add(gid);record['maps']+=1
                item=record['by_map'].setdefault(src['map'],{'kills_a':0,'kills_b':0,'maps':0});item['maps']+=1
                for side in ('a','b'):
                    n=row[side];record['kills_'+side]+=n;item['kills_'+side]+=n
                    for w,count in row.get('weapons_'+side,{}).items():
                        record['weapons_'+side][w]=record['weapons_'+side].get(w,0)+count
                record['sources'].append({'game':int(gid),'map':src['map'],'date':src['played_at'][:10],
                    'url':src['url'],'api':src['api'],'sha256':src['sha256'],'kills_a':row['a'],'kills_b':row['b']})
            out['pairs'][key]=record
            baseline=.5+(people[a].get('fire',70)-people[b].get('fire',70))/150
            record['adjustments']={mp:evidence(out,a,b,mp,baseline)['adjustment'] for mp in MAP_KEYS}
    return out

def evidence(snapshot,a,b,map_name,baseline=.5):
    """Kill share is contextual historical evidence, not an isolated duel win rate.

    Annual residual shrinks toward the ability baseline with 60 pseudo-kills.
    Map residual uses 30 pseudo-kills and at most 40% weight. Cap aim adjustment
    at 6 percentage points so economy/utility/position still decide encounters.
    """
    key='|'.join(sorted((a,b)));row=snapshot.get('pairs',{}).get(key)
    if not row or a==b:return {'adjustment':0.0,'kills':0,'deaths':0,'samples':0,'map_samples':0}
    direct=a==row['a'];k=row['kills_a' if direct else 'kills_b'];d=row['kills_b' if direct else 'kills_a'];n=k+d
    base=max(.35,min(.65,baseline));annual=(k-base*n)/(n+60)
    mp=row['by_map'].get(MAP_KEYS.get(map_name,map_name),{})
    mk=mp.get('kills_a' if direct else 'kills_b',0);md=mp.get('kills_b' if direct else 'kills_a',0);mn=mk+md
    map_weight=.4*mn/(mn+30)
    residual=annual*(1-map_weight)+map_weight*(mk-base*mn)/(mn+30)
    adjustment=max(-.06,min(.06,.24*residual)) if n else 0.0
    return {'adjustment':round(adjustment,6),'kills':k,'deaths':d,'samples':n,'maps':row['maps'],
            'map_samples':mn,'map_kills':mk,'map_deaths':md}
