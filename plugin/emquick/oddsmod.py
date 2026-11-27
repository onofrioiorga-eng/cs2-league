"""iamgri mod 4.1.1 + Increased Realism Pack: who wins (MatchOdds.Rework / Resolve wrapper / Form).

Reference: spec/quick_mod.md §2.1-2.2, MatchOdds.cs, HiddenTraits.cs, PlayerForm.cs, Chemistry.cs, Form.cs, MapPools.cs.
All draws the mod makes from unseeded System.Random are replaced (see series.py / comments below).
"""
import datetime as _dt
import math

from . import data as _data
from ._det import SplitNormal, fmix_u, key_normal, net_gauss, normal_det
from .players import as_igl, at_play, key_of, mod_attrs, mod_raw_power, of_role, stars_of

SKILL_K = 15.3              # MatchOdds.SkillK (StrongSlope = 0 -> StrongAt unused)
DAY_SIGMA = 30.0            # MatchOdds.DaySigma
CAP = 0.95                  # MatchOdds.Cap (all formats)
PTS_PER_RATING = SKILL_K / 0.1175
DAY_REST_SIGMA = math.sqrt(max(0.0, DAY_SIGMA ** 2 - 162.0 - 10.0 * (PTS_PER_RATING * 0.035) ** 2))
RATING_PER_POINT = 0.0235
RUST15, RUST29 = 4.0, 5.0
FORM_K, FORM_CAP, FORM_HALF = 1.4, 10.0, 180.0
TIER_W = {"MAJOR": 1.25, "T1": 1.0, "T2": 0.6, "T3": 0.35, "T4": 0.2}
GH_NODES = ((-3.4361591188, 7.64043285523e-06), (-2.5327316742, 0.00134364574678),
            (-1.7566836493, 0.0338743944555), (-1.0366108298, 0.240138611082),
            (-0.3429013272, 0.610862633735), (0.3429013272, 0.610862633735),
            (1.0366108298, 0.240138611082), (1.7566836493, 0.0338743944555),
            (2.5327316742, 0.00134364574678), (3.4361591188, 7.64043285523e-06))
SQRT_PI = math.sqrt(math.pi)
EPOCH = _dt.date(2000, 1, 1)
START_BLOCK = 52           # MapPools.Block: half-year block of GlobalValues.StartGameDate; 52 (=2026 H1) is the
                           # mod's own default when the start date is unreadable [plugin has no career start]


def chance(pts):
    return 1.0 / (1.0 + 10.0 ** (-pts / 100.0))


def points(p):
    return 100.0 * math.log10(p / (1.0 - p))


def clamp(x, lo, hi):
    return lo if x < lo else hi if x > hi else x


# ------------------------------------------------------------------ stage (MatchOdds.cs:164-252)
_STAGE_FINAL = {"FINAL", "UB_GRAND_FINAL", "GRAND_FINAL"}
_STAGE_PLAYOFF = {"QUARTER", "QUARTER_FINAL", "SEMI", "SEMI_FINAL", "UB_QUARTER", "UB_SEMI", "UB_FINAL",
                  "LB_ROUND_1", "LB_QUARTER", "LB_SEMI", "LB_FINAL", "PLAYOFF", "PLAYOFFS"}


def stage_of(stage):
    s = str(stage or "").strip().upper().replace("-", "_").replace(" ", "_")
    if s in _STAGE_FINAL:
        return 1.5
    if s in _STAGE_PLAYOFF:
        return 1.0
    return 0.0


def tier_weight(tier):
    return TIER_W.get(str(tier or "").strip().upper(), 0.2)


# ------------------------------------------------------------------ hidden traits (HiddenTraits.cs)
def quality(p):
    pr = p.get("pr") or 0.0
    s = 0.03 - 0.02 * clamp((pr - 30.0) / 60.0, 0.0, 1.0)
    return clamp(s * normal_det(p["career_seed"] + "|h|" + key_of(p)), -3.0 * s, 3.0 * s)


def day_no(day):
    return (day - EPOCH).days


def season(p, ps, dno, commit):
    """HiddenTraits.Season: lazy daily AR(1), tau 60 d, sd 0.04.  First value deterministic (seed|s0|KeyOf).
    Mod: the innovation comes from an unseeded ThreadStatic Random -> here N(sha256(seed|season|pid|from|to))
    so that win_chance() and play_series() on the same day see the same value [deterministic replacement]."""
    st = ps.get("season")
    if st is None:
        v = 0.04 * normal_det(p["career_seed"] + "|s0|" + key_of(p))
    else:
        d0, v = st
        n = dno - d0
        if n <= 0:
            return v
        e = math.exp(-n / 60.0)
        v = v * e + math.sqrt(1.0 - e * e) * 0.04 * key_normal(p["career_seed"], "season", p["id"], d0, dno)
    if commit:
        ps["season"] = [dno, v]
    return v


def pform_touch(p, ps, ev, commit):
    """PlayerForm.Touch: redraw f = clamp(N(0,0.008), +-0.12) when the event changes (Rho = 0).
    Mod draw: ThreadStatic Random(TickCount ^ pid.GetHashCode()) -> N(sha256(seed|pform|pid|ev))."""
    st = ps.get("pform")
    if not ev or (st is not None and st[0] == ev):
        return st[1] if st else 0.0
    f = clamp(0.008 * key_normal(p["career_seed"], "pform", p["id"], ev), -0.12, 0.12)
    if commit:
        ps["pform"] = [ev, f]
    return f


def takeover(p, ev, stars):
    """PlayerForm.Takeover (stars on 0-5): expected 0, 2-3 % "hot events"."""
    if not ev:
        return 0.0
    pr = 0.02 + 0.01 * clamp((stars - 3.6) / 0.9, 0.0, 1.0)
    a = clamp(-0.045 + 0.09 * stars, 0.15, 0.4) / 1.9
    u = fmix_u(p["career_seed"] + "|take|" + p["id"] + "|" + ev)
    return (a if u < pr else 0.0) - pr * a


def team_event(tstate, tid, ev, seed, commit):
    """HiddenTraits.TeamEvent: clamp(9 N, +-22.5) once per team per event.
    Mod: unseeded Random -> N(sha256(seed|tevent|team|ev))."""
    if not ev:
        return 0.0
    st = tstate.get("event")
    if st and st[0] == ev:
        return st[1]
    v = clamp(9.0 * key_normal(seed, "tevent", tid, ev), -22.5, 22.5)
    if commit:
        tstate["event"] = [ev, v]
    return v


def org(tid, seed):
    """HiddenTraits.Org for AI teams (every plugin team is treated as an AI team)."""
    return clamp(7.0 * normal_det(seed + "|org|" + tid), -18.0, 18.0)


def streak(attrs):
    return clamp(1.0 + 0.07 * (11.0 - attrs["Morale"]) / 3.5, 0.8, 1.2)


def map_streak(attrs):
    return clamp(1.0 + 0.25 * (11.0 - attrs["Morale"]) / 3.5, 0.5, 1.5)


# ------------------------------------------------------------------ TeamSkill (MatchOdds.cs:1016-1152)
def condition(p, attrs, home):
    if mod_raw_power(attrs) <= 0:
        return 1.0
    c = p.get("mod_status", 1.0)
    if home > 0:
        c *= home
    return clamp(c, 0.05, 1.25)


def team_skill(players, attrs, extras, home):
    tot = 0.0
    n = 0
    igl_seen = False
    for p, a, ex in zip(players, attrs, extras):
        is_igl = False
        if not igl_seen:
            is_igl = p["is_igl"]
            igl_seen = is_igl
        slot = as_igl(p, a) if is_igl else at_play(p, a)
        tot += slot * condition(p, a, home) + ex
        n += 1
    return 0.0 if n == 0 else tot / max(n, 5)


def skill_points(s1, s2):
    return SKILL_K * (s1 - s2)


# ------------------------------------------------------------------ Chemistry (Chemistry.cs:241-504)
def utility(a):
    return 0.4 * a["Grenades"] + 0.35 * a["Teamwork"] + 0.25 * a["Creativity"]


def days_in(p, tstate, today):
    """Days in the five.  Mod: JoinDate missing / before the career start -> (today - start) + 365."""
    ps = tstate["players"].get(p["id"], {})
    j = ps.get("join") or p.get("join_date")
    start = _dt.date.fromisoformat(tstate["created"]) if tstate.get("created") else today
    if j:
        jd = _dt.date.fromisoformat(str(j)[:10])
        if jd > start:
            return float(max(0, (today - jd).days))
    return float((today - start).days + 365)


def update_intl(players, tstate, today, commit):
    """Chemistry intl days (Chemistry.cs:787-877): weekly, +min(31, days) for players in a mixed-language five
    (mean affinity with the others < 0.8); first count of a career: 365 for those already in a mixed five."""
    last = tstate.get("intl_day")
    if last is not None and (today - _dt.date.fromisoformat(last)).days < 7:
        return
    add = 365 if last is None else min(31, (today - _dt.date.fromisoformat(last)).days)
    if not commit:
        return
    n = len(players)
    for i, p in enumerate(players):
        if n < 2:
            break
        aff = sum(_data.pair_affinity(p["country"], q["country"]) for j, q in enumerate(players) if j != i) / (n - 1)
        if aff < 0.8:
            ps = tstate["players"].setdefault(p["id"], {})
            ps["intl"] = ps.get("intl", 0.0) + add
    tstate["intl_day"] = today.isoformat()


def chemistry(players, attrs, tstate, today):
    n = len(players)
    if n < 2:
        return {"total": 0.0, "swing": 0.0, "chem": 0.0, "lang": 0.0, "igl": 0.0, "roles": 0.0, "note": "no squad"}
    d = [days_in(p, tstate, today) for p in players]
    new = sum(1.0 - min(1.0, x / 45.0) for x in d)
    settle = sum(min(1.0, x / 365.0) for x in d)
    chem = -3.1 * min(new, 1.0) - 0.4 * max(0.0, new - 1.0) + 2.2 * settle / n
    intl = [min(1.0, tstate["players"].get(p["id"], {}).get("intl", 0.0) / 365.0) for p in players]
    share = swing_acc = 0.0
    pairs = 0
    for i in range(n):
        for j in range(i + 1, n):
            aff = _data.pair_affinity(players[i]["country"], players[j]["country"])
            gap = (1.0 - aff) * (1.0 - min(1.0, min(d[i], d[j]) / 270.0)) * (1.0 - 0.6 * 0.5 * (intl[i] + intl[j]))
            share += 1.0 - gap
            swing_acc += min(1.0, 2.0 * gap)
            pairs += 1
    L = share / pairs if pairs else 1.0
    lang = -1.4 + (L - 0.5) * 7.0
    swing = 50.0 * swing_acc / pairs if pairs else 0.0        # NewSwing 0; HiddenTraits.On -> MoraleSwing 0
    igl_i = next((i for i, p in enumerate(players) if p["is_igl"]), None)
    if igl_i is None:
        igl = -35.0
        under = None
    else:
        a = attrs[igl_i]
        calling = (a["Tactic"] + a["Leader"]) / 2.0
        others = [stars_of(p, attrs[i]) for i, p in enumerate(players) if i != igl_i]
        four = sum(others) / len(others) if others else calling
        under = four - calling
        igl = (-12.0 * clamp((under - 2.0) / 4.0, 0.0, 1.0) ** 1.3 + 3.5 * clamp(-under / 4.0, 0.0, 1.0)
               - 4.5 * (1.0 - min(1.0, d[igl_i] / 60.0)))
    avg5 = sum(stars_of(p, attrs[i]) for i, p in enumerate(players)) / n
    awp_i = next((i for i, p in enumerate(players) if p["main_awp"]), None)
    if awp_i is not None:
        awp_s = of_role(attrs[awp_i], 1)
    else:
        awp_s = 0.0
        for i in range(n):
            v = of_role(attrs[i], 1)
            if v > awp_s:
                awp_s, awp_i = v, i
    awp_pen = 1.0 if awp_i is None else clamp((avg5 - awp_s - 2.0) / 4.0, 0.0, 1.0) ** 1.3
    sup_i, best = None, -1.0
    for i, p in enumerate(players):
        if i != awp_i and p["sec_flags"] & 1:
            u = utility(attrs[i])
            if u > best:
                best, sup_i = u, i
    if sup_i is None:
        for i in range(n):
            if i != awp_i:
                u = utility(attrs[i])
                if u > best:
                    best, sup_i = u, i
    sup_pen = 1.0 if sup_i is None else clamp((avg5 - best - 2.0) / 4.0, 0.0, 1.0) ** 1.3
    roles = -12.0 * awp_pen - 12.0 * sup_pen
    total = chem + lang + igl + roles      # Conflict part = 0 with HiddenTraits.On (ConflictDay instead)
    return {"total": total, "swing": swing, "chem": chem, "lang": lang, "igl": igl, "roles": roles,
            "igl_under": under, "lang_share": L, "new": new}


# ------------------------------------------------------------------ other point terms
def conflict_day(match_id, tid, attrs):
    """MatchOdds.ConflictDay (MatchOdds.cs:1346-1407); seed matchId|teamId (no career seed), as in the mod."""
    C = [a["Conflict"] for a in attrs]
    if not C:
        return 0.0
    c = max(0.0, 10.0 - sum(C) / len(C)) + 0.5 * max(0.0, 6.0 - min(C))
    if c <= 0:
        return 0.0
    z = net_gauss(str(match_id) + "|" + tid, guard_log=True)
    return min(30.0, 3.5 * c * math.exp(0.8 * z - 0.32))


def rust(tstate, today):
    lm = tstate.get("last_match")
    if not lm:
        return 0.0
    gap = (today - _dt.date.fromisoformat(lm)).days
    return RUST29 if gap >= 29 else RUST15 if gap >= 15 else 0.0


def form_of(tstate, today):
    st = tstate.get("form")
    if not st or st[1] is None:
        return 0.0
    days = max(0.0, (today - _dt.date.fromisoformat(st[1])).days)
    return st[0] * 0.5 ** (days / FORM_HALF)


def form_after(st1, st2, won1, expected, today):
    """Form.After (Form.cs:52-72)."""
    dlt = FORM_K * (won1 - expected)
    f1 = clamp(form_of(st1, today) + dlt, -FORM_CAP, FORM_CAP)
    f2 = clamp(form_of(st2, today) - dlt, -FORM_CAP, FORM_CAP)
    st1["form"] = [f1, today.isoformat()]
    st2["form"] = [f2, today.isoformat()]
    return dlt


# ------------------------------------------------------------------ map points (MapPools.cs:1214-1345)
def _block(seed, tid, m, b, start_block):
    v = 0.0
    lo = min(start_block, b)
    for i in range(lo, b + 1):
        z = normal_det(f"{seed}|map|{tid}|{m}|{i}")
        v = 8.5 * z if i == lo else 0.67 * v + math.sqrt(0.5511) * 8.5 * z
    return v


def map_hidden(seed, tid, m, day, start_block):
    b = (day.year - 2000) * 2 + (1 if day.month > 6 else 0)
    b0 = _dt.date(2000 + b // 2, 1 if b % 2 == 0 else 7, 1)
    b1 = _dt.date(b0.year + (1 if b0.month == 7 else 0), 1 if b0.month == 7 else 7, 1)
    t = clamp((day - b0).days / (b1 - b0).days, 0.0, 1.0)
    return (1.0 - t) * _block(seed, tid, m, b, start_block) + t * _block(seed, tid, m, b + 1, start_block)


def true_points(seed, tid, day, fp_map, pool, practice, start_block):
    vals = {}
    for name in pool:
        m = _data.MAP_ENUM[name]
        vals[name] = (map_hidden(seed, tid, m, day, start_block) + (5.0 if fp_map == name else 0.0)
                      + 0.25 * (practice or {}).get(name, 0.0))
    mean = sum(vals.values()) / len(vals)
    return {k: v - mean for k, v in vals.items()}, -mean


# ------------------------------------------------------------------ series math (MatchOdds.cs:1995-2050)
def series_chance(p, need):
    def go(i, w, l):
        if w == need:
            return 1.0
        if l == need or i >= len(p):
            return 0.0
        return p[i] * go(i + 1, w + 1, l) + (1.0 - p[i]) * go(i + 1, w, l + 1)
    return go(0, 0, 0)


def series_over_days(maps, need, cap, sigma):
    tot = 0.0
    for z, w in GH_NODES:
        dd = math.sqrt(2.0) * sigma * z
        p = [clamp(chance(points(c) + dd), 1 - cap, cap) for c in maps]
        tot += w * series_chance(p, need)
    return tot / SQRT_PI


def maps_won_over_days(maps, need, cap, sigma):
    tot = 0.0
    for z, w in GH_NODES:
        dd = math.sqrt(2.0) * sigma * z
        p = [clamp(chance(points(c) + dd), 1 - cap, cap) for c in maps]

        def go(i, won, lost):
            if won == need or lost == need or i >= len(p):
                return 0.0
            return p[i] * (1.0 + go(i + 1, won + 1, lost)) + (1.0 - p[i]) * go(i + 1, won, lost + 1)
        tot += w * go(0, 0, 0)
    return tot / SQRT_PI


# ------------------------------------------------------------------ Rework (MatchOdds.cs:728-860)
def rework(teams, states, maps, need, today, ev, tier, stage, match_id, seed, pool, commit, homes=(1.0, 1.0)):
    """Per-map pre-match chances (team 1 view) and every intermediate term.  `commit` writes the lazy states
    (Season, PlayerForm, TeamEvent, intl days) - False for display (win_chance)."""
    dno = day_no(today)
    sides = []
    for t, st in zip(teams, states):
        players = t["players"]
        attrs = [mod_attrs(p) for p in players]
        update_intl(players, st, today, commit)
        extras, prs = [], []
        for p, a in zip(players, attrs):
            ps = st["players"].setdefault(p["id"], {}) if commit else dict(st["players"].get(p["id"], {}))
            f = pform_touch(p, ps, ev, commit)                     # PlayerForm.Touch (Rework step b)
            if not commit and ev and (ps.get("pform") or [None])[0] != ev:
                ps["pform"] = [ev, f]
            q = quality(p)
            s = season(p, ps, dno, commit)
            stars = stars_of(p, a) / 4.0
            tk = takeover(p, (ps.get("pform") or [None])[0], stars)
            extras.append((q + 0.3 * s + f * 1.9 + 0.3 * tk * 1.9) / RATING_PER_POINT)
            prs.append({"id": p["id"], "quality": q, "season": s, "pform": f, "takeover": tk, "stars": stars,
                        "rating_hidden": q + s, "dayU": 0.0})
        sides.append({"attrs": attrs, "extras": extras, "players": prs})
    t1, t2 = teams
    s1 = team_skill(t1["players"], sides[0]["attrs"], sides[0]["extras"], homes[0])
    s2 = team_skill(t2["players"], sides[1]["attrs"], sides[1]["extras"], homes[1])
    ev1 = team_event(states[0], t1["id"], ev, seed, commit)
    ev2 = team_event(states[1], t2["id"], ev, seed, commit)
    o1, o2 = org(t1["id"], seed), org(t2["id"], seed)
    hidden = o1 - o2 + ev1 - ev2
    skill = skill_points(s1, s2)
    rst = -rust(states[0], today) + rust(states[1], today)
    ch1 = chemistry(t1["players"], sides[0]["attrs"], states[0], today)
    ch2 = chemistry(t2["players"], sides[1]["attrs"], states[1], today)
    chem = ch1["total"] - ch2["total"]
    sigma_day = math.sqrt(DAY_SIGMA ** 2 + ch1["swing"] ** 2 + ch2["swing"] ** 2)
    form = form_of(states[0], today) - form_of(states[1], today)
    stg = stage_of(stage)
    tw = tier_weight(tier) if stg > 0 else 0.0
    ms_stage = (1.25 if stg > 1 else stg) * tw
    ms_top = stg > 0 and str(tier).upper() in ("T1", "MAJOR")

    def mean_sr(attrs):
        return sum(a["StressResistance"] for a in attrs) / len(attrs) if attrs else 12.0
    stress = 2.0 * stg * tw * (mean_sr(sides[0]["attrs"]) - mean_sr(sides[1]["attrs"])) if stg > 0 else 0.0
    conflict = conflict_day(match_id, t2["id"], sides[1]["attrs"]) - conflict_day(match_id, t1["id"], sides[0]["attrs"])
    base = skill + rst + chem + form + stress + hidden + conflict
    start_block = START_BLOCK
    tp1, out1 = true_points(seed, t1["id"], today, t1.get("first_pick_map"), pool, t1.get("practice"), start_block)
    tp2, out2 = true_points(seed, t2["id"], today, t2.get("first_pick_map"), pool, t2.get("practice"), start_block)
    map_pts, pts, chances = [], [], []
    for m in maps:
        mp = tp1.get(m, out1) - tp2.get(m, out2)
        map_pts.append(mp)
        pts.append(base + mp)
        chances.append(clamp(chance(base + mp), 1 - CAP, CAP))
    return {"base": base, "map_points": map_pts, "points": pts, "chances": chances,
            "series": series_over_days(chances, need, CAP, sigma_day), "sigma_day": sigma_day,
            "terms": {"skill": skill, "team_skill": [s1, s2], "rust": rst, "chem": chem, "form": form,
                      "stress": stress, "hidden": hidden, "org": [o1, o2], "team_event": [ev1, ev2],
                      "conflict": conflict, "chemistry": [ch1, ch2]},
            "stage": ms_stage, "stage_top": ms_top, "sides": sides}


def draw_day(rng, players, attrs):
    """HiddenTraits.DrawDay: per starter u = 0.035 Streak N (rating units); team sum in points."""
    us = []
    tot = 0.0
    for p, a in zip(players, attrs):
        u = 0.035 * streak(a) * _gauss(rng)
        us.append(u)
        tot += PTS_PER_RATING * u
    return tot, us


def _gauss(rng):
    r = rng.random
    return math.sqrt(-2.0 * math.log(1.0 - r())) * math.cos(2.0 * math.pi * r())
