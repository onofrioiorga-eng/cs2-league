"""ETag/304, gzip and behaviour while the database is exclusively locked.  Usage: s2http_extra.py DB"""
import gzip, sqlite3, sys, threading, time, urllib.request, urllib.error
db = sqlite3.connect(f'file:{sys.argv[1]}?mode=ro', uri=True)
gid, token = db.execute('SELECT gid,token FROM league_groups ORDER BY gid LIMIT 1').fetchone(); db.close()
H = {'Authorization': 'Bearer ' + token}
def get(base, extra=None):
    req = urllib.request.Request(base + f'/cs-league/major/{gid}', headers=dict(H, **(extra or {})))
    t = time.perf_counter()
    try: r = urllib.request.urlopen(req, timeout=30); s = r.status
    except urllib.error.HTTPError as e: r = e; s = e.code
    return s, {k.lower(): v for k, v in r.headers.items()}, r.read(), time.perf_counter() - t
s, h, b, _ = get('http://rust:6295')
print('plain', s, len(b), 'bytes; etag', h.get('etag'))
s2, h2, b2, _ = get('http://rust:6295', {'Accept-Encoding': 'gzip'})
print('gzip', s2, h2.get('content-encoding'), len(b2), 'bytes ->', len(gzip.decompress(b2)))
s3, *_ = get('http://rust:6295', {'If-None-Match': h['etag']})
print('if-none-match ->', s3)
_, _, pyb, _ = get('http://py-major:6194'); print('python body', len(pyb), 'bytes (no gzip)')
# Hold an exclusive lock on the copy for 3 s, then ask both services.
lock = sqlite3.connect(sys.argv[1].replace('mode=ro', ''), timeout=5, isolation_level=None)
lock.execute('BEGIN EXCLUSIVE')
res = {}
def ask(name, base): res[name] = get(base)
ts = [threading.Thread(target=ask, args=(n, u)) for n, u in (('rust', 'http://rust:6295'), ('python', 'http://py-major:6194'))]
[t.start() for t in ts]; time.sleep(3); lock.execute('ROLLBACK'); [t.join() for t in ts]
for n, (s, h, b, dt) in res.items():
    print(f'locked 3 s: {n} -> {s} after {dt:.2f}s, stale header {h.get("x-league-core-stale")}, body {len(b)} bytes')
