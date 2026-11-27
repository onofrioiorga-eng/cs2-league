"""GET /cs-league/cards from the plugin's own 6190 (start_web) on a copy.  Usage: t11_cards.py STATE > cards.json"""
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
    async with aiohttp.ClientSession() as s:
        async with s.get('http://127.0.0.1:6190/cs-league/cards') as r:
            body = await r.read()
    await runner.cleanup()
    sys.stdout.write(body.decode())

asyncio.run(main(sys.argv[1]))
