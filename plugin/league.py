"""Group-scoped cards, exclusive lineups and transactional player trading."""
import json
import re
import secrets
import time
import unicodedata
from collections import Counter
from decimal import Decimal, InvalidOperation
from hashlib import sha256

from .dream_team import TeamStore, ROLES, ALIASES, parse_assignments, resolve_player
from . import academy, reserves
from . import economy as eco
from . import teams as team_profiles
from . import coaches, card_swaps, player_training, card_versions, card_origins, manager_activity, vac, inbox

INITIAL = 10_000_000
PAYROLL_SUPPORT_CAP = 400_000


def _alt():
    """小号反作弊 (anti_alt.py, 2026-11-20): frozen accounts and one-way value limits.  None while the module is absent,
    so league.py and anti_alt.py can be deployed in either order."""
    try:
        from . import anti_alt
        return anti_alt
    except ImportError:
        return None
TRADEUP_NEXT = {'C': 'B', 'B': 'A'}   # 汰换合同 (2026-11-20): TRADEUP_N cards of one tier -> 1 random card of the next; A and up: none
TRADEUP_N = 10                        # user 2026-11-20 20:3x: 10换1 (was 5)
TRADEUP_MAX_TIMES = 20
WANT_MAX = 10        # open 求购 per manager and group (2026-11-20)
WANT_DAYS = 7        # an unfilled 求购 is cancelled at the payroll after this many days and its money unfrozen
PUBLIC_URL = 'https://example.com/cs-league'
HELP = f'''CS2 群内联赛
【抽卡】已移到网页：群里发 #抽卡 获取链接（同一人10分钟内只回复一次）；免费抽北京时间每2小时发{eco.FREE_PER_SLOT}张（0/2/…/22点），没抽的累计、最多存{eco.FREE_CAP}张，一天最多免费{eco.FREE_PER_DAY}抽；没有免费抽时可付费（{eco.PAID_PRICES[0]//10000}万起逐次加价，每天{len(eco.PAID_PRICES)}次）；抽卡券优先使用且不占次数
选手按主位置（指挥/狙击/突破/自由人/辅助）各自评 S/A/B/C，卡面如【S·狙击】；爆率 {eco.RATES['S']*100:g}%/{eco.RATES['A']*100:g}%/{eco.RATES['B']*100:g}%/{eco.RATES['C']*100:g}%；{eco.A_PITY}抽内必出A+，S硬保底从{eco.S_PITY}抽开始，每触发一次加{eco.S_PITY_STEP}抽，上限{eco.S_PITY_MAX}抽
卡池 {eco.DRAW_POOL} 人（评分前 {eco.DRAW_POOL}）+ 传说卡（巅峰时期的传奇选手，{eco.RATES['L']*100:g}% 爆率）；每个人的卡池独立：卡池里的选手都能抽到，抽到的卡只归自己用。#卡池 查看档位与爆率
【阵容】ZywOo:AWPer：用自己的卡上阵；多人可以同时上阵同一名选手
上阵选手每天付日薪：S 15万 / A 6万 / B 2万 / C 0.5万；资金不足会自动解约
#梦之队 下阵 AWPer 或 #梦之队 清空：解约下阵，库存保留
#梦之队 替补 选手名：签约一名主队替补（日薪一半）；#梦之队 替补 出战 AWPer 或 待命；#梦之队 青训 查看青训阵容
【资源】#分解 NiKo 2 或 #分解 重复：重复卡换资金（传说 300万 / S 160万 / A 50万 / B 12万 / C 3万）
【汰换合同】#汰换 C / #汰换 B 自动使用重复卡，末尾可加连签次数。{TRADEUP_N} 张同档卡换 1 张高一档随机卡，材料和奖池都包含选手和教练。
也可 #汰换 卡名1 … 卡名{TRADEUP_N} 手选，教练写作 教练:名字。同名可重复，可用最后一份。上阵和挂牌的份数保留。
#资金：余额、今日抽卡、日薪和保底进度；排位赛赢20万/输10万（每天前3场）
【换卡】#换卡 对方QQ 我方卡 补款 对方卡（教练可写「教练 zonic」）；#我的换卡；#接受换卡 编号；#拒绝换卡 编号；#撤回换卡 编号
首发选手也可换。成交时优先用同名闲置副本接替，没有副本则腾出位置。指定培养卡可在指令末尾加双方版本号，普通卡可填 0。
同档可填 0。低档换高档至少补两档市场底价之差，高档换低档请由持低档卡的一方发起。
【交易】#挂牌 NiKo 200万 [自动] [留言 内容]；#市场；#出价 挂牌号 220万；#我的报价
挂牌加「自动」时，首次达到挂牌价的有效报价按报价金额直接成交，低于挂牌价的还价由卖家处理。
买家 #还价 挂牌号 金额；卖家 #回价 报价号 金额；买家 #接受回价 回价号
#接受报价 报价号；#撤回报价 报价号；#取消挂牌 挂牌号
挂牌会预留库存；上阵选手的多余份数可以直接挂牌，只剩上阵那一份时才需先下阵。
成交价按档位限定：C 3万–50万、B 12万–150万、A 50万–400万、S 160万–1500万、传说 300万–3000万（底价、出价、求购价都适用；下限=分解价）
【求购】#求购 NiKo 120万 或 #求购 教练 zonic 160万：冻结出价求购一份；#求购市场；#出售 求购号 直接成交
#取消求购 求购号；每人最多 {WANT_MAX} 条，{WANT_DAYS} 天未成交自动取消并解冻
【赛事】#赛事：每日杯/预选赛/周赛/群Major 赛程；#报名 每日杯；#对阵；#赛事积分；#赛事 帮助
【竞猜】#竞猜：用资金押注进行中群赛事的对阵和冠军；#押注 场次 队名 金额；#我的竞猜；#竞猜 帮助
#我的选手：本群库存；#梦之队：本群阵容；#联赛网页：资产看板；#选手介绍 NiKo：人物介绍
【教练】抽卡时 S/A/B/C 档有 {coaches.COACH_RATE*100:g}% 出真实教练；每人送一张 C 教练。五名首发每项属性按教练档位扣分：{coaches.penalty_rules()}
#教练；#教练 上阵 zonic；#教练介绍 zonic；#分解 教练 zonic 1；#挂牌 教练 zonic 160万
库存、阵容和资金按群独立。'''


def money(value):
    value = int(value)
    if value < 0:
        return '-' + money(-value)
    if value >= 10000:
        return (f'{value / 10000:,.2f}'.rstrip('0').rstrip('.')) + '万'
    return f'{value:,}'


def quote_money(value):
    return f'{value:,}' if value>=10000 and value%100 else money(value)


def trade_id(text):
    value=text.removeprefix('#')
    if not value.isascii() or not value.isdecimal() or len(value)>19 or not 0<int(value)<2**63:
        raise ValueError('交易编号无效。')
    return int(value)


def parse_money(text):
    match = re.fullmatch(r'(\d+(?:\.\d{1,4})?)(万|[wW])?', text.strip())
    if not match:
        raise ValueError('金额格式：100万、100w 或 1000000（正整数游戏币）。')
    try:
        amount = Decimal(match[1]) * (10000 if match[2] else 1)
    except InvalidOperation:
        raise ValueError('金额无效。')
    if amount != amount.to_integral_value() or not 1 <= amount <= 1_000_000_000_000:
        raise ValueError('金额必须是1至1万亿之间的整数游戏币。')
    return int(amount)


def listing_note(text):
    if not isinstance(text, str):
        raise ValueError('卖家留言须为文字。')
    text = ' '.join(text.split())
    if len(text) > 80:
        raise ValueError('卖家留言最多 80 个字符。')
    if any(unicodedata.category(c) in ('Cc', 'Cs') or unicodedata.bidirectional(c) in
           ('LRE', 'RLE', 'LRO', 'RLO', 'PDF', 'LRI', 'RLI', 'FSI', 'PDI') for c in text):
        raise ValueError('卖家留言含有无法显示的控制字符。')
    return text


class LeagueStore(TeamStore):
    def __init__(self, state, players):
        super().__init__(state, players)
        # cards that can be drawn: the rated top DRAW_POOL + the legend cards; all of `players` stay known
        self.drawable=list(players)[:eco.DRAW_POOL]+[p for p in players if p.get('pool')=='legend']
        with self.connect() as db:
            db.executescript('''
            CREATE TABLE IF NOT EXISTS league_groups(gid TEXT PRIMARY KEY,name TEXT NOT NULL,token TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS cs_match_locks(gid TEXT,uid TEXT,mid INTEGER NOT NULL,PRIMARY KEY(gid,uid));
            CREATE TABLE IF NOT EXISTS league_members(gid TEXT,uid TEXT,nickname TEXT,card TEXT,active INTEGER NOT NULL DEFAULT 1,updated REAL,PRIMARY KEY(gid,uid));
            CREATE TABLE IF NOT EXISTS league_wallet(gid TEXT,uid TEXT,balance INTEGER NOT NULL CHECK(balance>=0),PRIMARY KEY(gid,uid));
            CREATE TABLE IF NOT EXISTS league_inventory(gid TEXT,uid TEXT,pid TEXT,qty INTEGER NOT NULL CHECK(qty>0),PRIMARY KEY(gid,uid,pid));
            CREATE TABLE IF NOT EXISTS league_lineup(gid TEXT,uid TEXT,role TEXT,pid TEXT,placed REAL,PRIMARY KEY(gid,uid,role),UNIQUE(gid,uid,pid));
            CREATE TABLE IF NOT EXISTS league_legacy_claim(uid TEXT PRIMARY KEY,gid TEXT NOT NULL,at REAL NOT NULL);
            CREATE TABLE IF NOT EXISTS league_listings(id INTEGER PRIMARY KEY AUTOINCREMENT,gid TEXT NOT NULL,seller TEXT NOT NULL,pid TEXT NOT NULL,min_price INTEGER NOT NULL CHECK(min_price>0),status TEXT NOT NULL,created REAL NOT NULL,auto_accept INTEGER NOT NULL DEFAULT 0 CHECK(auto_accept IN (0,1)));
            CREATE TABLE IF NOT EXISTS league_market_batches(gid TEXT,uid TEXT,rid TEXT,payload TEXT NOT NULL,msg TEXT NOT NULL,PRIMARY KEY(gid,uid,rid));
            CREATE TABLE IF NOT EXISTS league_listing_notes(listing_id INTEGER PRIMARY KEY REFERENCES league_listings(id) ON DELETE CASCADE,seller_note TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS league_offers(id INTEGER PRIMARY KEY AUTOINCREMENT,listing_id INTEGER NOT NULL,gid TEXT NOT NULL,buyer TEXT NOT NULL,amount INTEGER NOT NULL CHECK(amount>0),status TEXT NOT NULL,created REAL NOT NULL);
            CREATE UNIQUE INDEX IF NOT EXISTS league_active_offer ON league_offers(listing_id,buyer) WHERE status='active';
            CREATE TABLE IF NOT EXISTS league_counteroffers(id INTEGER PRIMARY KEY AUTOINCREMENT,offer_id INTEGER NOT NULL UNIQUE,amount INTEGER NOT NULL CHECK(amount>0));
            CREATE TRIGGER IF NOT EXISTS counter_offer_closed AFTER UPDATE OF status ON league_offers WHEN NEW.status<>'active' BEGIN
                DELETE FROM league_counteroffers WHERE offer_id=NEW.id;
            END;
            CREATE TRIGGER IF NOT EXISTS counter_listing_changed AFTER UPDATE OF min_price,status ON league_listings
            WHEN NEW.min_price<>OLD.min_price OR NEW.status<>OLD.status BEGIN
                DELETE FROM league_counteroffers WHERE offer_id IN (SELECT id FROM league_offers WHERE listing_id=NEW.id AND status='active');
            END;
            CREATE INDEX IF NOT EXISTS league_offer_funds ON league_offers(gid,buyer,status);
            CREATE INDEX IF NOT EXISTS league_listing_stock ON league_listings(gid,seller,pid,status);
            CREATE TABLE IF NOT EXISTS league_trades(id INTEGER PRIMARY KEY AUTOINCREMENT,listing_id INTEGER UNIQUE NOT NULL,offer_id INTEGER UNIQUE NOT NULL,gid TEXT NOT NULL,seller TEXT NOT NULL,buyer TEXT NOT NULL,pid TEXT NOT NULL,amount INTEGER NOT NULL,created REAL NOT NULL);
            CREATE TABLE IF NOT EXISTS league_wants(id INTEGER PRIMARY KEY AUTOINCREMENT,gid TEXT NOT NULL,buyer TEXT NOT NULL,pid TEXT NOT NULL,price INTEGER NOT NULL CHECK(price>0),status TEXT NOT NULL,seller TEXT,created REAL NOT NULL,closed REAL);
            CREATE INDEX IF NOT EXISTS league_want_funds ON league_wants(gid,buyer,status);
            CREATE INDEX IF NOT EXISTS league_want_card ON league_wants(gid,pid,status);
            CREATE TABLE IF NOT EXISTS league_ledger(id INTEGER PRIMARY KEY AUTOINCREMENT,gid TEXT NOT NULL,uid TEXT NOT NULL,delta INTEGER NOT NULL,kind TEXT NOT NULL,ref TEXT NOT NULL,created REAL NOT NULL,UNIQUE(gid,uid,kind,ref));
            CREATE INDEX IF NOT EXISTS league_ledger_account ON league_ledger(gid,uid,id);
            CREATE TABLE IF NOT EXISTS league_payroll_qual(gid TEXT NOT NULL,uid TEXT NOT NULL,earned TEXT NOT NULL,
                PRIMARY KEY(gid,uid,earned));
            CREATE TABLE IF NOT EXISTS league_events(gid TEXT,uid TEXT,event_id TEXT,PRIMARY KEY(gid,uid,event_id));
            CREATE TABLE IF NOT EXISTS league_gacha(gid TEXT,uid TEXT,since_a INTEGER NOT NULL DEFAULT 0,since_s INTEGER NOT NULL DEFAULT 0,total INTEGER NOT NULL DEFAULT 0,PRIMARY KEY(gid,uid));
            CREATE TABLE IF NOT EXISTS league_s_hard_pity(gid TEXT NOT NULL,uid TEXT NOT NULL,hits INTEGER NOT NULL,PRIMARY KEY(gid,uid));
            CREATE TABLE IF NOT EXISTS league_draw_days(gid TEXT,uid TEXT,day TEXT,count INTEGER NOT NULL,spent INTEGER NOT NULL DEFAULT 0,PRIMARY KEY(gid,uid,day));
            CREATE TABLE IF NOT EXISTS league_contracts(gid TEXT,pid TEXT,uid TEXT NOT NULL,signed REAL NOT NULL,paid_day TEXT,protected_until REAL NOT NULL DEFAULT 0,PRIMARY KEY(gid,uid,pid));
            CREATE INDEX IF NOT EXISTS league_contract_owner ON league_contracts(gid,uid);
            CREATE TABLE IF NOT EXISTS league_draw_bonus(gid TEXT,uid TEXT,n INTEGER NOT NULL,PRIMARY KEY(gid,uid));
            CREATE TABLE IF NOT EXISTS league_free_draws(gid TEXT,uid TEXT,n INTEGER NOT NULL,slot INTEGER NOT NULL,PRIMARY KEY(gid,uid));
            CREATE TABLE IF NOT EXISTS league_tradeup_log(id INTEGER PRIMARY KEY AUTOINCREMENT,gid TEXT NOT NULL,uid TEXT NOT NULL,tier TEXT NOT NULL,inputs TEXT NOT NULL,pid TEXT NOT NULL,at REAL NOT NULL);
            CREATE TABLE IF NOT EXISTS league_draw_log(id INTEGER PRIMARY KEY AUTOINCREMENT,gid TEXT NOT NULL,uid TEXT NOT NULL,pid TEXT NOT NULL,tier TEXT NOT NULL,price INTEGER NOT NULL,voucher INTEGER NOT NULL,at REAL NOT NULL);
            CREATE TABLE IF NOT EXISTS league_replacement_draws(source_draw INTEGER PRIMARY KEY REFERENCES league_draw_log(id),
                gid TEXT NOT NULL,uid TEXT NOT NULL,redeemed_draw INTEGER UNIQUE REFERENCES league_draw_log(id));
            CREATE INDEX IF NOT EXISTS replacement_draws_pending ON league_replacement_draws(gid,uid,source_draw) WHERE redeemed_draw IS NULL;
            CREATE TABLE IF NOT EXISTS league_legend_grants(
                id TEXT PRIMARY KEY, gid TEXT NOT NULL, uid TEXT NOT NULL, created REAL NOT NULL,
                redeemed_draw INTEGER UNIQUE REFERENCES league_draw_log(id));
            CREATE UNIQUE INDEX IF NOT EXISTS legend_grants_pending ON league_legend_grants(gid,uid) WHERE redeemed_draw IS NULL;
            CREATE INDEX IF NOT EXISTS league_draw_log_user ON league_draw_log(gid,uid,id);
            ''')
            db.executescript(inbox.SCHEMA)
            db.executescript(card_swaps.SCHEMA)
            db.executescript(academy.SCHEMA)
            db.executescript(reserves.SCHEMA)
            db.executescript(player_training.SCHEMA)
            team_profiles.ensure(db)
            card_versions.init(db)
            db.executescript(card_origins.SCHEMA)
            db.execute('BEGIN IMMEDIATE')
            if not any(col[1]=='auto_accept' for col in db.execute('PRAGMA table_info(league_listings)')):
                db.execute('ALTER TABLE league_listings ADD COLUMN auto_accept INTEGER NOT NULL DEFAULT 0 CHECK(auto_accept IN (0,1))')
            card_origins.backfill(db)
            manager_activity.init(db)
        grades = eco.build_grades(players)  # 2026-11-17: graded within each card's main position
        self.tiers, self.positions, self.fit, self.cuts = grades['tier'], grades['position'], grades['fit'], grades['cuts']
        self.training_limits = player_training.limits(self)
        self.training_plans = {}
        self._migrate_independent()
        with self.connect() as db:
            # Rollout grace: lineups that exist when the economy goes live count as paid for that day.
            if not db.execute("SELECT 1 FROM migrations WHERE name='economy_v1'").fetchone():
                db.execute('INSERT OR IGNORE INTO league_contracts(gid,pid,uid,signed,paid_day,protected_until) SELECT gid,pid,uid,coalesce(placed,?),?,0 FROM league_lineup',(time.time(),eco.today()))
                db.execute("INSERT INTO migrations VALUES('economy_v1')")
            if _alt():_alt().init(db)            # 小号反作弊 tables (before any trade transaction can need them)
            vac.init(db)
            coaches.init(db)                     # 教练卡 (2026-11-20): tables + the free C coach for every manager
            if not db.execute("SELECT 1 FROM migrations WHERE name='price_band_v1'").fetchone():
                band=lambda p,a:eco.PRICE_BAND[self.tier(p)][0]<=a<=eco.PRICE_BAND[self.tier(p)][1]
                for oid,pid,amount in db.execute("SELECT o.id,l.pid,o.amount FROM league_offers o JOIN league_listings l ON l.id=o.listing_id WHERE o.status='active'").fetchall():
                    if not band(pid,amount):db.execute("UPDATE league_offers SET status='closed' WHERE id=?",(oid,))
                for lid,pid,price in db.execute("SELECT id,pid,min_price FROM league_listings WHERE status='open'").fetchall():
                    if price>eco.PRICE_BAND[self.tier(pid)][1]:
                        db.execute("UPDATE league_listings SET status='cancelled' WHERE id=?",(lid,))
                        db.execute("UPDATE league_offers SET status='closed' WHERE listing_id=? AND status='active'",(lid,))
                for wid,pid,price in db.execute("SELECT id,pid,price FROM league_wants WHERE status='open'").fetchall():
                    if not band(pid,price):db.execute("UPDATE league_wants SET status='cancelled',closed=? WHERE id=?",(time.time(),wid))
                db.execute("INSERT INTO migrations VALUES('price_band_v1')")
            if not db.execute("SELECT 1 FROM migrations WHERE name='price_band_v2'").fetchone():
                # 2026-11-20: decompose doubled and the band floors with it; close what now sits below the floor
                low=lambda p,a:a<eco.PRICE_BAND[self.tier(p)][0]
                for oid,pid,amount in db.execute("SELECT o.id,l.pid,o.amount FROM league_offers o JOIN league_listings l ON l.id=o.listing_id WHERE o.status='active'").fetchall():
                    if low(pid,amount):db.execute("UPDATE league_offers SET status='closed' WHERE id=?",(oid,))
                for lid,pid,price in db.execute("SELECT id,pid,min_price FROM league_listings WHERE status='open'").fetchall():
                    if low(pid,price):
                        db.execute("UPDATE league_listings SET status='cancelled' WHERE id=?",(lid,))
                        db.execute("UPDATE league_offers SET status='closed' WHERE listing_id=? AND status='active'",(lid,))
                for wid,pid,price in db.execute("SELECT id,pid,price FROM league_wants WHERE status='open'").fetchall():
                    if low(pid,price):db.execute("UPDATE league_wants SET status='cancelled',closed=? WHERE id=?",(time.time(),wid))
                db.execute("INSERT INTO migrations VALUES('price_band_v2')")
            coaches.backfill(db,time.time())

    def _migrate_independent(self):
        """2026-11-17: independent pools.  Rebuild league_lineup without UNIQUE(gid,pid) and key contracts by (gid,uid,pid)."""
        with self.connect() as db:
            sql=dict(db.execute("SELECT name,sql FROM sqlite_master WHERE type='table' AND name IN ('league_lineup','league_contracts')"))
            if 'UNIQUE(gid,pid)' not in sql.get('league_lineup','') and 'PRIMARY KEY(gid,pid)' not in sql.get('league_contracts',''):return
            db.execute('BEGIN IMMEDIATE')
            if 'UNIQUE(gid,pid)' in sql.get('league_lineup',''):
                db.execute('ALTER TABLE league_lineup RENAME TO league_lineup_old')
                db.execute('CREATE TABLE league_lineup(gid TEXT,uid TEXT,role TEXT,pid TEXT,placed REAL,PRIMARY KEY(gid,uid,role),UNIQUE(gid,uid,pid))')
                db.execute('INSERT INTO league_lineup SELECT gid,uid,role,pid,placed FROM league_lineup_old')
                db.execute('DROP TABLE league_lineup_old')
            if 'PRIMARY KEY(gid,pid)' in sql.get('league_contracts',''):
                db.execute('ALTER TABLE league_contracts RENAME TO league_contracts_old')
                db.execute('DROP INDEX IF EXISTS league_contract_owner')
                db.execute('CREATE TABLE league_contracts(gid TEXT,pid TEXT,uid TEXT NOT NULL,signed REAL NOT NULL,paid_day TEXT,protected_until REAL NOT NULL DEFAULT 0,PRIMARY KEY(gid,uid,pid))')
                db.execute('INSERT INTO league_contracts(gid,pid,uid,signed,paid_day,protected_until) SELECT gid,pid,uid,signed,paid_day,0 FROM league_contracts_old')
                db.execute('DROP TABLE league_contracts_old')
                db.execute('CREATE INDEX IF NOT EXISTS league_contract_owner ON league_contracts(gid,uid)')

    def tier(self, pid):
        if pid in coaches.BY_ID:return coaches.BY_ID[pid]['tier']
        return self.tiers.get(pid, 'C')

    def position(self, pid):
        return self.positions.get(pid, 'Entry')

    def choose_copy(self,gid,uid,pid,cid):
        if not isinstance(pid,str) or pid not in self.by_id:
            raise ValueError('请选择库存中的选手。')
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            self._match_free(db,gid,uid)
            card_versions.choose(db,gid,uid,pid,cid)

    def lineup_fit(self, pid):
        """Public slot ratings. The economic grades and the simulation retain their own ratings."""
        from . import mod_ratings
        fit = self.fit.get(pid)
        return {**fit, 'IGL': mod_ratings.calling_stars(mod_ratings.get(pid))} if fit else {}

    def grade_at(self, pid, role):
        """Tier of the card at a lineup position (his own tier at his main position)."""
        if role == self.position(pid) or pid not in self.fit:
            return self.tier(pid)
        return eco.grade_at(self.fit[pid][role], self.cuts[role])

    def label(self, pid):
        return f'{self.tier(pid)}·{eco.POSITION_ZH[self.position(pid)]}'

    def tag(self, pid):
        if pid in coaches.BY_ID:return coaches.tag(pid)
        return f'【{self.label(pid)}】{self.by_id[pid]["name"]}'

    def ensure_group(self, gid, name=None, db=None):
        if not str(gid).isdigit():
            raise ValueError('请在QQ群内使用联赛、抽卡和交易功能。')
        if db is None:
            with self.connect() as conn:
                return self.ensure_group(str(gid), name, conn)
        db.execute('INSERT OR IGNORE INTO league_groups VALUES(?,?,?)', (str(gid), name or str(gid), secrets.token_urlsafe(32)))
        if name:
            db.execute('UPDATE league_groups SET name=? WHERE gid=?', (name[:200], str(gid)))
        return db.execute('SELECT token FROM league_groups WHERE gid=?', (str(gid),)).fetchone()[0]

    def _account(self, db, gid, uid):
        self.ensure_group(gid, db=db)
        if db.execute('INSERT OR IGNORE INTO league_wallet VALUES(?,?,?)', (gid,uid,INITIAL)).rowcount:
            db.execute('INSERT INTO league_ledger(gid,uid,delta,kind,ref,created) VALUES(?,?,?,?,?,?)', (gid,uid,INITIAL,'initial','once',time.time()))
            coaches.ensure_starter(db,gid,uid,time.time())
        # A legacy inventory can enter exactly one group. Original tables remain untouched.
        if not db.execute('SELECT 1 FROM league_legacy_claim WHERE uid=?', (uid,)).fetchone():
            db.execute('INSERT INTO league_legacy_claim VALUES(?,?,?)', (uid,gid,time.time()))
            for pid, qty in db.execute('SELECT player_id,draw_count FROM collection WHERE user_id=?', (uid,)).fetchall():
                if pid in self.by_id and qty > 0:
                    db.execute('INSERT INTO league_inventory VALUES(?,?,?,?) ON CONFLICT(gid,uid,pid) DO UPDATE SET qty=qty+excluded.qty', (gid,uid,pid,qty))
                    card_origins.minted(db,gid,uid,pid,'legacy',qty)
            for role,pid in db.execute('SELECT role,player_id FROM lineup WHERE user_id=? ORDER BY role', (uid,)).fetchall():
                if pid in self.by_id and role in ROLES and self._quantity(db,gid,uid,pid):
                    db.execute('INSERT OR IGNORE INTO league_lineup VALUES(?,?,?,?,?)', (gid,uid,role,pid,time.time()))

    def member(self, gid, uid, nickname='', card=''):
        gid,uid=str(gid),str(uid)
        if not uid.isdigit():
            raise ValueError('无法识别QQ账号。')
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            self._account(db,gid,uid)
            manager_activity.touch(db,gid,uid)
            db.execute('INSERT INTO league_members VALUES(?,?,?,?,1,?) ON CONFLICT(gid,uid) DO UPDATE SET nickname=CASE WHEN excluded.nickname<>\'\' THEN excluded.nickname ELSE nickname END,card=CASE WHEN excluded.card<>\'\' THEN excluded.card ELSE card END,active=1,updated=excluded.updated', (gid,uid,nickname[:200],card[:200],time.time()))

    def sync_members(self,gid,name,members):
        gid=str(gid)
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            self.ensure_group(gid,name,db)
            db.execute('UPDATE league_members SET active=0 WHERE gid=?',(gid,))
            for m in sorted(members,key=lambda x:str(x.get('user_id',''))):
                uid=str(m.get('user_id',''))
                if not uid.isdigit():continue
                db.execute('INSERT INTO league_members VALUES(?,?,?,?,1,?) ON CONFLICT(gid,uid) DO UPDATE SET nickname=excluded.nickname,card=excluded.card,active=1,updated=excluded.updated', (gid,uid,str(m.get('nickname') or '')[:200],str(m.get('card') or '')[:200],time.time()))
                # Only existing players get migrated; don't mint funds for every lurker.
                if db.execute('SELECT 1 FROM collection WHERE user_id=? LIMIT 1',(uid,)).fetchone():
                    claimed=db.execute('SELECT gid FROM league_legacy_claim WHERE uid=?',(uid,)).fetchone()
                    if not claimed:self._account(db,gid,uid)

    def _quantity(self,db,gid,uid,pid):
        r=db.execute('SELECT qty FROM league_inventory WHERE gid=? AND uid=? AND pid=?',(gid,uid,pid)).fetchone()
        return r[0] if r else 0

    _reserved = staticmethod(eco.listed_copies)

    def _funds(self,db,gid,uid):
        row=db.execute('SELECT balance FROM league_wallet WHERE gid=? AND uid=?',(gid,uid)).fetchone()
        balance=row[0] if row else INITIAL
        held=db.execute("SELECT coalesce(sum(amount),0) FROM league_offers WHERE gid=? AND buyer=? AND status='active'",(gid,uid)).fetchone()[0]
        held+=db.execute("SELECT coalesce(sum(price),0) FROM league_wants WHERE gid=? AND buyer=? AND status='open'",(gid,uid)).fetchone()[0]
        return balance,held

    def eligible(self,gid,uid):
        # Every card stays in the pool: fielding a player no longer removes it from other managers' draws.
        return list(self.drawable)

    def _draw_day(self,db,gid,uid,day):
        row=db.execute('SELECT count,spent FROM league_draw_days WHERE gid=? AND uid=? AND day=?',(gid,uid,day)).fetchone()
        return row if row else (0,0)

    def _free(self,db,gid,uid,now):
        """Free draws in stock now (refilled every 2 hours, capped).  First time: the old daily 5 minus today's draws."""
        row=db.execute('SELECT n,slot FROM league_free_draws WHERE gid=? AND uid=?',(gid,uid)).fetchone()
        if row:return eco.free_stock(row[0],row[1],now)
        # Counted from the slot of the last draw today, so 2-hourly grants still accrue before the first new draw.
        count,_=self._draw_day(db,gid,uid,eco.today(now))
        last=db.execute('SELECT max(at) FROM league_draw_log WHERE gid=? AND uid=? AND at>=?',(gid,uid,eco.day_start(now))).fetchone()[0]
        return eco.free_stock(eco.FREE_CAP-min(eco.FREE_CAP,count),eco.free_slot(last if last else now),now)

    def _paid_today(self,db,gid,uid,now):
        return db.execute('SELECT count(*) FROM league_draw_log WHERE gid=? AND uid=? AND price>0 AND at>=?',(gid,uid,eco.day_start(now))).fetchone()[0]

    def draw_quota(self,db,gid,uid,now=None):
        """Free stock, next grant time and today's paid draws, for the web page and #资金."""
        now=time.time() if now is None else now
        free=self._free(db,gid,uid,now);paid=self._paid_today(db,gid,uid,now)
        return {'free':free,'free_cap':eco.FREE_CAP,'next_free_at':eco.next_free_at(now),'paid':paid,'paid_max':len(eco.PAID_PRICES),
                'next_price':0 if free else eco.paid_price(paid)}

    def _pity(self,db,gid,uid):
        row=db.execute('SELECT since_a,since_s,total FROM league_gacha WHERE gid=? AND uid=?',(gid,uid)).fetchone()
        return row if row else (0,0,0)

    def draw_tickets(self,db,gid,uid):
        ordinary=(db.execute('SELECT n FROM league_draw_bonus WHERE gid=? AND uid=?',(gid,uid)).fetchone() or (0,))[0]
        guaranteed,source=db.execute('SELECT count(*),min(source_draw) FROM league_replacement_draws WHERE gid=? AND uid=? AND redeemed_draw IS NULL',(gid,uid)).fetchone()
        return ordinary+guaranteed,guaranteed,source

    def s_pity_limit(self,db,gid,uid):
        row=db.execute('SELECT hits FROM league_s_hard_pity WHERE gid=? AND uid=?',(gid,uid)).fetchone()
        return eco.s_pity_limit(row[0] if row else 0)

    def draw(self,gid,uid,event_id='',now=None,rng=None,rate=True):
        """One tiered draw: voucher, else a free draw from the 2-hourly stock, else a paid draw; pity, cost and
        inventory in a single transaction."""
        gid,uid=str(gid),str(uid)
        rng=rng or secrets.SystemRandom()
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            self._account(db,gid,uid)
            if event_id:
                if db.execute('SELECT 1 FROM league_events WHERE gid=? AND uid=? AND event_id=?',(gid,uid,event_id)).fetchone():raise ValueError('这条抽卡消息已处理，不会重复扣次数。')
                db.execute('INSERT INTO league_events VALUES(?,?,?)',(gid,uid,event_id))
            now=time.time() if now is None else now
            if rate:self.check_rate(uid,now,db)  # the web page has its own button flow; the daily cap still applies
            day=eco.today(now)
            count,spent=self._draw_day(db,gid,uid,day)
            voucher,_,replacement=self.draw_tickets(db,gid,uid)
            legend_grant=db.execute('SELECT id FROM league_legend_grants WHERE gid=? AND uid=? AND redeemed_draw IS NULL',(gid,uid)).fetchone()
            if legend_grant:
                voucher+=1
                replacement=None
            free=self._free(db,gid,uid,now);paid=self._paid_today(db,gid,uid,now)
            # A voucher (tournament reward) is a free draw outside the quota; then the 2-hourly free stock; then paid.
            price=0 if voucher>0 or free>0 else eco.paid_price(paid)
            if price is None:raise ValueError(f'免费抽已用完，今天 {len(eco.PAID_PRICES)} 次付费抽也用完了。下一批免费抽（{eco.FREE_PER_SLOT} 张）{eco.clock(eco.next_free_at(now))} 发放（北京时间）。')
            if voucher and replacement is None and not legend_grant:db.execute('UPDATE league_draw_bonus SET n=n-1 WHERE gid=? AND uid=?',(gid,uid))
            if not voucher and free>0:free-=1
            if not voucher:db.execute('INSERT INTO league_free_draws VALUES(?,?,?,?) ON CONFLICT(gid,uid) DO UPDATE SET n=excluded.n,slot=excluded.slot',(gid,uid,free,eco.free_slot(now)))
            if price:
                balance,held=self._funds(db,gid,uid)
                if balance-held<price:raise ValueError(f'免费抽已用完（下一批 {eco.FREE_PER_SLOT} 张 {eco.clock(eco.next_free_at(now))} 发放），付费第{paid+1}抽需要 {money(price)}，可用资金只有 {money(balance-held)}。')
                db.execute('UPDATE league_wallet SET balance=balance-? WHERE gid=? AND uid=?',(price,gid,uid))
                db.execute('INSERT INTO league_ledger(gid,uid,delta,kind,ref,created) VALUES(?,?,?,?,?,?)',(gid,uid,-price,'draw',f'{day}:{count+1}:{int(now*1000)}',now))
            since_a,since_s,total=self._pity(db,gid,uid)
            s_pity=self.s_pity_limit(db,gid,uid)
            hard_s=not legend_grant and replacement is None and since_s+1>=s_pity
            if legend_grant:tier='L'
            elif replacement is not None:tier='S'
            else:tier=eco.roll_tier(since_a,since_s,rng,s_pity=s_pity)
            coach=coaches.roll(tier,rng)
            pool=[p for p in self.drawable if self.tier(p['id'])==tier]
            if legend_grant and not pool:raise ValueError('传说卡池暂不可用，请稍后再抽。')
            if (hard_s or replacement is not None) and not coach and not pool:raise ValueError('S 保底卡池暂不可用，请稍后再抽。')
            pool=pool or self.drawable
            player=rng.choice(pool) if not coach else {'id':coach['id'],'name':coach['name'],'team':coach.get('team') or ''};pid=player['id']
            if replacement is None and not legend_grant:
                since_s=0 if tier=='S' else since_s+1
                since_a=0 if tier in ('L','S','A') else since_a+1
            if hard_s:
                db.execute('INSERT INTO league_s_hard_pity VALUES(?,?,1) ON CONFLICT(gid,uid) DO UPDATE SET hits=hits+1',(gid,uid))
                s_pity=min(s_pity+eco.S_PITY_STEP,eco.S_PITY_MAX)
            db.execute('INSERT INTO league_gacha VALUES(?,?,?,?,?) ON CONFLICT(gid,uid) DO UPDATE SET since_a=excluded.since_a,since_s=excluded.since_s,total=excluded.total',(gid,uid,since_a,since_s,total+1))
            if not voucher:db.execute('INSERT INTO league_draw_days VALUES(?,?,?,1,?) ON CONFLICT(gid,uid,day) DO UPDATE SET count=count+1,spent=spent+excluded.spent',(gid,uid,day,price))
            drawn=count if voucher else count+1
            db.execute('DELETE FROM draw_events WHERE at<=?',(now-60,))
            db.execute('INSERT INTO draw_events VALUES(?,?)',(uid,now))
            if coach:coaches.give(db,gid,uid,pid)
            else:
                db.execute('INSERT INTO league_inventory VALUES(?,?,?,1) ON CONFLICT(gid,uid,pid) DO UPDATE SET qty=qty+1',(gid,uid,pid))
                card_origins.minted(db,gid,uid,pid,'draw')
            draw_id=db.execute('INSERT INTO league_draw_log(gid,uid,pid,tier,price,voucher,at) VALUES(?,?,?,?,?,?,?)',(gid,uid,pid,tier,price,int(bool(voucher)),now)).lastrowid
            if replacement is not None:
                db.execute('UPDATE league_replacement_draws SET redeemed_draw=? WHERE source_draw=?',(draw_id,replacement))
            if legend_grant:
                db.execute('UPDATE league_legend_grants SET redeemed_draw=? WHERE id=?',(draw_id,legend_grant[0]))
            owner=None
            left=voucher-1 if voucher else 0
            paid+=bool(price)
            return {'player':player,'coach':bool(coach),'tier':tier,'qty':coaches.qty(db,gid,uid,pid) if coach else self._quantity(db,gid,uid,pid),'price':price,'drawn':drawn,'voucher':bool(voucher),'vouchers_left':left,
                    'free_left':free,'next_free_at':eco.next_free_at(now),'paid':paid,
                    'next_price':0 if left or free else eco.paid_price(paid),'since_a':since_a,'since_s':since_s,'s_pity':s_pity,'owner':owner[0] if owner else None}

    def record_group(self,gid,uid,pid,event_id='',now=None):
        """Legacy entry point: draw() now picks the player itself; returns the drawn copy count."""
        return self.draw(gid,uid,event_id,now)['qty']

    def _sync_contracts(self,db,gid,uid,now=None,charge=True):
        """Contracts mirror the lineup.  With charge, today's salary is due for every newly signed (or not yet
        paid today) player; not enough available funds rolls back the whole lineup change."""
        now=time.time() if now is None else now;day=eco.today(now)
        db.execute('''UPDATE league_reserves SET role=NULL WHERE gid=? AND uid=? AND role IS NOT NULL
            AND NOT EXISTS (SELECT 1 FROM league_lineup l WHERE l.gid=league_reserves.gid
                AND l.uid=league_reserves.uid AND l.role=league_reserves.role)''',(gid,uid))
        fielded={p for p, in db.execute('SELECT pid FROM league_lineup WHERE gid=? AND uid=?',(gid,uid))}
        for pid, in db.execute('SELECT pid FROM league_contracts WHERE gid=? AND uid=?',(gid,uid)).fetchall():
            if pid not in fielded:db.execute('DELETE FROM league_contracts WHERE gid=? AND uid=? AND pid=?',(gid,uid,pid))
        wallet_gid = academy.parent(gid)
        for pid in fielded:
            cid = card_versions.selected(db,gid,uid,pid)
            ref = academy.salary_ref(gid,day,pid)
            receipt = db.execute("SELECT 1 FROM league_ledger WHERE gid=? AND uid=? AND kind='salary' AND ref=?",
                                 (wallet_gid,uid,ref)).fetchone()
            if receipt and cid:
                db.execute('INSERT OR IGNORE INTO academy_salary_cards VALUES(?,?,?,?)',(wallet_gid,uid,day,cid))
            paid = day if receipt or db.execute('SELECT 1 FROM academy_salary_cards WHERE gid=? AND uid=? AND day=? AND copy_id=?',
                                                 (wallet_gid,uid,day,cid)).fetchone() else None
            db.execute('INSERT INTO league_contracts(gid,pid,uid,signed,paid_day,protected_until) VALUES(?,?,?,?,?,0) ON CONFLICT(gid,uid,pid) DO NOTHING',(gid,pid,uid,now,paid))
        if not charge:return 0
        due=[pid for pid, in db.execute('SELECT pid FROM league_contracts WHERE gid=? AND uid=? AND (paid_day IS NULL OR paid_day<>?)',(gid,uid,day))]
        salaries={p:self._salary_due(db,gid,uid,p,day) for p in due}
        cost=sum(salaries.values())
        if not cost:return 0
        balance,held=self._funds(db,wallet_gid,uid)
        support=self._salary_support_left(db,gid,uid,day)
        if balance-held+support<cost:
            raise ValueError(f'签约需自付今日日薪 {money(cost-min(cost,support))}（'+'、'.join(f'{self.tag(p)} {money(salaries[p])}' for p in due)+f'），可用资金只有 {money(balance-held)}。')
        net_cost=cost-min(cost,support)
        for pid in sorted(due):support-=self._pay_salary(db,gid,uid,pid,day,now,support)
        return net_cost

    def _salary_support_left(self,db,gid,uid,day):
        if gid.startswith(academy.PREFIX) or not db.execute('''SELECT 1 FROM league_payroll_qual
            WHERE gid=? AND uid=? AND earned>=date(?,'-7 days') AND earned<? LIMIT 1''',(gid,uid,day,day)).fetchone():
            return 0
        used,=db.execute("""SELECT coalesce(sum(delta),0) FROM league_ledger WHERE gid=? AND uid=?
            AND kind='salary_support' AND ref>=? AND ref<?""",(gid,uid,day+':',day+';')).fetchone()
        return max(0,PAYROLL_SUPPORT_CAP-used)

    def _salary_due(self,db,gid,uid,pid,day):
        amount=eco.SALARY[self.tier(pid)]
        return amount if gid.startswith(academy.PREFIX) else max(0,amount-reserves.paid(db,gid,uid,day,pid))

    def _pay_salary(self,db,gid,uid,pid,day,now,support=0):
        amount=self._salary_due(db,gid,uid,pid,day)
        wallet_gid = academy.parent(gid)
        ref = academy.salary_ref(gid,day,pid)
        credit=0
        if db.execute('INSERT OR IGNORE INTO league_ledger(gid,uid,delta,kind,ref,created) VALUES(?,?,?,?,?,?)',
                      (wallet_gid,uid,-amount,'salary',ref,now)).rowcount:
            credit=min(amount,support)
            if credit:
                db.execute('INSERT INTO league_ledger(gid,uid,delta,kind,ref,created) VALUES(?,?,?,?,?,?)',
                           (wallet_gid,uid,credit,'salary_support',ref,now))
            db.execute('UPDATE league_wallet SET balance=balance-? WHERE gid=? AND uid=?',(amount-credit,wallet_gid,uid))
        cid = card_versions.selected(db,gid,uid,pid)
        if cid:
            db.execute('INSERT OR IGNORE INTO academy_salary_cards VALUES(?,?,?,?)',(wallet_gid,uid,day,cid))
        db.execute('UPDATE league_contracts SET paid_day=? WHERE gid=? AND uid=? AND pid=?',(day,gid,uid,pid))
        return credit

    def settle_salaries(self,now=None):
        """Daily payroll.  A manager who cannot pay loses the most expensive unpaid players until the rest is
        affordable.  Managers in a match are skipped until it ends (their lineup is frozen)."""
        now=time.time() if now is None else now;day=eco.today(now);released=[]
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            db.execute("UPDATE league_wants SET status='expired',closed=? WHERE status='open' AND created<?",(now,now-WANT_DAYS*86400))
            for gid,uid in db.execute('SELECT DISTINCT gid,uid FROM league_lineup').fetchall():self._sync_contracts(db,gid,uid,now,charge=False)
            db.execute('DELETE FROM league_contracts WHERE NOT EXISTS (SELECT 1 FROM league_lineup l WHERE l.gid=league_contracts.gid AND l.pid=league_contracts.pid AND l.uid=league_contracts.uid)')
            owners=db.execute("SELECT DISTINCT gid,uid FROM league_contracts WHERE paid_day IS NULL OR paid_day<>? ORDER BY gid LIKE 'academy:%',gid,uid",(day,)).fetchall()
            for gid,uid in owners:
                if db.execute('SELECT 1 FROM cs_match_locks WHERE gid=? AND uid=?',(gid,uid)).fetchone():continue
                wallet_gid = academy.parent(gid)
                self._account(db,wallet_gid,uid)
                salaries={p:self._salary_due(db,gid,uid,p,day) for p, in db.execute(
                    'SELECT pid FROM league_contracts WHERE gid=? AND uid=? AND (paid_day IS NULL OR paid_day<>?)',(gid,uid,day))}
                due=sorted(salaries,key=lambda p:(-salaries[p],p))
                support=self._salary_support_left(db,gid,uid,day)
                balance,held=self._funds(db,wallet_gid,uid);available=balance-held+support
                # money frozen in the manager's own 求购 goes back to salaries before any player is released
                for wid,price in db.execute("SELECT id,price FROM league_wants WHERE gid=? AND buyer=? AND status='open' ORDER BY id DESC",(wallet_gid,uid)).fetchall():
                    if sum(salaries[p] for p in due)<=available:break
                    db.execute("UPDATE league_wants SET status='released',closed=? WHERE id=?",(now,wid));available+=price
                while due and sum(salaries[p] for p in due)>available:
                    pid=due.pop(0)
                    db.execute('DELETE FROM league_lineup WHERE gid=? AND uid=? AND pid=?',(gid,uid,pid))
                    db.execute('DELETE FROM league_contracts WHERE gid=? AND uid=? AND pid=?',(gid,uid,pid))
                    db.execute('INSERT OR IGNORE INTO league_ledger(gid,uid,delta,kind,ref,created) VALUES(?,?,?,?,?,?)',(wallet_gid,uid,0,'release',academy.salary_ref(gid,day,pid),now))
                    released.append((wallet_gid,uid,pid))
                for pid in due:support-=self._pay_salary(db,gid,uid,pid,day,now,support)
            for gid,uid,pid in db.execute('SELECT gid,uid,pid FROM league_reserves').fetchall():
                if db.execute('SELECT 1 FROM cs_match_locks WHERE gid=? AND uid=?',(gid,uid)).fetchone():continue
                cost=reserves.due(self,db,gid,uid,day,pid)
                if not cost:continue
                balance,held=self._funds(db,gid,uid)
                if balance-held<cost:
                    for wid,price in db.execute("SELECT id,price FROM league_wants WHERE gid=? AND buyer=? AND status='open' ORDER BY id DESC",(gid,uid)).fetchall():
                        if balance-held>=cost:break
                        db.execute("UPDATE league_wants SET status='released',closed=? WHERE id=?",(now,wid))
                        held-=price
                if balance-held<cost:
                    db.execute('DELETE FROM league_reserves WHERE gid=? AND uid=?',(gid,uid))
                    db.execute('INSERT OR IGNORE INTO league_ledger(gid,uid,delta,kind,ref,created) VALUES(?,?,0,\'release\',?,?)',
                               (gid,uid,reserves.wage_ref(day,pid),now))
                    released.append((gid,uid,pid))
                else:
                    reserves.pay(db,gid,uid,pid,day,now,cost)
        return released

    def set_reserve(self,gid,uid,pid,role,now=None):
        """Change the bench player or his assignment before a match, without altering the five starters."""
        now=time.time() if now is None else now
        if gid.startswith(academy.PREFIX) or (pid is not None and (not isinstance(pid,str) or pid not in self.by_id)):
            raise ValueError('请选择主队仓库里的选手。')
        if role is not None and (not isinstance(role,str) or role not in ROLES or pid is None):
            raise ValueError('请选择要替换的首发位置。')
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            self._account(db,gid,uid)
            self._match_free(db,gid,uid)
            old=reserves.slot(db,gid,uid)
            if pid is None:
                db.execute('DELETE FROM league_reserves WHERE gid=? AND uid=?',(gid,uid))
                return '已清空替补席，库存保留。'
            lineup=dict(db.execute('SELECT role,pid FROM league_lineup WHERE gid=? AND uid=?',(gid,uid)))
            if self.person(pid) in {self.person(p) for p in lineup.values()}:
                raise ValueError('同一名选手不能同时进入首发和替补席。')
            if role and role not in lineup:
                raise ValueError('替补只能替换已有首发的位置。')
            if not card_versions.selected(db,gid,uid,pid):
                raise ValueError('没有可用的选手卡（挂牌份数已预留）。')
            day=eco.today(now)
            cost=reserves.due(self,db,gid,uid,day,pid)
            balance,held=self._funds(db,gid,uid)
            if cost and balance-held<cost:
                raise ValueError(f'签约需先付替补日薪 {money(cost)}，可用资金只有 {money(balance-held)}。')
            reserves.pay(db,gid,uid,pid,day,now,cost)
            placed=old[2] if old and old[0]==pid else now
            db.execute('''INSERT INTO league_reserves VALUES(?,?,?,?,?) ON CONFLICT(gid,uid)
                DO UPDATE SET pid=excluded.pid,role=excluded.role,placed=excluded.placed''',(gid,uid,pid,role,placed))
            status=f'将代打 {role}' if role else '已在替补席待命'
            return f'{self.tag(pid)} {status}。'+(f'已付今日替补日薪 {money(cost)}。' if cost else '')

    def assign_group(self,gid,uid,pairs,now=None):
        gid,uid=str(gid),str(uid)
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            self._account(db,gid,uid)
            self._match_free(db,gid,uid)
            if len({r for r,p in pairs})!=len(pairs) or len({p for r,p in pairs})!=len(pairs):raise ValueError('位置和选手不能重复。')
            for role,pid in pairs:
                if role not in ROLES or pid not in self.by_id:raise ValueError('位置或选手无效。')
                if self._quantity(db,gid,uid,pid)-self._reserved(db,gid,uid,pid)<1:raise ValueError(f'{self.by_id[pid]["name"]} 没有可上阵库存（挂牌份数已预留）。')
            for role,pid in pairs:db.execute('DELETE FROM league_lineup WHERE gid=? AND uid=? AND (role=? OR pid=?)',(gid,uid,role,pid))
            db.executemany('INSERT INTO league_lineup VALUES(?,?,?,?,?)',[(gid,uid,r,p,time.time()) for r,p in pairs])
            self.check_people(db,gid,uid)
            return self._sync_contracts(db,gid,uid,now)

    def person(self,pid):
        """The real player behind a card: a legend card and his current card are the same person."""
        return (self.by_id.get(pid) or {}).get('person') or pid

    def check_people(self,db,gid,uid):
        """A lineup can field a player only once (his current card or his legend card)."""
        bench=reserves.slot(db,gid,uid)
        seen={self.person(bench[0]):bench[0]} if bench else {}
        for pid, in db.execute('SELECT pid FROM league_lineup WHERE gid=? AND uid=?',(gid,uid)):
            who=self.person(pid)
            if who in seen:
                if bench and self.person(bench[0])==who:raise ValueError('该选手已在替补席，请先移除替补再签约首发。')
                raise ValueError(f'{self.by_id[seen[who]]["name"]} 和 {self.by_id[pid]["name"]} 是同一名选手，不能同时上阵。')
            seen[who]=pid

    def unassign_group(self,gid,uid,role=None):
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE');self._match_free(db,gid,uid)
            if role:db.execute('DELETE FROM league_lineup WHERE gid=? AND uid=? AND role=?',(gid,uid,role))
            else:db.execute('DELETE FROM league_lineup WHERE gid=? AND uid=?',(gid,uid))
            self._sync_contracts(db,gid,uid,charge=False)

    def buyout(self,gid,uid,pid,role,now=None):
        raise ValueError('买断已取消：现在每个人的卡池独立，用自己的卡就能上阵，多人可以同时上阵同一名选手。')

    def decompose_card(self,gid,uid,pid,n,now=None):
        """Web page: decompose n copies of one card (listed and fielded copies are kept)."""
        if pid not in self.by_id or not isinstance(n,int) or isinstance(n,bool) or n<1:raise ValueError('分解请求无效，请刷新页面。')
        return self.decompose(gid,uid,'',now,card=(pid,n))

    def duplicate_decompose_plan(self,db,gid,uid,versions,*,inv=None,reserved=None,fielded=None):
        if inv is None:
            inv=db.execute('SELECT pid,qty FROM league_inventory WHERE gid=? AND uid=?',(gid,uid)).fetchall()
        if reserved is None:
            reserved=eco.listed_inventory(db,gid,uid)
        if fielded is None:
            fielded=self._reserved_players(db,gid,uid)
        if not any(qty>1 for _,qty in inv):
            return {}
        tables={name for name, in db.execute("SELECT name FROM sqlite_master WHERE name IN ('cs_matches','cs_tourneys')")}
        locked=academy.event_copies(db,gid,uid) if 'cs_tourneys' in tables else set()
        if 'cs_matches' in tables:
            locked.update(cid for cid, in db.execute("""SELECT json_extract(player.value,'$.training_copy')
                FROM cs_match_locks l JOIN cs_matches m ON m.id=l.mid AND m.gid=l.gid
                CROSS JOIN json_each(m.state,'$.rosters') squad CROSS JOIN json_each(squad.value) player
                WHERE l.gid=? AND l.uid=? AND json_extract(m.state,'$.uids[' || squad.key || ']')=l.uid""", (gid,uid)))
        plan={}
        for pid,qty in inv:
            keep=max(1,reserved.get(pid,0)+(pid in fielded))
            if pid not in self.by_id or qty<=keep:
                continue
            eligible=[c['id'] for c in reversed(versions.get(pid,[])) if card_versions.is_ordinary(c) and c['id'] not in locked]
            if eligible:
                plan[pid]=eligible[:qty-keep]
        return plan

    def duplicate_decompose_preview(self,plan):
        count=sum(map(len,plan.values()))
        total=sum(eco.DECOMPOSE[self.tier(pid)]*len(ids) for pid,ids in plan.items())
        key=sha256(json.dumps((plan,total),sort_keys=True).encode()).hexdigest() if count else None
        return dict(spare=count,spare_value=total,spare_key=key)

    def decompose_duplicates(self,db,gid,uid,now,*,expected=None):
        wallet_gid=academy.parent(gid)
        self._account(db,wallet_gid,uid)
        versions=card_versions.cards(db,gid,uid,now).get(uid,{})
        plan=self.duplicate_decompose_plan(db,gid,uid,versions)
        preview=self.duplicate_decompose_preview(plan)
        if expected is not None and expected != preview['spare_key']:
            raise ValueError('可分解卡牌已变动，请刷新仓库后重新确认。')
        if not plan:
            raise ValueError('没有可分解的重复选手卡。')
        db.executemany('DELETE FROM player_copies WHERE id=?', ((cid,) for ids in plan.values() for cid in ids))
        for pid,ids in plan.items():
            db.execute('UPDATE league_inventory SET qty=qty-? WHERE gid=? AND uid=? AND pid=?',(len(ids),gid,uid,pid))
        return self._credit_decompose(db,wallet_gid,uid,[(pid,len(ids)) for pid,ids in plan.items()],now)

    def _credit_decompose(self,db,gid,uid,plan,now):
        total=sum(eco.DECOMPOSE[self.tier(pid)]*n for pid,n in plan)
        db.execute('UPDATE league_wallet SET balance=balance+? WHERE gid=? AND uid=?',(total,gid,uid))
        db.execute('INSERT INTO league_ledger(gid,uid,delta,kind,ref,created) VALUES(?,?,?,?,?,?)',
                   (gid,uid,total,'decompose',f'{int(now*1000)}:{secrets.token_hex(3)}',now))
        count=sum(n for _,n in plan)
        by_tier={}
        for pid,n in plan:by_tier[self.tier(pid)]=by_tier.get(self.tier(pid),0)+n
        detail=' / '.join(f'{t}×{by_tier[t]}' for t in eco.TIERS if t in by_tier)
        head=f'分解 {count} 份（{detail}）' if len(plan)>1 else f'分解 {self.tag(plan[0][0])} ×{count}'
        return f'{head}，获得 {money(total)}。'

    def decompose(self,gid,uid,text,now=None,card=None,*,expected=None):
        gid,uid=str(gid),str(uid);now=time.time() if now is None else now
        args=text.split()
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            if not card and args in (['重复'],['全部重复']):
                return self.decompose_duplicates(db,gid,uid,now,expected=expected)
            self._account(db,gid,uid)
            fielded=self._reserved_players(db,gid,uid)
            plan=[]
            if card:
                pid,n=card
                spare=self._quantity(db,gid,uid,pid)-self._reserved(db,gid,uid,pid)-(pid in fielded)
                if spare<n:raise ValueError(f'{self.tag(pid)} 可分解 {max(0,spare)} 份（上阵和挂牌的份数不能分解）。')
                plan.append((pid,n))
            elif len(args) in (1,2):
                pid=resolve_player(args[0],self.players)['id']
                if len(args)==2 and not args[1].isdigit():raise ValueError('用法：#分解 NiKo 2 或 #分解 重复')
                n=int(args[1]) if len(args)==2 else 1
                spare=self._quantity(db,gid,uid,pid)-self._reserved(db,gid,uid,pid)-(pid in fielded)
                if n<1:raise ValueError('分解数量至少为1。')
                if spare<n:raise ValueError(f'{self.tag(pid)} 可分解 {max(0,spare)} 份（上阵和挂牌的份数不能分解）。')
                plan.append((pid,n))
            else:raise ValueError('用法：#分解 NiKo 2 或 #分解 重复')
            for pid,n in plan:
                qty=self._quantity(db,gid,uid,pid)
                card_versions.consume(db,gid,uid,pid,n)
                if qty==n:db.execute('DELETE FROM league_inventory WHERE gid=? AND uid=? AND pid=?',(gid,uid,pid))
                else:db.execute('UPDATE league_inventory SET qty=qty-? WHERE gid=? AND uid=? AND pid=?',(n,gid,uid,pid))
            return self._credit_decompose(db,gid,uid,plan,now)

    def _tradeup_spare(self,db,gid,uid,keep_one):
        """Copies usable in a 汰换合同: owned minus listed minus fielded (keep_one: also keep one of each, for auto picks)."""
        reserved=eco.listed_inventory(db,gid,uid)
        picked=coaches.picked(db,gid,uid)
        out={}
        for cid,qty in coaches.owned(db,gid,uid):
            n=qty-max(int(keep_one),reserved.get(cid,0)+int(cid==picked))
            if n>0:out[cid]=n
        fielded=self._reserved_players(db,gid,uid)
        versions=card_versions.cards(db,gid,uid).get(uid,{}) if keep_one else {}
        for pid,qty in db.execute('SELECT pid,qty FROM league_inventory WHERE gid=? AND uid=?',(gid,uid)).fetchall():
            if pid not in self.by_id:continue
            keep=reserved.get(pid,0)+(pid in fielded)
            if keep_one:keep=max(1,keep)
            n=qty-keep
            if keep_one:n=min(n,card_versions.ordinary_count(versions.get(pid,[])))
            if n>0:out[pid]=n
        return out

    def tradeup_options(self,db,gid,uid):
        """Per tier: duplicate copies an auto 汰换 can use, and how many contracts that makes (web page and #汰换)."""
        return self.tradeup_counts(self._tradeup_spare(db,gid,uid,True))

    def tradeup_counts(self,spare):
        out={}
        for t,nxt in TRADEUP_NEXT.items():
            n=sum(q for p,q in spare.items() if self.tier(p)==t)
            out[t]={'next':nxt,'spare':n,'contracts':n//TRADEUP_N,'need':TRADEUP_N}
        return out

    def tradeup_cards(self,gid,uid,pids,now=None,rng=None):
        """Web page: one contract from explicit card IDs."""
        if not isinstance(pids,list) or len(pids)!=TRADEUP_N or not all(isinstance(p,str) and (p in self.by_id or p in coaches.BY_ID) for p in pids):
            raise ValueError('汰换请求无效，请刷新页面。')
        return self.tradeup(gid,uid,'',now,rng,pids=pids)

    def tradeup_auto(self,gid,uid,tier,times=1,now=None,rng=None):
        """Web page: auto contracts from duplicates of one tier."""
        if not isinstance(tier,str) or tier not in TRADEUP_NEXT or type(times) is not int:
            raise ValueError('汰换请求无效，请刷新页面。')
        return self.tradeup(gid,uid,f'{tier} {times}',now,rng)

    def tradeup(self,gid,uid,text,now=None,rng=None,pids=None):
        """Turn same-tier player or coach copies into a card from the combined next tier."""
        gid,uid=str(gid),str(uid);now=time.time() if now is None else now
        rng=rng or secrets.SystemRandom()
        args=[a for a in re.split(r'[\s,，、;；]+',text.strip()) if a]
        if args and args[0]=='教练':
            raise ValueError('教练已加入普通汰换。发 #汰换 C 或 #汰换 B 自动选卡，手选时教练写作 教练:名字。')
        def card_name(pid):
            return (coaches.BY_ID.get(pid) or self.by_id[pid])['name']
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            self._account(db,gid,uid)
            if pids is None and not args:
                opts=self.tradeup_options(db,gid,uid)
                lines=[f'汰换合同：{TRADEUP_N} 张同档卡换 1 张高一档的随机卡。选手和教练可混用，产出同档每张卡等概率。支持 C→B、B→A。']
                for t,o in opts.items():
                    lines.append(f'{t}→{o["next"]}：你有 {o["spare"]} 份 {t} 档重复卡，可签 {o["contracts"]} 份'+(f'（#汰换 {t}）' if o['contracts'] else ''))
                lines.append(f'自动只用重复卡。也可 #汰换 卡名1 … 卡名{TRADEUP_N} 手选，教练写作 教练:名字。上阵和挂牌的份数保留。')
                return '\n'.join(lines)
            if pids is None and args[0].upper() in TRADEUP_NEXT and len(args)<=2:
                tier=args[0].upper()
                if len(args)==2 and not args[1].isdigit():raise ValueError('用法：#汰换 C 或 #汰换 C 3（连签 3 份）')
                times=int(args[1]) if len(args)==2 else 1
                if not 1<=times<=TRADEUP_MAX_TIMES:raise ValueError(f'一次可签 1–{TRADEUP_MAX_TIMES} 份汰换合同。')
                spare={p:q for p,q in self._tradeup_spare(db,gid,uid,True).items() if self.tier(p)==tier}
                have=sum(spare.values())
                if have<TRADEUP_N*times:
                    raise ValueError(f'{tier} 档重复卡只有 {have} 份，{times} 份合同需要 {TRADEUP_N*times} 份。'
                                     f'\n也可 #汰换 卡名1 … 卡名{TRADEUP_N} 手选同档卡。上阵和挂牌的份数保留。')
                contracts=[]
                for _ in range(times):
                    picked=[]
                    for _ in range(TRADEUP_N):
                        pid=min(spare,key=lambda p:(-spare[p],card_name(p).casefold()))
                        picked.append(pid);spare[pid]-=1
                        if not spare[pid]:del spare[pid]
                    contracts.append(picked)
            else:
                if pids is None and len(args)<=2 and args[0].upper() in ('A','S','L','传说'):
                    raise ValueError('A 及以上的卡不能汰换：只有 C→B、B→A 两种合同。')
                names=pids if pids is not None else args
                if len(names)!=TRADEUP_N:
                    raise ValueError(f'一份合同需要 {TRADEUP_N} 张同档卡。同名可重复填写，也可用 #汰换 C 或 #汰换 B 自动签约。')
                if pids is not None:chosen=list(names)
                else:chosen=[self.resolve_want_card(n.replace('教练:','教练 ',1) if n.startswith('教练:') else n) for n in names]
                tiers={self.tier(p) for p in chosen}
                if len(tiers)!=1:raise ValueError(f'{TRADEUP_N} 张卡必须同一档：'+'、'.join(self.tag(p) for p in dict.fromkeys(chosen)))
                tier=tiers.pop()
                if tier not in TRADEUP_NEXT:raise ValueError(f'{eco.TIER_ZH[tier]} 档卡不能汰换：只有 C→B、B→A 两种合同。')
                spare=self._tradeup_spare(db,gid,uid,False)
                for pid in dict.fromkeys(chosen):
                    if spare.get(pid,0)<chosen.count(pid):
                        raise ValueError(f'{self.tag(pid)} 可用 {spare.get(pid,0)} 份，你写了 {chosen.count(pid)} 份（上阵和挂牌的份数不能汰换）。')
                contracts=[chosen]
            target=TRADEUP_NEXT[tier]
            pool=[p['id'] for p in self.drawable if self.tier(p['id'])==target and p.get('pool')!='legend']
            pool.extend(c['id'] for c in coaches.by_tier(target))
            if not pool:raise ValueError(f'卡池里暂时没有 {target} 档卡，汰换合同暂停。')
            lines=[]
            for picked in contracts:
                for pid in dict.fromkeys(picked):
                    n=picked.count(pid)
                    if pid in coaches.BY_ID:
                        coaches.take(db,gid,uid,pid,n)
                        continue
                    card_versions.consume(db,gid,uid,pid,n)
                    if self._quantity(db,gid,uid,pid)==n:db.execute('DELETE FROM league_inventory WHERE gid=? AND uid=? AND pid=?',(gid,uid,pid))
                    else:db.execute('UPDATE league_inventory SET qty=qty-? WHERE gid=? AND uid=? AND pid=?',(n,gid,uid,pid))
                got=rng.choice(pool)
                if got in coaches.BY_ID:
                    coaches.give(db,gid,uid,got)
                    quantity=coaches.qty(db,gid,uid,got)
                else:
                    db.execute('INSERT INTO league_inventory VALUES(?,?,?,1) ON CONFLICT(gid,uid,pid) DO UPDATE SET qty=qty+1',(gid,uid,got))
                    card_origins.minted(db,gid,uid,got,'tradeup')
                    quantity=self._quantity(db,gid,uid,got)
                db.execute('INSERT INTO league_tradeup_log(gid,uid,tier,inputs,pid,at) VALUES(?,?,?,?,?,?)',(gid,uid,tier,json.dumps(picked),got,now))
                used='、'.join((f'教练 {card_name(p)}' if p in coaches.BY_ID else card_name(p))
                              +(f'×{picked.count(p)}' if picked.count(p)>1 else '') for p in dict.fromkeys(picked))
                lines.append(f'{used} → {self.tag(got)}（现有 {quantity} 份）')
            head=f'汰换合同完成：{len(contracts)} 份 {tier}→{target}' if len(contracts)>1 else f'汰换合同完成：{tier}×{TRADEUP_N} → {target}'
            return '\n'.join([head]+lines)

    def roster_group(self,gid,uid,*,youth=False):
        gid,uid=str(gid),str(uid)
        scope=academy.PREFIX+gid if youth else gid
        with self.connect() as db:
            db.execute('BEGIN')
            if youth and not self.has_academy(gid,uid,db):
                return '你还没有青训队。可在联赛网页的「我的 → 阵容」切换到青训队创建。'
            rows=dict(db.execute('SELECT role,pid FROM league_lineup WHERE gid=? AND uid=?',(scope,uid)))
            training=player_training.lineup_progress(self,db,scope,uid,rows)
            bench=reserves.public(self,db,scope,uid)
            youth_name=academy.display_name(db,gid,uid) if youth else None
        lines=['你的本群青训队', youth_name] if youth else ['你的本群梦之队']
        for r,label in ROLES.items():
            if r not in rows:lines.append(f'{r}（{label}）：空位');continue
            pid=rows[r];t=self.tier(pid);off=r!=self.position(pid)
            lines.append(f'{r}（{label}）：{self.tag(pid)}'+(f'（打这个位置是{self.grade_at(pid,r)}级）' if off else '')+f' · 日薪{money(eco.SALARY[t])}')
            if r in training:
                slot = training[r]
                title, detail = player_training.training_text(slot)
                lines.append('  ' + ' · '.join(filter(None, (f"位置 {slot['rating']:.2f}★", title, detail))))
        total=sum(eco.SALARY[self.tier(p)] for p in rows.values())
        if bench:
            use=f'代打 {bench["role"]}' if bench['role'] in rows else '待命'
            lines.append(f'替补：{self.tag(bench["pid"])} · {use} · 今日出战 {bench["used"]}/{bench["limit"]} · 日薪 {money(bench["salary"])}')
            total+=bench['salary']
        lines.append(f'每日薪水合计 {money(total)}；资金不足时会自动解约最贵的选手。')
        return '\n'.join(lines)

    def has_academy(self,gid,uid,db=None):
        if db is None:
            with self.connect() as connection:
                return self.has_academy(gid,uid,connection)
        return db.execute('SELECT 1 FROM academy_clubs WHERE gid=? AND uid=?',(gid,uid)).fetchone() is not None

    def pool_text(self):
        names={t:[p['id'] for p in sorted(self.drawable,key=lambda x:x['name'].casefold()) if self.tier(p['id'])==t] for t in eco.TIERS}
        prices='/'.join(money(p) for p in eco.PAID_PRICES)
        legends=len(names['L'])
        lines=[f'卡池 {len(self.drawable)} 人（评分前 {eco.DRAW_POOL}'+(f' + 传说 {legends}' if legends else '')+'）与爆率（同档内等概率）','评级按主位置：每个位置单独评 S/A/B/C，放到别的位置按那个位置的标准算。']
        for t in eco.TIERS:
            lines.append(f'{eco.TIER_ZH[t]} 档 {len(names[t])} 人 · 爆率 {eco.RATES[t]*100:g}% · 日薪 {money(eco.SALARY[t])} · 分解 {money(eco.DECOMPOSE[t])}')
        if legends:lines.append(f'传说卡：巅峰时期的传奇选手，如 s1mple(2021)；单独 {eco.RATES["L"]*100:g}% 爆率、不进保底，和他的现役卡算同一人，不能同时上阵。')
        for t in ('L','S','A'):
            lines.append(f'{eco.TIER_ZH[t]}：'+'；'.join(eco.POSITION_ZH[pos]+' '+'、'.join(self.by_id[p]['name'] for p in names[t] if self.position(p)==pos) for pos in eco.POSITIONS if any(self.position(p)==pos for p in names[t])))
        lines.append(f'保底：{eco.A_PITY} 抽内必出 A 以上；S 硬保底初始为 {eco.S_PITY} 抽，每触发一次加 {eco.S_PITY_STEP} 抽，上限 {eco.S_PITY_MAX} 抽。硬保底前 {eco.S_PITY-eco.S_SOFT_START-1} 抽逐抽提率，提前抽到 S 重置本轮进度，传奇不重置 S 进度。保底按群计算。')
        lines.append(f'免费抽：北京时间每 2 小时（0、2、4…22 点）发 {eco.FREE_PER_SLOT} 张，没抽的累计，最多存 {eco.FREE_CAP} 张，一天最多免费 {eco.FREE_PER_DAY} 抽。'
                     f'没有免费抽时可付费，依次 {prices}，每天 {len(eco.PAID_PRICES)} 次（北京时间0点重置）；抽卡券优先使用且不占次数。')
        lines.append('每个人的卡池独立：抽到的卡只归自己用，多人可以同时上阵同一名选手；重复卡可交易或分解。')
        if len(self.by_id)>len(self.drawable):lines.append(f'以前抽到的卡池外选手（原 {len(self.by_id)} 人卡池）照常可以上阵、交易和分解，只是不会再抽到。')
        return '\n'.join(lines)

    def ledger_page(self, db, gid, uid, direction, before=None):
        balance, held = self._funds(db, gid, uid)
        conditions = {'all': '', 'income': ' AND l.delta > 0', 'expense': ' AND l.delta < 0'}
        where = conditions[direction]
        params = [gid, uid]
        if before is not None:
            where += ' AND l.id < ?'
            params.append(before)
        rows = db.execute('''
            SELECT l.id,l.created,l.delta,l.kind,l.ref,coalesce(t.pid,w.pid),s.offered,s.wanted
            FROM league_ledger l
            LEFT JOIN league_trades t ON l.kind='trade' AND t.id=CAST(l.ref AS INTEGER) AND t.gid=l.gid
            LEFT JOIN league_wants w ON l.kind='want' AND w.id=CAST(l.ref AS INTEGER) AND w.gid=l.gid
            LEFT JOIN league_swaps s ON l.kind='swap' AND s.id=CAST(l.ref AS INTEGER) AND s.gid=l.gid
            WHERE l.gid=? AND l.uid=?''' + where + ' ORDER BY l.id DESC LIMIT 31', params).fetchall()

        def card_name(pid):
            return (self.by_id.get(pid) or coaches.BY_ID.get(pid) or {}).get('name', pid)

        entries = []
        for entry_id, created, delta, kind, ref, pid, offered, wanted in rows[:30]:
            detail = ''
            if kind in ('salary', 'salary_support', 'release'):
                detail = card_name(ref.rsplit(':', 1)[-1])
            elif kind == 'swap' and offered and wanted:
                given, received = (offered, wanted) if delta < 0 else (wanted, offered)
                detail = f'付出 {card_name(given)} · 换入 {card_name(received)}'
            elif pid:
                detail = card_name(pid)
            if ref.isdecimal() and kind in ('trade','want','swap','match','tourney','academy_prize','bet','bet_win','bet_refund'):
                detail = ' · '.join(filter(None, (detail, '#' + ref)))
            entries.append(dict(id=entry_id, created=created, delta=delta, kind=kind, detail=detail))
        through,=db.execute("SELECT date(max(earned),'+7 days') FROM league_payroll_qual WHERE gid=? AND uid=?",(gid,uid)).fetchone()
        return dict(balance=balance, held=held, available=balance-held, entries=entries,
                    support_through=through if through and through>=eco.today() else None,
                    next_before=rows[29][0] if len(rows) > 30 else None)

    def funds_text(self,gid,uid):
        with self.connect() as db:
            balance,held=self._funds(db,gid,uid)
            count,spent=self._draw_day(db,gid,uid,eco.today())
            quota=self.draw_quota(db,gid,uid)
            since_a,since_s,total=self._pity(db,gid,uid)
            s_pity=self.s_pity_limit(db,gid,uid)
            vouchers,guaranteed,_=self.draw_tickets(db,gid,uid)
            fielded=[p for p, in db.execute('SELECT pid FROM league_lineup WHERE gid=? AND uid=?',(gid,uid))]
            bench=reserves.slot(db,gid,uid)
            recent=db.execute("SELECT delta,kind,ref FROM league_ledger WHERE gid=? AND uid=? AND kind IN ('salary','salary_support','release','refund','buyout','decompose','draw','match','tourney','bet','bet_win','bet_refund') ORDER BY id DESC LIMIT 5",(gid,uid)).fetchall()
        nxt=0 if vouchers else quota['next_price']
        salary=sum(eco.SALARY[self.tier(p)] for p in fielded)+(eco.SALARY[self.tier(bench[0])]//2 if bench else 0)
        kinds={'salary':'日薪','salary_support':'赛事工资补贴','release':'欠薪解约','buyout':'买断','decompose':'分解','draw':'付费抽卡','match':'排位奖励','tourney':'赛事奖金','academy_prize':'青训杯奖金','refund':'补发',
               'bet':'竞猜下注','bet_win':'竞猜派彩','bet_refund':'竞猜退款'}
        lines_extra=[f'抽卡券：{vouchers} 张（不占每日次数）'] if vouchers else []
        if guaranteed:lines_extra.append(f'其中 {guaranteed} 张为 S 保底补偿券，下一抽优先使用，保留常规保底进度。')
        lines=[f'本群游戏资金：{money(balance)}',f'报价/求购冻结：{money(held)}　可用：{money(balance-held)}',
               f'免费抽：{quota["free"]}/{eco.FREE_CAP} 张'+('（已存满，暂停累计）' if quota['free']>=eco.FREE_CAP else f'，下一批 {eco.FREE_PER_SLOT} 张 {eco.clock(quota["next_free_at"])} 发放'),
               f'今日抽卡：{count} 次（付费 {quota["paid"]}/{quota["paid_max"]}），已花 {money(spent)}；下一抽：'+('今日付费已满' if nxt is None else ('免费' if nxt==0 else money(nxt))),
               f'保底进度：距A+ {eco.A_PITY-since_a} 抽，距S {eco.s_pity_remaining(since_s,s_pity)} 抽（本轮 S 硬保底 {s_pity} 抽，累计 {total} 抽）',
               f'上阵日薪合计：{money(salary)}/天']+lines_extra
        if recent:
            def item(d,k,r):
                pid=r.rsplit(':',1)[-1]
                who=self.by_id[pid]['name']+' ' if k in ('salary','release') and pid in self.by_id else ''
                return f'{kinds.get(k,k)} {who}'+(('+' if d>0 else '')+money(d) if d else '')
            lines.append('最近流水：'+'；'.join(item(*r) for r in recent))
        return '\n'.join(lines)

    def _match_free(self,db,gid,uid):
        row=db.execute('SELECT mid FROM cs_match_locks WHERE gid=? AND uid=?',(gid,uid)).fetchone()
        if row:raise ValueError(f'比赛 #{row[0]} 进行中或邀请待处理，暂时无法执行此操作。请先结束比赛或取消邀请。')

    def inventory_text(self,gid,uid,page=1):
        with self.connect() as db:
            rows=[r for r in db.execute('SELECT pid,qty FROM league_inventory WHERE gid=? AND uid=?',(str(gid),str(uid))).fetchall() if r[0] in self.by_id]
            reservations=eco.listed_inventory(db,str(gid),str(uid))
        if not rows:return '本群暂无选手，发送 #抽卡 打开抽卡网页。'
        rows.sort(key=lambda r:(eco.TIERS.index(self.tier(r[0])),self.by_id[r[0]]['name'].casefold()))
        pages=(len(rows)+19)//20
        if not 1<=page<=pages:return f'页码范围：1–{pages}。'
        dupes=sum(n-1 for p,n in rows if n>1)
        return '\n'.join([f'本群库存 · {len(rows)} 位 / {sum(n for p,n in rows)} 份 · {page}/{pages}页']+[f'{self.tag(p)} ×{n}'+(f'（挂牌预留{reservations[p]}）' if reservations.get(p) else '') for p,n in rows[(page-1)*20:page*20]]+([f'重复卡 {dupes} 份，可 #分解 重复 换资金。'] if dupes else []))

    def band(self,pid,amount,what='价格'):
        """Trade price band of the card's tier (eco.PRICE_BAND), else ValueError."""
        lo,hi=eco.PRICE_BAND[self.tier(pid)]
        if not isinstance(amount,int) or isinstance(amount,bool) or not lo<=amount<=hi:
            raise ValueError(f'{self.tag(pid)} 的{what}须在 {money(lo)} 到 {money(hi)} 之间（{self.tier(pid)} 档成交价范围）。')

    def listing(self,gid,uid,pid,price,copy_id=None,seller_note='',*,auto_accept=False):
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            self._check_listing_owner(db,gid,uid)
            return self._insert_listing(db,gid,uid,pid,price,copy_id,seller_note,auto_accept=auto_accept)

    def _check_listing_owner(self,db,gid,uid):
        self._account(db,gid,uid)
        if _alt():_alt().check_active(db,gid,uid)

    def _insert_listing(self,db,gid,uid,pid,price,copy_id,seller_note,*,auto_accept=False):
        if type(auto_accept) is not bool:
            raise ValueError('自动接受报价须明确选择开启或关闭。')
        seller_note=listing_note(seller_note)
        # The fielded copy stays; spare copies (owned - listed - fielded) can be listed without leaving the lineup.
        if pid not in self.by_id and pid not in coaches.BY_ID:raise ValueError('这张卡不存在。')
        if self._spare(db,gid,uid,pid)<1:
            if pid in self.by_id and db.execute('SELECT 1 FROM league_lineup WHERE gid=? AND uid=? AND pid=?',(gid,uid,pid)).fetchone():
                raise ValueError('这位选手只有上阵的那一份（或其余份数已挂牌），请先 #梦之队 下阵 对应位置，再挂牌。')
            raise ValueError(f'{self.tag(pid)} 没有可挂牌库存（上阵和已挂牌的份数已预留）。')
        if not isinstance(price,int) or price<=0:raise ValueError('底价无效。')
        self.band(pid,price,'底价')
        cid=card_versions.available(db,gid,uid,pid,copy_id) if pid in self.by_id else None
        lid=db.execute("""INSERT INTO league_listings(gid,seller,pid,min_price,status,created,auto_accept)
            VALUES(?,?,?,?,'open',?,?)""",(gid,uid,pid,price,time.time(),int(auto_accept))).lastrowid
        if seller_note:
            db.execute('INSERT INTO league_listing_notes(listing_id,seller_note) VALUES(?,?)', (lid,seller_note))
        if cid:
            db.execute('INSERT INTO copy_listings VALUES(?,?)',(lid,cid))
        return lid

    def manage_listings(self,gid,uid,action,items,request_id):
        """Apply the displayed batch once, rolling back every row on a conflict."""
        if not isinstance(request_id,str) or not re.fullmatch(r'[a-zA-Z0-9-]{16,64}',request_id):
            raise ValueError('操作编号无效，请刷新后重试。')
        if action not in ('batch_list','reprice') or not isinstance(items,list) or not 1<=len(items)<=100:
            raise ValueError('一次请选择 1 到 100 张卡。')
        payload=json.dumps([action,items],sort_keys=True,ensure_ascii=True)
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            old=db.execute('SELECT payload,msg FROM league_market_batches WHERE gid=? AND uid=? AND rid=?',(gid,uid,request_id)).fetchone()
            if old:
                if old[0]!=payload:raise ValueError('操作编号已使用，请重新提交。')
                return old[1]
            self._check_listing_owner(db,gid,uid)
            seen=set()
            count=closed=0
            for item in items:
                if not isinstance(item,dict):raise ValueError('挂牌参数无效。')
                price=item.get('price')
                if isinstance(price,str) and len(price)<=24:price=parse_money(price)
                if type(price) is not int or not 0<price<=10**12:raise ValueError('请输入正整数游戏币。')
                if action=='batch_list':
                    pid=item.get('pid')
                    if not isinstance(pid,str) or (pid not in self.by_id and pid not in coaches.BY_ID):raise ValueError('卡牌无效。')
                    cid=item.get('copy_id')
                    qty=item.get('qty',1)
                    if type(qty) is not int or not 1<=qty<=100-count or (cid is not None and (qty!=1 or pid in coaches.BY_ID)):
                        raise ValueError('每批最多 100 张，指定版本每张限挂一份。')
                    for _ in range(qty):
                        self._insert_listing(db,gid,uid,pid,price,cid,item.get('seller_note',''),
                                             auto_accept=item.get('auto_accept',False))
                    count+=qty
                else:
                    lid=item.get('id')
                    if type(lid) is not int or not 0<lid<2**63 or lid in seen:raise ValueError('挂牌编号无效或重复。')
                    seen.add(lid)
                    row=db.execute("SELECT pid,min_price FROM league_listings WHERE id=? AND gid=? AND seller=? AND status='open'",(lid,gid,uid)).fetchone()
                    if not row:raise ValueError(f'挂牌 #{lid} 已结束或不是你在本群的挂牌。')
                    if type(item.get('previous')) is not int or row[1]!=item['previous']:raise ValueError(f'挂牌 #{lid} 底价已变动，请刷新后重试。')
                    self.band(row[0],price,'底价')
                    if price==row[1]:continue
                    db.execute('UPDATE league_listings SET min_price=? WHERE id=?',(price,lid))
                    closed+=db.execute("UPDATE league_offers SET status='closed' WHERE listing_id=? AND status='active' AND amount<?",(lid,price)).rowcount
                    count+=1
            msg=(f'已挂牌 {count} 张卡。' if action=='batch_list' else f'已更新 {count} 条挂牌底价，释放 {closed} 笔低于新底价的报价。')
            db.execute('INSERT INTO league_market_batches VALUES(?,?,?,?,?)',(gid,uid,request_id,payload,msg))
            return msg

    def offer(self,gid,uid,lid,amount,*,bargain=False):
        oid,_=self.submit_offer(gid,uid,lid,amount,bargain=bargain)
        return oid

    def submit_offer(self,gid,uid,lid,amount,*,bargain=False):
        """Create a quote and, if authorized by the listing, settle it in the same transaction."""
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            self._account(db,gid,uid)
            if _alt():_alt().check_active(db,gid,uid)
            row=db.execute("SELECT seller,min_price,pid,auto_accept FROM league_listings WHERE id=? AND gid=? AND status='open'",(lid,gid)).fetchone()
            if not row:raise ValueError('挂牌不存在、已结束或不属于本群。')
            seller,price,pid,auto_accept=row
            if seller==uid:raise ValueError('不能给自己的挂牌出价。')
            self.band(pid,amount,'出价')
            if bargain and amount>=price:raise ValueError('还价须低于挂牌价，达到挂牌价请直接出价。')
            if not bargain and amount<price:raise ValueError(f'出价不能低于底价 {money(price)}。你也可以选择还价。')
            oid=self._reserve_offer(db,gid,uid,lid,amount)
            if auto_accept and amount>=price:
                return oid,self._settle_offer(db,gid,seller,oid,automatic=True)
            who=inbox.manager_name(db,gid,uid)
            inbox.record(db,gid,seller,'offer',oid,'收到新的还价' if bargain else '挂牌收到新报价',
                         f'{who} 为 {self.tag(pid)} 报价 {quote_money(amount)}。','listing',lid)
            return oid,None

    def _reserve_offer(self,db,gid,buyer,lid,amount):
        db.execute("UPDATE league_offers SET status='replaced' WHERE listing_id=? AND buyer=? AND status='active'",(lid,buyer))
        balance,held=self._funds(db,gid,buyer)
        if amount>balance-held:raise ValueError(f'可用资金不足，当前可用 {money(balance-held)}。')
        return db.execute("INSERT INTO league_offers(listing_id,gid,buyer,amount,status,created) VALUES(?,?,?,?,'active',?)",
                          (lid,gid,buyer,amount,time.time())).lastrowid

    def counter(self,gid,seller,oid,amount):
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            row=db.execute("""SELECT l.pid,o.amount,o.buyer,l.id FROM league_offers o JOIN league_listings l ON l.id=o.listing_id AND l.gid=o.gid
                WHERE o.id=? AND o.gid=? AND l.seller=? AND o.status='active' AND l.status='open'""",(oid,gid,seller)).fetchone()
            if not row:raise ValueError('只能对自己挂牌上的有效报价回价。')
            self._check_listing_owner(db,gid,seller)
            self.band(row[0],amount,'卖家回价')
            if amount<=row[1]:raise ValueError('卖家回价应高于买家报价，要按买家报价成交请点接受。')
            prior=db.execute('SELECT id,amount FROM league_counteroffers WHERE offer_id=?',(oid,)).fetchone()
            if prior:
                if prior[1]==amount:return prior[0]
                raise ValueError('已有待处理的回价，请先撤回。')
            cid=db.execute('INSERT INTO league_counteroffers(offer_id,amount) VALUES(?,?)',(oid,amount)).lastrowid
            inbox.record(db,gid,row[2],'counter',cid,'卖家给你回价了',f'{self.tag(row[0])} · 你的报价 {quote_money(row[1])}，卖家回价 {quote_money(amount)}。','listing',row[3])
            return cid

    def respond_counter(self,gid,uid,cid,action):
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            row=db.execute("""SELECT o.listing_id,l.seller,o.buyer,c.amount,l.pid FROM league_counteroffers c
                JOIN league_offers o ON o.id=c.offer_id JOIN league_listings l ON l.id=o.listing_id AND l.gid=o.gid
                WHERE c.id=? AND l.gid=? AND l.status='open' AND o.status='active'""",(cid,gid)).fetchone()
            if not row:raise ValueError('回价已失效，请刷新挂牌。')
            lid,seller,buyer,price,pid=row
            if (action=='withdraw' and uid==seller) or (action=='decline' and uid==buyer):
                db.execute('DELETE FROM league_counteroffers WHERE id=?',(cid,))
                if action=='decline':
                    inbox.record(db,gid,seller,'counter_declined',cid,'买家拒绝了你的回价',f'{self.tag(pid)} · 回价 {quote_money(price)}，原买价继续有效。','listing',lid)
                return '卖家回价已结束，原买家报价继续有效。'
            if action!='accept' or uid!=buyer:raise ValueError('只有收到回价的买家能接受或拒绝，卖家可撤回。')
            oid=self._reserve_offer(db,gid,buyer,lid,price)
            return self._settle_offer(db,gid,seller,oid,counter_accepted=True)

    def decline_offer(self,gid,uid,oid):
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            row=db.execute("""SELECT o.buyer,o.amount,l.id,l.pid FROM league_offers o
                JOIN league_listings l ON l.id=o.listing_id AND l.gid=o.gid
                WHERE o.id=? AND o.gid=? AND o.status='active' AND l.seller=? AND l.status='open'""",(oid,gid,uid)).fetchone()
            if not row:raise ValueError('只能拒绝自己挂牌上的有效报价。')
            db.execute("UPDATE league_offers SET status='closed' WHERE id=?",(oid,))
            buyer,amount,lid,pid=row
            inbox.record(db,gid,buyer,'offer_declined',oid,'卖家拒绝了你的报价',f'{self.tag(pid)} · 已释放 {quote_money(amount)}。','listing',lid)
        return '已拒绝买家报价，冻结资金已释放。'

    def accept(self,gid,uid,oid):
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            return self._settle_offer(db,gid,uid,oid)

    def _settle_offer(self,db,gid,uid,oid,*,counter_accepted=False,automatic=False):
        row=db.execute("SELECT o.listing_id,o.buyer,o.amount,l.pid,l.seller FROM league_offers o JOIN league_listings l ON l.id=o.listing_id WHERE o.id=? AND o.gid=? AND l.gid=? AND o.status='active' AND l.status='open'",(oid,gid,gid)).fetchone()
        if not row:raise ValueError('报价不存在、已撤回/替换/成交或不属于本群。')
        lid,buyer,amount,pid,seller=row
        if seller!=uid:raise ValueError('只有卖方本人可以接受该报价。')
        self.band(pid,amount,'成交价')        # offers made before the bands (2026-11-20) are checked again here
        if _alt():_alt().check_trade(db,gid,uid,buyer,pid,amount,self.tier)
        # The active listing reserves the copy being sold. All other listings
        # and the fielded copy must still be covered after the transfer.
        if self._spare(db,gid,uid,pid)<0:raise ValueError('挂牌库存不足以保留上阵和其他挂牌的份数，未成交。')
        balance,held=self._funds(db,gid,buyer)
        if balance<held or balance<amount:raise ValueError('买方资金校验失败，未成交。')
        db.execute('UPDATE league_wallet SET balance=balance-? WHERE gid=? AND uid=?',(amount,gid,buyer))
        db.execute('UPDATE league_wallet SET balance=balance+? WHERE gid=? AND uid=?',(amount,gid,uid))
        if pid in coaches.BY_ID:
            coaches.take(db,gid,uid,pid,1)
            coaches.give(db,gid,buyer,pid)
        else:
            reserved_copy=db.execute('SELECT copy_id FROM copy_listings WHERE lid=?',(lid,)).fetchone()
            cid=card_swaps.transfer_copy(db,gid,uid,buyer,pid,reserved_copy[0] if reserved_copy else None)
            card_origins.record(db,cid,'purchase',uid,amount)
        db.execute("UPDATE league_listings SET status='sold' WHERE id=?",(lid,))
        db.execute("UPDATE league_offers SET status=CASE WHEN id=? THEN 'accepted' ELSE 'closed' END WHERE listing_id=? AND status='active'",(oid,lid))
        trade=db.execute('INSERT INTO league_trades(listing_id,offer_id,gid,seller,buyer,pid,amount,created) VALUES(?,?,?,?,?,?,?,?)',(lid,oid,gid,uid,buyer,pid,amount,time.time())).lastrowid
        for actor,delta in [(uid,amount),(buyer,-amount)]:db.execute('INSERT INTO league_ledger(gid,uid,delta,kind,ref,created) VALUES(?,?,?,?,?,?)',(gid,actor,delta,'trade',str(trade),time.time()))
        buyer_name=team_profiles.display_name(db,gid,buyer,fallback=f'QQ {buyer}')
        body=f'{self.tag(pid)} 以 {quote_money(amount)} 成交。'
        if automatic:
            inbox.record(db,gid,buyer,'trade',trade,'你的报价已自动成交',body,'trades',trade)
            inbox.record(db,gid,seller,'trade',trade,'你的挂牌已自动成交',f'{buyer_name} 买入。'+body,'trades',trade)
        else:
            recipient=seller if counter_accepted else buyer
            title='买家接受了你的回价' if counter_accepted else '卖家接受了你的报价'
            inbox.record(db,gid,recipient,'trade',trade,title,body,'trades',trade)
        label='自动成交成功' if automatic else '成交成功'
        return f'{label}：{self.tag(pid)} ×1 → {buyer_name}，成交价 {quote_money(amount)}。资金与库存已转移。'

    def cancel_listing(self,gid,uid,lid):
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            self._cancel_listing(db,gid,uid,lid)
        return '挂牌已取消，预留库存和所有买方的冻结报价已释放。'

    def _cancel_listing(self,db,gid,uid,lid):
        if not db.execute("UPDATE league_listings SET status='cancelled' WHERE id=? AND gid=? AND seller=? AND status='open'",(lid,gid,uid)).rowcount:
            raise ValueError('只能取消自己在本群尚未成交的挂牌。')
        db.execute("UPDATE league_offers SET status='closed' WHERE listing_id=? AND status='active'",(lid,))

    def _close_copy_listing(self,db,gid,uid,cid):
        for lid, in db.execute('SELECT lid FROM open_copy_listings WHERE copy_id=?',(cid,)).fetchall():
            self._cancel_listing(db,gid,uid,lid)

    def withdraw(self,gid,uid,oid):
        with self.connect() as db:
            if not db.execute("UPDATE league_offers SET status='withdrawn' WHERE id=? AND gid=? AND buyer=? AND status='active'",(oid,gid,uid)).rowcount:raise ValueError('只能撤回自己在本群尚未成交的报价。')
        return '报价已撤回，冻结资金已释放。'

    # ---- 求购 (2026-11-20): a buyer freezes a price for one copy of a card; any holder of a spare copy sells at once.
    def _spare(self,db,gid,uid,pid):
        """Copies a manager can sell: owned - listed - the fielded one."""
        if pid in coaches.BY_ID:return coaches.spare(db,gid,uid,pid)
        fielded=pid in self._reserved_players(db,gid,uid)
        return self._quantity(db,gid,uid,pid)-self._reserved(db,gid,uid,pid)-fielded

    def _reserved_players(self,db,gid,uid):
        return {p for p, in db.execute('''SELECT pid FROM league_lineup WHERE gid=? AND uid=?
            UNION SELECT pid FROM league_reserves WHERE gid=? AND uid=?''',(gid,uid,gid,uid))}

    def resolve_want_card(self, name):
        parts = name.split(None, 1)
        if len(parts) == 2 and parts[0] == '教练':
            return coaches.resolve(parts[1])['id']
        if name in coaches.BY_ID:
            return name
        return resolve_player(name, self.players)['id']

    def want(self,gid,uid,pid,price,now=None):
        now=time.time() if now is None else now
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            self._account(db,gid,uid)
            if _alt():_alt().check_active(db,gid,uid)
            if pid not in self.by_id and pid not in coaches.BY_ID:raise ValueError('这张卡不存在。')
            if not isinstance(price,int) or isinstance(price,bool) or price<=0:raise ValueError('求购价无效。')
            self.band(pid,price,'求购价')
            if db.execute("SELECT count(*) FROM league_wants WHERE gid=? AND buyer=? AND status='open'",(gid,uid)).fetchone()[0]>=WANT_MAX:
                raise ValueError(f'你已有 {WANT_MAX} 条进行中的求购，请先 #取消求购 一条。')
            balance,held=self._funds(db,gid,uid)
            if price>balance-held:raise ValueError(f'可用资金不足，当前可用 {money(balance-held)}。')
            return db.execute("INSERT INTO league_wants(gid,buyer,pid,price,status,created) VALUES(?,?,?,?,'open',?)",(gid,uid,pid,price,now)).lastrowid

    def best_want(self,gid,pid,exclude=None):
        """(id, price, buyer) of the highest open 求购 of a card (oldest first on a tie), or None."""
        with self.connect() as db:
            return db.execute("SELECT id,price,buyer FROM league_wants WHERE gid=? AND pid=? AND status='open' AND buyer<>? ORDER BY price DESC,id LIMIT 1",(gid,pid,exclude or '')).fetchone()

    def fill_want(self,gid,uid,wid,now=None,copy_id=None,*,listing_id=None):
        """Sell one spare copy to 求购 #wid at its price.  Returns (message, buyer, pid, price)."""
        now=time.time() if now is None else now
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            row=db.execute("SELECT buyer,pid,price FROM league_wants WHERE id=? AND gid=? AND status='open'",(wid,gid)).fetchone()
            if not row:raise ValueError('求购不存在、已成交/取消或不属于本群。')
            buyer,pid,price=row
            if buyer==uid:raise ValueError('不能出售给自己的求购。')
            if listing_id is not None:
                if any(type(i) is not int or not 0<i<2**63 for i in (listing_id,copy_id)):
                    raise ValueError('请刷新市场并重新选择挂牌版本。')
                if not db.execute('''SELECT 1 FROM league_listings l JOIN open_copy_listings c ON c.lid=l.id
                                     WHERE l.id=? AND l.gid=? AND l.seller=? AND l.pid=? AND c.copy_id=?''',
                                  (listing_id,gid,uid,pid,copy_id)).fetchone():
                    raise ValueError('原挂牌已结束或与所选版本不符，请刷新市场。')
            is_coach = pid in coaches.BY_ID
            name = (coaches.BY_ID if is_coach else self.by_id)[pid]['name']
            self.band(pid,price,'成交价')
            self._account(db,gid,uid)
            if _alt():_alt().check_trade(db,gid,uid,buyer,pid,price,self.tier,now)
            if (is_coach or copy_id is None) and self._spare(db,gid,uid,pid)<1:
                fielded = coaches.picked(db,gid,uid)==pid if is_coach else db.execute('SELECT 1 FROM league_lineup WHERE gid=? AND uid=? AND pid=?',(gid,uid,pid)).fetchone()
                raise ValueError(f'{name} 你只有上阵的那一份（或其余份数已挂牌），请先下阵或取消挂牌。' if fielded else f'你没有 {name} 的可出售库存。')
            balance,held=self._funds(db,gid,buyer)
            if balance<held or balance<price:raise ValueError('买方资金校验失败，未成交。')
            db.execute('UPDATE league_wallet SET balance=balance-? WHERE gid=? AND uid=?',(price,gid,buyer))
            db.execute('UPDATE league_wallet SET balance=balance+? WHERE gid=? AND uid=?',(price,gid,uid))
            if is_coach:
                if copy_id is not None:raise ValueError('教练卡无需指定版本号。')
                card_swaps.transfer_copy(db,gid,uid,buyer,pid)
                version=''
            else:
                cid=card_versions.available(db,gid,uid,pid,copy_id,allow_listed=True)
                listed = db.execute('SELECT 1 FROM open_copy_listings WHERE copy_id=?',(cid,)).fetchone()
                if listed and db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='cs_tourneys'").fetchone() and academy.event_locked(db,gid,uid,cid):
                    raise ValueError('这张卡正在参加赛事，结算后可出售。')
                card_swaps.transfer_copy(db,gid,uid,buyer,pid,cid)
                self._close_copy_listing(db,gid,uid,cid)
                card_origins.record(db,cid,'purchase',uid,price)
                version=f' · 版本 #{cid}'
            db.execute("UPDATE league_wants SET status='filled',seller=?,closed=? WHERE id=?",(uid,now,wid))
            inbox.record(db,gid,buyer,'want_filled',wid,'你的求购已成交',f'已购入 {self.tag(pid)}，成交价 {quote_money(price)}。','trades',wid)
            # trade history (#联赛网页 → 成交记录): a 求购 has no listing / offer, its id is stored negated in both columns
            db.execute('INSERT INTO league_trades(listing_id,offer_id,gid,seller,buyer,pid,amount,created) VALUES(?,?,?,?,?,?,?,?)',(-wid,-wid,gid,uid,buyer,pid,price,now))
            for actor,delta in [(uid,price),(buyer,-price)]:db.execute('INSERT INTO league_ledger(gid,uid,delta,kind,ref,created) VALUES(?,?,?,?,?,?)',(gid,actor,delta,'want',str(wid),now))
            buyer_name=team_profiles.display_name(db,gid,buyer,fallback=f'QQ {buyer}')
        return f'成交成功（求购#{wid}）：{name} ×1{version} → {buyer_name}，成交价 {money(price)}。资金与库存已转移。',buyer,pid,price

    def sell_to_best(self,gid,uid,pid,now=None,copy_id=None):
        best=self.best_want(gid,pid,exclude=uid)
        if not best:raise ValueError(f'本群暂无 {self.tag(pid)} 的求购。可以先挂牌等人出价。')
        return self.fill_want(gid,uid,best[0],now,copy_id=copy_id)

    def cancel_want(self,gid,uid,wid):
        with self.connect() as db:
            if not db.execute("UPDATE league_wants SET status='cancelled',closed=? WHERE id=? AND gid=? AND buyer=? AND status='open'",(time.time(),wid,gid,uid)).rowcount:raise ValueError('只能取消自己在本群尚未成交的求购。')
        return '求购已取消，冻结资金已释放。'

    def wants_text(self,gid,uid=None):
        with self.connect() as db:
            rows=db.execute("SELECT id,pid,price,buyer FROM league_wants WHERE gid=? AND status='open' ORDER BY price DESC,id LIMIT 20",(gid,)).fetchall()
            targets={p for _,p,_,buyer in rows if uid and buyer!=uid}
            can={p for p in targets if self._spare(db,gid,uid,p)>0}
            names=team_profiles.group_display_names(db,gid)
        if not rows:return '本群暂无求购。用 #求购 NiKo 120万 或 #求购 教练 zonic 160万 发布求购。'
        return '\n'.join(['本群求购（出价最高20条）']+[f'求购#{i} {self.tag(p)} ×1 · 出价{money(v)} · 买家 {names.get(u,u)}'+(' · 你可出售' if p in can and u!=uid else '') for i,p,v,u in rows]
                         +['#出售 求购号 直接成交；#求购 选手名 价格 或 #求购 教练 教练名 价格 发布求购；#取消求购 求购号。'])

    def market_text(self,gid):
        with self.connect() as db:
            rows=db.execute("""SELECT l.id,l.pid,l.min_price,l.seller,n.seller_note,l.auto_accept FROM league_listings l
                               LEFT JOIN league_listing_notes n ON n.listing_id=l.id
                               WHERE l.gid=? AND l.status='open' ORDER BY l.id DESC LIMIT 20""",(gid,)).fetchall()
            wants=db.execute("SELECT count(*) FROM league_wants WHERE gid=? AND status='open'",(gid,)).fetchone()[0]
            names=team_profiles.group_display_names(db,gid)
            shown={row[0] for row in rows}
            labels={c['listing']:f" · #{c['id']} "+player_training.version_label(self,pid,c)
                for inv in card_versions.cards(db,gid).values() for pid,cs in inv.items()
                for c in cs if c['listing'] in shown and (c['roles'] or c['pending'])}
        tail=[f'另有 {wants} 条求购：#求购市场 查看，有卡可 #出售 求购号 直接成交。'] if wants else []
        lines = [f'#{i} {self.tag(p)} ×1{labels.get(i,"")} · 底价{money(v)} · 卖家 {names.get(u,u)}'
                 + (' · 达价即成交' if auto else '')
                 + (f'\n  卖家留言：{note}' if note else '') for i,p,v,u,note,auto in rows]
        help_text = '#出价 挂牌号 金额；#还价 挂牌号 金额；#挂牌 选手名 底价 [版本号] [自动] [留言 内容]；#联赛网页 查看完整市场。'
        return '\n'.join((['本群市场（最新20条）'] + lines + [help_text] if rows else
                          ['本群暂无挂牌。用 #挂牌 NiKo 200万 出售一份选手。']) + tail)

    def counteroffers(self,db,gid,uid):
        cur=db.execute("""SELECT c.id,c.offer_id,o.listing_id,o.buyer,l.seller,c.amount
            FROM league_offers o JOIN league_listings l ON l.id=o.listing_id AND l.gid=o.gid
            JOIN league_counteroffers c ON c.offer_id=o.id
            WHERE o.gid=? AND o.status='active' AND l.status='open' AND (o.buyer=? OR l.seller=?)""",(gid,uid,uid))
        keys=[col[0] for col in cur.description]
        return [dict(zip(keys,row)) for row in cur]

    def offers_text(self,gid,uid):
        with self.connect() as db:
            rows=db.execute("""SELECT o.id,l.id,l.pid,o.amount,o.buyer,l.seller,c.id,c.amount
                FROM league_offers o JOIN league_listings l ON l.id=o.listing_id AND l.gid=o.gid
                LEFT JOIN league_counteroffers c ON c.offer_id=o.id
                WHERE o.gid=? AND (o.buyer=? OR l.seller=?) AND o.status='active' AND l.status='open'
                ORDER BY c.id IS NULL,o.id DESC LIMIT 30""",(gid,uid,uid)).fetchall()
            wants=db.execute("SELECT id,pid,price FROM league_wants WHERE gid=? AND buyer=? AND status='open' ORDER BY id DESC",(gid,uid)).fetchall()
            names=team_profiles.group_display_names(db,gid)
        lines=[]
        if rows:
            lines.append('与你有关的有效报价（待回应的回价优先，最多30条）')
        for oid,lid,pid,amount,buyer,seller,cid,price in rows:
            line=f'报价#{oid} / 挂牌#{lid} {self.tag(pid)} {quote_money(amount)} · 买方 {names.get(buyer,buyer)}'
            if cid:
                action=f'#撤回回价 {cid}' if seller==uid else f'#接受回价 {cid} 或 #拒绝回价 {cid}'
                line+=f'\n  卖家回价#{cid} {quote_money(price)} · {action}'
            lines.append(line)
        if rows:lines.append('卖方：#接受报价 报价号、#回价 报价号 金额、#拒绝报价 报价号；买方：#撤回报价 报价号')
        if wants:lines.append('你的求购')
        lines.extend(f'求购#{i} {self.tag(p)} {money(v)} · 等待卖家（#取消求购 {i}）' for i,p,v in wants)
        return '\n'.join(lines) or '暂无与你有关的有效报价或求购。'

    def command_group(self,gid,uid,text):
        gid,uid=str(gid),str(uid)
        text=text.strip().removeprefix('#').strip()
        try:
            if text in ('梦之队 帮助','梦之队 玩法','联赛帮助','拍卖帮助'):return HELP
            if text in ('梦之队','我的梦之队','梦之队 查看'):
                main=self.roster_group(gid,uid)
                return main+'\n\n'+self.roster_group(gid,uid,youth=True) if self.has_academy(gid,uid) else main
            if text in ('梦之队 青训','梦之队 青训队'):return self.roster_group(gid,uid,youth=True)
            if text=='梦之队 替补' or text.startswith('梦之队 替补 '):
                query=text.removeprefix('梦之队 替补').strip()
                if not query:return self.roster_group(gid,uid)
                if query=='移除':return self.set_reserve(gid,uid,None,None)
                if query=='待命' or query.startswith('出战 '):
                    with self.connect() as db:bench=reserves.slot(db,gid,uid)
                    if not bench:raise ValueError('请先用 #梦之队 替补 选手名 签约一名替补。')
                    role=ALIASES.get(query[3:].strip().casefold()) if query!='待命' else None
                    if query!='待命' and not role:raise ValueError('请指定首发位置，例如 #梦之队 替补 出战 AWPer。')
                    return self.set_reserve(gid,uid,bench[0],role)
                pid=resolve_player(query,self.players)['id']
                return self.set_reserve(gid,uid,pid,None)
            if text in ('联赛网页','群库存','资产网页'):
                token=self.ensure_group(gid)
                return f'本群联赛看板（持链接可查看，请仅在本群分享）：\n{PUBLIC_URL}/g/{gid}#{token}'
            if text=='资金':return self.funds_text(gid,uid)
            if text in ('卡池','爆率','卡池爆率'):return self.pool_text()
            if text in ('市场','拍卖市场'):return self.market_text(gid)
            if text=='我的报价':return self.offers_text(gid,uid)
            if text=='选手介绍' or text.startswith('选手介绍 '):
                name=text[4:].strip()
                if not name:raise ValueError('用法：#选手介绍 NiKo')
                from . import bios
                try:pid=resolve_player(name,self.players)['id']
                except ValueError:return self.coach_command(gid,uid,'教练介绍 '+name)
                return f'{self.tag(pid)}\n'+bios.text(self,pid)
            if text=='教练' or text.startswith(('教练 ','教练介绍')) or text.startswith('分解 教练'):return self.coach_command(gid,uid,text)
            if text in ('求购','求购市场','求购列表'):return self.wants_text(gid,uid)
            if text.startswith('我的选手 版本 '):
                pid=resolve_player(text[len('我的选手 版本 '):],self.players)['id']
                with self.connect() as db:
                    copies=card_versions.cards(db,gid,uid).get(uid,{}).get(pid,[])
                return '\n'.join([self.tag(pid)]+[f"#{c['id']} "+player_training.version_label(self,pid,c)
                    +(' · 已挂牌' if c['listing'] else ' · 上阵中' if c['fielded'] else ' · 当前使用' if c['active'] else '')
                    for c in copies]+['#梦之队 版本 选手名 版本号 切换；#挂牌 选手名 底价 版本号 出售指定卡。'])
            if text.startswith('梦之队 版本 '):
                args=text[len('梦之队 版本 '):].rsplit(maxsplit=1)
                if len(args)!=2 or not args[1].lstrip('#').isdigit():raise ValueError('用法：#梦之队 版本 NiKo 版本号')
                self.choose_copy(gid,uid,resolve_player(args[0],self.players)['id'],int(args[1].lstrip('#')))
                return '已切换使用版本。\n'+self.roster_group(gid,uid)
            if text.startswith('我的选手'):
                m=re.fullmatch(r'我的选手(?:\s+(\d+))?',text)
                return self.inventory_text(gid,uid,int(m[1] or 1)) if m else '用法：#我的选手 或 #我的选手 2'
            if text=='梦之队 清空':
                self.unassign_group(gid,uid)
                return '本群阵容已清空，所有合同已解除（当天已付日薪不退），库存保留。'
            if text.startswith('梦之队 下阵 '):
                role=ALIASES.get(text[len('梦之队 下阵 '):].strip().casefold())
                if not role:raise ValueError('请指定位置，例如 #梦之队 下阵 AWPer')
                self.unassign_group(gid,uid,role)
                return self.roster_group(gid,uid)
            if text=='分解' or text.startswith('分解 '):return self.decompose(gid,uid,text[2:].strip())
            if text.startswith('汰换合同'):return self.tradeup(gid,uid,text[4:].strip())
            if text=='汰换' or text.startswith('汰换 '):return self.tradeup(gid,uid,text[2:].strip())
            if text=='买断' or text.startswith('买断 '):
                args=text[2:].split()
                if len(args)!=2:raise ValueError('用法：#买断 ZywOo AWPer（选手名 + 你要放的位置）')
                a,b=args
                if a.casefold() in ALIASES and b.casefold() not in ALIASES:a,b=b,a
                role=ALIASES.get(b.casefold())
                if not role:raise ValueError('位置请选择 IGL、AWPer、Entry、Lurker 或 Support。')
                return self.buyout(gid,uid,resolve_player(a,self.players)['id'],role)
            parts=text.split()
            if parts[0]=='换卡':
                args=re.fullmatch(r'换卡\s+(\d+)\s+(.+?)\s+(\d+(?:\.\d{1,4})?[万wW]?)\s+(.+?)(?:\s+#?(\d+)\s+#?(\d+))?',text)
                if not args:
                    raise ValueError('用法：#换卡 对方QQ 我方卡 补款 对方卡 [我方版本号 对方版本号]，教练写「教练 zonic」，同档可填 0。')
                target,give,amount,want,give_id,want_id=args.groups()
                offered=card_swaps.resolve_card(self,give)
                wanted=card_swaps.resolve_card(self,want)
                cash=0 if amount=='0' else parse_money(amount)
                ids=[trade_id(v) if v and v!='0' else None for v in (give_id,want_id)]
                sid=card_swaps.propose(self,gid,uid,target,offered,wanted,cash,*ids)
                with self.connect() as db:target_name=team_profiles.display_name(db,gid,target,fallback=f'QQ {target}')
                return f'换卡报价 #{sid} 给 {target_name}：{card_swaps.describe(self,offered,wanted,cash)}。对方可发 #接受换卡 {sid}。'
            if parts[0]=='我的换卡':
                with self.connect() as db:
                    rows=card_swaps.recent(db,gid,uid)
                    names=team_profiles.group_display_names(db,gid)
                return '\n'.join(f'#{r["id"]} {names.get(r["sender"],r["sender"])} → {names.get(r["recipient"],r["recipient"])}：'+card_swaps.describe(self,r['offered'],r['wanted'],r['cash'])+f"（{r['offered_label'] or '普通副本'} → {r['wanted_label'] or '普通副本'}）"+('已成交' if r['status']=='accepted' else '待确认') for r in rows) or '暂无换卡报价。'
            swap_actions={'接受换卡':'accept','拒绝换卡':'reject','撤回换卡':'withdraw'}
            if parts[0] in swap_actions:
                if len(parts)!=2 or not parts[1].lstrip('#').isdigit():
                    raise ValueError(f'用法：#{parts[0]} 换卡编号')
                return card_swaps.respond(self,gid,uid,int(parts[1].lstrip('#')),swap_actions[parts[0]])
            if parts[0]=='挂牌':
                args = re.split(r'\s+留言(?:\s+|[：:]\s*|$)', text, maxsplit=1)
                parts = args[0].split()
                note = args[1] if len(args)>1 else ''
                auto_accept=parts[-1]=='自动'
                if auto_accept:parts.pop()
                copy_id=None
                if len(parts)==4 and parts[1]!='教练' and parts[3].lstrip('#').isdigit():
                    copy_id=int(parts.pop().lstrip('#'))
                if len(parts)>=4 and parts[1]=='教练':
                    pid=coaches.resolve(' '.join(parts[2:-1]))['id']
                elif len(parts)==3:
                    pid=resolve_player(parts[1],self.players)['id']
                else:raise ValueError('用法：#挂牌 NiKo 200万 [版本号] [自动] [留言 内容] 或 #挂牌 教练 zonic 160万 [自动] [留言 内容]')
                amount=parse_money(parts[-1])
                lid=self.listing(gid,uid,pid,amount,copy_id=copy_id,seller_note=note,auto_accept=auto_accept)
                best=self.best_want(gid,pid,exclude=uid)
                hint=''
                if best and best[1]>=amount:
                    action=f'#取消挂牌 {lid} 后 #出售 {best[0]}' if pid in coaches.BY_ID else f'在转会市场的挂牌 #{lid} 点「供给求购」'
                    hint=f'\n提示：求购#{best[0]} 出价 {money(best[1])}，{action}可立即成交。'
                version=f' · 版本 #{copy_id}' if copy_id else ''
                mode='达到挂牌价的首个有效报价会自动成交。' if auto_accept else '卖方 #我的报价 查看后 #接受报价 报价号。'
                return f'挂牌成功 #{lid}：{self.tag(pid)} ×1{version}，底价{money(amount)}。\n买方 #出价 {lid} 金额；{mode}'+hint
            if parts[0]=='求购':
                if len(parts)!=3 and not (len(parts)>=4 and parts[1]=='教练'):
                    raise ValueError('用法：#求购 NiKo 120万 或 #求购 教练 zonic 160万')
                pid=self.resolve_want_card(' '.join(parts[1:-1]));amount=parse_money(parts[-1])
                wid=self.want(gid,uid,pid,amount)
                with self.connect() as db:cheap=db.execute("SELECT id,min_price FROM league_listings WHERE gid=? AND pid=? AND status='open' AND seller<>? AND min_price<=? ORDER BY min_price,id LIMIT 1",(gid,pid,uid,amount)).fetchone()
                hint=f'\n提示：挂牌#{cheap[0]} 底价只要 {money(cheap[1])}，也可以 #出价 {cheap[0]} 金额。' if cheap else ''
                return f'求购成功 #{wid}：{self.tag(pid)} ×1，出价 {money(amount)} 已冻结。\n有这张卡的经理发送 #出售 {wid} 即可成交；你可 #取消求购 {wid}（{WANT_DAYS} 天未成交自动取消）。'+hint
            if parts[0]=='出售':
                if len(parts)>=3 and parts[1]=='教练':
                    pid=self.resolve_want_card(' '.join(parts[1:]))
                    return self.sell_to_best(gid,uid,pid)[0]
                copy_id=None
                if len(parts)==3 and parts[2].lstrip('#').isdigit():
                    copy_id=int(parts.pop().lstrip('#'))
                if len(parts)!=2:raise ValueError('用法：#出售 求购号 [版本号]、#出售 NiKo [版本号] 或 #出售 教练 zonic')
                arg=parts[1].lstrip('#')
                return (self.fill_want(gid,uid,int(arg),copy_id=copy_id) if arg.isdigit() else self.sell_to_best(gid,uid,self.resolve_want_card(parts[1]),copy_id=copy_id))[0]
            if parts[0]=='回价':
                if len(parts)!=3 or not parts[1].lstrip('#').isdigit():raise ValueError('用法：#回价 报价号 金额')
                cid=self.counter(gid,uid,trade_id(parts[1]),parse_money(parts[2]))
                return f'卖家回价 #{cid} 已发送，买家可 #接受回价 {cid} 或 #拒绝回价 {cid}。'
            if parts[0] in ('接受回价','拒绝回价','撤回回价'):
                if len(parts)!=2 or not parts[1].lstrip('#').isdigit():raise ValueError(f'用法：#{parts[0]} 回价号')
                return self.respond_counter(gid,uid,trade_id(parts[1]),{'接受回价':'accept','拒绝回价':'decline','撤回回价':'withdraw'}[parts[0]])
            if parts[0] in ('出价','还价'):
                if len(parts)!=3 or not parts[1].lstrip('#').isdigit():raise ValueError(f'用法：#{parts[0]} 挂牌号 120万')
                amount=parse_money(parts[2]);oid,sale=self.submit_offer(gid,uid,trade_id(parts[1]),amount,bargain=parts[0]=='还价')
                if sale:return sale
                return f'报价成功 #{oid}，金额{quote_money(amount)}已冻结，等待卖方确认。\n卖方发送 #接受报价 {oid} 成交；你可 #撤回报价 {oid}。'
            actions={'拒绝报价':self.decline_offer,'接受报价':self.accept,'撤回报价':self.withdraw,'取消挂牌':self.cancel_listing,'取消求购':self.cancel_want}
            if parts[0] in actions:
                if len(parts)!=2 or not parts[1].lstrip('#').isdigit():raise ValueError(f'用法：#{parts[0]} 编号')
                return actions[parts[0]](gid,uid,trade_id(parts[1]))
            if text.startswith('梦之队 '):text=text[len('梦之队 '):]
            cost=self.assign_group(gid,uid,parse_assignments(text,self.players))
            return (f'签约成功，已付今日日薪 {money(cost)}。\n' if cost else '')+self.roster_group(gid,uid)
        except ValueError as exc:return str(exc)

    def coach_command(self,gid,uid,text):
        """#教练 / #教练 上阵 名字 / #教练 下阵 / #教练介绍 名字 / #分解 教练 名字 [数量]."""
        now=time.time()
        if text.startswith('教练介绍'):
            name=text[4:].strip()
            if not name:raise ValueError('用法：#教练介绍 zonic')
            c=coaches.resolve(name)
            return '\n'.join(x for x in [coaches.tag(c['id'])+(f'（执教 {c["team"]}）' if c.get('team') else ''),c.get('story') or '',
                                          f'上阵效果：五名首发每项属性 -{coaches.PENALTY[c["tier"]]:g}' if coaches.PENALTY[c['tier']] else '上阵效果：不扣属性',
                                          coaches.SOURCE if c.get('story') else ''] if x)
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            self._account(db,gid,uid)
            coaches.ensure_starter(db,gid,uid,now)
            if text=='教练':return coaches.text(db,gid,uid)
            if text.startswith('分解 教练'):
                parts=text[len('分解 教练'):].split()
                if not parts:raise ValueError('用法：#分解 教练 zonic 1')
                n=int(parts[1]) if len(parts)>1 and parts[1].isdigit() else 1
                c=coaches.resolve(parts[0]);value=coaches.decompose(db,gid,uid,c['id'],n)
                db.execute('UPDATE league_wallet SET balance=balance+? WHERE gid=? AND uid=?',(value,gid,uid))
                db.execute('INSERT INTO league_ledger(gid,uid,delta,kind,ref,created) VALUES(?,?,?,?,?,?)',(gid,uid,value,'decompose',f'coach:{c["id"]}:{int(now*1000)}',now))
                return f'已分解 {coaches.tag(c["id"])} ×{n}，获得 {money(value)}。'
            self._match_free(db,gid,uid)
            arg=text[len('教练'):].strip()
            if arg in ('下阵','清空'):
                coaches.pick(db,gid,uid,None,now)
                return f'教练已下阵。没有教练时五名首发每项属性 -{coaches.PENALTY[None]:g}。'
            if arg.startswith(('上阵 ','换 ')):
                c=coaches.resolve(arg.split(None,1)[1]);coaches.pick(db,gid,uid,c['id'],now)
                d=coaches.PENALTY[c['tier']]
                return f'{coaches.tag(c["id"])} 已上阵，' + (f'五名首发每项属性 -{d:g}。' if d else '不扣属性。')
            raise ValueError('用法：#教练；#教练 上阵 zonic；#教练 下阵；#教练介绍 zonic')

    def snapshot(self,gid,token,*,include_tourneys=True):
        with self.connect() as db:
            db.row_factory=__import__('sqlite3').Row
            db.execute('BEGIN')
            group=db.execute('SELECT * FROM league_groups WHERE gid=?',(gid,)).fetchone()
            if not group or not secrets.compare_digest(group['token'],token):raise PermissionError('群访问链接无效')
            listings=[dict(r) for r in db.execute("""SELECT l.*,coalesce(n.seller_note,'') AS seller_note FROM league_listings l
                LEFT JOIN league_listing_notes n ON n.listing_id=l.id WHERE l.gid=? AND l.status='open' ORDER BY l.id DESC""",(gid,))]
            offers=[dict(r) for r in db.execute("SELECT * FROM league_offers WHERE gid=? AND status='active' ORDER BY amount DESC",(gid,))]
            trades=[dict(r) for r in db.execute('SELECT * FROM league_trades WHERE gid=? ORDER BY id DESC LIMIT 30',(gid,))]
            wants=[dict(r) for r in db.execute("SELECT id,buyer,pid,price,created FROM league_wants WHERE gid=? AND status='open' ORDER BY price DESC,id",(gid,))]
            reserved = Counter((row['seller'], row['pid']) for row in listings)
            held = Counter()
            for row in offers:
                held[row['buyer']] += row['amount']
            for row in wants:
                held[row['buyer']] += row['price']
            profiles = team_profiles.public_group(db, gid)
            members = {}
            for row in db.execute("""SELECT w.uid,w.balance,m.nickname,m.card,m.active,c.cid
                                     FROM league_wallet w LEFT JOIN league_members m ON m.gid=w.gid AND m.uid=w.uid
                                     LEFT JOIN league_coach_pick c ON c.gid=w.gid AND c.uid=w.uid
                                     WHERE w.gid=? ORDER BY w.uid""", (gid,)):
                member = dict(row)
                uid, cid = member['uid'], member.pop('cid')
                info = coaches.BY_ID.get(cid)
                coach = {'cid':cid,'name':info['name'],'tier':info['tier'],'penalty':coaches.penalty_of(cid)} if info else {'cid':None,'penalty':coaches.penalty_of(None)}
                member.update(nickname=member['nickname'] or uid, avatar=f'https://q1.qlogo.cn/g?b=qq&nk={uid}&s=100',
                              held=held[uid], inventory=[], lineup={}, team=profiles.get(uid), coach=coach)
                members[uid] = member
            if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='cs_auto_accept'").fetchone():
                for uid, in db.execute('SELECT uid FROM cs_auto_accept WHERE gid=?',(gid,)):
                    if uid in members:
                        members[uid]['auto_accept'] = True
            for uid,pid,qty in db.execute('SELECT uid,pid,qty FROM league_inventory WHERE gid=? ORDER BY uid,pid',(gid,)):
                if uid in members:
                    members[uid]['inventory'].append({'pid':pid,'qty':qty,'reserved':reserved[uid,pid]})
            for uid,role,pid in db.execute('SELECT uid,role,pid FROM league_lineup WHERE gid=?',(gid,)):
                if uid in members:
                    members[uid]['lineup'][role] = pid
            for uid,pid,role in db.execute('SELECT uid,pid,role FROM league_reserves WHERE gid=?',(gid,)):
                if uid in members:
                    members[uid]['reserve']={'pid':pid,'role':role}
                    for item in members[uid]['inventory']:
                        if item['pid']==pid:item['reserved']+=1
            versions = card_versions.cards(db,gid)
            progress = player_training.read(db, gid, versions=versions)
            for uid, member in members.items():
                trained = progress.get(uid, {})
                member['training'] = {c['pid']: trained[c['pid']] for c in member['inventory'] if c['pid'] in trained}
                member['copies'] = {pid:player_training.public_versions(self,pid,cs) for pid,cs in versions.get(uid,{}).items()
                                    if any(c['listing'] or c['fielded'] or c.get('bench') or c['roles'] or c['pending'] for c in cs)}
            labels={c['listing']:(c['id'],c['label']) for m in members.values() for cs in m['copies'].values()
                    for c in cs if c['listing']}
            for listing in listings:
                if listing['id'] in labels:
                    listing['copy_id'],listing['copy_label']=labels[listing['id']]
            contracts={}
            for r in db.execute('SELECT pid,uid FROM league_contracts WHERE gid=?',(gid,)):contracts.setdefault(r['pid'],[]).append(r['uid'])
            economy={'tiers':self.tiers,'positions':self.positions,'position_zh':eco.POSITION_ZH,'rates':eco.RATES,'salary':eco.SALARY,'decompose':eco.DECOMPOSE,'independent':True,'draw_pool':[p['id'] for p in self.drawable],'pool_size':eco.DRAW_POOL,
                     'free_draws':eco.FREE_DRAWS,'free_every':eco.FREE_EVERY,'free_per_slot':eco.FREE_PER_SLOT,'free_cap':eco.FREE_CAP,'free_per_day':eco.FREE_PER_DAY,'paid_prices':list(eco.PAID_PRICES),'price_band':eco.PRICE_BAND,'a_pity':eco.A_PITY,'s_pity':eco.S_PITY,'contracts':contracts}
            tourneys=getattr(self,'tourneys',None)
            result={'group':{'id':gid,'name':group['name']},'members':list(members.values()),'listings':listings,'offers':offers,'wants':wants,'trades':trades,'economy':economy,'tourneys':None,'updated':time.time()}
            result['coach_owned'] = dict(db.execute('SELECT cid,count(*) FROM league_coach_inv WHERE gid=? GROUP BY cid',(gid,)))
        result['market_coaches'] = {c['id']: {'id':c['id'], 'name':c['name'], 'tier':c['tier'], 'team':c.get('team',''),
                                              'photo':'/cs-league/coach-photo/'+c['id']} for c in coaches.COACHES}
        if include_tourneys and tourneys:
            try:result['tourneys']=tourneys.public(gid)  # after the read transaction above is closed
            except Exception:pass
        return result
