"""Player cards: role mapping, the mod's RoleStars, the mod's hidden five (DrawFive), original CalculatePower.

Attribute index (AttributeType): 0 Skill 1 Awp 2 Rifle 3 Pistol 4 Grenades 5 Creativity 6 Clutch 7 Tactic 8 Leader
9 Teamwork 10 Morale 11 Conflict 12 Productivity 13 StressResistance 14 Loyalty 15 Reaction 16 Eyesight
17 Immunity 18 Strength 19 Endurance.
"""
import datetime as _dt

from . import data as _data
from ._det import SplitNormal

ATTR_NAMES = _data.ATTR_NAMES
DEFAULT_CAREER_SEED = "emquick"      # CareerSeed.Seed() replacement (mod: 16 hex chars per career)

# Growth.W (Growth.cs:162-196): role 0 IGL, 1 AWPer, 2 Support, 3 Lurker, 4 Rifler, 5 Entry
_W = (
    (0, 0, 0, 0, 10, 15, 0, 30, 30, 15, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0),
    (0, 35, 10, 5, 0, 0, 10, 0, 0, 5, 0, 0, 0, 0, 0, 15, 15, 0, 2, 3),
    (0, 0, 20, 0, 25, 5, 5, 0, 0, 20, 0, 0, 0, 0, 0, 10, 10, 0, 2, 3),
    (0, 0, 25, 5, 0, 15, 20, 0, 0, 5, 0, 0, 0, 0, 0, 10, 15, 0, 2, 3),
    (0, 0, 30, 5, 5, 10, 10, 0, 0, 10, 0, 0, 0, 0, 0, 15, 10, 0, 2, 3),
    (0, 0, 30, 5, 0, 15, 5, 0, 0, 5, 0, 0, 0, 0, 0, 20, 15, 0, 2, 3),
)
_WIDX = tuple(tuple((ATTR_NAMES[i], w) for i, w in enumerate(row) if w > 0) for row in _W)
_WSUM = tuple(float(sum(row)) for row in _W)

# HiddenTraits.DrawFive (HiddenTraits.cs:232-262)
FIVE = ("Morale", "Conflict", "Productivity", "StressResistance", "Loyalty")
_FIT = ((8.6, 0.336), (6.21, 0.514), (2.57, 0.728), (10.94, 0.0), (11.04, 0.0))

# original status multipliers (quick_orig §D.1)
MENTAL_MULT = {"crushed": 0.6, "burnout": 0.7, "irritated": 0.8, "depressed": 0.75, "nervous": 0.9,
               "focused": 1.0, "calm": 1.0, "happy": 1.03, "motivated": 1.06, "charged": 1.1}
MENTAL_ENUM = ("crushed", "burnout", "irritated", "depressed", "nervous", "focused", "calm", "happy", "motivated",
               "charged")
PHYSICAL_MULT = {"injured": 0.1, "sick": 0.25, "vacation": 0.6, "onevent": 0.8, "active": 1.0}
PHYSICAL_ENUM = ("injured", "sick", "vacation", "onevent", "active")
# MatchOdds.Status (MatchOdds.cs:994-1014): the mod's own physical-status factor (OnEvent -> 1.0)
MOD_STATUS = {"vacation": 0.6, "sick": 0.25, "injured": 0.1}


def _status_key(v, enum):
    if v is None or v == "":
        return ""
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        iv = int(v)
        return enum[iv] if 0 <= iv < len(enum) else ""
    return str(v).strip().lower().replace(" ", "")


def norm_birth(b):
    """-> 'dd.MM.yyyy' (KeyOf / DbIndex format) or ''."""
    if not b:
        return ""
    b = str(b).strip()
    for fmt in ("%d.%m.%Y", "%Y-%m-%d", "%Y/%m/%d"):
        try:
            return _dt.datetime.strptime(b, fmt).strftime("%d.%m.%Y")
        except ValueError:
            pass
    return ""


def _roles(role, secondary, is_igl, is_entry):
    r = (role or "rifler").strip().lower()
    s = (secondary or "").strip().lower()
    main_awp = r in ("sniper", "awper", "awp")
    igl = bool(is_igl) or r == "igl"
    flags = 0
    entry = r == "entry"
    for x in (r, s):
        if x == "support":
            flags |= 1
        elif x == "lurker":
            flags |= 2
        elif x == "entry":
            entry = True
    if s in ("sniper", "awper", "awp"):
        flags |= 8
    if is_entry is not None:
        entry = bool(is_entry)
    return main_awp, flags, igl, entry


# ---------------------------------------------------------------- RoleStars (RoleStars.cs, Growth.cs:1374-1408)
def of_role(attrs, r):
    s = 0.0
    for name, w in _WIDX[r]:
        s += w * attrs[name]
    return s / _WSUM[r]


def play_role(p):
    if p["main_awp"]:
        return 1
    f = p["sec_flags"]
    if f & 1:
        return 2
    if f & 2:
        return 3
    return 5 if p["is_entry"] else 4


def role_of(p):
    return 0 if p["is_igl"] else play_role(p)


def at_play(p, attrs):
    return of_role(attrs, play_role(p))


def as_igl(p, attrs):
    g = at_play(p, attrs) - 11.2
    return min(20.0, max(0.0, of_role(attrs, 0) + (0.5 * g if g < 0 else 0.25 * g)))


def stars_of(p, attrs):
    """RoleStars.Of (0-20 scale; displayed stars = /4).  Players in a match always have a team, so the
    free-agent NaturalCaller branch never applies here."""
    r = role_of(p)
    if r == 0:
        return max(as_igl(p, attrs), of_role(attrs, play_role(p)))
    return of_role(attrs, r)


def key_of(p):
    """HiddenTraits.KeyOf = Nick + '|' + BirthDate(dd.MM.yyyy)."""
    return (p.get("db_nick") or p["nick"]) + "|" + (p.get("birth") or "")


def draw_five(p, attrs, seed):
    """HiddenTraits.DrawFive: the mod redraws the hidden five once per career and writes them into the save."""
    v = p.get("db5")
    s = max(at_play(p, attrs), as_igl(p, attrs))
    sn = SplitNormal(seed + "|five|" + key_of(p))
    out = {}
    for i, name in enumerate(FIVE):
        z = sn.normal()
        if v is not None:
            a, b = _FIT[i]
            val = 11.0 + 0.6 * (v[i] - (a + b * s)) + 3.3 * z
        else:
            val = 11.0 + 3.5 * z
        out[name] = float(round(max(1.0, min(20.0, val))))   # Math.Round(float): banker's, as Python round
    return out


# ---------------------------------------------------------------- original power (quick_orig §D.1-D.3)
def boost(x, mult):
    return x if mult == 1.0 else min(20.0, max(0.0, x * mult))


def effective(p, attrs):
    """GetEffectiveAttribute (no shop bonus: AI teams): clamp(v * mental * physical, 0, 20)."""
    m = p.get("perf", 1.0)
    if m == 1.0:
        return attrs
    return {k: min(20.0, max(0.0, v * m)) for k, v in attrs.items()}


def calculate_power(eff, mult=1.0):
    E = (lambda a: eff[a]) if mult == 1.0 else (lambda a: boost(eff[a], mult))
    core = 1.8 * E("Skill") + 1.25 * E("Reaction") + 1.1 * E("Tactic") + 1.05 * E("Clutch") + 1.1 * E("Teamwork")
    gun = (0.9 + 0.01 * E("Eyesight")) * (0.95 * E("Awp") + 1.0 * E("Rifle") + 0.9 * E("Pistol"))
    return core + gun + 1.0 * E("Grenades") + 1.05 * E("Creativity")


def team_power(effs, mult=1.0):
    pw = [calculate_power(e, mult) for e in effs]
    n = len(pw)
    if n == 0:
        return 0.0
    top = sorted(pw, reverse=True)
    k = min(3, n)
    top_avg = top[0] if k == 1 else (top[0] + top[1]) * 0.5 if k == 2 else (top[0] + top[1] + top[2]) / 3.0
    return 0.65 * sum(pw) / n + 0.25 * top_avg + 0.10 * min(pw)


def mod_raw_power(attrs):
    """MatchOdds.RawPower (only used as the Condition denominator; ailments are neutral here)."""
    V = attrs
    return (1.8 * V["Skill"] + 1.25 * V["Reaction"] + 1.1 * V["Tactic"] + 1.1 * V["Teamwork"] + 1.05 * V["Clutch"]
            + 1.05 * V["Creativity"] + V["Grenades"] + (0.9 + 0.01 * V["Eyesight"]) * (
                V["Rifle"] + 0.95 * V["Awp"] + 0.9 * V["Pistol"]))


# ---------------------------------------------------------------- public constructor
def new_player(pid, nick, attributes, role="rifler", secondary_role="", is_igl=False, **mod_fields):
    """Build a JSON-serializable player card.

    attributes: the 20 original attribute names, floats 0..20 (missing -> 10).
    role: "sniper"/"awper" | "rifler" | "lurker" | "support" | "entry" | "igl";
    secondary_role: "" | "support" | "lurker" | "entry" | "sniper" (sniper = SecondaryRole Sniper, e.g. an AWPing IGL).
    mod_fields (all optional):
      birth        'dd.MM.yyyy' or 'YYYY-MM-DD'  (KeyOf / DbIndex / age)
      db_nick      nick used for the mod's DbIndex & KeyOf (default: nick)
      country      for language chemistry / cohesion
      db5          [morale, conflict, productivity, sr, loyalty, pr] anchors (default: looked up in db_players)
      pr           public rating override (Quality sigma)
      is_entry     RolePrefs.IsEntry override
      hidden_five  dict overriding the drawn hidden five (mod mode)
      redraw_five  False -> keep the card's own hidden five in mod mode
      form         original Form 0..100 start value (default 60)
      mental_status / physical_status   original status names or enum ints
      career_seed  seed for the mod's per-career deterministic draws
      join_date    date the player joined the current team (chemistry)
    """
    attrs = {k: float(attributes.get(k, 10.0) if attributes.get(k, None) is not None else 10.0)
             for k in ATTR_NAMES}
    main_awp, flags, igl, entry = _roles(role, secondary_role, is_igl, mod_fields.get("is_entry"))
    birth = norm_birth(mod_fields.get("birth"))
    db_nick = mod_fields.get("db_nick") or str(nick)
    ment = _status_key(mod_fields.get("mental_status"), MENTAL_ENUM)
    phys = _status_key(mod_fields.get("physical_status"), PHYSICAL_ENUM)
    p = {"id": str(pid), "nick": str(nick), "attributes": attrs,
         "role": "sniper" if main_awp else "rifler", "secondary": (secondary_role or "").strip().lower(),
         "is_igl": igl, "is_entry": entry, "main_awp": main_awp, "sec_flags": flags,
         "birth": birth, "db_nick": db_nick, "country": mod_fields.get("country") or "",
         "perf": MENTAL_MULT.get(ment, 1.0) * PHYSICAL_MULT.get(phys, 1.0),
         "mod_status": MOD_STATUS.get(phys, 1.0),
         "form0": int(mod_fields.get("form", 60)),
         "join_date": mod_fields.get("join_date")}
    db5 = mod_fields.get("db5")
    if db5 is None:
        db5 = _data.db_five(db_nick, birth)
    p["db5"] = list(db5) if db5 is not None else None
    pr = mod_fields.get("pr")
    if pr in (None, ""):
        pr = p["db5"][5] if p["db5"] is not None and len(p["db5"]) > 5 else 0.0
    p["pr"] = float(pr)
    seed = mod_fields.get("career_seed") or DEFAULT_CAREER_SEED
    p["career_seed"] = seed
    if mod_fields.get("hidden_five"):
        h5 = {k: float(mod_fields["hidden_five"].get(k, attrs[k])) for k in FIVE}
    elif mod_fields.get("redraw_five", True):
        h5 = draw_five(p, attrs, seed)
    else:
        h5 = {k: attrs[k] for k in FIVE}
    p["hidden5"] = h5
    ma = dict(attrs)
    ma.update(h5)
    p["stars"] = round(stars_of(p, ma) / 4.0, 4)
    if birth:
        d = _dt.datetime.strptime(birth, "%d.%m.%Y").date()
        p["birth_iso"] = d.isoformat()
    return p


def mod_attrs(p):
    """Attributes as the mod's save holds them: the card's values with the hidden five redrawn."""
    a = dict(p["attributes"])
    a.update(p["hidden5"])
    return a


def age_on(p, day):
    b = p.get("birth_iso")
    if not b:
        return 24
    bd = _dt.date.fromisoformat(b)
    a = day.year - bd.year - ((day.month, day.day) < (bd.month, bd.day))
    return a


# ---------------------------------------------------------------- convenience: packaged card pools
def card_player(card, source="mod", career_seed=None):
    """new_player() from a packaged card.  source "orig" = manager-ratings.json attributes (set a),
    "mod" = iamgri emdb attributes (set b).  Roles always come from the mod mapping (card_mapping.csv)."""
    a = card["attrs_orig"] if source == "orig" and card.get("attrs_orig") else card["attrs_mod"]
    sec = card["secondary"]
    return new_player(card["id"], card["name"], a, role=card["role"], secondary_role=sec, is_igl=card["is_igl"],
                      birth=card["birth"], db_nick=card["nick"], country=card["country"],
                      career_seed=career_seed)


def card_team(team_name, source="mod", career_seed=None):
    ps = [card_player(c, source, career_seed) for c in _data.cards() if c["team"] == team_name]
    return {"id": team_name, "name": team_name, "players": ps}


def ai_lineup_roles(t):
    """Mod AI lineups always name an IGL and an AWPer (Lineups.cs: PickCaller / "has no AWPer - X takes the AWP").
    Simplified [推测]: keep the first IGL; without one, PickCaller (Calling=(Tactic+Leader)/2, +0.25 stars, the two
    best fraggers spared when someone else calls within 3); without a main AWPer, the best AsAwper non-IGL."""
    ps = t["players"]
    raw = [dict(p) for p in ps]

    def card(x):
        main_awp, flags, igl, entry = _roles(x["role"], x["secondary"], x["is_igl"], None)
        return {"main_awp": main_awp, "sec_flags": flags, "is_igl": igl, "is_entry": entry}
    first = next((i for i, x in enumerate(raw) if x["is_igl"]), None)
    for i, x in enumerate(raw):
        x["is_igl"] = i == first
    if first is None:
        cs = [card(x) for x in raw]
        calling = [(x["attrs"]["Tactic"] + x["attrs"]["Leader"]) / 2.0 for x in raw]
        frag = [max(of_role(x["attrs"], 4), of_role(x["attrs"], 1)) for x in raw]
        stars = [stars_of(c, x["attrs"]) for c, x in zip(cs, raw)]
        cand = [i for i in range(len(raw)) if calling[i] < 14.0]
        top = sorted(cand, key=lambda i: -frag[i])[:2]
        star_call = max((calling[i] for i in top), default=0.0)
        spare = bool(top) and any(i not in top and calling[i] >= star_call - 3.0 for i in range(len(raw)))
        best, bv = None, -1.0
        for i in range(len(raw)):
            v = calling[i] + 0.25 * stars[i]
            if (not spare or i not in top) and v > bv:
                best, bv = i, v
        raw[best]["is_igl"] = True
    if not any(x["role"] == "sniper" for x in raw):
        cand = [i for i, x in enumerate(raw) if not x["is_igl"]]
        i = max(cand, key=lambda i: of_role(raw[i]["attrs"], 1))
        raw[i]["role"] = "sniper"
        if raw[i]["secondary"] == "sniper":
            raw[i]["secondary"] = ""
    return raw


def world_team(t, career_seed=None):
    """A team of the packaged mod world (emquick/data/world.json) with the mod's AI lineup roles."""
    ps = [new_player(f"{t['id']}:{p['nick']}", p["nick"], p["attrs"], role=p["role"], secondary_role=p["secondary"],
                     is_igl=p["is_igl"], birth=p["birth"], country=p["country"], career_seed=career_seed)
          for p in ai_lineup_roles(t)]
    return {"id": t["id"], "name": t["name"], "players": ps, "first_pick_map": t.get("fp_map") or None,
            "rank": t.get("rank")}
