#!/usr/bin/env bash
# New-path runs with task A's tools (read-only from ~/league-par-A) in ~/league-rework-test/parA.
#   lrN.sh new NAME [driver args]   |   lrN.sh kill NAME N SEED [args]   |   lrN.sh conc NAME [args]
set -euo pipefail
A=$HOME/league-rework-test/parA
IMAGE=sha256:72f341f0ffcf6621ef820277642c5d63955f7beeac3683433ce09cac96379c78
CPUS=${CPUS:-2}; LC=${LC:-$HOME/league-rework-test/stage12/lc}
P=/AstrBot/data/plugins/astrbot_plugin_daily_player
dock() {
  local name=$1 run=$2 marker=$3; shift 3
  mkdir -p "$run/data" "$run/state"; cp "$A/tools/cmd_config.json" "$run/data/cmd_config.json"
  sudo -n docker run --rm --name "lrN-$name" --network none --cpus "$CPUS" --memory 8g --pids-limit 4096 \
    -e PYTHONHASHSEED=0 -e REPLAY_DET="${REPLAY_DET:-1}" -e REPLAY_CLOCK=/run/clock -e REPLAY_SEED="${REPLAY_SEED:-lrA}" \
    -e REPLAY_MARKER="$marker" -e REPLAY_DET_ROOTS=/AstrBot/data/plugins -e TZ=Asia/Shanghai \
    -v "$run/data:/AstrBot/data" -v "$A/plugin/astrbot_plugin_daily_player:$P:ro" \
    -v "$run/state:/AstrBot/data/plugin_data/daily_player" \
    -v "$A/tools:/tools:ro" -v "$A/tools/det/sitecustomize.py:/usr/local/lib/python3.12/site-packages/sitecustomize.py:ro" \
    -v "$LC:/lc:ro" -v "$HOME/league-rework-test/tools/parA:/mytools:ro" \
    -v "$A/manifest:/manifest:ro" -v "$run:/run" -v "$A/runs/scenario:/scenario:ro" ${REF:+-v "$A/runs/$REF:/ref:ro"} ${MARKREF:+-v "$A/runs/$MARKREF:/markref:ro"} \
    --workdir /tools --entrypoint python $IMAGE -B -u "$@"
}
fresh() { local d=$A/runs/$1; sudo -n rm -rf "$d"; mkdir -p "$d/state"; cp "$A/runs/scenario/dream_team.db" "$d/state/"; echo "$d"; }
SPAWN='sh /mytools/newpath_service.sh'
TGT='--web http://127.0.0.1:7190 --ctl http://127.0.0.1:7191 --clock /run/clock'
case "$1" in
new)  name=$2; shift 2; d=$(fresh "$name"); dock "$name" "$d" 0 driver.py /manifest/${MANIFEST:-manifest.json} /run --spawn "$SPAWN" $TGT "$@" ;;
kill) name=$2; n=$3; seed=$4; shift 4; d=$(fresh "$name")
      sqlite3 "$d/state/dream_team.db" 'CREATE TABLE replay_marker(step TEXT PRIMARY KEY, n INTEGER NOT NULL)'
      REF=${REF:-nA} dock "$name" "$d" 1 driver.py /manifest/${MANIFEST:-manifest.json} /run --spawn "$SPAWN" $TGT --kill "$n" --kill-seed "$seed" \
        --marker-db /run/state/dream_team.db --ref /ref ${MARKREF:+--ref-marker-db /markref/state/dream_team.db} "$@" ;;
conc) name=$2; shift 2; d=$(fresh "$name"); dock "$name" "$d" 0 conc.py /manifest/${MANIFEST:-manifest.json} /run --spawn "$SPAWN" $TGT "$@" ;;
*) echo usage; exit 2 ;;
esac
