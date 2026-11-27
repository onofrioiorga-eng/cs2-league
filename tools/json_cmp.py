"""Exact JSON comparison (types, list lengths, keys, values).  Usage: json_cmp.py A B"""
import json, sys
a, b = (json.load(open(f)) for f in sys.argv[1:3])
bad = []
def walk(x, y, p):
    if type(x) != type(y): bad.append((p, str(x)[:60], str(y)[:60])); return
    if isinstance(x, dict):
        if set(x) != set(y): bad.append((p, 'keys', sorted(set(x) ^ set(y))[:5])); return
        for k in x: walk(x[k], y[k], p + '/' + k)
    elif isinstance(x, list):
        if len(x) != len(y): bad.append((p, 'len', len(x), len(y))); return
        for i, (u, v) in enumerate(zip(x, y)): walk(u, v, p + '[%d]' % i)
    elif x != y: bad.append((p, x, y))
walk(a, b, '')
n = [0]
def cnt(x):
    if isinstance(x, dict): [cnt(v) for v in x.values()]
    elif isinstance(x, list): [cnt(v) for v in x]
    else: n[0] += 1
cnt(a)
print('leaf fields', n[0], 'differences', len(bad), bad[:6])
