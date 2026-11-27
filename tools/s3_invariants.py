"""Accounting invariants of a run against the base copy (for runs whose timeline may legitimately differ).
Usage: s3_invariants.py BASE_DB RUN_DIR"""
import json, sqlite3, sys
base = sqlite3.connect(f'file:{sys.argv[1]}?mode=ro', uri=True)
run = sqlite3.connect(f'file:{sys.argv[2]}/dream_team.db?mode=ro', uri=True)
sc = json.load(open(f'{sys.argv[2]}/scenario.json'))
ids = [m['id'] for m in sc['matches']]; q = ','.join(map(str, ids))
bad = []
def check(name, cond, detail=''):
    print(('ok   ' if cond else 'FAIL ') + name, detail)
    if not cond: bad.append(name)
st = dict(run.execute(f'SELECT id,status FROM cs_matches WHERE id IN ({q})'))
check('every scenario match finished', all(v == 'finished' for v in st.values()), st)
for mid, raw in run.execute(f'SELECT id,state FROM cs_matches WHERE id IN ({q})'):
    s = json.loads(raw)
    sets = run.execute('SELECT count(*) FROM cs_settlements WHERE mid=?', (mid,)).fetchone()[0]
    rated = bool((s.get('settlement') or {}).get('rated'))
    check(f'match {mid}: settled once iff rated ({s["mode"]})', sets == (1 if rated else 0), (sets, rated))
    rew = run.execute('SELECT count(*), coalesce(sum(amount),0) FROM cs_rewards WHERE mid=?', (mid,)).fetchone()
    led = run.execute("SELECT count(*), coalesce(sum(delta),0) FROM league_ledger WHERE kind='match' AND ref=?", (str(mid),)).fetchone()
    check(f'match {mid}: rewards == ledger rows', rew == led, (rew, led))
    check(f'match {mid}: rewards == state settlement', rew[1] == sum((s.get('settlement') or {}).get('rewards', [0, 0])), rew)
    for i, m in enumerate(s.get('completed', [])):
        n = run.execute('SELECT count(*) FROM cs_match_replays WHERE mid=? AND map_index=?', (mid, i)).fetchone()[0]
        if s['engine'] == 'emsim-1.0':
            check(f'match {mid} map {i}: one replay per round', n == len(m.get('history', [])) , (n, len(m.get('history', []))))
    exp = 2 if s.get('mode') == 'ranked' else 0
    elo = s.get('settlement', {}).get('elo_delta', [0, 0])
    check(f'match {mid}: elo deltas symmetric', elo[0] == -elo[1], elo)
maxl = base.execute('SELECT max(id) FROM league_ledger').fetchone()[0]
bw = {(g, u): b for g, u, b in base.execute('SELECT gid,uid,balance FROM league_wallet')}
rw = {(g, u): b for g, u, b in run.execute('SELECT gid,uid,balance FROM league_wallet')}
led = {}
for g, u, d in run.execute('SELECT gid,uid,delta FROM league_ledger WHERE id>?', (maxl,)):
    led[(g, u)] = led.get((g, u), 0) + d
diff = {k: (rw.get(k, 0) - bw.get(k, 0), led.get(k, 0)) for k in set(rw) | set(led) if rw.get(k, 0) - bw.get(k, 0) != led.get(k, 0)}
check('wallet change == new ledger rows, every account', not diff, diff)
check('no scenario locks left', run.execute(f'SELECT count(*) FROM cs_match_locks WHERE mid IN ({q})').fetchone()[0] == 0)
check('integrity', run.execute('PRAGMA integrity_check').fetchone()[0] == 'ok')
print('INVARIANTS OK' if not bad else f'{len(bad)} FAILED')
