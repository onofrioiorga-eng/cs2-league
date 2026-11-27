#!/usr/bin/env bash
# Stage 5 live deploy (tourney loop -> league-core).  Run on CJC as: sudo bash deploy.sh STAGE_DIR
# STAGE_DIR holds league-core, league_worker.py, main.py, maintenance.py, league_outbox.py.
set -euo pipefail
S=$1
P=/opt/qq-bot/data/plugins/astrbot_plugin_daily_player
DATA=/opt/qq-bot/data/plugin_data/daily_player
B=/opt/qq-bot/backups-claude/$(date +%Y%m%d-%H%M%S)-league-core-stage5
IMAGE=sha256:72f341f0ffcf6621ef820277642c5d63955f7beeac3683433ce09cac96379c78
# 0. preconditions: live plugin still equals the A version this patch was made against; no running tourney
echo "f6c90dcfd55493a2a81b25b90116005a  $P/main.py
d84598aea1ca9d68f8ed63975d851997  $P/maintenance.py" | md5sum -c --quiet
[ ! -e $P/league_outbox.py ]
python3 - <<PY
import sqlite3
db=sqlite3.connect('file:$DATA/dream_team.db?mode=ro',uri=True,timeout=5)
n=db.execute("SELECT count(*) FROM cs_tourneys WHERE status='running'").fetchone()[0]
assert n==0, f'{n} running tourneys'
PY
# 1. backup + new league-core files (separate dir: league-core-loop/-shadow keep theirs)
mkdir -p $B; cp -a $P/main.py $P/maintenance.py $B/; echo "$B"
install -d /opt/league-core/s5 /opt/league-core/s5/worker
install -m 755 $S/league-core /opt/league-core/s5/league-core
install -m 644 $S/league_worker.py /opt/league-core/s5/worker/league_worker.py
# 2. plugin files, AstrBot restart (league-core-loop pauses and shifts BO3 clocks)
install -m 644 -o root -g root $S/main.py $S/maintenance.py $S/league_outbox.py $P/
docker restart -t 25 qq-bot-astrbot-1
echo "plugin installed, AstrBot restarted at $(date +%T)"
# 3. start league-core-tourney at once: run_tourneys sleeps 20 s before its first check, so AstrBot finds
#    league-core-tourney-alive fresh and never ticks (no window with two tickers)
bash $S/start-tourney.sh
for i in $(seq 1 30); do [ -f $DATA/league-core-tourney-alive ] && [ $(( $(date +%s) - $(stat -c %Y $DATA/league-core-tourney-alive) )) -lt 5 ] && break; sleep 0.5; done
echo "tourney alive: $(cat $DATA/league-core-tourney-alive) now $(date +%s)"
