"""Group tournament circuit modelled on the iamgri mod 4.1.1 calendar (BepInEx/emskin/calendar):
T4 cups -> T2 closed qualifiers -> T1 events -> Majors, prize shares per placement.  Every series is simulated in 3D
(emsim, both sides 托管, 3D auto veto) stored as a finished cs_matches row of mode 'tourney' with its round replays
(tourney3d.py); human entrants play the dream team snapshot taken at check-in, empty seats are filled with real
iamgri teams (world_teams.py) from the event's ranking band.  Only human entrants receive prize money.

Pacing: a round's series are simulated in the background (worker processes, no database transaction held) as soon
as its pairings are known - the first round at the start time - and the round is published (results, bracket,
prizes, announcement) in one short transaction once it is due (ROUND_GAP after the previous publication) AND all of
its series are computed.  A restart only loses in-flight computations, which are redone from the same seeds.

Schedule (Asia/Shanghai):
  daily / challenger / elite  every day 20:40 / 21:00 / 21:20, four-team GSL groups and single-elimination playoffs
  qualifier  周赛预选赛    Wed + Fri 20:30       single elimination to two seats, only when the group's
                                                full lineups exceed the weekly's 32 seats (24 direct invites)
  weekly     周赛         Sat 20:30             16 teams, 4 GSL groups -> 8 SE (<= 16 full lineups), else
                                                32 teams, 8 GSL groups -> 16 SE                         T1
  major      群 Major     Sun 20:30 (even ISO week) 16 teams, Swiss 3W/3L -> 8 SE     MAJOR
"""
import json
import logging
import random
import re
import secrets
import time
import unicodedata
from bisect import bisect_left, bisect_right
from datetime import datetime, timedelta, date

from . import academy, reserves
from . import economy as eco
from . import tourney3d, tourney_vrs, world_teams, inbox
from . import team_style
from . import daily_fixtures
from . import teams as team_profiles
from . import emsim_adapter as engine

TZ = eco.TZ
ROUND_GAP = 300          # seconds between round publications (the first one ROUND_GAP after the start)
PRUNE_EVERY = 3600       # retention pass of tournament series (tourney3d.prune)
log = logging.getLogger('astrbot')
MAX_ROUNDS = 12
MIN_BROADCAST_TEAMS = 8

# Shares per finishing position (index 0 = 1st).  From the mod's tables: T4 de8, IEM gsl8 (16 teams), Major
# (16 teams, normalized).  A tied range (e.g. 5-8) receives the average share of its positions.
_MAJOR = [0.4, 0.136, 0.064, 0.064, 0.036, 0.036, 0.036, 0.036] + [0.016] * 8
# 每日杯 payouts per place (2026-11-17 flatter split; 2026-11-19 places 17-32 of a 32-team cup get a share;
# 2026-11-20 user: all event prizes doubled). A cup pays its first `size` places.
_DAILY = [1_300_000, 700_000, 280_000, 280_000] + [200_000] * 4 + [140_000] * 8 + [60_000] * 16 + [30_000] * 32
_OLD_ACADEMY_PRIZES = ((1, 1, 100_000), (2, 2, 60_000), (3, 4, 50_000), (5, 8, 30_000), (9, 64, 20_000))
ACADEMY_PRIZES = ((1, 1, 200_000), (2, 2, 120_000), (3, 4, 90_000), (5, 8, 60_000), (9, 64, 40_000))
_FIXED_PRIZES = {'daily': _DAILY, 'academy': [amount for lo, hi, amount in ACADEMY_PRIZES for _ in range(lo, hi + 1)]}
ACADEMY_SIZES = (8, 16, 32, 64)
DAILY_SWISS_ROUNDS = 3  # historical fixed-round daily cups
DAILY_FORMAT = 'daily_swiss_3w'
DAILY_CAP = 64
SHARED_PRIZE_PERCENT = {'daily': 40, 'weekly': 50}
# Per checked-in human team, followed by the percentage shared equally on completion.
DIVISION_CUPS = {'daily': 'open', 'challenger': 'middle', 'elite': 'high'}
CIRCUIT_REWARDS = {'daily': (200_000, 60), 'challenger': (360_000, 60), 'elite': (360_000, 60), 'qualifier': (300_000, 60),
                   'weekly': (1_200_000, 65), 'major': (2_400_000, 65)}
# 周赛 / 预选赛 (2026-11-19, PLAN_EVENTS step 2): the weekly has 16 or 32 teams by the group's full lineups; over 32 the
# first qualifier of the week invites 32 - WEEKLY_QUAL_SEATS players, the two qualifiers give the other seats.
WEEKLY_SIZES = (16, 32)
QUAL_SIZES = (8, 16, 32)
WEEKLY_QUAL_SEATS = 8
WEEKLY_17_32 = 200_000      # per place 17-32 of a 32-team weekly (places 1-16 keep their shares of 3000 万)
KINDS = {
    'daily': dict(name='公开杯', tier='T4', size=4, fmt='gsl', prize=sum(_DAILY), weight=1,
                  ai=(70, 999), hour=(20, 40), open_hours=24,
                  shares=[x / sum(_DAILY) for x in _DAILY]),
    'challenger': dict(name='挑战赛', tier='T3', size=4, fmt='gsl', prize=sum(_DAILY)//4, weight=2,
                       ai=(30, 130), hour=(21, 0), open_hours=24, shares=[]),
    'elite': dict(name='精英杯', tier='T2', size=4, fmt='gsl', prize=0, weight=2,
                  ai=(1, 40), hour=(21, 20), open_hours=24, shares=[]),
    'academy': dict(name='青训杯', tier='青训', size=64, fmt='se', humans=64, prize=sum(_FIXED_PRIZES['academy']), weight=1,
                   ai=(30, 99), hour=(18, 30), open_hours=24, shares=[]),
    'qualifier': dict(name='周赛预选赛', tier='T2', size=32, fmt='qual', humans=32, prize=0, weight=1,   # size: maximum
                      ai=(30, 99), hour=(20, 30), open_hours=24, weekdays=(2, 4), slots=2, shares=[]),
    # 周赛 humans 8 -> 16 -> 32 (2026-11-19, PLAN_EVENTS): every full lineup up to 32 plays, real teams fill the rest
    'weekly': dict(name='周赛', tier='T1', size=32, fmt='gsl', humans=32, prize=30_000_000, weight=5,   # size: maximum
                   ai=(1, 20), hour=(20, 30), open_hours=144, weekdays=(5,),
                   shares=[0.285, 0.15, 0.105, 0.105] + [0.05975] * 4 + [0.025] * 4 + [0.004] * 4),
    'major': dict(name='群 Major', tier='MAJOR', size=16, fmt='swiss', humans=8, prize=80_000_000, weight=10,
                  ai=(1, 12), hour=(20, 30), open_hours=72, weekdays=(6,), even_weeks=True,
                  shares=[x / sum(_MAJOR) for x in _MAJOR]),
}
KINDS['fixture'] = dict(name='同档对阵', tier='同档', size=0, fmt='pairs', prize=0, hour=(21, 30), open_hours=24)
ORDER = (*DIVISION_CUPS, 'qualifier', 'weekly', 'major')
MAIN_SCHEDULE = ORDER
AUTO_NOTE = '这项赛事由系统按满阵容和资格安排参赛。每日杯可在网页报名，也可发送 #报名 每日杯。'
ALIASES = {'每日杯': 'daily', '日赛': 'daily', '每日': 'daily', '杯赛': 'daily', '预选': 'qualifier', '预选赛': 'qualifier',
           '精英杯': 'elite', '直邀杯': 'elite',
           '公开杯': 'daily', '挑战赛': 'challenger',
           '周赛预选': 'qualifier', '周赛预选赛': 'qualifier', '周赛': 'weekly', 'major': 'major', 'Major': 'major',
           'MAJOR': 'major', '群major': 'major', '群Major': 'major', '大赛': 'major'}
PLACE_POINTS = [100, 70, 50, 50, 30, 30, 30, 30, 15, 15, 15, 15, 8, 8, 8, 8] + [4] * 16 + [2] * 32
STAGE_ZH = {'GROUP': '小组赛', 'ROUND_OF_64': '64 强', 'ROUND_OF_32': '32 强', 'ROUND_OF_16': '16 强', 'QUARTER_FINAL': '八强', 'SEMI_FINAL': '半决赛', 'GRAND_FINAL': '决赛'}
def best_of(stage):
    return 5 if stage == 'GRAND_FINAL' else 3
HELP = '''群分级巡回赛（北京时间）
每天 20:40 公开杯，新队和近期群 VRS 后半区参赛，真人前二获次日挑战赛资格。最近四次公开杯两冠升入挑战档，参加挑战赛后下周重新评档。
每天 21:00 挑战赛，挑战档与持本届门票的队伍参赛。周二、周四场各发两个周赛席位，重复资格顺延。
每天 21:20 精英杯，群 VRS 直邀档参赛。三个杯均限 64 支真人队，四队一组双败，两胜晋级单败淘汰，两负出局。分档每周评定，暂定分参与排名。
每天 18:30 青训杯独立举行。周三、五 20:30 周赛预选：先报名周赛，周赛实际报名超过 32 队才开，每场 2 个周赛席位。
周六 20:30 周赛：32 队以内全进。超额时优先兑现直邀与晋级席位，剩余顺补。前四获 Major 优先席位。隔周日 20:30 群 Major：16 队瑞士轮，三胜晋级八强、三负出局。
主队每晚一项。手动报名优先；开赛有空位时，按档位或门票从本群五人满阵主队中补位。预选只补已报名周赛且未获席位的队伍。#退赛 赛事名 可跳过本届，开赛前可重新报名。#赛事 查赛历与门票；#对阵 赛事编号 查对阵；#赛事积分 查群 VRS。
系列赛 BO3，冠军决赛 BO5。每支真人计入奖池：公开杯 20 万，挑战赛、精英杯各 36 万，预选 30 万，周赛 120 万，Major 240 万。周赛和 Major 均分 65%，其他主队杯赛均分 60%，余款按真人名次发放。
主队完赛次日起连续 7 天，主队首发日薪每天最高抵扣 40 万。再次完赛刷新期限，每天共用同一额度。群友满 8 支全程群播，更小的赛事只播冠军决赛。'''


class Note(str):
    """A group message with a picture (2026-11-18): the str itself is the full text (also the fallback when the
    picture cannot be drawn or sent); .card = tourney_card.render input; .short = the text sent with the picture."""
    card = None
    short = ''


def _note(text, short, card):
    n = Note(text)
    n.card = card
    n.short = short
    return n


def _card(gid, tid, st, status, next_at, now):
    """Frozen picture input: the state as published (later rounds never change it)."""
    hi = len(st['rounds']) - 1 if st.get('rounds') else None
    return {'gid': str(gid), 'tid': tid, 'st': json.loads(json.dumps(st)), 'status': status, 'next_at': next_at,
            'highlight': hi, 'now': now}


def event_size(kind, entrants):
    """Return the actual Swiss field size or pick a supported bracket size."""
    if kind in DIVISION_CUPS:
        return min(DAILY_CAP, max(4, (entrants + 3) // 4 * 4))
    sizes = {'academy': ACADEMY_SIZES, 'weekly': WEEKLY_SIZES, 'qualifier': (4,8,16,32,64)}.get(kind)
    if not sizes:
        return KINDS[kind]['size']
    return next((s for s in sizes if entrants <= s), sizes[-1])


def daily_playoff_size(size):
    return 16 if size >= 32 else 8 if size >= 16 else 4


def event_format(kind, st):
    # Completed daily cups predating the Swiss format have no format marker.
    return st.get('format') or ('se' if kind == 'daily' and st.get('phase') else KINDS[kind]['fmt'])


def _can_broadcast(teams):
    return sum(1 for team in teams if team.get('uid')) >= MIN_BROADCAST_TEAMS


# UTF-8 bytes misread as Latin-1 or Windows-1252. Only repair complete,
# strictly decodable multibyte sequences, leaving ordinary accented names alone.
_CONT = '[\u0080-\u00bf' + bytes(range(128, 160)).decode('cp1252', 'ignore') + ']'
_MISREAD = re.compile('[\u00c2-\u00df]' + _CONT + '|[\u00e0-\u00ef]' + _CONT + '{2}|[\u00f0-\u00f4]' + _CONT + '{3}')


def display_text(value, *, multiline=False):
    def restore(match):
        source = match.group()
        try:
            raw = bytes(ord(c) if ord(c) <= 255 else c.encode('cp1252')[0] for c in source)
            return raw.decode('utf-8')
        except UnicodeError:
            return source
    text = _MISREAD.sub(restore, str(value)).replace('\r\n', '\n').replace('\r', '\n')
    clean = []
    for c in text:
        if c in '\n\t\u2028\u2029':
            clean.append('\n' if multiline and c != '\t' else ' ')
        elif unicodedata.category(c) not in ('Cc', 'Cs') and c not in '\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069\ufeff':
            clean.append(c)
    return unicodedata.normalize('NFC', ''.join(clean))


def event_prize(kind, size):
    """Prize pool of an event of `size` teams (每日杯: the payouts of its first `size` places)."""
    if kind == 'weekly' and size > 16:
        return KINDS[kind]['prize'] + WEEKLY_17_32 * (size - 16)
    return sum(_FIXED_PRIZES[kind][:size]) if kind in _FIXED_PRIZES else KINDS[kind]['prize']


def place_reward(kind, lo, hi):
    """Placement prize and legacy points for events played before per-series scoring."""
    k = KINDS[kind]
    if kind in _FIXED_PRIZES:
        prize = sum(_FIXED_PRIZES[kind][lo - 1:hi]) // (hi - lo + 1) // 10000 * 10000
    elif kind == 'weekly' and lo > 16:   # 32-team weekly: group 3rd / 4th (17-24 / 25-32), a fixed amount
        prize = WEEKLY_17_32
    else:
        share = sum(k['shares'][p - 1] for p in range(lo, hi + 1) if p - 1 < len(k['shares'])) / (hi - lo + 1) if k['shares'] else 0
        prize = int(k['prize'] * share) // 10000 * 10000
    pts = int(sum(PLACE_POINTS[lo - 1:hi]) / (hi - lo + 1) * k['weight'])
    return prize, pts


def share_prizes(st, placement):
    """Distribute only the human prize budget. Store both amounts in the final event snapshot."""
    percent = st.get('shared_prize_percent', 0)
    if not percent or not placement:
        return
    contributions = {uid: prize * percent // 100 for uid, prize in placement.items()}
    per_team, remainder = divmod(sum(contributions.values()), len(placement))
    # Share whole coins. Allocate leftover single coins in finishing order with stable ties.
    entrants = sorted((i for i, t in enumerate(st['teams']) if t['uid']),
                      key=lambda i: (st['place'][str(i)][0], i))
    for rank, i in enumerate(entrants):
        team = st['teams'][i]
        uid = team['uid']
        team['placement_prize'] = placement[uid]
        team['cash_prize'] = placement[uid] - contributions[uid] + per_team + int(rank < remainder)


def event_reward(st, index, lo, hi):
    prize, legacy = place_reward(st['kind'], lo, hi)
    team = st['teams'][index]
    if st['kind'] == 'academy':
        bands = st.get('academy_prizes', _OLD_ACADEMY_PRIZES)
        total = sum(max(0, min(hi, end) - max(lo, start) + 1) * amount for start, end, amount in bands)
        prize = total // (hi - lo + 1) // 10000 * 10000
    return team.get('cash_prize', prize), team.get('event_points', legacy)


def circuit_budget(kind, humans):
    seats = KINDS[kind].get('humans', DAILY_CAP) if kind != 'qualifier' else DAILY_CAP
    return min(humans,seats) * CIRCUIT_REWARDS[kind][0]


def placement_payouts(st):
    entrants = sorted((i for i, team in enumerate(st['teams']) if team['uid']),
                      key=lambda i: (st['place'][str(i)][0], st['teams'][i]['seed']))
    n = len(entrants)
    # A linear scale from 4 to 1 keeps the title premium bounded as the field grows.
    weights = [4*(n-1)-3*i for i in range(n)] if n > 1 else [1]
    total = sum(weights)
    paid = {}
    pos = 0
    while pos < n:
        end = pos+1
        while end < n and st['place'][str(entrants[end])][0] == st['place'][str(entrants[pos])][0]:
            end += 1
        amount = st['prize']*sum(weights[pos:end])//(total*(end-pos))
        for i in entrants[pos:end]:
            paid[st['teams'][i]['uid']] = amount
        pos = end
    for i in entrants[:st['prize']-sum(paid.values())]:
        paid[st['teams'][i]['uid']] += 1
    return paid


def signup_limit(kind):
    return None if kind in ('weekly','major','fixture') else DAILY_CAP


def _fmt_money(v):
    v = int(v)
    if v >= 10000:
        return f'{v / 10000:,.2f}'.rstrip('0').rstrip('.') + '万'
    return f'{v:,}'


def _local(ts):
    return datetime.fromtimestamp(ts, TZ)


def _when(ts):
    d = _local(ts)
    return f'{d.month}月{d.day}日 {d:%H:%M}'


def seat_target(kind, start):
    if kind == 'challenger':
        return 'weekly' if _local(start).weekday() in (1, 3) else None
    return {'daily': 'challenger', 'qualifier': 'weekly', 'weekly': 'major'}.get(kind)


def next_start(kind, now):
    """Timestamp of the next scheduled start of `kind` strictly after now - 1 day (so a running day is found)."""
    k = KINDS[kind]
    base = _local(now).replace(hour=k['hour'][0], minute=k['hour'][1], second=0, microsecond=0)
    for add in range(0, 22):
        d = base + timedelta(days=add)
        if 'weekdays' in k and d.weekday() not in k['weekdays']:
            continue
        if k.get('even_weeks') and d.isocalendar()[1] % 2:
            continue
        if d.timestamp() > now - 60:
            return d.timestamp()
    raise RuntimeError('no start found')


def _bracket_order(n):
    """Standard seeding positions, e.g. n=8 -> [1,8,4,5,2,7,3,6] (0-based seeds returned)."""
    order = [1]
    while len(order) < n:
        m = len(order) * 2
        order = [x for s in order for x in (s, m + 1 - s)]
    return [s - 1 for s in order]


def playoff_byes(st):
    alive = (st.get('phase') or {}).get('alive', [])
    return [a if b is None else b for a, b in zip(alive[::2], alive[1::2]) if None in (a, b)]


def daily_swiss_standings(st):
    swiss = st['swiss_state']
    three_wins = st.get('format') == DAILY_FORMAT
    rows = []
    for key, (wins, losses) in swiss['rec'].items():
        team = int(key)
        opponents = swiss['met'][key]
        strength = sum(swiss['rec'][str(i)][0] for i in opponents)
        if not three_wins and opponents:
            strength /= len(opponents)
        rows.append({'team': team, 'wins': wins, 'losses': losses, 'opponents': strength,
                     'map_diff': swiss['map_diff'][key], 'bye': team in swiss['byes']})
    rows.sort(key=lambda r: (-r['wins'], r['losses'] if three_wins else 0, -r['opponents'], -r['map_diff'], st['teams'][r['team']]['seed']))
    return rows


def _daily_pairings(st):
    swiss = st['swiss_state']
    rec, met = swiss['rec'], swiss['met']
    three_wins = st.get('format') == DAILY_FORMAT
    ordered = [r['team'] for r in daily_swiss_standings(st) if not three_wins or max(r['wins'], r['losses']) < 3]
    bye = None
    if len(ordered) % 2:
        bye = min(reversed(ordered), key=swiss['byes'].count)
        ordered.remove(bye)
    if not st['rounds']:
        half = len(ordered) // 2
        return list(zip(ordered[:half], reversed(ordered[half:]))), bye

    def score_gap(a, b):
        return abs(rec[str(a)][0] - rec[str(b)][0])

    if three_wins:
        def cost(a, b):
            # One record-group float costs more than every possible rematch combined.
            return score_gap(a, b) * (DAILY_CAP + 1) + (b in met[str(a)])

        games = []
        while ordered:
            a = ordered.pop(0)
            b = min(reversed(ordered), key=lambda other: cost(a, other))
            ordered.remove(b)
            games.append((a, b))
        # Repair avoidable repeats without breaking same-record groups. Each swap reduces total cost.
        improved = True
        while improved:
            improved = False
            for i in range(len(games)):
                for j in range(i + 1, len(games)):
                    a, b = games[i]
                    c, d = games[j]
                    old = cost(a, b) + cost(c, d)
                    if old == 0:
                        continue
                    for x, y in ((c, d), (d, c)):
                        if cost(a, x) + cost(b, y) < old:
                            games[i], games[j] = (a, x), (b, y)
                            improved = True
                            break
        return games, bye

    games = []
    while ordered:
        a = ordered.pop(0)
        possible = [b for b in ordered if b not in met[str(a)]]
        if possible:
            b = min(possible, key=lambda i: (score_gap(a, i), -st['teams'][i]['seed']))
            ordered.remove(b)
            games.append((a,b))
            continue
        # In a three-round Swiss a team has at most two previous opponents. If the
        # final pair would repeat, re-pair it with an earlier pair at least cost.
        b = ordered.pop()
        repairs = [(score_gap(a,x)+score_gap(b,y)-score_gap(x,y),i,x,y)
                   for i,pair in enumerate(games) for x,y in (pair,pair[::-1])
                   if x not in met[str(a)] and y not in met[str(b)]]
        _, i, x, y = min(repairs)
        games[i] = (a,x)
        games.append((b,y))
    return games, bye


class TourneyStore:
    def __init__(self, league, matches):
        self.league = league
        self.matches = matches
        self._vrs_cache = {}
        with league.connect() as db:
            db.executescript('''
            CREATE TABLE IF NOT EXISTS cs_tourneys(id INTEGER PRIMARY KEY AUTOINCREMENT,gid TEXT NOT NULL,kind TEXT NOT NULL,
              start REAL NOT NULL,status TEXT NOT NULL,next_at REAL,created REAL NOT NULL,state TEXT NOT NULL DEFAULT '{}',
              UNIQUE(gid,kind,start));
            CREATE INDEX IF NOT EXISTS cs_tourneys_status ON cs_tourneys(status,next_at);
            CREATE TABLE IF NOT EXISTS cs_tourney_entries(tid INTEGER NOT NULL,gid TEXT NOT NULL,uid TEXT NOT NULL,joined REAL NOT NULL,
              PRIMARY KEY(tid,uid));
            CREATE TABLE IF NOT EXISTS cs_tourney_withdrawals(tid INTEGER NOT NULL,uid TEXT NOT NULL,PRIMARY KEY(tid,uid));
            CREATE TABLE IF NOT EXISTS cs_tourney_results(tid INTEGER NOT NULL,gid TEXT NOT NULL,uid TEXT NOT NULL,kind TEXT NOT NULL,
              place TEXT NOT NULL,best INTEGER NOT NULL,prize INTEGER NOT NULL,points INTEGER NOT NULL,day TEXT NOT NULL,
              PRIMARY KEY(tid,uid));
            CREATE TABLE IF NOT EXISTS cs_tourney_qual(gid TEXT NOT NULL,uid TEXT NOT NULL,target TEXT NOT NULL,start REAL NOT NULL,
              source INTEGER NOT NULL,PRIMARY KEY(gid,uid,target,start));
            ''')
            tourney3d.schema(db)
            db.executescript(tourney_vrs.SCHEMA)
            self._backfill_vrs(db)
            # Existing finishers qualify for future payroll immediately at rollout.
            day = eco.today()
            db.execute('''INSERT OR IGNORE INTO league_payroll_qual(gid,uid,earned)
                SELECT r.gid,r.uid,r.day FROM cs_tourney_results r JOIN cs_tourneys t ON t.id=r.tid
                WHERE r.kind IN ('daily','challenger','elite','qualifier','weekly','major') AND t.status='finished'
                AND r.day BETWEEN date(?,'-7 days') AND ?''',(day,day))
        # 3D series computation: worker processes in the background; sync=True computes inline inside tick()
        # (tests / tools).  Either way no database transaction is held while a series is simulated.
        self.sync = False
        self.runner = tourney3d.Runner(league.connect, league.path)
        self._pruned_at = 0
        self.betting = None   # betting.BetStore, attached by main.py: settles bets inside the publication transaction

    def stop(self):
        """Plugin shutdown: kill running series workers (their series are recomputed after the restart)."""
        self.runner.stop()

    # ------------------------------------------------------------------ helpers
    def _name(self, db, gid, uid):
        label = (academy.display_name(db, academy.parent(gid), uid) if gid.startswith(academy.PREFIX)
                 else team_profiles.display_name(db, gid, uid))
        return display_text(label).strip() or uid

    def _score_event(self,db,tid,gid,start,st,paid):
        kind=st['kind']
        prizes={t['key']:t.get('placement_prize', paid[t['uid']]) if t['uid'] else 0 for t in st['teams']}
        if 'prize' not in st:
            # Early daily cups predate the saved prize pool and the subsequent doubling of payouts.
            scheduled=sum(place_reward(kind,*st['place'][str(i)])[0] for i,t in enumerate(st['teams']) if t['uid'])
            st['prize']=round(event_prize(kind,len(st['teams']))*sum(paid.values())/scheduled) if scheduled else 0
        target=seat_target(kind,start) if kind != 'daily' else None
        qualifies=kind=='qualifier' or any(t['uid'] and st['place'][str(i)][0]<=4 for i,t in enumerate(st['teams']))
        link=[target,next_start(target,start+60)] if target and qualifies else None
        event=tourney_vrs.compact(tid,start,st,prizes,link)
        tourney_vrs.settle(db,gid,st,event)

    def _backfill_vrs(self,db):
        """One transaction for the sporting scores only. Ranking editions are rebuilt in publication order."""
        db.execute('BEGIN IMMEDIATE')
        rows=db.execute("""SELECT t.id,t.gid,t.start,t.state FROM cs_tourneys t
            LEFT JOIN cs_vrs_events v ON v.tid=t.id WHERE t.status='finished' AND t.kind<>'fixture' AND v.tid IS NULL
            ORDER BY json_extract(t.state,'$.rounds[#-1].at'),t.id""").fetchall()
        for tid,gid,start,raw in rows:
            st=json.loads(raw)
            paid=dict(db.execute('SELECT uid,prize FROM cs_tourney_results WHERE tid=? AND gid=?',(tid,gid)))
            self._score_event(db,tid,gid,start,st,paid)
            for t in st['teams']:
                if t['uid']:
                    db.execute('UPDATE cs_tourney_results SET points=? WHERE tid=? AND gid=? AND uid=?',
                               (t['event_points'],tid,gid,t['uid']))
            db.execute('UPDATE cs_tourneys SET state=? WHERE id=?',(json.dumps(st,ensure_ascii=False),tid))

    def _standings(self,db,gid,now=None):
        now=time.time() if now is None else now
        latest,n=db.execute("SELECT max(ended),count(*) FROM cs_vrs_events WHERE gid=? AND ended<=?",(gid,now)).fetchone()
        if not n:
            return {}
        midnight=_local(now).replace(hour=0,minute=0,second=0,microsecond=0).timestamp()
        at=max(latest,midnight)
        key=(at,n)
        saved=self._vrs_cache.get(gid)
        if saved and saved[0]==key:
            return saved[1]
        ratings,_=tourney_vrs.calculate(tourney_vrs.window(db,gid,at),at)
        humans={team[4:]:r for team,r in ratings.items() if team.startswith('uid:')}
        self._vrs_cache[gid]=(key,humans)
        return humans

    def points(self, db, gid, now=None):
        return {uid:r['rating'] for uid,r in self._standings(db,gid,now).items() if r['ranked']}

    def _ensure_schedule(self, db, gid, now):
        for kind in (('academy',) if gid.startswith(academy.PREFIX) else MAIN_SCHEDULE):
            k = KINDS[kind]
            start = next_start(kind, now)
            if now >= start - k['open_hours'] * 3600:
                db.execute("INSERT OR IGNORE INTO cs_tourneys(gid,kind,start,status,next_at,created,state) VALUES(?,?,?,'signup',?,?,'{}')",
                           (gid, kind, start, start, now))

    def _open(self, db, gid, now):
        self._ensure_schedule(db, gid, now)
        return db.execute("SELECT id,kind,start FROM cs_tourneys WHERE gid=? AND status='signup' ORDER BY start", (gid,)).fetchall()

    def _resolve(self, db, gid, uid, args, now, allow_running=False):
        opened = self._open(db, gid, now)
        if args:
            word = args[0].lstrip('#')
            if word.isdigit():
                row = db.execute('SELECT id,kind,start,status FROM cs_tourneys WHERE gid=? AND id=?', (gid, int(word))).fetchone()
                if not row:
                    raise ValueError(f'本群没有 {word} 号赛事。')
                return row
            kind = ALIASES.get(word) or ALIASES.get(word.lower())
            if not kind:
                raise ValueError('请输入公开杯、挑战赛、精英杯、预选赛、周赛、Major 或赛事编号。')
            hit = [r for r in opened if r[1] == kind]
            if not hit:
                start = next_start(kind, now)
                raise ValueError(f'{KINDS[kind]["name"]}尚未开放报名，下一届 {_when(start)} 开赛，提前 {KINDS[kind]["open_hours"]} 小时开放。')
            return hit[0] + ('signup',)
        if not opened:
            raise ValueError('目前没有开放报名的赛事。#赛事 查看赛程。')
        return opened[0] + ('signup',)

    # ------------------------------------------------------------------ commands
    def command(self, gid, uid, text, now=None):
        now = time.time() if now is None else now
        gid, uid = str(gid), str(uid)
        parts = text.strip().removeprefix('#').split()
        cmd, args = parts[0], parts[1:]
        if cmd in ('赛事帮助',) or (cmd == '赛事' and args[:1] == ['帮助']):
            return HELP
        with self.league.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            if cmd == '赛事':
                return self._overview(db, gid, uid, now)
            if cmd in ('报名', '退赛'):
                if not args:
                    # Default to the manager's own cup, just as the calendar recommends.
                    args = [KINDS[self._own_cup(db,gid,uid,now)]['name']]
                tid, kind, start, status = self._resolve(db, gid, uid, args, now)
                if kind not in MAIN_SCHEDULE:
                    return AUTO_NOTE
                return self.daily_entry(db, gid, uid, tid, cmd == '报名', now)
            if cmd in ('赛程', '对阵'):
                return self._bracket_text(db, gid, args, now)
            if cmd == '赛事积分':
                return self._ranking_text(db, gid, now)
        return HELP

    def daily_entry(self, db, gid, uid, tid, join, now):
        """Called under BEGIN IMMEDIATE by both the chat and web handlers."""
        event = db.execute('SELECT kind,start,status FROM cs_tourneys WHERE id=? AND gid=?', (tid, gid)).fetchone()
        if not event or event[0] not in MAIN_SCHEDULE:
            raise ValueError('本群没有这项主队赛事。')
        kind,start,status = event
        name = KINDS[kind]['name']
        if status != 'signup' or now >= start:
            raise ValueError(f'本届{name}报名已关闭。')
        if not join:
            db.execute('DELETE FROM cs_tourney_entries WHERE tid=? AND gid=? AND uid=?', (tid, gid, uid))
            db.execute('INSERT OR IGNORE INTO cs_tourney_withdrawals VALUES(?,?)',(tid,uid))
            return f'已退出{name} #{tid}，本届不会自动补位。'
        entries = self._applications(db, gid, kind, start)
        if uid in entries:
            return f'你已报名{name} #{tid}。'
        cap = signup_limit(kind)
        if cap and len(entries) >= cap:
            raise ValueError(f'本届{name}已满 {cap} 队。')
        have = db.execute('SELECT count(*) FROM league_lineup WHERE gid=? AND uid=?', (gid, uid)).fetchone()[0]
        if have < 5:
            raise ValueError(f'报名需要五人满阵容，目前已上阵 {have}/5 人。')
        other = self._same_night(db,gid,uid,start,tid)
        if other:
            raise ValueError(f'同晚已报名{KINDS[other]["name"]}；主队每晚选一项。开赛前可先退赛再换。')
        ticket = db.execute('SELECT 1 FROM cs_tourney_qual WHERE gid=? AND uid=? AND target=? AND start=?',(gid,uid,kind,start)).fetchone()
        if kind in DIVISION_CUPS and not ticket:
            band = self._division(db,gid,uid,start,now)
            if DIVISION_CUPS[kind] != band:
                own = next(k for k, division in DIVISION_CUPS.items() if division == band)
                raise ValueError(f'你的战队可报名{KINDS[own]["name"]}。公开杯真人前二还能获得次日挑战赛门票。')
        if kind == 'qualifier':
            wk = next_start('weekly',start)
            if uid not in self._applications(db,gid,'weekly',wk):
                raise ValueError('请先报名本周六周赛。周赛报名超过 32 队时才举行预选。')
            if self._holds(db,gid,uid,'weekly',wk) or uid in self._invites(db,gid,wk,now):
                raise ValueError('你已有周赛席位，请在周赛报名页确认参赛。')
        db.execute('DELETE FROM cs_tourney_withdrawals WHERE tid=? AND uid=?',(tid,uid))
        db.execute('INSERT INTO cs_tourney_entries(tid,gid,uid,joined) VALUES(?,?,?,?)', (tid, gid, uid, now))
        return f'已报名{name} #{tid}，{_when(start)} 开赛 · 已报名 {len(entries)+1} 队。'

    @staticmethod
    def _direct_invite(db,gid,uid,start):
        return db.execute("SELECT 1 FROM cs_tourney_qual WHERE gid=? AND uid=? AND target='weekly' AND start=? AND source<0",
                          (gid,uid,next_start('weekly',start))).fetchone() is not None

    @staticmethod
    def _holds(db,gid,uid,target,start):
        return bool(db.execute('SELECT 1 FROM cs_tourney_qual WHERE gid=? AND uid=? AND target=? AND start=?',
                               (gid,uid,target,start)).fetchone())

    @staticmethod
    def _same_night(db,gid,uid,start,tid):
        day = _local(start).replace(hour=0,minute=0,second=0,microsecond=0).timestamp()
        row = db.execute('''SELECT t.kind FROM cs_tourneys t JOIN cs_tourney_entries e ON e.tid=t.id
            WHERE t.gid=? AND e.uid=? AND t.id<>? AND t.status<>'cancelled' AND t.start>=? AND t.start<?
              AND (t.status='signup' OR EXISTS(SELECT 1 FROM json_each(t.state,'$.teams') AS team
                   WHERE json_extract(team.value,'$.uid')=e.uid)) LIMIT 1''',
            (gid,uid,tid,day,day+86400)).fetchone()
        return row[0] if row else None

    def _division_ratings(self,db,gid,start,now):
        week = _local(start).replace(hour=0,minute=0,second=0,microsecond=0)
        cutoff = min(now,(week-timedelta(days=week.weekday())).timestamp())
        recent = {u for u, in db.execute("SELECT DISTINCT uid FROM cs_tourney_results WHERE gid=? AND day>=? AND day<? AND kind<>'fixture'",
            (gid,_local(cutoff-28*86400).date().isoformat(),_local(cutoff).date().isoformat()))}
        ranked = {u:r['rating'] for u,r in self._standings(db,gid,cutoff).items() if u in recent}
        return cutoff,ranked

    def _division(self,db,gid,uid,start,now,ratings=None):
        cutoff,ranked = ratings if ratings is not None else self._division_ratings(db,gid,start,now)
        if uid in ranked:
            # Equal ratings share the midpoint of their places at a division boundary.
            better = sum(score>ranked[uid] for score in ranked.values()) + (sum(score==ranked[uid] for score in ranked.values())-1)/2
            if len(ranked)>=4 and better < len(ranked)*.25:
                return 'high'
            if len(ranked)>=4 and better < len(ranked)*.5:
                return 'middle'
        recent_opens = db.execute('''SELECT r.best,t.start FROM cs_tourney_results r JOIN cs_tourneys t ON t.id=r.tid
            WHERE r.gid=? AND r.uid=? AND t.kind='daily' AND json_extract(t.state,'$.circuit')=1 AND t.start<=?
            ORDER BY t.start DESC,t.id DESC LIMIT 4''',(gid,uid,now)).fetchall()
        if sum(place==1 for place,_ in recent_opens)>=2:
            reviewed = db.execute('''SELECT 1 FROM cs_tourney_results r JOIN cs_tourneys t ON t.id=r.tid
                WHERE r.gid=? AND r.uid=? AND t.kind='challenger' AND t.start>? AND t.start<? LIMIT 1''',
                (gid,uid,recent_opens[0][1],cutoff)).fetchone()
            if not reviewed:
                return 'middle'
        return 'open'

    def _own_cup(self,db,gid,uid,now):
        for kind, band in DIVISION_CUPS.items():
            start = next_start(kind,now)
            if self._division(db,gid,uid,start,now)==band:
                return kind
        # On Sunday evening some cups already point at the following week's edition.
        band = self._division(db,gid,uid,now+86400,now)
        return next(kind for kind, division in DIVISION_CUPS.items() if division==band)

    @staticmethod
    def _applications(db,gid,kind,start):
        return [u for u, in db.execute('''SELECT e.uid FROM cs_tourney_entries e JOIN cs_tourneys t ON e.tid=t.id
            WHERE t.gid=? AND t.kind=? AND t.start=? AND e.gid=t.gid ORDER BY e.joined,e.rowid''',(gid,kind,start))]

    def _overview(self, db, gid, uid, now):
        opened = self._open(db, gid, now)
        lines = ['群赛事']
        running = db.execute("SELECT id,kind FROM cs_tourneys WHERE gid=? AND status='running'", (gid,)).fetchall()
        for tid, kind in running:
            lines.append(f'进行中：{KINDS[kind]["name"]} #{tid}（#对阵 {tid}）')
        for tid, kind, start in opened:
            if kind == 'fixture':
                skip = db.execute('SELECT 1 FROM cs_tourney_withdrawals WHERE tid=? AND uid=?',(tid,uid)).fetchone()
                lines.append(f'#{tid} 同档对阵 · {_when(start)} · '+('你已跳过本届' if skip else '未打主队正赛的满阵队自动匹配 BO3'))
                continue
            ent = self._auto_entries(db, gid, kind, start)
            k = KINDS[kind]
            size = event_size(kind, len(ent))
            prize = event_prize(kind, size)
            desc = {'daily':'四队双败 · 真人前二获次日挑战赛资格','challenger':('真人前二获周赛资格' if seat_target(kind,start) else '挑战档 · 四队双败进淘汰赛'), 'elite':'直邀档 · 四队双败进淘汰赛',
                    'qualifier':'周赛报名超过 32 队才开 · 2 席','weekly':'16/32 队 · 前四获 Major 优先席位','major':'三胜瑞士轮进八强'}
            lines.append(f'#{tid} {k["name"]} · {_when(start)} · {desc[kind]} · {len(ent)} 队报名 · '+
                         ('你已报名' if uid in ent else '#报名 '+k['name']))
        seen = {r[1] for r in opened}
        own = self._own_cup(db,gid,uid,now)
        lines.insert(1,f'你的分档杯：{KINDS[own]["name"]}，每天 {KINDS[own]["hour"][0]:02d}:{KINDS[own]["hour"][1]:02d}。')
        for kind in ORDER:
            if kind not in seen:
                lines.append(f'{KINDS[kind]["name"]}：下一届 {_when(next_start(kind, now))}')
        quals = db.execute('SELECT target,start FROM cs_tourney_qual WHERE gid=? AND uid=? AND start>?', (gid, uid, now)).fetchall()
        for target, start in quals:
            lines.append(f'你的资格：{KINDS[target]["name"]} {_when(start)} 优先席位')
        r=self._standings(db,gid,now).get(uid)
        score=(f"{r['rating']:.2f} 分"+('' if r['ranked'] else '（暂定）')) if r else '暂无已结算赛事'
        lines.append(f'你的群 VRS：{score}。')
        text = '\n'.join(lines)
        row = db.execute("SELECT id,status,state,next_at FROM cs_tourneys WHERE gid=? AND (status='running' OR status='finished' AND start>?) "
                         "ORDER BY (status='running') DESC,start DESC LIMIT 1", (gid, now - 86400)).fetchone()
        if row and row[2]:
            st = json.loads(row[2])
            if st.get('teams') and st.get('rounds'):
                return _note(text, text, _card(gid, row[0], st, row[1], row[3] if row[1] == 'running' else None, now))
        return text

    def _ranking_text(self, db, gid, now):
        pts = sorted(self.points(db, gid, now).items(), key=lambda kv: -kv[1])[:15]
        if not pts:
            return '群 VRS 暂无正式排名。打满 5 场系列赛并取得至少一胜后上榜。'
        lines = ['群 VRS 赛事积分榜（近 180 天）']
        for i, (u, p) in enumerate(pts, 1):
            titles = db.execute("SELECT kind,count(*) FROM cs_tourney_results WHERE gid=? AND uid=? AND best=1 GROUP BY kind", (gid, u)).fetchall()
            t = '、'.join(f'{KINDS[k]["name"]}冠军×{c}' for k, c in titles)
            lines.append(f'{i}. {self._name(db, gid, u)} {p:.2f} 分' + (f'（{t}）' if t else ''))
        return '\n'.join(lines)

    # ------------------------------------------------------------------ start
    def _auto_entries(self, db, gid, kind, start):
        """Automatic entrants (2026-11-17): every player of the group whose dream team has all five positions; a
        qualifier skips players already holding a seat of this week's weekly event.  Sorted by uid (stable)."""
        if kind in ORDER and kind != 'qualifier':
            return self._applications(db,gid,kind,start)
        if kind == 'academy':
            lineups = {}
            for uid, pid in db.execute("""
                SELECT l.uid,l.pid FROM league_lineup l
                JOIN league_members m ON m.gid=? AND m.uid=l.uid AND m.active=1
                WHERE l.gid=? ORDER BY l.uid
            """,(academy.parent(gid),gid)):
                lineups.setdefault(uid,[]).append(pid)
            return [uid for uid,pids in lineups.items()      # unlimited academy teams never enter academy cups
                    if len(pids)==5 and not academy.lineup_error(self.league,pids) and not academy.is_unlimited(db,gid,uid)]
        uids = self._applications(db,gid,kind,start)
        if kind == 'qualifier':
            wk = next_start('weekly', start)
            seated = {u for u, in db.execute('SELECT uid FROM cs_tourney_qual WHERE gid=? AND target=? AND start=?', (gid, 'weekly', wk))}
            seated |= set(self._invites(db, gid, wk, start))     # before the first qualifier: the prospective invites
            applicants = set(self._applications(db,gid,'weekly',wk))
            uids = [u for u in uids if u not in seated and u in applicants]
        return uids

    def _last_benched(self, db, gid, kind, start):
        """Players benched (seats full) at the previous `kind` event of the group: they go first next time (rotation,
        2026-11-19), so the same low-point players are not locked out event after event."""
        row = db.execute("SELECT state FROM cs_tourneys WHERE gid=? AND kind=? AND start<? AND status IN ('running','finished') "
                         "ORDER BY start DESC LIMIT 1", (gid, kind, start)).fetchone()
        return set(json.loads(row[0]).get('benched', [])) if row else set()

    def _invites(self, db, gid, wk, now, issue_tid=None):
        """Direct invites to the weekly starting at `wk` when the full lineups exceed its seats: 32 - WEEKLY_QUAL_SEATS
        players by (benched at the last weekly, 28-day points, random).  Issued once (cs_tourney_qual rows with source =
        -qualifier id) by the first qualifier played for that weekly; before that, the prospective list."""
        have = [u for u, in db.execute('SELECT uid FROM cs_tourney_qual WHERE gid=? AND target=? AND start=? AND source<0 ORDER BY uid',
                                        (gid, 'weekly', wk))]
        if have or not self._weekly_full(db, gid, wk)[1]:
            return have
        seated = {u for u, in db.execute('SELECT uid FROM cs_tourney_qual WHERE gid=? AND target=? AND start=?', (gid, 'weekly', wk))}
        cand = [u for u in self._applications(db,gid,'weekly',wk) if u not in seated]
        random.Random(f'{gid}:{wk}:invites').shuffle(cand)                   # ties: random, reproducible
        pts = self.points(db, gid, now)
        last = self._last_benched(db, gid, 'weekly', wk)
        inv = sorted(cand, key=lambda u: (u not in last, -pts.get(u, 0)))[:KINDS['weekly']['humans'] - WEEKLY_QUAL_SEATS]
        if issue_tid is not None:
            for u in inv:
                db.execute('INSERT OR IGNORE INTO cs_tourney_qual VALUES(?,?,?,?,?)', (gid, u, 'weekly', wk, -issue_tid))
        return inv

    def _weekly_full(self, db, gid, wk):
        n = len(self._applications(db,gid,'weekly',wk))
        return n, n > KINDS['weekly']['humans']

    def _fill_candidates(self,db,tid,gid,kind,start,now,entries):
        candidates = [u for u, in db.execute('''SELECT l.uid FROM league_lineup l
            JOIN league_members m ON m.gid=l.gid AND m.uid=l.uid AND m.active=1
            WHERE l.gid=? AND NOT EXISTS (SELECT 1 FROM cs_tourney_withdrawals w WHERE w.tid=? AND w.uid=l.uid)
            GROUP BY l.uid HAVING count(DISTINCT l.role)=5 ORDER BY l.uid''',(gid,tid))]
        end = _local(start).replace(hour=0,minute=0,second=0,microsecond=0).timestamp()+86400
        held = {u for u, in db.execute('SELECT uid FROM cs_tourney_qual WHERE gid=? AND target=? AND start=?',(gid,kind,start))}
        # Leave same-night upper-event tickets available when its holder has not withdrawn.
        reserved = {u for u, in db.execute('''SELECT q.uid FROM cs_tourney_qual q JOIN cs_tourneys t
            ON t.gid=q.gid AND t.kind=q.target AND t.start=q.start WHERE q.gid=? AND t.status='signup'
            AND q.start>? AND q.start<? AND NOT EXISTS (SELECT 1 FROM cs_tourney_withdrawals w WHERE w.tid=t.id AND w.uid=q.uid)''',(gid,start,end))}
        excluded = set(entries) | (reserved if kind in DIVISION_CUPS else set())
        wk = next_start('weekly',start)
        if kind=='qualifier':
            applicants = set(self._applications(db,gid,'weekly',wk))
            excluded.update(u for u, in db.execute("SELECT uid FROM cs_tourney_qual WHERE gid=? AND target='weekly' AND start=?",(gid,wk)))
            candidates = [u for u in candidates if u in applicants]
        candidates = [u for u in candidates if u not in excluded and not self._same_night(db,gid,u,start,tid)]
        if kind!='qualifier' and candidates:
            ratings = self._division_ratings(db,gid,start,now)
            band = DIVISION_CUPS.get(kind,'high')
            candidates = [u for u in candidates if u in held or self._division(db,gid,u,start,now,ratings)==band]
        random.Random(f'{gid}:{tid}:fill').shuffle(candidates)
        points = self.points(db,gid,now) if kind in ('weekly','major') else {}
        return sorted(candidates,key=lambda u:(u not in held,-points.get(u,0)))

    def _human_team(self, db, gid, uid, now=None):
        roster = self.matches._roster(db, gid, uid, now=now)
        team = {'key': 'uid:' + uid, 'uid': uid, 'style_profile':team_style.snapshot(db,gid,uid), 'world': None, 'name': self._name(db, gid, uid), 'roster': roster,
                'power': engine.roster_stars(roster)}
        reserve = self.matches.reserve_player(db,gid,uid,roster,now)
        if reserve:
            team['reserve'] = reserve
        return team

    def _ai_team(self, team):
        roster = world_teams.roster(team)
        return {'key': 'world:' + team['id'], 'uid': None, 'world': team['id'], 'name': team['name'], 'roster': roster,
                'power': team['stars'], 'rank': team['no']}

    def _start(self, db, tid, gid, kind, start, now):
        if kind == 'fixture':
            return daily_fixtures.start(self, db, tid, gid, start, now)
        k = KINDS[kind]
        inv_note = ''
        if kind == 'qualifier':
            full, needed = self._weekly_full(db, gid, next_start('weekly',start))
            if not needed:
                db.execute("UPDATE cs_tourneys SET status='cancelled',next_at=NULL,state=? WHERE id=?",
                           (json.dumps({'reason': 'weekly not full', 'full': full}), tid))
                return []
            wk = next_start('weekly', start)
            fresh = not db.execute('SELECT 1 FROM cs_tourney_qual WHERE gid=? AND target=? AND start=? AND source<0', (gid, 'weekly', wk)).fetchone()
            issued = self._invites(db, gid, wk, now, issue_tid=tid) if fresh else []     # first qualifier of the week
            inv_note = (f'{len(issued)} 支报名队伍直接获得 {_when(wk)} 周赛席位：' + '、'.join(self._name(db, gid, u) for u in issued)) if issued else ''
            # (over 32 full lineups at least 5 players are left for a qualifier: n - 24 invites - 4 seats >= 5)
        entries = self._auto_entries(db, gid, kind, start)
        size = event_size(kind, len(entries))
        humans = size if kind == 'qualifier' else min(k.get('humans', size), size)
        prize = event_prize(kind, size)
        order = entries
        if kind != 'daily':
            quals = {u for u, in db.execute('SELECT uid FROM cs_tourney_qual WHERE gid=? AND target=? AND start=?', (gid, kind, start))}
            random.Random(f'{gid}:{tid}:{start}:entries').shuffle(entries)
            pts = self.points(db, gid, now)
            last = self._last_benched(db, gid, kind, start) if kind != 'major' else set()
            order = sorted(entries, key=lambda u: (u not in quals, u not in last, -pts.get(u, 0)))
        if kind in ORDER:
            humans = {'weekly':32,'major':8}.get(kind,DAILY_CAP)
        teams, dropped, benched = [], [], []
        for u in order:
            if len(teams) >= humans:
                benched.append(u)
                continue
            try:
                teams.append(self._human_team(db, gid, u, now))
            except ValueError:
                dropped.append(u)
        auto = []
        if kind in ORDER and len(teams)<humans:
            for u in self._fill_candidates(db,tid,gid,kind,start,now,entries):
                try:
                    team = self._human_team(db,gid,u,now)
                except ValueError:
                    continue
                teams.append(team)
                auto.append(u)
                if len(teams)==humans:
                    break
            db.executemany('INSERT INTO cs_tourney_entries(tid,gid,uid,joined) VALUES(?,?,?,?)',
                           [(tid,gid,u,now) for u in auto])
        if not teams:
            db.execute("UPDATE cs_tourneys SET status='cancelled',next_at=NULL,state=? WHERE id=?",
                       (json.dumps({'reason': 'no entrants'}), tid))
            return []
        if kind in ORDER:
            size = event_size(kind, len(teams))
        if kind in CIRCUIT_REWARDS:
            prize = circuit_budget(kind,len(teams))
        rng = random.Random(f'{gid}:{tid}:{start}')
        lo, hi = k['ai']
        pool = [t for t in world_teams.teams() if lo <= t['no'] <= hi]
        rng.shuffle(pool)
        if kind in DIVISION_CUPS:
            # Put VRS percentiles and new entrants on the same scale as the available practice teams.
            ratings = {u:r['rating'] for u,r in self._standings(db,gid,now).items()}
            for team in teams:
                uid = team['uid']
                if uid not in ratings:
                    old = db.execute('''SELECT v.total FROM cs_vrs_results v JOIN cs_tourneys t ON t.id=v.tid
                        WHERE t.gid=? AND v.uid=? ORDER BY t.start DESC LIMIT 1''',(gid,uid)).fetchone()
                    if old:
                        ratings[uid] = old[0]
            scores = sorted(ratings.values())
            strengths = sorted(t['stars'] for t in pool)
            for team in teams:
                score = ratings.get(team['uid'])
                if score is not None and strengths:
                    rank = (bisect_left(scores,score)+bisect_right(scores,score)-1)/2
                    fraction = rank/(len(scores)-1) if len(scores)>1 else .5
                    team['draw_strength'] = strengths[round(fraction*(len(strengths)-1))]
            typical = sum(t.get('draw_strength',t['power']) for t in teams)/len(teams)
            pool.sort(key=lambda t:abs(t['stars']-typical))
        for t in pool[:size - len(teams)]:
            teams.append(self._ai_team(t))
        teams.sort(key=lambda t: -t.get('draw_strength',t['power']))
        for i, t in enumerate(teams):
            t['seed'] = i + 1
        st = {'kind': kind, 'name': f'{k["name"]} {_local(start):%m-%d}', 'tier': k['tier'], 'size': size, 'prize': prize, 'teams': teams,
              'rounds': [], 'place': {}, 'phase': None, 'seed': secrets.token_hex(16), 'benched': benched}
        st['circuit'] = 1
        if kind == 'academy':
            st['academy_prizes'] = ACADEMY_PRIZES
        if kind in ORDER:
            st['auto_filled'] = auto
        if kind in DIVISION_CUPS:
            st['format'] = 'gsl'
        if kind in CIRCUIT_REWARDS:
            st['payroll_support'] = True
            st['shared_prize_percent'] = CIRCUIT_REWARDS[kind][1]
        self._init_format(st)
        self._choose_reserves(db,gid,tid,st,now)
        # 3D: the first round is simulated from now on and published ROUND_GAP later (see tick)
        db.execute("UPDATE cs_tourneys SET status='running',next_at=?,state=? WHERE id=?", (now + ROUND_GAP, json.dumps(st, ensure_ascii=False), tid))
        lines = [f'【{st["name"]}】开赛（#{tid}，{size} 队，{_fmt_money(prize) + "奖池" if prize else "前 2 名群友获周赛席位"}）',
                 '参赛：' + '、'.join(f'{t["seed"]}.{t["name"]}' for t in teams if t['uid'])]
        if any(not t['uid'] for t in teams):
            lines.append('真实战队：' + '、'.join(f'{t["seed"]}.{t["name"]}' for t in teams if not t['uid']))
        if auto:
            lines.insert(1,f'自动补位 {len(auto)} 支满阵主队。')
        if kind in DIVISION_CUPS:
            target = seat_target(kind,start)
            award = f'真人前二获{KINDS[target]["name"]}席位。' if target else ''
            lines.insert(1,'四队双败小组，两胜进淘汰赛，两负出局。'+award)
        if inv_note:
            lines.insert(1, inv_note)
        if dropped:
            lines.append('阵容不完整未能参赛：' + '、'.join(self._name(db, gid, u) for u in dropped))
        if benched:
            lines.append('席位已满未能参赛（按资格/积分）：' + '、'.join(self._name(db, gid, u) for u in benched))
        pairs = self._pairs(st)
        lines.append(f'{self._round_label(st, pairs)}对阵：' + '；'.join(f'{teams[a]["name"]} vs {teams[b]["name"]}' for a, b, _ in pairs))
        lines.append(f'3D 模式 BO3，冠军决赛 BO5（双方托管），约每 {ROUND_GAP // 60} 分钟公布一轮结果；#对阵 {tid} 查看对阵，'
                     '#联赛网页 → 赛事 点击对阵观看 3D 回放。')
        if self.betting and st['kind'] != 'academy' and self.betting.hint(st):
            lines.append(self.betting.hint(st) + '；冠军盘第一轮公布前截止。')
        return [(gid, '\n'.join(lines))]

    # ------------------------------------------------------------------ formats
    def _init_format(self, st):
        n = len(st['teams'])
        fmt = KINDS[st['kind']]['fmt']
        if fmt in ('se', 'qual'):
            st['phase'] = {'type': 'se', 'alive': [i for i in _bracket_order(n)]}
        elif fmt == 'gsl':
            G = n // 4                                    # 4 groups (16 teams) or 8 groups (32 teams)
            groups = [[g, 2 * G - 1 - g, 2 * G + g, 4 * G - 1 - g] for g in range(G)]  # snake seeding by power
            if st['kind']=='daily' and st.get('circuit'):
                # Slots 0/3 and 1/2 play first. Pair neighbouring seeds, then balance pairs across groups.
                groups = [[2*g,4*G-2-2*g,4*G-1-2*g,2*g+1] for g in range(G)]
            st['phase'] = {'type': 'gsl', 'groups': [{'teams': g, 'step': 0, 'w': [], 'l': [], 'first': None, 'second': None} for g in groups]}
        elif fmt == 'swiss':
            st['phase'] = {'type': 'swiss', 'rec': {str(i): [0, 0] for i in range(n)}, 'met': {str(i): [] for i in range(n)}}
        elif fmt == DAILY_FORMAT:
            st['format'] = fmt
            st['phase'] = {'type': 'daily_swiss'}
            st['swiss_state'] = {
                'rec': {str(i): [0,0] for i in range(n)}, 'met': {str(i): [] for i in range(n)},
                'map_diff': {str(i): 0 for i in range(n)}, 'byes': [],
            }

    def _pairs(self, st):
        """[(a, b, stage)] for the next round, or None when the current phase is over."""
        ph = st['phase']
        if ph['type'] == 'pairs':
            return None if st['rounds'] else [(a, a+1, 'GROUP') for a in range(0,len(st['teams']),2)]
        if ph['type'] == 'se':
            alive = ph['alive']
            stop = KINDS[st['kind']].get('slots', 1)
            if len(alive) <= stop:
                return None
            stage = {2: 'GRAND_FINAL', 4: 'SEMI_FINAL', 8: 'QUARTER_FINAL', 16: 'ROUND_OF_16', 32: 'ROUND_OF_32', 64: 'ROUND_OF_64'}.get(len(alive), 'GROUP')
            if st['kind'] == 'qualifier':
                stage = 'GROUP'
            return [(a, b, stage) for a, b in zip(alive[::2], alive[1::2]) if a is not None and b is not None]
        if ph['type'] == 'gsl':
            out = []
            for g in ph['groups']:
                t = g['teams']
                if g['step'] == 0:
                    out += [(t[0], t[3], 'GROUP'), (t[1], t[2], 'GROUP')]
                elif g['step'] == 1:
                    out += [(g['w'][0], g['w'][1], 'GROUP'), (g['l'][0], g['l'][1], 'GROUP')]
                elif g['step'] == 2:
                    out.append((g['dec'][0], g['dec'][1], 'GROUP'))
            return out or None
        if ph['type'] == 'swiss':
            active = [int(i) for i, (w, l) in ph['rec'].items() if w < 3 and l < 3]
            if not active:
                return None
            buckets = {}
            for i in active:
                buckets.setdefault(tuple(ph['rec'][str(i)]), []).append(i)
            out = []
            carry = []
            for key in sorted(buckets, key=lambda r: (-r[0], r[1])):
                group = carry + sorted(buckets[key], key=lambda i: st['teams'][i]['seed'])
                carry = []
                if len(group) % 2:
                    carry = [group.pop()]
                half = len(group) // 2
                top, bottom = group[:half], list(reversed(group[half:]))  # highest seed vs lowest seed
                for a in top:
                    b = next((x for x in bottom if x not in ph['met'][str(a)]), bottom[0])
                    bottom.remove(b)
                    out.append((a, b, 'GROUP'))
            return out
        if ph['type'] == 'daily_swiss':
            games, _ = _daily_pairings(st)
            return [(a,b,'GROUP') for a,b in games]
        return None

    def _apply(self, st, results):
        """Advance the phase with this round's [(a, b, winner)]; records placements of eliminated teams."""
        ph = st['phase']
        n = len(st['teams'])
        if ph['type'] == 'se':
            alive = ph['alive']
            winners = [w for a, b, w in results]
            if None in alive:
                played = iter(winners)
                winners = [next(played) if None not in (a, b) else (a if b is None else b)
                           for a, b in zip(alive[::2], alive[1::2])]
            losers = [a if w == b else b for a, b, w in results]
            lo = len(alive) // 2 + 1
            for x in losers:
                st['place'][str(x)] = [lo, len(alive) - alive.count(None)]
            ph['alive'] = winners
            stop = KINDS[st['kind']].get('slots', 1)
            if len(winners) <= stop:
                for x in winners:
                    st['place'][str(x)] = [1, len(winners)] if stop > 1 else [1, 1]
                if st['kind'] == 'qualifier':    # weekly seats: the best-placed human teams (same rule as _finish)
                    T = st['teams']
                    ranked = sorted(st['place'].items(), key=lambda kv: (kv[1][0], T[int(kv[0])]['seed']))
                    st['seats'] = [int(i) for i, _ in ranked if T[int(i)]['uid']][:stop]
            return
        if ph['type'] == 'gsl':
            res = {(a, b): w for a, b, w in results}
            for gi, g in enumerate(ph['groups']):
                t = g['teams']
                if g['step'] == 0:
                    m1 = res[(t[0], t[3])]; m2 = res[(t[1], t[2])]
                    g['w'] = [m1, m2]; g['l'] = [t[3] if m1 == t[0] else t[0], t[2] if m2 == t[1] else t[1]]
                elif g['step'] == 1:
                    win = res[(g['w'][0], g['w'][1])]; wl = g['w'][1] if win == g['w'][0] else g['w'][0]
                    sv = res[(g['l'][0], g['l'][1])]; out = g['l'][1] if sv == g['l'][0] else g['l'][0]
                    g['first'] = win; g['dec'] = [wl, sv]
                    G = len(ph['groups'])
                    st['place'][str(out)] = [3 * G + 1, 4 * G]          # 13-16 (16 teams) / 25-32 (32 teams)
                elif g['step'] == 2:
                    sec = res[(g['dec'][0], g['dec'][1])]; third = g['dec'][1] if sec == g['dec'][0] else g['dec'][0]
                    g['second'] = sec
                    G = len(ph['groups'])
                    st['place'][str(third)] = [2 * G + 1, 3 * G]        # 9-12 / 17-24
                g['step'] += 1
            if all(g['step'] == 3 for g in ph['groups']):
                gs = ph['groups']
                count = len(gs)
                if count == 1:
                    field = [gs[0]['first'],gs[0]['second']]
                elif count & (count-1):
                    # Firsts get byes first. Assign opponents across groups in the unpadded draw.
                    draw_size = 1 << (2*count-1).bit_length()
                    byes = draw_size-2*count
                    firsts = [g['first'] for g in gs]
                    seconds = [g['second'] for g in gs]
                    shift = (byes+1) % count
                    second_seeds = list(reversed(seconds[shift:]+seconds[:shift]))
                    seeds = firsts+second_seeds
                    field = [seeds[s] if s<len(seeds) else None for s in _bracket_order(len(seeds))]
                else:
                    top = [x for a,b in zip(gs[::2],gs[1::2]) for x in (a['first'],b['second'])]
                    bottom = [x for a,b in zip(gs[::2],gs[1::2]) for x in (b['first'],a['second'])]
                    field = top + bottom
                st['phase'] = {'type':'se','alive':field}
                st['playoff_draw'] = field.copy()
            return
        if ph['type'] == 'swiss':
            for a, b, w in results:
                l = b if w == a else a
                ph['rec'][str(w)][0] += 1
                ph['rec'][str(l)][1] += 1
                ph['met'][str(a)].append(b)
                ph['met'][str(b)].append(a)
            if all(w >= 3 or l >= 3 for w, l in ph['rec'].values()):
                out = [int(i) for i, (w, l) in ph['rec'].items() if l >= 3]
                for i in out:  # 2-3 -> 9-11, 1-3 -> 12-14, 0-3 -> 15-16 (mod Major table)
                    w = ph['rec'][str(i)][0]
                    st['place'][str(i)] = {2: [9, 11], 1: [12, 14], 0: [15, 16]}[w]
                adv = sorted((int(i) for i, (w, l) in ph['rec'].items() if w >= 3),
                             key=lambda i: (ph['rec'][str(i)][1], st['teams'][i]['seed']))
                order = _bracket_order(len(adv))
                st['phase'] = {'type': 'se', 'alive': [adv[s] for s in order], 'swiss': ph['rec']}
        if ph['type'] == 'daily_swiss':
            swiss = st['swiss_state']
            rec, met, diff = swiss['rec'], swiss['met'], swiss['map_diff']
            current = st['rounds'][-1]
            for m in current['matches']:
                a, b, winner = m['a'], m['b'], m['winner']
                loser = b if winner == a else a
                rec[str(winner)][0] += 1
                rec[str(loser)][1] += 1
                met[str(a)].append(b)
                met[str(b)].append(a)
                margin = m['score'][0] - m['score'][1]
                diff[str(a)] += margin
                diff[str(b)] -= margin
            if (bye := current.get('bye')) is not None:
                swiss['byes'].append(bye)
                rec[str(bye)][0] += 1
            if st.get('format') == DAILY_FORMAT:
                if any(max(w, l) < 3 for w, l in rec.values()):
                    return
                rows = daily_swiss_standings(st)
                advancing = [r['team'] for r in rows if r['wins'] == 3]
                cut = len(advancing)
                for rank, row in enumerate((r for r in rows if r['losses'] == 3), cut + 1):
                    st['place'][str(row['team'])] = [rank, rank]
                order = _bracket_order(cut)
                alive = [advancing[s] if s < cut else None for s in order]
                st.update(playoff_size=cut, playoff_draw=alive.copy(), phase={'type': 'se', 'alive': alive})
            elif len(st['rounds']) == DAILY_SWISS_ROUNDS:
                ranked = [row['team'] for row in daily_swiss_standings(st)]
                cut = st['playoff_size']
                for rank, team in enumerate(ranked[cut:], cut+1):
                    st['place'][str(team)] = [rank,rank]
                st['phase'] = {'type': 'se', 'alive': [ranked[i] for i in _bracket_order(cut)]}

    # ------------------------------------------------------------------ playing (3D series, tourney3d.py)
    def _choose_reserves(self,db,gid,tid,st,now):
        """Commit the next round's substitutions with the bracket before starting its workers."""
        st.pop('reserve_teams',None)
        if not any(t.get('reserve') for t in st['teams']):
            return
        pairs=self._pairs(st) or ()
        first=sum(len(r['matches']) for r in st['rounds'])
        chosen=[]
        for index,(a,b,_) in enumerate(pairs,first):
            for side in (a,b):
                team=st['teams'][side]
                member=team.get('reserve')
                if member and reserves.use(db,gid,team['uid'],self.league.person(member['id']),f'cup:{tid}:{index}',now):
                    chosen.append(side)
        if chosen:
            st['reserve_teams']=chosen

    def _specs(self, gid, tid, st, at):
        """[(a, b, stage, spec)] of the next round's series, or None when the current phase is over."""
        pairs = self._pairs(st)
        if pairs is None:
            return None
        idx0 = sum(len(r['matches']) for r in st['rounds'])
        label = self._round_label(st, pairs)
        return [(a, b, stage, self._spec(gid, tid, st, a, b, stage, idx0 + i, label, at)) for i, (a, b, stage) in enumerate(pairs)]

    def _spec(self, gid, tid, st, a, b, stage, idx, label, at):
        """Everything the series needs; the result depends only on seed + rosters (fixed at check-in)."""
        ta, tb = st['teams'][a], st['teams'][b]
        def roster(side,team):
            if side not in st.get('reserve_teams',()):
                return team['roster'],team['power']
            player=team['reserve']
            roster=[player if p['role']==player['role'] else p for p in team['roster']]
            return roster,engine.roster_stars(roster)
        ra,pa=roster(a,ta)
        rb,pb=roster(b,tb)
        # Independent card pools: two human teams may field the same card; give side B's copy its own engine id.
        ids_a = {p['id'] for p in ra}
        rb = [_alias(p) if p['id'] in ids_a else p for p in rb]
        return {'gid': gid, 'tid': tid, 'idx': idx, 'a': a, 'b': b, 'now': at, 'engine': engine.VERSION,
                'team_powers': [pa,pb],
                'style_profiles':[ta.get('style_profile'),tb.get('style_profile')],
                'seed': tourney3d.series_seed(st['seed'], idx), 'names': [ta['name'], tb['name']], 'rosters': [ra,rb],
                'meta': {'tid': tid, 'event': st['name'], 'kind': st['kind'], 'tier': st['tier'], 'round': label, 'stage': stage, 'best_of': best_of(stage),
                         'idx': idx, 'uids': [ta['uid'] or '', tb['uid'] or ''], 'world': [ta['world'], tb['world']],
                         'seeds': [ta['seed'], tb['seed']]}}

    def _compute(self, gid, tid, st, at):
        """Start (or, with sync, run) the simulation of every series of the next round that is not staged yet.
        Never inside a transaction.  Returns True when the whole round is staged."""
        specs = self._specs(gid, tid, st, at)
        if not specs:
            return True
        with self.league.connect() as db:
            have = tourney3d.staged(db, tid)
        missing = [spec for _, _, _, spec in specs if have.get(spec['idx']) != tourney3d.spec_key(spec)]
        for spec in missing:
            if self.sync:
                tourney3d.run(self.league.connect, spec)
            else:
                self.runner.submit((tid, spec['idx']), spec)
        return self.sync or not missing

    def _round(self, db, tid, gid, kind, st, now):
        """Publish the next round (all series staged, caller holds the transaction); None when not all are staged."""
        specs = self._specs(gid, tid, st, now)
        if specs is None:
            return self._finish(db, tid, gid, kind, st, now)
        have = tourney3d.staged(db, tid)
        if any(have.get(spec['idx']) != tourney3d.spec_key(spec) for _, _, _, spec in specs):
            return None
        label = self._round_label(st, []) if not specs else specs[0][3]['meta']['round']
        played = []
        for a, b, stage, spec in specs:
            mid, s = tourney3d.publish(db, self.matches, spec, now)
            r = tourney3d.result(s)
            played.append({'a': a, 'b': b, 'stage': stage, 'best_of': spec['meta']['best_of'], 'winner': a if r['winner_side'] == 0 else b, 'score': r['score'],
                           'maps': r['maps'], 'mvp': r['mvp'], 'mvp_rating': r['mvp_rating'], 'mid': mid, 'engine': engine.VERSION})
        is_daily_swiss = st['phase']['type'] == 'daily_swiss'
        bye = _daily_pairings(st)[1] if is_daily_swiss else None
        round_data = {'label': label, 'at': now, 'matches': played}
        free = playoff_byes(st)
        if free:
            round_data['playoff_byes'] = free
        if bye is not None:
            round_data['bye'] = bye
        st['rounds'].append(round_data)
        if kind == 'fixture':
            daily_fixtures.finish(self, db, tid, gid, st, played, now)
            return []
        self._apply(st, [(m['a'], m['b'], m['winner']) for m in played])
        T = st['teams']
        lines = [f'【{st["name"]}】{label}']
        if free:
            lines.append('淘汰赛首轮轮空：' + '、'.join(T[i]['name'] for i in free))
        if bye is not None:
            lines.append(f'轮空：{T[bye]["name"]}（计 1 胜）。')
        if is_daily_swiss and st['phase']['type'] == 'se':
            advancing = daily_swiss_standings(st)[:st['playoff_size']]
            lines.append('晋级淘汰赛：' + '、'.join(T[r['team']]['name'] for r in advancing))
        for m in played:
            ma, mb = T[m['a']], T[m['b']]
            star = lambda t: '★' if t['uid'] else ''
            lines.append(f'{star(ma)}{ma["name"]} {m["score"][0]}:{m["score"][1]} {mb["name"]}{star(mb)}'
                         + ' · ' + ' '.join(f'{x["score"][0]}:{x["score"][1]}' for x in m['maps'])
                         + (f' · MVP {m["mvp"]}' if m['mvp'] else ''))
        replay = ('3D 回放：#联赛网页 → 赛事，点击对阵卡片（BO' + str(played[0]['best_of']) + ' #' + '、#'.join(str(m['mid']) for m in played) + '）。') if played else '本轮仅有轮空，无比赛回放。'
        lines.append(replay)
        short = [f'【{st["name"]}】{label} 战报', replay]
        if self.betting and st['kind'] != 'academy' and self.betting.hint(st):
            lines.append(self.betting.hint(st))
            short.append(self.betting.hint(st))
        done = self._pairs(st) is None
        if done:
            self._settle_vrs(db,tid,gid,st)
        card = _card(gid, tid, st, 'finished' if done else 'running', None if done else now + ROUND_GAP, now)
        card['grand_final'] = len(played) == 1 and played[0]['stage'] == 'GRAND_FINAL'
        if card['grand_final']:
            m = played[0]
            short = [f'【{st["name"]}】决赛战报  {T[m["a"]]["name"]} {m["score"][0]}:{m["score"][1]} {T[m["b"]]["name"]}',
                     f'冠军：{T[m["winner"]]["name"]} · 3D 回放 BO{m["best_of"]} #{m["mid"]}']
            lines.append(short[1])
        out = [(gid, _note('\n'.join(lines), '\n'.join(short), card))]
        if self.betting and kind != 'academy':
            out += self.betting.settle_round(db, gid, tid, st, [(spec['idx'], m['winner']) for (_, _, _, spec), m in zip(specs, played)],
                                             label, now)
        if self._pairs(st) is None:
            out += self._finish(db, tid, gid, kind, st, now)
        else:
            self._choose_reserves(db,gid,tid,st,now)
            db.execute('UPDATE cs_tourneys SET next_at=?,state=? WHERE id=?', (now + ROUND_GAP, json.dumps(st, ensure_ascii=False), tid))
        return out

    def _round_label(self, st, pairs):
        ph = st['phase']
        if ph['type'] == 'pairs':
            return '同档 BO3'
        if ph['type'] == 'gsl':
            step = ph['groups'][0]['step']
            return ['小组赛 首轮', '小组赛 胜者组/败者组', '小组赛 决胜局'][step]
        if ph['type'] in ('swiss','daily_swiss'):
            return f'瑞士轮 第 {len(st["rounds"]) + 1} 轮'
        if st['kind'] == 'qualifier':
            return f'预选赛 {len(ph["alive"])} 进 {len(ph["alive"]) // 2}'
        return STAGE_ZH.get(pairs[0][2], f'{len(ph["alive"])} 强')

    def _settle_vrs(self,db,tid,gid,st):
        start,=db.execute('SELECT start FROM cs_tourneys WHERE id=?',(tid,)).fetchone()
        paid={team['uid']:event_reward(st,i,*st['place'][str(i)])[0] for i,team in enumerate(st['teams']) if team['uid']}
        if st.get('payroll_support'):
            paid = placement_payouts(st)
        elif st.get('circuit') and st['kind'] in ('daily','challenger'):
            # Allocate the whole human-only pot, including when an AI wins the final.
            order = sorted((i for i,team in enumerate(st['teams']) if team['uid']),
                           key=lambda i:(st['place'][str(i)][0],st['teams'][i]['seed']))
            weights = _DAILY[:len(order)]
            total = sum(weights)
            for i in order:
                rank = st['place'][str(i)][0]
                before = sum(st['place'][str(j)][0]<rank for j in order)
                tied = sum(st['place'][str(j)][0]==rank for j in order)
                uid = st['teams'][i]['uid']
                paid[uid] = st['prize']*sum(weights[before:before+tied])//(total*tied)
            remainder = st['prize']-sum(paid.values())
            for i in order[:remainder]:
                paid[st['teams'][i]['uid']]+=1
        self._score_event(db,tid,gid,start,st,paid)
        share_prizes(st, paid)

    def _finish(self, db, tid, gid, kind, st, now):
        if db.execute('SELECT status FROM cs_tourneys WHERE id=?',(tid,)).fetchone()[0]=='finished':
            return []
        if not st.get('vrs_version'):
            self._settle_vrs(db,tid,gid,st)
        k = KINDS[kind]
        T = st['teams']
        day = _local(now).date().isoformat()
        lines = [f'【{st["name"]}】结束']
        ranked = sorted(st['place'].items(), key=lambda kv: (kv[1][0], T[int(kv[0])]['seed']))
        start = db.execute('SELECT start FROM cs_tourneys WHERE id=?', (tid,)).fetchone()[0]
        target = seat_target(kind,start)
        awards = {}
        if target:
            after = now
            if target == 'challenger':
                after = max(now,_local(start).replace(hour=23,minute=59,second=59).timestamp())
            when = next_start(target,after+61)
            cap = 4 if kind=='weekly' else 2
            direct = set(self._invites(db,gid,when,now,issue_tid=tid)) if kind=='challenger' else set()
            for i,(lo,hi) in ranked:
                uid = T[int(i)]['uid']
                if not uid or uid in direct or (kind=='weekly' and lo>4):
                    continue
                if db.execute('INSERT OR IGNORE INTO cs_tourney_qual VALUES(?,?,?,?,?)',(gid,uid,target,when,tid)).rowcount:
                    awards[i] = f' · 获得 {_when(when)} {KINDS[target]["name"]}门票，可提前报名，空位按资格补入'
                if len(awards)>=cap:
                    break
            st['seats'] = list(map(int,awards))
            st['seat_target'] = target
            st['seat_start'] = when
        for i, (lo, hi) in ranked:
            t = T[int(i)]
            prize, pts = event_reward(st, int(i), lo, hi)
            place = f'{lo}' if lo == hi else f'{lo}-{hi}'
            if t['uid']:
                uid = t['uid']
                extra = awards.get(i,'')
                if st.get('payroll_support'):
                    db.execute('INSERT OR IGNORE INTO league_payroll_qual VALUES(?,?,?)',(gid,uid,day))
                    extra += ' · 次日起 7 天主队首发工资每天最高补贴 40 万'
                if prize:
                    wallet_gid = academy.parent(gid)
                    ledger_kind = 'academy_prize' if kind == 'academy' else 'tourney'
                    self.league._account(db, wallet_gid, uid)
                    if db.execute('INSERT OR IGNORE INTO league_ledger(gid,uid,delta,kind,ref,created) VALUES(?,?,?,?,?,?)',
                                  (wallet_gid, uid, prize, ledger_kind, str(tid), now)).rowcount:
                        db.execute('UPDATE league_wallet SET balance=balance+? WHERE gid=? AND uid=?', (prize, wallet_gid, uid))
                extra += self._bonus(db, gid, uid, kind, lo, now)
                db.execute('INSERT OR REPLACE INTO cs_tourney_results VALUES(?,?,?,?,?,?,?,?,?)', (tid, gid, uid, kind, place, lo, prize, pts, day))
                inbox.record(db,gid,uid,'tourney_result',tid,st['name']+'已结束',
                             f'你的战队获得第 {place} 名，奖金 {_fmt_money(prize)}。{extra}','tourneys')
                lines.append(f'第{place}名 ★{t["name"]}' + (f' · 奖金 {_fmt_money(prize)}' if prize else '') + f' · 本届交手 {pts:+.2f} · 群 VRS {t["vrs_total"]:.2f}{extra}')
            elif lo <= 4:
                lines.append(f'第{place}名 {t["name"]}（真实战队）')
        if kind == 'major' or kind == 'weekly':
            champ = next((T[int(i)] for i, (lo, hi) in ranked if lo == 1), None)
            if champ and champ['uid']:
                lines.insert(1, f'冠军：{champ["name"]}' + ('（群友！）' if champ['uid'] else '（真实战队）'))
        db.execute("UPDATE cs_tourneys SET status='finished',next_at=NULL,state=? WHERE id=?", (json.dumps(st, ensure_ascii=False), tid))
        return [(gid, '\n'.join(lines))] + (self.betting.finish(db, gid, tid, st, now) if self.betting and kind != 'academy' else [])

    def _bonus(self, db, gid, uid, kind, place, now):
        def pity(field, value):
            db.execute(f'INSERT INTO league_gacha(gid,uid,since_a,since_s,total) VALUES(?,?,0,0,0) ON CONFLICT(gid,uid) DO NOTHING', (gid, uid))
            db.execute(f'UPDATE league_gacha SET {field}=max({field},?) WHERE gid=? AND uid=?', (value, gid, uid))
        if kind == 'daily' and place == 1:
            db.execute('INSERT INTO league_draw_bonus VALUES(?,?,2) ON CONFLICT(gid,uid) DO UPDATE SET n=n+2', (gid, uid))
            return ' · 抽卡券 +2'
        if kind == 'weekly' and place == 1:
            pity('since_a', eco.A_PITY - 1)
            return ' · 下一抽必出 A 以上'
        if kind == 'major' and place == 1:
            pity('since_s', self.league.s_pity_limit(db, gid, uid) - 1)
            return ' · 下一抽必出 S'
        if kind == 'major' and place == 2:
            pity('since_a', eco.A_PITY - 1)
            return ' · 下一抽必出 A 以上'
        return ''

    # ------------------------------------------------------------------ scheduler
    def tick(self, now=None):
        """Create due signups, start due tournaments, keep the next rounds computing and publish due rounds.
        Returns [(gid, announcement)]."""
        now = time.time() if now is None else now
        out = []
        with self.league.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            for gid, in db.execute('SELECT gid FROM league_groups').fetchall():
                self._ensure_schedule(db, gid, now)
            for gid, in db.execute('SELECT DISTINCT gid FROM academy_clubs'):
                self._ensure_schedule(db, academy.PREFIX + gid, now)
        # Tournaments to start (signup, due) and running ones.  Simulations run outside of any transaction; every
        # database step below is a short BEGIN IMMEDIATE transaction that re-checks the row it acts on.
        with self.league.connect() as db:
            rows = db.execute("SELECT id,gid,kind,start,status,next_at,state FROM cs_tourneys WHERE status='running' "
                              "OR status='signup' AND next_at<=? ORDER BY next_at", (now,)).fetchall()
        for tid, gid, kind, start, status, next_at, raw in rows:
            notes = []
            if status == 'signup':
                with self.league.connect() as db:
                    db.execute('BEGIN IMMEDIATE')
                    if db.execute('SELECT status FROM cs_tourneys WHERE id=?', (tid,)).fetchone()[0] != 'signup':
                        continue
                    notes = self._start(db, tid, gid, kind, start, now)
                    row = db.execute('SELECT status,next_at,state FROM cs_tourneys WHERE id=?', (tid,)).fetchone()
                if row[0] != 'running':
                    continue
                next_at, raw = row[1], row[2]
            st = json.loads(raw)
            notes.extend(self._advance(tid, gid, kind, next_at, raw, st, now))
            if kind == 'academy':
                continue  # The academy page has its own schedule and results.
            if notes and _can_broadcast(st['teams']):
                out.extend(notes)
            else:
                out.extend((g, note) for g, note in notes if getattr(note, 'card', None) and note.card.get('grand_final'))
        if now - self._pruned_at >= PRUNE_EVERY:
            self._pruned_at = now
            with self.league.connect() as db:
                db.execute('BEGIN IMMEDIATE')
                tourney3d.prune(db, self.matches, now)
        return out

    def _advance(self, tid, gid, kind, next_at, raw, st, now):
        """One running tournament: keep the next round computing; publish it when due and complete."""
        ready = len(st['rounds']) >= MAX_ROUNDS or self._compute(gid, tid, st, next_at)
        if next_at > now or not ready:
            return []
        with self.league.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT status,state FROM cs_tourneys WHERE id=?', (tid,)).fetchone()
            if row[0] != 'running' or row[1] != raw:
                return []                      # advanced meanwhile; the next tick works on the new state
            if len(st['rounds']) >= MAX_ROUNDS:
                return self._finish(db, tid, gid, kind, st, now)
            out = self._round(db, tid, gid, kind, st, now)
            if out is None:
                return []
            status, raw = db.execute('SELECT status,state FROM cs_tourneys WHERE id=?', (tid,)).fetchone()
        if status == 'running' and not self.sync:
            self._compute(gid, tid, json.loads(raw), now + ROUND_GAP)   # pre-compute the following round right away
        return out

    # ------------------------------------------------------------------ views
    def _bracket_text(self, db, gid, args, now):
        if args and args[0].lstrip('#').isdigit():
            row = db.execute('SELECT id,kind,status,state,start FROM cs_tourneys WHERE gid=? AND id=?', (gid, int(args[0].lstrip('#')))).fetchone()
        else:
            row = db.execute("SELECT id,kind,status,state,start FROM cs_tourneys WHERE gid=? AND status IN ('running','finished') ORDER BY (status='running') DESC,start DESC LIMIT 1", (gid,)).fetchone()
        if not row:
            return '还没有开打的赛事。#赛事 查看赛程。'
        tid, kind, status, raw, start = row
        st = json.loads(raw or '{}')
        if not st.get('teams'):
            if kind == 'fixture':
                return f'同档对阵 #{tid} 已撤销。#赛事 查看本档杯赛。'
            n = len(self._auto_entries(db, gid, kind, start))
            if status == 'signup' and kind in ORDER:
                cap = signup_limit(kind)
                count = f'{n}/{cap}' if cap else str(n)
                return f'{KINDS[kind]["name"]} #{tid} · {_when(start)} 开赛 · 已报名 {count} 队 · #报名 {KINDS[kind]["name"]}'
            return f'{KINDS[kind]["name"]} #{tid}：{_when(start)} 开赛，满阵容 {n} 人自动参赛（状态：{ {"signup": "报名中", "cancelled": "已取消"}.get(status, status)}）。'
        T = st['teams']
        lines = [f'【{st["name"]}】#{tid} · ' + {'running': '进行中', 'finished': '已结束'}.get(status, status)]
        cut = st.get('playoff_size')
        current_format = st.get('format') == DAILY_FORMAT
        if current_format:
            lines.append('瑞士轮 · 三胜晋级，三负淘汰' + (f' · {cut} 队晋级' if cut else ''))
        elif cut:
            lines.append(f'{DAILY_SWISS_ROUNDS} 轮瑞士 · 前 {cut} 名晋级')
        for r in st['rounds'][-3:]:
            scores = [f'{T[m["a"]]["name"]} {m["score"][0]}:{m["score"][1]} {T[m["b"]]["name"]}'
                      + (f'（#{m["mid"]}）' if m.get('mid') else '') for m in r['matches']]
            if (bye := r.get('bye')) is not None:
                scores.append(f'{T[bye]["name"]} 轮空（计 1 胜）')
            scores.extend(f'{T[i]["name"]} 淘汰赛首轮轮空' for i in r.get('playoff_byes', []))
            lines.append(r['label'] + '：' + '；'.join(scores))
        if status == 'running':
            pending = self._pending(st)
            if pending:
                nat = db.execute('SELECT next_at FROM cs_tourneys WHERE id=?', (tid,)).fetchone()[0]
                eta = f'（3D 模拟中，约 {_local(nat):%H:%M} 公布）' if nat and nat > now else '（3D 模拟中，算完即公布）'
                games = [f'{T[m["a"]]["name"]} vs {T[m["b"]]["name"]}' for m in pending['matches']]
                if (bye := pending.get('bye')) is not None:
                    games.append(f'{T[bye]["name"]} 轮空')
                games.extend(f'{T[i]["name"]} 淘汰赛首轮轮空' for i in pending.get('playoff_byes', []))
                lines.append(f'{pending["label"]}{eta}：' + '；'.join(games))
            ph = st['phase']
            if ph['type'] == 'swiss':
                lines.append('战绩：' + '，'.join(f'{T[int(i)]["name"]} {w}-{l}' for i, (w, l) in sorted(ph['rec'].items(), key=lambda kv: (-kv[1][0], kv[1][1]))))
        if current_format:
            rows = daily_swiss_standings(st)
            for title, group in [('已晋级', [r for r in rows if r['wins'] == 3]), ('继续比赛', [r for r in rows if max(r['wins'],r['losses']) < 3]), ('已淘汰', [r for r in rows if r['losses'] == 3])]:
                if group:
                    lines.append(title + '：' + '、'.join(f'{T[r["team"]]["name"]} {r["wins"]}-{r["losses"]}' for r in group))
        elif cut:
            complete = st['phase']['type'] != 'daily_swiss'
            label = '瑞士轮最终排名' if complete else '瑞士轮暂列排名'
            ranking = [f'{i + 1}. {T[r["team"]]["name"]} {r["wins"]}-{r["losses"]}'
                       for i, r in enumerate(daily_swiss_standings(st)[:cut])]
            lines.append(f'{label}（前 {cut}）：' + '；'.join(ranking))
        lines.append('完整对阵图与 3D 回放：#联赛网页 → 赛事，点击对阵卡片（括号内为比赛编号）。')
        nat = db.execute('SELECT next_at FROM cs_tourneys WHERE id=?', (tid,)).fetchone()[0]
        card = _card(gid, tid, st, status, nat if status == 'running' else None, now)
        mids = [str(m['mid']) for r in st['rounds'][-1:] for m in r['matches'] if m.get('mid')]
        short = lines[0] + ('\n最新一轮回放：比赛 #' + '、#'.join(mids) if mids else '') + '\n' + lines[-1]
        return _note('\n'.join(lines), short, card)

    def _pending(self, st):
        """The round being simulated now (pairings only - results stay hidden until the round is published)."""
        bye = None
        if (st.get('phase') or {}).get('type') == 'daily_swiss':
            games, bye = _daily_pairings(st)
            pairs = [(a, b, 'GROUP') for a, b in games]
        else:
            pairs = self._pairs(st) if st.get('phase') else None
        if not pairs and bye is None:
            return None
        pending = {'label': self._round_label(st, pairs),
                   'matches': [{'a': a, 'b': b, 'best_of': best_of(stage)} for a, b, stage in pairs]}
        if bye is not None:
            pending['bye'] = bye
        if free := playoff_byes(st):
            pending['playoff_byes'] = free
        return pending

    def academy_board(self, db, gid):
        scope = academy.PREFIX + gid
        signup = db.execute("SELECT min(start) FROM cs_tourneys WHERE gid=? AND kind='academy' AND status='signup'", (scope,)).fetchone()[0]
        upcoming = signup if signup is not None else next_start('academy', time.time() + 60)
        eligible = len(self._auto_entries(db, scope, 'academy', upcoming))
        size = event_size('academy', eligible) if eligible else 0
        maximum = size or ACADEMY_SIZES[-1]
        preview = dict(eligible=eligible, size=size, prize=event_prize('academy', size),
                       prize_bands=[(lo, min(hi, maximum), amount) for lo, hi, amount in ACADEMY_PRIZES if lo <= maximum])
        events = []
        for status, limit in (('running', -1), ('finished', 6)):
            rows = db.execute("""SELECT id, start, state FROM cs_tourneys
                WHERE gid=? AND kind='academy' AND status=? ORDER BY start DESC, id DESC LIMIT ?""", (scope, status, limit))
            for tid, start, raw in rows:
                state = json.loads(raw)
                teams = state['teams']
                placements = state.get('place', {}) if status == 'finished' else {}
                payouts = dict(db.execute('SELECT uid,prize FROM cs_tourney_results WHERE tid=? AND gid=?', (tid, scope))) if status == 'finished' else {}
                standings = [dict(name=team['name'], human=bool(team['uid']), place=placements.get(str(i)),
                                  prize=payouts.get(team['uid'])) for i, team in enumerate(teams)]
                if placements:
                    standings.sort(key=lambda team: (team['place'] or [len(teams) + 1])[0])
                rounds = []
                for played in state['rounds']:
                    rounds.append({'label': played['label'], 'matches': [
                        {'home': teams[m['a']]['name'], 'away': teams[m['b']]['name'], 'score': m['score'],
                         'best_of': m.get('best_of') or best_of(m.get('stage')),
                         'winner': 0 if m.get('winner') == m['a'] else 1 if m.get('winner') == m['b'] else None}
                        for m in played['matches']]})
                pending = self._pending(state) if status == 'running' else None
                if pending:
                    rounds.append({'label': pending['label'], 'pending': True, 'matches': [
                        {'home': teams[m['a']]['name'], 'away': teams[m['b']]['name'], 'best_of': m['best_of']}
                        for m in pending['matches']]})
                champion = next((team['name'] for team in standings if team['place'] and team['place'][0] == 1), None)
                events.append(dict(id=tid, start=start, status=status, name=state.get('name') or '青训杯',
                                   size=len(teams), prize=state.get('prize'), paid=sum(payouts.values()) if payouts else None,
                                   teams=standings, rounds=rounds, champion=champion))
        return {'next': upcoming, 'preview': preview, 'events': events}

    def public(self, gid, limit=40):
        now = time.time()
        with self.league.connect() as db:
            self._ensure_schedule(db, gid, now)
            rows = db.execute("SELECT id,kind,start,status,state FROM cs_tourneys WHERE gid=? AND status<>'cancelled' ORDER BY start DESC LIMIT ?", (gid, limit)).fetchall()
            out = []
            for tid, kind, start, status, raw in rows:
                st = json.loads(raw or '{}')
                entries = self._auto_entries(db, gid, kind, start) if status == 'signup' else [t['uid'] for t in st.get('teams', []) if t.get('uid')]
                teams = [{k: t.get(k) for k in ('name', 'uid', 'world', 'seed', 'power', 'rank','vrs_total','event_points')} for t in st.get('teams', [])]
                size = st.get('size') or len(teams) or event_size(kind, len(entries))
                out.append({'id': tid, 'kind': kind, 'name': st.get('name') or f'{KINDS[kind]["name"]} {_local(start):%m-%d}',
                            'tier': KINDS[kind]['tier'], 'start': start, 'status': status, 'prize': st.get('prize', event_prize(kind, size)),
                            'size': size, 'entries': entries, 'teams': teams, 'rounds': st.get('rounds', []),
                            'format': event_format(kind, st),
                            'place': st.get('place', {}), 'swiss': (st.get('phase') or {}).get('rec') or (st.get('phase') or {}).get('swiss'),
                            'pending': self._pending(st) if status == 'running' else None})
                if status=='signup' or st.get('circuit'):
                    out[-1].update(circuit=True,manual=kind in ORDER,signup_cap=signup_limit(kind),seats=st.get('seats',[]),seat_target=st.get('seat_target'),seat_start=st.get('seat_start'))
                    out[-1]['awards_weekly_seats'] = seat_target(kind,start)=='weekly'
                    if status=='signup':
                        out[-1]['entries'] = self._applications(db,gid,kind,start)
                        if kind in CIRCUIT_REWARDS:
                            out[-1]['prize'] = circuit_budget(kind,len(entries))
                            out[-1]['auto_fill'] = True
                            out[-1]['withdrawn'] = [u for u, in db.execute('SELECT uid FROM cs_tourney_withdrawals WHERE tid=?',(tid,))]
                        if kind=='fixture':
                            out[-1]['withdrawn'] = [u for u, in db.execute('SELECT uid FROM cs_tourney_withdrawals WHERE tid=?',(tid,))]
                        if kind=='qualifier':
                            out[-1]['weekly_applicants'] = self._weekly_full(db,gid,next_start('weekly',start))[0]
                if out[-1]['format'] == DAILY_FORMAT:
                    out[-1].update(signup_cap=DAILY_CAP, swiss_rounds=5, playoff_size=st.get('playoff_size'),
                                   swiss_standings=daily_swiss_standings(st) if st.get('swiss_state') else [])
                elif out[-1]['format'] == 'daily_swiss':
                    out[-1].update(playoff_size=st.get('playoff_size', daily_playoff_size(size)),
                                   swiss_rounds=DAILY_SWISS_ROUNDS,
                                   swiss_standings=daily_swiss_standings(st) if st.get('swiss_state') else [])
            standings=self._standings(db,gid,now)
            ranking=sorted(((u,r) for u,r in standings.items() if r['ranked']),key=lambda x:(-x[1]['rating'],x[0]))[:20]
            provisional=sorted(((u,r) for u,r in standings.items() if not r['ranked']),key=lambda x:(-x[1]['rating'],x[0]))
        known = {(t['kind'], t['start']) for t in out}
        upcoming = [u for u in calendar(now) if (u['kind'], u['start']) not in known]
        for u in upcoming:
            u.update(circuit=True,manual=u['kind'] in ORDER,signup_cap=signup_limit(u['kind']),format=KINDS[u['kind']]['fmt'],awards_weekly_seats=seat_target(u['kind'],u['start'])=='weekly')
            u['prize']=0
        return {'list': out, 'ranking': [{'uid':u,'points':round(r['rating'],2)} for u,r in ranking],
                'provisional':[{'uid':u,'points':round(r['rating'],2),'matches':r['matches'],'wins':r['wins']} for u,r in provisional],
                'upcoming': upcoming, 'now': now,
                'kinds': {k: {'name': v['name'], 'tier': v['tier'], 'size': v['size'], 'prize': 0 if k in CIRCUIT_REWARDS else v['prize'], 'fmt': v['fmt'],
                              'per_team': CIRCUIT_REWARDS[k][0] if k in CIRCUIT_REWARDS else None,
                              'open_hours': v['open_hours']} for k, v in KINDS.items() if k != 'fixture'}}


def calendar(now, days=14):
    """Scheduled starts of every kind in the next `days` days that have no tournament row yet (signup not open)."""
    out = []
    for kind in ORDER:
        k = KINDS[kind]
        t = now
        while True:
            start = next_start(kind, t)
            if start > now + days * 86400:
                break
            if start > now:
                out.append({'kind': kind, 'name': f'{k["name"]} {_local(start):%m-%d}', 'tier': k['tier'], 'start': start,
                            'status': 'scheduled', 'opens': start - k['open_hours'] * 3600, 'prize': k['prize'], 'size': k['size']})
            t = start + 120
    return sorted(out, key=lambda u: u['start'])


def _alias(p):
    from . import mod_ratings
    row = mod_ratings.get(p['id']) or {}
    return dict(p, id=p['id'] + '~2', world=True, birth=row.get('birth'), db_nick=row.get('db_nick'), country_en=row.get('country'))

