#!/bin/sh
# One process group: league-core web (replay test mode) + the control front.  The driver SIGKILLs the whole group.
S=/AstrBot/data/plugin_data/daily_player
/lc/league-core web --replay 1 --db $S/dream_team.db --state $S --plugin-root /AstrBot/data/plugins --worker /lc/league_worker.py \
  --python python --listen 127.0.0.1:7190 --workers 2 2>>/run/league-core.log &
exec python -B -u /mytools/newpath_ctl.py --lc http://127.0.0.1:7190 --ctl-port 7191 --state $S --clock /run/clock
