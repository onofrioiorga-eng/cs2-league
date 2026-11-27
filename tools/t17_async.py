"""Tournament starts with real async series compute (as live league-core-tourney): `league-core tourney-loop
--clock stdin` without sync, 30 virtual seconds per tick, REAL seconds between ticks so the series worker
processes run concurrently.  Usage: t17_async.py STATE LC CLOCK0 TICKS REAL_SLEEP"""
import subprocess, sys, time
state, lc, c0, ticks, pause = sys.argv[1], sys.argv[2], float(sys.argv[3]), int(sys.argv[4]), float(sys.argv[5])
p = subprocess.Popen([lc, 'tourney-loop', '--clock', 'stdin', '--db', f'{state}/dream_team.db', '--state', state, '--plugin-root', '/plugins',
                      '--worker', '/lc/league_worker.py', '--python', 'python', '--timeout', '600'],
                     stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=open(f'{state}/rust.log', 'a'), text=True, bufsize=1)
log = open(f'{state}/driver.log', 'a', buffering=1)
for i in range(ticks):
    t0 = time.time()
    p.stdin.write(f'tourney {c0 + 30 * i!r}\n'); p.stdin.flush()
    log.write(f'{i} {p.stdout.readline().strip()[:200]} {time.time() - t0:.1f}s\n')
    time.sleep(pause)
p.stdin.close(); p.wait(60)
log.write('DONE\n')
