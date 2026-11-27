"""MatchAIGenerator.GenerateMapStats (vanilla, spec/quick_orig.md §A/§B) with the mod's hooks (spec/quick_mod.md
§2.3-2.12, MatchStats.cs).

RNG: `gen` replaces the vanilla static MatchAIGenerator._rng, `ms` replaces the mod's ThreadStatic MatchStats._rng.
Both are seeded per map by series.py.  The order of draws inside each stream follows the decompiled code; float32
rounding of the IL2CPP code is not reproduced (distribution-level fidelity).
"""
import math

from .players import boost
from .oddsmod import map_streak, chance as _chance

CT, T = 0, 1
AK47, M4A4, M4A1S, AWP, GALIL, FAMAS, USP_S, GLOCK, DEAGLE, P250, UTILITY, KNIFE, MP9, MAC10 = range(14)
WEAPON_NAMES = ("AK47", "M4A4", "M4A1S", "AWP", "Galil", "Famas", "USP_S", "Glock18", "DesertEagle", "P250",
                "Utility", "Knife", "MP9", "MAC10")
PISTOL, ECO, FORCE, SEMI, FULL = range(5)
BUY_NAMES = ("Pistol", "Eco", "ForceBuy", "SemiBuy", "FullBuy")
LOSS_BONUS = (1400, 1900, 2400, 2900, 3400)
HS_BASE = {AWP: 0.20, USP_S: 0.52, GLOCK: 0.52, P250: 0.52, DEAGLE: 0.55, MP9: 0.42, MAC10: 0.42}
WIN_DEATHS = ((0, 10), (10, 20), (55, 40), (25, 25), (10, 5))
LOSE_DEATHS = ((5, 0), (35, 50), (40, 45), (20, 20))
# mod tables (MatchStats.cs:338-340)
OUR_WIN = ((0.0, 10.0), (10.0, 20.0), (55.0, 40.0), (25.0, 25.0), (23.0, 11.5))
OUR_LOSE = ((0.763, 0.0), (13.36, 20.0), (38.17, 45.0), (47.71, 50.0))
ROLE_K = (0.98, 1.03, 0.984, 0.993, 1.015, 1.0)
ROLE_D = (0.947, 0.894, 1.046, 0.98, 0.82, 1.0)
OPEN_K = (1.03, 1.065, 1.25, 0.72, 0.96, 1.0)
OPEN_D = (1.015, 0.88, 1.365, 0.755, 0.85, 1.0)
LAST_ROLE = (1.0, 1.32, 1.0, 1.1, 1.0, 1.0)
FLASH_THROW = (0.61, 0.66, 0.54, 0.57, 0.54, 0.54)
FLASH_SHARE = (0.26, 0.51, 0.205, 0.23, 0.205, 0.205)
ROLE_NAMES = ("IGL", "AWP", "entry", "support", "lurker", "rifler")
QUICK_AVG = (0.654, 73.0, 0.308, 0.345, 0.755)
RATING_W = (0.35, 0.27, 0.15, 0.10, 0.10)
FLT_MAX = 3.4e38


def clamp(x, lo, hi):
    return lo if x < lo else hi if x > hi else x


def _gauss(r):
    return math.sqrt(-2.0 * math.log(1.0 - r())) * math.cos(2.0 * math.pi * r())


class Rec:
    """RoundRecord + RoundEntry.FirstKillTimestamp."""
    __slots__ = ("side", "rtype", "bank", "kills", "hs", "dmg", "tk", "traded", "bomb", "ttk", "ttd", "dead",
                 "dfirst", "kfirst", "clutch", "assists", "fassists", "flashes", "win", "dur", "wk", "fk")

    def __init__(self, side, rtype, bank, win, dur):
        self.side = side
        self.rtype = rtype
        self.bank = bank
        self.win = win
        self.dur = dur
        self.kills = self.hs = self.dmg = self.tk = self.traded = self.clutch = 0
        self.assists = self.fassists = self.flashes = 0
        self.bomb = self.dead = self.dfirst = self.kfirst = False
        self.ttk = self.ttd = self.fk = 0.0
        self.wk = {}

    def kill(self, weapon, hs):
        self.kills += 1
        e = self.wk.get(weapon)
        if e is None:
            e = self.wk[weapon] = [0, 0]
        e[0] += 1
        if hs:
            self.hs += 1
            e[1] += 1


def new_stats():
    return {"k": 0, "d": 0, "a": 0, "fa": 0, "hs": 0, "dmg": 0, "kast": 0, "rounds": 0, "rw": 0,
            "mk": [0, 0, 0, 0, 0, 0], "cw": [0, 0, 0, 0, 0, 0], "cl": [0, 0, 0, 0, 0, 0],
            "fk": 0, "fd": 0, "tk": 0, "traded": 0, "plants": 0, "defuses": 0, "flashes": 0, "awpk": 0,
            "mvp": 0, "side_w": [0, 0], "side_r": [0, 0]}


def add_round(st, r):
    """MapRecord.AddRoundStats (quick_orig §A.8)."""
    st["rounds"] += 1
    st["k"] += r.kills
    st["a"] += r.assists
    st["fa"] += r.fassists
    st["hs"] += r.hs
    st["dmg"] += r.dmg
    if r.dead:
        st["d"] += 1
    if r.bomb:
        if r.side == T:
            st["plants"] += 1
        else:
            st["defuses"] += 1
    if r.kfirst:
        st["fk"] += 1
    if r.dfirst:
        st["fd"] += 1
    if r.kills > 0:
        st["mk"][min(5, r.kills)] += 1
    if r.clutch:
        (st["cw"] if r.win else st["cl"])[min(5, r.clutch)] += 1
    st["tk"] += r.tk
    st["traded"] += r.traded
    st["flashes"] += r.flashes
    e = r.wk.get(AWP)
    if e:
        st["awpk"] += e[0]
    if r.traded + r.assists + r.kills > 0 or not r.dead:
        st["kast"] += 1
    if r.win:
        st["rw"] += 1
        st["side_w"][r.side] += 1
    st["side_r"][r.side] += 1


# ================================================================== vanilla helpers (quick_orig §B)
def weighted_pick(w, rnd, exclude=None, ex_idx=-1):
    tot = 0.0
    for i, x in enumerate(w):
        if i != ex_idx and (exclude is None or i not in exclude):
            tot += x
    if tot <= 0.0:
        return -1
    r = rnd() * tot
    last = -1
    for i, x in enumerate(w):
        if i == ex_idx or (exclude is not None and i in exclude):
            continue
        last = i
        if x > r:
            return i
        r -= x
    return last


def pick_round_winner(win_is_a, sA, sB, adv, limit, rnd):
    ws, ls = (sA, sB) if win_is_a else (sB, sA)
    if ls == limit - 1:
        return win_is_a
    p = 0.42 + (adv + 1.0) * 0.5 * (0.82 - 0.42)
    if ws < ls:
        p -= (ls - ws) * 0.02
    p = clamp(p, 0.42, 0.82)
    return win_is_a if p > rnd() else (not win_is_a)


def orig_round_winners(win_is_a, adv, rnd):
    """GenerateRoundWinners @0xC7E250: list of bools (True = team A won the round)."""
    out = []
    a = b = 0
    for _ in range(24):
        w = pick_round_winner(win_is_a, a, b, adv, 13, rnd)
        if w:
            a += 1
        else:
            b += 1
        out.append(w)
        if a == 13 or b == 13:
            return out
        if a == 12 and b == 12:
            break
    oa = ob = 0
    for _ in range(7):
        w = pick_round_winner(win_is_a, oa, ob, adv, 3, rnd)
        if w:
            oa += 1
        else:
            ob += 1
        out.append(w)
        if oa >= 4 or ob >= 4:
            break
    return out


def our_round_winners(pts_a, win_is_a, rnd):
    """MatchStats.OurRounds (MatchStats.cs:930-1004): rejection sampling, MR12 + MR3 overtimes (first to 4,
    3:3 -> another).  Returns None after 400 failed attempts (the mod then calls the game's generator)."""
    p0 = clamp(_chance(pts_a), 0.0001, 0.9999)
    L = math.log(p0 / (1.0 - p0))
    for _ in range(400):
        pr = 1.0 / (1.0 + math.exp(-(0.35 * L + 0.4 * _gauss(rnd))))
        lst = []
        a = b = 0
        while a < 13 and b < 13 and not (a == 12 and b == 12):
            w = rnd() < pr
            lst.append(w)
            if w:
                a += 1
            else:
                b += 1
        if a == 12 and b == 12:
            while True:
                oa = ob = 0
                while oa < 4 and ob < 4 and not (oa == 3 and ob == 3):
                    w = rnd() < pr
                    lst.append(w)
                    if w:
                        oa += 1
                    else:
                        ob += 1
                a += oa
                b += ob
                if oa == 4 or ob == 4:
                    break
        if (a > b) == win_is_a:
            return lst
    return None


def is_side_swapped(r):
    if r > 24:
        return ((r - 25) // 3) % 2 != 0
    return r > 12


def orig_team_deaths(win, adv, rnd):
    t = (adv + 1.0) * 0.5
    if win:
        w = [s + (e - s) * t for s, e in WIN_DEATHS]
    else:
        w = [0.0, 0.0] + [s + (e - s) * t for s, e in LOSE_DEATHS]
    tot = 0.0
    for i in range(len(w)):
        w[i] = max(0.01, w[i])
        tot += w[i]
    r = rnd() * tot
    for i, x in enumerate(w):
        if x > r:
            return i
        r -= x
    return len(w) - 1


def roll_weapon(side, main_awp, rnd):
    r = int(rnd() * 100)
    if r < (40 if main_awp else 10):
        return AWP
    if r < 45:
        r2 = int(rnd() * 100)
        if side == T:
            return AK47 if r2 < 70 else GALIL
        return M4A4 if r2 < 70 else FAMAS
    if r < 65:
        return MAC10 if side == T else MP9
    if r < 80:
        return DEAGLE
    if r < 90:
        return GLOCK if side == T else USP_S
    return P250


def roll_headshot(weapon, power, rnd):
    if weapon == KNIFE or weapon == UTILITY:
        return False
    skill = clamp(power / 300.0, 0.0, 1.0)
    base = HS_BASE.get(weapon, 0.48)
    r1 = rnd()
    p = clamp((base - 0.06) + skill * 0.14 + (r1 - 0.5) * 0.04, 0.10, 0.75)
    return p > rnd()


def kill_reward(w):
    if w == AWP:
        return 100
    if w == MP9 or w == MAC10:
        return 600
    return 300


class Economy:
    __slots__ = ("money", "step", "last", "keeps")

    def __init__(self):
        self.money = 800
        self.step = 0
        self.last = PISTOL
        self.keeps = False

    def start_half(self, ot):
        self.money = 10000 if ot else 800
        self.step = 0
        self.last = PISTOL
        self.keeps = False

    def plan(self, pistol):
        if pistol:
            return PISTOL
        if self.keeps:
            return FULL
        m = self.money
        if m < 2600:
            return ECO
        if m < 3500:
            return FORCE
        if m < 4750:
            return SEMI
        return FULL

    def pay(self, buy):
        if buy == PISTOL:
            cost = 650
        elif buy == ECO:
            cost = 250
        elif self.keeps:
            cost = 1500
        else:
            cost = 2400 if buy == FORCE else 3000 if buy == SEMI else 4750
        self.money -= min(cost, self.money)
        self.last = buy

    def award(self, won, planted, attack, kill_per_player):
        if not won:
            reward = LOSS_BONUS[self.step]
            self.step = min(self.step + 1, 4)
            if attack and planted:
                reward += 800
        else:
            reward = 3500 if planted else 3250
            self.step = max(0, self.step - 1)
        self.money = min(16000, self.money + reward + kill_per_player)
        self.keeps = won and self.last in (SEMI, FULL)


def build_round_cache(effs, forms, mult):
    """BuildRoundCache @0xC7B240 (vanilla weights)."""
    power, kw, dw, aw = [], [], [], []
    for e, form in zip(effs, forms):
        A = (lambda t: e[t]) if mult == 1.0 else (lambda t: boost(e[t], mult))
        base = clamp((0.3 * A("Skill") + 0.2 * A("Rifle") + 0.1 * A("Awp") + 0.2 * A("Reaction")
                      + 0.1 * A("Clutch") + 0.1 * A("Creativity")) / 20.0, 0.0, 1.0)
        f = clamp((0.8 + 0.4 * clamp(form / 100.0, 0.0, 1.0)) * base, 0.0, 1.0)
        S, AWPv, RIF, PIS, GRE, CRE, CLU, TAC, TW, REA, EYE = (A("Skill"), A("Awp"), A("Rifle"), A("Pistol"),
                                                              A("Grenades"), A("Creativity"), A("Clutch"),
                                                              A("Tactic"), A("Teamwork"), A("Reaction"),
                                                              A("Eyesight"))
        power.append(1.8 * S + 1.25 * REA + 1.1 * TAC + 1.05 * CLU + 1.1 * TW
                     + (0.9 + 0.01 * EYE) * (0.95 * AWPv + RIF + 0.9 * PIS) + GRE + 1.05 * CRE)
        kw.append(f ** 1.5 + 0.2)
        dw.append((1.3 - f) ** 1.6)
        tw = clamp(A("Teamwork") / 20.0, 0.0, 1.0)
        ld = clamp(A("Leader") / 20.0, 0.0, 1.0)
        aw.append(((1 - f) * 0.25 + tw * 0.5 + ld * 0.25) * 0.5 + 0.15)
    return power, kw, dw, aw


# ================================================================== mod weights (MatchStats.Rewrite)
def entry_fit(a):
    return 0.3 * a["Rifle"] + 0.25 * a["Creativity"] + 0.2 * a["Reaction"] + 0.15 * a["Skill"] - 0.1 * a["Tactic"]


def mod_base(p, a, mult):
    st = p.get("mod_status", 1.0)

    def A(t):
        return min(20.0, min(20.0, max(0.0, a[t] * st)) * mult)
    return clamp((0.3 * A("Skill") + 0.2 * A("Rifle") + 0.1 * A("Awp") + 0.2 * A("Reaction") + 0.1 * A("Clutch")
                  + 0.1 * A("Creativity")) / 20.0, 0.0, 1.0)


def mod_role_ids(players, attrs):
    roles = []
    best, bi = -1e300, -1
    for i, p in enumerate(players):
        if p["is_igl"]:
            r = 0
        elif p["main_awp"]:
            r = 1
        elif p["sec_flags"] & 1:
            r = 3
        elif p["sec_flags"] & 2:
            r = 4
        else:
            r = 5
        roles.append(r)
        if r == 5:
            v = entry_fit(attrs[i]) + (1000.0 if p["is_entry"] else 0.0)
            if v > best:
                best, bi = v, i
    if bi >= 0:
        roles[bi] = 2
    return roles


def mod_rewrite(players, attrs, mult, forms_f, stage, power, rnd, out_kw, out_dw, out_aw):
    n = len(players)
    q = [mod_base(p, a, mult) for p, a in zip(players, attrs)]
    roles = mod_role_ids(players, attrs)
    mg = sum(a["Grenades"] for a in attrs) / n
    ml = sum(a["Leader"] for a in attrs) / n
    mt = sum(a["Teamwork"] for a in attrs) / n
    me = sum(a["Eyesight"] for a in attrs) / n
    stg = max(0.0, stage)
    if stg > 0:
        msr = sum(a["StressResistance"] for a in attrs) / n
        for i in range(n):
            q[i] *= 1.0 + 0.009 * stg * (attrs[i]["StressResistance"] - msr)
    qm = sum(q) / n
    wts = []
    for i in range(n):
        a = attrs[i]
        x = q[i] - qm
        kw = math.exp(0.4 * x + 1.35 * forms_f[i]) * ROLE_K[roles[i]]
        dw = math.exp(-0.7 * x - 1.35 * forms_f[i] - 0.035 * (a["Eyesight"] - me) / 5.0) * ROLE_D[roles[i]]
        if q[i] > 0.88:
            kw *= 1.0 + 8.0 * (q[i] - 0.88) ** 2
        g = _gauss(rnd)
        s = map_streak(a)
        kw *= math.exp(0.13 * s * g)
        dw *= math.exp(-0.12 * s * g)
        out_kw[i] = kw
        out_dw[i] = dw
        out_aw[i] = math.exp(0.21 * (a["Grenades"] - mg) / 5.0 + 0.02 * (a["Leader"] - ml) / 5.0)
        wts.append({"kw": kw, "dw": dw, "power": power[i], "role": roles[i],
                    "tilt": math.exp(0.029 * (a["Grenades"] - mg) / 5.0),
                    "tw": math.exp(0.4 * (a["Teamwork"] - mt) / 5.0),
                    "gren": a["Grenades"], "clutch": a["Clutch"], "q": q[i]})
    return wts


def mod_pick(n, wf, rnd):
    ws = [max(0.0, wf(i)) for i in range(n)]
    tot = sum(ws)
    if tot <= 0.0:
        return -1
    r = rnd() * tot
    for j in range(n):
        r -= ws[j]
        if r < 0.0:
            return j
    return n - 1


# ================================================================== the map
class MapGen:
    def __init__(self, mode, teams, mults, gen, ms, mod=None):
        """teams: [{"players":[card...], "effs":[orig effective attrs], "forms":[orig Form], "attrs":[mod attrs],
        "f":[mod per-player f], "awp_style":[...], "hs_style":[...]}] (A first)."""
        self.mode = mode
        self.teams = teams
        self.mults = mults
        self.g = gen.random
        self.m = ms.random
        self.mod = mod or {}

    # ---- weapons / headshots with the mod's hooks --------------------------------------------------
    def weapon(self, ti, i, side):
        p = self.teams[ti]["players"][i]
        g = self.g
        if self.mode != "mod":
            return roll_weapon(side, p["main_awp"], g)
        if self.m() < self.teams[ti]["awp_style"][i]:
            return AWP
        w = roll_weapon(side, p["main_awp"], g)
        for _ in range(12):
            if w != AWP:
                break
            w = roll_weapon(side, p["main_awp"], g)
        return w if w != AWP else AK47

    def headshot(self, ti, i, weapon, power):
        b = roll_headshot(weapon, power, self.g)
        if self.mode != "mod" or weapon == UTILITY or weapon == KNIFE:
            return b
        m = self.m
        awp = weapon == AWP
        if awp:
            b = b and m() < 0.41
        else:
            b = b or m() < 0.15
        style, rifle = self.teams[ti]["hs_style"][i]
        s = style + (0.0 if awp else 0.0026 * (rifle - 7.5))
        base = 0.15 if awp else 0.55
        if s > 0 and not b and m() < s / (1.0 - base):
            return True
        if s < 0 and b and m() < -s / base:
            return False
        return b

    # ---- the mod's per-team round post-processing (MatchStats.Round) --------------------------------
    def mod_round(self, ti, recs, killers, is_a):
        wts = self.teams[ti]["wts"]
        n = len(recs)
        m = self.m
        kw = [w["kw"] for w in wts]
        dw = [w["dw"] for w in wts]
        role = [w["role"] for w in wts]
        now = [0] * n
        for k in killers:
            now[k] += 1
        nk = len(killers)
        if is_a:
            ao = m() < (0.7 if self.a_won else 0.30000000000000004)
            if ao and self.deaths_b <= 0:
                ao = False
            elif not ao and self.deaths_a <= 0:
                ao = True
            self.a_opens = ao
        opener = -1
        if (self.a_opens if is_a else not self.a_opens) and nk > 0:
            opener = mod_pick(n, lambda x: kw[x] * OPEN_K[role[x]], m)
            for x in range(n):
                recs[x].kfirst = x == opener
                recs[x].dfirst = False
        else:
            fd = mod_pick(n, lambda x: dw[x] * OPEN_D[role[x]] if recs[x].dead else 0.0, m)
            for x in range(n):
                recs[x].kfirst = False
                recs[x].dfirst = (x == fd and fd >= 0)
        if nk >= 2 or opener >= 0:
            self.momentum(ti, recs, kw, now, killers, nk, opener)
        cl = [w["clutch"] for w in wts]
        self.last_alive(recs, dw, role, cl, self.a_won if is_a else not self.a_won)
        self.awpers_damage(recs, [r == 1 for r in role])
        self.day_damage(recs, kw, now, self.day_a if is_a else self.day_b, 5 - nk)
        tilt = [w["tilt"] for w in wts]
        s = sum(r.dmg for r in recs)
        st = sum(r.dmg * tilt[i] for i, r in enumerate(recs))
        if s > 0 and st > 0:
            for i, r in enumerate(recs):
                r.dmg = int(round(r.dmg * tilt[i] * s / st))
        for r in recs:
            r.dmg = int(round(r.dmg * 0.922))
        self.trades(recs, now, [w["tw"] for w in wts])

    def momentum(self, ti, recs, kw, now, kid, nk, keep):
        n = len(recs)
        m = self.m
        arr = [0] * n
        start = 0
        if keep >= 0 and nk > 0:
            arr[keep] = 1
            start = 1
        for _ in range(start, nk):
            tot = 0.0
            for j in range(n):
                tot += kw[j] * 1.399999976158142 ** arr[j]
            r = m() * tot
            sel = n - 1
            for k in range(n):
                r -= kw[k] * 1.399999976158142 ** arr[k]
                if r < 0.0:
                    sel = k
                    break
            arr[sel] += 1
        moved = False
        ok = True
        for l_ in range(n):
            if not ok:
                break
            for m_ in range(n):
                if not ok:
                    break
                if now[l_] <= arr[l_]:
                    break
                while ok and now[l_] > arr[l_] and now[m_] < arr[m_]:
                    ok = self.move(ti, recs[l_], recs[m_], m_)
                    if not ok:
                        break
                    now[l_] -= 1
                    now[m_] += 1
                    moved = True
                    for q in range(nk):
                        if kid[q] == l_:
                            kid[q] = m_
                            break
        if not moved:
            return
        tot_d = sum(r.dmg for r in recs)
        if tot_d > 0:
            w = [kw[j] * (1.0 + 0.35 * now[j]) * (0.55 + 0.9 * m()) for j in range(n)]
            sw = sum(w)
            acc = 0
            for j in range(n):
                v = (tot_d - acc) if j == n - 1 else int(round(tot_d * w[j] / sw))
                recs[j].dmg = max(0, v)
                acc += v

    def move(self, ti, g, r, ri):
        if g.kills <= 0:
            return False
        tot = sum(e[0] for e in g.wk.values())
        if tot <= 0:
            return False
        m = self.m
        k = int(m() * tot)
        ent = None
        for e in g.wk.values():
            if k < e[0]:
                ent = e
                break
            k -= e[0]
        if ent is None:
            return False
        kills, hs = ent
        lose_hs = hs > 0 and int(m() * kills) < hs
        ent[0] = kills - 1
        if lose_hs:
            ent[1] = hs - 1
        g.kills -= 1
        if lose_hs and g.hs > 0:
            g.hs -= 1
        w = self.weapon(ti, ri, r.side)
        h = self.headshot(ti, ri, w, self.teams[ti]["wts"][ri]["power"])
        m()                                    # kill time 0.2 + U*max(0.1, Duration-0.2) (not stored by Kill)
        r.kill(w, h)
        return True

    def last_alive(self, recs, dw, role, cl, won):
        n = len(recs)
        if n != 5:
            return
        alive = 0
        last = -1
        for i, r in enumerate(recs):
            if not r.dead:
                alive += 1
                last = i
        cm = sum(cl) / n
        m = self.m
        if won and alive == 1:
            ct = recs[last].clutch
            k = mod_pick(n, lambda x: (LAST_ROLE[role[x]] / max(0.05, dw[x]) * math.exp(0.028 * (cl[x] - cm)))
                         if not recs[x].dfirst else 0.0, m)
            if k >= 0 and k != last:
                a, b = recs[last], recs[k]
                a.dead = True
                a.ttd = b.ttd
                a.clutch = 0
                b.dead = False
                b.ttd = 0.0
                b.clutch = ct
        elif not won and alive == 0:
            c = next((i for i, r in enumerate(recs) if r.clutch > 0), -1)
            if c >= 0:
                ct = recs[c].clutch
                k = mod_pick(n, lambda x: (LAST_ROLE[role[x]] / max(0.05, dw[x]) * math.exp(-0.028 * (cl[x] - cm)))
                             if not recs[x].dfirst else 0.0, m)
                if k >= 0 and k != c:
                    a, b = recs[c], recs[k]
                    a.ttd, b.ttd = b.ttd, a.ttd
                    a.clutch = 0
                    b.clutch = ct

    @staticmethod
    def awpers_damage(recs, awp):
        n = len(recs)
        pool = other = 0
        for i, r in enumerate(recs):
            if awp[i]:
                cut = r.dmg - int(round(r.dmg * 0.93))
                r.dmg -= cut
                pool += cut
            else:
                other += r.dmg
        if pool <= 0:
            return
        given = 0
        lastj = -1
        for j, r in enumerate(recs):
            if not awp[j]:
                add = (pool * r.dmg // other) if other > 0 else pool // max(1, n - 1)
                r.dmg += add
                given += add
                lastj = j
        if lastj >= 0:
            recs[lastj].dmg += pool - given
        else:
            for j, r in enumerate(recs):
                if awp[j]:
                    r.dmg += pool
                    break

    def day_damage(self, recs, kw, kills, day, survivors):
        if survivors <= 0 or day == 0.0:
            return
        m = self.m
        tot = 0.0
        for _ in range(survivors):
            tot += m() * 85.0
        tot *= 1.05 * day
        w = [kw[j] * (1.0 + 0.35 * kills[j]) * (0.55 + 0.9 * m()) for j in range(len(recs))]
        sw = sum(w)
        if sw > 0:
            for j, r in enumerate(recs):
                r.dmg = max(0, r.dmg + int(round(tot * w[j] / sw)))

    def trades(self, recs, kills, tw):
        n = len(recs)
        m = self.m
        traded = [0] * n
        for i in range(n):
            if not recs[i].dead or m() >= 0.23000000417232513:
                continue
            avail = sum(kills[j] - traded[j] for j in range(n) if j != i)
            if avail <= 0:
                continue
            recs[i].traded += 1
            if m() >= 0.8999999761581421:
                continue
            k = mod_pick(n, lambda x: (kills[x] - traded[x]) * tw[x] if x != i else 0.0, m)
            if k >= 0:
                recs[k].tk += 1
                traded[k] += 1

    def mod_assists(self, ti, recs, killers):
        wts = self.teams[ti]["wts"]
        aw = self.teams[ti]["aw"]
        n = len(recs)
        m = self.m
        for j in range(n):
            role = wts[j]["role"]
            thr = math.exp(-FLASH_THROW[role] * math.exp(0.07 * (wts[j]["gren"] - 11.5)))
            u = m()
            c = 0
            while u > thr and c < 6:
                c += 1
                u *= m()
            recs[j].flashes += c
        for killer in killers:
            if killer < 0 or killer >= n or m() >= 0.31:
                continue
            k = mod_pick(n, lambda x: aw[x] * (0.7 if wts[x]["role"] == 1 else 0.89 if wts[x]["role"] == 0 else 1.0)
                         if x != killer else 0.0, m)
            if k >= 0:
                pf = min(0.9, FLASH_SHARE[wts[k]["role"]] * math.exp(0.098 * (wts[k]["gren"] - 11.5)))
                recs[k].assists += 1
                if m() < pf:
                    recs[k].fassists += 1

    # ---- vanilla per-round pieces ------------------------------------------------------------------
    def assign_kills(self, ti, recs, kw, count, side, power, dur, killers):
        killers.clear()
        reward = 0
        g = self.g
        for _ in range(count):
            idx = weighted_pick(kw, g)
            if idx < 0:
                break
            killers.append(idx)
            w = self.weapon(ti, idx, side)
            reward += kill_reward(w)
            hs = self.headshot(ti, idx, w, power[idx])
            t = 0.2 + g() * (dur - 0.2)
            recs[idx].kill(w, hs)
            fk = recs[idx].fk
            if fk <= 0.0 or fk > t:
                recs[idx].fk = t
        return reward

    def assign_deaths(self, recs, dw, count, dur):
        dead = set()
        mn = FLT_MAX
        first = None
        g = self.g
        for _ in range(count):
            idx = weighted_pick(dw, g, exclude=dead)
            if idx < 0:
                break
            dead.add(idx)
            t = 1.0 + g() * (dur - 1.0)
            r = recs[idx]
            r.ttd = t
            r.dead = True
            r.dfirst = False
            if t < mn:
                mn = t
                first = r
        return first

    def assign_damage(self, recs, kw, kills, enemies):
        g = self.g
        k = min(kills, enemies)
        total = k * 100.0
        for _ in range(k, enemies):
            total += g() * 85.0
        share = []
        s = 0.0
        for i, r in enumerate(recs):
            mm = g() * 0.9 + 0.55
            v = (r.kills * 0.35 + 1.0) * kw[i] * mm
            share.append(v)
            s += v
        n = len(recs)
        for i, r in enumerate(recs):
            frac = share[i] / s if s > 0 else 1.0 / n
            r.dmg += int(frac * total)

    def orig_assists(self, recs, aw, killers):
        g = self.g
        for killer in killers:
            if g() >= 0.22:
                continue
            idx = weighted_pick(aw, g, ex_idx=killer)
            if idx < 0:
                continue
            flash = 0.35 > g()
            recs[idx].assists += 1
            if flash:
                recs[idx].fassists += 1

    # ---- the whole map ------------------------------------------------------------------------------
    def run(self, win_is_a, adv):
        mode = self.mode
        g, m = self.g, self.m
        A, B = self.teams
        adv = clamp(adv, -1.0, 1.0)
        winner_adv = adv if win_is_a else -adv
        rounds = None
        source = "game"
        if mode == "mod":
            rounds = our_round_winners(self.mod["pts"], win_is_a, m)
            source = "mod"
        if rounds is None:
            rounds = orig_round_winners(win_is_a, winner_adv, g)
            source = "game" if mode != "mod" else "game-fallback"
        flip = g() < 0.5
        side_a_first = CT if flip else T
        score_a = sum(1 for w in rounds if w)
        score_b = len(rounds) - score_a
        for ti, t in enumerate(self.teams):
            t["power"], t["kw"], t["dw"], t["aw"] = build_round_cache(t["effs"], t["forms"], self.mults[ti])
        self.day_a = self.day_b = self.blood = 0.0
        if mode == "mod":
            gsc = (score_a - score_b) / 13.0                 # _scoreFresh is true on both round paths
            self.day_a = 0.2 * gsc + 0.23 * _gauss(m)
            self.day_b = -0.2 * gsc + 0.23 * _gauss(m)
            self.blood = 0.19 * _gauss(m)
            for ti, t in enumerate(self.teams):
                t["wts"] = mod_rewrite(t["players"], t["attrs"], self.mults[ti], t["f"], self.mod.get("stage", 0.0),
                                       t["power"], m, t["kw"], t["dw"], t["aw"])
            pts_a = self.mod["pts"]
        stats = [[new_stats() for _ in t["players"]] for t in self.teams]
        mvp_counts = {}
        eco = [Economy(), Economy()]
        nA, nB = max(1, len(A["players"])), max(1, len(B["players"]))
        timeline = []
        for r in range(1, len(rounds) + 1):
            a_won = rounds[r - 1]
            pistol = r == 1 or r == 13
            ot_open = r > 24 and (r - 25) % 3 == 0
            side_a = (1 - side_a_first) if is_side_swapped(r) else side_a_first
            side_b = 1 - side_a
            if pistol or ot_open:
                eco[0].start_half(ot_open)
                eco[1].start_half(ot_open)
            buy_a, buy_b = eco[0].plan(pistol), eco[1].plan(pistol)
            bank_a = eco[0].money if pistol else clamp(eco[0].money - 550 + 200 + int(g() * 700), 0, 16000)
            bank_b = eco[1].money if pistol else clamp(eco[1].money - 550 + 200 + int(g() * 700), 0, 16000)
            eco[0].pay(buy_a)
            eco[1].pay(buy_b)
            dur = 25.0 + g() * 25.0
            eA = [Rec(side_a, buy_a, bank_a, a_won, dur) for _ in A["players"]]
            eB = [Rec(side_b, buy_b, bank_b, not a_won, dur) for _ in B["players"]]
            if mode == "mod":
                da = self.mod_deaths(a_won, pts_a, True)
                db = self.mod_deaths(not a_won, -pts_a, False)
                self.a_won, self.deaths_a, self.deaths_b = a_won, da, db
            else:
                da = orig_team_deaths(a_won, adv, g)
                db = orig_team_deaths(not a_won, -adv, g)
            winner_side = side_a if a_won else side_b
            attack_won = winner_side == T
            if side_a == T:
                atk, atk_w, dfn, dfn_w = eA, A["aw"], eB, B["aw"]
            else:
                atk, atk_w, dfn, dfn_w = eB, B["aw"], eA, A["aw"]
            planted = False
            defused = False
            if (0.78 if attack_won else 0.22) > g():
                idx = weighted_pick(atk_w, g)
                if idx >= 0:
                    atk[idx].bomb = True
                    planted = True
            if planted and not attack_won:
                idx = weighted_pick(dfn_w, g)
                if idx >= 0:
                    dfn[idx].bomb = True
                    defused = True
            fdA = self.assign_deaths(eA, A["dw"], da, dur)
            fdB = self.assign_deaths(eB, B["dw"], db, dur)
            killers_a, killers_b = [], []
            rew_a = self.assign_kills(0, eA, A["kw"], db, side_a, A["power"], dur, killers_a)
            rew_b = self.assign_kills(1, eB, B["kw"], da, side_b, B["power"], dur, killers_b)
            self.assign_damage(eA, A["kw"], db, len(eB))
            self.assign_damage(eB, B["kw"], da, len(eA))
            # PromoteEntryFragger
            best_t, best, from_a = FLT_MAX, None, False
            for x in eA:
                if 0 < x.fk < best_t:
                    best_t, best, from_a = x.fk, x, True
            for x in eB:
                if 0 < x.fk < best_t:
                    best_t, best, from_a = x.fk, x, False
            if best is not None:
                best.ttk = best_t
                best.kfirst = True
                victim = fdB if from_a else fdA
                if victim is not None:
                    victim.ttd = best_t
                    victim.dead = True
                    victim.dfirst = True
            # TryAssignClutch
            W, L = (eA, eB) if a_won else (eB, eA)
            self.clutch_win(W, L)
            self.clutch_lost(L, W)
            if mode == "mod":
                self.mod_round(0, eA, killers_a, True)
                self.mod_assists(0, eA, killers_a)
                self.mod_round(1, eB, killers_b, False)
                self.mod_assists(1, eB, killers_b)
            else:
                self.orig_assists(eA, A["aw"], killers_a)
                self.orig_assists(eB, B["aw"], killers_b)
            winners, wteam = (eA, A) if a_won else (eB, B)
            mvp_i, reason = pick_round_mvp([(wteam["players"][i]["id"], e.kills, e.dmg, e.bomb)
                                            for i, e in enumerate(winners)], attack_won)
            if mvp_i is not None:
                mvp_counts[mvp_i] = mvp_counts.get(mvp_i, 0) + 1
            for i, e in enumerate(eA):
                add_round(stats[0][i], e)
            for i, e in enumerate(eB):
                add_round(stats[1][i], e)
            eco[0].award(a_won, planted, side_a == T, rew_a // nA)
            eco[1].award(not a_won, planted, side_b == T, rew_b // nB)
            timeline.append({"n": r, "w": 0 if a_won else 1, "side_a": "CT" if side_a == CT else "T",
                             "buy": [BUY_NAMES[buy_a], BUY_NAMES[buy_b]], "planted": planted, "defused": defused,
                             "kills": [db, da], "mvp": mvp_i})
        return {"rounds": rounds, "source": source, "side_a_first": "CT" if side_a_first == CT else "T",
                "score": [score_a, score_b], "stats": stats, "mvp_counts": mvp_counts, "timeline": timeline,
                "day": [self.day_a, self.day_b], "blood": self.blood}

    def mod_deaths(self, win, pts_self, is_a):
        adv = clamp(pts_self / 200.0, -1.0, 1.0)
        d_self = self.day_a if is_a else self.day_b
        d_opp = self.day_b if is_a else self.day_a
        t = (clamp(adv * 2.0, -1.0, 1.0) + 1.0) / 2.0
        rows = OUR_WIN if win else OUR_LOSE
        k = 0.52 if win else 0.26
        w = []
        tot = 0.0
        for i, (lo, hi) in enumerate(rows):
            v = max(0.01, lo + (hi - lo) * t) * math.exp(-k * i * (d_self - d_opp) + 0.18 * i * self.blood)
            w.append(v)
            tot += v
        r = self.m() * tot
        sel = len(w) - 1
        for j, v in enumerate(w):
            r -= v
            if r < 0.0:
                sel = j
                break
        return sel + (0 if win else 2)

    @staticmethod
    def clutch_win(W, L):
        alive = [x for x in W if not x.dead]
        if len(alive) != 1:
            return
        p = alive[0]
        T_ = max([x.ttd for x in W if x.dead], default=0.0)
        n = sum(1 for y in L if (not y.dead) or y.ttd > T_)
        if n > 0:
            p.clutch = min(n, 5)

    @staticmethod
    def clutch_lost(L, W):
        alive = sum(1 for x in L if not x.dead)
        if alive > 1:
            return
        if alive == 1:
            p = next(x for x in L if not x.dead)
            T_ = max([x.ttd for x in L if x.dead], default=0.0)
            if T_ <= 0:
                return
        else:
            mx = sec = -1.0
            p = None
            for x in L:
                t = x.ttd
                if t > mx:
                    sec, mx, p = mx, t, x
                elif t > sec:
                    sec = t
            if p is None or sec <= 0 or not (sec < mx):
                return
            T_ = sec
        n = sum(1 for y in W if (not y.dead) or y.ttd > T_)
        if n > 0:
            p.clutch = min(n, 5)


# ================================================================== MVPs and ratings
def _by_damage(cands, ids):
    best, bd = None, -1
    for pid, k, dmg, bomb in cands:
        if pid in ids and (dmg > bd or (dmg == bd and best is not None and pid < best)):
            best, bd = pid, dmg
    return best, bd


def pick_round_mvp(cands, attack_won):
    """RoundMvpPicker.PickRoundMvp @0xBA73A0 (no RNG)."""
    if not cands:
        return None, None
    maxk = max(c[1] for c in cands)
    tied = {c[0] for c in cands if c[1] == maxk}
    bomb = None
    for c in cands:
        if c[3]:
            bomb = c
    if bomb is not None:
        reason = "Planting" if attack_won else "Defusing"
        if maxk < 2:
            best, md = _by_damage(cands, tied)
            if best and best != bomb[0] and md - bomb[2] >= 50:
                return best, "Impact"
            return bomb[0], reason
        if len(tied) == 1:
            return next(iter(tied)), "Kills"
        best, _ = _by_damage(cands, tied)
        return (best, "Impact") if best else (min(tied), "Play")
    best, _ = _by_damage(cands, tied)
    if best:
        return best, "Impact"
    return min(c[0] for c in cands), None


def pick_map_mvp(mvp_counts, damage):
    """PickMapMvp @0xBA6750: most round MVPs, then damage, then ordinal id [tie rules 推测]."""
    if not mvp_counts:
        return sorted(damage, key=lambda k: (-damage[k], k))[0] if damage else None
    return sorted(mvp_counts, key=lambda k: (-mvp_counts[k], -damage.get(k, 0), k))[0]


def mk_factor(st):
    R = st["rounds"]
    if R == 0:
        return 0.0
    return sum(st["mk"][k] * (k - 1) ** 2 for k in range(2, 6)) / R


def _norm(v, a):
    d = (v - a) / a
    return d if d >= 0 else -0.8 * (1.0 - math.exp(d))


def rating_game(st):
    """MapRecord.GetImpactRating (vanilla)."""
    R = st["rounds"]
    if R == 0:
        return 0.0
    r = (1 + 0.35 * _norm(st["k"] / R, 0.59) + 0.27 * _norm(st["dmg"] / R, 76.0) + 0.15 * _norm(mk_factor(st), 0.16)
         + 0.10 * _norm(1 - st["d"] / R, 0.41) + 0.10 * _norm(st["kast"] / R, 0.70))
    return clamp(r, 0.4, 2.0)


def rating_mod(st):
    """MatchStats.Rating (quick sim: QuickAvg)."""
    R = st["rounds"]
    if R == 0:
        return 0.0
    a = QUICK_AVG
    x = (RATING_W[0] * (st["k"] / R - a[0]) / a[0] + RATING_W[1] * (st["dmg"] / R - a[1]) / a[1]
         + RATING_W[2] * (mk_factor(st) - a[2]) / a[2] + RATING_W[3] * ((1 - st["d"] / R) - a[3]) / a[3]
         + RATING_W[4] * (st["kast"] / R - a[4]) / a[4])
    return clamp(1.0 + 1.2000000476837158 * x, 0.0, 3.0)
