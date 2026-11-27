"""转会日报 (2026-11-20, user: "转会信息不在群里通知了 与网页端操作 每天发一次当天转会总结就行").

Market actions (挂牌 / 出价 / 成交 / 求购, web page or group command) no longer post a group notice each; instead every
group gets one summary a day at HOUR (Beijing) of what happened since the previous summary (first one: last 24 h).
main.run_trade_digest calls run() every minute; cs_trade_digest remembers the day and the end of the last window, so a
restart neither repeats nor skips one.  Nothing is posted for a group without any market activity in the window.
Trade parties are shown by team name or group nickname.
"""
import time
from datetime import datetime
from zoneinfo import ZoneInfo
from . import teams as team_profiles

TZ = ZoneInfo('Asia/Shanghai')
HOUR = 23
TOP = 5


def _money(v):
    from .league import money
    return money(v)


def _ensure(db):
    db.execute('CREATE TABLE IF NOT EXISTS cs_trade_digest(gid TEXT PRIMARY KEY,day TEXT NOT NULL,upto REAL NOT NULL)')


def _name(db, gid, uid):
    return team_profiles.display_name(db,gid,uid,fallback='一位经理')


def _count(db, sql, args):
    try:
        return db.execute(sql, args).fetchone()[0]
    except Exception:          # table not there (old schema / tests)
        return 0


def build(store, db, gid, since, until, day):
    """The summary text for one group's window (since, until], or None when the market was quiet."""
    trades = db.execute('SELECT seller,buyer,pid,amount,listing_id FROM league_trades WHERE gid=? AND created>? AND created<=? '
                        'ORDER BY amount DESC,id', (gid, since, until)).fetchall()
    listed = _count(db, 'SELECT count(*) FROM league_listings WHERE gid=? AND created>? AND created<=?', (gid, since, until))
    wanted = _count(db, 'SELECT count(*) FROM league_wants WHERE gid=? AND created>? AND created<=?', (gid, since, until))
    swaps, supplements = db.execute("SELECT count(*),coalesce(sum(cash),0) FROM league_swaps WHERE gid=? AND status='accepted' AND closed>? AND closed<=?", (gid,since,until)).fetchone()
    if not trades and not listed and not wanted and not swaps:
        return None
    paid = [t for t in trades if t[3] > 0]
    lines = [f'【转会日报】{day[5:]}（近 24 小时）',
             f'成交 {len(trades)} 笔' + (f'，总额 {_money(sum(t[3] for t in paid))}' if paid else '')
             + f'；新挂牌 {listed} 张，新求购 {wanted} 条']
    if swaps:
        lines.append(f'另有换卡 {swaps} 笔，现金补款共 {_money(supplements)}。')
    if paid:
        lines.append('成交价最高：')
        for i, (seller, buyer, pid, amount, lid) in enumerate(paid[:TOP], 1):
            lines.append(f'{i}. {store.tag(pid)} {_name(db, gid, seller)} → {_name(db, gid, buyer)} {_money(amount)}'
                         + ('（求购）' if lid < 0 else ''))
    by_pid = {}
    for t in paid:
        by_pid.setdefault(t[2], []).append(t[3])
    hot = sorted(((len(v), sum(v) // len(v), p) for p, v in by_pid.items() if len(v) > 1), key=lambda x: (-x[0], -x[1]))[:3]
    if hot:
        lines.append('最热门：' + '；'.join(f'{store.tag(p)} {n} 笔（均价 {_money(avg)}）'
                                          for n, avg, p in hot))
    open_l = _count(db, "SELECT count(*) FROM league_listings WHERE gid=? AND status='open'", (gid,))
    open_w = _count(db, "SELECT count(*) FROM league_wants WHERE gid=? AND status='open'", (gid,))
    lines.append(f'当前挂牌 {open_l} 张、求购 {open_w} 条，#联赛网页 → 转会 查看和交易')
    return '\n'.join(lines)


def run(store, now=None):
    """[(gid, text)] for the groups whose summary is due now; marks them done (also the quiet ones)."""
    now = time.time() if now is None else now
    local = datetime.fromtimestamp(now, TZ)
    if local.hour < HOUR:
        return []
    day = local.strftime('%Y-%m-%d')
    out = []
    with store.connect() as db:
        db.execute('BEGIN IMMEDIATE')
        _ensure(db)
        gids = [g for g, in db.execute('SELECT DISTINCT gid FROM league_wallet ORDER BY gid')]
        for gid in gids:
            row = db.execute('SELECT day,upto FROM cs_trade_digest WHERE gid=?', (gid,)).fetchone()
            if row and row[0] == day:
                continue
            since = max(row[1], now - 2 * 86400) if row else now - 86400
            text = build(store, db, gid, since, now, day)
            db.execute('INSERT INTO cs_trade_digest VALUES(?,?,?) ON CONFLICT(gid) DO UPDATE SET day=excluded.day,upto=excluded.upto',
                       (gid, day, now))
            if text:
                out.append((gid, text))
    return out
