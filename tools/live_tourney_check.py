"""Read-only check on the live DB of tournaments finished since SINCE (epoch): the bets settled inside the
publication transactions (t5_bets checks 1-5, recomputed from the published results) and the delivery of every
league_core_outbox row.  Usage: live_tourney_check.py DB SINCE"""
import json, math, sqlite3, sys, time
db = sqlite3.connect(f'file:{sys.argv[1]}?mode=ro', uri=True, timeout=5)
since = float(sys.argv[2]); now = time.time(); RAKE = 0.05
db.execute('BEGIN')
fmt = lambda t: time.strftime('%m-%d %H:%M', time.localtime(t)) if t else '-'
total_bad = 0
for tid, gid, kind, start, status, raw in db.execute(
        "SELECT id,gid,kind,start,status,state FROM cs_tourneys WHERE start>=? AND status IN ('finished','running') ORDER BY start,id", (since,)).fetchall():
    st = json.loads(raw)
    winner, published_at, idx = {}, {}, 0
    for rnd in st.get('rounds', []):
        for m in rnd['matches']:
            winner[idx] = m['winner']; published_at[idx] = rnd['at']; idx += 1
    champ = {int(i) for i, (lo, hi) in st.get('place', {}).items() if lo == 1 and hi == 1}
    bad = []
    def check(name, ok, detail=''):
        if not ok: bad.append((name, detail))
    bets = db.execute('SELECT id,gid,uid,market,pick,stake,status,payout,settled FROM cs_bets WHERE tid=? ORDER BY id', (tid,)).fetchall()
    markets = {}
    for b in bets: markets.setdefault(b[3], []).append(b)
    for market, bs in markets.items():
        if status == 'running' and any(b[6] == 'open' for b in bs):
            continue                                     # not settled yet
        total = sum(b[5] for b in bs)
        win = {winner[int(market[1:])]} if market.startswith('S') and int(market[1:]) in winner else (champ if market == 'CHAMP' and len(champ) == 1 else set())
        hit = sum(b[5] for b in bs if b[4] in win)
        refund = not win or hit in (0, total)
        prize = 0 if refund else (total - hit) * (1 - RAKE)
        for bid, bgid, uid, _, pick, stake, bstatus, payout, settled in bs:
            exp = ('refund', stake) if refund else (('won', stake + math.floor(prize * stake / hit)) if pick in win else ('lost', 0))
            check(f'bet {bid} {market}: status/payout', (bstatus, payout) == exp, ((bstatus, payout), exp))
            if market.startswith('S') and int(market[1:]) in published_at:
                check(f'bet {bid} {market}: settled at its publication', settled == published_at[int(market[1:])], (settled, published_at[int(market[1:])]))
            led = db.execute("SELECT kind,delta FROM league_ledger WHERE ref=? AND kind IN ('bet','bet_win','bet_refund')", (str(bid),)).fetchall()
            expect = [('bet', -stake)] + ([('bet_refund' if bstatus == 'refund' else 'bet_win', payout)] if payout else [])
            check(f'bet {bid}: ledger rows', sorted(led) == sorted(expect), (led, expect))
        paid = sum(b[7] or 0 for b in bs)
        check(f'market {market}: payouts <= stakes', paid <= total, (paid, total))
        if refund: check(f'market {market}: refund returns every stake', paid == total, (paid, total))
    if status == 'finished':
        check('no bet left open', not [b for b in bets if b[6] == 'open'], [b[0] for b in bets if b[6] == 'open'])
    total_bad += len(bad)
    print(f"tourney {tid} {kind} {gid} start {fmt(start)} {status} rounds {len(st.get('rounds', []))}: markets {len(markets)}, bets {len(bets)}, "
          f"staked {sum(b[5] for b in bets)}, paid {sum(b[7] or 0 for b in bets)} -> " + ('OK' if not bad else f'{len(bad)} FAILED ' + json.dumps(bad[:3], ensure_ascii=False, default=str)))
ob = db.execute("SELECT count(*),sum(sent IS NOT NULL),sum(delivered=1),sum(delivered=0),sum(sent IS NULL AND created<?),sum(card IS NOT NULL),"
                "max(sent-created) FROM league_core_outbox WHERE created>=?", (now - 60, since)).fetchone()
print(f'outbox since {fmt(since)}: rows {ob[0]}, sent {ob[1]}, delivered {ob[2]}, send failed {ob[3]}, pending >60s {ob[4]}, with picture {ob[5]}, max delay {ob[6] and round(ob[6], 1)} s')
for rid, g, created, sent, dl, text in db.execute("SELECT id,gid,created,sent,delivered,substr(text,1,50) FROM league_core_outbox WHERE created>=? AND (delivered IS NOT 1) ORDER BY id LIMIT 10", (since,)):
    print('  not delivered:', rid, g, fmt(created), sent, dl, text.replace('\n', ' '))
print('ALL OK' if total_bad == 0 and not ob[3] and not ob[4] else 'CHECK')
db.execute('COMMIT')
