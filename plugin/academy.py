"""One academy roster per group manager. The copy, its origin and training stay together."""
import json
import math
import time
from datetime import datetime

from . import card_versions, coaches, economy, player_training, teams

PREFIX = 'academy:'
COACH_TIERS = ('A', 'B', 'C')
STARTER_TIERS = ('S', 'A', 'B', 'C')
RECREATE_DELAY = 24 * 60 * 60
LINEUP_RULES = {'tiers': STARTER_TIERS, 'max_s': 1, 'max_a': 2,
                'quota_label': '最多 1 名 S 或 2 名 A，S 与 A 不可同时首发'}
# 2026-11-27 (user): an academy team may switch to unlimited mode: no S/A quota (still S/A/B/C only, no legends); it
# then plays no academy cup and no academy friendly, only friendlies against main teams; 24 h between switches.
UNLIMITED_RULES = {'tiers': STARTER_TIERS, 'max_s': 5, 'max_a': 5, 'unlimited': True,
                   'quota_label': '无限制模式：S、A 数量不限（不参加青训杯和青训友谊赛，可与群友主队打友谊赛和排位赛）'}
UNLIMITED_COOLDOWN = 24 * 60 * 60
UNLIMITED_SCHEMA = '''CREATE TABLE IF NOT EXISTS academy_unlimited(
    gid TEXT NOT NULL, uid TEXT NOT NULL, enabled INTEGER NOT NULL, changed REAL NOT NULL, PRIMARY KEY(gid,uid))'''
SCHEMA = """
CREATE TABLE IF NOT EXISTS academy_clubs(
    gid TEXT NOT NULL, uid TEXT NOT NULL, created REAL NOT NULL, PRIMARY KEY(gid,uid));
CREATE TABLE IF NOT EXISTS academy_rebuilds(
    gid TEXT NOT NULL, uid TEXT NOT NULL, available_at REAL NOT NULL, PRIMARY KEY(gid,uid));
CREATE TABLE IF NOT EXISTS academy_salary_cards(
    gid TEXT NOT NULL, uid TEXT NOT NULL, day TEXT NOT NULL, copy_id INTEGER NOT NULL,
    PRIMARY KEY(gid,uid,day,copy_id));
CREATE TABLE IF NOT EXISTS academy_coach_loans(
    gid TEXT NOT NULL, uid TEXT NOT NULL, cid TEXT NOT NULL, PRIMARY KEY(gid,uid));
CREATE TABLE IF NOT EXISTS academy_disband_notices(
    id INTEGER PRIMARY KEY, gid TEXT NOT NULL, message TEXT NOT NULL, retry_at REAL NOT NULL DEFAULT 0);
"""


def parent(gid):
    return gid.removeprefix(PREFIX)


def default_name(db, gid, uid):
    return teams.display_name(db, gid, uid) + '青训队'


def display_name(db, gid, uid, *, main_name=None):
    return teams.name(db, PREFIX + gid, uid) or (main_name + '青训队' if main_name else default_name(db, gid, uid))


def salary_ref(gid, day, pid):
    return f'{day}:青训:{pid}' if gid.startswith(PREFIX) else f'{day}:{pid}'


def event_copies(db, gid, uid):
    locked = set()
    for roster, reserve in db.execute("""SELECT json_extract(team.value,'$.roster'),
        json_extract(team.value,'$.reserve.training_copy')
        FROM cs_tourneys t CROSS JOIN json_each(t.state,'$.teams') team
        WHERE t.gid=? AND t.status='running' AND json_extract(team.value,'$.uid')=?""", (gid, uid)):
        locked.update(player.get('training_copy') for player in json.loads(roster or '[]'))
        locked.add(reserve)
    locked.discard(None)
    return locked


def event_locked(db, gid, uid, cid):
    return cid in event_copies(db, gid, uid)


def _unlimited_row(db, gid, uid):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='academy_unlimited'").fetchone():
        return None
    return db.execute('SELECT enabled,changed FROM academy_unlimited WHERE gid=? AND uid=?', (parent(gid), uid)).fetchone()


def is_unlimited(db, gid, uid):
    """gid: the group or its academy scope."""
    row = _unlimited_row(db, gid, uid)
    return bool(row and row[0])


def unlimited_next_change(db, gid, uid):
    row = _unlimited_row(db, gid, uid)
    return row[1] + UNLIMITED_COOLDOWN if row else None


def set_unlimited(store, db, gid, uid, enabled, now):
    if type(enabled) is not bool:
        raise ValueError('请选择开启或关闭无限制模式。')
    if is_unlimited(db, gid, uid) == enabled:
        return '青训队已是' + ('无限制模式' if enabled else '普通模式') + '。'
    ready_at = unlimited_next_change(db, gid, uid)
    if ready_at and now < ready_at:
        ready = datetime.fromtimestamp(math.ceil(ready_at), player_training.BEIJING)
        raise ValueError(f'切换后 24 小时内不能再切换，可于北京时间 {ready:%m月%d日 %H:%M} 后再改。')
    scope = PREFIX + gid
    if db.execute('SELECT 1 FROM cs_match_locks WHERE gid=? AND uid=?', (scope, uid)).fetchone():
        raise ValueError('青训队有进行中的比赛或待处理邀请，结束后再切换。')
    if enabled and event_copies(db, scope, uid):
        raise ValueError('青训杯进行中，结束后再切换到无限制模式。')
    if not enabled:
        pids = [pid for pid, in db.execute('SELECT pid FROM league_lineup WHERE gid=? AND uid=?', (scope, uid))]
        error = lineup_error(store, pids)
        if error:
            raise ValueError('切回普通模式前请先把青训首发调整到限制内：' + error)
    db.execute(UNLIMITED_SCHEMA)
    db.execute('''INSERT INTO academy_unlimited VALUES(?,?,?,?) ON CONFLICT(gid,uid)
                  DO UPDATE SET enabled=excluded.enabled,changed=excluded.changed''', (gid, uid, int(enabled), now))
    return ('青训队已切换为无限制模式：首发 S、A 数量不限；不参加青训杯和青训友谊赛，可以和群友主队打友谊赛。' if enabled
            else '青训队已切回普通模式：恢复首发限制，可参加青训杯和青训友谊赛。') + '24 小时内不能再切换。'


def lineup_error(store, pids, unlimited=False):
    tiers = [store.tier(pid) for pid in pids]
    if any(tier not in STARTER_TIERS for tier in tiers):
        return '青训首发仅限 S、A、B、C 级选手。'
    if unlimited:
        return ''
    s_count, a_count = tiers.count('S'), tiers.count('A')
    if s_count > LINEUP_RULES['max_s'] or a_count > LINEUP_RULES['max_a'] or (s_count and a_count):
        return LINEUP_RULES['quota_label'] + '。'
    return ''


def friendly_lineup_error(store, lineup, unlimited=False):
    if (set(lineup) != set(player_training.ROLES) or any(pid not in store.by_id for pid in lineup.values())
            or len({store.person(pid) for pid in lineup.values()}) != 5):
        return '请先配齐五个位置的青训首发。'
    return lineup_error(store, lineup.values(), unlimited)


def coach_state(db, gid, uid):
    scope = PREFIX + gid
    current = coaches.picked(db, scope, uid)
    cards = {}
    for owner in (scope, gid):
        fielded = coaches.picked(db, owner, uid)
        listed = economy.listed_inventory(db, owner, uid)
        for cid, qty in coaches.owned(db, owner, uid):
            coach = coaches.BY_ID[cid]
            if coach['tier'] not in COACH_TIERS:
                continue
            if cid != current and qty <= int(cid == fielded) + listed.get(cid, 0):
                continue
            cards[cid] = dict(cid=cid, name=coach['name'], tier=coach['tier'], penalty=coaches.penalty_of(cid))
    return dict(picked=current, penalty=coaches.penalty_of(current),
                cards=sorted(cards.values(), key=lambda c: (COACH_TIERS.index(c['tier']), c['name'].casefold())))


def set_coach(store, db, gid, uid, cid, now):
    scope = PREFIX + gid
    if cid is not None and (not isinstance(cid, str) or coaches.BY_ID.get(cid, {}).get('tier') not in COACH_TIERS):
        raise ValueError('青训教练只可选择 A、B、C 级。')
    if coaches.picked(db, scope, uid) == cid:
        return
    store._match_free(db, scope, uid)
    loan = db.execute('SELECT cid FROM academy_coach_loans WHERE gid=? AND uid=?', (gid, uid)).fetchone()
    if loan:
        coaches.take(db, scope, uid, loan[0], 1)
        coaches.give(db, gid, uid, loan[0])
        db.execute('DELETE FROM academy_coach_loans WHERE gid=? AND uid=?', (gid, uid))
    if cid is not None and coaches.spare(db, scope, uid, cid) < 1:
        if coaches.spare(db, gid, uid, cid) < 1:
            raise ValueError('没有可用的教练卡。主队上阵或已挂牌的卡须先腾出。')
        coaches.take(db, gid, uid, cid, 1)
        coaches.give(db, scope, uid, cid)
        db.execute('INSERT INTO academy_coach_loans VALUES(?,?,?)', (gid, uid, cid))
    coaches.pick(db, scope, uid, cid, now)


def transfer(store, db, gid, uid, cid, promote):
    if type(cid) is not int or not 0 < cid < 2**63:
        raise ValueError('请选择要调动的具体卡牌。')
    academy = PREFIX + gid
    source, target = (academy, gid) if promote else (gid, academy)
    row = db.execute('SELECT pid FROM player_copies WHERE id=? AND gid=? AND uid=?', (cid,source,uid)).fetchone()
    if not row or row[0] not in store.by_id:
        raise ValueError('这张选手卡已不在来源仓库，请刷新。')
    pid = row[0]
    card_versions.available(db,source,uid,pid,cid)
    if event_locked(db,source,uid,cid):
        raise ValueError('该卡正在参加赛事，结算后可调动。')
    _move_player_copy(db, source, target, uid, pid, cid)


def _move_player_copy(db, source, target, uid, pid, cid):
    prior = card_versions.selected(db,target,uid,pid)
    if prior:
        card_versions.choose(db,target,uid,pid,prior)
    db.execute('UPDATE player_copies SET gid=?,preferred=? WHERE id=?',(target,int(not prior),cid))
    # Move the identity before changing quantities so the inventory triggers keep this copy intact.
    if not db.execute('DELETE FROM league_inventory WHERE gid=? AND uid=? AND pid=? AND qty=1',
                      (source,uid,pid)).rowcount:
        if not db.execute('UPDATE league_inventory SET qty=qty-1 WHERE gid=? AND uid=? AND pid=? AND qty>1',
                          (source,uid,pid)).rowcount:
            raise ValueError('来源仓库数量已变动，请刷新。')
    db.execute('INSERT INTO league_inventory VALUES(?,?,?,1) ON CONFLICT(gid,uid,pid) DO UPDATE SET qty=qty+1',
               (target,uid,pid))


def set_lineup(store, db, scope, uid, picks, now):
    if not isinstance(picks,dict) or not set(picks).issubset(economy.POSITIONS):
        raise ValueError('青训阵容位置无效。')
    store._match_free(db,scope,uid)
    people = set()
    roster = []
    for role, cid in picks.items():
        if type(cid) is not int or not 0 < cid < 2**63:
            raise ValueError('选手版本无效。')
        row = db.execute('SELECT pid FROM player_copies WHERE gid=? AND uid=? AND id=?',(scope,uid,cid)).fetchone()
        if not row or row[0] not in store.by_id:
            raise ValueError('选手版本不在青训仓库。')
        pid = row[0]
        person = store.person(pid)
        if person in people:
            raise ValueError('同一名选手只能占一个位置。')
        people.add(person)
        roster.append((role, pid, cid))
    error = lineup_error(store, (pid for _, pid, _ in roster), is_unlimited(db, scope, uid))
    if error:
        raise ValueError(error)
    old = dict(db.execute('SELECT pid,placed FROM league_lineup WHERE gid=? AND uid=?',(scope,uid)))
    db.execute('DELETE FROM league_lineup WHERE gid=? AND uid=?',(scope,uid))
    for role, pid, cid in roster:
        card_versions.choose(db,scope,uid,pid,cid)
        db.execute('INSERT INTO league_lineup VALUES(?,?,?,?,?)',(scope,uid,role,pid,old.get(pid,now)))
    return store._sync_contracts(db,scope,uid,now)


def _rebuild_deadline(db, gid, uid, now):
    row = db.execute('SELECT available_at FROM academy_rebuilds WHERE gid=? AND uid=? AND available_at>?',
                     (gid, uid, now)).fetchone()
    return row[0] if row else None


def state(store, gid, uid):
    from . import tournaments
    scope = PREFIX + gid
    with store.connect() as db:
        db.execute('BEGIN')
        club = db.execute('SELECT created FROM academy_clubs WHERE gid=? AND uid=?',(gid,uid)).fetchone()
        if not club:
            now = time.time()
            return {'created': False, 'lineup_rules': LINEUP_RULES, 'server_time': now,
                    'recreate_at': _rebuild_deadline(db, gid, uid, now)}
        rating_plans = {}
        def cards(versions):
            result = []
            for pid, copies in versions.items():
                if pid not in store.by_id:
                    continue
                if pid not in rating_plans:
                    rating_plans[pid] = player_training.plan(store, pid)
                for c in copies:
                    result.append(dict(id=c['id'],pid=pid,name=store.by_id[pid]['name'],tier=store.tier(pid),
                                       role=store.position(pid),fielded=c['fielded'],bench=bool(c.get('bench')),listed=bool(c['listing']),
                                       roles=c['roles'], points=sum(c['roles'].values())+sum(c['pending'].values()),
                                       training=player_training.version_label(store,pid,c)))
            return sorted(result,key=lambda c:(c['name'].casefold(),c['id']))
        versions = card_versions.cards(db,scope,uid).get(uid,{})
        youth = cards(versions)
        salvage = store.duplicate_decompose_preview(store.duplicate_decompose_plan(db,scope,uid,versions))
        active = {c['pid']:c['id'] for c in youth if c['fielded']}
        lineup = dict(db.execute('SELECT role,pid FROM league_lineup WHERE gid=? AND uid=?',(scope,uid)))
        training = player_training.lineup_progress(store,db,scope,uid,lineup)
        events = []
        for tid,start,status,place,prize,round_name in db.execute("""
            SELECT t.id,t.start,t.status,r.place,r.prize,json_extract(t.state,'$.rounds[#-1].label')
            FROM cs_tourneys t LEFT JOIN cs_tourney_results r ON r.tid=t.id AND r.uid=?
            WHERE t.gid=? AND t.kind='academy' AND t.status IN ('running','finished')
            ORDER BY t.start DESC LIMIT 6""",(uid,scope)):
            events.append(dict(id=tid,start=start,status=status,place=place,prize=prize,round=round_name))
        matches = [json.loads(row[0]) for row in db.execute("""SELECT summary FROM cs_matches
            WHERE gid=? AND json_extract(summary,'$.mode')='training'
              AND json_extract(summary,'$.uids[0]')=? ORDER BY id DESC LIMIT 5""",(scope,uid))]
        lock = db.execute('SELECT mid FROM cs_match_locks WHERE gid=? AND uid=?',(scope,uid)).fetchone()
        return dict(created=True,active_match=lock[0] if lock else None,created_at=club[0],name=teams.name(db,scope,uid),default_name=default_name(db,gid,uid),
                    main=cards(card_versions.cards(db,gid,uid).get(uid,{})),youth=youth,rating_plans=rating_plans,
                    reset_fees=player_training.RESET_FEES,
                    lineup={r:active[p] for r,p in lineup.items()},
                    lineup_rules=UNLIMITED_RULES if is_unlimited(db,gid,uid) else LINEUP_RULES,
                    lineup_error=lineup_error(store,lineup.values(),is_unlimited(db,gid,uid)),
                    unlimited=is_unlimited(db,gid,uid),unlimited_next_change=unlimited_next_change(db,gid,uid),
                    coach=coach_state(db,gid,uid),training=training,roles=economy.POSITION_ZH,salaries=economy.SALARY,
                    next=tournaments.next_start('academy',time.time()),events=events,prize_bands=tournaments.ACADEMY_PRIZES,
                    practice=[{k:m.get(k) for k in ('id','status','series','winner')} for m in matches], **salvage)


def fixtures(store, gid, raw_id):
    if not raw_id.isascii() or not raw_id.isdigit() or len(raw_id)>18:
        raise ValueError('青训赛事编号无效。')
    with store.connect() as db:
        row = db.execute("""SELECT state FROM cs_tourneys WHERE gid=? AND id=? AND kind='academy'
            AND status IN ('running','finished')""",(PREFIX+gid,int(raw_id))).fetchone()
    if not row:
        raise ValueError('本群没有这届青训杯。')
    event = json.loads(row[0])
    teams = event['teams']
    return {'rounds':[{'label':r['label'],'matches':[
        {'home':teams[m['a']]['name'],'away':teams[m['b']]['name'],'score':m['score']}
        for m in r['matches']]} for r in event['rounds']]}


def _disband(store, db, gid, uid, now):
    scope = PREFIX + gid
    store._match_free(db, scope, uid)
    if db.execute("""SELECT 1 FROM cs_tourneys t CROSS JOIN json_each(t.state,'$.teams') team
        WHERE t.gid=? AND t.kind='academy' AND t.status='running' AND json_extract(team.value,'$.uid')=? LIMIT 1""",
        (scope, uid)).fetchone():
        raise ValueError('青训杯正在进行，请在本届赛事结束后解散青训队。')

    db.execute('DELETE FROM league_lineup WHERE gid=? AND uid=?', (scope, uid))
    db.execute('DELETE FROM league_reserves WHERE gid=? AND uid=?', (scope, uid))
    store._sync_contracts(db, scope, uid, now, charge=False)
    copies = db.execute('SELECT id,pid FROM player_copies WHERE gid=? AND uid=? ORDER BY preferred DESC,id', (scope, uid)).fetchall()
    for cid, pid in copies:
        card_versions.available(db, scope, uid, pid, cid)
        _move_player_copy(db, scope, gid, uid, pid, cid)

    coaches.pick(db, scope, uid, None, now)
    for cid, qty in db.execute('SELECT cid,qty FROM league_coach_inv WHERE gid=? AND uid=?', (scope, uid)).fetchall():
        coaches.take(db, scope, uid, cid, qty)
        coaches.give(db, gid, uid, cid, qty)
    db.execute('DELETE FROM academy_coach_loans WHERE gid=? AND uid=?', (gid, uid))
    db.execute('DELETE FROM academy_clubs WHERE gid=? AND uid=?', (gid, uid))
    db.execute('INSERT OR REPLACE INTO academy_rebuilds(gid,uid,available_at) VALUES(?,?,?)',
               (gid, uid, now + RECREATE_DELAY))

    name = teams.display_name(db, gid, uid)
    club = name if name.endswith('俱乐部') else name + '俱乐部'
    custom = teams.name(db, scope, uid)
    label = f'「{custom}」' if custom else name
    db.execute('DELETE FROM league_teams WHERE gid=? AND uid=?', (scope, uid))
    text = f'{club}官宣解散旗下{label}青训队伍。'
    db.execute('INSERT INTO academy_disband_notices(gid,message) VALUES(?,?)', (gid, text))


def pending_disband_notices(store):
    with store.connect() as db:
        return db.execute('SELECT id,gid,message FROM academy_disband_notices WHERE retry_at<=? ORDER BY id LIMIT 20',
                          (time.time(),)).fetchall()


def finish_disband_notice(store, notice_id, sent):
    with store.connect() as db:
        if sent:
            db.execute('DELETE FROM academy_disband_notices WHERE id=?', (notice_id,))
        else:
            db.execute('UPDATE academy_disband_notices SET retry_at=? WHERE id=?', (time.time() + 60, notice_id))


def act(store, matches, gid, uid, data):
    if not isinstance(data,dict):
        raise ValueError('青训操作无效。')
    op = data.get('action')
    scope = PREFIX + gid
    message = None
    with store.connect() as db:
        db.execute('BEGIN IMMEDIATE')
        now = time.time()
        club = db.execute('SELECT created FROM academy_clubs WHERE gid=? AND uid=?',(gid,uid)).fetchone()
        if op == 'create':
            if not club:
                deadline = _rebuild_deadline(db, gid, uid, now)
                if deadline is not None:
                    ready = datetime.fromtimestamp(math.ceil(deadline), player_training.BEIJING)
                    raise ValueError(f'解散后需等待 24 小时，可于北京时间 {ready:%m月%d日 %H:%M:%S} 重新创建青训队。')
                db.execute('INSERT INTO academy_clubs VALUES(?,?,?)', (gid, uid, now))
                db.execute('DELETE FROM academy_rebuilds WHERE gid=? AND uid=?', (gid, uid))
        elif op == 'disband':
            if club:
                if data.get('created_at') != club[0]:
                    raise ValueError('青训队已变更，请刷新后重新确认。')
                _disband(store, db, gid, uid, now)
        elif not club:
            raise ValueError('请先创建青训队。')
        elif op == 'rename' and 'name' in data:
            if data.get('created_at') != club[0]:
                raise ValueError('青训队已变更，请刷新后重试。')
            teams.save(db, scope, uid, {'name': data['name']})
        elif op in ('promote','demote'):
            transfer(store,db,gid,uid,data.get('copy'),op=='promote')
        elif op == 'decompose':
            if data.get('created_at') != club[0] or not isinstance(data.get('spare_key'),str):
                raise ValueError('青训仓库已变动，请刷新后重新确认。')
            message = store.decompose_duplicates(db,scope,uid,now,expected=data['spare_key'])
        elif op == 'lineup':
            set_lineup(store,db,scope,uid,data.get('picks'),now)
        elif op == 'coach' and 'cid' in data:
            set_coach(store,db,gid,uid,data['cid'],now)
        elif op == 'practice':
            pids = [pid for pid, in db.execute('SELECT pid FROM league_lineup WHERE gid=? AND uid=?',(scope,uid))]
            if not pids:
                raise ValueError('请先安排至少一名青训首发。')
            error = lineup_error(store,pids,is_unlimited(db,gid,uid))
            if error:
                raise ValueError(error)
            matches._new(db,scope,uid,'training','',now,{'auto':True})
        elif op == 'unlimited':
            message = set_unlimited(store,db,gid,uid,data.get('enabled'),now)
        else:
            raise ValueError('青训操作无效。')
    result = state(store,gid,uid)
    if message:
        result['message'] = message
    return result
