#!/usr/bin/env bash
# Patched plugin (stage9) under task A's old-path service: `off` = switches off, no league-core; `on` = league-core
# behind AstrBot's forwarding (unix socket, switch files on).   lrP.sh off|on NAME
set -euo pipefail
A=$HOME/league-rework-test/parA; P=$HOME/league-rework-test/plugin-patched
IMAGE=sha256:72f341f0ffcf6621ef820277642c5d63955f7beeac3683433ce09cac96379c78
LC=$HOME/league-rework-test/stage12/lc; PP=/AstrBot/data/plugins/astrbot_plugin_daily_player
mode=$1; name=$2; d=$A/runs/$name; sudo -n rm -rf "$d"; mkdir -p "$d/state" "$d/data"; cp "$A/runs/scenario/dream_team.db" "$d/state/"; cp "$A/tools/cmd_config.json" "$d/data/"
if [ $mode = on ]; then SPAWN='sh /mytools/onpath_service.sh'; else SPAWN='python -B -u /tools/oldpath_service.py --web-port 7190 --ctl-port 7191'; fi
sudo -n docker run --rm --name "lrP-$name" --network none --cpus 2 --memory 8g --pids-limit 4096 \
  -e PYTHONHASHSEED=0 -e REPLAY_DET=1 -e REPLAY_CLOCK=/run/clock -e REPLAY_SEED=lrA -e REPLAY_MARKER=0 -e REPLAY_DET_ROOTS=/AstrBot/data/plugins -e TZ=Asia/Shanghai \
  -v "$d/data:/AstrBot/data" -v "$P/astrbot_plugin_daily_player:$PP:ro" -v "$d/state:/AstrBot/data/plugin_data/daily_player" \
  -v "$A/tools:/tools:ro" -v "$A/tools/det/sitecustomize.py:/usr/local/lib/python3.12/site-packages/sitecustomize.py:ro" \
  -v "$LC:/lc:ro" -v "$HOME/league-rework-test/tools/parA:/mytools:ro" -v "$A/manifest:/manifest:ro" -v "$d:/run" -v "$A/runs/scenario:/scenario:ro" \
  --workdir /tools --entrypoint python $IMAGE -B -u driver.py /manifest/manifest.json /run --spawn "$SPAWN" \
  --web http://127.0.0.1:7190 --ctl http://127.0.0.1:7191 --clock /run/clock
