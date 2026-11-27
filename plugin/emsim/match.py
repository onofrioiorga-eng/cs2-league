"""Public match API (see ENGINE_CONTRACT.md).

Round flow per play_round (SimulationMod.DoNextRound -> StartNextRound -> SimManager):
  rngs   : h = sha256(f"{seed}|{map}|{round}"); simRng = Random(h[0:4]) plays the role of
           SimulationMod.isolatedSimRandom for this round (RoundData.seed = simRng.Next(0,1e7) first,
           then handicap rA/rD, then SetupBuyQueue); uiRng = Random(h[4:8]) replaces the unseeded
           UnityEngine.Random used for the 34% tactic re-draw.  The round itself runs on
           Random(RoundData.seed) and the per-player chain (spec/movement.md §9.1).
  state  : JSON-serialisable; tstate[i] = SimulationMod.teams[i] (handicap, loseBonus, iglModifier,
           mapModifier), pstate[i][j] = end-of-round PlayerData economy fields.
  frames : x/y are normalised with the same transform as map_layout() (u,v in 0..1).
"""
import copy
import hashlib

from . import data as D
from . import economy as E
from . import sim as S
from .geom import get_los
from .nav import get_nav
from .rng import NetRandom

VERSION = "6.0.0"
MAPS = D.MAPS
ATTR_NAMES = ("Skill", "Awp", "Rifle", "Pistol", "Grenades", "Creativity", "Clutch", "Tactic", "Leader", "Teamwork",
              "Morale", "Conflict", "Productivity", "StressResistance", "Loyalty", "Reaction", "Eyesight", "Immunity",
              "Strength", "Endurance")
MAP_ALIASES = {"dust2": "dust", "de_dust2": "dust"}

RESULT_TO_WINNER_ATTACK = {1: True, 4: True, 6: True, 7: True, 2: False, 3: False, 5: False}


def _map_id(name):
    n = str(name).strip().lower()
    n = MAP_ALIASES.get(n, n)
    if n.startswith("de_"):
        n = n[3:]
    if n not in MAPS:
        raise ValueError(f"unknown map {name!r}")
    return n


# ---------------------------------------------------------------- skills (C §1)
def _eff(attrs, name, mult):
    v = float(attrs.get(name, 0.0) or 0.0)
    if mult == 1:
        return v
    return min(20.0, max(0.0, v * mult))


def skills(attrs, mult=1.0):
    """GetSkillFloat for the six sim skills."""
    if attrs is None:
        S_, AWP, RIF, PIS, GRE, CRE, CLU, TAC, REA, EYE = (0.0,) * 10
    else:
        S_, AWP, RIF, PIS, GRE, CRE, CLU, TAC, REA, EYE = (
            _eff(attrs, a, mult) for a in ("Skill", "Awp", "Rifle", "Pistol", "Grenades", "Creativity", "Clutch",
                                           "Tactic", "Reaction", "Eyesight"))
    avg = (S_ + AWP + RIF + PIS + GRE + CRE + CLU + TAC + REA + EYE) / 10

    def sq(x):
        x = 0.0 if x < 0 else (1.0 if x > 1 else x)
        return x * x
    return {
        "reactionTime": 0.85 - 0.65 * sq((REA + avg + 2 * AWP + 0.5 * (EYE + RIF) + TAC) / 120),
        "reactionSpeed": 3.0 + 8.0 * sq(((RIF + AWP + EYE) / 3 + REA + avg) / 60),
        "aimAccuracy": 0.70 + 0.33 * sq((2 * avg + RIF + AWP) / 80),
        "pistolMastery": 0.80 + 0.70 * sq((2 * PIS + avg + CRE) / 80),
        "scopedMastery": 0.70 + 0.90 * sq((3 * AWP + avg + TAC) / 100),
        "clutchMastery": 0.80 + 1.00 * sq((2 * CLU + avg + CRE + TAC) / 100),
    }


def _norm_role(role):
    r = (role or "rifler").strip().lower()
    if r in ("sniper", "awper", "awp"):
        return "sniper"
    return "rifler"


# ---------------------------------------------------------------- public API
# DataPlayer.GetEffectiveAttribute @0xDE0CF0 [确定]:
#   eff = clamp((Attributes.GetValue(a) [+ shop bonus, user team only]) * Mental.mult * Physical.mult, 0, 20)
# MentalStatusExtensions.GetPerformanceMultiplier @0xB03390, PhysicalStatusExtensions... @0xB04670.
MENTAL_MULT = {"crushed": 0.6, "burnout": 0.7, "irritated": 0.8, "depressed": 0.75, "nervous": 0.9,
               "focused": 1.0, "calm": 1.0, "happy": 1.03, "motivated": 1.06, "charged": 1.1}
MENTAL_ENUM = ("crushed", "burnout", "irritated", "depressed", "nervous", "focused", "calm", "happy", "motivated",
               "charged")
PHYSICAL_MULT = {"injured": 0.1, "sick": 0.25, "vacation": 0.6, "onevent": 0.8, "active": 1.0}
PHYSICAL_ENUM = ("injured", "sick", "vacation", "onevent", "active")


def status_mult(mental=None, physical=None):
    """Mental x physical performance multiplier.  Accepts enum names (case-insensitive) or the save's int enum."""
    def look(v, table, enum):
        if v is None or v == "":
            return 1.0
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            iv = int(v)
            return table[enum[iv]] if 0 <= iv < len(enum) else 1.0
        return table.get(str(v).strip().lower().replace(" ", ""), 1.0)
    return look(mental, MENTAL_MULT, MENTAL_ENUM) * look(physical, PHYSICAL_MULT, PHYSICAL_ENUM)


def effective_attributes(attrs, perf=1.0):
    """GetEffectiveAttribute for all attributes (no shop bonus)."""
    if perf == 1.0:
        return attrs
    return {k: (min(20.0, max(0.0, v * perf)) if isinstance(v, (int, float)) else v) for k, v in attrs.items()}


def new_player(pid, nick, attributes, role="rifler", secondary_role="", is_igl=False, mental_status=None,
               physical_status=None):
    attrs = {k: float(attributes.get(k, 0.0) or 0.0) for k in ATTR_NAMES}
    r = (role or "rifler").strip().lower()
    sec = (secondary_role or "").strip().lower()
    if r in ("lurker", "support") and not sec:
        sec = r
    if r == "igl":
        is_igl = True
    if sec in ("awper", "awp"):
        sec = "sniper"
    return {"id": str(pid), "nick": str(nick), "attributes": attrs, "role": _norm_role(r), "role_raw": r,
            "secondary": sec, "is_igl": bool(is_igl), "perf": status_mult(mental_status, physical_status)}


def _map_modifier(v):
    """map_mastery -> TeamData.mapModifier.  |v| <= 1 is taken as the modifier itself; larger values
    are treated as MapTrainingEngine map strength (0..100): (v-75)/100*0.5 [推测 interface]."""
    v = float(v or 0.0)
    if abs(v) <= 1.0:
        return v
    return (v - 75.0) / 100.0 * 0.5


def _igl_modifier(player, home_mult, rules):
    attrs = effective_attributes(player["attributes"], player.get("perf", 1.0))
    if rules.get("igl_rating") == "composite_v1":
        weights = (("Leader", 45), ("Tactic", 35), ("Teamwork", 10), ("Creativity", 5), ("Grenades", 5))
        score = sum(weight * _eff(attrs, key, home_mult) for key, weight in weights) / 100.0
        score = 15.0 + 1.2 * (score - 15.0)
    else:
        score = _eff(attrs, "Leader", home_mult)
    return 0.3 * min(1.0, max(0.0, score / 20.0))


def new_match(map_name, teams, seed, first_attack=0, home_mult=(1.0, 1.0), map_mastery=(0, 0), rules=None):
    m = _map_id(map_name)
    rules = dict(rules or {})
    if len(teams) != 2:
        raise ValueError("need two teams")
    st_teams = []
    tstate = []
    pstate = []
    for t, team in enumerate(teams):
        pl = [copy.deepcopy(p) for p in team["players"]]
        if len(pl) != 5:
            raise ValueError("each team needs 5 players")
        st_teams.append({"id": str(team.get("id", t)), "name": str(team.get("name", f"team{t}")), "players": pl})
        mult = float(home_mult[t])
        igl = 0.0
        for p in pl:
            if p.get("is_igl"):
                igl = _igl_modifier(p, mult, rules)
        tstate.append({"handicap": 1.0, "loseBonus": 1, "igl": igl, "mapmod": _map_modifier(map_mastery[t])})
        pstate.append([{"money": 800, "weapon": "", "pistol": "", "items": [], "armor": 0, "hp": 100,
                        "timeUpSurvived": False} for _ in pl])
    stats = [[{"kills": 0, "deaths": 0, "assists": 0, "flash_assists": 0, "damage": 0, "hs": 0, "first_kills": 0,
               "first_deaths": 0, "plants": 0, "defuses": 0, "clutches": 0} for _ in range(5)] for _ in range(2)]
    get_nav(m, D.map_json(m)); get_los(m)          # warm the per-process caches (static data)
    return {"version": VERSION, "map": m, "seed": str(seed), "first_attack": int(first_attack), "rules": rules,
            "home_mult": [float(home_mult[0]), float(home_mult[1])], "teams": st_teams, "tstate": tstate,
            "pstate": pstate, "round": 0, "score": [0, 0], "last_result": None, "last_attack": None,
            "last_winner": None, "history": [], "stats": stats, "winner": None}


def _round_rngs(state, r):
    h = hashlib.sha256(f"{state['seed']}|{state['map']}|{r}".encode("utf-8")).digest()
    s1 = int.from_bytes(h[0:4], "little") & 0x7FFFFFFF
    s2 = int.from_bytes(h[4:8], "little") & 0x7FFFFFFF
    return NetRandom(s1), NetRandom(s2)


def attack_team_for_round(state, r):
    first_attack = state["first_attack"]
    if r <= 2 * E.H:
        return first_attack if r <= E.H else 1 - first_attack

    # Each overtime starts on the previous round's sides and swaps at its midpoint.
    overtime, round_in_overtime = divmod(r - 2 * E.H - 1, 6)
    opening_attacker = 1 - first_attack if overtime % 2 == 0 else first_attack
    return opening_attacker if round_in_overtime < 3 else 1 - opening_attacker


def play_round(state, orders=(None, None), record_frames=True):
    if state.get("winner") is not None:
        raise RuntimeError("map already finished")
    m = state["map"]
    mj = D.map_json(m)
    nav = get_nav(m, mj)
    los = get_los(m)
    r = state["round"] + 1
    played = r - 1
    att_i = attack_team_for_round(state, r)
    def_i = 1 - att_i
    sim_rng, ui_rng = _round_rngs(state, r)
    round_seed = sim_rng.Next(0, 10_000_000)
    s0, s1 = state["score"]
    decisive = E.is_decisive_round(played, s0, s1, att_i == 0)
    ts = state["tstate"]
    # ---- DoNextRound: build the new round's TeamData
    att = {"handicap": ts[att_i]["handicap"], "loseBonus": ts[att_i]["loseBonus"],
           "players": [dict(p, items=list(p["items"])) for p in state["pstate"][att_i]]}
    dfn = {"handicap": ts[def_i]["handicap"], "loseBonus": ts[def_i]["loseBonus"],
           "players": [dict(p, items=list(p["items"])) for p in state["pstate"][def_i]]}
    hn = E.half_number(r)
    if hn != -1:
        ts[0]["loseBonus"] = ts[1]["loseBonus"] = 1
        if played > 2 * E.H:
            # original quirk: fixed teams[0] -> attack, teams[1] -> defence (economy §8.5)
            att["handicap"] = ts[0]["handicap"]
            dfn["handicap"] = ts[1]["handicap"]
        else:
            ts[0]["handicap"] = ts[1]["handicap"] = 1.0
            att["handicap"] = dfn["handicap"] = 1.0
        E.half_reset(att, dfn, played)
    else:
        rA = sim_rng.range_f(0.03, 0.12)
        rD = sim_rng.range_f(0.06, 0.12)
        last_att = state["pstate"][state["last_attack"]]
        last_def = state["pstate"][1 - state["last_attack"]]
        # TeamData of the new round is indexed by side of the NEW round, the last round's player data by
        # side of the last round: the players array belongs to the team, so map by team identity.
        la = state["pstate"][att_i]; ld = state["pstate"][def_i]
        E.settle_round(att, dfn, la, ld, state["last_result"], played, rA, rD)
        # deadT / attack_won refer to the LAST round's sides
        del last_att, last_def
    ts[att_i]["handicap"] = att["handicap"]; ts[att_i]["loseBonus"] = att["loseBonus"]
    ts[def_i]["handicap"] = dfn["handicap"]; ts[def_i]["loseBonus"] = dfn["loseBonus"]
    for team in (att, dfn):
        for p in team["players"]:
            p["hp"] = 100
    # ---- buy type recommendation
    rec = [E.recommend(att, 0, played, state["last_result"]), E.recommend(dfn, 1, played, state["last_result"])]
    orders = list(orders) if orders else [None, None]
    while len(orders) < 2:
        orders.append(None)
    ord_by_side = [orders[att_i], orders[def_i]]
    if hn != -1 and r <= 2 * E.H:
        bts = [E.PISTOL_BT, E.PISTOL_BT]
    else:
        bts = []
        for side in (0, 1):
            o = ord_by_side[side]
            if o and o.get("buy"):
                bts.append(E.BT_BY_NAME[o["buy"]])
            else:
                b = rec[side]
                ai_dec = (decisive in (E.FOR_ATTACK, E.FOR_BOTH)) if side == 0 else (decisive in (E.FOR_DEFENCE, E.FOR_BOTH))
                # Eco->Force on a decisive round is applied to the AI side only.  SimulationMod.StartNextRoundFromUi
                # @0x702ED0: 0x702F4F-0x702F62 upgrades recommendedAttackBuyType (+0x9C) only when the player
                # defends, 0x702FB5-0x702FC8 upgrades recommendedDefenceBuyType (+0xA0) only when the player
                # attacks; the player's own buy is SimUi's selection (+0x340), whose default is the plain
                # recommendation (SimUi.ShowNextRoundTactics @0x6EBF70).  So a player team (orders[ti] given,
                # "buy" left None) keeps the recommended Eco.
                if o is not None:
                    ai_dec = False
                if ai_dec and b == E.ECO:
                    b = E.FORCE
                bts.append(b)
    # ---- tactics (UnityEngine.Random in the original -> ui_rng)
    tacs = []
    for side in (0, 1):
        o = ord_by_side[side]
        tid = (o.get("tactic") if o else None) or "default"
        if tid == "default" and ui_rng.f() > 0.66:
            L = D.get_tactics(m, side, bts[side], True)
            if L:
                tid = L[ui_rng.Next(0, len(L))]["id"]
        tac = D.tactic_by_id(tid)
        if tac is not None and tac.get("map") != m:
            tac = None
        tacs.append(tac)
    # ---- SetupBuyQueue
    players_pd = [att["players"], dfn["players"]]
    for side, ti in ((0, att_i), (1, def_i)):
        for j, p in enumerate(players_pd[side]):
            sp = state["teams"][ti]["players"][j]
            p["role"] = sp["role"]; p["secondary"] = sp.get("secondary", ""); p["id"] = sp["id"]
    att_dec = decisive in (E.FOR_ATTACK, E.FOR_BOTH)
    def_dec = decisive in (E.FOR_DEFENCE, E.FOR_BOTH)
    nuke_dust = m in ("nuke", "dust")
    cfgs = []
    cnull = []
    for side in (0, 1):
        tac = tacs[side]
        cb = tac.get("customBuyConfig") if tac else None
        if cb:
            cfgs.append(cb); cnull.append(False)
        else:
            cfgs.append(E.default_config(side, bts[side], att_dec if side == 0 else def_dec, nuke_dust, tac))
            cnull.append(True)
    second_round = E.half_number(r - 1) != -1
    prev_w = state.get("last_winner")
    prev_winner_side = None if prev_w is None else (0 if prev_w == att_i else 1)
    player_team_side = None
    for side, ti in ((0, att_i), (1, def_i)):
        if orders[ti] is not None and player_team_side is None:
            player_team_side = side
    E.setup_buy_queue(players_pd, bts, cnull, cfgs, sim_rng, second_round, nuke_dust, prev_winner_side,
                      player_team_side, tacs)
    buy_events = []
    for side, ti in ((0, att_i), (1, def_i)):
        for j, p in enumerate(players_pd[side]):
            bought = list(p["queuedBuyLoadout"]) + [f"{x}>drop" for x in p["queuedBuyDrop"]]
            if bought or p["queuedReceiveDrop"]:
                buy_events.append({"t": 0.0, "kind": "buy", "actor": f"{ti}:{j}", "items": bought,
                                   "received": list(p["queuedReceiveDrop"]), "dropped": list(p["queuedDrop"])})
        E.execute_buys(players_pd[side])
    economy = []
    for ti in (0, 1):
        side = 0 if ti == att_i else 1
        for j, p in enumerate(players_pd[side]):
            economy.append({"aid": f"{ti}:{j}", "money": p["money"], "weapon": p["weapon"], "pistol": p["pistol"],
                            "items": list(p["items"]), "armor": p["armor"]})
    # ---- build sim teams
    sim_teams = []
    for side, ti in ((0, att_i), (1, def_i)):
        T = S.Team()
        T.idx = ti; T.side = side
        T.handicap = (att if side == 0 else dfn)["handicap"]
        T.mod_ctx = ((att if side == 0 else dfn)["loseBonus"], r, state["score"][ti], state["score"][1 - ti])  # [mod] phase 4: own loss bonus, round, score
        T.igl = ts[ti]["igl"]; T.mapmod = ts[ti]["mapmod"]
        T.tac = tacs[side]; T.call = S.BLANK; T.call_timer = 0.0
        T.players = []
        mult = state["home_mult"][ti]
        for j, p in enumerate(players_pd[side]):
            sp = state["teams"][ti]["players"][j]
            pd = S.PData()
            pd.id = sp["id"]; pd.nick = sp["nick"]; pd.role = sp["role"]; pd.secondaryRole = sp.get("secondary", "")
            pd.currentRole = p.get("currentRole", sp["role"])
            sk = skills(effective_attributes(sp["attributes"], sp.get("perf", 1.0)), mult)
            pd.reactionTime = sk["reactionTime"]; pd.reactionSpeed = sk["reactionSpeed"]; pd.aim = sk["aimAccuracy"]
            pd.pistolMastery = sk["pistolMastery"]; pd.scopedMastery = sk["scopedMastery"]
            pd.clutchMastery = sk["clutchMastery"]
            pd.currentHp = 100; pd.currentArmor = p["armor"]; pd.currentWeapon = p["weapon"]
            pd.currentPistol = p["pistol"]; pd.currentItems = list(p["items"]); pd.currentMoney = p["money"]
            pd.timeUpSurvived = bool(p.get("timeUpSurvived"))
            pd.aid = f"{ti}:{j}"
            T.players.append(S.Player(None, T, j, pd))
        sim_teams.append(T)
    mgr = S.Manager(m, mj, nav, los, sim_teams, round_seed, (tacs[0], tacs[1]), decisive, bts[0] == E.PISTOL_BT and bts[1] == E.PISTOL_BT,
                    record_frames=record_frames, rules=state.get("rules"))
    for T in sim_teams:
        for p in T.players:
            p.m = mgr
    result = mgr.run()
    # ---- RoundFinished: write back
    for T in sim_teams:
        for j, p in enumerate(T.players):
            pd = p.pd
            state["pstate"][T.idx][j] = {"money": pd.currentMoney, "weapon": pd.currentWeapon, "pistol": pd.currentPistol,
                                         "items": list(pd.currentItems), "armor": pd.currentArmor, "hp": pd.currentHp,
                                         "timeUpSurvived": pd.timeUpSurvived}
    attack_won = RESULT_TO_WINNER_ATTACK[result]
    winner = att_i if attack_won else def_i
    state["score"][winner] += 1
    state["round"] = r
    state["last_result"] = result
    state["last_attack"] = att_i
    state["last_winner"] = winner
    res_name = S.RESULT_NAMES[result]
    events = buy_events + mgr.events
    events.append({"t": round(mgr.total - mgr.freeze, 3), "kind": "round_end", "result": res_name, "winner": winner})
    _update_stats(state, events, winner, att_i)
    duration = (mgr.finish_total if mgr.finish_total is not None else mgr.total) - mgr.freeze
    state["history"].append({"number": r, "attack": att_i, "result": res_name, "winner": winner,
                             "score": list(state["score"]), "duration": round(duration, 3)})
    n = len(state["history"])
    if E.is_map_finished(n, state["score"][0], state["score"][1]):
        state["winner"] = 0 if state["score"][0] > state["score"][1] else 1
    frames = mgr.frames
    if frames and frames.get("x"):
        tr = _transform(m)
        ox, oy, sc = tr["x0"], tr["y0"], tr["scale"]
        frames["x"] = [[round((v - ox) / sc, 4) for v in row] for row in frames["x"]]
        frames["y"] = [[round((v - oy) / sc, 4) for v in row] for row in frames["y"]]
    tac_ids = [None, None]; buy_names = [None, None]; hcp = [None, None]
    for side, ti in ((0, att_i), (1, def_i)):
        tac_ids[ti] = tacs[side]["id"] if tacs[side] else "default"
        buy_names[ti] = E.BT_NAMES[bts[side]]
        hcp[ti] = round((att if side == 0 else dfn)["handicap"], 6)
    return {"number": r, "attack": att_i, "result": res_name, "winner": winner, "score": list(state["score"]),
            "duration": round(duration, 3), "buy": buy_names, "tactic": tac_ids, "handicap": hcp,
            "events": events, "frames": frames, "economy": economy, "decisive": decisive,
            "ticks": getattr(mgr, "ticks", 0), "shots": mgr.shots}


def _update_stats(state, events, winner, att_i):
    st = state["stats"]

    def ref(aid):
        t, j = aid.split(":")
        return st[int(t)][int(j)]
    alive = {f"{t}:{j}": True for t in (0, 1) for j in range(5)}
    clutch_cand = {}
    first_done = False
    for e in events:
        k = e["kind"]
        if k == "damage" and e.get("actor") and not e.get("friendly"):
            ref(e["actor"])["damage"] += e["dmg"]
        elif k == "kill":
            tgt = e["target"]
            ref(tgt)["deaths"] += 1
            alive[tgt] = False
            if e.get("actor") and not e.get("teamkill"):
                a = ref(e["actor"])
                a["kills"] += 1
                if e.get("headshot"):
                    a["hs"] += 1
                if not first_done and not e.get("post"):
                    a["first_kills"] += 1
                    ref(tgt)["first_deaths"] += 1
                    first_done = True
            if e.get("assist"):
                ref(e["assist"])["assists"] += 1
            if e.get("flash_assist"):
                ref(e["flash_assist"])["flash_assists"] += 1
            if not e.get("post"):
                for t in (0, 1):
                    al = [a for a in alive if alive[a] and a.startswith(f"{t}:")]
                    opp = [a for a in alive if alive[a] and a.startswith(f"{1 - t}:")]
                    if len(al) == 1 and len(opp) >= 1 and t not in clutch_cand:
                        clutch_cand[t] = al[0]
        elif k == "plant":
            ref(e["actor"])["plants"] += 1
        elif k == "defuse":
            ref(e["actor"])["defuses"] += 1
    if winner in clutch_cand and alive.get(clutch_cand[winner], False) is not None:
        ref(clutch_cand[winner])["clutches"] += 1


def summary(state):
    out = []
    rounds = max(1, state["round"])
    for t in (0, 1):
        for j in range(5):
            s = state["stats"][t][j]
            p = state["teams"][t]["players"][j]
            d = dict(s)
            d.update({"aid": f"{t}:{j}", "team": t, "id": p["id"], "nick": p["nick"],
                      "adr": round(s["damage"] / rounds, 1)})
            out.append(d)
    return out


_TR = {}


def _transform(m):
    t = _TR.get(m)
    if t is None:
        P = D.map_json(m)["nodes"]
        xs = [p[0] for p in P]; ys = [p[1] for p in P]
        x0, x1, y0, y1 = min(xs), max(xs), min(ys), max(ys)
        S_ = max(x1 - x0, y1 - y0) * 1.04
        t = {"x0": x0 - (S_ - (x1 - x0)) / 2, "y0": y0 - (S_ - (y1 - y0)) / 2, "scale": S_}
        _TR[m] = t
    return t


def map_layout(map_name):
    m = _map_id(map_name)
    mj = D.map_json(m)
    P = mj["nodes"]
    tr = _transform(m)
    ox, oy, S_ = tr["x0"], tr["y0"], tr["scale"]

    def nz(x, y):
        return [round((x - ox) / S_, 4), round((y - oy) / S_, 4)]
    edges = set()
    for i, c in enumerate(mj["conn"]):
        for k in c:
            edges.add((min(i, k), max(i, k)))
    sites = {}
    for tp in mj["tactical"]["T"]:
        if tp["alert"] == "PlantSite":
            sites.setdefault(tp["site"], []).append(nz(tp["p"][0], tp["p"][1]))
    return {"map": m, "nodes": [nz(p[0], p[1]) for p in P], "z": [round(p[2], 2) for p in P],
            "edges": sorted(edges), "sites": sites,
            "spawn": {"T": [nz(p[0], p[1]) for p in mj["spawn"]["T"]], "CT": [nz(p[0], p[1]) for p in mj["spawn"]["CT"]]},
            "transform": {"x0": ox, "y0": oy, "scale": S_,
                          "note": "u=(x-x0)/scale, v=(y-y0)/scale (map x/y plane, top-down); frames use the same u/v"}}
