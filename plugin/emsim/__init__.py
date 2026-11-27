"""emsim - headless real-time 3D match simulation.

Public API: see ENGINE_CONTRACT.md.  Pure Python 3.12 + numpy; data in emsim/data/.
"""
from .match import VERSION, MAPS, new_player, new_match, play_round, summary, map_layout

__all__ = ["VERSION", "MAPS", "new_player", "new_match", "play_round", "summary", "map_layout"]
