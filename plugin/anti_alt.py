"""小号反作弊 (2026-11-20): automatic trade limits + suspect list for AstrBot admins.

Value moved by one trade: only the part of the price outside a tolerance zone around a reference value.  Reference =
the geometric middle of the tier's price band (eco.PRICE_BAND): S ~490万, A ~141万, B ~42万, C ~12万, L ~949万.  Prices
between 0.5x and 2x of it move nothing (up to the market ceiling for S players); above 2x the excess is value the buyer hands the seller, below 0.5x the gap is
value the seller hands the buyer.  The game's money comes from the 10M starting cash, so an alt account works by
moving that value to a main account.

Automatic limits (every manager, checked inside the trade transaction by league.py):
* frozen accounts (an admin froze them) cannot trade at all;
* between the same two managers the one-way value moved in PAIR_DAYS may not pass PAIR_CAP;
* an account in its first NEW_DAYS days may not give away more than NEW_CAP in value in total.
Suspects (admin page / group command, nothing automatic):
* pair     - two managers whose all-time trades moved >= FLAG_PAIR one way (>= FLAG_RATIO of all value between them);
* drain    - an account that gave away >= FLAG_DRAIN in its first FLAG_DRAIN_DAYS days;
* device   - two or more managers of a group logged in to the web page from the same browser (strong);
* network  - two or more managers of a group seen on the same IP within SEEN_DAYS (weak: dorms / campus NAT).
IPs and browser ids are stored only as salted hashes.  An admin can freeze / unfreeze an account and mark a suspect
as checked; a checked suspect comes back when its evidence grows by half again.
"""
import hashlib
import json
import secrets
import time

from . import coaches, economy as eco

FAIR = {t: round((lo * hi) ** 0.5) for t, (lo, hi) in eco.PRICE_BAND.items()}   # reference value per tier
LOW, HIGH = 0.5, 2.0               # tolerance zone around it
PAIR_DAYS, PAIR_CAP = 7, 4_000_000
NEW_DAYS, NEW_CAP = 3, 2_500_000
FLAG_PAIR, FLAG_RATIO = 2_000_000, 0.8
FLAG_DRAIN, FLAG_DRAIN_DAYS = 3_000_000, 7
SEEN_DAYS = 7
NET_MAX = 6                        # more managers than this on one IP = a proxy, not one person
DAY = 86400

SCHEMA = '''
CREATE TABLE IF NOT EXISTS alt_meta(k TEXT PRIMARY KEY,v TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS alt_seen(gid TEXT,uid TEXT,kind TEXT,h TEXT,first REAL NOT NULL,last REAL NOT NULL,n INTEGER NOT NULL DEFAULT 1,PRIMARY KEY(gid,uid,kind,h));
CREATE INDEX IF NOT EXISTS alt_seen_h ON alt_seen(gid,kind,h);
CREATE TABLE IF NOT EXISTS alt_freeze(gid TEXT,uid TEXT,by TEXT,reason TEXT,at REAL NOT NULL,PRIMARY KEY(gid,uid));
CREATE TABLE IF NOT EXISTS alt_clear(gid TEXT,key TEXT,by TEXT,score REAL NOT NULL,at REAL NOT NULL,PRIMARY KEY(gid,key));
CREATE TABLE IF NOT EXISTS alt_log(id INTEGER PRIMARY KEY AUTOINCREMENT,gid TEXT,uid TEXT,action TEXT,detail TEXT,by TEXT,at REAL NOT NULL);
'''


def init(db):
    # one statement at a time: executescript would COMMIT an open trade transaction first
    for stmt in SCHEMA.split(';'):
        if stmt.strip():
            db.execute(stmt)


def _ready(db):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='alt_seen'").fetchone():
        init(db)


def money(v):
    v = int(round(v))
    return f'{v / 10000:g}万' if abs(v) >= 10000 else str(v)


# ---- fingerprints (league_web: page loads with a manager login)
def _salt(db):
    row = db.execute("SELECT v FROM alt_meta WHERE k='salt'").fetchone()
    if row:
        return row[0]
    s = secrets.token_hex(16)
    db.execute("INSERT OR IGNORE INTO alt_meta VALUES('salt',?)", (s,))
    return db.execute("SELECT v FROM alt_meta WHERE k='salt'").fetchone()[0]


def record(db, gid, uid, ip=None, device=None, now=None):
    """Remember that this manager used this IP / browser id (salted hashes only)."""
    _ready(db)
    now = now or time.time()
    salt = _salt(db)
    for kind, raw in (('ip', ip), ('dev', device)):
        raw = str(raw or '').strip()[:100]
        if not raw or (kind == 'dev' and len(raw) < 16):
            continue
        h = hashlib.sha256((salt + kind + raw).encode()).hexdigest()[:20]
        db.execute('INSERT INTO alt_seen(gid,uid,kind,h,first,last) VALUES(?,?,?,?,?,?) '
                   'ON CONFLICT(gid,uid,kind,h) DO UPDATE SET last=excluded.last,n=n+1', (gid, uid, kind, h, now, now))


# ---- trade limits (league.py, inside the trade transaction)
def frozen(db, gid, uid):
    _ready(db)
    return db.execute('SELECT reason,at FROM alt_freeze WHERE gid=? AND uid=?', (gid, uid)).fetchone()


def check_active(db, gid, uid):
    """Frozen accounts cannot list, bid, post a want, accept or sell."""
    if frozen(db, gid, uid):
        raise ValueError('你的账号因疑似小号交易已被管理员冻结转会功能。如有疑问请联系管理员。')


def born(db, gid, uid):
    row = db.execute("SELECT min(created) FROM league_ledger WHERE gid=? AND uid=? AND kind='initial'", (gid, uid)).fetchone()
    return row[0] if row and row[0] else None


def high_limit(tier, pid):
    if tier == 'S' and pid is not None and pid not in coaches.BY_ID:
        return eco.PRICE_BAND['S'][1]
    return HIGH * FAIR.get(tier, FAIR['C'])


def moved(tier, amount, pid=None):
    """Value the buyer hands the seller with this trade (negative: the seller hands it to the buyer); 0 inside the zone."""
    fair = FAIR.get(tier, FAIR['C'])
    upper = high_limit(tier, pid)
    if amount > upper:
        return amount - upper
    if amount < LOW * fair:
        return amount - LOW * fair
    return 0


def _pair_trades(db, gid, a, b, since=0):
    return db.execute('SELECT seller,buyer,pid,amount,created FROM league_trade_values WHERE gid=? AND created>=? AND '
                      '((seller=? AND buyer=?) OR (seller=? AND buyer=?))', (gid, since, a, b, b, a)).fetchall()


def _given(rows, uid, tier_of):
    """Value `uid` gave away in these trades (only the trades where it was the giving side)."""
    out = 0
    for seller, buyer, pid, amount, _ in rows:
        v = moved(tier_of(pid), amount, pid)
        if v > 0 and buyer == uid:
            out += v
        elif v < 0 and seller == uid:
            out -= v
    return out


def check_trade(db, gid, seller, buyer, pid, amount, tier_of, now=None):
    """Raise ValueError (Chinese, shown to the manager) when this trade breaks a limit.  Call before inserting it."""
    _ready(db)
    now = now or time.time()
    for uid in (seller, buyer):
        if frozen(db, gid, uid):
            raise ValueError('交易一方的账号已被管理员冻结转会功能，这笔交易不能成交。')
    tier = tier_of(pid)
    v = moved(tier, amount, pid)
    if not v:
        return
    # 1. the same two managers: one-way value in the last PAIR_DAYS
    net = 0   # value seller has received from buyer (buyer -> seller positive)
    for s, b, p, a, _ in _pair_trades(db, gid, seller, buyer, now - PAIR_DAYS * DAY):
        x = moved(tier_of(p), a, p)
        net += x if s == seller else -x
    if abs(net + v) > PAIR_CAP and abs(net + v) > abs(net):
        raise ValueError(f'你们两人之间 {PAIR_DAYS} 天内的交易价格偏离参考价过多（单向转移价值上限 {money(PAIR_CAP)}）。'
                         f'这张卡按 {money(LOW * FAIR[tier])} 至 {money(high_limit(tier,pid))} 成交不计偏离。')
    # 2. a new account may not give away more than NEW_CAP in its first NEW_DAYS days
    giver = buyer if v > 0 else seller
    t0 = born(db, gid, giver)
    if t0 and now - t0 < NEW_DAYS * DAY:
        rows = db.execute('SELECT seller,buyer,pid,amount,created FROM league_trade_values WHERE gid=? AND created>=? AND (seller=? OR buyer=?)',
                          (gid, t0, giver, giver)).fetchall()
        if _given(rows, giver, tier_of) + abs(v) > NEW_CAP:
            left = (t0 + NEW_DAYS * DAY - now) / 3600
            raise ValueError(f'新账号注册后 {NEW_DAYS} 天内，按偏离参考价的价格最多给出 {money(NEW_CAP)} 的价值'
                             f'（这笔交易中{"买方出价偏高" if v > 0 else "卖方要价偏低"}，该账号还有约 {left:.0f} 小时满 {NEW_DAYS} 天）。请按接近参考价的价格交易。')


# ---- suspects (admin page / command)
def suspects(db, gid, tier_of, now=None):
    """All suspect findings of a group, strongest first: [{key, kind, uids, score, text, cleared}]."""
    _ready(db)
    now = now or time.time()
    out = []
    trades = db.execute('SELECT seller,buyer,pid,amount,created FROM league_trade_values WHERE gid=?', (gid,)).fetchall()
    pairs = {}
    for s, b, p, a, c in trades:
        k = tuple(sorted((s, b)))
        x = moved(tier_of(p), a, p)
        d = pairs.setdefault(k, [0, 0, 0, 0])   # net value to k[0], total |value|, trades, last
        d[0] += x if s == k[0] else -x
        d[1] += abs(x)
        d[2] += 1
        d[3] = max(d[3], c)
    for (a, b), (net, tot, n, last) in pairs.items():
        if abs(net) >= FLAG_PAIR and tot and abs(net) / tot >= FLAG_RATIO:
            gets, gives = (a, b) if net > 0 else (b, a)
            out.append({'key': f'pair:{a}|{b}', 'kind': 'pair', 'uids': [gives, gets], 'score': abs(net),
                        'text': f'{n} 笔交易，单向转移价值 {money(abs(net))}（占两人间全部偏离价值的 {abs(net) / tot:.0%}）', 'last': last})
    seen_born = {u: t for u, t in db.execute("SELECT uid,min(created) FROM league_ledger WHERE gid=? AND kind='initial' GROUP BY uid", (gid,))}
    by_uid = {}
    for row in trades:
        by_uid.setdefault(row[0], []).append(row)
        by_uid.setdefault(row[1], []).append(row)
    for uid, rows in by_uid.items():
        t0 = seen_born.get(uid)
        if not t0:
            continue
        early = [r for r in rows if r[4] < t0 + FLAG_DRAIN_DAYS * DAY]
        g = _given(early, uid, tier_of)
        if g >= FLAG_DRAIN:
            to = set()
            for seller,buyer,pid,amount,_ in early:
                v = moved(tier_of(pid),amount,pid)
                if v > 0 and buyer == uid:to.add(seller)
                elif v < 0 and seller == uid:to.add(buyer)
            out.append({'key': f'drain:{uid}', 'kind': 'drain', 'uids': [uid] + sorted(to)[:5], 'score': g,
                        'text': f'注册 {FLAG_DRAIN_DAYS} 天内转出价值 {money(g)}（初始资金 1000万）', 'last': max(r[4] for r in early)})
    for kind, label, window in (('dev', 'device', None), ('ip', 'network', SEEN_DAYS)):
        q = 'SELECT h,group_concat(DISTINCT uid),count(DISTINCT uid),max(last) FROM alt_seen WHERE gid=? AND kind=?'
        args = [gid, kind]
        if window:
            q += ' AND last>=?'
            args.append(now - window * DAY)
        members = db.execute('SELECT count(*) FROM league_members WHERE gid=? AND coalesce(active,1)<>0', (gid,)).fetchone()[0]
        for h, uids, n, last in db.execute(q + ' GROUP BY h HAVING count(DISTINCT uid)>=2', args).fetchall():
            if kind == 'ip' and (n > NET_MAX or n > members / 2):
                continue   # a proxy / tunnel address shared by everyone, not a household
            us = sorted(uids.split(','))
            out.append({'key': f'{kind}:{h}', 'kind': label, 'uids': us, 'score': float(n),
                        'text': (f'{n} 个经理在同一浏览器登录过网页' if kind == 'dev' else f'{n} 个经理 {SEEN_DAYS} 天内用同一网络登录过网页（同宿舍 / 校园网也会这样）'),
                        'last': last})
    cleared = {k: s for k, s in db.execute('SELECT key,score FROM alt_clear WHERE gid=?', (gid,))}
    rank = {'device': 0, 'pair': 1, 'drain': 2, 'network': 3}
    for f in out:
        c = cleared.get(f['key'])
        f['cleared'] = c is not None and f['score'] < c * 1.5
        f['frozen'] = [u for u in f['uids'] if frozen(db, gid, u)]
    out.sort(key=lambda f: (f['cleared'], rank[f['kind']], -f['score']))
    return out


def clusters(findings):
    """Group uncleared pair / device findings into rings: accounts linked by one-way value or a shared browser.
    main = the account that received the most value inside the ring (the likely main account)."""
    parent = {}

    def find(u):
        parent.setdefault(u, u)
        while parent[u] != u:
            parent[u] = parent[parent[u]]
            u = parent[u]
        return u
    links = [f for f in findings if not f['cleared'] and f['kind'] in ('pair', 'device')]
    for f in links:
        for u in f['uids'][1:]:
            parent[find(f['uids'][0])] = find(u)
    rings = {}
    for f in links:
        rings.setdefault(find(f['uids'][0]), []).append(f)
    out = []
    for fs in rings.values():
        got = {}
        for f in fs:
            if f['kind'] == 'pair':
                giver, taker = f['uids']
                got[taker] = got.get(taker, 0) + f['score']
                got[giver] = got.get(giver, 0) - f['score']
        uids = sorted({u for f in fs for u in f['uids']}, key=lambda u: -got.get(u, 0))
        main = uids[0] if got and got.get(uids[0], 0) > 0 else None
        value = sum(f['score'] for f in fs if f['kind'] == 'pair')
        out.append({'uids': uids, 'main': main, 'value': value, 'devices': sum(1 for f in fs if f['kind'] == 'device'),
                    'keys': [f['key'] for f in fs], 'frozen': sorted({u for f in fs for u in f['frozen']})})
    out.sort(key=lambda r: (r['devices'] == 0, -r['value']))
    return out


def frozen_list(db, gid):
    _ready(db)
    return [{'uid': u, 'by': by, 'reason': r, 'at': at} for u, by, r, at in
            db.execute('SELECT uid,by,reason,at FROM alt_freeze WHERE gid=? ORDER BY at DESC', (gid,))]


def freeze(db, gid, uid, by, reason=''):
    _ready(db)
    reason = str(reason or '疑似小号交易')[:80]
    db.execute('INSERT OR REPLACE INTO alt_freeze VALUES(?,?,?,?,?)', (gid, uid, by, reason, time.time()))
    db.execute('INSERT INTO alt_log(gid,uid,action,detail,by,at) VALUES(?,?,?,?,?,?)', (gid, uid, 'freeze', reason, by, time.time()))


def unfreeze(db, gid, uid, by):
    _ready(db)
    if not db.execute('DELETE FROM alt_freeze WHERE gid=? AND uid=?', (gid, uid)).rowcount:
        raise ValueError('这个账号没有被冻结。')
    db.execute('INSERT INTO alt_log(gid,uid,action,detail,by,at) VALUES(?,?,?,?,?,?)', (gid, uid, 'unfreeze', '', by, time.time()))


def clear(db, gid, key, score, by):
    """Mark a suspect as checked by an admin; it shows again when its evidence grows by half again."""
    _ready(db)
    db.execute('INSERT OR REPLACE INTO alt_clear VALUES(?,?,?,?,?)', (gid, str(key)[:80], by, float(score), time.time()))
    db.execute('INSERT INTO alt_log(gid,uid,action,detail,by,at) VALUES(?,?,?,?,?,?)', (gid, '', 'clear', json.dumps({'key': key, 'score': score}), by, time.time()))


def log(db, gid, limit=30):
    _ready(db)
    return [{'uid': u, 'action': a, 'detail': d, 'by': b, 'at': t} for u, a, d, b, t in
            db.execute('SELECT uid,action,detail,by,at FROM alt_log WHERE gid=? ORDER BY id DESC LIMIT ?', (gid, limit))]
