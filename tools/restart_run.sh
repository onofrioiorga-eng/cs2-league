#!/usr/bin/env bash
# Orchestrates the mid-match restart test on CJC.  Only touches ~/league-rework-test; the live plugin and
# database are read (copied) once by prepare.  Usage: restart_run.sh prepare | run NAME MODE "KILL_AT..." | compare
set -euo pipefail
T=~/league-rework-test
IMAGE=sha256:72f341f0ffcf6621ef820277642c5d63955f7beeac3683433ce09cac96379c78
LIVE=/opt/qq-bot/data/plugins/astrbot_plugin_daily_player
dock() { sudo -n docker run --rm --name "$1" --network none -e LR_OVERRIDES=${LR_OVERRIDES:-0} --cpus 3 --memory 4g --pids-limit 256 \
  -v $T/plugin:/plugins:ro -v $T/tools:/tools:ro -v "$2":/state --workdir /tools --entrypoint python $IMAGE -B -u "${@:3}"; }
case "$1" in
prepare)
  rm -rf $T/plugin; mkdir -p $T/plugin
  sudo -n cp -a $LIVE $T/plugin/astrbot_plugin_daily_player
  sudo -n chown -R "$(id -u):$(id -g)" $T/plugin; rm -rf $T/plugin/astrbot_plugin_daily_player/__pycache__
  ( cd $T/plugin/astrbot_plugin_daily_player && sha256sum -c $T/stage1/base.sha256 )   # live == patch base
  cp $T/stage1/plugin/{matches.py,main.py,maintenance.py} $T/plugin/astrbot_plugin_daily_player/
  mkdir -p $T/runs; rm -rf $T/runs/base; mkdir $T/runs/base; cp $T/base/dream_team.db $T/runs/base/
  dock lr-setup $T/runs/base restart_setup.py /state ;;
run)
  name=$2; mode=$3; kills=${4:-}
  d=$T/runs/$name; rm -rf "$d"; mkdir -p "$d"; cp $T/runs/base/* "$d"/
  start=$(date +%s)
  for k in $kills; do
    ( dock lr-$name "$d" restart_driver.py /state $mode >>"$d/stdout" 2>&1 || true ) &
    pid=$!; sleep "$k"
    sudo -n docker kill --signal KILL lr-$name >/dev/null 2>&1 && echo "$name: killed after ${k}s" || echo "$name: already finished"
    wait $pid || true; sleep 1
  done
  [ -f "$d/DONE" ] || dock lr-$name "$d" restart_driver.py /state $mode >>"$d/stdout" 2>&1
  echo "$name: done in $(( $(date +%s) - start ))s" ;;
compare)
  for d in $T/runs/*/; do n=$(basename $d); [ $n = base ] && continue
    dock lr-cmp-$n "$d" restart_compare.py /state > $T/runs/$n.result.json; done ;;
esac
