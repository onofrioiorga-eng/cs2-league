"""Vanilla MatchOddsCalculator.BuildPlan / Resolve / FormEngine (spec/quick_orig.md §C, §D)."""
import datetime as _dt

from . import data as _data
from .players import calculate_power, effective, team_power

POWER_COEF = 77.0
MAX_ADJ = 35.0
MAP_CAP = {1: 0.97, 3: 0.8963, 5: 0.8433}
TIER_IMP = {"T1": 0.8, "T2": 0.5, "MAJOR": 1.0}                     # T3/T4 absent -> 0
STAGE_IMP = {"GROUP": 0.2, "QUALIFICATION": 0.35, "QUARTER": 0.55, "QUARTER_FINAL": 0.55, "SEMI": 0.75,
             "SEMI_FINAL": 0.75, "FINAL": 1.0}                         # UB_*/LB_* absent -> 0


def clamp(x, lo, hi):
    return lo if x < lo else hi if x > hi else x


def map_chance(d, bo):
    p = 1.0 / (1.0 + 10.0 ** (-d / POWER_COEF))
    cap = MAP_CAP.get(bo, 0.97)
    return clamp(p, 1.0 - cap, cap)


def cohesion(players, tstate, today):
    """LanguageCohesion.Calculate(players): tenure 0 when JoinDate is MinValue (veterans in a fresh state)."""
    n = len(players)
    if n == 0:
        return 0.0
    if n == 1:
        return 1.0

    def join(p):
        j = tstate["players"].get(p["id"], {}).get("join") or p.get("join_date")
        return _dt.date.fromisoformat(str(j)[:10]) if j else None
    js = [join(p) for p in players]
    s = 0.0
    for i in range(n):
        for j in range(i + 1, n):
            aff = _data.pair_affinity(players[i]["country"], players[j]["country"])
            if js[i] is None or js[j] is None:
                ten = 0.0
            else:
                ten = clamp(min((today - js[i]).days, (today - js[j]).days) / 182.0, 0.0, 1.0)
            s += aff + (1.0 - aff) * ten
    return s / (n * (n - 1) // 2)


def form_value(p, tstate):
    return tstate["players"].get(p["id"], {}).get("form_orig", p.get("form0", 60))


def form_points(players, tstate):
    if not players:
        return 0.0
    return (sum(form_value(p, tstate) for p in players) / len(players) - 60.0) * 0.3


def series_points(tstate):
    r = tstate.get("recent") or []
    if not r:
        return 0.0
    n = min(len(r), 6)
    wins = sum(1 for x in r[-n:] if x)
    return (n / 6.0) * ((wins / n - 0.5) * 2.0) * 6.0


def prestige_points(t1, t2, tier, stage):
    """Prestige needs TransferBudget / trophies / Rating3 (unknown to the plugin) -> optional team["prestige"]
    (CalculateForMatchOdds value, 0..100); absent -> 0 points [neutral]."""
    tier = str(tier or "").upper()
    stage = str(stage or "").upper().replace("-", "_").replace(" ", "_")
    imp = TIER_IMP.get(tier, 0.0) * STAGE_IMP.get(stage, 0.0)
    if imp <= 0:
        return 0.0
    return (float(t1.get("prestige", 0.0)) - float(t2.get("prestige", 0.0))) / 100.0 * imp * 8.0


def derived_map_strength(tpower, league_avg):
    return 62.0 + clamp((tpower - league_avg) / 45.0 * 10.0, -10.0, 10.0)


def build_plan(teams, states, maps, bo, today, tier, stage, homes=(1.0, 1.0)):
    t1, t2 = teams
    p1, p2 = t1["players"], t2["players"]
    coh = [(cohesion(t["players"], s, today) - 0.8) * 12.5 for t, s in zip(teams, states)]
    frm = [form_points(t["players"], s) for t, s in zip(teams, states)]
    ser = [series_points(s) for s in states]
    pres = prestige_points(t1, t2, tier, stage)
    base = pres + ((frm[0] - frm[1]) + (coh[0] - coh[1]) + (ser[0] - ser[1]))
    e1 = [effective(p, p["attributes"]) for p in p1]
    e2 = [effective(p, p["attributes"]) for p in p2]
    pow1, pow2 = team_power(e1, homes[0]), team_power(e2, homes[1])
    diff = pow1 - pow2
    # AI teams: flat map strength (TryGetFlatMapStrength) from the league average power [league average of
    # the original default.emdb world; the real one is the save's - 推测]
    lavg = _data.league()["orig"]
    s1 = derived_map_strength(team_power(e1), lavg)
    s2 = derived_map_strength(team_power(e2), lavg)
    mastery = clamp((s1 - s2) * 0.25, -7.5, 7.5)
    chances, adjs = [], []
    for m in maps:
        fav = (6.0 if t1.get("first_pick_map") == m else 0.0) - (6.0 if t2.get("first_pick_map") == m else 0.0)
        adj = clamp(fav + (mastery + base), -MAX_ADJ, MAX_ADJ)
        adjs.append(adj)
        chances.append(map_chance(adj + diff, bo))
    return {"chances": chances, "power": [pow1, pow2], "power_diff": diff, "adjust": adjs,
            "terms": {"cohesion": coh, "form": frm, "series": ser, "prestige": pres, "mastery": mastery}}


def series_chance_enum(ch, need):
    n = len(ch)
    tot = 0.0
    for mask in range(1 << n):
        pr = 1.0
        w = 0
        for i in range(n):
            if mask >> i & 1:
                pr *= ch[i]
                w += 1
            else:
                pr *= 1.0 - ch[i]
        if w >= need:
            tot += pr
    return tot


# ------------------------------------------------------------------ FormEngine (quick_orig §D.6)
def form_factor(form):
    return 0.8 + 0.4 * clamp(form / 100.0, 0.0, 1.0)


def update_form_after_map(form, morale, age, kd, adr, won):
    res = 20.0 if won else -10.0
    d = (40 * clamp(kd, 0, 3) + 40 * clamp(adr / 100.0, 0, 1.5) + res - 60 * form_factor(form)) / 3.4
    d = clamp(d, -20.0, 20.0)
    d *= clamp(morale / 20.0, 0.5, 1.5)
    d *= 1.0 - clamp((age - 24) * 0.0625, 0.0, 0.4)
    return int(round(clamp(form + d, 0.0, 100.0)))


def base_form(p):
    """compute_base_form(Rating); RatingEngine.GetRoleRating is not decoded -> Rating ~ 20*power/229.7 [推测]."""
    r = clamp(20.0 * calculate_power(effective(p, p["attributes"])) / 229.7, 0.0, 20.0)
    return int(clamp(30 + r / 20 * 50, 30, 80))


def decay_form(form, base, age, days_idle_before):
    rate = (0.105 if base > form else 0.035) * (1.0 - clamp((age - 24) * 0.0625, 0.0, 0.4))
    if days_idle_before > 90:
        rate *= 2
    step = int(round((base - form) * rate))
    if step == 0 and base != form:
        step = 1 if base > form else -1
    return min(max(form + step, 0), 100)
