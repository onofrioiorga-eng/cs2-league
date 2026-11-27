#!/usr/bin/env bash
# Stage 3 reconciliation runs on copies.  Usage: s3_run.sh NAME MODE "KILL_AT..." [workerkill]
set -euo pipefail
T=~/league-rework-test
IMAGE=sha256:72f341f0ffcf6621ef820277642c5d63955f7beeac3683433ce09cac96379c78
name=$1; mode=$2; kills=${3:-}; wk=${4:-}
d=$T/runs/$name; rm -rf "$d"; mkdir -p "$d"; cp $T/runs/base/* "$d"/
dock() { sudo -n docker run --rm --name "lr-$name" --network none -e LR_OVERRIDES=1 --cpus 4 --memory 6g --pids-limit 400 \
  -v $T/plugin:/plugins:ro -v $T/tools:/tools:ro -v $T/${LCDIR:-stage3/lc}:/lc:ro -v "$d":/state --workdir /tools --entrypoint python $IMAGE -B -u s3_driver.py /state $mode; }
start=$(date +%s)
if [ -n "$wk" ]; then   # kill -9 worker processes at random moments while the loop runs
  ( sleep 8; for i in 1 2 3 4 5 6; do sleep $((RANDOM % 6 + 3)); n=$(sudo -n docker exec "lr-$name" python /tools/s3_killworkers.py $([ "$wk" = runnerkill ] && echo runner) 2>/dev/null || echo 0); echo "$name: killed $n $wk processes" >> "$d/kills.log"; done ) &
fi
for k in $kills; do
  ( dock >>"$d/stdout" 2>&1 || true ) & pid=$!; sleep "$k"
  sudo -n docker kill --signal KILL "lr-$name" >/dev/null 2>&1 && echo "$name: killed after ${k}s" || echo "$name: already finished"
  wait $pid || true; sleep 1
done
[ -f "$d/DONE" ] || dock >>"$d/stdout" 2>&1
wait
sudo -n docker run --rm --network none -v $T/plugin:/plugins:ro -v $T/tools:/tools:ro -v "$d":/state --workdir /tools --entrypoint python $IMAGE -B restart_compare.py /state > $T/runs/$name.result.json
echo "$name: done in $(( $(date +%s) - start ))s"; cat "$d/driver.log"; [ -f "$d/kills.log" ] && cat "$d/kills.log"; grep -ciE "warn|error" "$d/rust.log" | sed 's/^/rust log warnings+errors: /'
