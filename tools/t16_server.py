"""The plugin's own 6190 as main.py starts it (LeagueStore, MatchStore, TourneyStore + BetStore, start_web).
Usage: t16_server.py PLUGIN_ROOT STATE PORT"""
import asyncio, json, sys
from pathlib import Path
root, state, port = sys.argv[1], Path(sys.argv[2]), int(sys.argv[3])
sys.path.insert(0, root)
from astrbot_plugin_daily_player.league import LeagueStore
from astrbot_plugin_daily_player.matches import MatchStore
from astrbot_plugin_daily_player.tournaments import TourneyStore
from astrbot_plugin_daily_player.betting import BetStore
from astrbot_plugin_daily_player import league_web
PLUGIN = Path(root) / 'astrbot_plugin_daily_player'

async def main():
    players = json.loads((PLUGIN / 'players.json').read_text(encoding='utf-8'))
    radar = json.loads((PLUGIN / 'radar-data.json').read_text(encoding='utf-8'))
    league = LeagueStore(state, players)
    ms = MatchStore(league, radar, round_workers=1)
    ts = TourneyStore(league, ms); league.tourneys = ts
    bets = BetStore(league, ts); ts.betting = bets
    await league_web.start_web(league, players, radar, PLUGIN, ms, port=port, photo_state=state, host='127.0.0.1')
    print('ready', flush=True)
    await asyncio.Event().wait()

asyncio.run(main())
