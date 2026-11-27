"""Review suspicious transfers and queue individual recommendations for a human administrator."""
import json
import re
import time
from statistics import median

from . import anti_alt

MODEL = 'dmit/gpt-6.2-sol'          # AstrBot provider id
MODE = 'review'
INTERVAL = 6 * 3600
MIN_CONFIDENCE = 0.95
PERSONAL_VALUE = 5_000_000
REVIEW_DAYS = 7
RETRY_GROWTH = 1.5                   # judge a ring again when its evidence grows by half
MAX_PER_GROUP, MAX_PER_RUN = 5, 15
BY = 'AI反作弊'
DAY = 86400

SCHEMA = [
    '''CREATE TABLE IF NOT EXISTS vac_log(id INTEGER PRIMARY KEY AUTOINCREMENT,gid TEXT NOT NULL,ring TEXT NOT NULL,uids TEXT NOT NULL,
       score REAL NOT NULL,verdict TEXT,confidence REAL,ban TEXT,reason TEXT,mode TEXT NOT NULL,applied TEXT,error TEXT,at REAL NOT NULL)''',
    '''CREATE TABLE IF NOT EXISTS vac_reviews(id INTEGER PRIMARY KEY,log_id INTEGER NOT NULL,gid TEXT NOT NULL,
       uid TEXT NOT NULL,status TEXT NOT NULL DEFAULT 'pending',decided_by TEXT,decided_at REAL)''',
    "CREATE UNIQUE INDEX IF NOT EXISTS vac_review_pending ON vac_reviews(gid,uid) WHERE status='pending'",
    'CREATE INDEX IF NOT EXISTS vac_log_ring ON vac_log(gid,ring)',
]

SYSTEM = '''你是一款 CS2 卡牌经理游戏（QQ 群玩法）的反作弊审核员，判断一组账号是不是“小号刷资产”。
游戏规则：每个新账号送 1000 万游戏币和若干免费抽卡；卡牌可以在群内市场挂牌、出价、求购交易。
小号刷资产的典型特征：账号新（几小时到几天）、几乎不打比赛、不上阵容，主要行为是用远高于参考价的价格买卡（把钱送给主号），
或用远低于参考价的价格卖卡（把卡送给主号）；多个新号的价值都流向同一个账号；多个账号在同一浏览器登录。
正常玩家也会有偏离参考价的交易（捡漏、急用钱、朋友间小额往来），同一宿舍 / 校园网共用网络也很常见。
正常挂牌底价、培养卡溢价、一次交易、同一网络或浏览器均不能单独作为冻结理由。请结合实际已完成对局和赛事记录；排位奖金次数不能代表游戏活跃度。ban 仅表示提交管理员审批。只有本人反复直接参与、大额单向转移且证据明确时才判 ban；拿不准判 watch；看起来正常判 clear。ban 名单只列应被冻结转会的账号
（通常是小号，以及明显在收集小号资产的主号）。
只输出一个 JSON 对象，不要输出其他文字：
{"verdict": "ban" | "watch" | "clear", "ban": ["A1", ...], "confidence": 0 到 1 的小数, "reason": "一两句中文理由"}'''


class BudgetUsed(Exception):
    """This run's MAX_PER_RUN model calls are used up."""


def init(db):
    for s in SCHEMA:
        db.execute(s)


def _w(v):
    return round(v / 10000, 1)          # money in 万


def ring_key(uids):
    return ','.join(sorted(uids))


def candidates(db, gid, tier_of, now):
    """Rings worth judging: [{key, uids, score, value, devices, findings}] strongest first, judged rings skipped."""
    fs = anti_alt.suspects(db, gid, tier_of, now)
    rings = anti_alt.clusters(fs)
    out, seen = [], set()
    for r in rings:
        uids = set(r['uids'])
        out.append({'uids': uids, 'value': r['value'], 'devices': r['devices']})
        seen |= uids
    for f in fs:                         # drains whose receivers are not in a ring yet
        if f['kind'] == 'drain' and not f['cleared'] and not set(f['uids']) <= seen:
            out.append({'uids': set(f['uids']), 'value': f['score'], 'devices': 0})
            seen |= set(f['uids'])
    res = []
    for c in out:
        frozen = {u for u in c['uids'] if anti_alt.frozen(db, gid, u)}
        if not c['uids'] - frozen:
            continue
        c['key'] = ring_key(c['uids'])
        c['score'] = c['value'] + c['devices'] * 1_000_000
        last = db.execute('SELECT score FROM vac_log WHERE gid=? AND ring=? AND error IS NULL ORDER BY id DESC LIMIT 1', (gid, c['key'])).fetchone()
        if last and c['score'] < last[0] * RETRY_GROWTH:
            continue
        c['findings'] = [f for f in fs if set(f['uids']) & c['uids']]
        res.append(c)
    res.sort(key=lambda c: -c['score'])
    return res[:MAX_PER_GROUP]


def evidence(db, gid, ring, tier_of, now):
    """Pseudonymized evidence (A1, A2...) and the alias -> uid map."""
    uids = sorted(ring['uids'])
    alias = {u: f'A{i + 1}' for i, u in enumerate(uids)}
    q = lambda sql, u: db.execute(sql, (gid, u)).fetchone()[0]
    accounts = []
    tables={n for n, in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    finished={}
    if 'cs_matches' in tables:
        for who,n in db.execute("""SELECT j.value,count(*) FROM cs_matches m,json_each(m.summary,'$.uids') j
                WHERE m.gid=? AND m.status='finished' AND j.value<>'' GROUP BY j.value""",(gid,)):
            finished[who]=n
    for u in uids:
        born = anti_alt.born(db, gid, u)
        accounts.append({
            'id': alias[u],
            'age_hours': round((now - born) / 3600) if born else None,
            'draws': q('SELECT count(*) FROM league_draw_log WHERE gid=? AND uid=?', u),
            'finished_matches': finished.get(u,0),
            'finished_tournaments': q('SELECT count(*) FROM cs_tourney_results WHERE gid=? AND uid=?',u) if 'cs_tourney_results' in tables else q("SELECT count(*) FROM league_ledger WHERE gid=? AND uid=? AND kind='tourney'",u),
            'ranked_games_paid': q("SELECT count(*) FROM league_ledger WHERE gid=? AND uid=? AND kind='match'", u),
            'lineup_slots': q('SELECT count(*) FROM league_lineup WHERE gid=? AND uid=?', u),
            'balance_wan': _w(q('SELECT coalesce(max(balance),0) FROM league_wallet WHERE gid=? AND uid=?', u)),
            'cards': q('SELECT coalesce(sum(qty),0) FROM league_inventory WHERE gid=? AND uid=?', u),
            'trades_total': db.execute('SELECT count(*) FROM league_trade_values WHERE gid=? AND (seller=? OR buyer=?)', (gid, u, u)).fetchone()[0],
            'already_frozen': bool(anti_alt.frozen(db, gid, u)),
        })
    ph = ','.join('?' * len(uids))
    trades = []
    since=now-REVIEW_DAYS*DAY
    cutoffs={u:max(since,db.execute("SELECT coalesce(max(at),0) FROM alt_log WHERE gid=? AND uid=? AND action='unfreeze'",(gid,u)).fetchone()[0],
                       db.execute("SELECT coalesce(max(decided_at),0) FROM vac_reviews WHERE gid=? AND uid=?",(gid,u)).fetchone()[0]) for u in uids}
    direct={u:[] for u in uids}
    samples={}
    # Confirmed cash sales and swaps both provide context. A swap's equivalent price is not cash.
    cash_rows=db.execute(f"""SELECT t.seller,t.buyer,t.pid,t.amount,t.created,CASE WHEN t.listing_id<0 THEN 'want' ELSE 'cash' END,
                EXISTS(SELECT 1 FROM copy_listings l JOIN copy_training ct ON ct.id=l.copy_id WHERE l.lid=t.listing_id)
                FROM league_trades t WHERE gid=? AND seller IN ({ph}) AND buyer IN ({ph}) AND created BETWEEN ? AND ?
                UNION ALL SELECT recipient,sender,wanted,equivalent,closed,'swap',0 FROM league_swaps
                WHERE gid=? AND recipient IN ({ph}) AND sender IN ({ph}) AND status='accepted' AND closed BETWEEN ? AND ?
                ORDER BY 5 DESC LIMIT 60""",(gid,*uids,*uids,since,now,gid,*uids,*uids,since,now)).fetchall()
    for seller,buyer,p,amount,created,kind,trained in reversed(cash_rows):
        t=tier_of(p); fair=anti_alt.FAIR[t];floor,ceiling=anti_alt.eco.PRICE_BAND[t]
        if p not in samples:
            comparable=db.execute(f"""SELECT amount,seller,buyer FROM league_trades WHERE gid=? AND pid=?
                AND created BETWEEN ? AND ? AND seller NOT IN ({ph}) AND buyer NOT IN ({ph})
                ORDER BY created DESC LIMIT 30""",(gid,p,now-30*DAY,now,*uids,*uids)).fetchall()
            samples[p]=median([x[0] for x in comparable]) if len({(x[1],x[2]) for x in comparable})>=3 else 0
        high=max(2.5*fair,ceiling*0.75,2*samples[p],anti_alt.high_limit(t,p))
        value=0
        if kind!='swap' and amount<floor:value=amount-floor
        elif kind=='cash' and not trained and amount>high:value=amount-high
        if value:
            for u,v in ((seller,value),(buyer,-value)):
                if created>cutoffs[u]:direct[u].append(v)
        trades.append({'seller':alias[seller],'buyer':alias[buyer],'card':p,'tier':t,'kind':kind,
                       'known_trained_copy':bool(trained),'price_wan':_w(amount),'floor_wan':_w(floor),
                       'reference_wan':_w(fair),'value_buyer_to_seller_wan':_w(value),'hours_ago':round((now-created)/3600,1)})
    for account,u in zip(accounts,uids):
        values=direct[u];net=sum(values)
        account['eligible_for_review']=abs(net)>=PERSONAL_VALUE and sum(v*net>0 for v in values)>=2
    shared = []
    for f in ring['findings']:
        if f['kind'] in ('device', 'network'):
            shared.append({'kind': '同一浏览器' if f['kind'] == 'device' else '同一网络（宿舍/校园网也可能）',
                           'accounts': [alias[u] for u in f['uids'] if u in alias]})
    return {'accounts': accounts, 'trades_inside_group': trades, 'shared_login': shared,
            'rules': {'starting_money_wan': 1000, 'reference_price_note': '换卡为折算总价。负数表示卖方向买方让利。S 级选手在市场上限内成交不计高价偏离。只建议审核 eligible_for_review 为真的账号。'}}, alias


def parse(text):
    m = re.search(r'\{.*\}', text or '', re.S)
    if not m:
        raise ValueError('模型没有返回 JSON')
    d = json.loads(m.group(0))
    v = str(d.get('verdict', '')).lower()
    if v not in ('ban', 'watch', 'clear'):
        raise ValueError(f'无效判定 {v!r}')
    conf = float(d.get('confidence', 0))
    ban = [str(x) for x in d.get('ban') or [] if isinstance(x, (str, int))]
    return {'verdict': v, 'confidence': max(0.0, min(1.0, conf)), 'ban': ban, 'reason': str(d.get('reason') or '')[:200]}


def shadow_score(db, gid, uid):
    """Highest ring score this account was judged in during the shadow run (2026-11-20), or None.  The user kept that
    batch unfrozen; a ring with new members is still judged, but a shadow-batch account is frozen only once the ring's
    evidence reaches RETRY_GROWTH x its old score."""
    row = db.execute("SELECT max(score) FROM vac_log WHERE gid=? AND mode='shadow' AND error IS NULL AND instr(uids, ?)>0",
                     (gid, json.dumps(str(uid)))).fetchone()
    return row[0] if row and row[0] is not None else None


def pending(db,gid):
    return [dict(id=i,uid=u,alias='A'+str(json.loads(us).index(u)+1),reason=r,confidence=c,at=t) for i,u,r,c,t,us in db.execute("""
        SELECT q.id,q.uid,l.reason,l.confidence,l.at,l.uids FROM vac_reviews q JOIN vac_log l ON l.id=q.log_id
        WHERE q.gid=? AND q.status='pending' ORDER BY q.id DESC""",(gid,))]


def decide(db,gid,review_id,admin,approve):
    if type(review_id) is not int or not 0<review_id<2**63:
        raise ValueError('审核编号无效。')
    row=db.execute("""SELECT q.uid,l.reason,l.at FROM vac_reviews q JOIN vac_log l ON l.id=q.log_id
        WHERE q.gid=? AND q.id=? AND q.status='pending'""",(gid,review_id)).fetchone()
    if not row:raise ValueError('这条建议已处理或不属于本群。')
    uid,reason,at=row
    if approve:
        if db.execute("SELECT 1 FROM alt_log WHERE gid=? AND uid=? AND action='unfreeze' AND at>=?",(gid,uid,at)).fetchone():
            raise ValueError('建议生成后该账号已被解冻，请驳回旧建议。')
        if not anti_alt.frozen(db,gid,uid):
            anti_alt.freeze(db,gid,uid,admin,'人工批准 AI 建议：'+reason)
    db.execute("UPDATE vac_reviews SET status=?,decided_by=?,decided_at=? WHERE id=?",
               ('approved' if approve else 'dismissed',admin,time.time(),review_id))


async def review_group(store, gid, ask, now=None, mode=None, lock=None):
    """Save review suggestions. Only an administrator can apply a freeze."""
    import asyncio
    mode = 'shadow' if mode=='shadow' else MODE
    now = now or time.time()

    def load():
        with store.connect() as db:
            init(db)
            out = []
            for r in candidates(db, gid, store.tier, now):
                ev, alias = evidence(db, gid, r, store.tier, now)
                out.append((r, ev, alias))
            return out
    notices = []
    for ring, ev, alias in await asyncio.to_thread(load):
        prompt = '请审核下面这组账号（JSON）：\n' + json.dumps(ev, ensure_ascii=False)
        verdict, error = None, None
        try:
            verdict = parse(await ask(SYSTEM, prompt))
        except BudgetUsed:
            break                        # this run's model budget is used up; the ring is judged next time
        except Exception as exc:
            error = f'{type(exc).__name__}: {exc}'[:200]
        back = {a: u for u, a in alias.items()}

        def save():
            with store.connect() as db:
                db.execute('BEGIN IMMEDIATE')
                log_id=db.execute('INSERT INTO vac_log(gid,ring,uids,score,verdict,confidence,ban,reason,mode,applied,error,at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)',
                    (gid,ring['key'],json.dumps(sorted(ring['uids'])),ring['score'],verdict and verdict['verdict'],verdict and verdict['confidence'],
                     json.dumps([back[a] for a in (verdict or {}).get('ban',[]) if a in back]),verdict and verdict['reason'],mode,'[]',error,now)).lastrowid
                if not verdict or mode=='shadow' or verdict['verdict']!='ban' or verdict['confidence']<MIN_CONFIDENCE:return
                eligible={a['id'] for a in ev['accounts'] if a['eligible_for_review']}
                for a in eligible.intersection(verdict['ban']):
                    u=back[a]
                    prior=shadow_score(db,gid,u)
                    if prior is not None and ring['score']<prior*RETRY_GROWTH:continue
                    if anti_alt.frozen(db,gid,u):continue
                    if db.execute("SELECT 1 FROM alt_log WHERE gid=? AND uid=? AND action='unfreeze' AND at>=?",(gid,u,now)).fetchone():continue
                    if db.execute('SELECT 1 FROM vac_reviews WHERE gid=? AND uid=? AND decided_at>=?',(gid,u,now)).fetchone():continue
                    db.execute('INSERT OR IGNORE INTO vac_reviews(log_id,gid,uid) VALUES(?,?,?)',(log_id,gid,u))
        if lock is not None:
            async with lock:
                await asyncio.to_thread(save)
        else:
            await asyncio.to_thread(save)
    return notices


async def run(store, ask, now=None, mode=None, lock=None):
    """One review of every group (at most MAX_PER_RUN model calls)."""
    import asyncio

    def groups():
        with store.connect() as db:
            return [g for g, in db.execute('SELECT gid FROM league_groups')]
    gids = await asyncio.to_thread(groups)
    calls = [0]

    async def counted(system, prompt):
        if calls[0] >= MAX_PER_RUN:
            raise BudgetUsed()
        calls[0] += 1
        return await ask(system, prompt)
    notices = []
    for gid in gids:
        if calls[0] >= MAX_PER_RUN:
            break
        notices += await review_group(store, gid, counted, now, mode, lock)
    return notices


def report(db, gid=None, limit=30):
    init(db)
    q = 'SELECT gid,uids,score,verdict,confidence,ban,reason,mode,applied,error,at FROM vac_log' + (' WHERE gid=?' if gid else '') + ' ORDER BY id DESC LIMIT ?'
    return [dict(zip(('gid', 'uids', 'score', 'verdict', 'confidence', 'ban', 'reason', 'mode', 'applied', 'error', 'at'), r))
            for r in db.execute(q, ((gid, limit) if gid else (limit,)))]
