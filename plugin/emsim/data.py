"""Static data loading (items, tactics, maps).  Everything is cached per process."""
import json
from pathlib import Path

DATA = Path(__file__).parent / "data"
MAPS = ("dust", "mirage", "inferno", "nuke", "ancient", "anubis", "overpass", "cache", "train")

_items = None
_tactics = None
_tac_by_id = None
_maps = {}

# SimItemsData item types (string in items.json)
PISTOL, RIFLE, SCOPED, GRENADE, ARMOR, KNIFE, SPECIAL = "Pistol", "Rifle", "Scoped", "Grenade", "Armor", "Knife", "Special"


def items():
    global _items
    if _items is None:
        _items = json.loads((DATA / "items.json").read_text(encoding="utf-8"))
    return _items


def item(iid):
    return items().get(iid)


def cost(iid):
    """GetItemCostById; unknown / "" -> 0 [推测]."""
    if not iid:
        return 0
    it = items().get(iid)
    return it["cost"] if it else 0


def itype(iid):
    it = items().get(iid)
    return it["type"] if it else None


def tactics():
    global _tactics, _tac_by_id
    if _tactics is None:
        _tactics = json.loads((DATA / "tactics.json").read_text(encoding="utf-8"))
        _tac_by_id = {}
        for t in _tactics:
            _tac_by_id.setdefault(t["id"], t)
    return _tactics


def tactic_by_id(tid):
    tactics()
    if tid is None:
        return None
    return _tac_by_id.get(tid)


def get_tactics(map_name, side, buy_type, only_default=True):
    """StrategyManager.GetTactics: map, side (0 T / 1 CT), buyType in buyTypes, not custom."""
    return [t for t in tactics() if t["map"] == map_name and t["teamSide"] == side and buy_type in t["buyTypes"]
            and (not only_default or not t.get("isCustom"))]


def map_json(name):
    m = _maps.get(name)
    if m is None:
        m = json.loads((DATA / "maps" / f"{name}.json").read_text(encoding="utf-8"))
        _maps[name] = m
    return m
