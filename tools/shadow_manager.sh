#!/usr/bin/env bash
# Manager-view (and group-view) comparison, function level, at one clock: python -> rust -> python.
# Usage: shadow_manager.sh DATA_DIR CACHE_DB   (DATA_DIR holds dream_team.db and sg26-quotes/latest.json; opened read-only)
set -euo pipefail
DATA=$1; CACHE=$2; W=$(mktemp -d); trap 'rm -rf $W' EXIT
IMAGE=sha256:72f341f0ffcf6621ef820277642c5d63955f7beeac3683433ce09cac96379c78
P=${PLUGIN_DIR:-/opt/qq-bot/data/plugins/astrbot_plugin_daily_player}; LC=${LC_BIN:-/opt/league-core/bin/league-core}; TOOLS=${TOOLS_DIR:-/opt/league-core/tools}
curl -s -m 20 http://127.0.0.1:6190/cs-league/cards | python3 -c "import json,sys;json.dump({r['id']:r['tier'] for r in json.load(sys.stdin)['cards']},open('$W/tiers.json','w'))"
NOW=$(python3 -c "import time;print(int(time.time())+0.5)")
ref() { sudo -n docker run --rm --network none -v $P:/plugins/astrbot_plugin_daily_player:ro -v /opt/qq-bot/league-major/current:/app/standalone:ro \
  -v /opt/qq-bot/league-reads/current:/app/reads:ro -v $DATA:/league:ro -v $(dirname $CACHE):/cache:ro -v $W:/w -v $TOOLS:/tools:ro \
  --entrypoint python $IMAGE -B /tools/shadow_manager_ref.py /league/dream_team.db /cache/$(basename $CACHE) /league/sg26-quotes/latest.json /w/tiers.json $NOW > $W/$1.json; }
ref py1
sudo -n $LC dump --live $DATA/dream_team.db --cache $CACHE --quotes $DATA/sg26-quotes/latest.json --tiers $W/tiers.json $NOW > $W/rust.json
ref py2
python3 $TOOLS/stage2_compare.py $W/py1.json $W/py2.json > $W/stable.txt || true
python3 $TOOLS/stage2_compare.py $W/py1.json $W/rust.json | head -6
echo "python twice: $(head -1 $W/stable.txt)"
python3 -c "
import json;d=json.load(open('$W/py1.json'));m=[v for k,v in d.items() if k.startswith('major') and v['mine']]
print('manager views:',len(m),'with tickets:',sum(1 for v in m if v['mine']['tickets']),'tickets total:',sum(len(v['mine']['tickets']) for v in m))"
