"""Simulate rounds of a copied live match with the plugin code, recording every runner call (request bytes,
runner, wall time).  Usage: s4_capture.py DB OUT_DIR ROUNDS MID..."""
import json, sqlite3, subprocess, sys, time
from pathlib import Path
sys.path.insert(0, '/plugins')
from astrbot_plugin_daily_player import matches as M, seven_map_coach as SMC
out = Path(sys.argv[2]); out.mkdir(exist_ok=True); n = int(sys.argv[3])
calls = []
real = subprocess.run
def spy(args, input=None, **kw):
    t = time.perf_counter(); r = real(args, input=input, **kw); dt = time.perf_counter() - t
    i = len(calls); (out / f'req{i:03d}.json').write_bytes(input); (out / f'res{i:03d}.json').write_bytes(r.stdout)
    calls.append({'i': i, 'runner': Path(str(args[0])).name, 'op': json.loads(input)['operation'], 'bytes_in': len(input), 'bytes_out': len(r.stdout), 'ms': round(dt * 1000, 1)})
    return r
SMC.subprocess.run = spy
db = sqlite3.connect(f'file:{sys.argv[1]}?mode=ro', uri=True)
jobs = []
for arg in sys.argv[4:]:
    mid, _, forced = arg.partition(':')          # MID or MID:MapName (fresh map of that match's rosters)
    s = json.loads(db.execute('SELECT state FROM cs_matches WHERE id=?', (int(mid),)).fetchone()[0])
    if forced:
        ms = M.MatchStore.__new__(M.MatchStore)
        s['maps'] = [dict(s['maps'][0], name=forced)]; s['map_index'] = 0; s['completed'] = []; s.pop('current', None)
        ms._start_map(s, 0.0)
    jobs.append(s)
for s in jobs:
    m = s['current']
    for _ in range(n):
        if m['winner'] is not None: break
        for t in (0, 1):  # prep preview of the smart coach (as _plan does), then the round
            M.emsim_adapter.smart_preview(m, t, s['seed'], s['map_index'])
        m, _ = M._simulate_live_round(m, M._round_commands(dict(s, current=m)), s['seed'], s['map_index'], M.smart_teams(s))
json.dump(calls, open(out / 'calls.json', 'w'))
import statistics
for op in sorted({(c['runner'], c['op']) for c in calls}):
    xs = [c['ms'] for c in calls if (c['runner'], c['op']) == op]
    print(op, 'calls', len(xs), 'median ms', statistics.median(xs), 'max', max(xs), 'median request KB', statistics.median(c['bytes_in'] for c in calls if (c['runner'], c['op']) == op) // 1024)
