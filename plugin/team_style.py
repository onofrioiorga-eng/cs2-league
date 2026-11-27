"""Manager-owned defaults and map overrides for full-buy 3D coaching."""
import json
from functools import lru_cache
from pathlib import Path

SCHEMA = """CREATE TABLE IF NOT EXISTS cs_team_style(
    gid TEXT NOT NULL, uid TEXT NOT NULL, rev INTEGER NOT NULL, profile TEXT NOT NULL,
    PRIMARY KEY(gid, uid))"""
STYLES = {
    'T': {
        'balanced': ('均衡','随局面调整选招'),
        'fast': ('偏快攻','开局提速，直取包点'),
        'control': ('偏控图','先占位置，再找机会'),
        'split': ('多路夹击','从不同方向合攻包点'),
        'fake': ('假打转点','一侧佯攻，另一侧落点'),
        'lurk': ('侧翼潜伏','让自由人寻找侧翼机会'),
    },
    'CT': {
        'balanced': ('均衡','随局面调整选招'),
        'push': ('偏前压','开局向前争夺空间'),
        'hold': ('偏守点','开局稳住防守位置'),
        'info': ('中段侦察','回合中段主动查点'),
        'utility': ('保留道具','留到发现对手或下包后再用'),
        'retake': ('积极回防','被下包后更倾向回防'),
    },
}
CHOICES = {side:tuple(rows) for side,rows in STYLES.items()}
LABELS = {key:value[0] for rows in STYLES.values() for key,value in rows.items()}

@lru_cache(maxsize=1)
def catalog():
    return json.loads(Path(__file__).with_name('seven_map').joinpath('style_catalog.json').read_bytes())

def empty():
    return {'T':'balanced','CT':'balanced','maps':{}}

def validate(profile):
    if not isinstance(profile,dict) or set(profile) != {'T','CT','maps'}:
        raise ValueError('队伍风格格式无效。')
    result = empty()
    for side, choices in CHOICES.items():
        if profile[side] not in choices:
            raise ValueError('阵营风格无效。')
        result[side] = profile[side]
    maps = profile['maps']
    if not isinstance(maps,dict) or not maps.keys() <= catalog().keys():
        raise ValueError('地图无效。')
    for name, settings in maps.items():
        if not isinstance(settings,dict) or not settings.keys() <= {'T','CT','T_pick','CT_pick'}:
            raise ValueError('地图风格格式无效。')
        row = {}
        for side, choices in CHOICES.items():
            if side in settings:
                if settings[side] not in choices:
                    raise ValueError('阵营风格无效。')
                row[side] = settings[side]
            key = side + '_pick'
            if key in settings:
                pick = settings[key]
                if not isinstance(pick,str) or pick not in catalog()[name][side]:
                    raise ValueError('请选择本图本方全装托管可用的招牌战术。')
                row[key] = pick
        if row:
            result['maps'][name] = row
    return result

def stored(db,gid,uid):
    row = db.execute('SELECT rev,profile FROM cs_team_style WHERE gid=? AND uid=?',(gid,uid)).fetchone()
    return (row[0],json.loads(row[1])) if row else (0,empty())

def snapshot(db,gid,uid):
    if uid:
        _,profile = stored(db,gid,uid)
        if profile != empty():
            return profile
    return None

def settings(store,gid,manager,body=None):
    with store.league.connect() as db:
        if body is not None:
            db.execute('BEGIN IMMEDIATE')
        uid = store._auth(db,gid,manager)
        rev,profile = stored(db,gid,uid)
        if body is None:
            menu = {name:{side:[[tid,r['no'],r['zh']] for tid,r in rows.items()]
                          for side,rows in sides.items()} for name,sides in catalog().items()}
            return {'profile':profile,'revision':rev,'catalog':menu,'styles':STYLES}
        if type(body.get('revision')) is not int:
            raise ValueError('缺少配置版本，请重新打开。')
        new = validate(body.get('profile'))
        if profile != new:
            if rev != body['revision']:
                raise ValueError('配置已在其他页面修改，请重新打开后编辑。')
            rev += 1
            db.execute('INSERT INTO cs_team_style(gid,uid,rev,profile) VALUES(?,?,?,?) ON CONFLICT(gid,uid) DO UPDATE SET rev=excluded.rev,profile=excluded.profile',
                       (gid,uid,rev,json.dumps(new,separators=(',',':'))))
        return {'profile':new,'revision':rev}

def map_settings(profile,name):
    if not profile:
        return {}
    local = profile['maps'].get(name,{})
    result = {}
    for side in CHOICES:
        style = local.get(side,profile[side])
        pick = local.get(side+'_pick')
        if style != 'balanced' or pick:
            result[side] = {'style':style,'pick':pick}
    return result

@lru_cache(maxsize=384)
def weights(name,side,style,pick):
    result = {}
    for tid,row in catalog()[name][side].items():
        score = .08 * row.get(style,0) + (.09 if tid == pick else 0)
        if score:
            result[tid] = min(.14,score)
    return result

def annotate(dec,config,name,side):
    if not config or dec['buy'] != 'FullBuy':
        return
    tid = dec['tactic_id']
    row = catalog()[name][side].get(tid,{})
    style = config['style']
    match = bool(row.get(style,0))
    signature = bool(tid and tid == config['pick'])
    dec['style_result'] = {'match':match,'signature':signature}
    phrases = []
    if match:
        phrases.append('符合'+LABELS[style]+'偏好')
    if signature:
        phrases.append('本图招牌')
    if phrases:
        dec['text'] += ' 队伍风格：'+'、'.join(phrases)+'。'

def count_round(m,report,records):
    attack = report['attack']
    for t,record in enumerate(records):
        marker = record.get('style_result')
        if marker is None or report['buy'][t]!='FullBuy':
            continue
        side = 'T' if t == attack else 'CT'
        actual = report['tactic'][t]
        if actual != record['tactic_id']:
            cfg = m['manager_styles'][t][side]
            row = catalog()[m['name']][side].get(actual,{})
            marker = {'match':bool(row.get(cfg['style'])), 'signature':bool(actual and actual==cfg['pick'])}
        stats = m.setdefault('style_stats',[{},{}])[t].setdefault(side,{'rounds':0,'matches':0,'signatures':0})
        stats['rounds'] += 1
        stats['matches'] += int(marker['match'])
        stats['signatures'] += int(marker['signature'])

def review(m,team):
    if team not in (0,1) or m.get('winner') is None or not m.get('manager_styles'):
        return []
    rows = []
    for side,cfg in m['manager_styles'][team].items():
        total = m.get('style_stats',[{},{}])[team].get(side,{})
        parts = [f"{side} 方全装托管 {total.get('rounds',0)} 回合"]
        if cfg['style'] != 'balanced':
            parts.append(f"{total.get('matches',0)} 次符合{LABELS[cfg['style']]}偏好")
        if cfg['pick']:
            label=catalog()[m['name']][side][cfg['pick']]['zh']
            parts.append(f"{total.get('signatures',0)} 次选用招牌「{label}」")
        rows.append('，'.join(parts)+'。')
    return rows
