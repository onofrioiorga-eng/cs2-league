"""Series orchestration: MatchesEngine.ResolveSeries/AutoGenerateMatch with (mode="mod") or without the mod.

RNG replacement for the unseeded sources (all derived from play_series(seed=...)):
  stream(seed,"hidden-day")  HiddenTraits._rng in DrawDay (per-player day form u_i)
  stream(seed,"odds-day")    MatchOdds._rng (the series' day d)
  stream(seed,"resolve")     MyRandom.value in the vanilla Resolve (one draw per map)
  stream(seed,"gen",i)       MatchAIGenerator._rng for map i
  stream(seed,"ms",i)        MatchStats._rng (mod) for map i
Season / PlayerForm / TeamEvent innovations are keyed by (career seed, id, day/event) instead - see oddsmod.py.
"""
import copy
import datetime as _dt
import math

from . import data as _data
from . import oddsmod as M
from . import oddsorig as O
from ._det import net_gauss, stream
from .mapgen import CT, MapGen, pick_map_mvp, rating_game, rating_mod
from .players import age_on, effective, mod_attrs, stars_of

STATE_VERSION = 1


def new_team_state(team_id):
    """Persistent per-team state (JSON-serializable).  play_series() updates it in place."""
    return {"v": STATE_VERSION, "team_id": str(team_id), "created": None, "last_match": None,
            "form": [0.0, None],          # mod Form.cs: [f, day]
            "event": None,                # mod TeamEvent: [event_id, points]
            "intl_day": None,             # mod Chemistry intl weekly tick
            "recent": [],                 # vanilla RecentSeriesResults (SeriesPoints), last 10
            "players": {}}                # pid -> {join, season:[day,v], pform:[ev,f], intl, form_orig, form_day}


def _date(d):
    if isinstance(d, _dt.datetime):
        return d.date()
    if isinstance(d, _dt.date):
        return d
    return _dt.date.fromisoformat(str(d)[:10])


def _states(teams, team_states):
    if isinstance(team_states, dict) and "team_id" not in team_states:
        out = []
        for t in teams:
            if t["id"] not in team_states:
                team_states[t["id"]] = new_team_state(t["id"])
            out.append(team_states[t["id"]])
        return out
    st = team_states if isinstance(team_states, list) else (list(team_states) if team_states else [None, None])
    while len(st) < len(teams):
        st.append(None)
    for i, t in enumerate(teams):
        if st[i] is None:
            st[i] = new_team_state(t["id"])          # filled in place when the caller passed a list
    return st


def _prepare(teams, states, today, commit):
    """First sight of a team: veterans (JoinDate unknown).  A pid new to a used state: joined today."""
    for t, st in zip(teams, states):
        fresh = not st.get("created")
        if commit and fresh:
            st["created"] = today.isoformat()
        for p in t["players"]:
            if p["id"] not in st["players"]:
                if not commit:
                    continue
                st["players"][p["id"]] = {"join": None if fresh else today.isoformat()}


def _decay_orig_forms(teams, states, today):
    """FormEngine.DecayForm runs daily for every player outside matches; applied here for the idle days."""
    for t, st in zip(teams, states):
        for p in t["players"]:
            ps = st["players"].setdefault(p["id"], {})
            if "form_orig" not in ps:
                ps["form_orig"] = int(p.get("form0", 60))
                ps["form_day"] = today.isoformat()
                continue
            last = _dt.date.fromisoformat(ps.get("form_day") or today.isoformat())
            days = min(365, (today - last).days)
            if days <= 0:
                continue
            base = O.base_form(p)
            f = ps["form_orig"]
            lm = _dt.date.fromisoformat(ps.get("last_match") or last.isoformat())
            for k in range(days):
                day = last + _dt.timedelta(days=k + 1)
                f = O.decay_form(f, base, age_on(p, day), (day - lm).days)
            ps["form_orig"] = f
            ps["form_day"] = today.isoformat()


def _event(event_id, today):
    if event_id:
        return str(event_id)
    y, w, _ = today.isocalendar()
    return f"week-{y}-{w:02d}"             # plugin has no tournaments: one "event" per ISO week [推测]


def _maps(maps, best_of):
    ms = [_data.map_id(m) for m in maps]
    if len(ms) < best_of:
        raise ValueError(f"need {best_of} maps, got {len(ms)}")
    return ms[:best_of]


# ---------------------------------------------------------------------------------------------- odds
def _odds(teams, states, maps, bo, today, tier, stage, mode, ev, match_id, seed, pool, commit, homes):
    need = (bo + 1) // 2
    if mode == "mod":
        rw = M.rework(teams, states, maps, need, today, ev, tier, stage, match_id, seed, pool, commit, homes)
        return {"mode": "mod", "chances": rw["chances"], "series": rw["series"], "need": need, "rw": rw}
    plan = O.build_plan(teams, states, maps, bo, today, tier, stage, homes)
    return {"mode": "orig", "chances": plan["chances"], "series": O.series_chance_enum(plan["chances"], need),
            "need": need, "plan": plan}


def win_chance(teams, team_states, maps, best_of, date, event_tier="T2", stage="GROUP", mode="mod",
               event_id=None, match_id=None, career_seed=None, homes=(1.0, 1.0), pool=None):
    """Pre-match display chances (team 1 view).  No random draws, no state change.  In mod mode the lazily drawn
    states (Season, PlayerForm, TeamEvent) are keyed by ids/days, so the numbers equal what play_series() will use
    on the same day; the series chance integrates the day over N(0, sigma_day) like MatchOdds.SeriesOverDays."""
    today = _date(date)
    states = copy.deepcopy(_states(teams, copy.deepcopy(team_states)))
    _prepare(teams, states, today, True)
    _decay_orig_forms(teams, states, today)
    seed = career_seed or teams[0]["players"][0].get("career_seed") or "emquick"
    ms = _maps(maps, best_of)
    o = _odds(teams, states, ms, best_of, today, event_tier, stage, mode, _event(event_id, today),
              match_id or "preview", seed, pool or _data.DEFAULT_POOL, False, homes)
    out = {"mode": mode, "maps": ms, "map_chances": o["chances"], "series_chance": o["series"], "need": o["need"]}
    if mode == "mod":
        out["base_points"] = o["rw"]["base"]
        out["map_points"] = o["rw"]["map_points"]
        out["sigma_day"] = o["rw"]["sigma_day"]
        out["terms"] = _terms(o["rw"])
    else:
        out["power"] = o["plan"]["power"]
        out["terms"] = o["plan"]["terms"]
    return out


def _terms(rw):
    t = dict(rw["terms"])
    t["chemistry"] = [{k: v for k, v in c.items()} for c in t["chemistry"]]
    return t


# ---------------------------------------------------------------------------------------------- series
def play_series(teams, team_states, maps, best_of, seed, date, event_tier="T2", stage="GROUP", mode="mod",
                event_id=None, match_id=None, career_seed=None, homes=(1.0, 1.0), pool=None,
                generate_stats=True, timeline=True):
    """Resolve one series and generate every played map's statistics.

    teams[i] = {"id","name","players":[new_player()*5], optional "first_pick_map", "practice", "prestige"}
    team_states: [state0, state1] or {team_id: state} (missing ones are created); updated in place.
    maps: map order of the series (BP decided by the caller); best_of in (1,3,5).
    mode: "mod" (iamgri 4.1.1 + Increased Realism Pack) or "orig" (vanilla v1.1.6 quick sim).
    """
    if mode not in ("mod", "orig"):
        raise ValueError("mode must be 'mod' or 'orig'")
    if len(teams) != 2:
        raise ValueError("need two teams")
    today = _date(date)
    seed = str(seed)
    states = _states(teams, team_states)
    _prepare(teams, states, today, True)
    _decay_orig_forms(teams, states, today)
    cseed = career_seed or teams[0]["players"][0].get("career_seed") or "emquick"
    ms = _maps(maps, best_of)
    ev = _event(event_id, today)
    mid = match_id or seed
    pool = pool or _data.DEFAULT_POOL
    o = _odds(teams, states, ms, best_of, today, event_tier, stage, mode, ev, mid, cseed, pool, True, homes)
    need = o["need"]
    keep = list(o["chances"])
    day = {}
    if mode == "mod":
        rw = o["rw"]
        hrng = stream(seed, "hidden-day")
        tot = []
        for t, side in zip(teams, rw["sides"]):
            s, us = M.draw_day(hrng, t["players"], side["attrs"])
            tot.append(s)
            for pr, u in zip(side["players"], us):
                pr["dayU"] = u
        extra = tot[0] - tot[1]
        sig = math.sqrt(max(0.0, rw["sigma_day"] ** 2 - M.DAY_SIGMA ** 2) + M.DAY_REST_SIGMA ** 2)
        orng = stream(seed, "odds-day")
        u1 = 1.0 - orng.random()
        u2 = orng.random()
        d = math.sqrt(-2.0 * math.log(u1)) * math.cos(2.0 * math.pi * u2) * sig + extra
        played_ch = [M.clamp(M.chance(M.points(c) + d), 1 - M.CAP, M.CAP) for c in keep]
        day = {"d": d, "sigma": sig, "sigma_day": rw["sigma_day"], "draw_day": tot,
               "dayU": {pr["id"]: pr["dayU"] for side in rw["sides"] for pr in side["players"]}}
    else:
        played_ch = keep
    # ---- vanilla Resolve: one MyRandom draw per map until a team has `need`
    rr = stream(seed, "resolve")
    winners = []
    w1 = w2 = 0
    for c in played_ch:
        t1won = c > rr.random()
        winners.append(t1won)
        if t1won:
            w1 += 1
        else:
            w2 += 1
        if w1 >= need or w2 >= need:
            break
    form_delta = None
    if mode == "mod":
        expected = M.maps_won_over_days(keep, need, M.CAP, o["rw"]["sigma_day"])
        form_delta = M.form_after(states[0], states[1], w1, expected, today)
        day["expected_maps"] = expected
    # ---- maps
    out_maps = []
    if generate_stats:
        ctx = _map_contexts(teams, states, mode, o, cseed)
        for i, t1won in enumerate(winners):
            out_maps.append(_play_map(i, ms[i], teams, states, ctx, mode, o, t1won, keep[i], homes, seed, today,
                                      timeline))
    else:
        for i, t1won in enumerate(winners):
            out_maps.append({"map": ms[i], "winner": 0 if t1won else 1})
    winner = 0 if w1 > w2 else 1
    # ---- state bookkeeping (RecordSeriesResult, last match for Rust)
    for k, st in enumerate(states):
        st["recent"] = (st.get("recent") or []) + [winner == k]
        st["recent"] = st["recent"][-10:]
        st["last_match"] = today.isoformat()
        for p in teams[k]["players"]:
            st["players"].setdefault(p["id"], {})["last_match"] = today.isoformat()
    res = {"version": "q1.0.0", "mode": mode, "seed": seed, "date": today.isoformat(), "event": ev,
           "teams": [{"id": t["id"], "name": t.get("name", t["id"])} for t in teams],
           "best_of": best_of, "maps_planned": ms, "score": [w1, w2], "winner": winner,
           "winner_id": teams[winner]["id"],
           "chances": {"series": o["series"], "maps": keep, "maps_played": played_ch},
           "day": day, "maps": out_maps}
    if mode == "mod":
        rw = o["rw"]
        res["odds"] = {"base_points": rw["base"], "map_points": rw["map_points"], "points": rw["points"],
                       "terms": _terms(rw), "stage_weight": rw["stage"], "form_delta": form_delta,
                       "players": {pr["id"]: pr for side in rw["sides"] for pr in side["players"]}}
    else:
        res["odds"] = {"power": o["plan"]["power"], "adjust": o["plan"]["adjust"], "terms": o["plan"]["terms"]}
    if generate_stats:
        res["mvp"] = _series_mvp(out_maps, teams, mode, winner)
        res["players"] = _series_players(out_maps, teams)
    return res


def _map_contexts(teams, states, mode, o, cseed):
    ctx = []
    for k, t in enumerate(teams):
        players = t["players"]
        c = {"players": players, "effs": [effective(p, p["attributes"]) for p in players]}
        if mode == "mod":
            side = o["rw"]["sides"][k]
            attrs = side["attrs"]
            c["attrs"] = attrs
            f = []
            for p, a, pr in zip(players, attrs, side["players"]):
                stars = pr["stars"]
                f.append(pr["pform"] + (pr["rating_hidden"] + pr["dayU"]) / 1.9 + pr["takeover"]
                         + 0.12 * M.clamp((stars - 4.5) / 0.5, 0.0, 1.0) / 1.9)
            c["f"] = f
            aw, hs = [], []
            for p, a in zip(players, attrs):
                if p["main_awp"] or (p["is_igl"] and p["sec_flags"] & 8):
                    aw.append(M.clamp(0.44 + 0.1 * net_gauss(cseed + "|awp|" + p["id"]), 0.2, 0.7))
                else:
                    aw.append(min(0.25, 0.017 * math.exp(0.193 * (a["Awp"] - 5.4))))
                hs.append((M.clamp(0.055 * net_gauss(cseed + "|hs|" + p["id"]), -0.15, 0.15), a["Rifle"]))
            c["awp_style"] = aw
            c["hs_style"] = hs
        ctx.append(c)
    return ctx


def _halves(timeline, score):
    h = [[0, 0], [0, 0]]
    ot = []
    for r in timeline:
        n = r["n"]
        if n <= 12:
            h[0][r["w"]] += 1
        elif n <= 24:
            h[1][r["w"]] += 1
        else:
            k = (n - 25) // 6
            while len(ot) <= k:
                ot.append([0, 0])
            ot[k][r["w"]] += 1
    return h, ot


def _play_map(i, mname, teams, states, ctx, mode, o, t1won, chance1, homes, seed, today, timeline):
    for k, c in enumerate(ctx):
        c["forms"] = [states[k]["players"][p["id"]]["form_orig"] for p in teams[k]["players"]]
    mod = {"pts": o["rw"]["points"][i], "stage": o["rw"]["stage"]} if mode == "mod" else None
    gen = MapGen(mode, ctx, homes, stream(seed, "gen", i), stream(seed, "ms", i), mod)
    r = gen.run(t1won, 2.0 * chance1 - 1.0)
    rounds = r["rounds"]
    halves, ot = _halves(r["timeline"], r["score"])
    damage = {}
    players = []
    for k, t in enumerate(teams):
        won = (k == 0) == t1won
        for p, st in zip(t["players"], r["stats"][k]):
            damage[p["id"]] = st["dmg"]
            R = max(1, st["rounds"])
            rm, rg = rating_mod(st), rating_game(st)
            players.append({
                "id": p["id"], "nick": p["nick"], "team": k, "kills": st["k"], "deaths": st["d"],
                "assists": st["a"], "flash_assists": st["fa"], "adr": round(st["dmg"] / R, 1), "damage": st["dmg"],
                "kast": round(100.0 * st["kast"] / R, 1), "hs": st["hs"],
                "hs_pct": round(100.0 * st["hs"] / st["k"], 1) if st["k"] else 0.0,
                "multikills": {"2k": st["mk"][2], "3k": st["mk"][3], "4k": st["mk"][4], "5k": st["mk"][5]},
                "clutches": {f"1v{n}": [st["cw"][n], st["cl"][n]] for n in range(1, 6) if st["cw"][n] or st["cl"][n]},
                "clutches_won": sum(st["cw"]), "clutches_lost": sum(st["cl"]),
                "first_kills": st["fk"], "first_deaths": st["fd"], "trade_kills": st["tk"], "traded_deaths": st["traded"],
                "plants": st["plants"], "defuses": st["defuses"], "flashes": st["flashes"], "awp_kills": st["awpk"],
                "round_mvps": r["mvp_counts"].get(p["id"], 0), "rounds": st["rounds"],
                "rating": round(rm if mode == "mod" else rg, 3), "rating_game": round(rg, 3),
                "rating_mod": round(rm, 3)})
            # FormEngine.UpdateFormAfterMap via ApplyFormAfterMap (vanilla, both modes; flag=True)
            ps = states[k]["players"][p["id"]]
            kd = st["k"] / st["d"] if st["d"] else float(st["k"])
            morale = (mod_attrs(p) if mode == "mod" else p["attributes"])["Morale"]
            ps["form_orig"] = O.update_form_after_map(ps["form_orig"], morale, age_on(p, today), kd,
                                                      st["dmg"] / R, won)
    out = {"index": i, "map": mname, "winner": 0 if t1won else 1, "score": r["score"], "halves": halves,
           "overtimes": ot, "side_a_first": r["side_a_first"], "rounds": "".join("A" if w else "B" for w in rounds),
           "round_source": r["source"], "mvp": pick_map_mvp(r["mvp_counts"], damage), "players": players,
           "chance": chance1}
    if mode == "mod":
        out["day"] = {"dayA": r["day"][0], "dayB": r["day"][1], "blood": r["blood"], "points": mod["pts"]}
    if timeline:
        out["timeline"] = r["timeline"]
    return out


def _series_players(maps, teams):
    agg = {}
    for m in maps:
        for p in m["players"]:
            a = agg.setdefault(p["id"], {"id": p["id"], "nick": p["nick"], "team": p["team"], "maps": 0, "rounds": 0,
                                         "kills": 0, "deaths": 0, "assists": 0, "damage": 0, "hs": 0, "rr": 0.0,
                                         "rg": 0.0})
            a["maps"] += 1
            a["rounds"] += p["rounds"]
            for k in ("kills", "deaths", "assists", "damage", "hs"):
                a[k] += p[k]
            a["rr"] += p["rating"] * p["rounds"]
            a["rg"] += p["rating_game"] * p["rounds"]
    out = []
    for a in agg.values():
        R = max(1, a["rounds"])
        out.append({"id": a["id"], "nick": a["nick"], "team": a["team"], "maps": a["maps"], "kills": a["kills"],
                    "deaths": a["deaths"], "assists": a["assists"], "adr": round(a["damage"] / R, 1),
                    "hs_pct": round(100.0 * a["hs"] / a["kills"], 1) if a["kills"] else 0.0,
                    "rating": round(a["rr"] / R, 3), "rating_game": round(a["rg"] / R, 3)})
    return out


def _series_mvp(maps, teams, mode, winner):
    if not maps:
        return None
    if mode == "mod":
        # MatchMvp.Best: round-weighted rating among players with >= half the most rounds; ties: 2-dp value,
        # then the series winner's player, then the raw value (MatchMvp.cs:51-143)
        acc = {}
        team_of = {}
        for m in maps:
            for p in m["players"]:
                a = acc.setdefault(p["id"], [0.0, 0])
                a[0] += p["rating_mod"] * p["rounds"]
                a[1] += p["rounds"]
                team_of[p["id"]] = p["team"]
        most = max(v[1] for v in acc.values())
        c = [(k, v[0] / v[1]) for k, v in acc.items() if v[1] * 2 >= most and v[1] > 0]
        c.sort(key=lambda x: (-_round2(x[1]), 0 if team_of[x[0]] == winner else 1, -x[1]))
        return c[0][0] if c else None
    # vanilla PickMatchMvp @0xBA6D40 (read roughly): most map MVPs, then the summed GetImpactRating, then
    # CompareOrdinal of the id
    cnt, rs = {}, {}
    for m in maps:
        if m.get("mvp"):
            cnt[m["mvp"]] = cnt.get(m["mvp"], 0) + 1
        for p in m["players"]:
            rs[p["id"]] = rs.get(p["id"], 0.0) + p["rating_game"]
    if not cnt:
        return teams[winner]["players"][0]["id"]
    return sorted(cnt, key=lambda k: (-cnt[k], -rs.get(k, 0.0), k))[0]


def _round2(x):
    return math.floor(x * 100.0 + 0.5) / 100.0
