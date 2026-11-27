"""Headless re-implementation of SimManager / SimPlayer / SimGrenade (one round).

Spec references: spec/movement.md (M), spec/combat.md (C), spec/teamai.md (A).
All randomness comes from System.Random instances seeded through the original seed chain:
    manager.rng  = SimManager.isolatedRandom      (Random(RoundData.seed))
    player.rng   = SimPlayer.isolatedPlayerRandom (Random(manager.rng.Next(0, 1_000_000)))
Places where the original used an unseeded generator (ListExtensions.Shuffle in Wait /
changePosition) use the player's rng instead (documented deviation, M §9.4).
"""
import math

from . import data as D
from . import economy as _E
from .nav import FLT_MAX

# ---------------------------------------------------------------- constants (M §0, C §0)
DT = 1.0 / 60.0
ND = 2.0                    # SimMap.nodesDist
MS = 6.66                   # SimMap.mapSpeed
ROUND_TIME = 115.0
MAX_BOMB_TIME = 40.0
BOMB_EXP_R = 19.2
GREN_SPEED = MS * 6.6       # 43.956
FREEZE_TIME = 4.0           # sim seconds elapsed during the freeze countdown [推测: speed 1]
POST_ROUND = 4.0
VDZ = -2.0                  # viewPoint z offset
SMOKE_R = 5.6               # world radius of the smoke capsule (geometry.md §0.6)
SMOKE_DZ = -2.4
FRAME_DT = 0.25

# ---- rules['tactics'] == 'mod' only (perception / accuracy / information model constants; off = original game)
MOD_FOV_K = 1.0             # reaction delay x(1 + K*angle/180): an enemy straight behind takes twice as long
MOD_HA_K = 0.6             # [mod] holdaim: reaction x0.6 for a set holder (stationary, not blind, facing the enemy)
MOD_HA_ANGLE = 30.0        # [mod] holdaim: facing within this many degrees of the enemy at the first sight
MOD_MOVE_INACC = 0.5        # hit chance x(1 - k*speed fraction) while shooting on the move (no counter-strafe)
MOD_INFO_WINDOW = 3.0       # s: a teammate's sighting counts as current information for this long
MOD_LESS_NADES = 0.5        # share of opening utility kept by *_lessDefaultGrenades tactics
MOD_WATCH_NADE_MAX = ND * 14   # [mod] nadecap: idle (watch) smoke/fire range = the original HE range (CGP 0x6AC5E6)
# phase 3 (role-based positioning)
MOD_FORM_GAP = 0.75         # s between consecutive roles reaching the execute (about one trade window)
MOD_FORM_MAX = 4.0          # s: longest hold-back of a T waiting for his slot in the formation
MOD_FORM_RANK = {"entry": 0, "support": 1, "igl": 2, "lurker": 2, "awp": 3}
MOD_CT_DEAL = {"awp": 0, "igl": 1, "entry": 2, "support": 3, "lurker": 4}   # CT start-spot dealing order
MOD_SITE_R = 16.0           # world units: "on the site" (spec radius around the PlantSite point)
# [mod] nukefix (opt-in): CT spawn overlay per map (PROTO_V4) -- Nuke: five nav nodes on the lower level under A
MOD_NUKEFIX_CT_SPAWN = {"nuke": [[4.0, -20.0, -13.877], [2.0, -20.0, -13.877], [0.56, -20.0, -13.877],
                                 [0.56, -22.0, -13.877], [0.58, -24.0, -13.877]]}
# [mod] ctanchor (opt-in): per map / site, (anchor node, facing point) -- PROTO_CTPOS, chosen offline on even i of the
# DIAG_CTPOS records among the on-site nodes the CT reaches >= 3 s before the T; only read when the switch is on
MOD_CTANCHOR = {"ancient": {0: ((-22.22, 18.0, -3.668), (-23.73, 12.24, -3.71)), 1: ((36.0, 18.0, -3.871), (39.82, -5.15, -2.6))}}
MOD_POST_OUT = (18.0, 26.0) # post-plant retake-route spots: distance from the site (fallback, allAgressive)
_MOD_STATIC = {}            # [mod] static per-map / per-tactic geometry (pure functions of the map data)
# phase 4
MOD_SEEN_MEMORY = 5.0       # s: a T position seen by a CT stays "known" this long (approved phase-4 parameter)
# tsave trigger states (T alive, CT alive): pre-plant T round win < 10% in the phase-3 B7 table, fixed by the
# coordinating session before any tsave result (no early/late split); T2v4 removed by the user ("2打4可以尝试")
MOD_TSAVE_CELLS = frozenset([(2, 5), (1, 5), (1, 4), (1, 3)])
MOD_LOSS_BONUS = (1400, 500)  # loss bonus 1400 + 500 x loseBonus (economy.settle_round); time-up survivors forfeit it
MOD_PLANT_TIME = 3.0        # s: planting ('plantBomb' -> PLANTING, 3.0)

# PlayerState
STAY, MOVE, MOVE_DEFUSE, MOVE_FIRE, WAIT, WAIT_DEFUSE, PLANTING, DEFUSING, DEAD = range(9)
MOVING = (MOVE, MOVE_DEFUSE, MOVE_FIRE)
# TeamCallState
TC_WAITING, TC_COMPLETED, TC_PROCEEDING, TC_INTERRUPTED = range(4)
# TeamCall
(BLANK, OCCUPY, OCCUPY_RANDOM, STAY_ON_POS, LATE_CHECK, CHECK_OPP, RETURN_BOMB, PUSH, CHECK_ENEMY, LEAVE_BOMB,
 DEFUSE_BOMB, SPLIT_A, GROUP_A, ENGAGE_A, PLANT_A, DEFEND_A, SPLIT_B, GROUP_B, ENGAGE_B, PLANT_B, DEFEND_B) = range(21)
# [mod] holdflash: CT team calls that count as a normal hold (not a stack, rotation or retake)
MOD_HOLD_CALLS = frozenset((OCCUPY, OCCUPY_RANDOM, STAY_ON_POS, LATE_CHECK, CHECK_OPP, PUSH, CHECK_ENEMY))
MOD_TURN_BLIND = 0.35      # [mod] turnflash: blind time kept by a player who turned away
CALL_NAMES = ["Blank", "OccupyStartPositions", "OccupyRandomStartPositions", "StayOnPosition",
              "LateCheckOpponentPositions", "CheckOpponentPositions", "ReturnToTakeBomb", "PushPositions",
              "CheckEnemy", "LeaveBomb", "DefuseBomb", "SplitToA", "GroupToA", "EngageA", "PlantBombA",
              "DefendBombA", "SplitToB", "GroupToB", "EngageB", "PlantBombB", "DefendBombB"]
# Alert levels / sites
AL = {"Spawn": 0, "Initial": 1, "Danger": 2, "Engage": 3, "OnPlant": 4, "PlantSite": 5, "Watch": 6}
INITIAL, DANGER, ENGAGE, ONPLANT, PLANTSITE, WATCH = 1, 2, 3, 4, 5, 6
SITE = {"A": 0, "B": 1, "Any": 2, "None": 3}
S_A, S_B, S_ANY, S_NONE = 0, 1, 2, 3
ATTACK, DEFEND = 0, 1
# RoundResult
R_NOT, R_EXPLODED, R_DEFUSED, R_TIMEUP, R_ATT_KILLED, R_DEF_KILLED, R_ATT_KILLED_PLANTED, R_ATT_KILLED_EXPLODED = range(8)
RESULT_NAMES = ["NotPlayed", "BombExploded", "BombDefused", "TimeUp", "AttackKilledAll", "DefenceKilledAll",
                "AttackKilledAllBombPlanted", "AttackKilledAllBombExploaded"]

INC = ("molotov", "incgrenade")
SMOKE_FIRE = ("smokegrenade", "molotov", "incgrenade")
HE_DECOY = ("hegrenade", "decoy")


def _d3(a, b):
    return math.sqrt((a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2 + (a[2] - b[2]) ** 2)


def move_towards(px, py, pz, tx, ty, tz, s):
    dx = tx - px; dy = ty - py; dz = tz - pz
    sq = dx * dx + dy * dy + dz * dz
    if sq == 0.0 or (s >= 0.0 and s * s >= sq):
        return tx, ty, tz
    d = math.sqrt(sq)
    k = s / d
    return px + dx * k, py + dy * k, pz + dz * k


def angle_deg(a, b):
    """Vector3.Angle (degrees); 0 when either vector is ~zero."""
    na = a[0] * a[0] + a[1] * a[1] + a[2] * a[2]
    nb = b[0] * b[0] + b[1] * b[1] + b[2] * b[2]
    den = math.sqrt(na * nb)
    if den < 1e-15:
        return 0.0
    c = (a[0] * b[0] + a[1] * b[1] + a[2] * b[2]) / den
    if c > 1.0:
        c = 1.0
    elif c < -1.0:
        c = -1.0
    return math.degrees(math.acos(c))


def slerp_dir(a, b, t):
    """Vector3.Slerp restricted to the direction (only Angle() of the result is ever used).
    a is kept unit length; b any non-zero vector."""
    if t <= 0.0:
        return a
    nb = math.sqrt(b[0] * b[0] + b[1] * b[1] + b[2] * b[2])
    if nb < 1e-12:
        return a
    bx, by, bz = b[0] / nb, b[1] / nb, b[2] / nb
    if t >= 1.0:
        return (bx, by, bz)
    c = a[0] * bx + a[1] * by + a[2] * bz
    if c > 0.9999999:
        return (bx, by, bz) if t >= 1.0 else _norm((a[0] + (bx - a[0]) * t, a[1] + (by - a[1]) * t, a[2] + (bz - a[2]) * t), a)
    if c < -1.0:
        c = -1.0
    th = math.acos(c)
    s = math.sin(th)
    if s < 1e-9:
        # opposite directions: rotate about an arbitrary perpendicular axis
        px, py, pz = (-a[1], a[0], 0.0) if abs(a[2]) < 0.9 else (0.0, -a[2], a[1])
        n = math.sqrt(px * px + py * py + pz * pz)
        px, py, pz = px / n, py / n, pz / n
        ang = math.pi * t
        ca, sa = math.cos(ang), math.sin(ang)
        return (a[0] * ca + px * sa, a[1] * ca + py * sa, a[2] * ca + pz * sa)
    w1 = math.sin((1.0 - t) * th) / s
    w2 = math.sin(t * th) / s
    return _norm((a[0] * w1 + bx * w2, a[1] * w1 + by * w2, a[2] * w1 + bz * w2), a)


def _norm(v, fallback):
    n = math.sqrt(v[0] * v[0] + v[1] * v[1] + v[2] * v[2])
    if n < 1e-12:
        return fallback
    return (v[0] / n, v[1] / n, v[2] / n)


# ====================================================================== data holders
class PData:
    """Subset of PlayerData used during a round (C §1.2, economy §6)."""
    __slots__ = ("id", "nick", "role", "secondaryRole", "currentRole", "reactionTime", "reactionSpeed", "aim",
                 "pistolMastery", "scopedMastery", "clutchMastery", "currentHp", "currentArmor", "currentWeapon",
                 "currentPistol", "currentItems", "currentMoney", "timeUpSurvived", "damageMap", "aid",
                 "plantedOrDefused", "queuedDrop", "queuedBuyDrop", "queuedBuyLoadout", "queuedReceiveDrop")

    def __init__(self):
        self.damageMap = {}
        self.plantedOrDefused = False
        self.queuedDrop = []; self.queuedBuyDrop = []; self.queuedBuyLoadout = []; self.queuedReceiveDrop = []


class TP:
    __slots__ = ("p", "action", "act_on", "extra")

    def __init__(self, p, action="", act_on=-1, extra=None):
        self.p = p; self.action = action; self.act_on = act_on; self.extra = extra


class GrenadePoint:
    __slots__ = ("pos", "gtype", "side", "points", "ready", "other_ready")


class Grenade:
    __slots__ = ("gid", "owner", "route", "idx", "x", "y", "z", "speed", "reached", "effect", "pss_stopped",
                 "dis_col", "collider", "dest", "item", "mod_saw")

    def is_active(self, flying_too=False):
        return self.effect >= 0.0 if flying_too else self.effect > 0.0


class Drop:
    __slots__ = ("iid", "pos", "active")

    def __init__(self, iid, pos):
        self.iid = iid; self.pos = pos; self.active = True


class Team:
    __slots__ = ("idx", "side", "players", "handicap", "igl", "mapmod", "tac", "call", "call_timer", "opp",
                 "mod_mid", "mod_spot", "mod_lurker", "mod_tags", "mod_plan", "mod_anchor", "mod_fr",
                 "mod_seen", "mod_save", "mod_ctx", "mod_tnow", "mod_tnow_nd", "mod_now")


# ====================================================================== player
class Player:
    __slots__ = ("m", "team", "no", "pd", "x", "y", "z", "node", "path", "state", "tcs", "carrying",
                 "shift_coords", "shift_speed", "shift_wait", "timer", "wait_timer", "wait_action", "start_wait",
                 "wait_watch", "watch_pri", "switch_watch_timer", "blind_timer", "blinded_by", "last_gren_timer",
                 "avoid_flagged", "tps", "movement_speed", "fire_movement_speed", "engage_cof", "shift_not_set",
                 "dirv", "cdir", "rng", "speed_delta", "delay_t", "delayed_pos", "delayed_clear", "visible",
                 "mod_ww", "cand", "enemy", "reaction_timer", "shoot_timer", "burst_counter", "burst_delay", "last_known",
                 "fire_inv", "nn", "los_cache", "cs_pos", "cs_hit", "cs_clear", "aid", "kills_round", "mod_pend",
                 "mod_gate", "mod_rot", "mod_ha")

    def __init__(self, m, team, no, pd):
        self.m = m; self.team = team; self.no = no; self.pd = pd
        self.aid = pd.aid
        self.x = self.y = self.z = 0.0
        self.node = 0
        self.path = []
        self.state = STAY
        self.tcs = TC_WAITING
        self.carrying = False
        self.shift_coords = (0.0, 0.0, 0.0); self.shift_speed = 0.0; self.shift_wait = 0.0
        self.timer = 0.0; self.wait_timer = 0.0; self.wait_action = ""
        self.start_wait = (0.0, 0.0, 0.0); self.wait_watch = None; self.watch_pri = None
        self.switch_watch_timer = 0.0; self.blind_timer = -1.0; self.blinded_by = ""; self.last_gren_timer = -1.0
        self.avoid_flagged = False
        self.tps = []
        self.movement_speed = 1.0; self.fire_movement_speed = 1.0; self.engage_cof = 1.0
        self.shift_not_set = True
        self.dirv = (0.0, 0.0, 1.0); self.cdir = (0.0, 0.0, 1.0)   # Vector3.forward
        self.rng = None; self.speed_delta = DT
        self.delay_t = -1.0; self.delayed_pos = None; self.delayed_clear = False
        self.visible = []; self.cand = None; self.enemy = None
        self.reaction_timer = 0.0; self.shoot_timer = 0.0; self.burst_counter = 0; self.burst_delay = 0.0
        self.last_known = (0.0, 0.0, 0.0); self.fire_inv = 0.0
        self.los_cache = {}
        self.nn = None; self.cs_pos = None; self.cs_hit = False; self.cs_clear = 0.0
        self.kills_round = 0
        self.mod_ww = None          # [mod] angle assigned with the destination (crossfire stack)
        self.mod_pend = None        # [mod] orders held back by the entry formation (released when delay_t runs out)
        self.mod_gate = None        # [mod] formation follower: (site point, rank, deadline) -- no overtaking onto the site

    @property
    def pos(self):
        return (self.x, self.y, self.z)

    def alive(self):
        return self.state != DEAD

    # ---------------------------------------------------------------- init (M §4.2 / §8.1)
    def init_round(self):
        self.state = STAY
        self.watch_pri = None
        self.timer = -1.0
        self.shoot_timer = 0.0; self.blind_timer = -1.0; self.last_gren_timer = -1.0
        self.tcs = TC_WAITING
        self.carrying = False
        self.tps = []
        self.path = []
        self.cand = None; self.enemy = None
        self.movement_speed = 1.0; self.fire_movement_speed = 1.0; self.engage_cof = 1.0
        self.delay_t = -1.0
        self.mod_pend = None
        self.mod_gate = None
        self.mod_ha = False                 # [mod] holdaim: the current candidate was seen while set
        self.mod_rot = None                 # [mod] ctrot: waiting instant rotation (site, target, t0, log index)
        self.visible = []
        self.shift_not_set = True

    # ---------------------------------------------------------------- state
    def set_state(self, st, timer=-1.0):
        self.state = st
        self.watch_pri = None
        self.timer = timer
        if st == STAY:
            self.shoot_timer = 0.0; self.blind_timer = -1.0; self.last_gren_timer = -1.0
        elif st == WAIT or st == WAIT_DEFUSE:
            self.wait_timer = 0.0
            self.start_wait = (self.x, self.y, self.z)
        elif st == DEAD:
            self.blind_timer = -1.0; self.last_gren_timer = -1.0; self.delay_t = -1.0

    # ---------------------------------------------------------------- target points (M §3.5)
    def set_target(self, pos, action="", clear=True, watch=None, extra=None):
        """SetTargetPoint @0x6E3900 (full overload)."""
        self.wait_watch = watch
        if clear:
            self.tps.clear()
            if self.mod_pend is not None:       # [mod] a new order cancels a formation hold-back
                self.mod_pend = None
                self.delay_t = -1.0
            self.mod_gate = None
        self.mod_ha = False                 # [mod] holdaim: the current candidate was seen while set
        self.mod_rot = None                 # [mod] ctrot: waiting instant rotation (site, target, t0, log index)
        self.tps.append(TP(pos, action, -1, extra))
        self.proceed_set_target(False)

    def set_target_push(self, pos, action, extra=None):
        """SetTargetPoint(pos, actionId, extra) @0x6E3830: push, watch cleared."""
        self.set_target(pos, action, False, None, extra)

    def set_target_on_path(self, pos, n, action):
        self.tps.clear()
        self.tps.append(TP(pos, action, n if n > 0 else 1, None))
        self.proceed_set_target(False)

    def set_target_delay(self, delay, pos, clear):
        self.delayed_pos = pos; self.delay_t = delay; self.delayed_clear = clear

    def activate_delayed(self):
        if self.delay_t > 0:
            self.delay_t = -1.0
            if self.mod_pend is not None:
                self.m.mod_release(self)
            elif self.state != DEAD:
                self.set_target(self.delayed_pos, "", self.delayed_clear, None, None)

    def proceed_set_target(self, ignore_mff):
        self.path = []
        nav = self.m.nav
        self.node = self.m.pnode(self)
        self.move_to_position(False if self.state == MOVE_FIRE else self.avoid_flagged)
        self.create_path()
        if self.state == MOVE_DEFUSE:
            pass
        elif self.state == MOVE_FIRE and not ignore_mff:
            pass
        else:
            self.set_state(MOVE, -1.0)

    # ---------------------------------------------------------------- movement (M §3)
    def move_to_position(self, avoid_flagged=False):
        if self.path:
            return
        if not self.tps:
            return
        tp = self.tps[-1].p
        if math.sqrt((self.x - tp[0]) ** 2 + (self.y - tp[1]) ** 2 + (self.z - tp[2]) ** 2) <= ND:
            return
        nav = self.m.nav
        end = nav.nearest(tp[0], tp[1], tp[2])
        paths, lens = nav.smart_paths(self.node, end, False, avoid_flagged)
        p = self.roulette(paths, lens)
        if p is None:
            self.path = []
        else:
            p = list(p)
            if len(p) > 1:
                p.pop(0)
            self.path = p

    def roulette(self, paths, lens):
        if not paths:
            return None
        if len(paths) == 1:
            return paths[0]
        w = [(1.0 / L) ** 1.75 if L > 0 else FLT_MAX for L in lens]
        r = self.rng.NextDouble() * sum(w)
        c = 0.0
        for i in range(len(paths)):
            c += w[i]
            if c >= r:
                return paths[i]
        return paths[0]

    def create_path(self):
        m = self.m
        step = MS * self.speed_delta * self.engage_cof * self.movement_speed
        if not self.path:
            if self.state not in MOVING:
                return
            if not self.tps:
                return
            tp = self.tps[-1]
            px, py, pz = tp.p
            d = math.sqrt((self.x - px) ** 2 + (self.y - py) ** 2 + (self.z - pz) ** 2)
            if d > step:
                self.x, self.y, self.z = move_towards(self.x, self.y, self.z, px, py, pz, step * self.fire_movement_speed)
                return
            m.proceed_player_action(self, tp.action, tp.extra)
            if self.state in MOVING:
                if len(self.tps) != 1:
                    if self.tps:
                        self.tps.pop()
                    self.proceed_set_target(True)
                else:
                    t = self.team
                    ns = WAIT_DEFUSE if (t.side == DEFEND and t.call in (ENGAGE_A, ENGAGE_B, DEFUSE_BOMB)) else WAIT
                    self.set_state(ns, -1.0)
                    if m.tmod:
                        w = [self.mod_ww] if self.mod_ww is not None else m.mod_watch(self)   # [mod] one angle
                        self.mod_ww = None
                        if w:
                            self.wait_watch = w
                    if self.tcs == TC_PROCEEDING and self.delay_t <= 0:
                        self.tcs = TC_COMPLETED
            return
        node = self.path[0]
        nx, ny, nz = m.nav.P[node]
        if node not in m.nav.tele:
            self.x, self.y, self.z = move_towards(self.x, self.y, self.z, nx, ny, nz, step * self.fire_movement_speed)
        else:
            self.x, self.y, self.z = nx, ny, nz
        self.dirv = (nx - self.x, ny - self.y, nz - self.z)
        if math.sqrt((self.x - nx) ** 2 + (self.y - ny) ** 2 + (self.z - nz) ** 2) < step:
            self.node = node
            self.path.pop(0)
            if self.tps:
                tp = self.tps[-1]
                if tp.act_on > 0:
                    tp.act_on -= 1
                    if tp.act_on == 0:
                        m.proceed_player_action(self, tp.action, tp.extra)
                        tp.action = ""

    def shift(self, ignore_cof=False):
        dt = self.speed_delta
        if self.shift_wait > 0:
            self.shift_wait -= dt
            return
        step = self.shift_speed * dt * (1.0 if ignore_cof else self.engage_cof)
        sx, sy, sz = self.shift_coords
        self.x, self.y, self.z = move_towards(self.x, self.y, self.z, sx, sy, sz, step)
        self.dirv = (sx - self.x, sy - self.y, sz - self.z)
        if dt * self.shift_speed > math.sqrt((self.x - sx) ** 2 + (self.y - sy) ** 2 + (self.z - sz) ** 2):
            rng = self.rng
            if rng.NextDouble() > 0.66:
                self.shift_wait = rng.NextDouble() * (2.0 / MS)
            self.shift_speed = (rng.NextDouble() * 0.7 + 0.3) * MS
            bx, by, bz = self.m.nav.P[self.node]
            x = rng.NextDouble() * ND - 0.5 * ND
            y = rng.NextDouble() * ND - 0.5 * ND
            self.shift_coords = (bx + x, by + y, bz)

    def wait(self, next_on_fire=False):
        if next_on_fire:
            return
        m = self.m; rng = self.rng; dt = self.speed_delta
        self.wait_timer -= dt
        if self.wait_timer <= 0:
            t = self.team
            if t.side == DEFEND and t.call in (ENGAGE_A, ENGAGE_B, DEFUSE_BOMB):
                self.set_state(WAIT_DEFUSE, -1.0)
                return
            if self.wait_action == "changePosition" and rng.NextDouble() > 0.5:
                self.wait_action = "shift"
            else:
                self.wait_action = ("shift", "holdPosition", "changePosition")[rng.Next(0, 3)]
            if self.delay_t > 0 and self.wait_action == "changePosition":
                self.wait_action = "shift"
            a = self.wait_action
            if a == "shift":
                self.wait_timer = rng.NextDouble() * 1.8 + 0.2
                self.shift_wait = rng.range_f(0.0, 2.0 / MS)
                self.shift_speed = rng.range_f(0.3, 1.0) * MS
                x = rng.range_f(-0.5 * ND, 0.5 * ND)
                y = rng.range_f(-0.5 * ND, 0.5 * ND)
                self.shift_coords = (self.x + x, self.y + y, self.z)
            elif a == "changePosition":
                nav = m.nav
                self.node = m.pnode(self)
                self.movement_speed = 0.5
                self.wait_timer = rng.range_f(0.5, 2.0)
                center = self.start_wait if rng.NextDouble() > 0.38 else (self.x, self.y, self.z)
                cand = nav.nearest_nodes(center, ND * 3)
                # ListExtensions.Shuffle uses the unseeded global MyRandom in the original;
                # here: Fisher-Yates on the player's rng (deterministic) [偏离, M §9.4]
                for n in range(len(cand) - 1, 0, -1):
                    k = int(rng.range_f(0, n + 1))
                    if k > n:
                        k = n
                    cand[k], cand[n] = cand[n], cand[k]
                pick = None
                for n in cand:
                    p = nav.generate_path(self.node, n, True, False)
                    if p is not None and len(p) <= 5:
                        pick = n
                        break
                if pick is None:
                    pick = cand[0]
                self.tps.clear()
                self.tps.append(TP(nav.P[pick], "", -1, None))
                self.path = []
            else:
                self.wait_timer = rng.range_f(1.0, 3.0) if a == "holdPosition" else rng.range_f(0.0, 1.0)
            self.switch_watch_timer = 0.0
        a = self.wait_action
        if a == "changePosition":
            self.move_to_position(False)
        elif a == "shift":
            self.shift(False)
        self.switch_watch_timer -= dt
        if self.switch_watch_timer <= 0:
            self.switch_watch_timer = rng.NextDouble() * 0.45 + 0.4
            ww = self.wait_watch
            if ww:
                c = ww[rng.Next(0, len(ww))]
                jx = rng.NextDouble() * (4 * ND) - 2 * ND
                jy = rng.range_f(-2 * ND, 2 * ND)
                self.watch_pri = (c[0] + jx, c[1] + jy, c[2])
                side = self.team.side
                if rng.NextDouble() > (0.66 if side == ATTACK else 0.88) and not (m.tmod and m.mod_hold_util(self.team)):
                    n = m.nav.nearest(*self.watch_pri)
                    npos = m.nav.P[n]
                    if not m.tmod or m.mod_watch_nade_ok(self, npos):     # [mod] nadecap / nadelos
                        m.try_throw("smokegrenade", self, npos, False, False)
                        m.try_throw("molotov" if side == ATTACK else "incgrenade", self, npos, False, False)

    # ---------------------------------------------------------------- per tick (M §3.1)
    def on_update(self, dt):
        self.speed_delta = dt
        if self.delay_t > 0:
            self.delay_t -= dt
            if self.delay_t <= 0 and self.state != DEAD:
                if self.mod_pend is not None:
                    self.m.mod_release(self)
                else:
                    self.set_target(self.delayed_pos, "", self.delayed_clear, None, None)
        st = self.state
        if st == DEAD or st == STAY:
            return
        blocked = self.check_grenades() if (self.m.grenades or self.fire_inv > 0 or self.blind_timer > -1
                                             or self.last_gren_timer > -1) else False
        st = self.state
        if st != PLANTING and st != DEFUSING:
            self.check_enemies()
        st = self.state
        if st == MOVE or st == MOVE_DEFUSE:
            self.fire_movement_speed = 0.0 if blocked else 1.0
            self.movement_speed = 1.0
            self.move_to_position(False)
        elif st == MOVE_FIRE:
            self.fire_movement_speed = 1.0
            self.movement_speed = 1.0
            self.move_to_position(False)
        elif st == WAIT or st == WAIT_DEFUSE:
            self.wait(blocked)
        elif st == PLANTING:
            if self.timer > 0:
                self.timer -= dt
            else:
                self.m.proceed_player_action(self, "bombPlanted", None)
            return
        elif st == DEFUSING:
            if self.timer > 0:
                self.timer -= dt
            else:
                self.m.proceed_player_action(self, "bombDefused", None)
            return
        if self.mod_gate is not None and self.m.mod_gated(self):
            return                              # [mod] formation: waits at the site edge for the players ahead
        self.create_path()
        wp = self.watch_pri
        if wp is not None and (wp[0] * wp[0] + wp[1] * wp[1] + wp[2] * wp[2]) >= 1e-10:
            self.dirv = (wp[0] - self.x, wp[1] - self.y, wp[2] - self.z)

    # ---------------------------------------------------------------- fire (M §6)
    def check_grenades(self):
        m = self.m; dt = self.speed_delta
        if self.fire_inv > 0:
            self.fire_inv -= dt
        blocked = False; want_smoke = False
        for g in list(m.grenades):
            if not g.is_active(False) or g.item not in INC:
                continue
            R = ND * 6 * D.item(g.item)["effectRadius"]
            gp = (g.x, g.y, g.z)
            if math.sqrt((self.x - gp[0]) ** 2 + (self.y - gp[1]) ** 2 + (self.z - gp[2]) ** 2) <= R:
                if self.fire_inv <= 0:
                    self.fire_inv = 0.2
                    m.perform_shooting(g.owner, self, 0.0, 0.0, g.item)
                    if self.state == DEAD:
                        return False
                if self.state == MOVE_FIRE:
                    continue
                want_smoke = want_smoke or m.check_grenade_possibility("smokegrenade", self, (self.x, self.y, self.z), True)
                esc = m.nav.escape_nodes((self.x, self.y, self.z), ND * 5, gp, R * 1.5)
                if esc:
                    P = m.nav.P
                    esc.sort(key=lambda n: _d3(P[n], (self.x, self.y, self.z)))
                    k = int(math.ceil(len(esc) * 0.2))
                    node = esc[self.rng.Next(0, k)]
                    self.set_state(MOVE_FIRE, -1.0)
                    self.set_target(P[node], "", False, None, None)
            elif self.state in (MOVE, MOVE_DEFUSE, WAIT, WAIT_DEFUSE):
                step = MS * dt * self.engage_cof * self.movement_speed
                if self.path:
                    q = m.nav.P[self.path[0]]
                    nxt = move_towards(self.x, self.y, self.z, q[0], q[1], q[2], step)
                elif self.tps and _d3((self.x, self.y, self.z), self.tps[-1].p) > step:
                    q = self.tps[-1].p
                    nxt = move_towards(self.x, self.y, self.z, q[0], q[1], q[2], step)
                else:
                    continue
                if _d3(nxt, gp) <= R:
                    blocked = True
        if want_smoke:
            m.try_throw("smokegrenade", self, (self.x, self.y, self.z), True, False)
        if self.blind_timer > -1:
            self.blind_timer = max(-1.0, self.blind_timer - dt)
        if self.last_gren_timer > -1:
            self.last_gren_timer = max(-1.0, self.last_gren_timer - dt)
        return blocked

    # ---------------------------------------------------------------- CheckEnemies (C §3)
    def check_enemies(self):
        m = self.m; pd = self.pd; team = self.team; dt = self.speed_delta
        mod = team.handicap + team.igl + team.mapmod
        if mod < 0.25:
            mod = 0.25
        if pd.currentWeapon == "" and mod > 1:
            mod = 1.0
        defend = team.side == DEFEND
        cb = defend and not (m.mod_ctpre and m.bomb_planted != S_NONE)     # [mod] ctpre
        rt_eff = (0.88 if cb else 1.0) * pd.reactionTime / mod
        rs_eff = (1.15 if cb else 1.0) * pd.reactionSpeed
        tgt = 1.0
        # ---- visibility scan
        visible = []
        closest = None
        sx, sy, sz = self.x, self.y, self.z
        if not m.check_sphere(self):
            dmin = FLT_MAX
            row = m.los.cls[m.pnode(self)]
            pnode = m.pnode
            for e in team.opp.players:
                if e.state == DEAD:
                    continue
                if row[pnode(e)] == 0:          # coarse table: blocked for every node pair
                    continue
                if m.visible_exact(self, e):
                    visible.append(e)
                    d = math.sqrt((sx - e.x) ** 2 + (sy - e.y) ** 2 + (sz - e.z) ** 2)
                    if d < dmin:
                        dmin = d; closest = e
        self.visible = visible
        # ---- target state machine
        en = self.enemy
        if en is not None:
            if en.state != DEAD and en in visible:
                self.dirv = (en.x - sx, en.y - sy, en.z - sz)
                self.last_known = (en.x, en.y, en.z)
            else:
                self.reaction_timer -= dt
                if self.reaction_timer > 0:
                    self.dirv = (en.x - sx, en.y - sy, en.z - sz)
                else:
                    if en.state != DEAD:
                        m.try_throw("hegrenade", self, self.last_known, False, False)
                    self.enemy = None
                    self.reaction_timer = rt_eff
        elif self.cand is not None:
            c = self.cand
            if c.state != DEAD and c in visible:
                self.reaction_timer -= dt
                if self.reaction_timer <= 0:
                    self.enemy = c
                    self.dirv = (c.x - sx, c.y - sy, c.z - sz)
                    self.cand = None
                    if self.mod_ha:
                        self.mod_ha = False                         # [mod] holdaim: already aimed, no turn needed
                        nd = math.sqrt(self.dirv[0] ** 2 + self.dirv[1] ** 2 + self.dirv[2] ** 2)
                        if nd > 1e-9:
                            self.cdir = (self.dirv[0] / nd, self.dirv[1] / nd, self.dirv[2] / nd)
                    self.reaction_timer = rt_eff
                    m.ev("spot", actor=self.aid, target=c.aid)
                    if m.tmod:
                        m.mod_contact(self, c)
                    w = pd.currentWeapon or pd.currentPistol
                    if not w:
                        return
                    it = D.item(w)
                    bl = it["burstLength"]
                    self.burst_counter = max(1, self.rng.Next(int(bl[0]), int(bl[1])))
                    self.burst_delay = 0.0
                    if team.call in (ENGAGE_A, ENGAGE_B):
                        cp = (c.x, c.y, c.z)
                        m.try_throw("molotov" if team.side == ATTACK else "incgrenade", self, cp, False, False)
                        if self.rng.NextDouble() > 0.75:
                            m.try_throw("hegrenade", self, cp, False, True)
            else:
                self.cand = None
        else:
            if closest is not None:
                self.cand = closest
                if m.tmod:
                    # [mod] acquisition delay grows with the angle between the current facing and the enemy
                    a = angle_deg(self.cdir, (closest.x - sx, closest.y - sy, closest.z - sz))
                    self.mod_ha = (m.mod_holdaim and a <= MOD_HA_ANGLE and self.state not in MOVING
                                   and self.blind_timer <= 0)
                    if self.mod_ha:
                        self.reaction_timer = rt_eff * MOD_HA_K     # [mod] holdaim: set holder, first shot
                    else:
                        self.reaction_timer = rt_eff * (1.0 + MOD_FOV_K * a / 180.0)
                else:
                    self.reaction_timer = rt_eff
        if self.cand is not None:
            tgt = 0.5
            self.watch_pri = None
        if self.shoot_timer > 0:
            self.shoot_timer -= dt
        # ---- turning
        en = self.enemy
        if self.blind_timer <= 0:
            fast = False
            if en is not None and pd.currentWeapon != "":
                if math.sqrt((sx - en.x) ** 2 + (sy - en.y) ** 2 + (sz - en.z) ** 2) <= ND * 6 * 1.5 \
                        and D.itype(pd.currentWeapon) != D.SCOPED:
                    fast = True
            t = rs_eff * mod * dt * (2.0 if fast else 1.0)
            self.cdir = slerp_dir(self.cdir, self.dirv, t)
        if en is None:
            self.shift_not_set = True
        else:
            tgt = 0.25
            self.watch_pri = None
            ang = angle_deg(self.cdir, self.dirv)
            if ang <= 10.0:
                if self.state != WAIT and self.state != WAIT_DEFUSE:
                    if self.shift_not_set:
                        self.shift_not_set = False
                        rng = self.rng
                        self.shift_wait = rng.NextDouble() * (2.0 / MS)
                        self.shift_speed = (rng.NextDouble() * 0.7 + 0.3) * MS
                        x = rng.NextDouble() * ND - 0.5 * ND
                        y = rng.NextDouble() * ND - 0.5 * ND
                        self.shift_coords = (self.x + x, self.y + y, self.z)
                    self.shift(True)
                self.burst_delay -= dt
                tgt = 0.1
                if self.burst_delay <= 0 and self.shoot_timer <= 0:
                    tgt = 0.0
                    d = math.sqrt((self.x - en.x) ** 2 + (self.y - en.y) ** 2 + (self.z - en.z) ** 2)
                    m.perform_shooting(self, en, d, (10.0 - ang) / 10.0, "")
                    w = pd.currentWeapon or pd.currentPistol
                    it = D.item(w) if w else None
                    if it is not None:
                        self.shoot_timer = it["fireRate"]
                        self.burst_counter -= 1
                        if self.burst_counter <= 0:
                            bl = it["burstLength"]
                            self.burst_counter = max(1, self.rng.Next(int(bl[0]), int(bl[1])))
                            self.burst_delay = it["burstDelay"]
        # ---- engageEnemySpeedCof smoothing (M §5.1)
        cof = self.engage_cof
        if abs(cof - tgt) <= dt:
            cof = tgt
        elif cof > tgt:
            cof -= dt * 0.75
        else:
            cof += dt * 1.25
        if self.state == MOVE_FIRE:
            cof = 1.0
        self.engage_cof = cof
        # ---- utility while engaging
        if len(visible) > 1:
            pts = []
            hc2 = (ND * 2.5) ** 2
            for i in range(len(visible)):
                a = visible[i]
                for j in range(i + 1, len(visible)):
                    b = visible[j]
                    if (a.x - b.x) ** 2 + (a.y - b.y) ** 2 + (a.z - b.z) ** 2 < hc2:
                        di = (a.x - self.x) ** 2 + (a.y - self.y) ** 2 + (a.z - self.z) ** 2
                        dj = (b.x - self.x) ** 2 + (b.y - self.y) ** 2 + (b.z - self.z) ** 2
                        if dj < di:
                            pts.append(((b.x, b.y, b.z), dj))
                        else:
                            pts.append(((a.x, a.y, a.z), di))
            if pts:
                pts.sort(key=lambda q: q[1])
                m.try_throw("hegrenade", self, pts[0][0], False, True)
        if visible and team.call in (ENGAGE_A, ENGAGE_B, DEFEND_A, DEFEND_B):
            far = sorted(visible, key=lambda e: (e.x - self.x) ** 2 + (e.y - self.y) ** 2 + (e.z - self.z) ** 2)[-1]
            m.try_throw("flashbang", self, (far.x, far.y, far.z), False, False)
        elif visible and m.mod_hf and m.mod_hold_state(team):
            m.mod_hold_flash(self, visible)         # [mod] holdflash
        m.check_for_drop(self, len(visible) > 0)
        if visible and self.state == MOVE_DEFUSE:
            self.set_state(WAIT_DEFUSE, -1.0)
        if not visible and self.state == WAIT_DEFUSE:
            m.try_to_defuse(self)


# ====================================================================== manager
class Manager:
    """One round of SimManager.  Build with Manager(...), then call run()."""

    def __init__(self, map_name, mj, nav, los, teams, seed, tactics, decisive_type, pistol_round,
                 picked_carrier_id=None, record_frames=True, rules=None):
        """teams: [attack Team, defence Team] (players built, PData filled, buys executed).
        tactics: (attack TacticsData|None, defence TacticsData|None)."""
        from .rng import NetRandom
        self.map_name = map_name
        self.mj = mj; self.nav = nav; self.los = los
        # Plugin balance rules (absent = original game).  scoped_close: distance under which scoped weapons get
        # the x0.15 hit penalty (original ND*6*1.5 = 18 map units, PerformShooting @0x6B2E20).
        self.scoped_close = float((rules or {}).get("scoped_close", ND * 6 * 1.5))
        # rules['tactics']: 'original' (default) | 'mod' (tactical-AI / perception fixes, see MOD_* constants).
        # The mod stream is created only in mod and never touches the original seed chain.
        self.tmod = (rules or {}).get("tactics", "original") == "mod"
        self.mrng = None
        if self.tmod:
            import hashlib
            h = hashlib.sha256(f"{seed}|mod".encode()).digest()
            self.mrng = NetRandom(int.from_bytes(h[:4], "big") & 0x7FFFFFFF)
        # per-mechanism switches for testing, e.g. rules['mod_off'] = ['lurk', 'save', 'less']
        self.mod_off = frozenset((rules or {}).get("mod_off", ())) if self.tmod else frozenset()
        # opt-in mod switches, e.g. rules['mod_on'] = ['nadelos']
        self.mod_on = frozenset((rules or {}).get("mod_on", ())) if self.tmod else frozenset()
        self.mod_ctpre = "ctpre" in self.mod_on            # [mod] ctpre (opt-in): CT side bonus only before the plant
        self.mod_nukefix = "nukefix" in self.mod_on and map_name in MOD_NUKEFIX_CT_SPAWN
        if self.mod_nukefix:
            # [mod] nukefix: CT spawn overlay (the map data itself is unchanged)
            self.mj = dict(mj, spawn=dict(mj["spawn"], CT=MOD_NUKEFIX_CT_SPAWN[map_name]))
        self.mod_holdaim = "holdaim" in self.mod_on        # [mod] holdaim (opt-in): a set holder gets the first shot
        # [mod] ctrot (opt-in): the CT instant rotation on a T SplitTo waits for real CT information
        self.mod_ctrot = "ctrot" in self.mod_on
        self.mod_ctrot_log = []; self.mod_ctrot_death = {}; self.mod_ctrot_k = 0
        self.mod_hf = "holdflash" in self.mod_on        # [mod] CT holders flash on sight
        self.mod_tf = "turnflash" in self.mod_on        # [mod] players may turn away from a flash they saw coming
        self.mod_turn_ev = {}           # [mod] turnflash: extra field of the next blind event
        self.teams = teams
        teams[0].opp = teams[1]; teams[1].opp = teams[0]
        self.events = []
        self.record_frames = record_frames
        self.frames = {"dt": FRAME_DT, "players": [], "x": [], "y": [], "hp": []}
        self._frame_order = None
        self.grenades = []
        self.drops = []
        self.gid = 0
        self.total = 0.0
        self.round_timer = ROUND_TIME
        self.round_timer_running = False
        self.bomb_planted = S_NONE
        self.tbe = 0.0
        self.bomb_fast = False
        self.explode_at = None
        self.explode_started = False
        self.round_finished = False
        self.finish_total = None
        self.result = R_NOT
        self.exploded_when_finished = False
        self.bomb_pos = (0.0, 0.0, 0.0)
        self.check_gp_timer = 0.0
        self.mod_tick = 0                       # [mod] phase 4: tick counter for the 0.25 s checks
        self.freeze = FREEZE_TIME
        self.plant_site = None
        self._first_kill = False
        self.shots = 0
        # --- StartNextRound (M §8.1)
        self.rng = NetRandom(seed)
        self.is_decisive = decisive_type in (2, 3, 4)
        self.is_pistol = pistol_round
        self.ct_save = False
        atac, dtac = tactics
        teams[0].tac = atac; teams[1].tac = dtac
        if not self.is_decisive and dtac is not None:
            if "bomb_ct_alwaysRetake" in dtac.get("bombPlantedRules", []):
                self.is_decisive = True
            elif "bomb_ct_saveIfLessOrEqual" in dtac.get("bombPlantedRules", []):
                self.ct_save = True
        carrier = self.rng.Next(0, 5)
        self.picked_carrier = None
        pref = picked_carrier_id or (atac.get("customBombCarrier") if atac else None)
        if pref:
            for j, p in enumerate(teams[0].players):
                if p.pd.id == pref:
                    carrier = j; self.picked_carrier = p
                    break
        spawn = self.mj["spawn"]                # [mod] nukefix: the overlay when on (else the map data, as before)
        for t in teams:
            t.call = BLANK
            t.call_timer = 0.0
            sp = spawn["T"] if t.side == ATTACK else spawn["CT"]
            for j, p in enumerate(t.players):
                p.rng = NetRandom(self.rng.Next(0, 1000000))
                p.init_round()
                pos = sp[j] if j < len(sp) else sp[0]
                p.x, p.y, p.z = float(pos[0]), float(pos[1]), float(pos[2])
                p.nn = None
                p.node = self.pnode(p)
                if t.side == ATTACK and j == carrier:
                    p.carrying = True
                    p.pd.currentItems.insert(0, "c4")
        self.carrier_start = carrier
        # grenade points (StartGameplay) - one NextDouble each
        self.gpoints = []
        for g in mj["grenades"]:
            gp = GrenadePoint()
            gp.pos = tuple(g["from"]); gp.gtype = g["type"]; gp.side = ATTACK if g["side"] == "T" else DEFEND
            gp.points = [tuple(q) for q in g["points"]]
            gp.ready = self.rng.f() >= (0.7 if gp.gtype in INC else 0.33)
            gp.other_ready = False
            self.gpoints.append(gp)
        self.all_players = teams[0].players + teams[1].players
        self._mod_tp = {}              # [mod] threat-point cache per (node, side)
        for t in teams:
            t.mod_mid = None            # [mod] CT mid rule drawn at round start (None = none / already used)
            t.mod_spot = None           # [mod] (time, site) of this team's latest sighting
            t.mod_lurker = None         # [mod] basic_t_lurkPlay: the lurking player
            t.mod_plan = None           # [mod] CT role-fixed set-up of this round {player: (spot, zone)}
            t.mod_anchor = None         # [mod] CT fixed site holders {site: player}
            t.mod_fr = None             # [mod] T entry formation of the current execute {player: rank}
            t.mod_seen = {}             # [mod] phase 4: enemy -> (time, position) when this team last acquired him
            t.mod_save = False          # [mod] phase 4: T team is saving (tsave)
            t.mod_tnow = None           # [mod] topen_now: (time, site) of this round's trigger, None = not yet
            t.mod_tnow_nd = 0           # [mod] topen_now: dead players at the last check
            t.mod_now = False           # [mod] topen_now: the next Engage skips the entry formation
            br = (t.tac or {}).get("basicRules", []) if self.tmod else []
            t.mod_tags = frozenset(r.split("_", 2)[2] for r in br if r.startswith(("basic_t_", "basic_ct_")))
        if self.tmod and "less" not in self.mod_off:
            for gp in self.gpoints:
                t = teams[0] if gp.side == ATTACK else teams[1]
                if "lessDefaultGrenades" in t.mod_tags and gp.ready and self.mrng.f() >= MOD_LESS_NADES:
                    gp.ready = False        # [mod] lessDefaultGrenades: part of the opening lineups is not thrown

    # ------------------------------------------------------------------ events
    def ev(self, kind, **kw):
        kw["t"] = round(self.total - self.freeze, 3)
        kw["kind"] = kind
        if self.round_finished:
            kw["post"] = True
        self.events.append(kw)

    # ------------------------------------------------------------------ main loop
    def run(self, max_time=400.0):
        # freeze countdown: players in Stay, nothing else can happen (M §8.2)
        self.total += self.freeze
        self.round_timer_running = True
        for t in self.teams:
            self.proceed_team_call(t, OCCUPY, 0.0)
        frame_every = int(round(FRAME_DT / DT))
        tick = 0
        while True:
            if self.record_frames and tick % frame_every == 0:
                self._frame()
            self.on_update()
            tick += 1
            if self.explode_at is not None and self.total >= self.explode_at - 1e-9:
                self.explode_at = None
                self.do_round_finished(R_EXPLODED)
            if self.round_finished and self.total >= self.finish_total + POST_ROUND - 1e-9:
                break
            if self.total > max_time:     # safety net, should never trigger
                if not self.round_finished:
                    self.do_round_finished(R_TIMEUP)
                break
        if self.result == R_ATT_KILLED_PLANTED and self.exploded_when_finished:
            self.result = R_ATT_KILLED_EXPLODED
        if self.record_frames:
            self._frame()
        self.ticks = tick
        return self.result

    def _frame(self):
        f = self.frames
        if self._frame_order is None:
            self._frame_order = sorted(self.all_players, key=lambda q: q.aid)
            f["players"] = [p.aid for p in self._frame_order]
        f["x"].append([round(p.x, 2) for p in self._frame_order])
        f["y"].append([round(p.y, 2) for p in self._frame_order])
        f["hp"].append([max(0, p.pd.currentHp) for p in self._frame_order])

    def on_update(self):
        dt = DT
        self.total += dt
        if self.round_timer_running:
            self.round_timer -= dt
            if self.round_timer < 0:
                self.round_timer = -1.0
                self.round_timer_running = False
                self.do_round_finished(R_TIMEUP)
        if self.mod_ctrot and not self.round_finished:
            self.mod_ctrot_k += 1
            if self.mod_ctrot_k % 15 == 0:
                self.mod_ctrot_check()             # [mod] ctrot: waiting rotations, every 0.25 s
        if self.tmod and "tsave" not in self.mod_off and self.bomb_planted == S_NONE and not self.round_finished:
            self.mod_tick += 1
            if self.mod_tick % 15 == 0:
                self.mod_tsave_check()          # [mod] phase 4: the Ts save when the round is lost
        if self.tbe > 0:
            self.tbe -= dt
            t = self.tbe
            if not self.bomb_fast and t < 10:
                self.bomb_fast = True
                Dt = self.teams[1]; At = self.teams[0]
                if Dt.call != DEFUSE_BOMB and not self.team_has_active_defuser(Dt):
                    a_d = self.alive_count(Dt)
                    a_a = self.alive_count(At)
                    if a_a == 0 or a_d >= a_a + 2:
                        if self.select_bomb_defuser(Dt) is not None:
                            self.proceed_team_call(Dt, DEFUSE_BOMB, 0.0)
                        elif Dt.call != LEAVE_BOMB:
                            self.proceed_team_call(Dt, LEAVE_BOMB, 0.0)
                    elif Dt.call != LEAVE_BOMB:
                        self.proceed_team_call(Dt, LEAVE_BOMB, 0.0)
                if At.call != LEAVE_BOMB and Dt.call != DEFUSE_BOMB and not self.team_has_active_defuser(Dt):
                    self.proceed_team_call(At, LEAVE_BOMB, 0.0)
            if t <= 1.75 and not self.explode_started:
                self.explode_started = True
                self.explode_at = self.total + 1.5
        if self.tmod and "topen_now" in self.mod_on and not self.round_finished:
            self.mod_tinfo_n = getattr(self, "mod_tinfo_n", 0) + 1
            if self.mod_tinfo_n % 15 == 0:
                self.mod_tinfo_tick(self.teams[0])      # [mod] topen_now
        idle0 = idle1 = False
        for i, team in enumerate(self.teams):
            busy = 0
            for p in team.players:
                if p.state != DEAD:
                    p.on_update(dt)
                else:
                    p.speed_delta = dt
                    if p.delay_t > 0:
                        p.delay_t -= dt
                if p.state == DEAD or p.tcs != TC_PROCEEDING:
                    continue
                if not p.carrying:
                    busy += 1
                elif len(p.path) >= 5:
                    busy += 1
                else:
                    busy += (p.state == PLANTING) + (p.state == DEFUSING)
            if i == 0:
                idle0 = busy == 0
            else:
                idle1 = busy == 0
        for i, team in enumerate(self.teams):
            if idle0 if i == 0 else idle1:
                if team.call_timer >= 0:
                    team.call_timer -= dt
                else:
                    self.team_call_decision(team)
        if self.grenades:
            for g in list(self.grenades):
                self.grenade_update(g, dt)
                if g.reached and g.effect < -1.0:
                    if g in self.grenades:
                        self.grenades.remove(g)
        if not self.round_timer_running:
            return
        self.check_gp_timer -= dt
        if self.check_gp_timer < 0:
            self.check_gp_timer = 1.0
            self.check_grenade_points()

    # ------------------------------------------------------------------ LOS
    def check_sphere(self, p):
        """CheckSphere(viewPoint, 0.1): static geometry (exact, cached with the exact clearance:
        the answer cannot change while the view point stays within |clearance - 0.1| of the point
        where it was computed) + smoke spheres."""
        x, y, z = p.x, p.y, p.z
        cp = p.cs_pos
        if cp is not None:
            dx = x - cp[0]; dy = y - cp[1]; dz = z - cp[2]
            lim = p.cs_clear
            if dx * dx + dy * dy + dz * dz < lim * lim:
                hit = p.cs_hit
            else:
                cp = None
        if cp is None:
            hit, clr = self.los.check_sphere(x, y, z)
            p.cs_pos = (x, y, z); p.cs_hit = hit; p.cs_clear = abs(clr - 0.1) * 0.999
        if hit:
            return True
        if self.grenades:
            for g in self.grenades:
                if g.collider and g.item == "smokegrenade":
                    cx, cy, cz = g.dest[0], g.dest[1], g.dest[2] + SMOKE_DZ
                    if (x - cx) ** 2 + (y - cy) ** 2 + (z + VDZ - cz) ** 2 <= (SMOKE_R + 0.1) ** 2:
                        return True
        return False

    def pnode(self, p):
        """FindNearestNode(p.pos) with an exact incremental cache: the cached node stays nearest
        while the player moved less than half the gap between nearest and second nearest."""
        c = p.nn
        x = p.x; y = p.y; z = p.z
        if c is not None:
            dx = x - c[0]; dy = y - c[1]; dz = z - c[2]
            if dx * dx + dy * dy + dz * dz < c[4]:
                return c[3]
        n, d1, d2 = self.nav.nearest2(x, y, z)
        sl = (d2 - d1) * 0.5
        p.nn = (x, y, z, n, sl * sl)
        return n

    def visible(self, a, b):
        """Linecast(a.view -> b.view) not blocked (static geometry + smoke)."""
        if self.los.cls[self.pnode(a)][self.pnode(b)] == 0:
            return False
        return self.visible_exact(a, b)

    def visible_exact(self, a, b):
        los = self.los
        ax = a.x; ay = a.y; az = a.z; bx = b.x; by = b.y; bz = b.z
        c = a.los_cache.get(b)
        res = None
        if c is not None:
            dax = ax - c[0]; day = ay - c[1]; daz = az - c[2]
            dbx = bx - c[3]; dby = by - c[4]; dbz = bz - c[5]
            da = dax * dax + day * day + daz * daz; db = dbx * dbx + dby * dby + dbz * dbz
            if da == 0.0 and db == 0.0:
                res = c[7]
            elif not c[7] and ((da < c[6] and db < c[6]) or
                               (c[10] >= 0 and los.tri_blocks(c[10], ax, ay, az + VDZ, bx, by, bz + VDZ))):
                # blocked: within the margin of, or still crossing, the same front face
                res = False
                if da >= c[6] or db >= c[6]:
                    a.los_cache[b] = (ax, ay, az, bx, by, bz, 0.0, False, c[8], c[9], c[10])
            elif da < c[6] and db < c[6] and c[8] >= 0:
                # clear: the cached band of (ca, cb) covers the mu-tube of the original segment
                # (centre-line deviation <= 1.41 m + mu <= 0.5 m < one 2 m cell), so every triangle
                # the moved segment could touch was in the bound -> still clear (geom.linecast_pair)
                res = c[7]
        if res is None:
            # both directions in one pass; the reverse result is cached for b (exact reuse rules)
            bab, mab, bba, mba, ca, cb, kab, kba = los.linecast_pair(ax, ay, az + VDZ, bx, by, bz + VDZ)
            res = not bab
            mab *= 0.999; mba *= 0.999
            a.los_cache[b] = (ax, ay, az, bx, by, bz, mab * mab, res, ca, cb, kab)
            b.los_cache[a] = (bx, by, bz, ax, ay, az, mba * mba, not bba, cb, ca, kba)
            los.n_exact += 1
        if not res:
            return False
        if self.grenades:
            return not self._smoke_blocks((ax, ay, az + VDZ), (bx, by, bz + VDZ))
        return True

    def point_visible(self, pt, p):
        """Linecast(pt + view -> p.view) (flash / flash-teammate checks)."""
        na = self.nav.nearest(pt[0], pt[1], pt[2])
        nb = self.pnode(p)
        if not self.los.clear_between(na, nb, pt, (p.x, p.y, p.z)):
            return False
        if self.grenades:
            return not self._smoke_blocks((pt[0], pt[1], pt[2] + VDZ), (p.x, p.y, p.z + VDZ))
        return True

    def _smoke_blocks(self, a, b):
        """A segment entering an active smoke sphere from outside is blocked (convex collider:
        a ray starting inside is not reported)."""
        for g in self.grenades:
            if not (g.collider and g.item == "smokegrenade"):
                continue
            cx, cy, cz = g.dest[0], g.dest[1], g.dest[2] + SMOKE_DZ
            ox, oy, oz = a[0] - cx, a[1] - cy, a[2] - cz
            r2 = SMOKE_R * SMOKE_R
            if ox * ox + oy * oy + oz * oz <= r2:
                continue
            dx, dy, dz = b[0] - a[0], b[1] - a[1], b[2] - a[2]
            A = dx * dx + dy * dy + dz * dz
            if A == 0:
                continue
            B = 2 * (ox * dx + oy * dy + oz * dz)
            C = ox * ox + oy * oy + oz * oz - r2
            disc = B * B - 4 * A * C
            if disc < 0:
                continue
            t = (-B - math.sqrt(disc)) / (2 * A)
            if 0.0 <= t <= 1.0:
                return True
        return False

    # ------------------------------------------------------------------ helpers
    def bomb_position(self):
        """GetBombPosition @0x6AE900: a carrier's position, else the bomb object."""
        for t in self.teams:
            for p in t.players:
                if p.carrying:
                    return (p.x, p.y, p.z)
        return self.bomb_pos

    def bomb_local(self):
        """bomb.transform.localPosition.  While carried, the bomb is parented to the carrier and the
        original reads a carrier-relative value; we use the carrier's position [推测]."""
        return self.bomb_position()

    def team_has_active_defuser(self, team):
        for p in team.players:
            if p.state == DEFUSING:
                return True
        return False

    def team_carrying(self, team):
        for p in team.players:
            if p.carrying:
                return True
        return False

    @staticmethod
    def alive_count(team):
        n = 0
        for p in team.players:
            if p.state != DEAD:
                n += 1
        return n

    def pts(self, side):
        return self.mj["tactical"]["T" if side == ATTACK else "CT"]

    @staticmethod
    def _site_ok(tp, site):
        s = SITE[tp["site"]]
        return site == S_ANY or s == site or s == S_ANY

    def get_tactical_points(self, side, alert, site=S_ANY, exact=False):
        out = []
        for tp in self.pts(side):
            if AL[tp["alert"]] != alert:
                continue
            if exact:
                if SITE[tp["site"]] != site:
                    continue
            elif not self._site_ok(tp, site):
                continue
            out.append(tp)
        return out

    def closest_tp(self, side, pos, alert, site=S_ANY):
        best = None; bd = FLT_MAX
        for tp in self.pts(side):
            if AL[tp["alert"]] != alert or not self._site_ok(tp, site):
                continue
            d = _d3(tp["p"], pos)
            if d < bd:
                bd = d; best = tp
        return best

    def closest_tps(self, side, pos, alert, maxd=FLT_MAX, site=S_ANY):
        return [tp for tp in self.pts(side) if AL[tp["alert"]] == alert and self._site_ok(tp, site)
                and _d3(tp["p"], pos) <= maxd]

    def any_side_exact(self, pos, alert, maxd, site):
        return [tp for tp in self.pts(ATTACK) + self.pts(DEFEND)
                if SITE[tp["site"]] == site and AL[tp["alert"]] == alert and _d3(tp["p"], pos) <= maxd]

    def rnd_node(self, nodes):
        return nodes[self.rng.Next(0, len(nodes))]

    def rd(self, limit):
        t = max(0.0, limit - self.total)
        return self.rng.range_f(0.1 * t, t)

    def estimate_path_length(self, p, target):
        d = _d3((p.x, p.y, p.z), target)
        if ND >= d:
            return d
        nav = self.nav
        paths, lens = nav.smart_paths(nav.nearest(p.x, p.y, p.z), nav.nearest(target[0], target[1], target[2]),
                                      False, False)
        return lens[0] if paths else FLT_MAX

    def select_bomb_defuser(self, team):
        """SelectBombDefuser @0x6C0530 (read from asm): kit holders preferred, then shortest path;
        must reach and finish before tbe - 0.7."""
        if self.bomb_planted == S_NONE or not (self.tbe > 0):
            return None
        bomb = self.bomb_position()
        run = MS * 0.75
        best = None; best_kit = False; best_l = FLT_MAX
        for p in team.players:
            if p.state == DEAD:
                continue
            kit = "defuser" in p.pd.currentItems
            tdef = 5.0 if kit else 10.0
            L = self.estimate_path_length(p, bomb)
            if L == FLT_MAX:
                continue
            if L / run + tdef > self.tbe - 0.7:
                continue
            if best is None or (kit and not best_kit) or (kit == best_kit and best_l > L):
                best = p; best_kit = kit; best_l = L
        return best

    def try_to_defuse(self, p):
        """TryToDefuse @0x6C5D60 (read from asm)."""
        if self.bomb_planted == S_NONE:
            return
        for q in p.team.players:
            if q.state == DEFUSING:
                return
        p.set_state(MOVE_DEFUSE, -1.0)
        p.set_target_push(self.bomb_local(), "defuseBomb", None)

    def select_escape_node_index(self, p, esc):
        if len(esc) == 1:
            return 0
        bomb = self.bomb_position()
        P = self.nav.P
        pos = (p.x, p.y, p.z)
        idx6 = sorted(range(len(esc)), key=lambda i: _d3(pos, P[esc[i]]))[:6]
        run = MS * 0.75
        cand = []; L = []
        for i in idx6:
            l = self.estimate_path_length(p, P[esc[i]])
            if l == FLT_MAX:
                continue
            if self.tbe > 0 and l / run > self.tbe - 0.5:
                continue
            cand.append(i); L.append(l)
        if not cand:
            return _argmax_first(range(len(esc)), lambda i: _d3(bomb, P[esc[i]]))
        if p.pd.currentHp >= 40:
            w = [(1.0 / max(l, 0.1)) ** 1.75 for l in L]
            r = self.rng.NextDouble() * sum(w)
            c = 0.0
            for j in range(len(cand)):
                c += w[j]
                if c >= r:
                    return cand[j]
            return cand[-1]
        return _argmax_first(cand, lambda i: _d3(bomb, P[esc[i]]))

    # ================================================================== Team AI (A §2)
    def _pick(self, tac, key):
        if tac is None:
            return "default"
        L = tac.get(key) or []
        if not L:
            return "default"
        return L[self.rng.Next(0, len(L))]

    @staticmethod
    def _has(tac, rule):
        return tac is not None and rule in tac.get("basicRules", [])

    def ptc(self, team, call, timer=0.0, force=False):
        self.proceed_team_call(team, call, timer, force)

    def team_call_decision(self, team):
        tac = team.tac; c = team.call; T = self.total
        ptc = self.ptc
        if c == OCCUPY:
            if team.side == DEFEND:
                r = self._pick(tac, "earlyTimingRules")
                if r in ("early_ct_agressivePush", "early_ct_pushPositions"):
                    ptc(team, PUSH if self._has(tac, "customPush") else CHECK_OPP, 0.0)
                else:
                    ptc(team, CHECK_OPP, 0.0)
            else:
                if self.tmod:
                    self.mod_lurk_start(team)
                r = self._pick(tac, "earlyTimingRules")
                if r == "early_t_rushA":
                    ptc(team, SPLIT_A, 0.0)
                elif r == "early_t_rushB":
                    ptc(team, SPLIT_B, 0.0)
                elif r == "early_t_holdPositions":
                    ptc(team, STAY_ON_POS, self.rd(20))
                elif r in ("early_t_pushPositions", "early_t_fastMid"):
                    call = PUSH if self._has(tac, "customPush") else CHECK_OPP
                    ptc(team, call, self.rd(20))
                else:
                    ptc(team, CHECK_OPP, self.rd(20))
        elif c == OCCUPY_RANDOM:
            ptc(team, CHECK_OPP, 0.0)
        elif c in (LATE_CHECK, CHECK_OPP):
            if team.side != ATTACK:
                if self.tmod and team.mod_mid and T <= 50:
                    self._mod_mid_ct(team)       # [mod] the CT's one mid decision (original: none after call 5)
                return
            if T > 50:
                self._late_t(team)
            else:
                self._mid_t(team)
        elif c in (STAY_ON_POS, PUSH, CHECK_ENEMY):
            if T > 50:
                if team.side == ATTACK:
                    self._late_t(team)
                return
            if team.side == ATTACK:
                self._mid_t(team)
            else:
                self._mid_ct(team)
        elif c == RETURN_BOMB:
            if self.bomb_planted == S_NONE:
                if self.team_carrying(team):
                    for p in team.players:
                        if p.state not in (DEAD, PLANTING) and p.carrying:
                            tp = self.closest_tp(team.side, (p.x, p.y, p.z), ENGAGE, S_ANY)
                            ptc(team, ENGAGE_A if (tp is not None and SITE[tp["site"]] == S_A) else ENGAGE_B, 0.0)
                else:
                    ptc(team, RETURN_BOMB, 0.0, True)
            else:
                ptc(team, DEFEND_A if self.bomb_planted == S_A else DEFEND_B, 0.0)
        elif c == DEFUSE_BOMB:
            if any(p.state != DEAD and p.state == DEFUSING for p in team.players):
                ptc(team, DEFEND_A if self.bomb_planted == S_A else DEFEND_B, 0.0)
            else:
                ptc(team, DEFUSE_BOMB, 0.0)
        elif c in (SPLIT_A, SPLIT_B):
            if team.side == ATTACK and not self.team_carrying(team):
                ptc(team, RETURN_BOMB, 0.0)
            else:
                ptc(team, ENGAGE_A if c == SPLIT_A else ENGAGE_B, 0.0)
        elif c in (ENGAGE_A, ENGAGE_B):
            if team.side == ATTACK and not self.team_carrying(team):
                ptc(team, RETURN_BOMB, 0.0)
                return
            if self.bomb_planted == S_NONE:
                if team.side == ATTACK:
                    ptc(team, PLANT_A if c == ENGAGE_A else PLANT_B, 0.0)
                else:
                    ptc(team, DEFEND_A if c == ENGAGE_A else DEFEND_B, 0.0)
            else:
                if team.side == DEFEND:
                    ptc(team, DEFEND_A if self.bomb_planted == S_A else DEFEND_B, 0.0)
                else:
                    ptc(team, DEFEND_A if c == ENGAGE_A else DEFEND_B, 0.0)
        elif c in (PLANT_A, PLANT_B):
            if team.side == ATTACK and not self.team_carrying(team):
                ptc(team, RETURN_BOMB, 0.0)
            else:
                ptc(team, DEFEND_A if c == PLANT_A else DEFEND_B, 0.0)
        elif c in (DEFEND_A, DEFEND_B):
            if self.bomb_planted == S_NONE:
                return
            thr = 11.0
            if team.side == ATTACK and any(p.state != DEAD and p.pd.currentHp < 40 for p in team.players):
                thr = 16.0
            if self.tbe <= thr:
                ptc(team, LEAVE_BOMB, 0.0)
        # Blank / LeaveBomb / GroupToA / GroupToB: nothing

    def _late_t(self, team):
        r = self._pick(team.tac, "lateTimingRules")
        if r == "late_t_engageA":
            self.ptc(team, SPLIT_A, 0.0)
        elif r == "late_t_engageB":
            self.ptc(team, SPLIT_B, 0.0)
        else:
            self.ptc(team, SPLIT_A if self.rng.f() > 0.5 else SPLIT_B, 0.0)

    def _mid_t(self, team):
        tac = team.tac
        r = self._pick(tac, "midTimingRules")
        if r == "mid_t_checkEnemy":
            call = CHECK_ENEMY if self._has(tac, "customCheck") else LATE_CHECK
            self.ptc(team, call, self.rd(50))
        elif r == "mid_t_holdPositions":
            self.ptc(team, STAY_ON_POS, self.rd(50))
        elif r == "mid_t_pushPositions":
            call = PUSH if self._has(tac, "customPush") else LATE_CHECK
            self.ptc(team, call, self.rd(50))
        elif r == "mid_t_switchPositions":
            self.ptc(team, OCCUPY_RANDOM, 0.0)
        elif r in ("mid_t_fakeA", "mid_t_splitA"):
            self.ptc(team, SPLIT_A, 0.0)
        elif r in ("mid_t_fakeB", "mid_t_splitB"):
            self.ptc(team, SPLIT_B, 0.0)
        else:
            self.ptc(team, LATE_CHECK, self.rd(50))

    def _mid_ct(self, team):
        tac = team.tac
        if self.tmod and team.mod_mid is not None:
            self._mod_mid_ct(team)
            return
        r = self._pick(tac, "midTimingRules")
        if r == "mid_ct_stackA":
            self.ptc(team, DEFEND_A, 0.0)
        elif r == "mid_ct_stackB":
            self.ptc(team, DEFEND_B, 0.0)
        elif r == "mid_ct_holdPositions":
            self.ptc(team, STAY_ON_POS, self.rd(50))
        elif r == "mid_ct_allowRotate":
            self.ptc(team, OCCUPY_RANDOM, 0.0)
        elif r == "mid_ct_checkEnemy":
            call = CHECK_ENEMY if self._has(tac, "customCheck") else CHECK_OPP
            self.ptc(team, call, self.rd(50))
        elif r == "mid_ct_pushPositions":
            call = PUSH if self._has(tac, "customPush") else CHECK_OPP
            self.ptc(team, call, self.rd(50))
        else:
            self.ptc(team, CHECK_OPP, self.rd(50))

    # ================================================================== [mod] tactical AI helpers (rules['tactics']=='mod')
    def mod_rd(self, limit):
        t = max(0.0, limit - self.total)
        return self.mrng.range_f(0.1 * t, t)

    def _mod_mid_ct(self, team):
        """The CT's single mid-round decision, drawn at round start (Fix A)."""
        r = team.mod_mid
        team.mod_mid = ""                   # used: no further CT mid decisions this round
        tac = team.tac
        if r == "mid_ct_stackA":
            self.ptc(team, DEFEND_A, 0.0)
        elif r == "mid_ct_stackB":
            self.ptc(team, DEFEND_B, 0.0)
        elif r == "mid_ct_holdPositions":
            self.ptc(team, STAY_ON_POS, self.mod_rd(50))
        elif r == "mid_ct_allowRotate":
            # [mod] the permission to rotate (on the split, as the original does), not a random reshuffle
            self.ptc(team, STAY_ON_POS, self.mod_rd(50))
        elif r == "mid_ct_checkEnemy":
            self.ptc(team, CHECK_ENEMY if self._has(tac, "customCheck") else CHECK_OPP, self.mod_rd(50))
        elif r == "mid_ct_pushPositions":
            self.ptc(team, PUSH if self._has(tac, "customPush") else CHECK_OPP, self.mod_rd(50))

    def mod_site_of(self, pos):
        tp = self.closest_tp(ATTACK, pos, PLANTSITE, S_ANY)
        return SITE[tp["site"]] if tp else S_ANY

    def mod_watch(self, p, pos=None, site=None):
        if self.tmod and "ctanchor" in self.mod_on and p.team.side == DEFEND and p.team.mod_anchor:
            ov = self.mod_ctanchor_watch(p, pos)
            if ov is not None:
                return ov
        """One assigned angle for a holder (Fix C): among the points where enemies would first appear (threat
        points), else the Watch points of its site (the original candidate set, A 3.11), else the T-side
        Engage/Danger points of the site (maps without Watch points, e.g. dust), the one the fewest team-mates
        already watch, nearest first."""
        if pos is None:
            pos = (p.x, p.y, p.z)
        if site is None:
            site = self.mod_site_of(pos)
        cand = self.mod_threat_points(self.nav.nearest(pos[0], pos[1], pos[2]), p.team.side)
        if not cand:
            cand = [tuple(t["p"]) for t in self.any_side_exact(pos, WATCH, ND * 6 * 3, site) if _d3(t["p"], pos) > 4 * ND]
        if not cand:
            cand = [tuple(t["p"]) for t in self.pts(ATTACK) if t["alert"] in ("Engage", "Danger")
                    and SITE[t["site"]] == site and _d3(t["p"], pos) > 4 * ND]
        if not cand:
            return None
        used = {}
        for q in p.team.players:
            if q is not p and q.state != DEAD and q.wait_watch and len(q.wait_watch) == 1:
                used[q.wait_watch[0]] = used.get(q.wait_watch[0], 0) + 1
        best = min(cand, key=lambda c: (used.get(c, 0), _d3(c, pos)))
        return [best]

    def mod_threat_points(self, node, side=DEFEND):
        """Where enemies would first appear for a holder of `side` at `node`: along each alternative route to the
        enemy spawn (the same GetSmartAlternativePaths the movement uses), the farthest node still in the coarse
        line-of-sight table of `node` before the route leaves view (at most 60 units out)."""
        c = self._mod_tp.get((node, side))
        if c is not None:
            return c
        nav = self.nav; P = nav.P
        sp = self.mj["spawn"]["T" if side == DEFEND else "CT"][0]
        paths, _ = nav.smart_paths(node, nav.nearest(float(sp[0]), float(sp[1]), float(sp[2])))
        row = self.los.cls[node]
        out = []
        for path in paths or ():
            best = None
            for n in path[1:]:
                d = _d3(P[n], P[node])
                if d > ND * 30:
                    break
                if row[n] != 0:
                    if d > 4 * ND:
                        best = n
                elif best is not None:
                    break
            if best is not None:
                q = tuple(P[best])
                if q not in out:
                    out.append(q)
        self._mod_tp[(node, side)] = out
        return out

    def mod_has_info(self, team, site=None):
        """Current information: a sighting within MOD_INFO_WINDOW s (optionally at `site`) or an enemy in sight."""
        sp = team.mod_spot
        if sp is not None and self.total - sp[0] <= MOD_INFO_WINDOW and (site is None or sp[1] == site):
            return True
        for q in team.players:
            if q.state == DEAD:
                continue
            for e in q.visible:
                if e.state != DEAD and (site is None or self.mod_site_of((e.x, e.y, e.z)) == site):
                    return True
        return False

    def mod_callout(self, team, p, epos, esite):
        """Call-out: idle holders of that site who see nobody pre-aim where the enemy was seen."""
        for q in team.players:
            if q is p or q.state not in (WAIT, WAIT_DEFUSE) or q.enemy is not None or q.cand is not None:
                continue
            if self.mod_site_of((q.x, q.y, q.z)) == esite and not q.visible:
                q.wait_watch = [epos]
                q.switch_watch_timer = 0.0

    def mod_contact(self, p, e):
        """p acquired target e: remember the sighting, call it out, and (CT) freeze team-mates that are only
        relocating (CheckOpponentPositions / Push / OccupyRandom / CheckEnemy moves) where they stand."""
        team = p.team
        epos = (e.x, e.y, e.z)
        esite = self.mod_site_of(epos)
        team.mod_spot = (self.total, esite)
        team.mod_seen[e] = (self.total, epos)
        self.mod_callout(team, p, epos, esite)
        if team.side != DEFEND or team.call not in (CHECK_OPP, PUSH, OCCUPY_RANDOM, CHECK_ENEMY):
            return
        for q in team.players:
            if q is p or q.state != MOVE or q.tcs != TC_PROCEEDING or q.enemy is not None or q.cand is not None:
                continue
            q.tps.clear()
            q.path = []
            q.set_state(WAIT, -1.0)
            q.tcs = TC_COMPLETED
            q.wait_watch = [epos]

    def mod_stack_spots(self, S, det=False):
        """[mod] stack set-up: the site's CT positions (Initial, Danger, OnPlant of S) paired with the T entries of S
        (T-side Engage points) they can see, two defenders per entry (crossfire) where the geometry allows, the rest
        on the remaining positions.  Returns [(position, watched entry or None)] in assignment order."""
        nav = self.nav; P = nav.P; cls = self.los.cls
        spots = [tuple(t["p"]) for t in self.pts(DEFEND) if SITE[t["site"]] == S
                 and t["alert"] in ("Initial", "Danger", "OnPlant")]
        entries = [tuple(t["p"]) for t in self.pts(ATTACK) if SITE[t["site"]] == S and t["alert"] == "Engage"] \
            or [tuple(t["p"]) for t in self.pts(ATTACK) if SITE[t["site"]] == S and t["alert"] == "Danger"]
        sn = [nav.nearest(*q) for q in spots]
        en = [nav.nearest(*e) for e in entries]
        free = list(range(len(spots)))
        out = []
        for _ in range(2):
            for j, e in enumerate(entries):
                seeing = [i for i in free if cls[sn[i]][en[j]] != 0]
                if seeing:
                    i = seeing[0] if det else seeing[self.mrng.Next(0, len(seeing))]
                    free.remove(i)
                    out.append((spots[i], e))
        while free:
            i = free.pop(0 if det else self.mrng.Next(0, len(free)))
            out.append((spots[i], None))
        return out

    def mod_saving(self, team):
        """saveGrenades: no utility before the execute (T: Engage/Plant/Defend) / before contact or the plant (CT)."""
        if "save" in self.mod_off or "saveGrenades" not in team.mod_tags:
            return False
        if team.side == ATTACK:
            return team.call not in (ENGAGE_A, ENGAGE_B, PLANT_A, PLANT_B, DEFEND_A, DEFEND_B)
        return team.mod_spot is None and self.bomb_planted == S_NONE

    def mod_hold_util(self, team):
        """No idle (watch) utility now: saveGrenades before the execute, lessDefaultGrenades for part of it."""
        if self.mod_saving(team):
            return True
        return "less" not in self.mod_off and "lessDefaultGrenades" in team.mod_tags and self.mrng.f() >= MOD_LESS_NADES

    def mod_watch_nade_ok(self, p, npos):
        """[mod] Idle watch-point smoke/fire (Wait @0x6E5261; the original has no range or sight check, DIAG_GRENADES §2):
        'nadecap' (default on, rules['mod_off'] turns it off) - only within MOD_WATCH_NADE_MAX of the thrower;
        'nadelos' (opt-in, rules['mod_on']) - only at a point in its static line of sight (view to view); over-wall
        throws stay allowed by default.  Lineups (grenade points) are untouched.  No random draws."""
        off = self.mod_off
        if "nadecap" not in off and _d3((p.x, p.y, p.z), npos) > MOD_WATCH_NADE_MAX:
            return False
        if "nadelos" in self.mod_on and self.los.linecast(p.x, p.y, p.z + VDZ, npos[0], npos[1], npos[2] + VDZ):
            return False
        return True

    # ---------------------------------------------------------------- [mod] holdflash / turnflash (DIAG_HOLD)
    def mod_pzone(self, p):
        """Zone (S_A / S_B / S_NONE, mod_zone) of a player, taken at his nav node (cache stays per node)."""
        return self.mod_zone(tuple(self.nav.P[self.pnode(p)]))

    def mod_hold_state(self, team):
        """A normal CT hold: defending, no bomb down, team call among MOD_HOLD_CALLS."""
        return team.side == DEFEND and self.bomb_planted == S_NONE and team.call in MOD_HOLD_CALLS

    def mod_hold_flash(self, p, visible):
        """holdflash: a CT in a site zone flashes the farthest visible T in the same zone within MOD_WATCH_NADE_MAX
        (flash only, no decoy fallback; the engine's own flash checks apply).  No RNG in the decision."""
        if "flashbang" not in p.pd.currentItems or p.last_gren_timer > 0:
            return
        Z = self.mod_pzone(p)
        if Z == S_NONE:
            return
        pos = (p.x, p.y, p.z)
        best = None; bd = -1.0
        for e in visible:
            d = _d3(pos, (e.x, e.y, e.z))
            if d > MOD_WATCH_NADE_MAX or d <= bd or self.mod_pzone(e) != Z:
                continue
            best = e; bd = d
        if best is None:
            return
        tgt = (best.x, best.y, best.z)
        if not self.check_grenade_possibility("flashbang", p, tgt, False):
            return
        self.try_throw_route("flashbang", p, [pos, tgt], False, False, self.mrng)

    def mod_rt_eff(self, p):
        """The player's effective reaction time as check_enemies computes it (rt_eff)."""
        t = p.team
        mod = t.handicap + t.igl + t.mapmod
        if mod < 0.25:
            mod = 0.25
        if p.pd.currentWeapon == "" and mod > 1:
            mod = 1.0
        return (0.88 if t.side == DEFEND else 1.0) * p.pd.reactionTime / mod

    def mod_turn_flash(self, p, g, blind):
        """turnflash: chance to turn away from a flash he saw coming (saw the thrower at the throw: 0.5; burst within
        45 deg of his facing: 0.35), x (0.6 + 0.8 * reaction skill), x 0.3 while aiming at a locked enemy, 0 while
        planting / defusing, at most 0.8; one mrng draw per eligible player.  Turned: blind x MOD_TURN_BLIND and the
        target lock is dropped (reaction restarts); facing unchanged."""
        self.mod_turn_ev = {}
        gp = g.dest
        saw = g.mod_saw is not None and p in g.mod_saw
        front = angle_deg(p.cdir, (gp[0] - p.x, gp[1] - p.y, gp[2] - p.z)) <= 45.0
        base = 0.5 if saw else (0.35 if front else 0.0)
        if base <= 0 or p.state in (PLANTING, DEFUSING):
            return blind
        skill = (0.85 - p.pd.reactionTime) / 0.65
        skill = 0.0 if skill < 0 else (1.0 if skill > 1 else skill)
        pr = base * (0.6 + 0.8 * skill)
        if p.enemy is not None and angle_deg(p.cdir, p.dirv) <= 10.0:
            pr *= 0.3
        pr = min(pr, 0.8)
        if not self.mrng.f() < pr:
            return blind
        self.mod_turn_ev = {"turned": 1}
        p.enemy = None
        p.cand = None
        p.reaction_timer = self.mod_rt_eff(p)
        return blind * MOD_TURN_BLIND

    def mod_lurking(self, p):
        """The lurker plays outside the team calls until the plant (or until he carries the bomb / is the last T)."""
        return (p is p.team.mod_lurker and p.state != DEAD and not p.carrying and self.bomb_planted == S_NONE
                and self.alive_count(p.team) >= 2)

    def mod_lurk_start(self, team):
        """basic_t_lurkPlay: from the T's first decision on, the lurker (secondary role, not the bomb carrier) stays
        out of the team calls: he keeps the spot the opening gave him (customStart tactics place the lurker on
        their last start point) instead of following the pack's checks/pushes/split, and the team never waits for
        him.  When the pack engages he presses the T Danger point nearest to him (see proceed_team_call)."""
        if "lurk" in self.mod_off or "lurkPlay" not in team.mod_tags:
            return
        for q in team.players:
            if q.state != DEAD and not q.carrying and q.pd.secondaryRole == "lurker":
                team.mod_lurker = q

    # ================================================================== [mod] ctkill / topen_now (third version)
    def mod_ctkill_site(self, ct, dead):
        """ctkill: the site of the death (nearest plant site) if the CT team has current information there, else None."""
        S = self.mod_site_of((dead.x, dead.y, dead.z))
        return S if (S in (S_A, S_B) and self.mod_has_info(ct, S)) else None

    MOD_TNOW_PRE = (SPLIT_A, SPLIT_B, ENGAGE_A, ENGAGE_B, PLANT_A, PLANT_B, DEFEND_A, DEFEND_B, RETURN_BOMB, LEAVE_BOMB)

    def mod_tinfo_tick(self, team):
        """topen_now: an opened site X before the commit -> ENGAGE_X now (see the patch docstring)."""
        if team.mod_tnow is not None or team.mod_save or self.bomb_planted != S_NONE or team.call in self.MOD_TNOW_PRE:
            return
        ct = self.teams[1]
        nd = sum(1 for q in team.players + ct.players if q.state == DEAD)
        if nd == team.mod_tnow_nd:
            return
        team.mod_tnow_nd = nd
        sp = {X: self.mod_site_pt(X) for X in (S_A, S_B)}
        kc = {X: sum(1 for q in ct.players if q.state == DEAD and _d3((q.x, q.y, q.z), sp[X]) <= 30.0) for X in sp}
        kt = {X: sum(1 for q in team.players if q.state == DEAD and _d3((q.x, q.y, q.z), sp[X]) <= 30.0) for X in sp}
        ta = self.alive_count(team)
        ca = self.alive_count(ct)
        for X in (S_A, S_B):
            O = S_B if X == S_A else S_A
            nX = sum(1 for q in team.players if q.state != DEAD and _d3((q.x, q.y, q.z), sp[X]) <= 45.0)
            if kc[X] >= 2 and kc[X] > kc[O] and kt[X] == 0 and ta - ca >= 2 and nX >= 1:
                alive = [q for q in team.players if q.state != DEAD]
                b = self.bomb_local()
                fetch = None
                if not any(q.carrying for q in alive):
                    # the bomb lies on the ground: as _ptc_split does for a SplitTo, the picked carrier, else the
                    # alive T nearest to the bomb, fetches it on the way (pickBomb push)
                    pc = self.picked_carrier
                    fetch = pc if (pc is not None and pc.state != DEAD) else min(
                        alive, key=lambda q: (_d3((q.x, q.y, q.z), b), team.players.index(q)))
                team.mod_tnow = (self.total, X)
                team.mod_now = True
                self.ptc(team, ENGAGE_A if X == S_A else ENGAGE_B, 0.0)
                team.mod_now = False
                if fetch is not None and fetch.state != DEAD and not self.team_carrying(team):
                    fetch.avoid_flagged = True
                    fetch.set_target_push(b, "pickBomb", None)
                    fetch.tcs = TC_PROCEEDING
                return

    def mod_keep(self, p, site):
        """Pre-plant contact chain: a CT already holding on `site` keeps its spot (Fix B)."""
        if p.state not in (WAIT, WAIT_DEFUSE) or self.mod_site_of((p.x, p.y, p.z)) != site:
            return False
        p.wait_watch = self.mod_watch(p, None, site)
        return True

    # ================================================================== [mod] phase 3: role-based positioning
    @staticmethod
    def mod_role(p):
        """Plugin position of a player: 'awp' (role sniper), 'entry' / 'support' / 'lurker' (secondary role), else
        'igl' (the remaining rifler)."""
        pd = p.pd
        if pd.role == "sniper":
            return "awp"
        s = pd.secondaryRole
        return s if s in ("entry", "support", "lurker") else "igl"

    def mod_static(self, key, fn):
        k = (self.map_name,) + key
        v = _MOD_STATIC.get(k)
        if v is None:
            v = fn()
            _MOD_STATIC[k] = v
        return v

    def mod_site_pt(self, S):
        return self.mod_static(("site", S), lambda: next(
            tuple(t["p"]) for t in self.pts(ATTACK) if t["alert"] == "PlantSite" and SITE[t["site"]] == S))

    def mod_site_pts(self, S):
        """The site point and up to 6 nav nodes within 8 units of it (sight targets for 'sees the site')."""
        def f():
            c = self.mod_site_pt(S)
            P = self.nav.P
            nn = sorted(self.nav.nodes_within(c[0], c[1], c[2], 8.0), key=lambda n: _d3(P[n], c))[:6]
            return [c] + [tuple(P[n]) for n in nn]
        return self.mod_static(("sitepts", S), f)

    def mod_covers(self, q, S):
        """Point q is on site S (within MOD_SITE_R) or sees it (static geometry, eye to eye)."""
        def f():
            if _d3(q, self.mod_site_pt(S)) <= MOD_SITE_R:
                return 2
            los = self.los
            for c in self.mod_site_pts(S):
                if not los.linecast(q[0], q[1], q[2] + VDZ, c[0], c[1], c[2] + VDZ):
                    return 1
            return 0
        return self.mod_static(("cov", q, S), f)

    def mod_zone(self, q):
        """S_A / S_B: the site q is on, else the one it sees (the nearer if both); S_NONE = neither (mid)."""
        c = [(self.mod_covers(q, S), -_d3(q, self.mod_site_pt(S)), S) for S in (S_A, S_B)]
        best = max(c)
        return best[2] if best[0] > 0 else S_NONE

    def mod_zone_robust(self, q):
        """The zone of q is the same from every nav node within 2 ND (a holder shifting around keeps it)."""
        def f():
            P = self.nav.P
            z = {self.mod_zone(tuple(P[n])) for n in self.nav.nodes_within(q[0], q[1], q[2], 2 * ND)}
            z.add(self.mod_zone(q))
            return len(z) == 1
        return self.mod_static(("zrob", q), f)

    def mod_sightline(self, q):
        """Length of the longest line of sight from q onto the T approaches (farthest threat point)."""
        def f():
            n = self.nav.nearest(q[0], q[1], q[2])
            tp = self.mod_threat_points(n, DEFEND)
            return max((_d3(self.nav.P[n], t) for t in tp), default=0.0)
        return self.mod_static(("sight", q), f)

    def mod_release(self, p):
        """End of a formation hold-back: the held orders run (behind anything pushed meanwhile)."""
        pend = p.mod_pend
        p.mod_pend = None
        p.delay_t = -1.0
        if p.state == DEAD or self.round_finished or not pend:
            return
        p.tps = pend + p.tps
        p.proceed_set_target(False)

    def mod_eta(self, p, goal):
        """Seconds until p, on the route he was just given, is within MOD_SITE_R of goal (goal None: until he reaches
        his destination)."""
        nav = self.nav; P = nav.P
        x = (p.x, p.y, p.z); L = 0.0
        for n in p.path:
            q = P[n]
            L += _d3(x, q); x = q
            if goal is not None and _d3(q, goal) <= MOD_SITE_R:
                return L / MS
        end = goal if goal is not None else p.tps[0].p
        if _d3(x, end) > ND:
            paths, lens = nav.smart_paths(nav.nearest(x[0], x[1], x[2]), nav.nearest(end[0], end[1], end[2]), False, False)
            if not paths:
                return FLT_MAX
            L += lens[0] - (MOD_SITE_R if goal is not None else 0.0)
        return max(0.0, L) / MS

    def mod_form(self, team, goal=None):
        """[mod] Fix a, T entry formation: after a SplitTo / Engage order the Ts set off so that they arrive in role
        order -- Entry first, Support (trade, entry utility) next, IGL / others in the middle, AWPer last -- spaced by
        MOD_FORM_GAP.  A player who would arrive (on the route he was given) before his slot is held back (waits,
        watching an angle) for the difference, at most MOD_FORM_MAX s.  goal: arrival = entering the site (Engage);
        None = reaching one's own destination (SplitTo).  The bomb carrier moves in the support slot (never later).
        The lurker of a lurkPlay tactic stays outside (phase 2)."""
        if "form" in self.mod_off:
            return
        if team.mod_now and goal is not None:
            team.mod_now = False                # [mod] topen_now: no entry formation for this Engage
            return
        L = []
        for p in team.players:
            if (p.state in (DEAD, PLANTING, DEFUSING, MOVE_FIRE) or p.tcs != TC_PROCEEDING or not p.tps
                    or p.mod_pend is not None or self.mod_lurking(p) or p.tps[-1].action == "pickBomb"):
                continue
            t = self.mod_eta(p, goal)
            if t >= FLT_MAX:
                continue
            r = MOD_FORM_RANK[self.mod_role(p)]
            L.append((p, min(r, 1) if p.carrying else r, t))     # the bomb follows the entry (support slot)
        if len(L) < 2:
            return
        lead = min(L, key=lambda q: (q[1], q[2]))
        base = lead[2] - MOD_FORM_GAP * lead[1]
        if goal is not None:
            team.mod_fr = {p: r for p, r, t in L}
        for p, r, t in L:
            d = min(MOD_FORM_MAX, base + MOD_FORM_GAP * r - t)
            if goal is not None and r > lead[1]:
                p.mod_gate = (goal, r, self.total + max(0.0, d) + t + MOD_FORM_MAX)
            if d >= DT:
                p.mod_pend = list(p.tps)
                p.tps.clear()
                p.path = []
                p.set_state(WAIT, -1.0)
                p.delay_t = d
                w = self.mod_watch(p)
                if w:
                    p.wait_watch = w

    def mod_gated(self, p):
        """Fix a: a follower does not step onto the site (within MOD_SITE_R + ND of it) while a player ahead of him in
        the formation (lower rank, alive) is not on it yet; he waits at the edge, at most until his deadline."""
        c, r, until = p.mod_gate
        if self.total > until or self.bomb_planted != S_NONE or not p.team.mod_fr:
            p.mod_gate = None
            return False
        if p.state not in MOVING or _d3((p.x, p.y, p.z), c) > MOD_SITE_R + ND:
            return False
        for q, rq in p.team.mod_fr.items():
            if rq < r and q.state != DEAD and _d3((q.x, q.y, q.z), c) > MOD_SITE_R:
                return True
        p.mod_gate = None
        return False

    def mod_overwatch(self, team, S):
        """[mod] Fix a: during the execute the T AWPer (not carrying the bomb) holds the site from outside: the T
        Danger / Engage point of S outside the site that sees it, the farthest from the site within 15 ND of him
        (else the nearest such point).  He looks at the site and joins at the plant call."""
        if "form" in self.mod_off:
            return
        c = self.mod_site_pt(S)
        cand = self.mod_outside_pts(S)
        if not cand:
            return
        for p in team.players:
            if p.state in (DEAD, PLANTING, DEFUSING) or p.carrying or self.mod_role(p) != "awp" or self.mod_lurking(p):
                continue
            pos = (p.x, p.y, p.z)
            near = [q for q in cand if _d3(q, pos) <= 15 * ND]
            q = max(near, key=lambda q: _d3(q, c)) if near else min(cand, key=lambda q: _d3(q, pos))
            p.set_target(self.nav.P[self.nav.nearest(q[0], q[1], q[2])])
            p.mod_ww = c
            p.tcs = TC_PROCEEDING

    def mod_form_occupy(self, team, custom):
        """[mod] Fix a, T set-up by role: the start positions the opening dealt are re-dealt so that the most forward
        one (nearest a bomb site) goes to the Entry, then Support, IGL / others, the AWPer the farthest back; the bomb
        carrier keeps his spot and a lurkPlay lurker his lurk spot (phase 2)."""
        if "form" in self.mod_off:
            return
        lurk = "lurk" not in self.mod_off and "lurkPlay" in team.mod_tags
        sites = (self.mod_site_pt(S_A), self.mod_site_pt(S_B))
        ps = []; tg = []
        for p in team.players:
            if p.state == DEAD:
                continue
            r = self.mod_role(p)
            if p.carrying or (lurk and r == "lurker"):
                continue
            if p.delay_t <= 0:
                continue
            tg.append(p.delayed_pos)
            ps.append(p)
        if len(ps) < 2:
            return
        ps.sort(key=lambda p: (MOD_FORM_RANK[self.mod_role(p)], p.no))
        tg.sort(key=lambda q: min(_d3(q, s) for s in sites))
        for p, q in zip(ps, tg):
            p.delayed_pos = q

    def mod_ctanchor_watch(self, p, pos):
        """[mod] ctanchor: the listed facing point for a site anchor standing on its listed node, else None."""
        tab = MOD_CTANCHOR.get(self.map_name)
        if not tab:
            return None
        if pos is None:
            pos = (p.x, p.y, p.z)
        for S, q in p.team.mod_anchor.items():
            if q is p and S in tab and _d3(pos, tab[S][0]) <= 3 * ND:
                return [tab[S][1]]
        return None

    def _mod_ct_plan(self, tac, tps, roles, ctanchor=False):
        """Static CT set-up of one tactic for the dealing order `roles` (Fix b).  Spots: the tactic's start points
        (custom points in dealing order; Initial points otherwise, dealt in turn), taken at their nav node.  The
        AWPer takes the spot with the longest sightline among his own and the CT points within 10 ND of it.
        Unless the tactic starts on one site only (toA / toB), each site gets a fixed holder standing on it (node
        within MOD_SITE_R - 2 ND of the site point): if no spot is on a site, the non-AWPer nearest to it (not the
        only holder of the other site) moves to the nearest CT point on it.  The holder (anchor) of a site is the
        non-AWPer on it nearest the site point (the AWPer if he is the only one).
        Returns ([(spot, zone)] per dealing position, {site: dealing position})."""
        n = len(roles)
        nav = self.nav; P = nav.P

        def node(q):
            return tuple(P[nav.nearest(q[0], q[1], q[2])])
        if tac is not None and "customStart" in tac.get("startPoints", []) and tac.get("customStartPoints"):
            cps = [tuple(v) for v in tac["customStartPoints"]]
            spots = [node(cps[min(k, len(cps) - 1)]) for k in range(n)]
        else:
            pts = [tuple(t["p"]) for t in tps] or [tuple(t["p"]) for t in self.get_tactical_points(DEFEND, INITIAL)]
            spots = [node(pts[k % len(pts)]) for k in range(n)]
        cand = [node(tuple(t["p"])) for t in self.pts(DEFEND) if t["alert"] in ("Initial", "Danger", "OnPlant")]
        for k, r in enumerate(roles):
            if r == "awp":
                c = [spots[k]] + [q for q in cand if _d3(q, spots[k]) <= 10 * ND]
                c = [q for q in c if self.mod_zone_robust(q)] or c
                spots[k] = max(c, key=self.mod_sightline)
        site = {S: self.mod_site_pt(S) for S in (S_A, S_B)}

        def on(q, S):
            return _d3(q, site[S]) <= MOD_SITE_R - 2 * ND
        sp = set((tac or {}).get("startPoints", []))
        if sp not in ({"toA"}, {"toB"}):
            for S in (S_A, S_B):
                if any(on(q, S) for q in spots):
                    continue
                O = S_B if S == S_A else S_A
                nO = sum(1 for q in spots if on(q, O))
                fix = [k for k in range(n) if roles[k] != "awp" and (nO > 1 or not on(spots[k], O))]
                cs = [q for q in cand if on(q, S)]
                if not fix or not cs:
                    continue
                k = min(fix, key=lambda k: _d3(spots[k], site[S]))
                spots[k] = min(cs, key=lambda q: _d3(q, spots[k]))
        anchors = {}
        for S in (S_A, S_B):
            ks = [k for k in range(n) if on(spots[k], S) and k not in anchors.values()]
            if ks:
                anchors[S] = min(ks, key=lambda k: (roles[k] == "awp", _d3(spots[k], site[S])))
        if ctanchor:
            tab = MOD_CTANCHOR.get(self.map_name, {})
            for S, k in anchors.items():
                if S in tab:
                    spots[k] = node(tab[S][0])       # [mod] ctanchor: the listed node of this site
        return [(spots[k], self.mod_zone(spots[k])) for k in range(n)], anchors

    def mod_ct_setup(self, team, tps):
        """[mod] Fix b at the CT opening: every role goes to its fixed spot of this tactic (same every round)."""
        players = team.players
        # dealing order by position (the original deals customStart points sniper first, lurker last, the others in
        # slot order; slot order differs between line-ups, so the others go in a fixed position order here)
        idx = sorted(range(len(players)), key=lambda i: (MOD_CT_DEAL[self.mod_role(players[i])], i))
        roles = tuple(self.mod_role(players[i]) for i in idx)
        tac = team.tac
        ca = self.tmod and "ctanchor" in self.mod_on
        spots, anchors = self.mod_static(("ctplan", tac.get("id") if tac else None, roles) + (("ctanchor",) if ca else ()),
                                         lambda: self._mod_ct_plan(tac, tps, roles, ca))
        team.mod_plan = {}
        for k, i in enumerate(idx):
            p = players[i]
            team.mod_plan[p] = spots[k]
            if p.state not in (DEAD, DEFUSING) and p.delay_t > 0:
                p.delayed_pos = spots[k][0]
        team.mod_anchor = {S: players[idx[k]] for S, k in anchors.items()}

    def mod_holder(self, p):
        """Fix b: p is a fixed holder of this CT set-up (a site anchor or the AWPer) and keeps his spot before contact."""
        t = p.team
        return (t.mod_plan is not None and "ctpos" not in self.mod_off and p in t.mod_plan
                and (p.pd.role == "sniper" or p in t.mod_anchor.values()))

    def mod_ct_check(self, p):
        """CheckOpponentPositions under Fix b: AWPer and site holders keep their spot; the others step to the CT
        Danger / OnPlant point within 10 ND (the original candidates) of their own zone nearest their spot."""
        t = p.team
        if self.mod_role(p) == "awp" or p in t.mod_anchor.values():
            return None
        spot, zone = t.mod_plan[p]
        pos = (p.x, p.y, p.z)
        L = self.closest_tps(DEFEND, pos, DANGER, 10 * ND, S_ANY) + self.closest_tps(DEFEND, pos, ONPLANT, 10 * ND, S_ANY)
        L = [tuple(tp["p"]) for tp in L if self.mod_zone(tuple(tp["p"])) == zone]
        if not L:
            return None
        return min(L, key=lambda q: _d3(q, spot))

    def mod_stack_roles(self, team, S):
        """Fix b for a stack: the stack spots of mod_stack_spots (crossfire pairs first) without the random draws,
        dealt by position every round: the AWPer takes the one with the longest sightline, the others follow the
        CT dealing order.  {player: (spot, watched entry)}."""
        lst = self.mod_static(("stack", S), lambda: self.mod_stack_spots(S, True))
        ps = sorted([p for p in team.players if p.state not in (DEAD, PLANTING, DEFUSING)],
                    key=lambda p: (MOD_CT_DEAL[self.mod_role(p)], p.no))
        free = list(lst); out = {}
        for p in ps:
            if not free:
                break
            k = max(range(len(free)), key=lambda i: self.mod_sightline(free[i][0])) if self.mod_role(p) == "awp" else 0
            out[p] = free.pop(k)
        return out

    def mod_route_spots(self, S, dist):
        """Retake-route spots of site S: on each alternative route from the site to the CT spawn and to the other
        site, the first node at least `dist` from the site point (distinct spots, > 8 units apart)."""
        def f():
            nav = self.nav; P = nav.P
            c = self.mod_site_pt(S)
            b = nav.nearest(c[0], c[1], c[2])
            sp = self.mj["spawn"]["CT"][0]
            goals = [(float(sp[0]), float(sp[1]), float(sp[2])), self.mod_site_pt(S_B if S == S_A else S_A)]
            out = []
            for g in goals:
                paths, _ = nav.smart_paths(b, nav.nearest(g[0], g[1], g[2]))
                for path in paths or ():
                    for nd in path:
                        q = tuple(P[nd])
                        if _d3(q, c) >= dist:
                            if all(_d3(q, o) > 4 * ND for o in out):
                                out.append(q)
                            break
            return out
        return self.mod_static(("route", S, dist) + (("nukefix",) if self.mod_nukefix else ()), f)

    def mod_outside_pts(self, S):
        """T Danger / Engage points of S outside the site (beyond MOD_SITE_R + 2 ND) that see it."""
        c = self.mod_site_pt(S)
        return self.mod_static(("ow", S), lambda: [
            tuple(t["p"]) for t in self.pts(ATTACK) if t["alert"] in ("Danger", "Engage") and SITE[t["site"]] == S
            and _d3(t["p"], c) > MOD_SITE_R + 2 * ND and self.mod_covers(tuple(t["p"]), S)])

    def mod_post_spots(self, team, S):
        """Fix c, post-plant set-up by the tactic's bomb_t_* rule.  someHoldPoint: half of the alive Ts (those already
        outside first, then AWPer, lurker, IGL, support, entry) hold the site from outside -- from the T-side
        entrances that see it (mod_outside_pts), looking at the bomb; allAgressive: everybody pushes out onto the CT
        retake routes (mod_route_spots).  allHoldPoint (and no rule): everybody on the site, as the original.
        Returns {player: (spot, point to look at or None)}."""
        tags = (team.tac or {}).get("bombPlantedRules", [])
        mode = 0 if "bomb_t_someHoldPoint" in tags else (1 if "bomb_t_allAgressive" in tags else None)
        if mode is None:
            return None
        alive = [p for p in team.players if p.state not in (DEAD, PLANTING, DEFUSING)]
        n_out = len(alive) // 2 if mode == 0 else len(alive)
        c = self.mod_site_pt(S)
        spots = (self.mod_outside_pts(S) if mode == 0 else None) or self.mod_route_spots(S, MOD_POST_OUT[mode])
        look = c if mode == 0 else None
        if n_out == 0 or not spots:
            return None
        din = {p: _d3((p.x, p.y, p.z), c) for p in alive}
        pri = {"awp": 0, "lurker": 1, "igl": 2, "support": 3, "entry": 4}
        # players already outside the site go first (someHoldPoint: they hold where they are if still near it)
        outs = sorted(alive, key=lambda p: (din[p] <= MOD_SITE_R, pri[self.mod_role(p)], p.no))[:n_out]
        res = {}; used = set()
        for p in outs:
            pos = (p.x, p.y, p.z)
            if mode == 0 and MOD_SITE_R < din[p] <= 2.5 * MOD_SITE_R:
                res[p] = (pos, look)
                continue
            free = [q for q in spots if q not in used] or spots
            q = min(free, key=lambda q: _d3(q, pos))
            used.add(q)
            res[p] = (q, look)
        return res

    # ================================================================== [mod] phase 4: leave / save
    def mod_known_t(self, team):
        """Nav nodes of the enemies this team knows about: those an alive team-mate sees now, and those it acquired
        within MOD_SEEN_MEMORY s (last position seen).  Sorted (deterministic)."""
        nav = self.nav
        out = set()
        for q in team.players:
            if q.state != DEAD:
                for e in q.visible:
                    if e.state != DEAD:
                        out.add(self.pnode(e))
        for e, (t, pos) in team.mod_seen.items():
            if e.state != DEAD and self.total - t <= MOD_SEEN_MEMORY:
                out.add(nav.nearest(pos[0], pos[1], pos[2]))
        return sorted(out)

    def mod_route_exposed(self, p, n, known):
        """The route from p to node n passes a node (beyond 2 ND from where p stands) with a clear line of sight
        (coarse table class 2) to a known enemy."""
        nav = self.nav; P = nav.P; cls = self.los.cls
        path = nav.generate_path(self.pnode(p), n, False, False)
        if path is None:
            return True
        pos = (p.x, p.y, p.z)
        for m in path:
            if _d3(P[m], pos) <= 2 * ND:
                continue
            row = cls[m]
            for k in known:
                if row[k] == 2:
                    return True
        return False

    def mod_leave_choice(self, p, esc):
        """Option 3 'leavepath': a CT leaving the bomb picks among the escape nodes (nearest first, at most 6 as the
        original considers) only those whose route is not in sight of a known T, with the original choice rule
        (select_escape_node_index).  If every candidate is exposed: head for the CT spawn, to the first node of
        that route outside the explosion radius.  No known T: the original choice.  Returns (nodes, index)."""
        known = self.mod_known_t(p.team)
        if not known:
            return esc, self.select_escape_node_index(p, esc)
        P = self.nav.P
        pos = (p.x, p.y, p.z)
        order = sorted(range(len(esc)), key=lambda i: _d3(pos, P[esc[i]]))
        safe = []
        for i in order[:18]:
            if not self.mod_route_exposed(p, esc[i], known):
                safe.append(esc[i])
                if len(safe) == 6:
                    break
        if safe:
            return safe, self.select_escape_node_index(p, safe)
        sp = self.mj["spawn"]["CT"][0]
        path = self.nav.generate_path(self.pnode(p), self.nav.nearest(float(sp[0]), float(sp[1]), float(sp[2])),
                                      False, False)
        bomb = self.bomb_position()
        if path:
            for m in path:
                if _d3(P[m], bomb) > ND * BOMB_EXP_R + ND:
                    return [m], 0
            return [path[-1]], 0
        return esc, self.select_escape_node_index(p, esc)

    def mod_path_len(self, a, b):
        if _d3(a, b) <= ND:
            return _d3(a, b)
        nav = self.nav
        paths, lens = nav.smart_paths(nav.nearest(a[0], a[1], a[2]), nav.nearest(b[0], b[1], b[2]), False, False)
        return lens[0] if paths else FLT_MAX

    def mod_plant_eta(self, team):
        """Seconds the Ts need at best to plant: the bomb (carrier, or the nearest T walking to the dropped bomb) to
        the nearer site point at full speed, plus the plant itself."""
        sites = (self.mod_site_pt(S_A), self.mod_site_pt(S_B))
        alive = [p for p in team.players if p.state != DEAD]
        car = next((p for p in alive if p.carrying), None)
        if car is not None:
            L = min(self.mod_path_len((car.x, car.y, car.z), s) for s in sites)
        else:
            b = self.bomb_position()
            L = min((self.mod_path_len((p.x, p.y, p.z), b) for p in alive), default=FLT_MAX)
            if L < FLT_MAX:
                L += min(self.mod_path_len(b, s) for s in sites)
        return L / MS + MOD_PLANT_TIME if L < FLT_MAX else FLT_MAX

    def mod_tsave_check(self):
        """Option 2 'tsave' (every 0.25 s before the plant): the Ts save when the round is lost -- an alive-count
        state in MOD_TSAVE_CELLS, or outnumbered with less round time left than the best plant time -- and saving
        pays: the gear of the alive Ts is worth more than the loss bonus each of them gives up by surviving a
        time-up (1400 + 500 x loseBonus; the own side's level is passed in by match.py, Team.mod_ctx).
        Never on map point / the last round of a half, never 2 v 4 (mod_save_blocked)."""
        T = self.teams[0]; CT = self.teams[1]
        if T.mod_save:
            return
        ta = self.alive_count(T); ca = self.alive_count(CT)
        if ta == 0 or ta >= ca:
            return
        if (ta, ca) not in MOD_TSAVE_CELLS and not self.round_timer < self.mod_plant_eta(T):
            return
        if self.mod_save_blocked(False, ta, ca):
            return
        ctx = getattr(T, "mod_ctx", None)
        lb = ctx[0] if ctx is not None else None
        if lb is not None:
            gear = 0
            for p in T.players:
                if p.state != DEAD:
                    pd = p.pd
                    gear += D.cost(pd.currentWeapon) + D.cost(pd.currentPistol) + sum(
                        D.cost(i) for i in pd.currentItems if i != "c4")
            if gear <= ta * (MOD_LOSS_BONUS[0] + MOD_LOSS_BONUS[1] * lb):
                return
        T.mod_save = True                       # reported as a pre-plant T "LeaveBomb" call event
        self.ptc(T, LEAVE_BOMB, 0.0)

    def mod_nosave_round(self, ct):
        """No-save round for one side (user rules): 'mappoint' if that side faces elimination -- the opponent wins
        the map by winning this round (overtime included); the other side is not restricted (on a deciding round
        both face elimination); 'half' if this is the last round of a half (the next round is a half start: money
        reset, no equipment carried); else None.  One small function so the map-point scope is easy to change."""
        ctx = getattr(self.teams[0], "mod_ctx", None)        # attack team: (loseBonus, round, own score, opp score)
        if ctx is None:
            return None
        _, r, s_att, s_def = ctx
        if ct:
            facing = _E.is_map_finished(r, s_att + 1, s_def)     # the Ts win the map with this round
        else:
            facing = _E.is_map_finished(r, s_att, s_def + 1)     # the CTs win the map with this round
        if facing:
            return "mappoint"
        if _E.half_number(r + 1) != -1:
            return "half"
        return None

    def mod_save_blocked(self, ct, t_alive, ct_alive):
        """A save that the rules would allow is not taken: facing elimination / half end, or 2 v 4 (user rule:
        T 2 v CT 4 plays on; CT 2 v T 4 retakes after the plant).  Returns the reason or None."""
        r = self.mod_nosave_round(ct)
        if r:
            return r
        if (ct and ct_alive == 2 and t_alive == 4) or (not ct and t_alive == 2 and ct_alive == 4):
            return "2v4"
        return None

    def mod_tsave_move(self, team):
        """Saving Ts walk to the T spawn points (each the nearest free one) and wait there; they still fight whoever
        finds them."""
        P = self.nav.P
        sp = [tuple(float(v) for v in q) for q in self.mj["spawn"]["T"]]
        free = list(range(len(sp)))
        for p in team.players:
            if p.state in (DEAD, PLANTING, DEFUSING):
                continue
            pos = (p.x, p.y, p.z)
            j = min(free, key=lambda j: _d3(sp[j], pos)) if free else 0
            if free:
                free.remove(j)
            q = sp[j]
            p.avoid_flagged = False
            p.set_target(P[self.nav.nearest(q[0], q[1], q[2])])
            p.tcs = TC_PROCEEDING

    # ================================================================== ProceedTeamCall (A §3)
    def proceed_team_call(self, team, call, timer=0.0, force=False):
        if call == RETURN_BOMB and team.call == RETURN_BOMB and not force:
            return
        if self.tmod and team.mod_save and call != LEAVE_BOMB:
            return                              # [mod] phase 4: a saving T team takes no further calls
        if self.mod_ctrot and team.side == DEFEND and call in (SPLIT_A, SPLIT_B, DEFUSE_BOMB, LEAVE_BOMB):
            self.mod_ctrot_cancel(team, "ct_call")  # [mod] ctrot: a team rotation / post-plant call supersedes it
        prev = team.call
        mod_ct = self.tmod and team.side == DEFEND
        lurk = self.tmod and team.mod_lurker is not None
        if mod_ct and call == OCCUPY and team.tac is not None:
            # [mod] Fix A: the CT mid rule is decided before the round; a stack goes straight to its site
            mid = team.tac.get("midTimingRules") or []
            if mid:
                r = mid[self.mrng.Next(0, len(mid))]
                if r in ("mid_ct_stackA", "mid_ct_stackB"):
                    call = DEFEND_A if r == "mid_ct_stackA" else DEFEND_B
                    team.mod_mid = ""
                else:
                    team.mod_mid = r
        team.call_timer = timer
        team.call = call
        self.ev("call", team=team.idx, side="T" if team.side == ATTACK else "CT", call=CALL_NAMES[call])
        nav = self.nav; P = nav.P; side = team.side; tac = team.tac
        players = team.players
        if call == LEAVE_BOMB and self.tmod and team.mod_save:
            self.mod_tsave_move(team)           # [mod] phase 4: hide towards the T spawn
        elif call in (OCCUPY, OCCUPY_RANDOM, LEAVE_BOMB):
            self._ptc_occupy(team, call)
        elif call == STAY_ON_POS:
            for p in players:
                pos = (p.x, p.y, p.z)
                tp = self.closest_tp(side, pos, INITIAL, S_ANY)
                site = SITE[tp["site"]] if tp else S_ANY
                w = self.any_side_exact(pos, WATCH, ND * 6 * 3, site)
                p.wait_watch = [tuple(t["p"]) for t in w if _d3(t["p"], pos) > 4 * ND]
                if self.tmod and p.state != DEAD:
                    p.wait_watch = self.mod_watch(p)
        elif call == LATE_CHECK:
            for p in players:
                if p.state == DEAD or p.state != WAIT or (lurk and self.mod_lurking(p)):
                    continue
                pos = (p.x, p.y, p.z)
                if self.rng.f() <= 0.75:
                    tp = self.closest_tp(side, pos, DANGER, S_ANY)
                    nodes = nav.nearest_nodes(tp["p"], 2.5 * ND)
                    p.set_target(P[self.rnd_node(nodes)])
                else:
                    L = self.closest_tps(side, pos, DANGER, 10 * ND, S_ANY)
                    if L:
                        p.set_target(tuple(L[self.rng.Next(0, len(L))]["p"]))
                    tp = self.closest_tp(side, (p.x, p.y, p.z), DANGER, S_ANY)
                    site = SITE[tp["site"]] if tp else S_ANY
                    I = self.get_tactical_points(side, INITIAL, site, False)
                    if I:
                        p.set_target(tuple(I[self.rng.Next(0, len(I))]["p"]), "", False, None, None)
                p.tcs = TC_PROCEEDING
            self._tail_default_timer(team)
        elif call == CHECK_OPP:
            freeze = mod_ct and self.mod_has_info(team)
            plan = team.mod_plan if (mod_ct and "ctpos" not in self.mod_off) else None
            for p in players:
                if p.state == DEAD or p.state not in (WAIT, WAIT_DEFUSE) or (lurk and self.mod_lurking(p)):
                    continue
                if freeze:
                    continue            # [mod] no relocation while the team has contact
                if plan is not None and p in plan:
                    q = self.mod_ct_check(p)        # [mod] phase 3: role-fixed positions
                    if q is not None:
                        p.set_target(q)
                        p.tcs = TC_PROCEEDING
                    continue
                pos = (p.x, p.y, p.z)
                L = self.closest_tps(side, pos, DANGER, 10 * ND, S_ANY)
                if side == DEFEND:
                    L = L + self.closest_tps(DEFEND, pos, ONPLANT, 10 * ND, S_ANY)
                if L:
                    p.set_target(tuple(L[self.rng.Next(0, len(L))]["p"]))
                    p.tcs = TC_PROCEEDING
            self._tail_default_timer(team)
        elif call == RETURN_BOMB:
            for p in players:
                if p.state == DEAD or (lurk and self.mod_lurking(p)):
                    continue
                b = self.bomb_local()
                if self.bomb_planted == S_NONE:
                    if _d3((p.x, p.y, p.z), b) < 2.5 * ND:
                        p.set_target(b, "pickBomb", True, None, None)
                    else:
                        p.set_target(P[self.rnd_node(nav.nearest_nodes(b, 2.5 * ND))], "pickBomb", True, None, None)
                else:
                    p.set_target(P[self.rnd_node(nav.nearest_nodes(b, 2.5 * ND))])
                p.tcs = TC_PROCEEDING
        elif call == PUSH:
            freeze = mod_ct and self.mod_has_info(team)
            for p in players:
                if p.state == DEAD or p.state != WAIT or freeze or (lurk and self.mod_lurking(p)):
                    continue
                if mod_ct and self.mod_holder(p):
                    continue            # [mod] phase 3: site holders and the AWPer keep their spots
                found = []
                if tac is not None and "customPush" in tac.get("basicRules", []):
                    pos = (p.x, p.y, p.z)
                    for v in tac.get("customPushPoints", []):
                        if _d3(pos, v) < 12:
                            found.append(self.rnd_node(nav.nearest_nodes(v, 2.5 * ND)))
                if found:
                    p.set_target(P[found[self.rng.Next(0, len(found))]])
                    p.tcs = TC_PROCEEDING
        elif call == CHECK_ENEMY:
            if not (tac is not None and "customCheck" in tac.get("basicRules", [])):
                return
            waiting = [p for p in players if p.state != DEAD and p.state == WAIT and not (lurk and self.mod_lurking(p))]
            if mod_ct:
                waiting = [p for p in waiting if not self.mod_holder(p)]     # [mod] phase 3
            if mod_ct and self.mod_has_info(team):
                waiting = []
            for w in tac.get("customWatchPoints", []):
                q = None; bd = FLT_MAX
                for p in waiting:
                    d = _d3((p.x, p.y, p.z), w)
                    if d < bd:
                        bd = d; q = p
                if q is not None:
                    nodes = nav.nearest_nodes(w, 2.5 * ND)
                    if nodes:
                        q.set_target(P[self.rnd_node(nodes)])
                        q.tcs = TC_PROCEEDING
                        waiting.remove(q)
        elif call == DEFUSE_BOMB:
            for p in players:
                if p.state == DEAD:
                    continue
                p.set_target_push(self.bomb_local(), "defuseBomb", None)
                p.tcs = TC_PROCEEDING
        elif call in (SPLIT_A, SPLIT_B):
            self._ptc_split(team, call)
        elif call in (ENGAGE_A, ENGAGE_B):
            S = S_A if call == ENGAGE_A else S_B
            if side == DEFEND and not self.is_decisive and not (self.tmod and "decisive" not in self.mod_off):
                self.is_decisive = True         # [mod] phase 4: the CT's own engage is not a "decisive round"
            keep = mod_ct and self.bomb_planted == S_NONE
            for p in players:
                if p.state in (DEAD, PLANTING, DEFUSING) or (lurk and self.mod_lurking(p)):
                    continue
                if keep and self.mod_keep(p, S):
                    continue
                if side == ATTACK:
                    p.avoid_flagged = False
                nodes = []
                for tp in self.get_tactical_points(side, ONPLANT, S, False):
                    nodes += nav.nearest_nodes(tp["p"], 2.5 * ND)
                p.set_target(P[self.rnd_node(nodes)])
                d = self.closest_tp(side, (p.x, p.y, p.z), DANGER, S_ANY)
                if d is not None:
                    lst = self.pts(side)
                    C = [lst[k] for k in d.get("c", []) if SITE[lst[k]["site"]] in (S, S_ANY)]
                    if C:
                        p.set_target(tuple(C[self.rng.Next(0, len(C))]["p"]), "", False, None, None)
                p.tcs = TC_PROCEEDING
            if self.tmod and side == ATTACK and self.bomb_planted == S_NONE:
                self.mod_form(team, self.mod_site_pt(S))      # [mod] phase 3: entry formation by role
                self.mod_overwatch(team, S)                   #       the AWPer holds the site from outside
            if lurk and side == ATTACK and self.mod_lurking(team.mod_lurker):
                # [mod] lurkPlay: as the pack engages, the lurker presses the T Danger point nearest to him (the flank
                # / the rotation path); he stays outside the call (the team does not wait for him)
                lk = team.mod_lurker
                tp = self.closest_tp(ATTACK, (lk.x, lk.y, lk.z), DANGER, S_ANY)
                if tp is not None:
                    nodes = nav.nearest_nodes(tp["p"], 2.5 * ND)
                    lk.avoid_flagged = False
                    lk.set_target(P[nodes[self.mrng.Next(0, len(nodes))]])
                lk.tcs = TC_COMPLETED
        elif call in (PLANT_A, PLANT_B, DEFEND_A, DEFEND_B):
            S = S_B if call in (PLANT_B, DEFEND_B) else S_A
            keep = mod_ct and self.bomb_planted == S_NONE and prev in (ENGAGE_A, ENGAGE_B, SPLIT_A, SPLIT_B)
            spread = None
            if mod_ct and self.bomb_planted == S_NONE and not keep:
                # [mod] a stack spreads over the site's distinct CT positions (Initial, Danger, OnPlant of S)
                if "ctpos" in self.mod_off:
                    spread = self.mod_stack_spots(S)
                else:
                    spread = self.mod_stack_roles(team, S)    # [mod] phase 3: dealt by position
            post = None
            if self.tmod and side == ATTACK and self.bomb_planted != S_NONE and "post" not in self.mod_off:
                post = self.mod_post_spots(team, S)       # [mod] phase 3: post-plant set-up by bomb_t_* rule
            for p in players:
                if p.state in (DEAD, PLANTING, DEFUSING) or (lurk and self.mod_lurking(p)):
                    continue
                if keep and self.mod_keep(p, S):
                    continue
                if spread and isinstance(spread, dict):
                    if p in spread:
                        q, ww = spread[p]
                        p.mod_ww = ww
                        p.set_target(P[nav.nearest(q[0], q[1], q[2])])
                        p.tcs = TC_PROCEEDING
                        continue
                elif spread:
                    q, ww = spread.pop(0)
                    p.mod_ww = ww
                    p.set_target(P[nav.nearest(q[0], q[1], q[2])])
                    p.tcs = TC_PROCEEDING
                    continue
                if post and p in post:
                    q, look = post[p]
                    n = nav.nearest(q[0], q[1], q[2])
                    p.avoid_flagged = False
                    p.set_target(P[n], "", True, [look] if look else (self.mod_threat_points(n, ATTACK) or None), None)
                    p.mod_ww = look
                    p.tcs = TC_PROCEEDING
                    continue
                if side == ATTACK:
                    p.avoid_flagged = False
                if p.carrying:
                    nodes = []
                    for tp in self.get_tactical_points(side, PLANTSITE, S, False):
                        nodes += nav.nearest_nodes(tp["p"], 1.5 * ND)
                    p.set_target(P[self.rnd_node(nodes)], "plantBomb", True, None, None)
                else:
                    nodes = []
                    for tp in self.get_tactical_points(side, ONPLANT, S, False):
                        nodes += nav.nearest_nodes(tp["p"], 2.5 * ND)
                    n = nodes[self.rng.Next(0, len(nodes))]
                    npos = P[n]
                    watch = [tuple(tp["p"]) for tp in self.any_side_exact(npos, WATCH, ND * 6 * 3, S)
                             if _d3(tp["p"], npos) > 4 * ND]
                    p.set_target(npos, "", True, watch, None)
                p.tcs = TC_PROCEEDING
        # GroupToA / GroupToB / Blank: nothing

    def _tail_default_timer(self, team):
        tac = team.tac
        if team.side == ATTACK and not self.team_carrying(team) and tac is not None and tac.get("name") == "default":
            team.call_timer = self.rng.range_f(5, 30)

    def _ptc_occupy(self, team, call):
        nav = self.nav; P = nav.P; side = team.side; tac = team.tac; players = team.players
        found = []; used_custom = False; stay_defuser = None
        if call != LEAVE_BOMB and tac is not None and call != OCCUPY_RANDOM:
            tps = []
            sp = tac.get("startPoints", [])
            if "toA" in sp:
                tps += self.get_tactical_points(side, INITIAL, S_A, True)
            if "toB" in sp:
                tps += self.get_tactical_points(side, INITIAL, S_B, True)
            if "toAB" in sp:
                tps += self.get_tactical_points(side, INITIAL, S_ANY, True)
            if "customStart" in sp:
                used_custom = True
                for v in tac.get("customStartPoints", []):
                    found.append(self.rnd_node(nav.nearest_nodes(v, 2.5 * ND)))
            if not tps:
                tps = self.get_tactical_points(side, INITIAL, S_ANY, False)
        elif call == LEAVE_BOMB and side == DEFEND:
            for gp in self.gpoints:
                gp.other_ready = False
            bt = self.closest_tp(ATTACK, self.bomb_position(), PLANTSITE, S_ANY)
            bomb_site = SITE[bt["site"]] if bt else S_ANY
            tps = self.get_tactical_points(side, INITIAL, S_B if bomb_site == S_A else S_A, True)
            if self.alive_count(team) < self.alive_count(team.opp):
                if self.tbe >= 6.25:
                    bomb = self.bomb_position(); bd = FLT_MAX
                    for p in players:
                        if p.state == DEAD:
                            continue
                        d = _d3((p.x, p.y, p.z), bomb)
                        if d <= ND * BOMB_EXP_R * 0.5 and "defuser" in p.pd.currentItems and d < bd:
                            bd = d; stay_defuser = p
            else:
                stay_defuser = self.select_bomb_defuser(team)
        else:
            tps = self.get_tactical_points(side, INITIAL, S_ANY, False)
        if not used_custom and tps:
            for tp in tps:
                found += nav.nearest_nodes(tp["p"], 2.5 * ND)
        drop = False
        if side == ATTACK and call == OCCUPY:
            if tac is None or not ("basic_t_doNotDropBomb" in tac.get("basicRules", [])
                                   or "early_t_rushA" in tac.get("earlyTimingRules", [])
                                   or "early_t_rushB" in tac.get("earlyTimingRules", [])):
                drop = self.rng.f() < 0.75
        order = None
        if used_custom:
            n = len(players)
            order = [i for i, p in enumerate(players) if p.pd.currentRole != "sniper"]
            for i in reversed(range(n)):
                if players[i].pd.currentRole == "sniper":
                    order.insert(0, i)
            for i in reversed(range(n)):
                if players[i].pd.secondaryRole == "lurker":
                    order.remove(i); order.append(i)
        for i, p in enumerate(players):
            if p.state in (DEAD, DEFUSING):
                continue
            if call == OCCUPY:
                p.avoid_flagged = side == ATTACK
            if used_custom:
                idx = order.index(i)
            elif call == LEAVE_BOMB and p is not stay_defuser:
                esc = nav.escape_nodes((p.x, p.y, p.z), ND * BOMB_EXP_R * 2.5, self.bomb_position(), ND * BOMB_EXP_R)
                if esc:
                    if self.tmod and side == DEFEND and "leavepath" not in self.mod_off:
                        esc, idx = self.mod_leave_choice(p, esc)      # [mod] phase 4: avoid known Ts
                    else:
                        idx = self.select_escape_node_index(p, esc)
                    found = esc
                else:
                    idx = self.rng.Next(0, len(found))
            else:
                idx = self.rng.Next(0, len(found))
            if idx >= len(found):
                # customStartPoints shorter than the squad (never in original data) -> guard
                idx = len(found) - 1
            tgt = P[found[idx]]
            if p.carrying and drop:
                p.set_target_on_path(tgt, self.rng.Next(10, 20), "dropBomb")
            elif call == OCCUPY:
                d = self.rng.range_f(0, 0.5)
                p.set_target_delay(d, tgt, True)
            elif side == ATTACK and call != LEAVE_BOMB:
                p.set_target(tgt)
            elif stay_defuser is not None and p is stay_defuser:
                p.set_target_push(self.bomb_local(), "defuseBomb", None)
            else:
                p.set_target(tgt)
            p.tcs = TC_PROCEEDING
            if not used_custom and len(found) > 1:
                found = list(found)
                found.pop(idx)
        if self.tmod and call == OCCUPY:
            if side == ATTACK:
                self.mod_form_occupy(team, used_custom)       # [mod] phase 3: T set-up by role
            elif "ctpos" not in self.mod_off:
                self.mod_ct_setup(team, tps)                  # [mod] phase 3: CT role-fixed set-up

    # ------------------------------------------------------------------ [mod] ctrot
    def mod_ctrot_info(self, ct, S, t0):
        """[mod] ctrot: real CT information that the T are at site S: a completed acquisition (team.mod_seen) of an
        enemy at S since t0 - MOD_INFO_WINDOW, a CT death at S since t0, or the bomb planted at S."""
        for e, (tm, pos) in ct.mod_seen.items():
            if tm >= t0 - MOD_INFO_WINDOW and self.mod_site_of(pos) == S:
                return "lock"
        if self.mod_ctrot_death.get(S, -1.0) >= t0:
            return "death"
        if self.bomb_planted == S:
            return "plant"
        return None

    def mod_ctrot_release(self, q, why):
        S, tgt, t0, li = q.mod_rot
        q.mod_rot = None
        self.mod_ctrot_log[li]["rel"] = round(self.total - self.freeze, 3)
        self.mod_ctrot_log[li]["why"] = why
        if q.state != DEAD:
            q.set_target(tgt)
            q.tcs = TC_PROCEEDING

    def mod_ctrot_cancel(self, ct, why, S=None):
        for q in ct.players:
            if q.mod_rot is not None and (S is None or q.mod_rot[0] == S):
                self.mod_ctrot_log[q.mod_rot[3]]["why"] = "cancel:" + why
                q.mod_rot = None

    def mod_ctrot_check(self):
        """release every waiting CT whose rotation site now has information (no random draws)"""
        for ct in self.teams:
            if ct.side != DEFEND:
                continue
            for q in ct.players:
                if q.mod_rot is None:
                    continue
                if q.state == DEAD:
                    self.mod_ctrot_log[q.mod_rot[3]]["why"] = "dead"
                    q.mod_rot = None
                    continue
                why = self.mod_ctrot_info(ct, q.mod_rot[0], q.mod_rot[2])
                if why is not None:
                    self.mod_ctrot_release(q, why)

    def _ptc_split(self, team, call):
        nav = self.nav; P = nav.P; side = team.side
        S = S_A if call == SPLIT_A else S_B
        O = S_B if S == S_A else S_A
        if side == DEFEND and not self.is_decisive and not (self.tmod and "decisive" not in self.mod_off):
            self.is_decisive = True             # [mod] phase 4: the CT's own rotation is not a "decisive round"
        carrier_stays = False; moved = []
        for p in team.players:
            if p.state == DEAD or (self.tmod and self.mod_lurking(p)):
                continue
            if side == ATTACK:
                p.avoid_flagged = False
            pos = (p.x, p.y, p.z)
            tpn = self.closest_tp(side, pos, DANGER, S_ANY)
            if tpn is None or SITE[tpn["site"]] == O:
                if side != DEFEND:
                    tp = self.closest_tp(side, pos, DANGER, S)
                else:
                    if self.tmod:
                        # [mod] rotate to the nearest CT-side point of S (staging), not into T territory
                        L = self.closest_tps(DEFEND, pos, DANGER, FLT_MAX, S) + self.closest_tps(DEFEND, pos, INITIAL, FLT_MAX, S)
                        tp = min(L, key=lambda t: _d3(t["p"], pos))
                    else:
                        L = self.closest_tps(DEFEND, pos, DANGER, FLT_MAX, S) + self.closest_tps(ATTACK, pos, DANGER, FLT_MAX, S)
                        tp = L[self.rng.Next(0, len(L))]
                nodes = nav.nearest_nodes(tp["p"], 2.5 * ND)
                p.set_target(P[self.rnd_node(nodes)])
                p.tcs = TC_PROCEEDING
                moved.append(p)
            elif p.carrying:
                carrier_stays = True
        if side == ATTACK and not carrier_stays:
            if not moved:
                moved = [p for p in team.players if p.state != DEAD]
            b = self.bomb_local()
            q = None; bd = FLT_MAX
            for p in moved:
                if p.state == DEAD:
                    continue
                d = _d3((p.x, p.y, p.z), b)
                if d < bd:
                    bd = d; q = p
            pc = self.picked_carrier
            if pc is not None and pc.state != DEAD:
                q = pc
            if q is not None:
                q.avoid_flagged = True
                q.set_target_push(b, "pickBomb", None)
                q.tcs = TC_PROCEEDING
        if side == ATTACK:
            hold = self.mod_ctrot
            info = None
            if hold:
                self.mod_ctrot_cancel(team.opp, "switch", O)      # [mod] ctrot: the T switched, rotations to O are void
                info = self.mod_ctrot_info(team.opp, S, self.total)
            for q in team.opp.players:
                if q.state == DEAD:
                    continue
                pos = (q.x, q.y, q.z)
                ps = self.closest_tp(ATTACK, pos, PLANTSITE, S_ANY)
                # same shared draws as the original; a CT already waiting to rotate to S counts as rotating
                if ps is not None and SITE[ps["site"]] == O and self.rng.f() <= 0.5 and q.tcs != TC_PROCEEDING \
                        and (not hold or q.mod_rot is None):
                    L = self.closest_tps(q.team.side, pos, ONPLANT, FLT_MAX, S)
                    tp = L[self.rng.Next(0, len(L))]
                    tgt = P[self.rnd_node(nav.nearest_nodes(tp["p"], 2.5 * ND))]
                    if hold:
                        self.mod_ctrot_log.append({"t0": round(self.total - self.freeze, 3), "site": S,
                                                   "ct": team.opp.players.index(q), "rel": None, "why": info})
                        if info is None:
                            q.mod_rot = (S, tgt, self.total, len(self.mod_ctrot_log) - 1)
                            continue
                        self.mod_ctrot_log[-1]["rel"] = self.mod_ctrot_log[-1]["t0"]
                    q.set_target(tgt)
                    q.tcs = TC_PROCEEDING
        if self.tmod and side == ATTACK:
            self.mod_form(team)                                # [mod] phase 3: arrive in role order

    # ================================================================== ProceedPlayerAction (A §4)
    def proceed_player_action(self, p, action, extra):
        if self.round_finished or p.state == DEAD or not action:
            return
        team = p.team
        if action == "dropBomb":
            if p.carrying:
                p.carrying = False
                if "c4" in p.pd.currentItems:
                    p.pd.currentItems.remove("c4")
                n = self.nav.P[self.nav.nearest(p.x, p.y, p.z)]
                x = self.rng.range_f(-0.5 * ND, 0.5 * ND)
                y = self.rng.range_f(-0.5 * ND, 0.5 * ND)
                self.bomb_pos = (n[0] + x, n[1] + y, n[2])
                self.ev("drop", actor=p.aid, item="c4", x=round(self.bomb_pos[0], 2), y=round(self.bomb_pos[1], 2))
        elif action == "pickBomb":
            if self.team_carrying(team):
                return
            pc = self.picked_carrier
            if pc is not None and pc.state != DEAD and pc is not p:
                return
            b = self.bomb_local()
            if _d3((p.x, p.y, p.z), b) <= 2 * ND:
                p.carrying = True
                p.pd.currentItems.insert(0, "c4")
                p.avoid_flagged = False
                self.ev("pickup", actor=p.aid, item="c4")
                self.team_call_decision(team)
            else:
                # ProceedPlayerAction @0x6B7D30, pickBomb out of reach: 0x6B9B6B-0x6B9B7D calls the FULL
                # SetTargetPoint(pos, "pickBomb", clearOther=True (r9b=1), watch=null, extra=null) @0x6E3900, not
                # the push overload @0x6E3830 (that one is used by "defuseBomb", 0x6B9269).  With a push, CreatePath
                # (@0x6E0000, RemoveAt(Count-1) at 0x6E026B) popped the new bomb target right away, so a T who
                # reached a node 2nd..2.5nd from a dropped bomb oscillated in MoveToPosition/Proceeding forever,
                # the team never went idle, ReturnToTakeBomb was never re-issued, and the round ran into TimeUp
                # (emsim 2.0% of rounds vs 1/529 in rtprobe/orig logs).  With clear=True the player goes to Wait /
                # Completed, the team call loop re-issues ReturnToTakeBomb and the bomb is picked up.
                p.set_target(b, "pickBomb", True, None, None)
                p.tcs = TC_PROCEEDING
        elif action == "plantBomb":
            if p.carrying:
                p.set_state(PLANTING, 3.0)
                p.tcs = TC_PROCEEDING
                self.ev("plant_start", actor=p.aid)
        elif action == "defuseBomb":
            b = self.bomb_local()
            if _d3((p.x, p.y, p.z), b) < 1.5 * ND:
                kit = "defuser" in p.pd.currentItems
                p.set_state(DEFUSING, 5.0 if kit else 10.0)
                p.tcs = TC_PROCEEDING
                self.ev("defuse_start", actor=p.aid, kit=kit)
                self.team_call_decision(team)
                self.ptc(team.opp, RETURN_BOMB, 0.0)
            else:
                p.set_target_push(b, "defuseBomb", None)
                p.tcs = TC_PROCEEDING
        elif action == "bombPlanted":
            self._bomb_planted(p)
        elif action == "bombDefused":
            self.tbe = 0.0
            p.pd.plantedOrDefused = True
            p.pd.currentMoney += D.item("bombDefused")["bonus"] if D.item("bombDefused") else 300
            self.ev("defuse", actor=p.aid)
            self.do_round_finished(R_DEFUSED)
        elif action == "throwGrenadeFromPoint":
            gp = extra
            if gp is None:
                return
            route = [(p.x, p.y, p.z)] + list(gp.points)
            self.try_throw_route(gp.gtype, p, route, False, False)

    def _bomb_planted(self, p):
        T = p.team; CT = T.opp
        p.pd.plantedOrDefused = True
        self.round_timer = -1.0
        self.round_timer_running = False
        tp = self.closest_tp(T.side, (p.x, p.y, p.z), PLANTSITE, S_ANY)
        self.bomb_planted = SITE[tp["site"]] if tp else S_A
        self.tbe = MAX_BOMB_TIME
        p.carrying = False
        if "c4" in p.pd.currentItems:
            p.pd.currentItems.remove("c4")
        bi = D.item("bombPlanted")
        p.pd.currentMoney += bi["bonus"] if bi else 300
        self.bomb_pos = (p.x, p.y, p.z)
        if self.mod_ctrot:
            self.mod_ctrot_check()                 # [mod] ctrot: the plant is information (rotations to the bomb site)
            self.mod_ctrot_cancel(CT, "plant_other")
        self.ev("plant", actor=p.aid, site="A" if self.bomb_planted == S_A else "B",
                x=round(p.x, 2), y=round(p.y, 2))
        p.set_state(WAIT, -1.0)
        p.tcs = TC_COMPLETED
        self.ptc(T, DEFEND_A if self.bomb_planted == S_A else DEFEND_B, 0.0)
        for gp in self.gpoints:
            if gp.side != T.side:
                gp.other_ready = True
        t_alive = self.alive_count(T); ct_alive = self.alive_count(CT)
        low_hp = False
        if self.is_pistol:
            hi = sum(1 for q in CT.players if q.state != DEAD and q.pd.currentHp >= 80)
            lo = -sum(1 for q in CT.players if q.state != DEAD and q.pd.currentHp < 80)
            low_hp = hi < lo                     # original bug: never true
        retake = True if ct_alive + (0 if self.ct_save else 1) >= t_alive else self.is_decisive
        if not retake and self.tmod and "decisive" not in self.mod_off and self.mod_save_blocked(True, t_alive, ct_alive):
            retake = True                       # [mod] phase 4: no CT save on map point / half end / 2v4
        if low_hp or retake:
            cur = S_A if CT.call in (SPLIT_A, ENGAGE_A) else (S_B if CT.call in (SPLIT_B, ENGAGE_B) else None)
            if cur != self.bomb_planted:
                self.ptc(CT, SPLIT_A if self.bomb_planted == S_A else SPLIT_B, 0.0)
        else:
            self.ptc(CT, LEAVE_BOMB, 0.0)


    # ================================================================== PerformShooting (C §4)
    def perform_shooting(self, who, target, distance, angle_cof, special=""):
        tpd = target.pd
        if who is not None and special == "":
            self.shots += 1
        if tpd.currentHp <= 0:
            return
        rng = self.rng
        headshot = False; body_hit = True; armor_dmg = 0
        part = "body"
        if who is None:                                         # C4 explosion
            attacker = ""
            wid = "planted_c4"
            R = BOMB_EXP_R * ND
            if distance > R:
                return
            dmg = int((1 - distance / R) * 200)
            if tpd.currentArmor > 0:
                half = int(dmg * 0.5)
                armor_dmg = int((dmg - half) * 0.5)
                if armor_dmg <= tpd.currentArmor:
                    dmg = half
                else:
                    armor_dmg = tpd.currentArmor
                    dmg = dmg - 2 * tpd.currentArmor
            if dmg <= 0:
                return
        else:
            wpd = who.pd
            attacker = wpd.id
            wid = special or wpd.currentWeapon or wpd.currentPistol
            it = D.item(wid)
            if it is None:
                return
            ddm = 1.0
            leg = (1 - angle_cof) * 0.3
            head = wpd.aim * angle_cof
            hit = (wpd.aim + angle_cof) * 0.5
            ty = it["type"]
            if ty == D.PISTOL:
                hit = (wpd.pistolMastery + hit) * 0.5
                head = head * 0.12 * wpd.pistolMastery
            elif ty == D.SCOPED:
                hit = (wpd.scopedMastery + hit) * 0.5
                head = head * 0.10 * wpd.scopedMastery
                leg *= 0.2
                if self.scoped_close > distance:
                    hit *= 0.15
            else:
                head *= 0.22
                if ND * 6 > distance:
                    hit *= 1.33
            if ND * it["effectiveDistance"] * 6 > distance:
                hit *= it["effectiveAccuracy"]
            else:
                hit *= it["distAccDrop"]
                ddm = it["distDmgDrop"]
            if self.alive_count(who.team) == 1:
                hit = (wpd.clutchMastery + hit) * 0.5
            if self.tmod and who.state in MOVING:
                hit *= 1.0 - MOD_MOVE_INACC * who.engage_cof * who.movement_speed
            if ty == D.GRENADE:
                hit = 2.0
            if rng.f() > hit:
                return
            bl = True
            post = False
            if special == "":
                if leg > rng.f():
                    bl = False; body_hit = False; part = "leg"
                elif head > rng.f():
                    headshot = True; part = "head"
                    dh_ = it["damageHead"]
                    d = rng.Next(int(dh_[0]), int(dh_[1]))
                    if "armor_helmet" in tpd.currentItems and tpd.currentArmor > 0:
                        hh = it["damageHeadHelmet"]
                        dh = rng.Next(int(hh[0]), int(hh[1]))
                        armor_dmg = int((d - dh) * 0.5)
                        if armor_dmg <= tpd.currentArmor:
                            dmg = dh
                        else:
                            armor_dmg = tpd.currentArmor
                            dmg = d - 2 * tpd.currentArmor
                    else:
                        dmg = d
                    post = True
            if not post:
                if wid == "hegrenade":
                    x = distance / (ND * it["effectRadius"] * 6)
                    t = (math.log(1 + x) ** 1.5) / math.log(2)
                    t = 0.0 if t < 0 else (1.0 if t > 1 else t)
                    if self.tmod:
                        t = 1.0 - t          # [mod] full damage at the centre (original: grows with distance)
                    dmg = int(it["damage"][0] + (it["damage"][1] - it["damage"][0]) * t)
                else:
                    dg = it["damage"]
                    dmg = int(rng.Next(int(dg[0]), int(dg[1])) * ddm)
                if not bl:
                    dmg = int(dmg * it["legCof"])
                if tpd.currentArmor > 0 and not it.get("ignoresArmor"):
                    e = int(dmg * it["armorCof"])
                    armor_dmg = int((dmg - e) * 0.5)
                    if armor_dmg <= tpd.currentArmor:
                        dmg = e
                    else:
                        armor_dmg = tpd.currentArmor
                        dmg = dmg - 2 * tpd.currentArmor if (special == "" or wid == "hegrenade") else e
            if dmg <= 0:
                return
        # ---- APPLY
        dmg = min(dmg, tpd.currentHp)
        tpd.currentHp -= dmg
        armor_dmg = min(armor_dmg, tpd.currentArmor)
        tpd.currentArmor -= armor_dmg
        if armor_dmg > 0 and tpd.currentArmor <= 0 and "armor_helmet" in tpd.currentItems:
            tpd.currentItems.remove("armor_helmet")
        if who is not None and who.team.side != target.team.side:
            self.ev("damage", actor=who.aid, target=target.aid, dmg=dmg, weapon=wid, part=part)
        elif who is not None or dmg > 0:
            self.ev("damage", actor=who.aid if who else None, target=target.aid, dmg=dmg, weapon=wid, part=part,
                    friendly=who is not None)
        e = tpd.damageMap.get(attacker)
        if e is None:
            tpd.damageMap[attacker] = [dmg + armor_dmg, self.total]
        else:
            e[0] += dmg + armor_dmg; e[1] = self.total
        if tpd.currentHp > 0:
            return
        self._kill(who, target, wid, headshot, special)

    def _kill(self, who, target, wid, headshot, special):
        tpd = target.pd
        tpd.currentHp = 0; tpd.currentArmor = 0
        tteam = target.team
        if tpd.currentWeapon:
            self.drops.append(Drop(tpd.currentWeapon, (target.x, target.y, target.z)))
        if "defuser" in tpd.currentItems:
            self.drops.append(Drop("defuser", (target.x, target.y, target.z)))
        kill_item = wid
        enemy_kill = who is not None and who.team.side != tteam.side
        if who is not None:
            it = D.item(wid)
            if it is not None and it.get("customKillItem"):
                kill_item = it["customKillItem"]
            if enemy_kill:
                who.kills_round += 1
                ki = D.item(kill_item)
                who.pd.currentMoney += ki["bonus"] if ki else 0
        flashed = who is not None and who.blind_timer > 0
        prev = target.state
        target.set_state(DEAD, -1.0)
        if prev == PLANTING:
            self.ev("plant_interrupted", actor=target.aid)
            self.ptc(tteam, RETURN_BOMB, 0.0, True)
        elif prev == DEFUSING:
            self.ev("defuse_interrupted", actor=target.aid)
            if self.select_bomb_defuser(tteam) is not None:
                self.ptc(tteam, DEFUSE_BOMB, 0.0, True)
            else:
                self.ptc(tteam, LEAVE_BOMB, 0.0, True)
        # assists
        killer_id = who.pd.id if who is not None else ""
        assist = None
        best = -1
        for k, (dmg, tm) in tpd.damageMap.items():
            if k == "" or k == killer_id:
                continue
            if dmg >= 50 or (dmg >= 27 and self.total - tm <= 2.0):
                if dmg > best:
                    best = dmg; assist = k
        flash_assist = None
        if target.blind_timer > 0 and target.blinded_by and who is not None and target.blinded_by != killer_id:
            if any(q.pd.id == target.blinded_by for q in who.team.players):
                flash_assist = target.blinded_by
        first = False
        if not self.round_finished and not self._first_kill:
            self._first_kill = True; first = True
        self.ev("kill", actor=who.aid if who is not None else None, target=target.aid, weapon=kill_item,
                headshot=headshot, assist=self._aid_of(assist), flash=flashed, flash_assist=self._aid_of(flash_assist),
                wallbang=False, teamkill=(who is not None and not enemy_kill), first=first)
        # carrier death: drop the bomb
        if target.carrying:
            target.carrying = False
            if "c4" in tpd.currentItems:
                tpd.currentItems.remove("c4")
            n = self.nav.P[self.nav.nearest(target.x, target.y, target.z)]
            x = self.rng.range_f(-0.5 * ND, 0.5 * ND)
            y = self.rng.range_f(-0.5 * ND, 0.5 * ND)
            self.bomb_pos = (n[0] + x, n[1] + y, n[2])
            self.ev("drop", actor=target.aid, item="c4", x=round(self.bomb_pos[0], 2), y=round(self.bomb_pos[1], 2))
            self.ptc(tteam, RETURN_BOMB, 0.0)
        if self.mod_ctrot and tteam.side == DEFEND and not self.round_finished:
            self.mod_ctrot_death[self.mod_site_of((target.x, target.y, target.z))] = self.total
            self.mod_ctrot_check()                 # [mod] ctrot: a CT death is information
        # CT died while holding default positions: rotate (A §1.3)
        if tteam.side == DEFEND and (tteam.call in (OCCUPY, OCCUPY_RANDOM, STAY_ON_POS, CHECK_OPP)
                                     or (self.tmod and tteam.call in (PUSH, CHECK_ENEMY))):
            kteam = tteam.opp
            ck = self.tmod and "ctkill" in self.mod_on
            eng = kteam.call in (ENGAGE_A, ENGAGE_B)
            # [mod] ctkill: same trigger as the original (T Engage); destination = the death site if the CTs have
            # information there, else the original 40% individual branch below
            ksite = self.mod_ctkill_site(tteam, target) if (ck and eng) else None
            if ck and ksite is not None:
                self.ptc(tteam, SPLIT_A if ksite == S_A else SPLIT_B, 0.0)
            elif not ck and eng:
                self.ptc(tteam, SPLIT_A if kteam.call == ENGAGE_A else SPLIT_B, 0.0)
            else:
                kt = self.closest_tp(ATTACK, (target.x, target.y, target.z), PLANTSITE, S_ANY)
                kill_site = SITE[kt["site"]] if kt else S_ANY
                for q in tteam.players:
                    if q.state == DEAD:
                        continue
                    qp = (q.x, q.y, q.z)
                    qs = self.closest_tp(ATTACK, qp, PLANTSITE, S_ANY)
                    if qs is None or SITE[qs["site"]] == kill_site:
                        continue
                    if self.rng.f() <= 0.4 and q.tcs != TC_PROCEEDING:
                        L = self.closest_tps(q.team.side, qp, ONPLANT, FLT_MAX, kill_site)
                        if not L:
                            continue
                        tp = L[self.rng.Next(0, len(L))]
                        q.set_target(self.nav.P[self.rnd_node(self.nav.nearest_nodes(tp["p"], 2.5 * ND))])
                        q.tcs = TC_PROCEEDING
        # team wiped?
        if self.alive_count(tteam) == 0:
            if tteam.side == DEFEND:
                self.do_round_finished(R_ATT_KILLED if self.bomb_planted == S_NONE else R_ATT_KILLED_PLANTED)
            else:
                if self.bomb_planted == S_NONE:
                    self.do_round_finished(R_DEF_KILLED)
                else:
                    ct = tteam.opp
                    if ct.call != DEFUSE_BOMB and not self.team_has_active_defuser(ct):
                        if self.select_bomb_defuser(ct) is not None:
                            self.ptc(ct, DEFUSE_BOMB, 0.0)
                        elif ct.call != LEAVE_BOMB:
                            self.ptc(ct, LEAVE_BOMB, 0.0)
        elif tteam.side == ATTACK and who is not None and who.team.side == DEFEND:
            ct = who.team
            if (ct.call in (OCCUPY, OCCUPY_RANDOM, STAY_ON_POS, CHECK_OPP)
                    or (self.tmod and ct.call in (PUSH, CHECK_ENEMY))) and tteam.call in (ENGAGE_A, ENGAGE_B):
                if self.tmod and "ctkill" in self.mod_on:
                    # [mod] ctkill: same trigger as the original; destination = the T death site if the CTs have
                    # information there, else no team rotation
                    ksite = self.mod_ctkill_site(ct, target)
                    if ksite is not None:
                        self.ptc(ct, SPLIT_A if ksite == S_A else SPLIT_B, 0.0)
                else:
                    self.ptc(ct, SPLIT_A if tteam.call == ENGAGE_A else SPLIT_B, 0.0)

    def _aid_of(self, pid):
        if not pid:
            return None
        for p in self.all_players:
            if p.pd.id == pid:
                return p.aid
        return None

    # ================================================================== grenades (C §5)
    def check_grenade_possibility(self, iid, p, target, ignore_timer):
        if self.round_finished:
            return False
        if not ignore_timer and p.last_gren_timer > 0:
            return False
        items = p.pd.currentItems
        if iid in INC:
            if "molotov" not in items and "incgrenade" not in items:
                return False
        elif iid not in items:
            return False
        opp = p.team.opp
        if self.alive_count(opp) == 0:
            return False
        it = D.item(iid)
        R = ND * 6 * it["effectRadius"]
        if iid in INC or iid == "hegrenade":
            d = _d3((p.x, p.y, p.z), target)
            if d <= R:
                return False
            if iid == "hegrenade" and d >= ND * 14:
                return False
            for q in p.team.players:
                if q.state != DEAD and _d3((q.x, q.y, q.z), target) <= R:
                    return False
        if iid == "flashbang":
            n = 0
            for q in p.team.players:
                if q.state == DEAD:
                    continue
                if self.point_visible(target, q):
                    n += 1
            if n >= 2:
                return False
        if not ignore_timer:
            for g in self.grenades:
                Rg = ND * 6 * D.item(g.item)["effectRadius"]
                near = _d3(g.dest, target) <= Rg
                if g.owner.team.side == p.team.side:
                    if iid not in HE_DECOY and g.item not in HE_DECOY and near and g.is_active(True):
                        return False
                else:
                    if iid in SMOKE_FIRE and g.item in SMOKE_FIRE and near and g.is_active(False):
                        return False
        return True

    def try_throw(self, iid, p, target, ignore_timer, add_random):
        return self.try_throw_route(iid, p, [(p.x, p.y, p.z), target], ignore_timer, add_random)

    def try_throw_route(self, iid, p, route, ignore_timer, add_random, crng=None):
        if not self.check_grenade_possibility(iid, p, route[-1], ignore_timer):
            if iid == "decoy" or ignore_timer:
                return False
            if not self.check_grenade_possibility("decoy", p, route[-1], ignore_timer):
                return False
            iid = "decoy"
        if iid in p.pd.currentItems:
            p.pd.currentItems.remove(iid)
        route = list(route)
        if add_random:
            nodes = self.nav.nearest_nodes(route[-1], ND * 2)
            if nodes:
                n = self.nav.P[nodes[self.rng.Next(0, len(nodes))]]
                if len(route) > 1:
                    a = self.rng.range_f(-1.33 * ND, 1.33 * ND)
                    b = self.rng.range_f(-1.33 * ND, 1.33 * ND)
                    c = self.rng.range_f(-1.33 * ND, 0.0)
                    route[-1] = (n[0] + a, n[1] + b, n[2] + c)
        # ProceedThrowingGrenade
        p.last_gren_timer = (crng or self.rng).NextDouble() * 2.5 + 1.5
        p.engage_cof = 0.0
        g = Grenade()
        self.gid += 1
        g.gid = self.gid; g.owner = p; g.route = route; g.idx = 1
        g.x, g.y, g.z = route[0]
        g.speed = GREN_SPEED; g.reached = False; g.effect = 0.0; g.pss_stopped = False; g.dis_col = -1.0
        g.collider = False; g.dest = route[-1]; g.item = iid
        g.mod_saw = None
        if self.mod_tf and iid == "flashbang":        # [mod] turnflash: opponents who see the thrower now
            g.mod_saw = frozenset(e for e in p.team.opp.players if e.state != DEAD and p in e.visible)
        self.grenades.append(g)
        self.ev("grenade", actor=p.aid, type=iid, x=round(route[-1][0], 2), y=round(route[-1][1], 2))
        return True

    def grenade_update(self, g, dt):
        if not g.reached:
            step = dt * g.speed
            seg = g.route[g.idx]
            rem = math.sqrt((g.x - seg[0]) ** 2 + (g.y - seg[1]) ** 2 + (g.z - seg[2]) ** 2)
            g.x, g.y, g.z = move_towards(g.x, g.y, g.z, seg[0], seg[1], seg[2], step)
            if step >= rem:
                g.idx += 1
                if g.idx == len(g.route):
                    self._grenade_destination(g)
                else:
                    g.speed *= 0.66
        else:
            g.effect -= dt
            if not g.pss_stopped and g.effect < 0:
                g.pss_stopped = True
                g.collider = False
            if g.dis_col > 0:
                g.dis_col -= dt
                if g.dis_col <= 0 and not g.pss_stopped:
                    g.collider = True

    def _end_effect(self, g):
        g.effect = -2.0
        g.pss_stopped = True
        g.collider = False

    def _grenade_destination(self, g):
        g.reached = True
        it = D.item(g.item)
        g.effect = it["effectDuration"]
        g.collider = True
        g.pss_stopped = False
        g.dest = (g.x, g.y, g.z)
        gp = g.dest
        if g.item == "hegrenade":
            R = ND * 6 * 0.85
            for t in self.teams:
                for p in t.players:
                    if p.state == DEAD:
                        continue
                    d = _d3((p.x, p.y, p.z), gp)
                    if d <= R:
                        self.perform_shooting(g.owner, p, d, 1.0, "hegrenade")
            for s in self.grenades:
                if s.item == "smokegrenade" and s.reached and s.is_active(False) and _d3(s.dest, gp) < ND * 6 * (0.5 + 0.85):
                    s.collider = False
                    s.dis_col = 1.0
        elif g.item == "flashbang":
            R = ND * 6 * 2.5
            for t in self.teams:
                max_blind = 1.0 if (g.owner is not None and t is g.owner.team) else 2.0
                for p in t.players:
                    if p.state == DEAD:
                        continue
                    d = _d3((p.x, p.y, p.z), gp)
                    if d > R:
                        continue
                    if not self.point_visible(gp, p):
                        continue
                    if d <= 0.2 * R:
                        blind = max_blind
                    else:
                        k = (d - 0.2 * R) / (0.8 * R)
                        k = 0.0 if k < 0 else (1.0 if k > 1 else k)
                        blind = max_blind + (0.0 - max_blind) * k
                    if self.mod_tf and blind > 0:
                        blind = self.mod_turn_flash(p, g, blind)     # [mod] turnflash
                    p.blind_timer = blind
                    if g.owner is not None and blind > 0:
                        p.blinded_by = g.owner.pd.id
                        if t is not g.owner.team:
                            self.ev("blind", target=p.aid, sec=round(blind, 2), by=g.owner.aid, **self.mod_turn_ev)
        elif g.item == "smokegrenade":
            for s in self.grenades:
                if s.item in INC and s.reached and s.is_active(False) and _d3(s.dest, gp) <= ND * 6 * (0.5 + 0.3):
                    self._end_effect(s)
        elif g.item in INC:
            for s in self.grenades:
                if s.item == "smokegrenade" and s.reached and s.is_active(False) and _d3(s.dest, gp) <= ND * 6 * (0.5 + 0.3):
                    self._end_effect(g)
                    break
        if g.effect <= 0 and g.item not in ("smokegrenade",) + INC:
            g.collider = False

    def check_grenade_points(self):
        nav = self.nav
        for gp in self.gpoints:
            for team in self.teams:
                if not ((team.side == gp.side and gp.ready) or (team.side != gp.side and gp.other_ready)):
                    continue
                if self.tmod and self.mod_saving(team):
                    continue        # [mod] saveGrenades: lineups are kept for the entry / the retake
                best = None; bd = FLT_MAX
                for p in team.players:
                    if p.state == DEAD:
                        continue
                    d = _d3((p.x, p.y, p.z), gp.pos)
                    if d >= ND * 4:
                        continue
                    path = nav.generate_path(self.pnode(p), nav.nearest(*gp.pos), True, False)
                    if path is None or len(path) > 5:
                        continue
                    if not self.check_grenade_possibility(gp.gtype, p, gp.points[-1], False):
                        continue
                    if d < bd:
                        best = p; bd = d
                if best is not None:
                    if team.side == gp.side:
                        gp.ready = False
                    else:
                        gp.other_ready = False
                    if best.delay_t > 0:
                        best.activate_delayed()
                    best.set_target(gp.pos, "throwGrenadeFromPoint", False, None, gp)

    # ================================================================== drops (economy §6.1)
    def check_for_drop(self, p, has_target):
        if not self.drops:
            return
        pd = p.pd
        if has_target and pd.currentWeapon != "":
            return
        if pd.currentWeapon in ("awp", "ak47"):
            return
        for d in self.drops:
            if not d.active:
                continue
            if d.iid == "defuser":
                if p.team.side == ATTACK or "defuser" in pd.currentItems:
                    continue
            elif pd.currentWeapon != "" and d.iid not in ("awp", "ak47"):
                continue
            if _d3((p.x, p.y, p.z), d.pos) <= ND * 3:
                self.take_drop(p, d)
                return

    def take_drop(self, p, d):
        if p.state == DEAD:
            return
        if d.iid == "defuser":
            p.pd.currentItems.append("defuser")
        else:
            p.pd.currentWeapon = d.iid
            it = D.item(d.iid)
            p.shoot_timer = it["fireRate"] if it else p.shoot_timer
        d.active = False
        self.ev("pickup", actor=p.aid, item=d.iid)

    # ================================================================== round end (M §8.4)
    def do_round_finished(self, result):
        if self.round_finished:
            if result == R_EXPLODED:
                self.exploded_when_finished = True
            return
        self.round_finished = True
        self.exploded_when_finished = False
        self.result = result
        self.finish_total = self.total
        self.round_timer = -1.0
        self.round_timer_running = False
        if result == R_EXPLODED:
            self.ev("explode")
        for team in self.teams:
            team.call = BLANK
            for p in team.players:
                if result == R_EXPLODED:
                    self.perform_shooting(None, p, _d3((p.x, p.y, p.z), self.bomb_pos), 0.0, "")
                if p.state not in (DEAD, PLANTING) and not p.carrying:
                    p.pd.timeUpSurvived = (result == R_TIMEUP and team.side == ATTACK)
        self.ev("round_end_pre", result=RESULT_NAMES[result])


def _argmax_first(it, key):
    best = None; bv = None
    for i in it:
        v = key(i)
        if bv is None or v > bv:
            bv = v; best = i
    return best
