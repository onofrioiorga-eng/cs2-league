"""Field-by-field comparison of two endpoint dumps.  Types are strict (int vs float vs bool), floats exact.
Object key order is ignored (JSON objects), list order is not.  Usage: stage2_compare.py REF RUST"""
import json, sys
from collections import Counter

ref, got = (json.load(open(p, encoding='utf-8')) for p in sys.argv[1:3])
diffs = []

def cmp(a, b, path):
    if type(a) is not type(b):
        diffs.append((path, f'type {type(a).__name__} != {type(b).__name__}', a, b)); return
    if isinstance(a, dict):
        for k in a.keys() - b.keys(): diffs.append((path + '/' + k, 'missing in rust', a[k], None))
        for k in b.keys() - a.keys(): diffs.append((path + '/' + k, 'extra in rust', None, b[k]))
        for k in a.keys() & b.keys(): cmp(a[k], b[k], path + '/' + k)
    elif isinstance(a, list):
        if len(a) != len(b): diffs.append((path, f'len {len(a)} != {len(b)}', len(a), len(b))); return
        for i, (x, y) in enumerate(zip(a, b)): cmp(x, y, f'{path}[{i}]')
    elif a != b:
        diffs.append((path, 'value', a, b))

cmp(ref, got, '')
leaves = 0
def count(v):
    global leaves
    if isinstance(v, dict): [count(x) for x in v.values()]
    elif isinstance(v, list): [count(x) for x in v]
    else: leaves += 1
count(ref)
print(f'{len(ref)} responses, {leaves} leaf fields compared; differences: {len(diffs)}')
print(Counter(p.split('|')[0].lstrip('/') for p, *_ in diffs))
for d in diffs[:25]:
    print(' ', d)
sys.exit(1 if diffs else 0)
