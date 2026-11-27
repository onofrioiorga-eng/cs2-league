"""Separate check of the bets settled inside the tournament publication transactions.
Usage: t5_bets.py BASE_DB STATE"""
import json, math, sqlite3, sys
base = sqlite3.connect(f'file:{sys.argv[1]}?mode=ro', uri=True)
db = sqlite3.connect(f'file:{sys.argv[2]}/dream_team.db?mode=ro', uri=True)
sc = json.load(open(f'{sys.argv[2]}/t5.json')); tid = sc['tid']
RAKE = 0.05
st = json.loads(db.execute('SELECT state FROM cs_tourneys WHERE id=?', (tid,)).fetchone()[0])
# winner and publication clock of every published series idx
winner, published_at, idx = {}, {}, 0
for rnd in st['rounds']:
    for m in rnd['matches']:
        winner[idx] = m['winner']; published_at[idx] = rnd['at']; idx += 1
finished_at = db.execute("SELECT max(settled) FROM cs_bets WHERE tid=? AND market='CHAMP'", (tid,)).fetchone()[0]
champ = {int(i) for i, (lo, hi) in st.get('place', {}).items() if lo == 1 and hi == 1}
bad = []
def check(name, ok, detail=''):
    if not ok: bad.append((name, detail))
bets = db.execute('SELECT id,gid,uid,market,pick,stake,status,payout,settled FROM cs_bets WHERE tid=? ORDER BY id', (tid,)).fetchall()
markets = {}
for b in bets: markets.setdefault(b[3], []).append(b)
for market, bs in markets.items():
    total = sum(b[5] for b in bs)
    win = {winner[int(market[1:])]} if market.startswith('S') and int(market[1:]) in winner else (champ if market == 'CHAMP' and len(champ) == 1 else set())
    hit = sum(b[5] for b in bs if b[4] in win)
    refund = not win or hit in (0, total)
    prize = 0 if refund else (total - hit) * (1 - RAKE)
    for bid, gid, uid, _, pick, stake, status, payout, settled in bs:
        exp = ('refund', stake) if refund else (('won', stake + math.floor(prize * stake / hit)) if pick in win else ('lost', 0))
        check(f'bet {bid} {market}: status/payout recomputed', (status, payout) == exp, ((status, payout), exp))
        if market.startswith('S') and int(market[1:]) in published_at:
            check(f'bet {bid} {market}: settled in the publication of its round', settled == published_at[int(market[1:])], (settled, published_at[int(market[1:])]))
        led = db.execute("SELECT kind,delta FROM league_ledger WHERE ref=? AND kind IN ('bet','bet_win','bet_refund') ORDER BY kind", (str(bid),)).fetchall()
        expect = [('bet', -stake)] + ([('bet_refund' if status == 'refund' else 'bet_win', payout)] if payout else [])
        check(f'bet {bid}: ledger rows', sorted(led) == sorted(expect), (led, expect))
    paid = sum(b[7] or 0 for b in bs)
    check(f'market {market}: payouts <= stakes', paid <= total, (paid, total))
    if refund: check(f'market {market}: refund returns every stake', paid == total, (paid, total))
check('no bet left open', not [b for b in bets if b[6] == 'open'], [b[0] for b in bets if b[6] == 'open'])
maxl = base.execute('SELECT max(id) FROM league_ledger').fetchone()[0]
for uid in sc['bettors']:
    b0 = base.execute('SELECT balance FROM league_wallet WHERE gid=? AND uid=?', (sc['gid'], uid)).fetchone()[0]
    b1 = db.execute('SELECT balance FROM league_wallet WHERE gid=? AND uid=?', (sc['gid'], uid)).fetchone()[0]
    d = db.execute('SELECT coalesce(sum(delta),0) FROM league_ledger WHERE gid=? AND uid=? AND id>?', (sc['gid'], uid, maxl)).fetchone()[0]
    check(f'wallet {uid}: change == new ledger rows', b1 - b0 == d, (b1 - b0, d))
print(f"markets {len(markets)}, bets {len(bets)}, staked {sum(b[5] for b in bets)}, paid {sum(b[7] or 0 for b in bets)}, "
      f"refunded markets {sum(1 for m, bs in markets.items() if all(b[6] == 'refund' for b in bs))}: "
      + ('BET CHECKS OK' if not bad else f'{len(bad)} FAILED ' + json.dumps(bad[:5], ensure_ascii=False, default=str)))
