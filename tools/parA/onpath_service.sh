#!/bin/sh
# Production shape: AstrBot's plugin (patched: league_proxy + @forwarded) serves 6190 and QQ as task A's old-path
# service does, and forwards to league-core over the unix socket in the state directory (switch files on).
S=/AstrBot/data/plugin_data/daily_player
touch $S/league-core-web-writes $S/league-core-qq-enable
/lc/league-core web --db $S/dream_team.db --state $S --plugin-root /AstrBot/data/plugins --worker /lc/league_worker.py \
  --python python --listen unix:$S/league-core-web.sock --workers 2 2>>/run/league-core.log &
for i in $(seq 1 50); do [ -S $S/league-core-web.sock ] && [ -f $S/league-core-web-alive ] && break; sleep 0.1; done
exec python -B -u /tools/oldpath_service.py --web-port 7190 --ctl-port 7191
