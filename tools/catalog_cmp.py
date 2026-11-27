"""Exact comparison (types and float bits) of two catalog dumps.  Usage: catalog_cmp.py A B"""
import json, sys
a, b = (json.load(open(f)) for f in sys.argv[1:3])
bad = []
def walk(x, y, p):
    if type(x) != type(y): bad.append((p, x, y)); return
    if isinstance(x, dict):
        if set(x) != set(y): bad.append((p, sorted(set(x) ^ set(y))[:5], '')); return
        for k in x: walk(x[k], y[k], p + '/' + k)
    elif x != y: bad.append((p, x, y))
walk(a, b, '')
print(f"cards {len(a['tiers'])}, fields compared ok={not bad}, differences {len(bad)}", bad[:8])
