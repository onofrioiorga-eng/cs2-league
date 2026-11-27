#!/usr/bin/env bash
# Start league-core-tourney (after deploy.sh and the AstrBot checks).  sudo bash start-tourney.sh
set -euo pipefail
IMAGE=sha256:72f341f0ffcf6621ef820277642c5d63955f7beeac3683433ce09cac96379c78
DATA=/opt/qq-bot/data/plugin_data/daily_player
docker run -d --name league-core-tourney --init --restart unless-stopped --read-only --tmpfs /tmp --network none \
  --cpus 16 --memory 8g --pids-limit 8192 -e TZ=Asia/Shanghai --workdir /AstrBot \
  -v /opt/league-core/s5/league-core:/lc/league-core:ro -v /opt/league-core/s5/worker:/lc/worker:ro \
  -v /opt/qq-bot/data/plugins/astrbot_plugin_daily_player:/plugins/astrbot_plugin_daily_player:ro \
  -v $DATA:$DATA --entrypoint /lc/league-core $IMAGE \
  tourney-loop --db $DATA/dream_team.db --state $DATA --plugin-root /plugins --worker /lc/worker/league_worker.py \
  --python python --timeout 120 --astrbot-grace 3
