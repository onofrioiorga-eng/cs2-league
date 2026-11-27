"""GET /cs-league/card/{pid} for every card from the plugin's own 6190 on a copy.  Usage: t11_card.py STATE > cards.json"""
import asyncio, json, os, sys
os.environ.setdefault('LR_OVERRIDES', '1')
from restart_common import stores, PLUGIN
from astrbot_plugin_daily_player.league_web import start_web
import aiohttp

async def main(state):
    league, ms = stores(state)
    players = json.loads((PLUGIN / 'players.json').read_text(encoding='utf-8'))
    radar = json.loads((PLUGIN / 'radar-data.json').read_text(encoding='utf-8'))
    runner = await start_web(league, players, radar, PLUGIN, ms, port=6190, photo_state=state, host='127.0.0.1')
    out = {}
    async with aiohttp.ClientSession() as s:
        for p in players:
            async with s.get('http://127.0.0.1:6190/cs-league/card/' + p['id']) as r:
                out[p['id']] = await r.json() if r.status == 200 else {'status': r.status}
    await runner.cleanup()
    print(json.dumps(out, ensure_ascii=False))

asyncio.run(main(sys.argv[1]))
