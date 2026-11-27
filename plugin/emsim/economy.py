"""Economy (spec/economy.md, economy_setupbuyqueue.md, economy_buyconfig_defaults.md).

Player money/equipment lives in plain dicts inside the match state:
    {"money", "weapon", "pistol", "items", "armor", "hp", "timeUpSurvived", "role", "secondary"}
"""
from . import data as D

PISTOL_BT, FULL, SEMI, FORCE, ECO = 0, 1, 2, 3, 4
BT_NAMES = ["Pistol", "FullBuy", "SemiBuy", "Force", "Eco"]
BT_BY_NAME = {n: i for i, n in enumerate(BT_NAMES)}
H = 12

NOT_DECISIVE, FOR_ATTACK, FOR_DEFENCE, FOR_BOTH, EXTRA = 0, 1, 2, 3, 4
INT_MAX = 0x7FFFFFFF

R5 = ["ak47", "m4a1_silencer", "m4a1", "galilar", "famas"]
RIFLES = ["ak47", "m4a1_silencer"]
SMGS = ["mp7", "mp9", "mac10"]
AWP = "awp"


# ---------------------------------------------------------------- round number helpers (M §8.5)
def half_number(r):
    """IsNowShouldBeHalfTimeNumber(r) for 1-based round number r."""
    if r == 1:
        return 0
    if r == H + 1:
        return 1
    if r > 2 * H and (r - 2 * H) % 3 == 1:
        return (r - 2 * H) // 3 + 2
    return -1


def is_decisive_round(played, s0, s1, first_team_attacking):
    n = played + 2
    if half_number(n) != -1:
        return FOR_BOTH
    if played > 2 * H - 1:
        return EXTRA
    if s0 == H or s1 == H:
        if first_team_attacking:
            return FOR_DEFENCE if s0 == H else FOR_ATTACK
        return FOR_DEFENCE if s1 == H else FOR_ATTACK
    return NOT_DECISIVE


def is_map_finished(n, s0, s1):
    if n > 2 * H:
        k = abs(n - 2 * H - 1) // 6
        return s0 == H + 3 * k + 4 or s1 == H + 3 * k + 4
    return s0 == H + 1 or s1 == H + 1


# ---------------------------------------------------------------- settlement (economy §1.2/§1.4/§2)
def _clamp_money(v):
    return max(0, min(16000, v))


def settle_round(att, dfn, last_att, last_def, last_result, played, rA, rD):
    """att/dfn: team dicts {"handicap","loseBonus","players":[pdict]} for the NEW round (copied from
    the previous round's end state); last_*: player dicts at the end of the previous round."""
    for side, team, last in ((0, att, last_att), (1, dfn, last_def)):
        for p, lp in zip(team["players"], last):
            p["startRoundMoney"] = lp["money"]
            p["bonus"] = 0
            if lp["hp"] > 0:
                p["weapon"] = lp["weapon"]
                p["pistol"] = lp["pistol"]
                items = list(lp["items"])
                if "c4" in items:
                    items.remove("c4")
                p["items"] = items
                p["armor"] = lp["armor"]
            else:
                p["weapon"] = ""
                p["pistol"] = "glock" if side == 0 else "usp_silencer"
                p["items"] = []
                p["armor"] = 0
    res = last_result
    attack_won = res in (1, 4, 6, 7)
    deadT = sum(1 for lp in last_att if lp["hp"] <= 0)

    def settle(p):
        p["money"] = _clamp_money(p["startRoundMoney"] + p["bonus"])

    def h_win(team, floor, r):
        if played <= 2 * H and team["handicap"] > floor:
            team["handicap"] = max(floor, team["handicap"] - 0.66 * r)
        team["loseBonus"] -= 1
        if team["loseBonus"] <= 0:
            team["loseBonus"] = 0
            if played <= 2 * H:
                team["handicap"] = max(0.75, team["handicap"] - 0.66 * r)

    def h_lose(team, floor, cap, r):
        if played <= 2 * H and team["handicap"] < floor:
            team["handicap"] = floor
        team["loseBonus"] += 1
        if team["loseBonus"] >= 4:
            team["loseBonus"] = 4
            if played <= 2 * H:
                team["handicap"] = min(cap, team["handicap"] + r)

    if not attack_won:
        for p in dfn["players"]:
            p["bonus"] += 3250 + 50 * deadT
            if res == 2:
                p["bonus"] += 250
            settle(p)
        h_win(dfn, 1.1, rD)
        lb = att["loseBonus"]
        for p in att["players"]:
            p["bonus"] += 1400 + 500 * lb
            if res == 2:
                p["bonus"] += 600
            if res == 3 and p.get("timeUpSurvived"):
                p["bonus"] += -1400 - 500 * lb
            settle(p)
        h_lose(att, 1.0, 1.25, rA)
    else:
        for p in att["players"]:
            p["bonus"] += 3250
            if res in (1, 7):
                p["bonus"] += 250
            settle(p)
        h_win(att, 1.0, rA)
        lb = dfn["loseBonus"]
        for p in dfn["players"]:
            p["bonus"] += 1400 + 500 * lb + 50 * deadT
            settle(p)
        h_lose(dfn, 1.1, 1.35, rD)


def half_reset(att, dfn, played):
    money = 800 if played in (0, H) else 10000
    for side, team in ((0, att), (1, dfn)):
        team["loseBonus"] = 1
        for p in team["players"]:
            p["money"] = money
            p["startRoundMoney"] = money
            p["weapon"] = ""
            p["pistol"] = "glock" if side == 0 else "usp_silencer"
            p["items"] = []
            p["armor"] = 0


def equip_value(p):
    return D.cost(p["weapon"]) + D.cost(p["pistol"]) + sum(D.cost(i) for i in p["items"])


def recommend(team, k, played, last_result):
    total = sum(equip_value(p) + p["money"] for p in team["players"])
    last_half_next = half_number(played + 2) != -1
    if total >= 32500:
        return FULL
    if total >= 25000:
        return FULL
    if total >= 17500:
        return SEMI
    if total >= 7500:
        rec = FORCE if last_half_next else ECO
        if total >= 15000:
            rec = FORCE
            def_won = last_result in (2, 3, 5)
            won = def_won if k == 1 else not def_won
            if won:
                rec = SEMI
        return rec
    return FORCE if last_half_next else ECO


# ---------------------------------------------------------------- default BuyConfig (buyconfig_defaults §2)
def default_config(side, bt, decisive, nuke_dust, tac):
    c = {"leftMoneyCap": 0, "mandatoryBuyNumber": [], "mandatoryBuyChance": [],
         "sniperToPick": [], "sniperChance": ([""], 0.0), "sniperRandom": [],
         "riflerToPick": [], "riflerChance": ([""], 0.0), "riflerRandom": [],
         "itemsBuyNumber": [], "itemsBuyChance": [], "consumablesFirst": False, "side": side}
    if side == 0:
        if bt == ECO:
            c.update(leftMoneyCap=0 if decisive else 1650, sniperToPick=list(R5), sniperChance=([], 0.0),
                     sniperRandom=["deagle", "tec9", "p250", "elite"], riflerToPick=list(R5), riflerChance=([], 0.0),
                     riflerRandom=["deagle", "tec9", "p250", "elite"])
        elif bt == FORCE:
            c.update(leftMoneyCap=0, sniperToPick=list(R5), sniperChance=([], 0.0),
                     sniperRandom=["ssg08", "deagle", "galilar"] if nuke_dust else ["deagle", "galilar"],
                     riflerToPick=list(R5), riflerChance=([], 0.0), riflerRandom=["galilar", "deagle", "mac10", "mp7"],
                     itemsBuyChance=[("armor", 1.0)])
        elif bt == SEMI:
            c.update(leftMoneyCap=0 if decisive else 1000, sniperToPick=list(R5), sniperChance=(["ak47", "galilar"], 1.0),
                     riflerToPick=list(R5), riflerChance=(["ak47", "galilar"], 1.0), itemsBuyChance=[("armor", 1.0)])
        elif bt == FULL:
            c.update(leftMoneyCap=0, sniperToPick=list(R5), sniperChance=(["ak47", "galilar"], 1.0),
                     riflerToPick=list(R5), riflerChance=(["ak47", "galilar"], 1.0),
                     itemsBuyChance=[("armor_helmet", 1.0), ("armor", 1.0)])
        else:  # Pistol
            c.update(leftMoneyCap=0, mandatoryBuyChance=[("armor", 0.66)], sniperChance=(["p250"], 0.5),
                     riflerChance=(["p250"], 0.5))
        c["otherPosibleItems"] = ["flashbang", "flashbang", "smokegrenade", "molotov", "hegrenade"]
    else:
        if bt == ECO:
            c.update(leftMoneyCap=0 if decisive else 1650, sniperToPick=list(R5), sniperChance=([], 0.0),
                     sniperRandom=["deagle", "fiveseven", "p250", "elite"], riflerToPick=list(R5),
                     riflerChance=([], 0.0), riflerRandom=["deagle", "fiveseven", "p250", "elite"])
        elif bt == FORCE:
            c.update(leftMoneyCap=0, mandatoryBuyNumber=[("defuser", 1)], sniperToPick=list(R5), sniperChance=([], 0.0),
                     sniperRandom=["ssg08", "deagle", "famas"] if nuke_dust else ["deagle", "famas"],
                     riflerToPick=list(R5), riflerChance=([], 0.0), riflerRandom=["deagle", "mp9", "mp7", "famas"],
                     itemsBuyChance=[("armor", 1.0)])
        elif bt == SEMI:
            c.update(leftMoneyCap=0 if decisive else 1000, mandatoryBuyNumber=[("defuser", 2)], sniperToPick=list(R5),
                     sniperChance=(["m4a1_silencer", "famas"], 1.0), riflerToPick=list(R5),
                     riflerChance=(["m4a1_silencer", "famas"], 1.0), itemsBuyChance=[("armor", 1.0)])
        elif bt == FULL:
            c.update(leftMoneyCap=0, sniperToPick=list(R5), sniperChance=(["m4a1_silencer", "famas"], 1.0),
                     riflerToPick=list(R5), riflerChance=(["m4a1_silencer", "famas"], 1.0),
                     itemsBuyChance=[("armor_helmet", 1.0), ("armor", 1.0), ("defuser", 1.0)])
        else:
            c.update(leftMoneyCap=0, mandatoryBuyNumber=[("defuser", 1)], mandatoryBuyChance=[("armor", 0.66)],
                     sniperChance=(["p250"], 0.5), riflerChance=(["p250"], 0.5))
        c["otherPosibleItems"] = ["flashbang", "flashbang", "smokegrenade", "incgrenade", "hegrenade"]
    if tac is not None and ("basic_t_zeroBuy" in tac.get("basicRules", []) or "basic_ct_zeroBuy" in tac.get("basicRules", [])):
        c["leftMoneyCap"] = INT_MAX
    return c


def _sort_unstable(lst, key_cmp):
    """List<int>.Sort(Comparison) for small n (.NET ArraySortHelper IntroSort small cases):
    n==2 SwapIfGreater(0,1); n==3 (0,1),(0,2),(1,2); otherwise insertion sort [推测]."""
    n = len(lst)

    def swap_if_greater(i, j):
        if key_cmp(lst[i], lst[j]) > 0:
            lst[i], lst[j] = lst[j], lst[i]
    if n < 2:
        return
    if n == 2:
        swap_if_greater(0, 1); return
    if n == 3:
        swap_if_greater(0, 1); swap_if_greater(0, 2); swap_if_greater(1, 2); return
    for i in range(n - 1):
        t = lst[i + 1]
        j = i
        while j >= 0 and key_cmp(t, lst[j]) < 0:
            lst[j + 1] = lst[j]
            j -= 1
        lst[j + 1] = t


def _cmp(a, b):
    return (a > b) - (a < b)


# ---------------------------------------------------------------- SetupBuyQueue (economy_setupbuyqueue §3)
def setup_buy_queue(teams_pd, buy_types, configs_null, cfgs, rng, second_round_of_half, nuke_dust,
                    prev_winner, player_team, tactics):
    """teams_pd: [attack players, defence players] (pdicts with 'currentRole','secondary','id'...);
    sets queues on each pdict.  rng: SimulationMod.isolatedSimRandom.  prev_winner / player_team:
    team indices (0 attack,1 defence of THIS round) or None."""
    # role normalisation (economy §5.1)
    for side in (0, 1):
        P = teams_pd[side]
        tac = tactics[side]
        rules = tac.get("basicRules", []) if tac else []
        max_snipers = 1
        if "basic_t_2Snipers" in rules or "basic_ct_2Snipers" in rules:
            max_snipers = 2
        if "basic_t_noSnipers" in rules or "basic_ct_noSnipers" in rules:
            max_snipers = 0
        n_sn = 0
        for p in P:
            p["currentRole"] = p["role"]
            if p["currentRole"] == "sniper":
                if n_sn >= max_snipers:
                    p["currentRole"] = "rifler"
                else:
                    n_sn += 1
        if n_sn < max_snipers:
            for p in P:
                if n_sn >= max_snipers:
                    break
                if p["currentRole"] != "sniper" and p.get("secondary") == "sniper":
                    p["currentRole"] = "sniper"; n_sn += 1
            for p in P:
                if n_sn >= max_snipers:
                    break
                if p["currentRole"] != "sniper":
                    p["currentRole"] = "sniper"; n_sn += 1
        for p in P:
            p["queuedDrop"] = []; p["queuedBuyDrop"] = []; p["queuedBuyLoadout"] = []; p["queuedReceiveDrop"] = []

    for side in (0, 1):
        P = teams_pd[side]
        cfg = cfgs[side]
        n = len(P)
        bt = buy_types[side]
        cnull = configs_null[side]
        money = [0] * n
        weapons = [None] * n
        pistols = [None] * n
        dropped = []
        if second_round_of_half and cnull and bt != PISTOL_BT and cfg["leftMoneyCap"] != INT_MAX and prev_winner == side:
            plan = (player_team != side) if bt == ECO else True
        else:
            plan = False
        plan_full = cnull and bt != PISTOL_BT and (bt != ECO or plan)
        reserve = 0 if plan else cfg["leftMoneyCap"]
        upgraded = [False] * n
        glimit = [4] * n
        for i in range(n):
            money[i] = P[i]["money"] - reserve
            weapons[i] = P[i]["weapon"]
            pistols[i] = P[i]["pistol"]
        state = {"cheapest": 200}

        def has_helmet(i):
            return "armor_helmet" in P[i]["items"]

        def helmet_covers_vest(i, key):
            if key in ("armor", "helmet") and P[i]["armor"] >= 80:
                return has_helmet(i)
            return False

        def armour_to_queue(i, key):
            if key == "armor_helmet" and has_helmet(i):
                return "armor"
            return key

        def needed_armour(i, wh):
            hh = has_helmet(i) if wh else False
            if P[i]["armor"] >= 80:
                return "helmet" if (wh and not hh) else ""
            return "armor_helmet" if (wh and not hh) else "armor"

        def kit_reserve(i, gun_after):
            wh = plan or (gun_after not in SMGS)
            a = needed_armour(i, wh)
            return (0 if a == "" else D.cost(a)) + 2 * state["cheapest"]

        def try_gun_armour(i, gun, wh):
            gc = 0 if gun == "" else D.cost(gun)
            arm = needed_armour(i, wh)
            ac = 0 if arm == "" else D.cost(arm)
            if money[i] < ac + gc:
                return False
            if arm != "":
                P[i]["queuedBuyLoadout"].append(arm); money[i] -= ac
            if gun != "":
                if weapons[i] != "":
                    P[i]["queuedDrop"].append(weapons[i]); dropped.append(weapons[i])
                P[i]["queuedBuyLoadout"].append(gun); money[i] -= gc; weapons[i] = gun
            return True

        def buy_item(i, item, armour_check_plain):
            if item in P[i]["items"] or helmet_covers_vest(i, item):
                if "armor" not in item:
                    return
                if P[i]["armor"] >= 80:
                    return
                q = armour_to_queue(i, item)
                if money[i] < D.cost(q):
                    return
                P[i]["queuedBuyLoadout"].append(q); money[i] -= D.cost(q)
                return
            if item == "armor_helmet" and P[i]["armor"] == 100 and money[i] >= D.cost("helmet"):
                P[i]["queuedBuyLoadout"].append("helmet"); money[i] -= D.cost("helmet")
                return
            if money[i] < D.cost(item):
                return
            if armour_check_plain and "armor" in item and P[i]["armor"] >= 80:
                return
            P[i]["queuedBuyLoadout"].append(item); money[i] -= D.cost(item)

        def armour_prefilter(i, item):
            if "armor" in item:
                if any("armor" in q for q in P[i]["queuedBuyLoadout"]):
                    return False
                if any("helmet" in q for q in P[i]["queuedBuyLoadout"]):
                    return False
            return True

        def consumables(limit_of):
            for i in range(n):
                gcount = 0
                pool = list(cfg["otherPosibleItems"])
                for it in P[i]["items"]:
                    if D.itype(it) == D.GRENADE:
                        gcount += 1
                    if it in pool:
                        pool.remove(it)
                lim = limit_of(i)
                if gcount < lim:
                    for _ in range(lim - gcount):
                        if not pool:
                            break
                        r = rng.Next(0, len(pool))
                        it = pool[r]
                        if money[i] >= D.cost(it):
                            P[i]["queuedBuyLoadout"].append(it); money[i] -= D.cost(it)
                            pool.pop(r)

        # 3.2 mandatoryBuyNumber
        for item, number in cfg["mandatoryBuyNumber"]:
            lst = list(range(n))
            k = 0
            while k < n - number:
                lst.pop(rng.Next(0, len(lst)))
                k += 1
            for i in range(n):
                if i in lst:
                    buy_item(i, item, True)
        # 3.3 mandatoryBuyChance
        for i in range(n):
            for item, chance in cfg["mandatoryBuyChance"]:
                r = rng.f()
                if chance > r:
                    buy_item(i, item, False)
        # 3.4 consumables first
        if cfg["consumablesFirst"]:
            consumables(lambda i: 4)
        # 3.5 AWP handling
        for i in range(n):
            if P[i]["currentRole"] != "sniper" and weapons[i] == AWP:
                P[i]["queuedDrop"].append(AWP); dropped.append(AWP); weapons[i] = ""
        for i in range(n):
            if P[i]["currentRole"] == "sniper" and weapons[i] != AWP and AWP in dropped:
                if weapons[i] != "":
                    P[i]["queuedDrop"].append(weapons[i]); dropped.append(weapons[i])
                dropped.remove(AWP); P[i]["queuedReceiveDrop"].append(AWP); weapons[i] = AWP
                break
        ch = INT_MAX
        for it in cfg["otherPosibleItems"]:
            ch = min(ch, D.cost(it))
        state["cheapest"] = 200 if ch == INT_MAX else ch
        missing = 0
        awp_cost = D.cost(AWP)
        for i in range(n):
            if P[i]["currentRole"] == "sniper" and weapons[i] != AWP:
                if money[i] < awp_cost + kit_reserve(i, AWP):
                    missing += 1
                    continue
                if weapons[i] != "":
                    P[i]["queuedDrop"].append(weapons[i]); dropped.append(weapons[i])
                money[i] -= awp_cost; P[i]["queuedBuyLoadout"].append(AWP); weapons[i] = AWP
        if missing > 0:
            donors = []
            for i in range(n):
                gun = weapons[i] if weapons[i] != "" else RIFLES[cfg["side"]]
                gc = 0 if weapons[i] != "" else D.cost(gun)
                if money[i] >= kit_reserve(i, gun) + gc + awp_cost:
                    donors.append(i)

            def b15(a, b):
                aS = P[a]["currentRole"] == "sniper"; bS = P[b]["currentRole"] == "sniper"
                if aS == bS:
                    return _cmp(money[a], money[b])
                return 1 if aS else -1
            _sort_unstable(donors, b15)
            for d_ in donors:
                money[d_] -= awp_cost
                P[d_]["queuedBuyDrop"].append(AWP); dropped.append(AWP)
                missing -= 1
                if missing == 0:
                    break
            if missing > 0:
                for i in range(n):
                    if P[i]["currentRole"] == "sniper" and weapons[i] != AWP and money[i] >= awp_cost:
                        if weapons[i] != "":
                            P[i]["queuedDrop"].append(weapons[i]); dropped.append(weapons[i])
                        money[i] -= awp_cost; P[i]["queuedBuyLoadout"].append(AWP); weapons[i] = AWP
                        missing -= 1
                        if missing == 0:
                            break
        # 3.6 distribute dropped AWPs / rifles
        for i in range(n):
            w = weapons[i]
            if P[i]["currentRole"] != "sniper":
                if w in RIFLES:
                    continue
                for r in RIFLES:
                    if r in dropped:
                        if w != "":
                            P[i]["queuedDrop"].append(w); dropped.append(w)
                        dropped.remove(r); P[i]["queuedReceiveDrop"].append(r); weapons[i] = r
                        break
            else:
                if w == AWP:
                    continue
                if AWP in dropped:
                    if w != "":
                        P[i]["queuedDrop"].append(w); dropped.append(w)
                    dropped.remove(AWP); P[i]["queuedReceiveDrop"].append(AWP); weapons[i] = AWP
                else:
                    for r in RIFLES:
                        if r in dropped:
                            if w != "":
                                P[i]["queuedDrop"].append(w); dropped.append(w)
                            dropped.remove(r); P[i]["queuedReceiveDrop"].append(r); weapons[i] = r
                            P[i]["currentRole"] = "rifler"
                            break
        # 3.7 main gun plan
        if plan_full:
            LADDER = ["ak47", "galilar", "mp7", "mac10"] if cfg["side"] == 0 else ["m4a1_silencer", "famas", "mp7", "mp9"]
            start_idx = 1 if (bt == FORCE and not plan) else 0
            poorest2 = []
            if plan:
                riflers = [i for i in range(n) if P[i]["currentRole"] != "sniper"]
                _sort_unstable(riflers, lambda a, b: _cmp(money[a], money[b]))
                poorest2 = riflers[:2]
            for i in range(n):
                sniper_no_awp = P[i]["currentRole"] == "sniper" and weapons[i] != AWP
                upgraded[i] = True
                start = start_idx
                if sniper_no_awp or (plan and i not in poorest2):
                    start = 2
                bought = False
                if weapons[i] != "":
                    cur = D.cost(weapons[i])
                    k = start
                    while k < 4 and not bought:
                        g = LADDER[k]
                        if D.cost(g) <= cur:
                            break
                        if k < 2 or plan:
                            bought = try_gun_armour(i, g, True) or try_gun_armour(i, g, False)
                        else:
                            bought = try_gun_armour(i, g, False)
                        k += 1
                    if not bought:
                        if plan:
                            wh = True
                        elif sniper_no_awp:
                            wh = False
                        else:
                            wh = weapons[i] not in SMGS
                        if not try_gun_armour(i, "", wh):
                            try_gun_armour(i, "", False)
                else:
                    if nuke_dust and sniper_no_awp:
                        if plan:
                            bought = try_gun_armour(i, "ssg08", True) or try_gun_armour(i, "ssg08", False)
                        else:
                            bought = try_gun_armour(i, "ssg08", False)
                    k = start
                    while k < 4 and not bought:
                        g = LADDER[k]
                        if k < 2 or plan:
                            bought = try_gun_armour(i, g, True) or try_gun_armour(i, g, False)
                        else:
                            bought = try_gun_armour(i, g, False)
                        k += 1
                    if not bought:
                        try_gun_armour(i, "", False)
                if sniper_no_awp and (weapons[i] == "" or weapons[i] in SMGS):
                    glimit[i] = 2
                    money[i] += -1500
        # 3.8 riflers without rifle
        cnt = 0
        for i in range(n):
            if P[i]["currentRole"] == "rifler":
                if upgraded[i]:
                    if weapons[i] == "":
                        cnt += 1
                    continue
                if weapons[i] in RIFLES:
                    continue
                rifle = RIFLES[cfg["side"]]
                if money[i] < D.cost(rifle):
                    cnt += 1
                    continue
                if weapons[i] != "":
                    P[i]["queuedDrop"].append(weapons[i]); dropped.append(weapons[i])
                money[i] -= D.cost(rifle); P[i]["queuedBuyLoadout"].append(rifle); weapons[i] = rifle
        if cnt > 0:
            for i in range(n):
                rifle = RIFLES[cfg["side"]]
                if money[i] < D.cost(rifle):
                    continue
                money[i] -= D.cost(rifle)
                P[i]["queuedBuyDrop"].append(rifle); dropped.append(rifle)
                cnt -= 1
                if cnt == 0:
                    break
        # 3.9 second distribution
        for i in range(n):
            w = weapons[i]
            if w != AWP and w not in RIFLES:
                for r in RIFLES:
                    if r in dropped:
                        if w != "":
                            P[i]["queuedDrop"].append(w); dropped.append(w)
                        dropped.remove(r); P[i]["queuedReceiveDrop"].append(r); weapons[i] = r
                        P[i]["currentRole"] = "rifler"
                        break

        # 3.10 alternative weapons
        def buy_alt(i, w):
            if D.itype(w) != D.PISTOL:
                if weapons[i] != "":
                    P[i]["queuedDrop"].append(weapons[i]); dropped.append(weapons[i])
                weapons[i] = w
            else:
                pistols[i] = w
            money[i] -= D.cost(w); P[i]["queuedBuyLoadout"].append(w)

        for i in range(n):
            if P[i]["currentRole"] != "sniper":
                if weapons[i] in RIFLES:
                    continue
                to_pick, chance_kv, rnd_list = cfg["riflerToPick"], cfg["riflerChance"], cfg["riflerRandom"]
            else:
                if weapons[i] == AWP:
                    continue
                to_pick, chance_kv, rnd_list = cfg["sniperToPick"], cfg["sniperChance"], cfg["sniperRandom"]
            if not upgraded[i]:
                done = False
                for w in to_pick:
                    if w in dropped:
                        if weapons[i] != "":
                            P[i]["queuedDrop"].append(weapons[i]); dropped.append(weapons[i])
                        dropped.remove(w); P[i]["queuedReceiveDrop"].append(w); weapons[i] = w
                        done = True
                        break
                if not done:
                    r = rng.f()
                    if chance_kv[1] > r:
                        for w in chance_kv[0]:
                            if w and money[i] >= D.cost(w):
                                buy_alt(i, w); done = True
                                break
                    if not done:
                        lst = list(rnd_list)
                        k = len(lst) - 1
                        while k > 0:
                            j = rng.Next(0, k + 1)
                            a = lst[j]; b = lst[k]; lst[k] = a; lst[j] = b
                            k -= 1
                        for w in lst:
                            if money[i] >= D.cost(w):
                                buy_alt(i, w)
                                break
            if weapons[i] == "" and dropped:
                r = rng.Next(0, len(dropped))
                w = dropped[r]
                dropped.remove(w)
                P[i]["queuedReceiveDrop"].append(w); weapons[i] = w
        # 3.11 pistol upgrade
        if plan_full:
            PL = ["deagle", "tec9" if cfg["side"] == 0 else "fiveseven", "p250", "elite"]
            for i in range(n):
                if not upgraded[i] or weapons[i] != "":
                    continue
                cur = 0 if pistols[i] == "" else D.cost(pistols[i])
                for p_ in PL:
                    c = D.cost(p_)
                    if c <= cur:
                        break
                    if money[i] < c:
                        continue
                    P[i]["queuedBuyLoadout"].append(p_); money[i] -= c; pistols[i] = p_
                    break
        # 3.12 itemsBuyNumber
        for item, number in cfg["itemsBuyNumber"]:
            lst = list(range(n))
            k = 0
            while k < n - number:
                lst.pop(rng.Next(0, len(lst)))
                k += 1
            for i in range(n):
                if i in lst and armour_prefilter(i, item):
                    buy_item(i, item, False)
        # 3.13 itemsBuyChance
        for i in range(n):
            for item, chance in cfg["itemsBuyChance"]:
                r = rng.f()
                if chance > r and armour_prefilter(i, item):
                    buy_item(i, item, False)
        # 3.14 late consumables
        if not cfg["consumablesFirst"]:
            consumables(lambda i: glimit[i])


_PRIO = {"armor_helmet": 0, "armor": 0, "c4": 1, "defuser": 2, "hegrenade": 3, "flashbang": 4, "smokegrenade": 5,
         "molotov": 6, "incgrenade": 6, "decoy": 7}


def sort_items(items):
    """SortItemsByPriority [推测 order: armour, c4, defuser, grenades]; stable."""
    return sorted(items, key=lambda x: _PRIO.get(x, 9))


def execute_buys(players):
    """SimulateBuys / BuyWithDelay, executed synchronously in the order
    drop -> buyAndDrop -> buy -> takeDrop (economy §6)."""
    for p in players:
        for it in p["queuedDrop"]:
            if p["weapon"] == it:
                p["weapon"] = ""
            if p["pistol"] == it:
                p["pistol"] = ""
            if it in p["items"]:
                p["items"].remove(it)
    for p in players:
        for it in p["queuedBuyDrop"]:
            p["money"] -= D.cost(it)
    for p in players:
        for it in p["queuedBuyLoadout"]:
            p["money"] -= D.cost(it)
            _receive(p, it)
    for p in players:
        for it in p["queuedReceiveDrop"]:
            _receive(p, it)


def _receive(p, it):
    t = D.itype(it)
    if t in (D.RIFLE, D.SCOPED):
        p["weapon"] = it
    elif t == D.PISTOL:
        p["pistol"] = it
    else:
        had_ah = False
        if t == D.ARMOR:
            if it == "armor":
                had_ah = "armor_helmet" in p["items"]
            if "armor" in p["items"]:
                p["items"].remove("armor")
            if "armor_helmet" in p["items"]:
                p["items"].remove("armor_helmet")
            if it != "helmet":
                p["armor"] = 100
        if it == "helmet" or had_ah:
            p["items"].insert(0, "armor_helmet")
        else:
            p["items"].insert(0, it)
    p["items"] = sort_items(p["items"])
