"""Shared helpers of the mid-match restart test (runs inside a container of the AstrBot image)."""
import json, os, sys
from pathlib import Path
sys.path.insert(0, '/plugins')
from astrbot_plugin_daily_player.league import LeagueStore          # noqa: E402
from astrbot_plugin_daily_player.matches import MatchStore          # noqa: E402

PLUGIN = Path('/plugins/astrbot_plugin_daily_player')


def stores(state, workers=3):
    players = json.loads((PLUGIN / 'players.json').read_text(encoding='utf-8'))
    league = LeagueStore(Path(state), players)
    if os.environ.get('LR_OVERRIDES') == '1':
        # as AstrBot's league_web start-up: admin card overrides, then the frozen training limits
        from astrbot_plugin_daily_player import card_overrides, player_training
        card_overrides.init(league, players)
        player_training.season_start(league)
    radar = json.loads((PLUGIN / 'radar-data.json').read_text(encoding='utf-8'))
    return league, MatchStore(league, radar, round_workers=workers)


def load_json(path, default):
    try:
        return json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return default


def save_json(path, value):
    path = Path(path); tmp = path.with_suffix('.tmp')
    tmp.write_text(json.dumps(value)); os.replace(tmp, path)
