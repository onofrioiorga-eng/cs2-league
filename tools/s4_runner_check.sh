#!/usr/bin/env bash
# Rebuilt runner vs the shipped binaries on captured requests; serve mode vs one-shot; timings.
set -euo pipefail
T=~/league-rework-test; C=$T/stage4/capture; SM=$T/plugin/astrbot_plugin_daily_player/seven_map; NEW=$T/stage4/coach-seven-rebuilt
export EMSIM_DATA=$T/plugin/astrbot_plugin_daily_player/emsim/data
same=0; diff=0; t_old=0; t_new=0; n=0
: > $C/serve-input.jsonl
for req in $C/req*.json; do
  i=${req##*/req}; i=${i%.json}
  live=$(python3 -c "import json;c=json.load(open('$C/calls.json'))[int('$i')];print(c['runner'])")
  s=$(date +%s%N); $SM/$live < $req > $C/live$i.out; t_old=$((t_old+$(date +%s%N)-s))
  s=$(date +%s%N); $NEW < $req > $C/new$i.out; t_new=$((t_new+$(date +%s%N)-s))
  cmp -s $C/live$i.out $C/new$i.out && same=$((same+1)) || { diff=$((diff+1)); echo "DIFF req$i ($live)"; }
  cmp -s $C/live$i.out $C/res$i.json || echo "note: req$i live rerun differs from the captured answer"
  tr -d '\n' < $req >> $C/serve-input.jsonl; echo >> $C/serve-input.jsonl; n=$((n+1))
done
echo "rebuilt one-shot vs shipped binary: $same identical, $diff different (of $n requests)"
echo "one-shot total: shipped $((t_old/1000000)) ms, rebuilt $((t_new/1000000)) ms"
s=$(date +%s%N); $NEW --serve < $C/serve-input.jsonl > $C/serve-output.jsonl; t_srv=$(( ($(date +%s%N)-s)/1000000 ))
python3 - $C <<'PY'
import sys, pathlib
C = pathlib.Path(sys.argv[1]); outs = (C / 'serve-output.jsonl').read_bytes().split(b'\n')[:-1]
reqs = sorted(C.glob('req*.json')); bad = [r.name for r, o in zip(reqs, outs) if o != (C / ('live' + r.name[3:-5] + '.out')).read_bytes()]
print(f'serve mode, one process: {len(outs)} answers, {len(outs) - len(bad)} byte-identical to the shipped one-shot answers', bad[:5])
PY
echo "serve mode total: ${t_srv} ms for $n requests"
