"""python -m emquick.selftest [--quick] [--json out.json]

1. determinism + JSON round trips (result and team states)
2. speed per map (both modes; budget 50 ms)
3. Vitality vs Spirit (card pool, both attribute sets, both modes)
4. mod calibration table (MatchOdds.cs:1665-1677) on the mod world ranked by ERS, orig vs mod
5. single-map win rate against the team star gap, upset rate, calibration of the displayed chance
6. statistics realism (QuickAvg targets, 2.0+ maps ~1/80, multi-kills, clutches, trades, HS) orig vs mod
"""
import argparse
import collections
import copy
import json
import math
import random
import statistics as S
import sys
import time

from . import (VERSION, card_team, new_team_state, play_series, win_chance, world_team)
from . import data as D
from .oddsmod import CAP, chance, team_skill
from .players import mod_attrs

POOL = list(D.DEFAULT_POOL)
REAL = [("#1-5 vs #6-15", 1, 5, 6, 15, 69.0, 232), ("#1-5 vs #16-30", 1, 5, 16, 30, 79.3, 116),
        ("#1-10 vs #31-60", 1, 10, 31, 60, 81.9, 127), ("#6-15 vs #16-30", 6, 15, 16, 30, 65.1, 327),
        ("#16-30 vs #31-60", 16, 30, 31, 60, 60.4, 439), ("#31-60 vs #61-120", 31, 60, 61, 120, 61.7, 1562),
        ("top 20 vs #50-99", 1, 20, 50, 99, 70.9, 141), ("top 20 vs #100-149", 1, 20, 100, 149, 82.9, 35),
        ("top 20 vs #150+", 1, 20, 150, 9999, 100.0, 14), ("top 30 vs #100+", 1, 30, 100, 9999, 88.2, 161)]
OUT = {}


def say(*a):
    print(*a, flush=True)


def maps3(rnd, n=3):
    return rnd.sample(POOL, n)


def team_stars(t):
    """The star part of the mod's TeamSkill (slot stars: AsIgl for the IGL, AtPlay for the rest), 0-5 scale."""
    attrs = [mod_attrs(p) for p in t["players"]]
    return team_skill(t["players"], attrs, [0.0] * len(attrs), 1.0) / 4.0


GAP_EDGES = (0.0, 0.1, 0.2, 0.3, 0.5, 0.75, 1.0, 99.0)


def gap_bucket(g):
    g = abs(g)
    for i in range(len(GAP_EDGES) - 1):
        if g < GAP_EDGES[i + 1]:
            return i
    return len(GAP_EDGES) - 2


# ------------------------------------------------------------------------------------------- 1
def test_determinism():
    A, B = card_team("Vitality"), card_team("Spirit")
    ok = True
    for mode in ("mod", "orig"):
        s1 = {}
        s2 = {}
        r1 = play_series([A, B], s1, ["mirage", "inferno", "nuke"], 3, "det-1", "2026-11-15", mode=mode)
        r2 = play_series([A, B], s2, ["mirage", "inferno", "nuke"], 3, "det-1", "2026-11-15", mode=mode)
        j1, j2 = json.dumps(r1, sort_keys=True), json.dumps(r2, sort_keys=True)
        same = j1 == j2 and json.dumps(s1, sort_keys=True) == json.dumps(s2, sort_keys=True)
        rt = json.loads(j1) == r1
        r3 = play_series([A, B], {}, ["mirage", "inferno", "nuke"], 3, "det-2", "2026-11-15", mode=mode)
        diff = json.dumps(r3, sort_keys=True) != j1
        # state persistence: continue from a JSON-reloaded state == continue in memory
        sa = json.loads(json.dumps(s1))
        n1 = play_series([A, B], s1, ["ancient", "anubis", "dust"], 3, "det-3", "2026-12-20", mode=mode)
        n2 = play_series([A, B], sa, ["ancient", "anubis", "dust"], 3, "det-3", "2026-12-20", mode=mode)
        cont = json.dumps(n1, sort_keys=True) == json.dumps(n2, sort_keys=True) and \
            json.dumps(s1, sort_keys=True) == json.dumps(sa, sort_keys=True)
        # win_chance must not touch the states and must match the chances play_series uses that day
        snap = json.dumps(s1, sort_keys=True)
        wc = win_chance([A, B], s1, ["mirage", "nuke", "inferno"], 3, "2027-01-10", mode=mode, event_id="E9")
        untouched = json.dumps(s1, sort_keys=True) == snap
        r4 = play_series([A, B], s1, ["mirage", "nuke", "inferno"], 3, "det-4", "2027-01-10", mode=mode,
                         event_id="E9", generate_stats=False)
        same_chance = all(abs(x - y) < 1e-12 for x, y in zip(wc["map_chances"], r4["chances"]["maps"]))
        res = dict(same_input_same_output=same, json_roundtrip=rt, other_seed_differs=diff,
                   state_reload_continuation=cont, win_chance_pure=untouched, win_chance_matches_series=same_chance)
        say(f"  [{mode}] " + ", ".join(f"{k}={v}" for k, v in res.items()))
        ok &= all(res.values())
        OUT.setdefault("determinism", {})[mode] = res
    return ok


# ------------------------------------------------------------------------------------------- 2
def test_speed(n):
    names = [k for k, v in collections.Counter(c["team"] for c in D.cards()).items() if v == 5]
    rnd = random.Random(7)
    res = {}
    for mode in ("mod", "orig"):
        T = [card_team(x) for x in names]
        maps = 0
        worst = 0.0
        t0 = time.perf_counter()
        for s in range(n):
            a, b = rnd.sample(range(len(T)), 2)
            t1 = time.perf_counter()
            r = play_series([T[a], T[b]], {}, maps3(rnd), 3, f"speed{s}", "2026-11-15", mode=mode)
            dt = time.perf_counter() - t1
            maps += len(r["maps"])
            worst = max(worst, dt / len(r["maps"]))
        tot = time.perf_counter() - t0
        res[mode] = {"maps": maps, "ms_per_map": 1000 * tot / maps, "worst_series_ms_per_map": 1000 * worst}
        say(f"  [{mode}] {maps} maps, {1000 * tot / maps:.2f} ms/map on average "
            f"(worst series {1000 * worst:.2f} ms/map; budget 50)")
    OUT["speed"] = res
    return all(v["worst_series_ms_per_map"] <= 50.0 for v in res.values())


# ------------------------------------------------------------------------------------------- 3
def test_vit_spirit(n):
    res = {}
    for src in ("mod", "orig"):
        A, B = card_team("Vitality", src), card_team("Spirit", src)
        for mode in ("mod", "orig"):
            rnd = random.Random(11)
            wins = mapw = maps = 0
            ratings = collections.defaultdict(list)
            mvp = collections.Counter()
            scores = collections.Counter()
            ot = 0
            disp = 0.0
            for s in range(n):
                r = play_series([A, B], {}, maps3(rnd), 3, f"vs{s}", "2026-11-15", mode=mode, event_id=f"e{s}")
                wins += r["winner"] == 0
                disp += r["chances"]["series"]
                mvp[r["mvp"]] += 1
                scores[tuple(r["score"])] += 1
                for m in r["maps"]:
                    maps += 1
                    mapw += m["winner"] == 0
                    ot += bool(m["overtimes"])
                    for p in m["players"]:
                        ratings[p["nick"]].append(p["rating"])
            key = f"attrs={src}/mode={mode}"
            res[key] = {"series_win_vitality": wins / n, "map_win_vitality": mapw / maps,
                        "displayed_series_mean": disp / n,
                        "ot_rate": ot / maps, "scores": {f"{a}-{b}": c / n for (a, b), c in sorted(scores.items())},
                        "rating": {k: round(S.mean(v), 3) for k, v in ratings.items()},
                        "series_mvp_top": mvp.most_common(3)}
            say(f"  [{key}] Vitality series {100 * wins / n:.1f}% (mean displayed {100 * disp / n:.1f}%), "
                f"maps {100 * mapw / maps:.1f}%, OT {100 * ot / maps:.1f}%, scores "
                + " ".join(f"{k}:{100 * v:.0f}%" for k, v in res[key]["scores"].items()))
            say("      ratings " + " ".join(f"{k} {v:.2f}" for k, v in res[key]["rating"].items())
                + f" | series MVP {mvp.most_common(3)}")
    OUT["vitality_spirit"] = res


# ------------------------------------------------------------------------------------------- 4/5
def test_calibration(n_bucket, n_pairs):
    W = D.world()
    teams = {t["rank"]: world_team(t) for t in W}
    ranks = sorted(teams)
    say(f"  world: {len(ranks)} mod teams with ERS>0 and 5 starters (ranked by ERS)")
    res = {}
    for mode in ("mod", "orig"):
        rnd = random.Random(3)
        rows = []
        for name, a0, a1, b0, b1, real, games in REAL:
            A = [r for r in ranks if a0 <= r <= a1]
            B = [r for r in ranks if b0 <= r <= b1]
            if not A or not B:
                continue
            won = 0
            disp = 0.0
            for s in range(n_bucket):
                ta, tb = teams[rnd.choice(A)], teams[rnd.choice(B)]
                ms = maps3(rnd)
                if s % 2:
                    r = play_series([tb, ta], {}, ms, 3, f"cal{s}", "2026-11-15", mode=mode, event_id=f"c{s}",
                                    generate_stats=False)
                    won += r["winner"] == 1
                    disp += 1.0 - r["chances"]["series"]
                else:
                    r = play_series([ta, tb], {}, ms, 3, f"cal{s}", "2026-11-15", mode=mode, event_id=f"c{s}",
                                    generate_stats=False)
                    won += r["winner"] == 0
                    disp += r["chances"]["series"]
            rows.append((name, 100.0 * won / n_bucket, 100.0 * disp / n_bucket, real, games))
        res[mode] = rows
    say(f"  {'bucket (Bo3, higher-ranked wins)':34s} {'real':>6s} {'mod sim':>8s} {'mod disp':>8s} "
        f"{'orig sim':>8s} {'orig disp':>9s}")
    err = {"mod": [], "orig": []}
    for i, row in enumerate(res["mod"]):
        o = res["orig"][i]
        say(f"  {row[0]:34s} {row[3]:6.1f} {row[1]:8.1f} {row[2]:8.1f} {o[1]:8.1f} {o[2]:9.1f}   (n real {row[4]})")
        err["mod"].append((row[1] - row[3], row[4]))
        err["orig"].append((o[1] - o[3], row[4]))
    for mode in ("mod", "orig"):
        w = sum(g for _, g in err[mode])
        rmse = math.sqrt(sum(e * e * g for e, g in err[mode]) / w)
        say(f"  [{mode}] games-weighted RMS error vs real: {rmse:.1f} points")
        OUT.setdefault("calibration_rmse", {})[mode] = rmse
    OUT["calibration"] = res

    # ---- star gap / upsets / displayed-chance calibration on random pairs of the world
    say("  single-map win rate of the higher-star five by gap of the TeamSkill slot stars (random world pairs):")
    gap_rows = {}
    for mode in ("mod", "orig"):
        rnd = random.Random(5)
        by = collections.defaultdict(lambda: [0, 0, 0.0])
        up = upx = 0.0
        ns = 0
        cal = collections.defaultdict(lambda: [0, 0.0, 0])
        for s in range(n_pairs):
            ra, rb = rnd.sample(ranks, 2)
            ta, tb = teams[ra], teams[rb]
            r = play_series([ta, tb], {}, maps3(rnd), 3, f"gap{s}", "2026-11-15", mode=mode, event_id=f"g{s}",
                            generate_stats=False)
            g = team_stars(ta) - team_stars(tb)
            for m in r["maps"]:
                b = gap_bucket(g)
                by[b][0] += 1
                by[b][1] += (m["winner"] == 0) == (g >= 0)
                by[b][2] += abs(g)
            p = r["chances"]["series"]
            ns += 1
            under_won = (r["winner"] == 0) == (p < 0.5)
            up += under_won
            upx += min(p, 1 - p)
            k = min(9, int(p * 10))
            cal[k][0] += 1
            cal[k][1] += p
            cal[k][2] += r["winner"] == 0
        rows = []
        for b in sorted(by):
            n, w, gs = by[b]
            lab = f"{GAP_EDGES[b]:.2f}-{GAP_EDGES[b + 1]:.2f}" if b < len(GAP_EDGES) - 2 else f">={GAP_EDGES[b]:.2f}"
            skill_only = 100.0 * min(CAP, chance(15.3 * 4.0 * gs / n))
            rows.append((lab, n, 100.0 * w / n, skill_only))
        gap_rows[mode] = {"by_gap": rows, "upset_rate": up / ns, "upset_expected": upx / ns,
                          "reliability": {f"{k / 10:.1f}": (v[0], v[1] / v[0], v[2] / v[0]) for k, v in
                                          sorted(cal.items())}}
    for i in range(max(len(gap_rows["mod"]["by_gap"]), len(gap_rows["orig"]["by_gap"]))):
        m = gap_rows["mod"]["by_gap"][i] if i < len(gap_rows["mod"]["by_gap"]) else ("", 0, float("nan"), 0)
        o = gap_rows["orig"]["by_gap"][i] if i < len(gap_rows["orig"]["by_gap"]) else ("", 0, float("nan"), 0)
        say(f"    gap {m[0]:>10s} stars: mod {m[2]:5.1f}% (n={m[1]:5d}, skill term alone {m[3]:5.1f}%)   "
            f"orig {o[2]:5.1f}% (n={o[1]:5d})")
    for mode in ("mod", "orig"):
        g = gap_rows[mode]
        say(f"  [{mode}] series upsets (pre-match underdog wins): {100 * g['upset_rate']:.1f}% "
            f"(model expects {100 * g['upset_expected']:.1f}%)")
        say("      displayed series chance vs outcome: " + "  ".join(
            f"{k}:{100 * v[1]:.0f}/{100 * v[2]:.0f}%(n{v[0]})" for k, v in g["reliability"].items()))
    OUT["star_gap"] = gap_rows


# ------------------------------------------------------------------------------------------- 6
def test_stats(n):
    names = [k for k, v in collections.Counter(c["team"] for c in D.cards()).items() if v == 5]
    res = {}
    for mode in ("mod", "orig"):
        T = [card_team(x, "mod" if mode == "mod" else "orig") for x in names]
        rnd = random.Random(1)
        c = collections.Counter()
        rt = []
        roles = collections.defaultdict(list)
        for s in range(n):
            a, b = rnd.sample(range(len(T)), 2)
            r = play_series([T[a], T[b]], {}, maps3(rnd), 3, f"st{s}", "2026-11-15", mode=mode, event_id=f"s{s}",
                            timeline=False)
            role_of = {p["id"]: ("AWP" if p["main_awp"] else "IGL" if p["is_igl"] else p["secondary"] or "rifler")
                       for t in (T[a], T[b]) for p in t["players"]}
            for m in r["maps"]:
                c["maps"] += 1
                c["rounds"] += sum(m["score"])
                for p in m["players"]:
                    R = p["rounds"]
                    c["R"] += R
                    c["k"] += p["kills"]
                    c["d"] += p["deaths"]
                    c["dmg"] += p["damage"]
                    c["hs"] += p["hs"]
                    c["a"] += p["assists"]
                    c["fa"] += p["flash_assists"]
                    c["kast"] += p["kast"] * R / 100.0
                    for x in ("2k", "3k", "4k", "5k"):
                        c[x] += p["multikills"][x]
                    c["mkf"] += (p["multikills"]["2k"] + 4 * p["multikills"]["3k"] + 9 * p["multikills"]["4k"]
                                 + 16 * p["multikills"]["5k"])
                    c["cw"] += p["clutches_won"]
                    c["cl"] += p["clutches_lost"]
                    c["c11w"] += p["clutches"].get("1v1", [0, 0])[0]
                    c["c11"] += sum(p["clutches"].get("1v1", [0, 0]))
                    c["fk"] += p["first_kills"]
                    c["tk"] += p["trade_kills"]
                    c["awp"] += p["awp_kills"]
                    rt.append(p["rating"])
                    roles[role_of[p["id"]]].append(p["rating"])
        R = c["R"]
        team_rounds = c["rounds"] * 2
        res[mode] = {
            "KPR": c["k"] / R, "ADR": c["dmg"] / R, "MK_factor": c["mkf"] / R, "survival": 1 - c["d"] / R,
            "KAST": c["kast"] / R, "HS%": 100 * c["hs"] / c["k"], "APR": c["a"] / R,
            "flash_assist_share": c["fa"] / max(1, c["a"]),
            "rating_mean": S.mean(rt), "rating_sd": S.pstdev(rt), "rating_2plus": sum(x >= 2.0 for x in rt) / len(rt),
            "rating_under_0.5": sum(x < 0.5 for x in rt) / len(rt),
            "2k_per_team_round": c["2k"] / team_rounds, "3k_per_team_round": c["3k"] / team_rounds,
            "4k_per_team_round": c["4k"] / team_rounds, "5k_per_team_round": c["5k"] / team_rounds,
            "clutch_win_rate": c["cw"] / max(1, c["cw"] + c["cl"]), "1v1_win_rate": c["c11w"] / max(1, c["c11"]),
            "clutches_won_per_map": c["cw"] / c["maps"], "trade_kills_per_round": c["tk"] / c["rounds"],
            "awp_kill_share": c["awp"] / c["k"], "rounds_per_map": c["rounds"] / c["maps"],
            "rating_by_role": {k: round(S.mean(v), 3) for k, v in sorted(roles.items())}}
    tgt = {"KPR": 0.654, "ADR": 73.0, "MK_factor": 0.308, "survival": 0.345, "KAST": 0.755, "rating_mean": 1.0,
           "rating_2plus": 1 / 80}
    say(f"  {'stat':26s} {'mod target':>10s} {'mod':>9s} {'orig':>9s}")
    for k in res["mod"]:
        if k == "rating_by_role":
            continue
        t = tgt.get(k)
        say(f"  {k:26s} {('%.4g' % t) if t is not None else '':>10s} {res['mod'][k]:9.4g} {res['orig'][k]:9.4g}")
    for mode in ("mod", "orig"):
        say(f"  [{mode}] mean rating by role: " + " ".join(f"{k} {v:.2f}" for k, v in res[mode]["rating_by_role"].items()))
    OUT["stats"] = res
    OUT["stats_targets"] = tgt


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--quick", action="store_true")
    ap.add_argument("--json")
    a = ap.parse_args(argv)
    k = 0.25 if a.quick else 1.0
    say(f"emquick {VERSION} selftest")
    t0 = time.time()
    say("1. determinism / JSON")
    ok = test_determinism()
    say("2. speed")
    ok &= test_speed(int(120 * k))
    say("3. Vitality vs Spirit (Bo3, random maps from the 7-map pool)")
    test_vit_spirit(int(1000 * k))
    say("4/5. calibration (mod world, ERS ranks)")
    test_calibration(int(1200 * k), int(4000 * k))
    say("6. statistics (card pool, Bo3)")
    test_stats(int(600 * k))
    say(f"done in {time.time() - t0:.0f} s - {'PASS' if ok else 'FAIL'}")
    if a.json:
        json.dump(OUT, open(a.json, "w", encoding="utf-8"), indent=1, default=str)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
