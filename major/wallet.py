"""Major tickets use the league wallet and have their own ledger references."""
from fractions import Fraction

from astrbot_plugin_daily_player.betting import BetStore, MAX_STAKE, MIN_STAKE, RAKE
from astrbot_plugin_daily_player.league import money


class Wallet:
    odds = staticmethod(BetStore.odds)

    def __init__(self, league):
        self.league = league
        with league.connect() as db:
            db.executescript('''
                CREATE TABLE IF NOT EXISTS cs_sg26_tickets(
                    id INTEGER PRIMARY KEY, gid TEXT NOT NULL, uid TEXT NOT NULL,
                    tid INTEGER NOT NULL, market TEXT NOT NULL, pick INTEGER NOT NULL CHECK(pick IN (0,1)),
                    stake INTEGER NOT NULL CHECK(stake>0), payout INTEGER,
                    status TEXT NOT NULL DEFAULT 'open', created REAL NOT NULL, settled REAL);
                CREATE INDEX IF NOT EXISTS sg26_market ON cs_sg26_tickets(tid,market,status);
                CREATE INDEX IF NOT EXISTS sg26_owner ON cs_sg26_tickets(gid,uid,id);
                CREATE TABLE IF NOT EXISTS cs_sg26_requests(
                    gid TEXT, uid TEXT, request_id TEXT, bet_id INTEGER NOT NULL,
                    PRIMARY KEY(gid,uid,request_id));
            ''')

    def _stake(self, db, gid, uid, tid, market, pick, amount, now):
        if type(amount) is not int or not MIN_STAKE <= amount <= MAX_STAKE:
            raise ValueError(f'单注金额 {money(MIN_STAKE)} 至 {money(MAX_STAKE)}。')
        self.league._account(db, gid, uid)
        balance, held = self.league._funds(db, gid, uid)
        if amount > balance - held:
            raise ValueError(f'可用资金不足，当前可用 {money(balance-held)}。')
        bid = db.execute('INSERT INTO cs_sg26_tickets(gid,uid,tid,market,pick,stake,created) VALUES(?,?,?,?,?,?,?)',
                         (gid, uid, tid, market, pick, amount, now)).lastrowid
        self.transfer(db, gid, uid, bid, -amount, 'bet', now)
        return bid, balance - held - amount

    @staticmethod
    def transfer(db, gid, uid, bid, delta, kind, now):
        db.execute('INSERT INTO league_ledger(gid,uid,delta,kind,ref,created) VALUES(?,?,?,?,?,?)',
                   (gid, uid, delta, kind, f'sg26:{bid}', now))
        if db.execute('UPDATE league_wallet SET balance=balance+? WHERE gid=? AND uid=?',
                      (delta, gid, uid)).rowcount != 1:
            raise RuntimeError('Missing wallet for Major ticket')

    def _settle(self, db, tid, market, winners, now, force_refund=False, system_stakes=()):
        rows = db.execute("SELECT id,gid,uid,pick,stake FROM cs_sg26_tickets WHERE tid=? AND market=? AND status='open'",
                          (tid, market)).fetchall()
        total = sum(r[4] for r in rows) + sum(system_stakes)
        hit = sum(r[4] for r in rows if r[3] in winners) + sum(v for i,v in enumerate(system_stakes) if i in winners)
        refund = force_refund or hit in (0, total)
        share = 1 - Fraction(str(RAKE))
        for bid, gid, uid, pick, stake in rows:
            if refund:
                status, payout = 'refund', stake
            elif pick in winners:
                status, payout = 'won', stake + (total - hit) * stake * share.numerator // (hit * share.denominator)
            else:
                status, payout = 'lost', 0
            db.execute('UPDATE cs_sg26_tickets SET status=?,payout=?,settled=? WHERE id=?', (status,payout,now,bid))
            if payout:
                self.transfer(db, gid, uid, bid, payout, 'bet_refund' if refund else 'bet_win', now)
