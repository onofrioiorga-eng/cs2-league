"""Packaged data: cards, mod world, language tables, DbIndex (db_players), league power."""
import json
from pathlib import Path

DATA = Path(__file__).parent / "data"
_cache = {}

ATTR_NAMES = ("Skill", "Awp", "Rifle", "Pistol", "Grenades", "Creativity", "Clutch", "Tactic", "Leader", "Teamwork",
              "Morale", "Conflict", "Productivity", "StressResistance", "Loyalty", "Reaction", "Eyesight", "Immunity",
              "Strength", "Endurance")
# vanilla MapType enum (dump.cs:83026) - used by the mod's map Hidden() keys
MAP_ENUM = {"dust": 0, "inferno": 1, "mirage": 2, "nuke": 3, "overpass": 4, "ancient": 5, "train": 6, "anubis": 7,
            "cache": 8}
MAPS = ("dust", "mirage", "inferno", "nuke", "ancient", "anubis", "overpass", "cache", "train")
# GlobalValues.MapPool is runtime data [未知]; the 7-map active pool used by the plugin.
DEFAULT_POOL = ("dust", "mirage", "inferno", "nuke", "ancient", "anubis", "overpass")


def map_id(name):
    n = str(name).strip().lower()
    n = {"dust2": "dust", "de_dust2": "dust"}.get(n, n)
    if n.startswith("de_"):
        n = n[3:]
    if n not in MAP_ENUM:
        raise ValueError(f"unknown map {name!r}")
    return n


def _json(name):
    if name not in _cache:
        with open(DATA / name, encoding="utf-8") as f:
            _cache[name] = json.load(f)
    return _cache[name]


def cards():
    return _json("cards.json")


def world():
    return _json("world.json")["teams"]


def league():
    return _json("league.json")


def lang():
    return _json("lang.json")


# ---------------------------------------------------------------- DbIndex (DbIndex.cs:30-142)
def _db():
    if "db" not in _cache:
        five, with_birth, no_birth, nick_count = {}, set(), {}, {}
        with open(DATA / "db_players.tsv", encoding="utf-8-sig") as f:
            for line in f:
                line = line.rstrip("\r\n")
                if line.find(";") <= 0 or line.startswith("nick;"):
                    continue
                a = line.split(";")
                nick = a[0]
                birth = a[1].strip() if len(a) > 1 else ""
                if len(a) >= 7:
                    try:
                        v = [float(a[2 + i]) for i in range(5)]
                        pr = 0.0
                        if len(a) >= 8:
                            try:
                                pr = float(a[7])
                            except ValueError:
                                pr = 0.0
                        five[nick + "|" + birth] = v + [pr]
                    except ValueError:
                        pass
                nick_count[nick] = nick_count.get(nick, 0) + 1
                if not birth:
                    no_birth[nick] = no_birth.get(nick, 0) + 1
                else:
                    with_birth.add(nick + "|" + birth)
        _cache["db"] = (five, with_birth, no_birth, nick_count)
    return _cache["db"]


def db_five(nick, birth):
    """DbIndex.Five: [morale, conflict, productivity, sr, loyalty, pr] or None."""
    five, with_birth, no_birth, nick_count = _db()
    if not nick or nick not in nick_count:
        return None
    has = bool(birth) and (nick + "|" + birth) in with_birth
    if not has and not (no_birth.get(nick) == 1 and nick_count[nick] == 1):
        return None
    if birth and (nick + "|" + birth) in five:
        return five[nick + "|" + birth]
    return five.get(nick + "|")


# ---------------------------------------------------------------- LanguageCohesion (quick_orig §D.5)
def _region(country):
    if not country:
        return "Other"
    return lang()["region"].get(country.strip(), "Other")


def pair_affinity(a, b):
    L = lang()
    a = a or ""
    b = b or ""
    if a.lower() == b.lower():
        return 1.0
    cb = L["cross"]
    if a in cb and b in cb and cb[a] == cb[b]:
        return 1.0
    ra, rb = _region(a), _region(b)
    eng = L["english"]
    if ra != rb:
        e = min(eng.get(ra, 0.2), eng.get(rb, 0.2))
        return max(L["matrix"].get(ra + "|" + rb, 0.0), e)
    fam = L["family"]
    if a in fam and b in fam:
        e = eng.get(ra, 0.2)
        if fam[a] != fam[b]:
            return e
        return max(L["family_aff"].get(fam[a], 1.0), e)
    if ra == "Other":
        return eng.get("Other", 0.2)
    return 1.0
