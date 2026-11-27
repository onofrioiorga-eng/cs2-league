"""Per-call cost of the runner: one process per request (as the plugin does) vs one long-lived --serve process.
Usage: s4_timing.py CAPTURE_DIR RUNNER_BINARY   (EMSIM_DATA must be set)"""
import json, statistics, subprocess, sys, time
C, NEW = sys.argv[1], sys.argv[2]
calls = json.load(open(f'{C}/calls.json'))
for op, runner in (('play', 'coach-seven-close35'), ('decide', 'coach-seven')):
    reqs = [open('%s/req%03d.json' % (C, c['i']), 'rb').read() for c in calls if c['op'] == op and c['runner'] == runner]
    for _ in range(2):   # second pass reported (warm page cache)
        one = []
        for r in reqs:
            t = time.perf_counter(); subprocess.run([NEW], input=r, capture_output=True, check=True); one.append(time.perf_counter() - t)
        p = subprocess.Popen([NEW, '--serve'], stdin=subprocess.PIPE, stdout=subprocess.PIPE); srv = []
        for r in reqs:
            t = time.perf_counter(); p.stdin.write(r.replace(b'\n', b'') + b'\n'); p.stdin.flush(); p.stdout.readline(); srv.append(time.perf_counter() - t)
        p.stdin.close(); p.wait()
    print(f'{op:6s} n={len(reqs)}: one-shot median {statistics.median(one)*1000:.1f} ms, serve median {statistics.median(srv)*1000:.1f} ms '
          f'(first serve call {srv[0]*1000:.1f} ms); total {sum(one):.2f} s -> {sum(srv):.2f} s')
t = time.perf_counter()
for _ in range(20):
    subprocess.run([NEW], input=b'{"operation":"none"}', capture_output=True)
print(f'bare process start + exit: {(time.perf_counter() - t) / 20 * 1000:.1f} ms')
