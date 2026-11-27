#!/usr/bin/env bash
# HTTP-level shadow comparison on a COPY, in an isolated docker network.  Usage: s2http_run.sh
set -euo pipefail
T=~/league-rework-test; S=$T/stage2; H=$S/http
IMAGE=sha256:72f341f0ffcf6621ef820277642c5d63955f7beeac3683433ce09cac96379c78
cleanup() { sudo -n docker rm -f lr-s2-stub lr-s2-pymajor lr-s2-pyreads lr-s2-rust >/dev/null 2>&1 || true; sudo -n docker network rm lr-s2 >/dev/null 2>&1 || true; }
cleanup; trap cleanup EXIT
rm -rf $H; mkdir -p $H/league/sg26-quotes $H/cache
cp $S/edge/league.db $H/league/dream_team.db; cp $S/edge/sg26-quotes/latest.json $H/league/sg26-quotes/; cp $S/edge/standings-v1.db $H/cache/
python3 - $H/league/dream_team.db <<'PY'
import hashlib, sqlite3, sys
db = sqlite3.connect(sys.argv[1])
for gid, in db.execute('SELECT gid FROM league_groups').fetchall():
    act = db.execute('SELECT uid FROM league_members WHERE gid=? AND active ORDER BY uid LIMIT 1', (gid,)).fetchone()
    ina = db.execute('SELECT uid FROM league_members WHERE gid=? AND NOT active ORDER BY uid LIMIT 1', (gid,)).fetchone()
    for kind, row in (('active', act), ('inactive', ina)):
        if row:
            tok = f'lr-test-{kind}-{gid}'
            # tag the hash so the client can find the test sessions; the services look sessions up by sha256(token)
            db.execute('INSERT INTO cs_sessions(token_hash,gid,uid,expires) VALUES(?,?,?,NULL)', (hashlib.sha256(tok.encode()).hexdigest(), gid, row[0]))
            db.execute('INSERT INTO cs_sessions(token_hash,gid,uid,expires) VALUES(?,?,?,0)', ('lrtest-' + kind + gid, gid, row[0]))
db.commit()
PY
chmod -R a+rwX $H
sudo -n docker network create --internal lr-s2 >/dev/null
sudo -n docker run -d --name lr-s2-stub --network lr-s2 --network-alias astrbot -v $T/tools:/tools:ro -v $S/edge:/fx:ro --entrypoint python $IMAGE -B /tools/s2http_stub_cards.py /fx/tiers.json >/dev/null
sudo -n docker run -d --name lr-s2-pymajor --network lr-s2 --network-alias py-major -v $T/plugin:/plugins:ro -v $S/app:/app:ro -v $T/tools:/tools:ro -v $H/league:/league --workdir /app --entrypoint python $IMAGE -B /tools/s2http_major.py >/dev/null
sudo -n docker run -d --name lr-s2-pyreads --network lr-s2 --network-alias py-reads -v $S/app:/app:ro -v $H/league:/league:ro -v $H/cache:/cache --workdir /app --entrypoint python $IMAGE -B -m reads.service >/dev/null
sudo -n docker run -d --name lr-s2-rust --network lr-s2 --network-alias rust --read-only --user 65534:65534 --memory 128m --cpus 1 \
  -v $S/bin/league-core:/league-core:ro -v $S/app/standalone:/assets-major:ro -v $S/app/reads:/assets-reads:ro -v $H/league:/league:ro -v $H/cache:/cache:ro \
  alpine:3.20 /league-core serve --live /league/dream_team.db --cache /cache/standings-v1.db --quotes /league/sg26-quotes/latest.json \
  --listen 0.0.0.0:6295 --cards http://astrbot:6190/cs-league/cards --major-assets /assets-major --reads-assets /assets-reads >/dev/null
sleep 12   # python reads: catalog fetch + indexing of pending stats into the cache copy
sudo -n docker run --rm --network lr-s2 -v $T/tools:/tools:ro -v $H/league:/league:ro --entrypoint python $IMAGE -B /tools/s2http_compare.py /league/dream_team.db
echo "--- rust log"; sudo -n docker logs lr-s2-rust 2>&1 | tail -5
echo "--- rust memory"; sudo -n docker stats --no-stream --format '{{.Name}} {{.MemUsage}} {{.CPUPerc}}' lr-s2-rust lr-s2-pymajor lr-s2-pyreads
