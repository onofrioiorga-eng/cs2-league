"""Shared pieces of the tournament reconciliation (runs inside the AstrBot image, plugin at /plugins)."""
import json, os, sys
from pathlib import Path
os.environ.setdefault('LR_OVERRIDES', '1')
from restart_common import stores, load_json, save_json          # noqa: F401
from astrbot_plugin_daily_player.tournaments import TourneyStore
from astrbot_plugin_daily_player.betting import BetStore


def tourney_stores(state):
    """As main.py wires them."""
    league, ms = stores(state)
    ts = TourneyStore(league, ms)
    league.tourneys = ts
    bets = BetStore(league, ts)
    ts.betting = bets
    return league, ms, ts, bets
