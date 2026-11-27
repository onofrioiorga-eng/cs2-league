"""Same requests to the Python services and to league-core; compare status, body and headers.
Usage: s2http_compare.py /league/dream_team.db"""
import gzip, json, sqlite3, sys, time, urllib.request, urllib.error
from collections import Counter
db = sqlite3.connect(f'file:{sys.argv[1]}?mode=ro', uri=True)
PY_MAJOR, PY_READS, RUST = 'http://py-major:6194', 'http://py-reads:6193', 'http://rust:6295'
HEADERS = ('cache-control', 'x-content-type-options', 'x-frame-options', 'referrer-policy', 'content-security-policy')

def get(base, path, headers, method='GET', body=None):
    req = urllib.request.Request(base + path, data=body, method=method, headers=dict(headers, **{'Accept-Encoding': 'gzip'}))
    try:
        r = urllib.request.urlopen(req, timeout=20); status = r.status
    except urllib.error.HTTPError as e:
        r = e; status = e.code
    raw = r.read()
    if r.headers.get('Content-Encoding') == 'gzip':
        raw = gzip.decompress(raw)
    return status, {k.lower(): v for k, v in r.headers.items()}, raw

def norm(raw, ctype):
    if 'json' in (ctype or ''):
        v = json.loads(raw)
        if isinstance(v, dict): v.pop('now', None)
        return v
    return raw.decode('utf-8', 'replace')

def fix_fixture_now(v):
    return v

cases = []
groups = db.execute('SELECT gid, token FROM league_groups ORDER BY gid').fetchall()
for gid, token in groups:
    ok = {'Authorization': 'Bearer ' + token}
    sess = db.execute("SELECT uid FROM cs_sessions WHERE token_hash LIKE 'lrtest%' AND gid=?", (gid,)).fetchall()
    cases += [('major', f'/cs-league/major/{gid}', ok), ('major', f'/cs-league/major/{gid}', {}),
              ('major', f'/cs-league/major/{gid}', {'Authorization': 'Bearer wrong'}),
              ('major', f'/cs-league/major/{gid}', {'Authorization': 'Bearer ' + 'x' * 101}),
              ('major', f'/cs-league/major/{gid}', dict(ok, **{'X-Manager-Token': 'not-a-session'})),
              ('major', f'/cs-league/major/{gid}', dict(ok, **{'X-Manager-Token': 'y' * 101}))]
    cases += [('major', f'/cs-league/major/{gid}', dict(ok, **{'X-Manager-Token': f'lr-test-{kind}-{gid}'})) for kind in ('active', 'inactive')]
    cases += [('reads', f'/cs-league/read/opponent-availability/{gid}', ok), ('reads', f'/cs-league/read/opponent-availability/{gid}', {}),
              ('reads', f'/cs-league/read/event-players/{gid}', ok), ('reads', f'/cs-league/read/event-players/{gid}', {'Authorization': 'Bearer bad'}),
              ('reads', f'/cs-league/read/event-players/{gid}/99999999', ok), ('reads', f'/cs-league/read/event-players/{gid}/abc', ok),
              ('reads', f'/cs-league/read/event-players/{gid}?phase=bogus', ok)]
    for tid, in db.execute("SELECT id FROM cs_tourneys WHERE gid IN (?,?) AND status IN ('running','finished') ORDER BY id DESC LIMIT 6", (gid, 'academy:' + gid)):
        for phase in ('', '?phase=early', '?phase=playoff'):
            cases.append(('reads', f'/cs-league/read/event-players/{gid}/{tid}{phase}', ok))
cases += [('major', '/cs-league/major/abc', {}), ('reads', '/cs-league/read/opponent-availability/abc', {'Authorization': 'Bearer x'}),
          ('major', '/cs-league/static/major.js', {}), ('major', '/cs-league/static/major.css', {}),
          ('reads', '/cs-league/read/assets/event_players.js', {}), ('reads', '/cs-league/read/assets/nope.js', {}),
          ('reads', '/cs-league/read/health', {})]
diffs, kinds, sizes = [], Counter(), []
for svc, path, headers in cases:
    a = get(PY_MAJOR if svc == 'major' else PY_READS, path, headers)
    t = time.perf_counter(); b = get(RUST, path, headers); sizes.append(time.perf_counter() - t)
    kinds[(svc, a[0])] += 1
    problems = []
    if a[0] != b[0]: problems.append(f'status {a[0]} != {b[0]}')
    elif norm(a[2], a[1].get('content-type')) != norm(b[2], b[1].get('content-type')): problems.append('body')
    for h in HEADERS:
        if a[1].get(h) != b[1].get(h): problems.append(f'header {h}: {a[1].get(h)!r} != {b[1].get(h)!r}')
    if problems:
        diffs.append((path, sorted(headers), problems, a[2][:60].decode('utf-8','replace'), b[2][:60].decode('utf-8','replace')))
print(f'{len(cases)} requests; python status mix {dict(kinds)}')
print(f'differences: {len(diffs)}')
for d in diffs[:30]: print(' ', d)
sizes.sort(); print(f'league-core latency median {sizes[len(sizes)//2]*1000:.1f} ms, p95 {sizes[int(len(sizes)*.95)]*1000:.1f} ms')
