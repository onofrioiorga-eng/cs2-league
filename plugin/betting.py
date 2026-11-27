"""群赛事竞猜（2026-11-17）：押注群赛事（每日杯 / 周赛预选赛 / 周赛 / 群 Major）的 BO3 对阵与冠军。

彩池制：同一盘口的押注组成奖池；赛果公布后押中者按押注比例分走输家的钱，系统只从输家那部分抽 RAKE（离开经济，
与付费抽卡、买断回收一样是资金回收口）。押中者至少拿回本金；无人押中或无人押对面时全额退还。
资金就是本群游戏资金（league_wallet），每笔进出写 league_ledger（kind=bet / bet_win / bet_refund，ref=注单号），
与抽卡、日薪、交易同一本账；报价冻结的钱不能拿来下注。

下注窗口：一轮对阵确定（开赛时 / 上一轮公布后）到这一轮公布为止，约 ROUND_GAP 秒。赛果在公布前已在后台算好但不
对外；下注与公布都在 BEGIN IMMEDIATE 事务里，以库里当前的赛事状态校验盘口，公布后的下注一定被拒。
冠军盘在第一轮公布前开放（预选赛前 4 名都晋级，不开冠军盘）。参赛队伍由开赛时的阵容快照自动比赛，
群友押自己或对手都影响不了结果，因此不限制押自己的比赛。
"""
import json
import math
import re
import time

from . import economy as eco
from .league import money, parse_money

RAKE = 0.05
MIN_STAKE = 10_000
MAX_STAKE = 2_000_000          # 单注上限
CHAMP = 'CHAMP'
KINDS_ZH = {'bet': '竞猜下注', 'bet_win': '竞猜派彩', 'bet_refund': '竞猜退款'}
HELP = f'''群赛事竞猜（用本群游戏资金，彩池制）
#竞猜：进行中赛事本轮对阵、奖池与即时赔率
#押注 场次 队名 金额：如 #押注 3 FURIA 50万（队名也可写 1/2 表示前者/后者）
#押注 冠军 队名 金额：冠军盘，第一轮公布前截止（预选赛不开）
#我的竞猜：未结算注单与竞猜盈亏；#竞猜榜：本群竞猜盈亏排行
规则：每轮公布前截止；赛果公布即自动派彩。押中者按比例分走输家奖池（抽 {RAKE:.0%}），至少拿回本金；
无人押中或无人押对面则全额退还。单注 {money(MIN_STAKE)}–{money(MAX_STAKE)}；报价冻结的资金不能下注。
下注会减少可用资金，注意留足上阵选手的日薪，资金不足会被自动解约。'''


class BetStore:
    def __init__(self, league, tourneys):
        self.league = league
        self.tourneys = tourneys
        with league.connect() as db:
            db.executescript('''
            CREATE TABLE IF NOT EXISTS cs_bets(id INTEGER PRIMARY KEY AUTOINCREMENT,gid TEXT NOT NULL,uid TEXT NOT NULL,
              tid INTEGER NOT NULL,market TEXT NOT NULL,pick INTEGER NOT NULL,stake INTEGER NOT NULL CHECK(stake>0),
              payout INTEGER,status TEXT NOT NULL DEFAULT 'open',created REAL NOT NULL,settled REAL);
            CREATE INDEX IF NOT EXISTS cs_bets_market ON cs_bets(tid,market,status);
            CREATE TABLE IF NOT EXISTS cs_bet_requests(gid TEXT,uid TEXT,request_id TEXT,bet_id INTEGER NOT NULL,PRIMARY KEY(gid,uid,request_id));
            CREATE INDEX IF NOT EXISTS cs_bets_user ON cs_bets(gid,uid,status);
            ''')

    # ------------------------------------------------------------------ markets
    def markets(self, st):
        """Open markets of a running tournament state: [{market, no, picks, label}]."""
        from .tournaments import MAX_ROUNDS
        if st.get('kind') == 'fixture':
            return []
        out = []
        pairs = self.tourneys._pairs(st) if st.get('phase') and len(st['rounds']) < MAX_ROUNDS else None
        if pairs:
            idx0 = sum(len(r['matches']) for r in st['rounds'])
            label = self.tourneys._round_label(st, pairs)
            for i, (a, b, _) in enumerate(pairs):
                out.append({'market': f'S{idx0 + i}', 'no': str(idx0 + i + 1), 'picks': [a, b], 'label': label})
        if not st['rounds'] and st['kind'] != 'qualifier':
            out.append({'market': CHAMP, 'no': '冠军', 'picks': list(range(len(st['teams']))), 'label': '冠军盘'})
        return out

    def _running(self, db, gid):
        return [(tid, json.loads(raw)) for tid, raw in db.execute(
            "SELECT id,state FROM cs_tourneys WHERE gid=? AND status='running' AND kind<>'fixture' ORDER BY start", (gid,))]

    @staticmethod
    def _pool(db, tid, market):
        return dict(db.execute("SELECT pick,sum(stake) FROM cs_bets WHERE tid=? AND market=? AND status='open' "
                               'GROUP BY pick', (tid, market)))

    @staticmethod
    def odds(total, mine):
        """彩池即时赔率（含本金）；只对输家奖池抽水。无人押或只有这一边有人押时为 None。"""
        if not mine or total == mine:
            return None
        return 1 + (total - mine) * (1 - RAKE) / mine

    @staticmethod
    def _team(t):
        return ('★' if t['uid'] else '') + t['name']

    def hint(self, st):
        """One line for tournament announcements while a market is open."""
        if not self.markets(st):
            return ''
        return '竞猜开放：#竞猜 查看赔率，#押注 场次 队名 金额（本轮公布前截止）'

    # ------------------------------------------------------------------ commands
    def command(self, gid, uid, text, now=None):
        now = time.time() if now is None else now
        gid, uid = str(gid), str(uid)
        parts = text.strip().removeprefix('#').split()
        cmd, args = parts[0], parts[1:]
        if cmd == '竞猜帮助' or (cmd == '竞猜' and args[:1] == ['帮助']):
            return HELP
        if cmd in ('押注', '下注'):
            return self.place(gid, uid, args, now)
        with self.league.connect() as db:
            if cmd == '我的竞猜':
                return self._mine(db, gid, uid)
            if cmd == '竞猜榜':
                return self._ranking(db, gid)
            return self._board(db, gid)

    def _board(self, db, gid):
        running = self._running(db, gid)
        if not running:
            return '现在没有进行中的群赛事。开赛后对阵一确定就能竞猜，#赛事 查看赛程，#竞猜 帮助 查看规则。'
        lines = []
        for tid, st in running:
            markets = self.markets(st)
            nat = db.execute('SELECT next_at FROM cs_tourneys WHERE id=?', (tid,)).fetchone()[0]
            due = eco.clock(nat) if nat else ''
            lines.append(f'【{st["name"]}】#{tid}' + (f' · 本轮约 {due}（北京时间）公布并截止' if nat and markets else ''))
            if not markets:
                lines.append('本轮对阵已全部截止，等待公布。')
            T = st['teams']
            for m in markets:
                pool = self._pool(db, tid, m['market'])
                total = sum(pool.values())
                if m['market'] == CHAMP:
                    hot = sorted(pool.items(), key=lambda kv: -kv[1])[:5]
                    cells = '；'.join(f'{self._team(T[p])} {money(v)}（赔{self._fmt(self.odds(total, v))}）' for p, v in hot)
                    lines.append(f'冠军盘 · 奖池 {money(total)}' + (f' · {cells}' if cells else ' · 还没人押')
                                 + '（#押注 冠军 队名 金额）')
                    continue
                a, b = (T[i] for i in m['picks'])
                pa, pb = pool.get(m['picks'][0], 0), pool.get(m['picks'][1], 0)
                lines.append(f'场次{m["no"]} {m["label"]}：{self._team(a)}（实力{a["power"]}）vs {self._team(b)}（实力{b["power"]}）'
                             f' · 奖池 {money(total)} · 赔率 {self._fmt(self.odds(total, pa))} / {self._fmt(self.odds(total, pb))}')
        prefix = '#押注 赛事编号-场次 队名 金额（多场赛事同时进行时）；' if len(running) > 1 else ''
        lines.append(prefix + '#押注 场次 队名 金额，如 #押注 3 1 50万；#竞猜 帮助 查看规则。')
        return '\n'.join(lines)

    @staticmethod
    def _fmt(value):
        return f'{value:.2f}' if value else '—'

    def place(self, gid, uid, args, now):
        if len(args) < 3:
            raise ValueError('用法：#押注 场次 队名 金额，如 #押注 3 FURIA 50万；#押注 冠军 队名 金额。#竞猜 查看场次。')
        code, pick_text, amount = args[0].lstrip('#'), ' '.join(args[1:-1]), parse_money(args[-1])
        if amount < MIN_STAKE or amount > MAX_STAKE:
            raise ValueError(f'单注金额 {money(MIN_STAKE)}–{money(MAX_STAKE)}。')
        want_tid, _, no = code.rpartition('-')
        if want_tid and not want_tid.isdigit():
            raise ValueError('场次写法：3、冠军，或 赛事编号-场次 如 12-3。')
        with self.league.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            running = self._running(db, gid)
            if not running:
                raise ValueError('现在没有进行中的群赛事。#赛事 查看赛程。')
            hits = [(tid, st, m) for tid, st in running if not want_tid or tid == int(want_tid)
                    for m in self.markets(st) if m['no'] == no]
            if not hits:
                raise ValueError(f'场次 {code} 不存在或已截止（每轮公布前截止）。#竞猜 查看可押注的对阵。')
            if len(hits) > 1:
                raise ValueError('有多场赛事同时进行，请写成 赛事编号-场次，如 #押注 ' + f'{hits[0][0]}-{no} 队名 金额。')
            tid, st, m = hits[0]
            pick = self._resolve(st, m, pick_text)
            bid,available=self._stake(db,gid,uid,tid,m['market'],pick,amount,now)
            pool = self._pool(db, tid, m['market'])
            total = sum(pool.values())
        T = st['teams']
        what = '冠军盘' if m['market'] == CHAMP else f'场次{m["no"]}（{self._team(T[m["picks"][0]])} vs {self._team(T[m["picks"][1]])}）'
        return (f'押注成功 #{bid}：{st["name"]} {what} 押 {self._team(T[pick])} {money(amount)}。\n'
                f'当前奖池 {money(total)}，此项即时赔率 {self._fmt(self.odds(total, pool[pick]))}（随下注变化，以公布时为准）；'
                f'可用资金 {money(available)}。')

    def _stake(self, db, gid, uid, tid, market, pick, amount, now):
        if type(amount) is not int or not MIN_STAKE <= amount <= MAX_STAKE:
            raise ValueError(f'单注金额 {money(MIN_STAKE)}–{money(MAX_STAKE)}。')
        self.league._account(db,gid,uid)
        balance,held=self.league._funds(db,gid,uid)
        if amount>balance-held:
            raise ValueError(f'可用资金不足，当前可用 {money(balance-held)}。')
        bid=db.execute('INSERT INTO cs_bets(gid,uid,tid,market,pick,stake,created) VALUES(?,?,?,?,?,?,?)',
                       (gid,uid,tid,market,pick,amount,now)).lastrowid
        db.execute('UPDATE league_wallet SET balance=balance-? WHERE gid=? AND uid=?',(amount,gid,uid))
        db.execute('INSERT INTO league_ledger(gid,uid,delta,kind,ref,created) VALUES(?,?,?,?,?,?)',
                   (gid,uid,-amount,'bet',str(bid),now))
        return bid,balance-held-amount

    def web_place(self, db, gid, uid, body):
        """Caller holds the same write lock used for publishing results and settling bets."""
        tid,code,pick=body.get('tid'),body.get('market'),body.get('pick')
        key,amount=body.get('request_id'),body.get('stake')
        if (type(tid) is not int or not 0<tid<2**63 or type(pick) is not int or not 0<=pick<2**31
                or not isinstance(code,str) or not re.fullmatch(r'CHAMP|S[0-9]{1,8}',code)):
            raise ValueError('请选择有效的赛事、场次和队伍。')
        if not isinstance(key,str) or not re.fullmatch(r'[A-Za-z0-9-]{16,64}',key):
            raise ValueError('注单请求编号无效，请刷新。')
        if type(amount) is not int or not MIN_STAKE<=amount<=MAX_STAKE:
            raise ValueError(f'单注金额 {money(MIN_STAKE)}–{money(MAX_STAKE)}。')
        old=db.execute("""SELECT b.id,b.tid,b.market,b.pick,b.stake FROM cs_bet_requests r JOIN cs_bets b ON b.id=r.bet_id
            WHERE r.gid=? AND r.uid=? AND r.request_id=?""",(gid,uid,key)).fetchone()
        if old:
            if tuple(old[1:])!=(tid,code,pick,amount):raise ValueError('这次请求对应另一张注单，请重新选择。')
            return {'id':old[0]}
        row=db.execute("SELECT state FROM cs_tourneys WHERE id=? AND gid=? AND status='running'",(tid,gid)).fetchone()
        if not row or not any(m['market']==code and pick in m['picks'] for m in self.markets(json.loads(row[0]))):
            raise ValueError('该场次已截止或队伍不在此盘口，请刷新。')
        bid,_=self._stake(db,gid,uid,tid,code,pick,amount,time.time())
        db.execute('INSERT INTO cs_bet_requests VALUES(?,?,?,?)',(gid,uid,key,bid))
        return {'id':bid}

    def web_view(self, db, gid, uid=None):
        from .tournaments import KINDS
        events=[]
        for tid,raw,due in db.execute("SELECT id,state,next_at FROM cs_tourneys WHERE gid=? AND status='running' AND kind<>'fixture' ORDER BY start,id",(gid,)):
            st=json.loads(raw)
            pools={}
            for code,pick,stake in db.execute("SELECT market,pick,sum(stake) FROM cs_bets WHERE tid=? AND status='open' GROUP BY market,pick",(tid,)):
                pools.setdefault(code,{})[pick]=stake
            markets=[]
            for m in self.markets(st):
                pool=pools.get(m['market'],{});total=sum(pool.values())
                options=[{'id':i,'name':st['teams'][i]['name'],'pool':pool.get(i,0),'odds':self.odds(total,pool.get(i,0))} for i in m['picks']]
                markets.append(dict(code=m['market'],no=m['no'],label=m['label'],pool=total,options=options))
            events.append(dict(id=tid,name=st['name'],due=due,markets=markets))
        upcoming=[dict(id=i,name=KINDS[k]['name'],start=start) for i,k,start in db.execute(
            "SELECT id,kind,start FROM cs_tourneys WHERE gid=? AND status='signup' AND kind<>'fixture' ORDER BY start,id LIMIT 3",(gid,))]
        ranking=[dict(name=self.tourneys._name(db,gid,u),net=net,count=n) for u,net,n in self._rank_rows(db,gid)]
        mine=None
        if uid:
            balance,held=self.league._funds(db,gid,uid)
            net,count=db.execute("SELECT coalesce(sum(payout-stake),0),count(*) FROM cs_bets WHERE gid=? AND uid=? AND status<>'open'",(gid,uid)).fetchone()
            fields='id,tid,market,pick,stake,status,payout'
            history=list(db.execute(f"SELECT {fields} FROM cs_bets WHERE gid=? AND uid=? AND status='open' ORDER BY id DESC",(gid,uid)))
            history.extend(db.execute(f"SELECT {fields} FROM cs_bets WHERE gid=? AND uid=? AND status<>'open' ORDER BY settled DESC,id DESC LIMIT 20",(gid,uid)))
            teams={}
            tickets=[]
            for bid,tid,market,pick,stake,status,payout in history:
                if tid not in teams:
                    t=db.execute("""SELECT json_extract(state,'$.name'),json_extract(state,'$.teams') FROM cs_tourneys WHERE gid=? AND id=?""",(gid,tid)).fetchone()
                    teams[tid]=(t[0] or f'赛事 #{tid}',[x['name'] for x in json.loads(t[1] or '[]')]) if t else (f'赛事 #{tid}',[])
                event,names=teams[tid]
                tickets.append(dict(id=bid,event=event,market=market,pick=names[pick] if 0<=pick<len(names) else '队伍',stake=stake,status=status,payout=payout))
            mine=dict(uid=uid,available=balance-held,net=net,count=count,tickets=tickets)
        return dict(events=events,upcoming=upcoming,ranking=ranking,mine=mine,minimum=MIN_STAKE,maximum=MAX_STAKE,rake=RAKE)

    def _resolve(self, st, market, text):
        word = text.strip().casefold()
        picks = market['picks']
        if market['market'] != CHAMP and word in ('1', '2', 'a', 'b'):
            return picks[0 if word in ('1', 'a') else 1]
        names = {i: st['teams'][i]['name'].casefold() for i in picks}
        hits = [i for i, n in names.items() if n == word] or [i for i, n in names.items() if word and word in n]
        if len(hits) != 1:
            if market['market'] == CHAMP:
                raise ValueError('没找到唯一匹配的参赛队伍，请写完整队名（#对阵 查看参赛队伍）。')
            a, b = (st['teams'][i]['name'] for i in picks)
            raise ValueError(f'请写 {a} 或 {b}（也可写 1 / 2）。')
        return hits[0]

    def _mine(self, db, gid, uid):
        rows = db.execute("SELECT b.id,b.tid,b.market,b.pick,b.stake,t.state FROM cs_bets b JOIN cs_tourneys t ON t.id=b.tid "
                          "WHERE b.gid=? AND b.uid=? AND b.status='open' ORDER BY b.id", (gid, uid)).fetchall()
        net, n = db.execute("SELECT coalesce(sum(payout-stake),0),count(*) FROM cs_bets WHERE gid=? AND uid=? AND status<>'open'",
                            (gid, uid)).fetchone()
        lines = [f'竞猜累计盈亏 {"+" if net > 0 else ""}{money(net)}（已结算 {n} 注）']
        for bid, tid, market, pick, stake, raw in rows:
            st = json.loads(raw)
            where = '冠军盘' if market == CHAMP else f'场次{int(market[1:]) + 1}'
            lines.append(f'#{bid} {st.get("name", tid)} {where} 押 {self._team(st["teams"][pick])} {money(stake)}（待结算）')
        if not rows:
            lines.append('没有待结算的注单。#竞猜 查看可押注的对阵。')
        return '\n'.join(lines)

    @staticmethod
    def _rank_rows(db,gid):
        return db.execute("SELECT uid,sum(payout-stake) AS net,count(*) FROM cs_bets WHERE gid=? AND status<>'open' "
                          'GROUP BY uid ORDER BY net DESC,uid LIMIT 15', (gid,)).fetchall()

    def _ranking(self, db, gid):
        rows=self._rank_rows(db,gid)
        if not rows:
            return '本群还没有已结算的竞猜。#竞猜 查看可押注的对阵。'
        return '竞猜盈亏榜\n' + '\n'.join(f'{i}. {self.tourneys._name(db, gid, u)} {"+" if v > 0 else ""}{money(v)}（{c} 注）'
                                         for i, (u, v, c) in enumerate(rows, 1))

    # ------------------------------------------------------------------ settlement (inside the publication transaction)
    def settle_round(self, db, gid, tid, st, results, label, now):
        """results: [(series idx, winner team index)] of the round just published.  Returns [(gid, text)]."""
        T = st['teams']
        lines, net = [], {}
        for idx, winner in results:
            s = self._settle(db, tid, f'S{idx}', {winner}, now)
            if s:
                lines.append(f'场次{idx + 1} {self._team(T[winner])} 胜 · 奖池 {money(s["total"])}'
                             + ('（无人对赌，已退还）' if s['refund'] else f' · 押中 {s["hit"]} 人'))
                for u, d in s['net'].items():
                    net[u] = net.get(u, 0) + d
        if not lines:
            return []
        return [(gid, '\n'.join([f'【竞猜结算】{st["name"]} {label}'] + lines + self._winners(db, gid, net)))]

    def finish(self, db, gid, tid, st, now):
        """Tournament over: settle the champion market, refund anything still open (MAX_ROUNDS cut)."""
        out = []
        champs = {int(i) for i, (lo, hi) in st['place'].items() if lo == 1 and hi == 1}
        if len(champs) == 1:
            s = self._settle(db, tid, CHAMP, champs, now)
            if s:
                champ = st['teams'][next(iter(champs))]
                head = f'【竞猜结算】{st["name"]} 冠军盘：{self._team(champ)} 夺冠 · 奖池 {money(s["total"])}'
                out.append((gid, '\n'.join([head + ('（无人押中或无人对赌，已退还）' if s['refund'] else f' · 押中 {s["hit"]} 人')]
                                           + self._winners(db, gid, s['net']))))
        refunded = 0
        for market, in db.execute("SELECT DISTINCT market FROM cs_bets WHERE tid=? AND status='open'", (tid,)).fetchall():
            refunded += self._settle(db, tid, market, set(), now, force_refund=True)['total']
        if refunded:
            out.append((gid, f'【竞猜】{st["name"]} 结束，未开赛的盘口已退还 {money(refunded)}。'))
        return out

    def _winners(self, db, gid, net):
        won = sorted(((d, u) for u, d in net.items() if d > 0), reverse=True)[:8]
        return ['赢家：' + '，'.join(f'{self.tourneys._name(db, gid, u)} +{money(d)}' for d, u in won)] if won else []

    def _settle(self, db, tid, market, winners, now, force_refund=False):
        bets = db.execute("SELECT id,gid,uid,pick,stake FROM cs_bets WHERE tid=? AND market=? AND status='open' ORDER BY id",
                          (tid, market)).fetchall()
        if not bets:
            return None
        total = sum(b[4] for b in bets)
        hit = sum(b[4] for b in bets if b[3] in winners)
        refund = force_refund or hit in (0, total)
        prize = 0 if refund else (total - hit) * (1 - RAKE)
        net = {}
        for bid, gid, uid, pick, stake in bets:
            if refund:
                status, payout = 'refund', stake
            elif pick in winners:
                status, payout = 'won', stake + math.floor(prize * stake / hit)
            else:
                status, payout = 'lost', 0
            if not db.execute("UPDATE cs_bets SET status=?,payout=?,settled=? WHERE id=? AND status='open'",
                              (status, payout, now, bid)).rowcount:
                continue
            if payout and db.execute('INSERT OR IGNORE INTO league_ledger(gid,uid,delta,kind,ref,created) VALUES(?,?,?,?,?,?)',
                                     (gid, uid, payout, 'bet_refund' if refund else 'bet_win', str(bid), now)).rowcount:
                db.execute('UPDATE league_wallet SET balance=balance+? WHERE gid=? AND uid=?', (payout, gid, uid))
            net[uid] = net.get(uid, 0) + payout - stake
        return {'total': total, 'refund': refund, 'net': net,
                'hit': len({b[2] for b in bets if b[3] in winners}) if not refund else 0}
