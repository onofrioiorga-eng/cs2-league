"""Summarise restart test results against a baseline run.  Usage: restart_summary.py RUNS_DIR BASELINE NAME..."""
import json, sys
T = sys.argv[1]
c = json.load(open(f'{T}/{sys.argv[2]}.result.json'))
print('baseline:', sys.argv[2])
for n in sys.argv[3:]:
    r = json.load(open(f'{T}/{n}.result.json'))
    print(f"== {n}: starts={r['starts']} integrity={r['integrity']} locks_left={r['locks_left']} ledger_rows={r['ledger_rows']}")
    for mid, m in r['matches'].items():
        cm = c['matches'][mid]
        verdict = '== control' if m['state_sha'] == cm['state_sha'] else f"DIFFERENT (control: {cm['maps']} {cm['series']})"
        print(f"  {mid} {m['status']} {m['series']} maps={m['maps']} rounds={m['rounds']} reason={m['reason']}  {verdict}")
    print('  replays', r['replays'], 'control', c['replays'])
    for k, v in r['tables'].items():
        print('  table', k, 'same' if v == c['tables'][k] else 'DIFFERENT')
    print('  refused actions:', r['late_actions'])
