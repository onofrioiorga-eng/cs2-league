#!/usr/bin/env bash
# Tournament reconciliation runs.  Usage: t5_run.sh setup | run NAME LOOP MODE "KILL_AT..." | compare NAME [--exact]
set -euo pipefail
T=~/league-rework-test
IMAGE=sha256:72f341f0ffcf6621ef820277642c5d63955f7beeac3683433ce09cac96379c78
dock() { sudo -n docker run --rm --name "lr5-$1" --network none -e LR_OVERRIDES=1 --cpus "${CPUS:-6}" --memory 8g --pids-limit 600 \
  -v $T/plugin:/plugins:ro -v $T/tools:/tools:ro -v $T/${LCDIR:-stage3/lc}:/lc:ro -v "$2":/state --workdir /tools --entrypoint python $IMAGE -B -u "${@:3}"; }
case "$1" in
setup)
  d=$T/runs/t5base; rm -rf $d; mkdir -p $d; cp $T/base/dream_team.db $d/
  dock setup $d t5_setup.py /state ;;
run)
  name=$2; loop=$3; mode=$4; kills=${5:-}
  d=$T/runs/$name; rm -rf "$d"; mkdir -p "$d"; cp $T/runs/t5base/* "$d"/; start=$(date +%s)
  for k in $kills; do
    ( dock $name "$d" t5_driver.py /state $loop $mode >>"$d/stdout" 2>&1 || true ) & pid=$!; sleep "$k"
    sudo -n docker kill --signal KILL "lr5-$name" >/dev/null 2>&1 && echo "$name: killed after ${k}s" || echo "$name: already finished"
    wait $pid || true; sleep 1
  done
  [ -f "$d/DONE" ] || dock $name "$d" t5_driver.py /state $loop $mode >>"$d/stdout" 2>&1
  echo "$name: done in $(( $(date +%s) - start ))s"; cat "$d/driver.log" | grep -v "bet refused" | tail -6; echo "bets refused: $(grep -c 'bet refused' $d/driver.log || true)" ;;
compare)
  sudo -n docker run --rm --network none -v $T/tools:/tools:ro -v $T/runs/$2:/state --entrypoint python $IMAGE -B /tools/t5_compare.py /state ${3:-} ;;
esac
