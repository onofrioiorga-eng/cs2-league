"""Advance every real event of the copy from CLOCK0 to CLOCK1 on a virtual clock (30 s per tick), sync compute.
Scripted bettors (two richest members of the group) bet on each market when it opens.
Usage: t6_driver.py STATE LOOP   LOOP: python | rust"""
import json, subprocess, sys, uuid
from t5_common import tourney_stores, load_json, save_json
from astrbot_plugin_daily_player import maintenance

if __name__ == '__main__':
    state, loop = sys.argv[1:3]
    sc = load_json(f'{state}/t6.json', None)
    league, ms, ts, bets = tourney_stores(state)
    ts.sync = True
    log = open(f'{state}/driver.log', 'a', buffering=1)
    notes_file = open(f'{state}/py-notes.jsonl', 'a', buffering=1)
    rust = None
    if loop == 'rust':
        rust = subprocess.Popen(['/lc/league-core', 'loop', '--clock', 'stdin', '--db', f'{state}/dream_team.db', '--state', state,
                                 '--plugin-root', '/plugins', '--worker', '/lc/league_worker.py', '--python', 'python', '--sim-workers', '1'],
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=open(f'{state}/rust.log', 'a'), text=True, bufsize=1)
    def rust_cmd(line):
        rust.stdin.write(line + '\n'); rust.stdin.flush()
        reply = rust.stdout.readline().strip()
        if not reply.startswith('done'):
            raise SystemExit(f'league-core: {reply!r}')
    seen, placed, refused = set(), 0, 0
    def bettors():
        global placed, refused
        with league.connect() as db:
            rows = db.execute("SELECT id,gid,state FROM cs_tourneys WHERE status='running' ORDER BY id").fetchall()
        for tid, gid, raw in rows:
            for m in bets.markets(json.loads(raw)):
                key = (tid, m['market'])
                if key in seen:
                    continue
                seen.add(key)
                with league.connect() as db:
                    uids = [u for u, in db.execute("""SELECT w.uid FROM league_wallet w JOIN league_members m USING(gid,uid)
                        WHERE w.gid=? AND m.active AND w.balance>500000 ORDER BY w.balance DESC, w.uid LIMIT 2""", (gid,))]
                for k, uid in enumerate(uids):
                    body = {'tid': tid, 'market': m['market'], 'pick': m['picks'][k % len(m['picks'])],
                            'stake': 10_000 * (k + 1), 'request_id': f'req-{tid:012d}-{m["market"]}-{k}'}
                    try:
                        with league.connect() as db:
                            db.execute('BEGIN IMMEDIATE'); bets.web_place(db, gid, uid, body)
                        placed += 1
                    except ValueError as exc:
                        refused += 1; log.write(f'bet refused {tid} {m["market"]} {uid}: {exc}\n')
    clock, n = sc['clock0'], 0
    while clock <= sc['clock1']:
        bettors()
        if loop == 'python':
            for gid, note in ts.tick(clock):
                notes_file.write(json.dumps({'gid': gid, 'text': str(note), 'short': getattr(note, 'short', None) or None,
                                             'card': bool(getattr(note, 'card', None))}, ensure_ascii=False) + '\n')
        else:
            maintenance.astrbot_beat(state, clock)
            rust_cmd(f'tourney {clock!r} sync')
        clock += 30; n += 1
        if n % 120 == 0:
            log.write(f'tick {n}\n')
    log.write(f'done n={n} placed={placed} refused={refused}\n')
    if rust:
        rust.stdin.close(); rust.wait(60)
    ts.stop()
    open(f'{state}/DONE', 'w').write(str(n))
