"""Persistent BO3 state machine; every transition and settlement is transactional.

Engine dispatch (state['engine'] is fixed when a match is created and never changes):
  3.x                 match_engine_v3           legacy, rounds
  4.0.0               match_engine_v4           legacy, rounds
  4.1.0               match_engine (v4.1)       legacy, rounds
  5.0.0               manager_engine            legacy, rounds
  em2026-1.1.6        native_engine             legacy, original game on CJC (polling only, no new matches)
  emsim-1.0           emsim_adapter             v7 3D mode (default for new matches), rounds + 0.25 s replay
  emquick-1.0         emquick_adapter           v7 quick mode, whole BO3 resolved at once after the veto

Modes: training / friendly / ranked (dream teams), exhibition (two card-pool clubs) and world (#挑战战队: a dream
team vs a real iamgri mod team, see world_teams.py; settled like training, own win/loss count in #战绩).
"""
import copy
import hashlib
import json
import logging
import multiprocessing
import os
import re
import secrets
import time
import threading
import zlib
from concurrent.futures import ProcessPoolExecutor, as_completed
from concurrent.futures.process import BrokenProcessPool
from datetime import datetime
from zoneinfo import ZoneInfo
from . import manager_engine
from . import maintenance
from . import academy, match_insights, inbox
from . import player_training, reserves
from . import economy as eco
from . import teams as team_profiles
from . import native_engine
from . import emsim_adapter, emquick_adapter, mod_ratings, world_teams, team_style
from . import emsim_adapter as engine  # player cards / map pool / veto rng of new (v7) matches
from . import match_engine_v3, match_engine_v4, match_engine as match_engine_v41, duels, equipment, coach

def rules(s):
    version=str(s.get("engine", "3.0.0"))
    if version.startswith("3."):return match_engine_v3
    if version=="4.0.0":return match_engine_v4
    if version=="4.1.0":return match_engine_v41
    if version==emsim_adapter.VERSION:return emsim_adapter
    return manager_engine  # 5.0.0; native and quick matches never call round rules

def is_native(s):return s.get('engine')==native_engine.VERSION
def is_quick(s):return s.get('engine')==emquick_adapter.VERSION
# 3D 托管 commander: True = smart coach (smart_coach.py) for every 托管 side, AI opponents and group events included;
# False = the original game AI everywhere (kept as a fallback: set False and restart).  Maps in progress keep working
# either way (the coach memory is per map and optional).
SMART_COACH = True
QUICK_CREATION_ENABLED = False


def smart_teams(s):
    """Teams whose 托管 uses the smart coach (3D mode): every team, including the AI sides (training sparring
    partner, real teams of #挑战战队, both clubs of #模拟战队, group events), unless SMART_COACH is off.  The original
    AI is also the per-round fallback when the coach fails."""
    return [SMART_COACH,SMART_COACH]

# Bulky per-round 3D replay data (0.25 s frames, full engine event log) lives
# outside the state JSON, which is rewritten on every transition.
REPLAY_KEYS=('frames','raw_events')

def live_round_workers():
    cpus = len(os.sched_getaffinity(0)) if hasattr(os, 'sched_getaffinity') else os.cpu_count() or 1
    return max(1, min(8, cpus // 2))


def _round_ready(s, now):
    return (now >= s.get('pause_until', 0) and
            (now >= s['deadline'] or all(s['ready'][i] or s['auto'][i] for i in (0, 1))))


def _simulate_live_round(current, commands, seed, map_index, smart):
    """CPU-only worker. The caller keeps prior rounds and completed maps."""
    result = emsim_adapter.simulate_round(current, commands, seed, map_index, smart=smart)
    detail = {key: result.pop(key) for key in REPLAY_KEYS if key in result}
    replay = zlib.compress(json.dumps(detail, separators=(',', ':')).encode(), 6) if detail else None
    return current, replay


def _round_commands(s):
    if rules(s) is not emsim_adapter:
        return s['commands']
    manual = s.get('manual_override', [False, False])
    return [None if s['auto'][i] and not manual[i] else s['commands'][i] for i in (0, 1)]
# Group tournament series (tourney3d.py) are finished 3D matches of mode 'tourney' without participants (uids ['','']):
# viewable by id (赛事 tab), but not listed with the BO3 matches, in #比赛 / #战绩, Elo or daily counts.
LISTED="json_extract(summary,'$.mode') IS NOT 'tourney'"
# Index only completed manager challenges, in winner/loser order regardless of who sent the invite.
FINISHED_CHALLENGE = """status='finished' AND json_extract(summary,'$.mode') IN ('ranked','friendly')
                       AND json_extract(summary,'$.winner') IN (0,1)"""
WINNING_MANAGER = "json_extract(summary, CASE json_extract(summary,'$.winner') WHEN 0 THEN '$.uids[0]' ELSE '$.uids[1]' END)"
LOSING_MANAGER = "json_extract(summary, CASE json_extract(summary,'$.winner') WHEN 0 THEN '$.uids[1]' ELSE '$.uids[0]' END)"
AUTO_ACCEPT_RULE = '同一经理在本群累计赢你两场排位赛或友谊赛后，他再发来的挑战须由你手动接受。'
QUICK_WORDS=('快速','快速模式','快速赛','quick')
AUTO_WORDS=('自动','自动禁图','托管')

HELP = '''BO3 梦之队对战 · v7（3D 模式）
#训练赛：空位由临时真实选手补齐，对阵 AI，不影响库存与资产
#挑战 @群友：双方五个位置齐全的排位赛；#友谊赛 @群友：不计积分与奖金
#青训友谊赛 @群友：双方青训五人首发 BO3，不计积分与奖金；对方开启青训自动应战时直接开赛
#友谊赛 @群友 我方青训 / 对方青训：无限制模式的青训队与主队打友谊赛（不计积分与奖金）
#挑战 @群友 我方青训 / 对方青训：无限制青训队与主队打排位赛；青训队有独立 Elo，每天前 3 场有奖金（与主队分开计），奖金进经理钱包
#接受挑战 比赛号；#拒绝挑战 比赛号；#取消挑战
3D 模式逐回合模拟，可在网页回放。#选边 CT|T 选择起始阵营，#托管 开 交给智能教练。
#战术 列表：按本图、我方攻守和本回合买枪列出原版战术（带编号）；#战术 列表 全部 / 列表 强起 等按买枪筛选
#战术 列表 Mirage [T|CT] [全装|…]：不在比赛中也能查看任意地图的原版战术
#战术 3 或 #战术 宫殿潜伏 / A Lurk Palace：按编号或名称选择原版战术，只用于本回合；买枪类型不符也可用，会提示
#战术 默认|爆弹|夹击|假打|静步|快攻|前压|重防|回防 [A|B]：快捷意图（自动查表换成原版战术）；#战术 自动|手动
#经济 自动|全装|纯E|强起|半起|反经济；#准备；#暂停；#托管 开|关（智能托管：只用己方看到、听到的信息和公开战况选择战术与购买）
#默认托管 开|关：以后新开的比赛开赛即托管（禁图、选边、每回合都由智能托管），或开赛手操（默认）；不带参数查看当前设置
#自动应战 开|关：自动接受本群排位赛和友谊赛。累计赢过你两场的对手需手动应战；不带参数查看设置
#自动应战 青训 开|关：青训队自动接受本群青训友谊赛（与主队设置分开）
#模拟战队：查看可选战队；#战队模拟 Vitality vs Spirit：真实阵容 BO3，不计资产或排位
#挑战战队 Vitality [自动]：梦之队对战 mod 数据库真实战队（首发五人，3D 模式由智能托管指挥），不计 Elo 和资金、不占排位次数，计入 #战绩 的“对真实战队”胜负
#战队列表 [页码]：可挑战的真实战队（按 ERS 排序）；#战队 NAVI：查看首发五人的位置、星级、国籍
#禁图 Mirage；#选图 Dust2
#比赛；#战绩；#比赛网页；#排行榜；#对局帮助
#认输 确认：结束系列赛；比赛期间阵容冻结，结束或失败后释放。
选手属性来自 iamgri mod 4.1.1 选手数据库。禁选/选边30秒、回合准备15秒，超时自动执行。
排位Elo初始1000；同一对手每天仅首场计分，每人每天最多3场奖金（胜20万/负10万）。训练赛、友谊赛与挑战真实战队不结算。'''

DEFAULT = {'tactic':'default','site':'auto','pace':'balanced','save':'normal','utility':'balanced','budget':'auto','loadout':'balanced'}
TACTIC_USAGE='用法：#战术 列表 [全部|手枪|全装|半起|强起|经济]；任何时候 #战术 列表 Mirage CT [全装] 查看某图战术；#战术 编号 或 战术名；快捷意图 #战术 默认|爆弹|夹击|假打|静步|快攻|前压|重防|回防 [A|B]；#战术 自动|手动'
BUY_WORDS={'全部':'all','所有':'all','all':'all','手枪':'Pistol','手枪局':'Pistol','全装':'FullBuy','全起':'FullBuy','半起':'SemiBuy','强起':'Force','经济':'Eco','经济局':'Eco','纯E':'Eco','eco':'Eco'}
TACTIC_ZH = {'默认':'default','快攻':'rush','经济':'eco','强起':'force','反经济':'anti','爆弹':'execute','夹击':'split','假打':'fake','静步':'contact','前压':'push','重防':'stack','回防':'retake'}
STATUS_ZH={'invite':'等待接受','veto':'禁选图','side':'选边','prep':'回合准备','playback':'回合回放','quick':'快速结算中','native_queued':'原游戏排队中','native_running':'原游戏比赛中','finished':'已结束','cancelled':'已取消'}


def digest(value):return hashlib.sha256(value.encode()).hexdigest()


def engine_label(s):
    if is_quick(s):return '快速'
    if s.get('engine')==emsim_adapter.VERSION:return '3D'
    if is_native(s):return '原游戏'
    return '旧版'


def club_catalog(players):
    """Real clubs of the card pool; a club is playable with at least five cards (extra cards sit on the bench)."""
    groups={}
    for p in players.values():groups.setdefault(p.get('team',''),[]).append({'id':p['id'],'name':p['name']})
    clubs=[]
    for name,roster in sorted(groups.items(),key=lambda x:x[0].casefold()):
        starters,bench=club_starters(roster)
        reason=f'当前卡池仅有 {len(roster)} 名选手' if len(roster)<5 else ''
        clubs.append({'id':name,'name':name,'players':starters,'bench':[p['name'] for p in bench],'available':not reason,'reason':reason})
    return clubs


def club_starters(roster):
    """(five starters, bench) of a club with more than five cards: IGL and AWPer as club_positions picks them, then
    the highest mod RoleStars; ties by card id.  Rosters of five or fewer are returned unchanged."""
    if len(roster)<=5:return roster,[]
    pos=club_positions(roster)
    keep={pos['IGL'],pos['AWPer']}
    try:stars=mod_ratings.table()['players']
    except Exception:stars={}
    rest=sorted((p for p in roster if p['id'] not in keep),key=lambda p:(-((stars.get(p['id']) or {}).get('stars') or 0),p['id']))
    keep|={p['id'] for p in rest[:3]}
    return [p for p in roster if p['id'] in keep],[p for p in roster if p['id'] not in keep]


def club_positions(players):
    """Dream-team positions for a club's five cards from the mod database: IGL, AWPer, then Entry/Lurker/Support."""
    rows={p['id']:mod_ratings.get(p['id']) or {'attributes':mod_ratings.neutral(),'is_igl':False,'pot_role':''} for p in players}
    left=[p['id'] for p in players];out={}
    a=lambda pid,k:rows[pid]['attributes'][k]
    igl=max(left,key=lambda pid:(rows[pid].get('is_igl',False),a(pid,'Leader')+a(pid,'Tactic')));out['IGL']=igl;left.remove(igl)
    awp=max(left,key=lambda pid:(rows[pid].get('pot_role')=='AWPer',a(pid,'Awp')));out['AWPer']=awp;left.remove(awp)
    for role in ('Support','Lurker'):
        pick=next((pid for pid in left if rows[pid].get('pot_role')==role),None)
        if pick:out[role]=pick;left.remove(pick)
    for role in ('Entry','Lurker','Support'):
        if role not in out:
            pick=max(left,key=lambda pid:(rows[pid].get('pot_role')=='Entry',a(pid,'Reaction')+a(pid,'Rifle'))) if role=='Entry' else left[0]
            out[role]=pick;left.remove(pick)
    return out


def resolve_club(value,clubs):
    if not isinstance(value,str):raise ValueError('请选择两支战队。')
    aliases={'天禄':'TYLOO','lvg':'Lynn Vision','navi':'Natus Vincere','蒙古队':'The MongolZ','蒙古':'The MongolZ','100t':'100 Thieves'}
    value=aliases.get(value.strip().casefold(),value.strip())
    key=lambda s:re.sub(r'[^a-z0-9一-鿿]','',s.casefold())
    club=next((c for c in clubs if key(c['id'])==key(value)),None)
    if not club:raise ValueError('未找到战队，发送 #模拟战队 查看可用名单。')
    if not club['available']:raise ValueError(club['name']+' 暂不可用：'+club['reason'])
    return club


class MatchStore:
    photo_state=None  # plugin data dir of the db portrait cache (set by league_web.start_web)

    def __init__(self, league, radar, round_workers=1):
        self.league=league
        self.radar=radar
        self.duel_data=duels.load()
        self.round_workers = round_workers
        self._round_pool = None
        self._pool_retry_at = 0
        self._tick_lock = threading.Lock()
        self._closed = False
        with league.connect() as db:
            db.executescript('''
            CREATE TABLE IF NOT EXISTS cs_matches(id INTEGER PRIMARY KEY AUTOINCREMENT,gid TEXT NOT NULL,status TEXT NOT NULL,created REAL NOT NULL,updated REAL NOT NULL,state TEXT NOT NULL);
            CREATE INDEX IF NOT EXISTS cs_matches_active ON cs_matches(status,updated);
            CREATE INDEX IF NOT EXISTS cs_matches_group ON cs_matches(gid,id);
            CREATE TABLE IF NOT EXISTS cs_match_locks(gid TEXT,uid TEXT,mid INTEGER NOT NULL,PRIMARY KEY(gid,uid));
            CREATE TABLE IF NOT EXISTS cs_match_actions(gid TEXT,uid TEXT,nonce TEXT,result TEXT,created REAL,PRIMARY KEY(gid,uid,nonce));
            CREATE TABLE IF NOT EXISTS cs_pairing(code TEXT PRIMARY KEY,gid TEXT,poll_hash TEXT,expires REAL,uid TEXT,used INTEGER DEFAULT 0);
            CREATE TABLE IF NOT EXISTS cs_sessions(token_hash TEXT PRIMARY KEY,gid TEXT,uid TEXT,expires REAL);
            CREATE TABLE IF NOT EXISTS cs_ratings(gid TEXT,uid TEXT,elo INTEGER NOT NULL,wins INTEGER NOT NULL,losses INTEGER NOT NULL,PRIMARY KEY(gid,uid));
            CREATE TABLE IF NOT EXISTS cs_settlements(mid INTEGER PRIMARY KEY,gid TEXT,pair TEXT,day TEXT,detail TEXT);
            CREATE TABLE IF NOT EXISTS cs_rewards(mid INTEGER,uid TEXT,gid TEXT,day TEXT,amount INTEGER,PRIMARY KEY(mid,uid));
            CREATE TABLE IF NOT EXISTS cs_match_replays(mid INTEGER NOT NULL,map_index INTEGER NOT NULL,round INTEGER NOT NULL,data BLOB NOT NULL,PRIMARY KEY(mid,map_index,round));
            CREATE TABLE IF NOT EXISTS cs_auto_pref(gid TEXT,uid TEXT,auto INTEGER NOT NULL,updated REAL,PRIMARY KEY(gid,uid));
            CREATE TABLE IF NOT EXISTS cs_auto_accept(gid TEXT NOT NULL,uid TEXT NOT NULL,PRIMARY KEY(gid,uid));
            ''')
            # Claim the migration and upgrade only sessions still valid at cutover, atomically.
            if db.execute("INSERT OR IGNORE INTO migrations(name) VALUES('persistent_manager_sessions_v1')").rowcount:
                db.execute('UPDATE cs_sessions SET expires=NULL WHERE expires>?', (time.time(),))
            db.execute(emquick_adapter.STATE_TABLE)
            db.execute(team_style.SCHEMA)
            if 'summary' not in {r[1] for r in db.execute('PRAGMA table_info(cs_matches)')}:
                db.execute("ALTER TABLE cs_matches ADD COLUMN summary TEXT NOT NULL DEFAULT '{}'")
                for mid,raw in db.execute('SELECT id,state FROM cs_matches').fetchall():
                    db.execute('UPDATE cs_matches SET summary=? WHERE id=?',(json.dumps(self._public(json.loads(raw),detail=False),ensure_ascii=False),mid))
            db.execute(f"""CREATE INDEX IF NOT EXISTS cs_challenge_wins ON cs_matches(gid,{WINNING_MANAGER},{LOSING_MANAGER})
                           WHERE {FINISHED_CHALLENGE}""")

    def group_auth(self,db,gid,token):
        row=db.execute('SELECT token FROM league_groups WHERE gid=?',(gid,)).fetchone()
        if not row or not isinstance(token,str) or not secrets.compare_digest(row[0],token):raise PermissionError('群访问链接无效，请在群内发送 #联赛网页。')

    def _name_or_uid(self,db,gid,uid):
        try:return self._member(db,gid,uid)
        except ValueError:return uid      # left the group: the academy board row still needs a label

    def _member(self,db,gid,uid):
        if gid.startswith(academy.PREFIX):
            club = academy.parent(gid)
            return academy.display_name(db, club, uid, main_name=self._member(db, club, uid))
        row=db.execute('SELECT nickname,card,active FROM league_members WHERE gid=? AND uid=?',(gid,uid)).fetchone()
        if not row or not row[2]:raise ValueError('仅本群有效成员可参加。')
        return team_profiles.name(db,gid,uid) or row[1] or row[0] or uid  # custom team name first

    def pair(self,gid,token):
        with self.league.connect() as db:
            db.execute('BEGIN IMMEDIATE');self.group_auth(db,gid,token)
            now=time.time()
            db.execute('DELETE FROM cs_pairing WHERE expires<?',(now,))
            db.execute('DELETE FROM cs_sessions WHERE expires<=?', (now,))
            if db.execute('SELECT count(*) FROM cs_pairing WHERE gid=? AND used=0',(gid,)).fetchone()[0]>=20:raise ValueError('本群待配对请求较多，请5分钟后再试。')
            secret=secrets.token_urlsafe(32)
            for _ in range(10):
                code=secrets.token_hex(4).upper()
                if not db.execute('SELECT 1 FROM cs_pairing WHERE code=?',(code,)).fetchone():break
            db.execute('INSERT INTO cs_pairing(code,gid,poll_hash,expires) VALUES(?,?,?,?)',(code,gid,digest(secret),now+300))
            return {'code':code,'secret':secret,'expires':now+300}

    def approve(self,gid,uid,code):
        with self.league.connect() as db:
            db.execute('BEGIN IMMEDIATE');self._member(db,gid,uid)
            row=db.execute('SELECT uid FROM cs_pairing WHERE code=? AND gid=? AND expires>? AND used=0',(code.upper(),gid,time.time())).fetchone()
            if not row:raise ValueError('配对码无效或已过期。请仅使用你本人浏览器显示的码。')
            if row[0] and row[0]!=uid:raise ValueError('配对码已被确认。')
            db.execute('UPDATE cs_pairing SET uid=? WHERE code=?',(uid,code.upper()))
        return '已确认此浏览器为你的经理账号，回到原网页即可操作。仅确认你本人浏览器显示的配对码。'

    def poll(self,gid,code,secret):
        with self.league.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            row=db.execute('SELECT poll_hash,uid,used FROM cs_pairing WHERE code=? AND gid=? AND expires>?',(code,gid,time.time())).fetchone()
            if not row or not secrets.compare_digest(row[0],digest(secret)) or row[2]:raise PermissionError('配对已失效，请重新登录。')
            if not row[1]:return {'pending':True}
            self._member(db,gid,row[1]);token=secrets.token_urlsafe(32)
            db.execute('UPDATE cs_pairing SET used=1 WHERE code=?',(code,))
            db.execute('INSERT INTO cs_sessions VALUES(?,?,?,?)',(digest(token),gid,row[1],None))
            return {'token':token,'uid':row[1]}

    def _auth(self,db,gid,token):
        row=db.execute('SELECT uid FROM cs_sessions WHERE token_hash=? AND gid=? AND (expires IS NULL OR expires>?)',(digest(token),gid,time.time())).fetchone()
        if not row:raise PermissionError('经理登录已失效，请重新配对。')
        self._member(db,gid,row[0]);return row[0]

    def logout(self,gid,token):
        with self.league.connect() as db:db.execute('DELETE FROM cs_sessions WHERE token_hash=? AND gid=?',(digest(token),gid))
        return {'ok':True}

    def _roster(self,db,gid,uid,training=False,now=None,*,replacement=None):
        rows=db.execute('''SELECT l.role,l.pid,l.placed,coalesce(i.qty,0)
            FROM league_lineup l LEFT JOIN league_inventory i USING(gid,uid,pid)
            WHERE l.gid=? AND l.uid=?''',(gid,uid)).fetchall() if uid else []
        lineup={r:p for r,p,_,_ in rows};placed={p:t for _,p,t,_ in rows}
        owned={p for _,p,_,qty in rows if qty>0}
        if not training and len(lineup)!=5:raise ValueError('双方均需先配齐梦之队五个位置。空位训练请用 #训练赛。')
        if replacement:
            pid,role,signed=replacement
            lineup[role]=pid
            placed[pid]=signed
            owned.add(pid)
        result=[]
        for role in engine.ROLES:
            pid=lineup.get(role);p=self.league.by_id.get(pid)
            member=engine.player(pid,p['name'],role) if p else engine.player('trainee-'+role,'青训 '+role,role)
            if p:
                member['rating_version']=engine.VERSION
                member['training_owned'] = pid in owned
                member['base_fit'] = engine.position_fit(member)
                if isinstance(placed.get(pid),(int,float)):member['placed']=placed[pid]
            result.append(member)
        from . import coaches     # 教练卡 (2026-11-20): a weak / missing coach takes attribute points off a human side
        if uid:
            player_training.apply(self.league, db, gid, uid, result, now)
            coaches.apply(db,gid,uid,result)
            if replacement:
                member=next(p for p in result if p['role']==replacement[1])
                member['attributes']={key:max(1.0,value-reserves.PENALTY) for key,value in member['attributes'].items()}
                member['fire']=5*member['attributes'].get('Skill',10.0)
                member['reserve_penalty']=reserves.PENALTY
        return result

    def reserve_player(self,db,gid,uid,roster,now):
        """Snapshot the designated replacement, optionally for a tournament's next series."""
        slot=reserves.slot(db,gid,uid) if uid else None
        if not slot:return None
        pid,role,_=slot
        if not role or not any(p['role']==role and not p.get('temporary') and not p['id'].startswith('trainee-') for p in roster):
            return None
        from . import card_versions
        day=eco.today(now)
        if reserves.due(self.league,db,gid,uid,day,pid) or not card_versions.selected(db,gid,uid,pid):
            return None
        result=self._roster(db,gid,uid,training=True,now=now,replacement=slot)
        return next(p for p in result if p['role']==role)

    def _use_reserves(self,db,s,now):
        if s.get('engine') not in (emsim_adapter.VERSION,emquick_adapter.VERSION):
            return
        gid=s['gid']
        sides=s.get('side_gids') or [gid,gid]
        applied=False
        for i,uid in enumerate(s['uids']):
            if sides[i]!=gid:continue     # an academy side has no main-team bench
            roster=s['rosters'][i]
            player=self.reserve_player(db,gid,uid,roster,now)
            if player and reserves.use(db,gid,uid,self.league.person(player['id']),f'match:{s["id"]}',now):
                s['rosters'][i]=[player if p['role']==player['role'] else p for p in roster]
                applied=True
        if not applied:return
        if s['uids'][1]:
            existing={p['id'] for p in s['rosters'][0]}
            for p in s['rosters'][1]:
                pid=p['id'].removesuffix('~2')
                p['id']=pid+'~2' if pid in existing else pid
        if not is_quick(s):
            emsim_adapter.lock_calibration(s)

    def _fill_trainees(self,rosters):
        """Training: empty slots get temporary real cards (any card not already on either side)."""
        used={p['id'] for t in rosters for p in t if not p['id'].startswith('trainee-')}
        pool=[pid for pid in self.league.by_id if pid not in used]
        rng=secrets.SystemRandom()
        for team in rosters:
            for i,p in enumerate(team):
                if p['id'].startswith('trainee-'):
                    pid=rng.choice(pool);pool.remove(pid)
                    team[i]=engine.player(pid,self.league.by_id[pid]['name'],p['role']);team[i]['rating_version']=engine.VERSION;team[i]['temporary']=True
        return rosters

    def _auto_pref(self,db,gid,uid):
        """Manager default for new matches (2026-11-19): True = 托管 from the start (veto, side, every round), False = 手操."""
        if not uid:return False
        row=db.execute('SELECT auto FROM cs_auto_pref WHERE gid=? AND uid=?',(str(gid),str(uid))).fetchone()
        return bool(row and row[0])
    def _start_auto(self,db,gid,uid,options,quick):
        """How a human side starts: explicit 'auto' (web form switch) > quick-mode '自动' word > the manager's default."""
        if isinstance(options.get('auto'),bool):return options['auto']
        return (options.get('auto_veto') is True and quick) or self._auto_pref(db,gid,uid)
    def _busy(self,db,gid,uid):
        if db.execute('SELECT 1 FROM cs_match_locks WHERE gid=? AND uid=?',(gid,uid)).fetchone():raise ValueError('该经理已有比赛或待处理邀请，请先完成、拒绝或取消。')

    def _auto_accept(self, db, gid, uid):
        return db.execute('SELECT 1 FROM cs_auto_accept WHERE gid=? AND uid=?', (gid,uid)).fetchone() is not None

    def _won_twice(self, db, gid, challenger, opponent):
        return db.execute(f"""SELECT 1 FROM cs_matches WHERE {FINISHED_CHALLENGE}
                              AND gid=? AND {WINNING_MANAGER}=? AND {LOSING_MANAGER}=? LIMIT 1 OFFSET 1""",
                          (gid,challenger,opponent)).fetchone() is not None

    def _accept_invite(self, db, s, now, options):
        gid, target = s['gid'], s['uids'][1]
        if s['mode'] != 'academy_friendly':
            self._use_reserves(db,s,now)
        s['status'] = 'veto'
        s['deadline'] = now + 30
        s['auto'][1] = self._start_auto(db, gid, target, options, is_quick(s))
        inbox.record(db,gid,s['uids'][0],'invite_accepted',s['id'],'对方接受了你的对战邀请',f"{s['names'][1]} 已应战。",'match')

    def _encode(self, s):
        return (json.dumps(s, separators=(',', ':'), ensure_ascii=False),
                json.dumps(self._public(s, detail=False), separators=(',', ':'), ensure_ascii=False))

    def _save(self,db,s):
        db.execute('UPDATE cs_matches SET status=?,updated=?,state=?,summary=? WHERE id=?',
                   (s['status'], time.time(), *self._encode(s), s['id']))

    def _load(self,db,gid,mid):
        row=db.execute('SELECT state FROM cs_matches WHERE gid=? AND id=?',(gid,mid)).fetchone()
        if not row:raise ValueError('本群没有这场比赛。')
        return json.loads(row[0])

    def _new(self,db,gid,uid,mode,target,now,options=None):
        if mode not in ('training','friendly','ranked','exhibition','world','academy_friendly'):raise ValueError('比赛模式无效。')
        if maintenance.draining(self.league.state):raise ValueError(maintenance.DRAIN_MESSAGE)
        options=options or {}
        quick=options.get('quick') is True
        if (quick or options.get('pace')=='quick') and not QUICK_CREATION_ENABLED:
            raise ValueError('快速模式已关闭。请移除“快速”或刷新网页，使用 3D 模式开赛。')
        if mode=='exhibition':return self._new_exhibition(db,gid,uid,options,now)
        if mode=='world':return self._new_world(db,gid,uid,options,now)
        self._busy(db,gid,uid)
        roster_gid = academy.PREFIX + gid if mode == 'academy_friendly' else gid
        # 2026-11-27: an unlimited academy team (academy.is_unlimited) plays friendlies against main teams
        youth_sides = [options.get('own_academy') is True, options.get('target_academy') is True]
        if any(youth_sides) and mode not in ('friendly','ranked'):raise ValueError('青训队与主队之间只能打友谊赛或排位赛。')
        if all(youth_sides):raise ValueError('无限制青训队只能与主队对战。')
        sides = [academy.PREFIX + gid if youth else roster_gid for youth in youth_sides]
        own=self._member(db,sides[0],uid)
        target=str(target or '')
        if mode=='training':target=''
        if mode!='training':
            if target==uid:raise ValueError('不能挑战自己。')
            opponent=self._member(db,sides[1],target);self._busy(db,gid,target)
        else:opponent='陪练 AI'
        if mode == 'academy_friendly':
            for actor, label in ((uid,'你的青训队'),(target,'对方青训队')):
                if academy.is_unlimited(db,gid,actor):
                    raise ValueError(label+'是无限制模式，不能打青训友谊赛（可以和主队打友谊赛）。')
                self._busy(db,roster_gid,actor)
                if not db.execute('SELECT 1 FROM academy_clubs WHERE gid=? AND uid=?',(gid,actor)).fetchone():
                    raise ValueError(label+'尚未创建。')
                lineup = dict(db.execute('''SELECT l.role,l.pid FROM league_lineup l
                    JOIN league_inventory i USING(gid,uid,pid) WHERE l.gid=? AND l.uid=? AND i.qty>0''',(roster_gid,actor)))
                error = academy.friendly_lineup_error(self.league,lineup)
                if error: raise ValueError(label+'：'+error)
        for i, (actor, label) in enumerate(((uid,'你的青训队'),(target,'对方青训队'))):
            if not youth_sides[i]:continue
            self._busy(db,sides[i],actor)
            if not db.execute('SELECT 1 FROM academy_clubs WHERE gid=? AND uid=?',(gid,actor)).fetchone():
                raise ValueError(label+'尚未创建。')
            if not academy.is_unlimited(db,gid,actor):
                raise ValueError(label+'未开启无限制模式，只能打青训友谊赛。')
            lineup = dict(db.execute('''SELECT l.role,l.pid FROM league_lineup l
                JOIN league_inventory i USING(gid,uid,pid) WHERE l.gid=? AND l.uid=? AND i.qty>0''',(sides[i],actor)))
            error = academy.friendly_lineup_error(self.league,lineup,True)
            if error: raise ValueError(label+'：'+error)
        roster=self._roster(db,sides[0],uid,mode=='training',now)
        other=self._roster(db,sides[1],target,mode=='training',now)
        # Independent card pools (2026-11-17): both managers may field the same card.  Side B's copy gets the engine id
        # '<pid>~2' so stats / MVP / replay actors stay separate; adapters look attributes up by the id before '~'.
        if mode!='training':
            mine={p['id'] for p in roster}
            other=[dict(p,id=p['id']+'~2') if p['id'] in mine else p for p in other]
        if mode=='training':roster,other=self._fill_trainees([roster,other])
        seed=secrets.token_hex(32)
        s={'id':None,'gid':gid,'status':'veto' if mode=='training' else 'invite','mode':mode,'created':now,'uids':[uid,target],
           'names':[own,opponent],'rosters':[roster,other],'seed':seed,'commit':digest(seed),'engine':emquick_adapter.VERSION if quick else emsim_adapter.VERSION,
           'deadline':now+(30 if mode=='training' else 300),'rev':0,'winner':None,'series':[0,0],
           'remaining':list(engine.MAP_NAMES),'veto':[],'maps':[],'map_index':0,'completed':[],
           'coach_version':coach.VERSION,'manual_override':[False,False],'coach_notes':[None,None],
           'auto':[self._start_auto(db,gid,uid,options,quick),mode=='training'],'commands':[dict(DEFAULT),dict(DEFAULT)],'ready':[False,False],
           'focus_used':[False,False],'pause_used':[], 'settlement':None}
        if mode == 'academy_friendly':
            s['roster_gid'] = roster_gid
        if sides[0] != sides[1]:
            s['side_gids'] = sides
        if not quick:
            emsim_adapter.lock_calibration(s)
            profiles=[team_style.snapshot(db,sides[i],u) for i,u in enumerate(s['uids'])]
            if any(profiles):s['style_profiles']=profiles
        else:s['quick']=True
        s['id']=db.execute('INSERT INTO cs_matches(gid,status,created,updated,state) VALUES(?,?,?,?,?)',(gid,s['status'],now,now,'{}')).lastrowid
        if s['status']=='invite':
            kind = {'ranked':'排位赛','friendly':'友谊赛','academy_friendly':'青训友谊赛'}[mode]
            # 2026-11-27: academy teams have their own switch (cs_auto_accept under 'academy:<gid>'); academy friendlies
            # carry no Elo or money, so the two-wins rule of ranked / friendly challenges does not apply to them
            enabled = self._auto_accept(db,sides[1],target)
            manual_rematch = enabled and mode != 'academy_friendly' and self._won_twice(db,gid,uid,target)
            if enabled and not manual_rematch:
                self._accept_invite(db,s,now,{})
                s['auto_accepted'] = True
                inbox.record(db,gid,target,'invite_auto_accepted',s['id'],'已自动应战',f'已接受 {own} 的{kind}邀请。','match')
            else:
                note = '这位经理在本群已累计赢你两场，本次请手动应战。' if manual_rematch else ''
                inbox.record(db,gid,target,'invite',s['id'],'收到对战邀请',f'{own} 邀请你参加{kind}。'+note,'match')
        else:
            self._use_reserves(db,s,now)
        for i, actor in enumerate(s['uids']):
            if actor:
                db.execute('INSERT INTO cs_match_locks VALUES(?,?,?)',(gid,actor,s['id']))
                if sides[i] != gid:
                    db.execute('INSERT INTO cs_match_locks VALUES(?,?,?)',(sides[i],actor,s['id']))
        self._quick_flow(db,s,now)
        self._save(db,s);return s

    def _new_exhibition(self,db,gid,uid,options,now):
        for row in db.execute("SELECT state FROM cs_matches WHERE gid=? AND status NOT IN ('finished','cancelled')",(gid,)):
            active=json.loads(row[0])
            if active['mode']=='exhibition' and uid in active['uids']:raise ValueError('你已有一场战队模拟正在进行，请先等待结束。')
        requested=options.get('clubs')
        if not isinstance(requested,list) or len(requested)!=2:raise ValueError('请选择双方战队。')
        catalog=club_catalog(self.league.by_id)
        clubs=[resolve_club(name,catalog) for name in requested]
        if clubs[0]['id']==clubs[1]['id']:raise ValueError('请选择两支不同的战队。')
        rosters=[]
        for c in clubs:
            pos=club_positions(c['players']);names={p['id']:p['name'] for p in c['players']}
            rosters.append([engine.player(pos[role],names[pos[role]],role) for role in engine.ROLES])
        maps=options.get('maps')
        if maps is None:maps=secrets.SystemRandom().sample(list(engine.MAP_NAMES),3)
        if not isinstance(maps,list) or len(maps)!=3 or any(not isinstance(m,str) or m not in engine.MAP_NAMES for m in maps) or len(set(maps))!=3:raise ValueError('请选择三张不同的有效地图。')
        quick=options.get('quick') is True or options.get('pace')=='quick'
        seed=secrets.token_hex(32)
        s={'id':None,'gid':gid,'status':'quick' if quick else 'side','mode':'exhibition','created':now,'uids':[uid,''],
           'names':[c['name'] for c in clubs],'rosters':rosters,'seed':seed,'commit':digest(seed),'engine':emquick_adapter.VERSION if quick else emsim_adapter.VERSION,
           'deadline':now+30,'rev':0,'winner':None,'series':[0,0],'remaining':[],'veto':[],
           'maps':[{'name':m,'picker':None,'ct':secrets.randbelow(2)} for m in maps],'map_index':0,'completed':[],
           'coach_version':coach.VERSION,'manual_override':[False,False],'coach_notes':[None,None],
           'auto':[True,True],'commands':[dict(DEFAULT),dict(DEFAULT)],'ready':[False,False],
           'focus_used':[False,False],'pause_used':[],'settlement':None}
        if not quick:
            emsim_adapter.lock_calibration(s)
        if quick:s['quick']=True
        elif s['mode']!='exhibition':
            profiles=[team_style.snapshot(db,gid,u) for u in s['uids']]
            if any(profiles):s['style_profiles']=profiles
        s['id']=db.execute('INSERT INTO cs_matches(gid,status,created,updated,state) VALUES(?,?,?,?,?)',(gid,s['status'],now,now,'{}')).lastrowid
        if quick:self._quick_flow(db,s,now)
        else:self._start_map(s,now)
        self._save(db,s);return s

    def _dream_roster(self,db,gid,uid,now):
        """Full dream team of the challenger, or a ValueError that says what is missing and how to fill it."""
        have=dict(db.execute('SELECT role,pid FROM league_lineup WHERE gid=? AND uid=?',(gid,uid)).fetchall())
        missing=[r for r in engine.ROLES if r not in have]
        if missing:
            raise ValueError(f"挑战真实战队需要完整梦之队（五个位置齐全），你还缺：{'、'.join(missing)}（已就位 {5-len(missing)}/5）。\n"
                             '组队：#cs今日选手 抽卡 → 用“选手名：位置”上阵，如 ZywOo：AWPer；批量 #梦之队 apEX:IGL，AWPer:m0NESY；'
                             '#我的选手 看库存，#梦之队 看阵容，#市场 可以买人。\n阵容没凑齐也能先打 #训练赛（空位临时补齐）。')
        return self._roster(db,gid,uid,now=now)

    def _new_world(self,db,gid,uid,options,now):
        """#挑战战队: dream team vs a real mod team.  Flow and settlement as training (the AI side is always auto,
        no Elo / money / daily count); the real team plays its starters with mod attributes and the original AI."""
        self._busy(db,gid,uid);own=self._member(db,gid,uid)
        team=world_teams.find(options.get('team'))
        roster=self._dream_roster(db,gid,uid,now)
        other=world_teams.roster(team)
        quick=options.get('quick') is True
        seed=secrets.token_hex(32)
        s={'id':None,'gid':gid,'status':'veto','mode':'world','created':now,'uids':[uid,''],
           'names':[own,team['id']],'rosters':[roster,other],'seed':seed,'commit':digest(seed),'engine':emquick_adapter.VERSION if quick else emsim_adapter.VERSION,
           'deadline':now+30,'rev':0,'winner':None,'series':[0,0],
           'remaining':list(engine.MAP_NAMES),'veto':[],'maps':[],'map_index':0,'completed':[],
           'coach_version':coach.VERSION,'manual_override':[False,False],'coach_notes':[None,None],
           'auto':[self._start_auto(db,gid,uid,options,quick),True],'commands':[dict(DEFAULT),dict(DEFAULT)],'ready':[False,False],
           'focus_used':[False,False],'pause_used':[],'settlement':None,
           'world':{'id':team['id'],'name':team['name'],'no':team['no'],'ers':team['ers'],'rank':team.get('rank'),'country':team['country_zh'],
                    'stars':team['stars'],'source':team['source'],'start':[e['nick'] for e in world_teams.entries_of(team)]}}
        if not quick:
            emsim_adapter.lock_calibration(s)
        if quick:s['quick']=True
        elif s['mode']!='exhibition':
            profiles=[team_style.snapshot(db,gid,u) for u in s['uids']]
            if any(profiles):s['style_profiles']=profiles
        s['id']=db.execute('INSERT INTO cs_matches(gid,status,created,updated,state) VALUES(?,?,?,?,?)',(gid,s['status'],now,now,'{}')).lastrowid
        db.execute('INSERT INTO cs_match_locks VALUES(?,?,?)',(gid,uid,s['id']))
        self._use_reserves(db,s,now)
        self._quick_flow(db,s,now)
        self._save(db,s);return s

    def _veto_turn(self,s):return (0,1,0,1,0,1)[len(s['veto'])]

    def _veto_kind(self,s):
        last_pick = 5 if (s.get('tourney') or {}).get('best_of') == 5 else 3
        return 'pick' if 2 <= len(s['veto']) <= last_pick else 'ban'

    def _veto(self,s,map_name,now):
        if map_name not in s['remaining']:raise ValueError('请选择尚未禁选的地图。')
        team=self._veto_turn(s);kind=self._veto_kind(s)
        s['remaining'].remove(map_name);s['veto'].append({'team':team,'kind':kind,'map':map_name})
        if kind=='pick':s['maps'].append({'name':map_name,'picker':team,'ct':None})
        s['deadline']=now+30
        if len(s['veto'])==6:
            s['maps'].append({'name':s['remaining'][0],'picker':None,'ct':engine.rng_for(s['seed'],'decider').randrange(2)})
            if is_quick(s):s['status']='quick'  # quick mode has no side choice: emquick plays both halves itself
            else:s['status']='side';s['side_index']=0

    def _quick_flow(self,db,s,now):
        """Quick mode: run every automatic veto step at once, then resolve the series in this transaction."""
        if not is_quick(s):return
        while s['status']=='veto' and s['auto'][self._veto_turn(s)]:
            choice=engine.rng_for(s['seed'],'veto',len(s['veto'])).choice(s['remaining']);self._veto(s,choice,now)
        if s['status']=='quick':self._quick(db,s,now)

    def _quick_states(self,db,s):
        keys=[emquick_adapter.team_key(s,i) for i in (0,1)]
        states=[]
        for key in keys:
            row=db.execute('SELECT state FROM cs_quick_teams WHERE gid=? AND team=?',(s['gid'],key)).fetchone() if key else None
            states.append(json.loads(row[0]) if row else None)
        return keys,states

    def _quick(self,db,s,now):
        keys,states=self._quick_states(db,s)
        try:
            result,new_states=emquick_adapter.play(s,states,now)
        except Exception as exc:
            s['quick_error']=f'{type(exc).__name__}: {exc}'[:300]
            self._cancel(db,s,'快速模式结算失败，阵容已释放，本场不结算。');return
        for key,state in zip(keys,new_states):
            if key:db.execute('INSERT OR REPLACE INTO cs_quick_teams VALUES(?,?,?,?)',(s['gid'],key,json.dumps(state,separators=(',',':'),ensure_ascii=False),now))
        s['quick_result']=emquick_adapter.compact(result,s)
        player_training.credit(self.league, db, s, range(len(result['maps'])), now)
        s['series']=list(result['score']);s['map_index']=len(result['maps'])-1
        self._finish(db,s,result['winner'],now)

    def _side(self,s,side,now):
        if side not in ('CT','T'):raise ValueError('请选择 CT 或 T。')
        info=s['maps'][s['side_index']];chooser=1-info['picker'];info['ct']=chooser if side=='CT' else 1-chooser
        s['side_index']+=1;s['deadline']=now+30
        if s['side_index']==len(s['maps'])-1:self._start_map(s,now)

    def _start_map(self,s,now):
        if is_native(s):
            # Four serialized jobs can each consume an hour plus game startup.
            s.update(status='native_queued',deadline=now+5*3600,native_poll_at=0,auto=[True,True])
            return
        info=s['maps'][s['map_index']];s['current']=rules(s).start_map(s['rosters'],info['name'],info['ct'])
        # Keep the first map's execution rules through an entire live BO3.
        if rules(s) is emsim_adapter and s.get('completed'):
            first = s['completed'][0]
            for key in ('teamplay_revision','coach_revision'):
                if key in first:
                    s['current'][key] = first[key]
                else:
                    s['current'].pop(key, None)
        if rules(s) is emsim_adapter and s.get('coach_revision') in emsim_adapter.seven_map_coach.CALIBRATED_COACHES:
            s['current']['coach_revision'] = s['coach_revision']
            home, away = s['team_stars_milli']
            s['current']['team_star_gap_milli'] = home - away
            if s['coach_revision'] == emsim_adapter.seven_map_coach.CALIBRATED_COACH and abs(home - away) > 50:
                s['current']['star_reaction_weights'] = s['star_reaction_weights']
        if s.get('style_profiles') and emsim_adapter.seven_map_coach.uses_demo_coach(s['current']):
            s['current']['manager_styles']=[team_style.map_settings(p,info['name']) for p in s['style_profiles']]
        if rules(s) is not match_engine_v3:s['current']['duels']=copy.deepcopy(s.get('duels',{}))
        s['focus_used']=[False,False];s['pause_used']=[];s['commands']=[{k:v for k,v in DEFAULT.items() if rules(s) is not match_engine_v3 or k not in ('budget','loadout')} for _ in (0,1)]
        self._prepare_round(s,now)

    def _plan(self,s,team):
        if s.get('coach_version')!=coach.VERSION or rules(s) is match_engine_v3:return
        if rules(s) is emsim_adapter:
            note={'round':s['current']['round']+1,'reason':'原版 AI 指挥：按原版推荐购买类型，战术由原版 AI 选择。','command':None}
            if smart_teams(s)[team]:
                # Preview of the smart coach's order for this round (own page only; the round takes the same decision).
                try:dec=emsim_adapter.smart_preview(s['current'],team,s['seed'],s['map_index'])
                except Exception:dec=None
                note={'round':s['current']['round']+1,'reason':dec['text'] if dec else '智能托管：本回合开始时决定战术与购买。','command':None,'smart':True}
            s.setdefault('coach_notes',[None,None])[team]=note
            return
        m=copy.deepcopy(s['current']);rules(s).reset_economy(m)
        recent=[]
        for r in m['history'][-5:]:
            plant=next((e['node'] for e in r['events'] if e['kind']=='plant'),None)
            recent.append({'won':r['winner']==team,'side':'CT' if r['ct']==team else 'T','plant':plant,'site':r['commands'][team]['site']})
        view={'map':m['name'],'round':m['round']+1,'team':team,'side':'CT' if rules(s).ct_side(m)==team else 'T',
              'own':m['teams'][team],'enemy_score':m['score'][1-team],'recent':recent,'last_tactic':s['commands'][team]['tactic']}
        cmd,reason=coach.plan(view,s['seed'])
        s['commands'][team]=cmd;s.setdefault('coach_notes',[None,None])[team]={'round':m['round']+1,'reason':reason,'command':copy.deepcopy(cmd)}

    def _prepare_round(self,s,now):
        if rules(s) is not match_engine_v3 and any(s['auto']) and not s.get('coach_version'):
            s['coach_version']=coach.VERSION
        s['ready']=[False,False];s['status']='prep';s['deadline']=now+15
        s['manual_override']=[False,False]
        if rules(s) is emsim_adapter and 'current' in s:
            for team in (0,1):
                row=emsim_adapter.tactic_info(s['commands'][team].get('tactic_id'))
                # side swap (half time / overtime) or a new map: the picked tactic no longer applies
                if row and (row['map']!=s['current']['emsim_map'] or row['side']!=emsim_adapter.side_of(s['current'],team)):s['commands'][team]['tactic_id']=None
        for team in (0,1):
            if s['auto'][team]:self._plan(s,team)

    def _round(self,s,now):
        commands = _round_commands(s)
        kwargs = {'smart': smart_teams(s)} if rules(s) is emsim_adapter else {}
        rules(s).simulate_round(s['current'], commands, s['seed'], s['map_index'], **kwargs)
        self._end_round(s, now)

    def _end_round(self,s,now):
        for i, cmd in enumerate(s['commands']):
            if cmd.get('focus'):s['focus_used'][i]=True
            cmd.pop('focus',None)
            # A concrete original tactic is chosen per round, as in the original UI (SimUi resets it to "default").
            if cmd.get('tactic_id'):cmd['tactic_id']=None
        s['status']='playback';s['deadline']=now+8;s['ready']=[False,False]

    def _settle(self,db,s,now):
        gid=s['gid'];uids=s['uids'];win=s['winner'];s['settlement']={'rated':False,'rewards':[0,0],'elo_delta':[0,0]}
        if s['mode']!='ranked':return
        # 2026-11-27: an unlimited academy side has its own Elo and its own 3 daily rewards ('academy:<gid>' rows of
        # cs_ratings / cs_rewards); the money goes to the manager's wallet of the group, as every academy payment
        sides=s.get('side_gids') or [gid,gid]
        keys=[u if sides[i]==gid else u+'@academy' for i,u in enumerate(uids)]
        day=datetime.fromtimestamp(now,ZoneInfo('Asia/Shanghai')).date().isoformat();pair=':'.join(sorted(keys))
        if db.execute('SELECT 1 FROM cs_settlements WHERE gid=? AND pair=? AND day=?',(gid,pair,day)).fetchone():
            s['settlement']['reason']='同一对手今日已经结算';return
        ratings=[]
        for i,uid in enumerate(uids):
            db.execute('INSERT OR IGNORE INTO cs_ratings VALUES(?,?,1000,0,0)',(sides[i],uid))
            ratings.append(db.execute('SELECT elo FROM cs_ratings WHERE gid=? AND uid=?',(sides[i],uid)).fetchone()[0])
        delta=round(24*(1-1/(1+10**(max(-2000,min(2000,ratings[1-win]-ratings[win]))/400))))
        for i,uid in enumerate(uids):
            change=delta if i==win else -delta;s['settlement']['elo_delta'][i]=change
            db.execute('UPDATE cs_ratings SET elo=elo+?,wins=wins+?,losses=losses+? WHERE gid=? AND uid=?',(change,int(i==win),int(i!=win),sides[i],uid))
            count=db.execute('SELECT count(*) FROM cs_rewards WHERE gid=? AND uid=? AND day=?',(sides[i],uid,day)).fetchone()[0]
            # Forfeit awards Elo, but no game currency to either party.
            if count<3 and not s.get('forfeit'):
                reward=eco.MATCH_WIN if i==win else eco.MATCH_LOSS;s['settlement']['rewards'][i]=reward
                db.execute('INSERT INTO cs_rewards VALUES(?,?,?,?,?)',(s['id'],uid,sides[i],day,reward))
                db.execute('UPDATE league_wallet SET balance=balance+? WHERE gid=? AND uid=?',(reward,gid,uid))
                db.execute('INSERT INTO league_ledger(gid,uid,delta,kind,ref,created) VALUES(?,?,?,?,?,?)',(gid,uid,reward,'match',str(s['id']),now))
        s['settlement']['rated']=True
        db.execute('INSERT INTO cs_settlements VALUES(?,?,?,?,?)',(s['id'],gid,pair,day,json.dumps(s['settlement'])))

    def _finish(self,db,s,winner,now):
        s['winner']=winner;s['status']='finished';s['ended']=now;s['deadline']=None
        self._settle(db,s,now);db.execute('DELETE FROM cs_match_locks WHERE mid=?',(s['id'],))
        mode={'training':'训练赛','academy_friendly':'青训友谊赛','friendly':'友谊赛','ranked':'排位赛','world':'挑战战队','exhibition':'战队模拟'}.get(s['mode'],'对战')
        for side,manager in enumerate(s['uids']):
            if not manager:continue
            a,b=s['series'][side],s['series'][1-side]
            outcome='胜' if winner==side else '负'
            body=f"{s['names'][side]} {a}–{b} {s['names'][1-side]}"
            if s.get('forfeit'):body+='（弃权结算）'
            inbox.record(db,s['gid'],manager,'match_result',s['id'],mode+'结束 · '+outcome,body,'match')

    def _cancel(self,db,s,reason):
        s.update(status='cancelled',reason=reason,deadline=None)
        db.execute('DELETE FROM cs_match_locks WHERE mid=?',(s['id'],))

    def _advance(self,db,s,now):
        status=s['status']
        if status in ('finished','cancelled'):return False
        if status in ('native_queued','native_running'):
            if now>=s['deadline']:
                self._cancel(db,s,'原游戏任务超时，阵容已释放，本场不结算。')
            elif now<s.get('native_poll_at',0):return False
            else:
                s['native_poll_at']=now+5
                try:
                    job=native_engine.request('/v1/matches/'+s['native_job']) if s.get('native_job') else native_engine.submit(s)
                    if job['status']=='failed':self._cancel(db,s,'原游戏运行失败，阵容已释放，本场不结算。')
                    else:
                        native_engine.update(s,job)
                        if job['status']=='completed':self._finish(db,s,s['series'].index(2),now)
                except native_engine.Unavailable as exc:s['native_error']=str(exc)
                except (ValueError,KeyError,TypeError):self._cancel(db,s,'原游戏结果校验未通过，本场不结算。')
            s['rev']+=1;return True
        if status=='quick':
            self._quick(db,s,now);s['rev']+=1;return True
        due=now>=s['deadline']
        if status=='invite':
            if due:self._cancel(db,s,'邀请已超时')
            else:return False
        elif status=='veto':
            team=self._veto_turn(s)
            if not due and not s['auto'][team]:return False
            choice=engine.rng_for(s['seed'],'veto',len(s['veto'])).choice(s['remaining']);self._veto(s,choice,now)
            self._quick_flow(db,s,now)
        elif status=='side':
            team=1-s['maps'][s['side_index']]['picker']
            if not due and not s['auto'][team]:return False
            self._side(s,'CT',now)
        elif status=='prep':
            # Live 3D prep is picked up by tick outside the transaction, including
            # when a concurrent manager action just moved this match into prep.
            if rules(s) is emsim_adapter or not _round_ready(s, now):return False
            self._round(s,now)
        elif status=='playback':
            if not due:return False
            m=s['current']
            if m['winner'] is not None:
                s['series'][m['winner']]+=1;s['completed'].append(m);s.pop('current')
                if max(s['series'])==2:self._finish(db,s,s['series'].index(2),now)
                else:s['map_index']+=1;self._start_map(s,now)
            else:self._prepare_round(s,now)
        s['rev']+=1;return True

    def _commit_round(self, job, result, now):
        s, source, _ = job
        current, replay = result
        current['history'] = s['current']['history'] + current['history']
        s['current'] = current
        self._end_round(s, now)
        s['rev'] += 1
        state, summary = self._encode(s)
        with self.league.connect() as db:
            # The conditional update starts the write transaction. A pause, new
            # command or forfeit during simulation invalidates the whole result.
            updated = db.execute("""UPDATE cs_matches SET status=?,updated=?,state=?,summary=?
                                    WHERE id=? AND gid=? AND status='prep' AND state=?""",
                                 (s['status'], time.time(), state, summary, s['id'], s['gid'], source))
            if updated.rowcount and replay is not None:
                db.execute('INSERT INTO cs_match_replays VALUES(?,?,?,?)',
                           (s['id'], s['map_index'], current['round'], replay))
            if updated.rowcount and current['winner'] is not None:
                player_training.credit(self.league, db, s, [s['map_index']], now)

    def _play_ready(self, jobs, now, errors):
        parallel = len(jobs) > 1 and self.round_workers > 1 and time.monotonic() >= self._pool_retry_at
        pending = {}
        local = []
        broken = False
        for job in jobs:
            if parallel and not broken:
                try:
                    if self._round_pool is None:
                        self._round_pool = ProcessPoolExecutor(self.round_workers, mp_context=multiprocessing.get_context('spawn'))
                    pending[self._round_pool.submit(_simulate_live_round, *job[2])] = job
                    continue
                except (BrokenProcessPool, OSError):
                    broken = True
            local.append(job)
        for future in as_completed(pending):
            job = pending[future]
            try:
                self._commit_round(job, future.result(), now)
            except BrokenProcessPool:
                broken = True
                local.append(job)
            except Exception as exc:
                errors.append(exc)
        if broken:
            logging.getLogger('astrbot').warning('3D 比赛工作进程不可用，本轮在本地重算，60 秒后重试进程池')
            self._stop_pool()
            self._pool_retry_at = time.monotonic() + 60
        for job in local:
            try:
                self._commit_round(job, _simulate_live_round(*job[2]), now)
            except Exception as exc:
                errors.append(exc)

    def _stop_pool(self):
        if self._round_pool is not None:
            self._round_pool.shutdown(wait=True, cancel_futures=True)
            self._round_pool = None

    def close(self):
        with self._tick_lock:
            self._closed = True
            self._stop_pool()

    def tick(self,now=None):
        with self._tick_lock:
            if not self._closed:
                now = time.time() if now is None else now
                try:
                    self._tick(now)
                finally:
                    maintenance.beat(self.league.state, now)

    def resume_after_downtime(self, now=None, last=None):
        """Plugin start, before the web server and the match loop: give every running match back the time
        the restart took (maintenance.py).  Returns (gap seconds, matches shifted)."""
        now = time.time() if now is None else now
        if last is None:
            last = maintenance.last_beat(self.league.state)
        if last is None:
            # First start of a version with a heartbeat: the last match transition approximates the stop.
            with self.league.connect() as db:
                last = db.execute('SELECT max(updated) FROM cs_matches').fetchone()[0]
        gap = now - last if last else 0.0
        shifted = 0
        if gap >= maintenance.MIN_GAP:
            with self.league.connect() as db:
                db.execute('BEGIN IMMEDIATE')
                for gid, mid in db.execute("SELECT gid,id FROM cs_matches WHERE status NOT IN ('finished','cancelled')").fetchall():
                    s = self._load(db, gid, mid)
                    if maintenance.shift_state(s, last, gap):
                        s['rev'] += 1
                        self._save(db, s)
                        shifted += 1
        maintenance.beat(self.league.state, now)
        return gap, shifted

    def _tick(self, now):
        with self.league.connect() as db:
            ids = db.execute("""SELECT gid,id,status FROM cs_matches WHERE status NOT IN ('finished','cancelled')
                                AND (status != 'playback' OR COALESCE(json_extract(summary,'$.deadline'),0) <= ?)""",
                             (now,)).fetchall()
        jobs, errors = [], []
        for gid, mid, status in ids:
            # A late BO3 snapshot includes several maps. Bound retained snapshots
            # even when many groups start matches in the same second.
            if len(jobs) >= 2 * max(1, self.round_workers):
                self._play_ready(jobs, now, errors)
                jobs.clear()
            try:
                with self.league.connect() as db:
                    if status == 'prep':
                        row = db.execute("SELECT state FROM cs_matches WHERE id=? AND gid=? AND status='prep'", (mid, gid)).fetchone()
                        if row is None:
                            continue
                        s = json.loads(row[0])
                        if rules(s) is emsim_adapter:
                            if _round_ready(s, now):
                                args = (dict(s['current'], history=[]), _round_commands(s), s['seed'], s['map_index'], smart_teams(s))
                                jobs.append((s, row[0], args))
                            continue
                    db.execute('BEGIN IMMEDIATE');s=self._load(db,gid,mid)
                    if self._advance(db,s,now):self._save(db,s)
            except Exception as exc:
                errors.append(exc)
        self._play_ready(jobs, now, errors)
        if errors:raise errors[0]

    def action(self,gid,uid,payload,nonce,manager_token=None,now=None):
        if not isinstance(payload,dict) or not isinstance(nonce,str) or not 8<=len(nonce)<=120:raise ValueError('请求格式无效。')
        now=time.time() if now is None else now
        with self.league.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            if manager_token is not None:uid=self._auth(db,gid,manager_token)
            uid=str(uid);self._member(db,gid,uid)
            duplicate=db.execute('SELECT result FROM cs_match_actions WHERE gid=? AND uid=? AND nonce=?',(gid,uid,nonce)).fetchone()
            if duplicate:return json.loads(duplicate[0])
            kind=payload.get('action')
            if kind=='auto_accept':
                enabled = payload.get('enabled')
                youth = payload.get('academy', False)
                if not isinstance(enabled,bool) or not isinstance(youth,bool):raise ValueError('请选择开启或关闭自动应战。')
                scope = academy.PREFIX + gid if youth else gid
                if enabled:
                    db.execute('INSERT OR IGNORE INTO cs_auto_accept(gid,uid) VALUES(?,?)',(scope,uid))
                else:
                    db.execute('DELETE FROM cs_auto_accept WHERE gid=? AND uid=?',(scope,uid))
                result={'ok':True,'auto_accept':enabled,'academy':youth,
                        'message':('青训队自动应战（青训友谊赛）已' if youth else '本群自动应战已')+('开启' if enabled else '关闭')}
                db.execute('INSERT INTO cs_match_actions VALUES(?,?,?,?,?)',(gid,uid,nonce,json.dumps(result),now))
                return result
            if kind=='auto_pref':
                if not isinstance(payload.get('enabled'),bool):raise ValueError('托管参数无效。')
                db.execute('INSERT INTO cs_auto_pref VALUES(?,?,?,?) ON CONFLICT(gid,uid) DO UPDATE SET auto=excluded.auto,updated=excluded.updated',(gid,uid,int(payload['enabled']),now))
                result={'ok':True,'auto_pref':payload['enabled'],'message':'已设为开赛即托管' if payload['enabled'] else '已设为开赛手操'}
                db.execute('INSERT INTO cs_match_actions VALUES(?,?,?,?,?)',(gid,uid,nonce,json.dumps(result),now))
                return result
            if kind=='create':s=self._new(db,gid,uid,payload.get('mode'),payload.get('target'),now,payload)
            else:
                mid=payload.get('id')
                if not isinstance(mid,int):raise ValueError('请指定比赛编号。')
                s=self._load(db,gid,mid)
                if uid not in s['uids']:raise ValueError('只能操作自己参加的比赛。')
                team=s['uids'].index(uid)
                if s['status'] in ('finished','cancelled'):raise ValueError('比赛已经结束。')
                if payload.get('rev') is not None and payload['rev']!=s['rev']:raise ValueError('比赛已推进，请刷新后重新操作。')
                if now>=s['deadline']:raise ValueError('当前阶段已到时，请稍后刷新。')
                if kind in ('accept','decline','cancel'):
                    if s['status']!='invite':raise ValueError('邀请已经处理。')
                    if kind=='cancel' and team!=0 or kind!='cancel' and team!=1:raise ValueError('只能由邀请的对应本人操作。')
                    if kind=='accept':
                        self._accept_invite(db,s,now,payload)
                    else:
                        self._cancel(db,s,'邀请已取消或拒绝')
                        text='拒绝了你的对战邀请' if kind=='decline' else '撤回了对战邀请'
                        inbox.record(db,gid,s['uids'][1-team],'invite_closed',mid,'对战邀请已结束',s['names'][team]+text+'。','match')
                elif kind=='auto':
                    if is_native(s) and s['status'] not in ('veto','side'):
                        raise ValueError('这场由电竞经理原游戏自动指挥，暂不支持中途切换托管。')
                    if is_quick(s) and s['status']!='veto':raise ValueError('快速模式只有禁图阶段可以托管。')
                    if not isinstance(payload.get('enabled'),bool):raise ValueError('托管参数无效。')
                    s['auto'][team]=payload['enabled']
                    if rules(s) is not match_engine_v3:
                        s['coach_version']=coach.VERSION
                        s.setdefault('manual_override',[False,False])[team]=False
                        if payload['enabled'] and s['status']=='prep':self._plan(s,team)
                elif kind=='veto':
                    if s['status']!='veto' or self._veto_turn(s)!=team:raise ValueError('还未轮到你禁选图。')
                    self._veto(s,payload.get('map'),now)
                elif kind=='side':
                    if s['status']!='side' or 1-s['maps'][s['side_index']]['picker']!=team:raise ValueError('当前不由你选边。')
                    self._side(s,payload.get('side'),now)
                elif kind in ('command','ready','pause'):
                    if s['status']!='prep':raise ValueError('仅在回合准备阶段操作。')
                    if kind=='pause':
                        key=f"{team}:{rules(s).phase(s['current']['round'])}"
                        if key in s['pause_used']:raise ValueError('本半场暂停已使用。')
                        s['pause_used'].append(key);s['pause_until']=now+30;s['deadline']=max(s['deadline'],now+30)
                    elif kind=='ready':s['ready'][team]=True
                    else:
                        command=payload.get('command')
                        if not isinstance(command,dict):raise ValueError('战术参数无效。')
                        allowed={'tactic':rules(s).TACTICS,'site':('A','B','auto'),'pace':('slow','balanced','fast'),'save':('never','normal','early'),'utility':('early','balanced','late')}
                        if rules(s) is not match_engine_v3:allowed.update(budget=equipment.BUYS,loadout=equipment.LOADOUTS)
                        if rules(s) is emsim_adapter:
                            # A concrete original tactic of this map and side, or None (use the intent).
                            if command.get('tactic_id')=='':command['tactic_id']=None
                            valid=[r['id'] for r in emsim_adapter.tactics_for(s['current']['emsim_map'],emsim_adapter.side_of(s['current'],team))]
                            allowed['tactic_id']=[None]+valid
                            if 'tactic' in command and 'tactic_id' not in command:command['tactic_id']=None
                        for key,value in command.items():
                            if key=='focus':
                                if value is not None and (s['focus_used'][team] or value not in [p['id'] for p in s['rosters'][team]]):raise ValueError('每图仅一次核心资源，请选择本队选手。')
                            elif key not in allowed or value not in allowed[key]:raise ValueError('战术参数无效。')
                        s['commands'][team].update(command);s['ready'][team]=False
                        s.setdefault('manual_override',[False,False])[team]=True
                        s.setdefault('coach_notes',[None,None])[team]=None
                elif kind=='forfeit':
                    if payload.get('confirm') is not True:raise ValueError('认输需明确确认。')
                    if s['status']=='invite':self._cancel(db,s,'邀请已取消')
                    else:s['forfeit']=uid;self._finish(db,s,1-team,now)
                else:raise ValueError('未知操作。')
                self._quick_flow(db,s,now)
                s['rev']+=1
            self._save(db,s)
            result={'ok':True,'id':s['id'],'message':f"比赛 #{s['id']} · 操作成功"}
            if kind=='create' and s.get('auto_accepted'):result['auto_accepted']=True
            if is_quick(s):
                result['quick']=True;result['status']=s['status']
                if s.get('quick_result'):result['summary']=emquick_adapter.text(s)
            db.execute('INSERT INTO cs_match_actions VALUES(?,?,?,?,?)',(gid,uid,nonce,json.dumps(result),now))
            return result

    def _public(self,s,uid=None,detail=True,replay=None,db=None):
        out={k:copy.deepcopy(s.get(k)) for k in ('id','mode','status','created','uids','names','deadline','rev','winner','series','remaining','veto','maps','map_index','auto','ready','commit','engine','ended','reason','settlement','forfeit','coach_version')}
        if s.get('tourney'):out.update(tourney=copy.deepcopy(s['tourney']),replay_pruned=bool(s.get('replay_pruned')),detail_pruned=bool(s.get('detail_pruned')))
        out['coach_status']=['manual' if not s['auto'][i] else 'adaptive' if s.get('coach_version')==coach.VERSION and rules(s) is not match_engine_v3 else 'legacy' for i in (0,1)]
        if rules(s) is emsim_adapter:out['coach_status']=['manual' if not s['auto'][i] else 'smart' if smart_teams(s)[i] else 'original_ai' for i in (0,1)]
        out['rosters']=[[{k:p[k] for k in ('id','name','role','reserve_penalty') if k in p} for p in squad] for squad in s['rosters']]
        if s.get('world'):out['world']=copy.deepcopy(s['world'])
        if detail and s['engine'] in (manager_engine.VERSION,emsim_adapter.VERSION,emquick_adapter.VERSION):
            for squad,public in zip(s['rosters'],out['rosters']):
                for p,row in zip(squad,public):
                    row.update(attributes=dict(p['attributes']),rating_source=p['rating_source'])
                    if p.get('coach_penalty') is not None:row['coach_penalty']=p['coach_penalty']   # 教练卡: shown attributes already include it
                    if s['engine']!=manager_engine.VERSION:row.update(temporary=bool(p.get('temporary')),attribute_source=mod_ratings.SOURCE)
                    if p.get('world'):row.update({k:p.get(k) for k in ('world','country','stars','natural_role','position_from','card')})
                    elif s.get('world') and p['id'] in self.league.by_id:row['country']=self.league.by_id[p['id']].get('country')
                    if s.get('world'):row['photo']=world_teams.photo(p,self.league.by_id,self.photo_state)
        if s['status']=='veto':out['turn']=self._veto_turn(s);out['veto_kind']=self._veto_kind(s)
        if s['status']=='side':out['turn']=1-s['maps'][s['side_index']]['picker'];out['side_index']=s['side_index']
        if s['status']=='finished':out['seed']=s['seed']
        if uid and uid in s['uids']:
            team=s['uids'].index(uid);out['me']={'team':team,'command':copy.deepcopy(s['commands'][team]),'focus_used':s['focus_used'][team]}
            out['me']['auto_plan']=copy.deepcopy(s.get('coach_notes',[None,None])[team])
            out['me']['manual_override']=s.get('manual_override',[False,False])[team]
            if 'current' in s:
                m=copy.deepcopy(s['current'])
                if s['status']=='prep':rules(s).reset_economy(m)
                out['me']['economy']=[{k:p[k] for k in ('id','name','money','weapon','armor','utility','armor_hp','helmet','kit','grenades','last_buy') if k in p} for p in m['teams'][team]]
                out['me']['loss_bonus']=engine.LOSS[min(4,m['loss'][team])]
                out['me']['next_loss_bonus']=engine.LOSS[min(4,m['loss'][team]+1)]
                enemy_cash=sum(p['money'] for p in m['teams'][1-team])/5
                out['me']['enemy_economy']='富裕' if enemy_cash>=4500 else '一般' if enemy_cash>=2500 else '紧张'
                out['me']['pause_used']=f"{team}:{rules(s).phase(m['round'])}" in s['pause_used']
                if rules(s) is emsim_adapter and s['status']=='prep':out['me']['tactic_menu']=emsim_adapter.tactic_menu(s['current'],team,s['commands'][team])
        if is_native(s):return native_engine.public(s,out,detail)
        if is_quick(s):return self._public_quick(s,out,detail)
        if not detail:
            if 'current' in s:out['score']=s['current']['score'];out['map_name']=s['current']['name']
            return out
        if 'duels' in s:out['duels']=copy.deepcopy(s['duels'])
        out['completed']=[]
        all_maps=s['completed']+([s['current']] if 'current' in s else [])
        managers=(s.get('tourney') or {}).get('uids',s['uids'])
        viewer=managers.index(uid) if uid and uid in managers else None
        for mi,m in enumerate(all_maps):
            rounds=[]
            for r in m['history']:
                clean={k:copy.deepcopy(r[k]) for k in ('number','ct','winner','reason','score','duration')}
                if rules(s) is emsim_adapter and r.get('tactic'):clean['tactic_zh']=[emsim_adapter.tactic_zh(t) for t in r['tactic']]
                selected=replay==f"{mi}:{r['number']}" if replay else mi==len(all_maps)-1 and r['number']==m['round']
                if selected and 'start' in r:  # tournament series past their retention keep no round detail
                    clean['start']=copy.deepcopy(r['start'])
                    clean['events']=[copy.deepcopy(e) for e in r['events'] if e['kind'] not in ('buy','team_drop')]
                    if rules(s) is emsim_adapter:
                        clean.update({k:copy.deepcopy(v) for k,v in r.items() if k not in clean and k!='commands'})
                        if db is not None and not all(k in clean for k in REPLAY_KEYS):
                            row=db.execute('SELECT data FROM cs_match_replays WHERE mid=? AND map_index=? AND round=?',(s['id'],mi,r['number'])).fetchone()
                            if row:clean.update(json.loads(zlib.decompress(row[0])))
                rounds.append(clean)
            out['completed'].append({'name':m['name'],'score':m['score'],'round':m['round'],'winner':m['winner'],'ct':rules(s).ct_side(m),'graph':rules(s).MAPS[m['name']],'stats':rules(s).summary(m),'history':rounds,
                                     'insights':match_insights.map_insights(m) if rules(s) is emsim_adapter else None})  # 对位 / 多杀 / 残局 / Rating / MVP
            review=team_style.review(m,viewer)
            if review:out['completed'][-1]['style_review']=review
        return out

    def _public_quick(self,s,out,detail):
        q=s.get('quick_result')
        out['coach_status']=['quick','quick']
        out['quick']={'engine':'emquick '+emquick_adapter.EMQUICK_BUILD+' · mode=mod','attribute_source':mod_ratings.SOURCE}
        if s.get('quick_error'):out['quick']['error']='结算失败'
        if q:
            out['quick'].update(score=q['score'],chances=q['chances'],mvp=q.get('mvp'),mvp_name=q.get('mvp_name'),date=q['date'],event=q['event'])
            maps=emquick_adapter.completed(s)
            if maps:out['score']=maps[-1]['score'];out['map_name']=maps[-1]['name']
            if detail:
                out['completed']=maps;out['quick']['players']=copy.deepcopy(q['players'])
        elif detail:out['completed']=[]
        return out

    def view(self,gid,token,manager_token='',mid=None,replay=None):
        with self.league.connect() as db:
            db.execute('BEGIN');self.group_auth(db,gid,token)
            uid=self._auth(db,gid,manager_token) if manager_token else None
            if mid is not None:return {'match':self._public(self._load(db,gid,mid),uid,replay=replay,db=db),'uid':uid,'server_time':time.time()}
            rows=db.execute("""SELECT summary FROM cs_matches WHERE gid=? AND json_extract(summary,'$.mode') NOT IN ('training','tourney')
                ORDER BY CASE WHEN status IN ('finished','cancelled') THEN 1 ELSE 0 END,id DESC LIMIT 50""",(gid,)).fetchall()
            training=None
            if uid:
                training=db.execute("""SELECT m.id FROM cs_match_locks l JOIN cs_matches m ON m.id=l.mid AND m.gid=l.gid
                    WHERE l.gid=? AND l.uid=? AND json_extract(m.summary,'$.mode')='training'""",(gid,uid)).fetchone()
            board=[{'uid':u,'elo':e,'wins':w,'losses':l,**({'academy':True,'name':academy.display_name(db,gid,u,main_name=self._name_or_uid(db,gid,u))} if y else {})}
                   for u,e,w,l,y in db.execute('''SELECT uid,elo,wins,losses,gid<>? FROM cs_ratings WHERE gid IN (?,?)
                       ORDER BY elo DESC,uid LIMIT 30''',(gid,gid,academy.PREFIX+gid))]
            return {'matches':[json.loads(r[0]) for r in rows],'own_training':training[0] if training else None,'ratings':board,'uid':uid,'server_time':time.time(),'auto_pref':self._auto_pref(db,gid,uid) if uid else None,
                    'auto_accept':self._auto_accept(db,gid,uid) if uid else None,
                    'academy_auto_accept':self._auto_accept(db,academy.PREFIX+gid,uid) if uid else None,
                    'clubs':[c for c in club_catalog(self.league.by_id) if c['available']],'map_pool':list(engine.MAP_NAMES),'modes':['3d']}

    def record(self,db,gid,uid):
        """#战绩: Elo row plus ranked results split by engine (3D / 快速 / 原游戏 / 旧版)."""
        row=db.execute('SELECT elo,wins,losses FROM cs_ratings WHERE gid=? AND uid=?',(gid,uid)).fetchone()
        split={}
        for raw, in db.execute(f"SELECT state FROM cs_matches WHERE gid=? AND status='finished' AND {LISTED} ORDER BY id DESC LIMIT 1000",(gid,)):
            s=json.loads(raw)
            if uid not in s['uids'] or s['mode']!='ranked' or not (s.get('settlement') or {}).get('rated'):continue
            w=split.setdefault(engine_label(s),[0,0]);w[0 if s['winner']==s['uids'].index(uid) else 1]+=1
        head=f'排位 Elo {row[0]} · {row[1]}胜{row[2]}负' if row else '排位 Elo 1000 · 暂无计分场次'
        if split:head+='（'+'，'.join(f'{k} {v[0]}胜{v[1]}负' for k,v in sorted(split.items()))+'）'
        w=self.world_record(db,gid,uid)
        if w[0]+w[1]:head+=f'\n对真实战队 {w[0]}胜{w[1]}负（#挑战战队，不计 Elo）'
        return head

    def world_record(self,db,gid,uid):
        """[wins, losses] of the manager's finished #挑战战队 series (forfeits are losses); the manager is side 0."""
        out=[0,0]
        for raw, in db.execute(f"SELECT state FROM cs_matches WHERE gid=? AND status='finished' AND {LISTED} AND instr(state,'\"mode\":\"world\"')>0",(gid,)):
            s=json.loads(raw)
            if s.get('mode')=='world' and s['uids'][0]==uid and s.get('winner') in (0,1):out[0 if s['winner']==0 else 1]+=1
        return out

    # ---------------------------------------------------------------- #战术: original tactics (3D)

    def _tactic_ctx(self,gid,uid,active,need_prep=False):
        if active is None:raise ValueError('你当前没有进行中的比赛。#训练赛 或 #挑战 @群友 开始。')
        with self.league.connect() as db:s=self._load(db,gid,active)
        if rules(s) is not emsim_adapter or 'current' not in s:raise ValueError('原版战术列表只用于 3D 模式的进行中地图。')
        if s['status'] not in ('prep','playback') or need_prep and s['status']!='prep':raise ValueError('仅在回合准备阶段选择战术，请等下一回合准备。')
        team=s['uids'].index(uid);m=s['current']
        buy,source=emsim_adapter.round_buy(m,team,s['commands'][team].get('budget'))
        return {'s':s,'team':team,'m':m,'side':emsim_adapter.side_of(m,team),'map':m['emsim_map'],'buy':buy,'source':source,
                'rows':emsim_adapter.tactics_for(m['emsim_map'],emsim_adapter.side_of(m,team))}

    @staticmethod
    def _buy_text(ctx):
        return emsim_adapter.BUY_ZH[ctx['buy']]+{'pistol':'（半场首局）','manual':'（#经济 指定）','recommended':'（原版推荐）'}[ctx['source']]

    MAP_WORDS={**{k.lower():k for k in emsim_adapter.EMSIM_MAP},'dust':'Dust2','d2':'Dust2','沙二':'Dust2','炙热沙城':'Dust2','荒漠迷城':'Mirage','米拉':'Mirage','炼狱小镇':'Inferno','小镇':'Inferno','核子危机':'Nuke','核电':'Nuke','远古遗迹':'Ancient','阿努比斯':'Anubis','死亡游乐园':'Overpass','游乐园':'Overpass'}

    def _tactic_browse(self,args):
        """#战术 列表 Mirage [T|CT] [全装|…|全部]: browse the catalog without a match."""
        name=self.MAP_WORDS[args[0].lower()];side='T';want='all';rest=args[1:]
        for a in rest:
            if a.upper() in ('T','CT'):side=a.upper()
            elif a in ('进攻','攻'):side='T'
            elif a in ('防守','守'):side='CT'
            elif a in BUY_WORDS:want=BUY_WORDS[a]
            else:raise ValueError('用法：#战术 列表 地图 [T|CT] [全部|手枪|全装|半起|强起|经济]，例如 #战术 列表 Mirage CT 全装')
        rows=emsim_adapter.tactics_for(emsim_adapter.EMSIM_MAP[name],side);zh=emsim_adapter.BUY_ZH
        lines=[f"{name} · {'T（进攻）' if side=='T' else 'CT（防守）'} · 原版战术 {len(rows)} 套"]
        if want=='all':
            for b in zh:lines.append(f"【{zh[b]}】"+'｜'.join(f"{r['no']} {r['zh']}" for r in rows if r['buy']==b))
            lines.append(f"#战术 列表 {name} {side} 全装 等查看说明；比赛中 #战术 编号 选择。")
        else:
            lines.append(f"【{zh[want]}】");lines+=[f"{r['no']}. {r['zh']}：{r['desc']}" for r in rows if r['buy']==want]
            lines.append('比赛中回合准备时 #战术 编号 选择（编号按本图本方固定）。')
        return chr(10).join(lines)

    def _tactic_list(self,gid,uid,active,args):
        if args and args[0].lower() in self.MAP_WORDS:return self._tactic_browse(args)
        if active is None:raise ValueError('不在比赛中：#战术 列表 地图 [T|CT] [全装|…]，例如 #战术 列表 Mirage CT')
        ctx=self._tactic_ctx(gid,uid,active)
        want=BUY_WORDS.get(args[0],None) if args else ctx['buy']
        if want is None:raise ValueError('用法：#战术 列表 [全部|手枪|全装|半起|强起|经济]')
        s,m,rows,zh=ctx['s'],ctx['m'],ctx['rows'],emsim_adapter.BUY_ZH
        head=f"{m['name']} · {'T（进攻）' if ctx['side']=='T' else 'CT（防守）'} · 本回合买枪：{self._buy_text(ctx)}"
        current=emsim_adapter.tactic_info(s['commands'][ctx['team']].get('tactic_id'))
        lines=[head]
        if want=='all':
            for b in zh:
                lines.append(f"【{zh[b]}】"+'｜'.join(f"{r['no']} {r['zh']}" for r in rows if r['buy']==b))
            lines.append('#战术 列表 全装 等查看说明；#战术 编号 选择。')
        else:
            lines.append(f"【{zh[want]}】")
            lines+=[f"{r['no']}. {r['zh']}：{r['desc']}" for r in rows if r['buy']==want]
            if want!=ctx['buy']:lines.append(f"提示：这些战术属于{zh[want]}，与本回合买枪不同；可以选，买枪仍按{zh[ctx['buy']]}。")
            lines.append('#战术 编号 选择；#战术 列表 全部 看 36 套；快捷意图 #战术 爆弹 A 仍可用。')
        lines.append('当前：'+(f"#{current['no']} {current['zh']}" if current and current['map']==ctx['map'] and current['side']==ctx['side'] else '快捷意图 '+next((k for k,v in TACTIC_ZH.items() if v==s['commands'][ctx['team']].get('tactic')),'默认')))
        return '\n'.join(lines)

    def _tactic_pick(self,gid,uid,active,token):
        ctx=self._tactic_ctx(gid,uid,active,need_prep=True)
        found=emsim_adapter.find_tactics(ctx['map'],ctx['side'],token)
        if len(found)>1:found=[r for r in found if r['buy']==ctx['buy']] if sum(r['buy']==ctx['buy'] for r in found)==1 else found
        if not found:raise ValueError(f"没有找到战术“{token}”。#战术 列表 查看本图{ctx['side']}方战术编号（1–36）。")
        if len(found)>1:raise ValueError('有多个战术匹配：'+'、'.join(f"#{r['no']} {r['zh']}（{emsim_adapter.BUY_ZH[r['buy']]}）" for r in found[:8])+'。请用编号选择。')
        return found[0],ctx

    def _tactic_reply(self,result,row,ctx):
        s=ctx['s'];lines=[f"{result['message']}。已选择 {s['current']['name']} {ctx['side']} #{row['no']}「{row['zh']}」（{row['en']} · {emsim_adapter.BUY_ZH[row['buy']]}）",
                          '说明：'+row['desc'],'执行：'+row['plan']]
        warn=emsim_adapter.tactic_warning(row,ctx['buy'],self._buy_text(ctx)[len(emsim_adapter.BUY_ZH[ctx['buy']]):])
        if warn:lines.append('提示：'+warn)
        if s['auto'][ctx['team']]:lines.append('你开启了托管：本回合采用此战术，下回合恢复'+('智能托管' if rules(s) is emsim_adapter else '原版 AI 指挥')+'。')
        else:lines.append('只用于本回合（同原版：每回合重置为 default），下回合恢复快捷意图；发送 #战术 默认 等快捷意图可取消。')
        return '\n'.join(lines)+'\n#比赛网页 查看详情。'

    def command(self,gid,uid,text,event_id='',target=None):
        parts=text.strip().removeprefix('#').split();cmd=parts[0];args=parts[1:]
        quick=any(a.lower() in QUICK_WORDS for a in args)
        auto_veto=any(a in AUTO_WORDS for a in args)
        if cmd in ('训练赛','挑战','友谊赛','青训友谊赛','战队模拟','战队模拟赛','接受挑战','挑战战队'):
            if quick and not QUICK_CREATION_ENABLED:
                raise ValueError('快速模式已关闭。请移除“快速”，使用 3D 模式开赛。')
            args=[a for a in args if a.lower() not in QUICK_WORDS and a not in AUTO_WORDS]
        if cmd=='对局帮助':return HELP
        if cmd=='自动应战' and args[:1]==['青训']:
            args=args[1:]
            if args==['名单']:
                from . import teams as team_profiles
                with self.league.connect() as db:
                    names=team_profiles.group_display_names(db,gid)
                    opened=[names.get(u,u) for u, in db.execute("""SELECT a.uid FROM cs_auto_accept a
                        JOIN league_members m ON m.gid=? AND m.uid=a.uid WHERE a.gid=? AND m.active=1""",(gid,academy.PREFIX+gid))]
                return '本群已开启青训自动应战：'+'、'.join(sorted(opened,key=str.casefold)) if opened else '本群暂无经理开启青训自动应战。'
            if not args:
                with self.league.connect() as db:enabled=self._auto_accept(db,academy.PREFIX+gid,str(uid))
                return '你的青训队自动应战已'+('开启' if enabled else '关闭')+'。开启后自动接受本群青训友谊赛（不计积分与奖金）。用 #自动应战 青训 开 或 #自动应战 青训 关 修改。'
            if args not in (['开'],['关']):raise ValueError('用法：#自动应战 青训 开、#自动应战 青训 关 或 #自动应战 青训 名单。')
            nonce='qq:'+digest(event_id) if event_id else secrets.token_hex(16)
            return self.action(gid,uid,{'action':'auto_accept','enabled':args==['开'],'academy':True},nonce)['message']+'。青训友谊赛不计积分与奖金。'
        if cmd=='自动应战':
            if args==['名单']:
                from . import teams as team_profiles
                with self.league.connect() as db:
                    names=team_profiles.group_display_names(db,gid)
                    opened=[names.get(u,u) for u, in db.execute("""SELECT a.uid FROM cs_auto_accept a
                        JOIN league_members m USING (gid,uid) WHERE a.gid=? AND m.active=1""",(gid,))]
                return '本群已开启自动应战：'+'、'.join(sorted(opened,key=str.casefold)) if opened else '本群暂无经理开启自动应战。'
            if not args:
                with self.league.connect() as db:
                    enabled=self._auto_accept(db,gid,str(uid)); youth=self._auto_accept(db,academy.PREFIX+gid,str(uid))
                return ('你在本群的自动应战已'+('开启' if enabled else '关闭')+'。'+AUTO_ACCEPT_RULE+'用 #自动应战 开 或 #自动应战 关 修改。'
                        +'\n青训队自动应战已'+('开启' if youth else '关闭')+'，用 #自动应战 青训 开|关 修改。')
            if args not in (['开'],['关']):raise ValueError('用法：#自动应战 开、#自动应战 关 或 #自动应战 名单。')
            nonce='qq:'+digest(event_id) if event_id else secrets.token_hex(16)
            return self.action(gid,uid,{'action':'auto_accept','enabled':args==['开']},nonce)['message']+'。'+AUTO_ACCEPT_RULE
        if cmd=='默认托管':
            if args not in ([],['开'],['关']):raise ValueError('用法：#默认托管 开 或 #默认托管 关（不带参数查看当前设置）。')
            if not args:
                with self.league.connect() as db:on=self._auto_pref(db,gid,str(uid))
                return f"你的默认设置：{'开赛即托管' if on else '开赛手操'}。#默认托管 开|关 修改；比赛中仍可 #托管 开|关 随时切换。"
            result=self.action(gid,uid,{'action':'auto_pref','enabled':args[0]=='开'},'qq:'+digest(event_id) if event_id else secrets.token_hex(16))
            return (result['message']+'：以后新开的比赛（训练赛、挑战、接受挑战、挑战战队）'
                    +('从禁图、选边到每回合都由智能托管指挥' if result['auto_pref'] else '从禁图开始由你手动操作')+'；比赛中仍可 #托管 开|关 切换。')
        if cmd=='战队列表':
            page=args[0].removeprefix('第').removesuffix('页') if args else '1'
            if len(args)>1 or not page.isdigit():raise ValueError('用法：#战队列表 [页码]，例如 #战队列表 2')
            return world_teams.list_text(int(page))
        if cmd=='战队':
            if not args:raise ValueError('用法：#战队 队名或编号（如 #战队 Vitality、#战队 NAVI）；#战队列表 查看全部可挑战的战队。')
            return world_teams.team_text(' '.join(args))
        if cmd=='挑战战队':
            if not args:raise ValueError('用法：#挑战战队 队名 [自动]，例如 #挑战战队 Vitality；#战队列表 查看可挑战的战队。')
            nonce='qq:'+digest(event_id) if event_id else secrets.token_hex(16)
            result=self.action(gid,uid,{'action':'create','mode':'world','team':' '.join(args),'quick':quick,'auto_veto':auto_veto},nonce)
            with self.league.connect() as db:s=self._load(db,gid,result['id'])
            lineup='对手首发：'+'，'.join(f"{p['role']} {p['name']}" for p in s['rosters'][1])
            note='挑战真实战队不结算 Elo 和资金，不占每日排位次数，计入 #战绩 的“对真实战队”胜负。'
            if result.get('summary'):return result['summary']+'\n'+note+'\n#比赛网页 查看完整数据。'
            if s['status']=='cancelled':return f"比赛 #{s['id']} 已取消：{s.get('reason','')}"
            nxt='禁图结束立即出结果。' if quick else '禁图后 #选边 CT|T，每回合 #战术 指挥或 #托管 开。'
            return (f"已创建 BO3 #{s['id']}（{'快速模式' if quick else '3D 模式'}）：{s['names'][0]} vs {s['names'][1]}【真实战队】，{'对手自动禁图，禁完直接出结果。' if quick else '对手由智能托管指挥。'}\n{lineup}\n"
                    f"请 #禁图 地图名（30 秒超时自动执行，#托管 开 由系统代禁）；{nxt}\n{note}\n#比赛网页 观看。")
        if cmd=='模拟战队':
            catalog=club_catalog(self.league.by_id)
            short=sum(not c['available'] for c in catalog)
            return '可选战队（卡池满五人，多出的坐替补）：\n'+'、'.join(c['name'] for c in catalog if c['available'])+(f'\n另有 {short} 支战队卡池不足五人，暂不可用。' if short else '')+'\n#战队模拟 Vitality vs Spirit（3D）；也可在 #比赛网页 选择战队和地图。'
        if cmd in ('战队模拟','战队模拟赛'):
            names=re.split(r'\s+(?:vs\.?|对阵)\s+|\s*[|｜]\s*',' '.join(args),maxsplit=1,flags=re.I)
            if len(names)!=2:raise ValueError('用法：#战队模拟 Vitality vs Spirit，或 #战队模拟 天禄 vs LVG。')
            nonce='qq:'+digest(event_id) if event_id else secrets.token_hex(16)
            result=self.action(gid,uid,{'action':'create','mode':'exhibition','clubs':names,'quick':quick},nonce)
            if result.get('summary'):return result['summary']+'\n战队模拟不计资金和排位。#比赛网页 查看完整数据。'
            return f"已创建战队模拟 BO3 #{result['id']}（3D 模式），双方由智能托管指挥，不消耗库存、不计资金和排位。#比赛网页 观看回放。"
        if cmd=='网页登录':
            if len(args)!=1:raise ValueError('请发送网页显示的 #网页登录 配对码。')
            return self.approve(gid,uid,args[0])
        if cmd=='比赛网页':return self.league.command_group(gid,uid,'联赛网页')+'\n打开「BO3 对战」。'
        with self.league.connect() as db:
            row=db.execute('SELECT mid FROM cs_match_locks WHERE gid=? AND uid=?',(gid,uid)).fetchone()
            active=row[0] if row else None
            if cmd=='排行榜':
                rows=db.execute('''SELECT uid,elo,wins,losses,gid<>? FROM cs_ratings WHERE gid IN (?,?)
                    ORDER BY elo DESC LIMIT 10''',(gid,gid,academy.PREFIX+gid)).fetchall()
                label=lambda u,y:academy.display_name(db,gid,u,main_name=self._name_or_uid(db,gid,u)) if y else f'QQ {u}'
                return '本群排位榜\n'+'\n'.join(f'{i+1}. {label(u,y)} · Elo {e} · {w}胜{l}负' for i,(u,e,w,l,y) in enumerate(rows)) if rows else '暂无排位战绩。发送 #挑战 @群友 开始。'
            if cmd in ('比赛','战绩'):
                rows=db.execute(f'SELECT state FROM cs_matches WHERE gid=? AND {LISTED} ORDER BY id DESC LIMIT 100',(gid,)).fetchall()
                states=[json.loads(r[0]) for r in rows];states=[s for s in states if uid in s['uids']][:5]
                head=[self.record(db,gid,uid)] if cmd=='战绩' else []
                if not states:return '\n'.join(head+['暂无比赛。#训练赛 开始体验，#对局帮助 查看规则。'])
                return '\n'.join(head+[f"#{s['id']} [{engine_label(s)}] {s['names'][0]} {s['series'][0]}:{s['series'][1]} {s['names'][1]}{'【真实战队】' if s.get('mode')=='world' else ''} · "+STATUS_ZH.get(s['status'],s['status']) for s in states])+'\n#比赛网页 查看详情。'
        payload={'id':active};picked=None
        if cmd in ('训练赛','挑战','友谊赛','青训友谊赛'):
            if cmd!='训练赛' and not target:
                target=next((x for x in args if x.isdigit()),None)
            payload={'action':'create','mode':{'训练赛':'training','挑战':'ranked','友谊赛':'friendly','青训友谊赛':'academy_friendly'}[cmd],'target':target,'quick':quick,'auto_veto':auto_veto}
            if cmd in ('友谊赛','挑战'):payload.update(own_academy='我方青训' in args,target_academy='对方青训' in args)
        elif cmd in ('接受挑战','拒绝挑战','取消挑战'):
            payload.update(action={'接受挑战':'accept','拒绝挑战':'decline','取消挑战':'cancel'}[cmd])
            if args and args[0].lstrip('#').isdigit():payload['id']=int(args[0].lstrip('#'))
            if cmd=='接受挑战' and auto_veto:payload['auto_veto']=True
        elif cmd in ('禁图','选图'):
            if len(args)!=1:raise ValueError('用法：#禁图 Mirage 或 #选图 Dust2。')
            with self.league.connect() as db:
                s=self._load(db,gid,active)
                if s['status']!='veto' or self._veto_kind(s)!=('pick' if cmd=='选图' else 'ban'):raise ValueError('当前禁选阶段不匹配，请在网页查看。')
            chosen=next((m for m in engine.MAP_NAMES if m.lower()==args[0].lower()),args[0]);payload.update(action='veto',map=chosen)
        elif cmd=='选边':payload.update(action='side',side=args[0].upper() if args else '')
        elif cmd=='战术' and args in (['自动'],['手动']):payload.update(action='auto',enabled=args==['自动'])
        elif cmd=='战术' and args and args[0] in ('列表','清单','list'):return self._tactic_list(gid,uid,active,args[1:])
        elif cmd=='战术' and args and args[0] in TACTIC_ZH:
            payload.update(action='command',command={'tactic':TACTIC_ZH[args[0]],'site':args[1].upper() if len(args)>1 else 'auto'})
        elif cmd=='战术':
            if not args:raise ValueError(TACTIC_USAGE)
            row,ctx=self._tactic_pick(gid,uid,active,' '.join(args))
            payload.update(action='command',command={'tactic_id':row['id']})
            picked=(row,ctx)
        elif cmd=='经济':
            mapping={'自动':'auto','全装':'full','纯E':'eco','强起':'force','半起':'half','反经济':'anti'}
            if len(args)!=1 or args[0] not in mapping:raise ValueError('用法：#经济 自动|全装|纯E|强起|半起|反经济')
            payload.update(action='command',command={'budget':mapping[args[0]]})
        elif cmd=='道具':
            mapping={'均衡':'balanced','爆弹':'execute','回防':'retake','伤害':'damage'}
            if len(args)!=1 or args[0] not in mapping:raise ValueError('用法：#道具 均衡|爆弹|回防|伤害')
            payload.update(action='command',command={'loadout':mapping[args[0]]})
        elif cmd=='托管':
            if args not in (['开'],['关']):raise ValueError('用法：#托管 开 或 #托管 关。')
            payload.update(action='auto',enabled=args[0]=='开')
        elif cmd in ('准备','暂停'):payload['action']='ready' if cmd=='准备' else 'pause'
        elif cmd=='认输':payload.update(action='forfeit',confirm=args==['确认'])
        else:raise ValueError('用 #对局帮助 查看命令。')
        nonce='qq:'+digest(event_id) if event_id else secrets.token_hex(16)
        result=self.action(gid,uid,payload,nonce)
        if picked:return self._tactic_reply(result,*picked)
        if result.get('summary'):return result['summary']+('\n训练赛不结算资金和积分。' if cmd=='训练赛' else '')+'\n#比赛网页 查看完整数据。'
        if cmd in ('挑战','友谊赛','青训友谊赛'):
            if result.get('auto_accepted'):return f"对方已自动应战，BO3 比赛 #{result['id']} 已开始。#比赛网页 查看对局。"
            if quick:return f"已创建快速模式 BO3 #{result['id']}，对方发送 #接受挑战 {result['id']}（加“自动”由系统代为禁图），5分钟内有效。禁图结束立即结算。"
            return f"已创建 BO3 {'青训友谊赛' if cmd=='青训友谊赛' else '比赛'} #{result['id']}（3D 模式），对方发送 #接受挑战 {result['id']}，5分钟内有效。\n#比赛网页 查看禁选与对局。"
        if cmd=='训练赛' and quick:return f"已创建快速模式训练赛 #{result['id']}。请 #禁图 地图名（30秒超时自动执行），或 #托管 开 由系统代为禁图；禁图结束立即出结果。"
        if result.get('quick') and result.get('status')=='veto':return result['message']+'。快速模式：禁图结束后立即结算。'
        if cmd=='托管' or cmd=='战术' and args in (['自动'],['手动']):return result['message']+('。已开启自动指挥：每回合安排战术、方向、经济和道具；手动提交优先本回合。' if payload['enabled'] else '。已关闭托管，当前指令保留，可手动调整。')+' #比赛网页 查看详情。'
        return result['message']+'。#比赛网页 查看详情。'
