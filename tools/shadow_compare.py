"""Live shadow comparison: the Python services (6194 Major board, 6193 reads) vs league-core (6295), same requests.
A difference counts only when two Python answers around the Rust one agree (no data change in between).
Reads group tokens from the live DB read-only; prints a one-line summary, details of differences to stderr.
Usage (root): shadow_compare.py DB"""
import gzip, json, sqlite3, sys, time, urllib.request, urllib.error
db = sqlite3.connect(f'file:{sys.argv[1]}?mode=ro', uri=True, timeout=5)
groups = db.execute('SELECT gid, token FROM league_groups ORDER BY gid').fetchall()
events = {g: [t for t, in db.execute("SELECT id FROM cs_tourneys WHERE gid IN (?,?) AND status IN ('running','finished') ORDER BY start DESC, id DESC LIMIT 3", (g, 'academy:' + g))] for g, _ in groups}
db.close()
def get(url, headers):
    req = urllib.request.Request(url, headers=dict(headers, **{'Accept-Encoding': 'gzip'}))
    try:
        r = urllib.request.urlopen(req, timeout=10); status = r.status
    except urllib.error.HTTPError as e:
        r = e; status = e.code
    raw = r.read()
    if r.headers.get('Content-Encoding') == 'gzip': raw = gzip.decompress(raw)
    if 'json' in (r.headers.get('Content-Type') or ''):
        v = json.loads(raw)
        if isinstance(v, dict): v.pop('now', None)
        return status, v
    return status, raw.decode('utf-8', 'replace')
cases = []
for gid, token in groups:
    h = {'Authorization': 'Bearer ' + token}
    cases += [(6194, f'/cs-league/major/{gid}', h), (6193, f'/cs-league/read/opponent-availability/{gid}', h),
              (6193, f'/cs-league/read/event-players/{gid}', h), (6194, f'/cs-league/major/{gid}', {'Authorization': 'Bearer x'})]
    cases += [(6193, f'/cs-league/read/event-players/{gid}/{t}{p}', h) for t in events[gid] for p in ('', '?phase=early', '?phase=playoff')]
same = diff = moved = 0; t_py = t_rs = 0.0
for port, path, h in cases:
    t = time.perf_counter(); a = get(f'http://127.0.0.1:{port}{path}', h); t_py += time.perf_counter() - t
    t = time.perf_counter()
    try:
        b = get(f'http://127.0.0.1:6295{path}', h)
    except TimeoutError:
        b = ('timeout', None)
    dt = time.perf_counter() - t; t_rs += dt
    if dt > 2: print(f'SLOW rust {dt:.1f}s {path.split("/")[3]} {"bad-token" if h["Authorization"] == "Bearer x" else ""}', file=sys.stderr)
    a2 = get(f'http://127.0.0.1:{port}{path}', h)
    if a != a2: moved += 1
    elif a == b: same += 1
    else:
        diff += 1; print('DIFF', path, a[0], b[0], json.dumps(a[1], ensure_ascii=False)[:300], '||', json.dumps(b[1], ensure_ascii=False)[:300], file=sys.stderr)
print(f'{time.strftime("%F %T")} requests={len(cases)} same={same} different={diff} changed_meanwhile={moved} '
      f'python_ms={t_py/len(cases)*1000:.1f} rust_ms={t_rs/len(cases)*1000:.1f}', flush=True)
