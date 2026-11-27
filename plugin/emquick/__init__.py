"""emquick - quick-match ("fast simulation") engine.

    from emquick import new_player, new_team_state, play_series, win_chance
"""
from .data import DEFAULT_POOL, MAPS, map_id
from .players import (DEFAULT_CAREER_SEED, card_player, card_team, new_player, world_team)
from .series import new_team_state, play_series, win_chance

VERSION = "q1.0.0"

__all__ = ["VERSION", "MAPS", "DEFAULT_POOL", "new_player", "new_team_state", "play_series", "win_chance",
           "card_player", "card_team", "world_team", "map_id", "DEFAULT_CAREER_SEED"]
