"""Start `league-core web` and POST every QQ command request (one JSON per line) to /qq/command; output lines like
task B's qqhost: {"i", "ok"|"err", "ms"}.  Usage: q14_client.py LC_BIN STATE REQUESTS OUT"""
import json, subprocess, sys, time, urllib.request, urllib.error
lc, state, reqs, out = sys.argv[1:5]
proc = subprocess.Popen([lc, 'web', '--db', f'{state}/dream_team.db', '--state', state, '--plugin-root', '/plugins',
                         '--worker', '/lc/league_worker.py', '--python', 'python', '--listen', '127.0.0.1:6191', '--workers', '1'],
                        stderr=open(f'{state}/web.log', 'w'))
for _ in range(100):
    try:
        urllib.request.urlopen('http://127.0.0.1:6191/cs-league/health', timeout=2); break
    except Exception:
        time.sleep(0.2)
with open(out, 'w', encoding='utf-8') as f:
    for i, line in enumerate(open(reqs, encoding='utf-8')):
        t0 = time.time()
        req = urllib.request.Request('http://127.0.0.1:6191/qq/command', data=line.encode(), headers={'Content-Type': 'application/json'})
        try:
            r = {'ok': json.loads(urllib.request.urlopen(req, timeout=120).read())}
        except urllib.error.HTTPError as e:
            r = {'err': e.read().decode('utf-8', 'replace')[:500], 'status': e.code}
        r.update(i=i, ms=int((time.time() - t0) * 1000))
        f.write(json.dumps(r, ensure_ascii=False) + '\n')
proc.terminate(); proc.wait(10)
