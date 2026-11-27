"""Information firewall between the emsim engine and the smart coach (smart_coach.py).

The coach never sees an engine state or a RoundReport.  It only receives two kinds of JSON dicts built here:

  pre_round_view(state, team)        before a round: public scoreboard + the team's OWN settled economy
  observe_round(report, team, ...)   after a round: what `team` could legally know about that round

Everything else in the report - the opponent's tactic id, buy type, money, loadouts, full trajectories, team calls,
handicap, the engine RNG - is read here only to decide *what we perceived*, and is never copied out.

What `team` perceives (all constants below):
  * public:  score, result / end reason, duration, bomb plant site + time, defuse / explosion time, kill feed
             (killer, victim, weapon, headshot, wallbang, killer flashed), alive counts.
  * own:     own buy type, own tactic id, own economy rows, own buy events, own calls, own frames (positions/hp),
             own damage dealt and taken, own blinds.
  * seen:    an enemy is "seen" at a sample time when any own alive player has an unobstructed line of sight to
             him: the engine's coarse node table (data/maps/los_<map>.npz, class 0 = blocked for every node pair,
             2 = clear for every pair) and, for the mixed class, the exact emsim.geom linecast between the two view
             points (ground + VIEW_DZ), blocked by active smokes (sphere SMOKE_R around the landing point).  The
             same geometry and test order as Manager.visible() in the engine, applied to the 0.25 s replay frames
             (player z is recovered by tracking the nearest nav node, starting from the spawn height).  Engine
             "spot" events by own players (a target acquired) are added as seen too.  A seen record carries the
             enemy aid, position and the weapon in his hands (start loadout + pickups seen so far).
  * heard:   footsteps: an enemy who moved faster than HEAR_MIN_SPEED over the last HEAR_DT seconds within
             HEAR_RADIUS (3D) of any own alive player, and is not seen at that moment, yields an anonymous
             noisy position (gaussian, sigma = HEAR_NOISE_BASE + HEAR_NOISE_FRAC * distance to the nearest
             listener).  No identity, no weapon.  Noise RNG is derived from (seed, round, team).
  * deaths:  own deaths: where we died, the killer and weapon (kill feed), the killer's position if he was
             seen around the kill, otherwise only a compass bearing (8 sectors) and a distance bucket.
  * enemy grenades: landing point and type of an enemy grenade that lands within HEAR_RADIUS of an own alive
             player or in his line of sight (you hear / see it).

Coordinates are the frames' map-layout space (u, v in 0..1, emsim.map_layout).  Positions are also tagged with a
static map zone ('A', 'B', 'mid') computed from the public bomb-site points of the map.
"""
import copy
import hashlib
import math
import random

OBS_VERSION = 1
FRAME_DT = 0.25            # engine replay sampling (emsim sim.FRAME_DT)
SEE_DT = 0.5               # line-of-sight sampling step (seconds)
HEAR_DT = 1.0              # footstep sampling step (seconds)
HEAR_RADIUS = 20.0         # map units (1 unit ~ 50 CS units => ~1000 CS units, CS2 running footsteps ~1100)
HEAR_MIN_SPEED = 1.5       # map units / s; standing or crouch-slow players are silent (run speed is 6.66)
HEAR_NOISE_BASE = 1.5      # map units
HEAR_NOISE_FRAC = 0.12     # extra sigma per unit of distance to the nearest listener
SMOKE_LIFE = 17.0          # seconds a smoke blocks sight after the throw event (15 s effect + flight, conservative)
SITE_RADIUS = 16.0         # map units around a bomb-site point that count as "on site"
DEATH_NEAR, DEATH_MID = 8.0, 20.0   # distance buckets of an unseen killer
KILL_SEEN_WINDOW = 1.0     # seconds: a killer seen this close to the kill has a known position
COMPASS = ('E', 'NE', 'N', 'NW', 'W', 'SW', 'S', 'SE')
BUY_NAMES = ('Pistol', 'FullBuy', 'SemiBuy', 'Force', 'Eco')
# Engine report keys that must never be copied into an observation unfiltered (tests check this).
PRIVATE_REPORT_KEYS = ('tactic', 'buy', 'handicap', 'economy', 'frames', 'events', 'ticks', 'shots', 'decisive')
PUBLIC_EVENT_KINDS = ('kill', 'plant', 'defuse', 'explode', 'round_end')


def _emsim():
    from . import emsim  # noqa: F401  (package import; the engine lives in the plugin sub-package)
    from .emsim import data as D, geom as G, match as EM, nav as N, sim as S, economy as E
    return D, G, EM, N, S, E


def _rng(seed, rnd, team, salt):
    h = hashlib.sha256(f'obs|{seed}|{rnd}|{team}|{salt}'.encode('utf8')).digest()
    return random.Random(int.from_bytes(h[:8], 'big'))


def _team_of(aid):
    return int(str(aid).split(':')[0])


class _MapGeo:
    """Static per-map geometry (cached per process): transform, nav, los, site points."""
    _cache = {}

    def __new__(cls, mid):
        g = cls._cache.get(mid)
        if g is None:
            g = super().__new__(cls)
            g._init(mid)
            cls._cache[mid] = g
        return g

    def _init(self, mid):
        D, G, EM, N, S, E = _emsim()
        mj = D.map_json(mid)
        self.mid = mid
        self.nav = N.get_nav(mid, mj)
        self.los = G.get_los(mid)
        tr = EM._transform(mid)
        self.x0, self.y0, self.scale = tr['x0'], tr['y0'], tr['scale']
        self.vdz = S.VDZ
        self.smoke_r = S.SMOKE_R
        self.smoke_dz = S.SMOKE_DZ
        self.spawn = {'T': mj['spawn']['T'], 'CT': mj['spawn']['CT']}
        sites = {}
        for tp in mj['tactical']['T']:
            if tp.get('alert') == 'PlantSite' and tp.get('site') in ('A', 'B'):
                sites.setdefault(tp['site'], []).append(tp['p'])
        self.sites = {k: tuple(sum(c[i] for c in v) / len(v) for i in range(3)) for k, v in sites.items()}

    def world(self, u, v):
        return u * self.scale + self.x0, v * self.scale + self.y0

    def uv(self, x, y):
        return round((x - self.x0) / self.scale, 4), round((y - self.y0) / self.scale, 4)

    def zone(self, x, y):
        best, bd = 'mid', SITE_RADIUS
        for k, p in self.sites.items():
            d = math.hypot(x - p[0], y - p[1])
            if d < bd:
                best, bd = k, d
        return best

    def site_lean(self, x, y):
        """Signed lean towards A (+1) or B (-1): (dB - dA) / (dA + dB)."""
        a, b = self.sites.get('A'), self.sites.get('B')
        if not a or not b:
            return 0.0
        da = math.hypot(x - a[0], y - a[1]); db = math.hypot(x - b[0], y - b[1])
        return round((db - da) / max(1e-6, da + db), 3)


def _tracks(geo, frames, attack):
    """World (x, y, z, node) per frame per aid; z recovered by tracking the nearest nav node from the spawn height."""
    aids = frames['players']
    xs, ys, hps = frames['x'], frames['y'], frames['hp']
    nav = geo.nav
    out = {}
    for j, aid in enumerate(aids):
        side = 'T' if _team_of(aid) == attack else 'CT'
        sp = geo.spawn[side]
        z = sum(p[2] for p in sp) / len(sp)
        rows = []
        for i in range(len(xs)):
            x, y = geo.world(xs[i][j], ys[i][j])
            n = nav.nearest(x, y, z)
            z = nav.P[n][2]
            rows.append((x, y, z, n, hps[i][j] if i < len(hps) else 0))
        out[aid] = rows
    return out


def _smokes(events):
    out = []
    for e in events:
        if e.get('kind') == 'grenade' and e.get('type') == 'smokegrenade':
            out.append((float(e['t']), float(e['x']), float(e['y'])))
    return out


def _smoke_blocks(geo, smokes, t, a, b):
    r2 = geo.smoke_r * geo.smoke_r
    for ts, sx, sy in smokes:
        if not ts <= t <= ts + SMOKE_LIFE:
            continue
        # 2D segment / circle test (smoke z unknown from the event: conservative, blocks at any height)
        ax, ay = a[0] - sx, a[1] - sy
        dx, dy = b[0] - a[0], b[1] - a[1]
        if ax * ax + ay * ay <= r2:
            continue                      # observer inside the smoke: the engine does not block such a ray
        A = dx * dx + dy * dy
        if A == 0:
            continue
        tt = max(0.0, min(1.0, -(ax * dx + ay * dy) / A))
        cx, cy = ax + tt * dx, ay + tt * dy
        if cx * cx + cy * cy <= r2:
            return True
    return False


def line_of_sight(geo, a, b):
    """Static-geometry sight between two tracked samples (x, y, z, node, hp): engine coarse table + exact linecast."""
    c = geo.los.cls[a[3]][b[3]]
    if c == 0:
        return False
    if c == 2:
        return True
    return not geo.los.linecast(a[0], a[1], a[2] + geo.vdz, b[0], b[1], b[2] + geo.vdz)


def _bearing(dx, dy):
    ang = math.degrees(math.atan2(dy, dx)) % 360.0
    return COMPASS[int(((ang + 22.5) % 360.0) // 45.0)]


def _dist_bucket(d):
    return 'near' if d < DEATH_NEAR else ('mid' if d < DEATH_MID else 'far')


def _weapon_book(report, team):
    """Enemy weapons in hand over time: start loadout (economy rows) + pickups.  Internal only."""
    held = {}
    for r in report.get('economy') or []:
        aid = r.get('aid')
        if aid and _team_of(aid) != team:
            held[aid] = [(0.0, r.get('weapon') or r.get('pistol') or '')]
    for e in report.get('events') or []:
        if e.get('kind') == 'pickup' and e.get('actor') and _team_of(e['actor']) != team and e.get('item') not in ('c4', 'defuser'):
            held.setdefault(e['actor'], [(0.0, '')]).append((float(e['t']), e['item']))
    return held


def _weapon_at(book, aid, t):
    w = ''
    for tt, item in book.get(aid, []):
        if tt <= t:
            w = item
    return w


def observe_round(report, team, map_id, seed='', see_dt=SEE_DT):
    """Legal observation of the finished round `report` (emsim.play_round return value) for `team` (0/1).

    map_id: original map id ('mirage' ...); seed: any stable string (match seed) for the hearing noise RNG.
    """
    team = int(team)
    opp = 1 - team
    geo = _MapGeo(map_id)
    attack = int(report['attack'])
    duration = float(report.get('duration') or 0.0)
    events = report.get('events') or []
    score = list(report['score'])
    rnd = int(report['number'])
    obs = {
        'v': OBS_VERSION, 'team': team, 'map': map_id, 'round': rnd, 'side': 'T' if team == attack else 'CT',
        'result': report['result'], 'winner': int(report['winner']), 'won': int(report['winner']) == team,
        'score': [score[team], score[opp]], 'duration': round(duration, 2),
        'plant': None, 'defuse_t': None, 'explode_t': None,
        'kills': [], 'seen': [], 'heard': [], 'deaths': [], 'enemy_grenades': [],
        'own': {'buy': (report.get('buy') or [None, None])[team], 'tactic': (report.get('tactic') or [None, None])[team],
                'economy': [dict(r) for r in report.get('economy') or [] if _team_of(r.get('aid', '9:9')) == team],
                'buys': [], 'calls': [], 'damage_dealt': [], 'damage_taken': [], 'blinded': [], 'frames': None},
    }
    # ---- public + own events
    for e in events:
        k = e.get('kind')
        t = float(e.get('t', 0.0))
        if k == 'kill':
            obs['kills'].append({'t': round(t, 2), 'actor': e.get('actor'), 'target': e.get('target'), 'weapon': e.get('weapon'),
                                 'headshot': bool(e.get('headshot')), 'wallbang': bool(e.get('wallbang')), 'flash': bool(e.get('flash')),
                                 'post': bool(e.get('post'))})
        elif k == 'plant':
            obs['plant'] = {'t': round(t, 2), 'site': e.get('site')}
        elif k == 'defuse':
            obs['defuse_t'] = round(t, 2)
        elif k == 'explode':
            obs['explode_t'] = round(t, 2)
        elif k == 'buy' and _team_of(e['actor']) == team:
            obs['own']['buys'].append({kk: copy.deepcopy(v) for kk, v in e.items() if kk != 'kind'})
        elif k == 'call' and e.get('team') == team:
            obs['own']['calls'].append({'t': round(t, 2), 'call': e.get('call')})
        elif k == 'damage' and e.get('actor') and _team_of(e['actor']) == team and not e.get('friendly'):
            obs['own']['damage_dealt'].append({'t': round(t, 2), 'actor': e['actor'], 'target': e.get('target'), 'dmg': e.get('dmg'),
                                               'weapon': e.get('weapon'), 'part': e.get('part')})
        elif k == 'damage' and e.get('target') and _team_of(e['target']) == team:
            obs['own']['damage_taken'].append({'t': round(t, 2), 'target': e['target'], 'dmg': e.get('dmg'), 'part': e.get('part')})
        elif k == 'blind' and e.get('target') and _team_of(e['target']) == team:
            obs['own']['blinded'].append({'t': round(t, 2), 'target': e['target'], 'sec': e.get('sec')})
    frames = report.get('frames') or {}
    if not frames.get('x'):
        obs['alive_end'] = _alive_from_kills(obs['kills'], team)
        return obs
    tr = _tracks(geo, frames, attack)
    own_aids = [a for a in frames['players'] if _team_of(a) == team]
    opp_aids = [a for a in frames['players'] if _team_of(a) == opp]
    nfr = len(frames['x'])
    last = min(nfr - 1, int(round(duration / FRAME_DT)))
    # own frames: full trajectories of our own players only
    obs['own']['frames'] = {'dt': FRAME_DT, 'players': own_aids,
                            'x': [[frames['x'][i][frames['players'].index(a)] for a in own_aids] for i in range(last + 1)],
                            'y': [[frames['y'][i][frames['players'].index(a)] for a in own_aids] for i in range(last + 1)],
                            'hp': [[frames['hp'][i][frames['players'].index(a)] for a in own_aids] for i in range(last + 1)]}
    smokes = _smokes(events)
    book = _weapon_book(report, team)

    def alive(aid, i):
        return tr[aid][i][4] > 0

    def seen_rec(aid, i, by):
        x, y, z, n, hp = tr[aid][i]
        u, v = geo.uv(x, y)
        return {'t': round(i * FRAME_DT, 2), 'aid': aid, 'x': u, 'y': v, 'zone': geo.zone(x, y), 'lean': geo.site_lean(x, y),
                'weapon': _weapon_at(book, aid, i * FRAME_DT), 'by': by}

    # ---- seen (line of sight)
    step = max(1, int(round(see_dt / FRAME_DT)))
    seen_at = set()
    for i in range(0, last + 1, step):
        t = i * FRAME_DT
        watchers = [a for a in own_aids if alive(a, i)]
        if not watchers:
            continue
        for e in opp_aids:
            if not alive(e, i):
                continue
            pe = tr[e][i]
            for w in watchers:
                pw = tr[w][i]
                if line_of_sight(geo, pw, pe) and not _smoke_blocks(geo, smokes, t, pw, pe):
                    obs['seen'].append(seen_rec(e, i, w))
                    seen_at.add((e, i))
                    break
    for ev in events:   # engine target acquisition by our own players
        if ev.get('kind') == 'spot' and ev.get('actor') and _team_of(ev['actor']) == team and _team_of(ev.get('target', '9:9')) == opp:
            i = min(last, int(round(float(ev['t']) / FRAME_DT)))
            if (ev['target'], i) not in seen_at and alive(ev['target'], i):
                obs['seen'].append(seen_rec(ev['target'], i, ev['actor']))
                seen_at.add((ev['target'], i))
    obs['seen'].sort(key=lambda r: (r['t'], r['aid']))
    # ---- heard (footsteps)
    rng = _rng(seed, rnd, team, 'hear')
    hstep = max(1, int(round(HEAR_DT / FRAME_DT)))
    for i in range(hstep, last + 1, hstep):
        listeners = [tr[a][i] for a in own_aids if alive(a, i)]
        if not listeners:
            continue
        for e in opp_aids:
            if not alive(e, i) or any((e, j) in seen_at for j in range(i - step + 1, i + 1)):
                continue
            p, q = tr[e][i], tr[e][i - hstep]
            speed = math.hypot(p[0] - q[0], p[1] - q[1]) / HEAR_DT
            if speed < HEAR_MIN_SPEED:
                continue
            d = min(math.sqrt((p[0] - l[0]) ** 2 + (p[1] - l[1]) ** 2 + (p[2] - l[2]) ** 2) for l in listeners)
            if d > HEAR_RADIUS:
                continue
            sig = HEAR_NOISE_BASE + HEAR_NOISE_FRAC * d
            nx, ny = p[0] + rng.gauss(0.0, sig), p[1] + rng.gauss(0.0, sig)
            u, v = geo.uv(nx, ny)
            obs['heard'].append({'t': round(i * FRAME_DT, 2), 'x': u, 'y': v, 'zone': geo.zone(nx, ny), 'lean': geo.site_lean(nx, ny),
                                 'sigma': round(sig, 2)})
    # ---- own deaths
    for k in obs['kills']:
        if k['post'] or not k['target'] or _team_of(k['target']) != team:
            continue
        i = min(last, int(round(k['t'] / FRAME_DT)))
        i0 = max(0, i - 1)
        dx_, dy_, dz_, _, _ = tr[k['target']][i0]
        u, v = geo.uv(dx_, dy_)
        rec = {'t': k['t'], 'aid': k['target'], 'x': u, 'y': v, 'zone': geo.zone(dx_, dy_), 'lean': geo.site_lean(dx_, dy_),
               'killer': k['actor'], 'weapon': k['weapon'], 'killer_seen': False}
        ka = k['actor']
        if ka and _team_of(ka) == opp:
            win = int(round(KILL_SEEN_WINDOW / FRAME_DT))
            seen_k = [s for s in obs['seen'] if s['aid'] == ka and abs(s['t'] - k['t']) <= KILL_SEEN_WINDOW + 1e-9]
            if seen_k:
                s = min(seen_k, key=lambda s: abs(s['t'] - k['t']))
                rec.update(killer_seen=True, kx=s['x'], ky=s['y'], kzone=s['zone'])
            else:
                kx, ky = tr[ka][i0][0], tr[ka][i0][1]
                rec.update(bearing=_bearing(kx - dx_, ky - dy_), dist=_dist_bucket(math.hypot(kx - dx_, ky - dy_)))
            del win
        obs['deaths'].append(rec)
    # ---- enemy grenades we could see or hear land
    for e in events:
        if e.get('kind') != 'grenade' or not e.get('actor') or _team_of(e['actor']) != opp:
            continue
        i = min(last, int(round(float(e['t']) / FRAME_DT)))
        gx, gy = float(e['x']), float(e['y'])
        n = geo.nav.nearest(gx, gy, tr[e['actor']][i][2])
        gp = (gx, gy, geo.nav.P[n][2], n, 1)
        ok = False
        for a in own_aids:
            if not alive(a, i):
                continue
            pa = tr[a][i]
            if math.hypot(pa[0] - gx, pa[1] - gy) <= HEAR_RADIUS or line_of_sight(geo, pa, gp):
                ok = True
                break
        if ok:
            u, v = geo.uv(gx, gy)
            obs['enemy_grenades'].append({'t': round(float(e['t']), 2), 'type': e.get('type'), 'x': u, 'y': v,
                                          'zone': geo.zone(gx, gy), 'lean': geo.site_lean(gx, gy)})
    # ---- own presence: first time any own alive player stood in each zone (own information)
    first = {}
    for i in range(0, last + 1, step):
        for a in own_aids:
            if alive(a, i):
                z = geo.zone(tr[a][i][0], tr[a][i][1])
                if z != 'mid' and z not in first:
                    first[z] = round(i * FRAME_DT, 2)
    obs['own']['zones'] = first
    obs['alive_end'] = _alive_from_kills(obs['kills'], team)
    return obs


def _alive_from_kills(kills, team):
    dead = [0, 0]
    for k in kills:
        if k.get('target'):
            dead[0 if _team_of(k['target']) == team else 1] += 1
    return [5 - dead[0], 5 - dead[1]]


# ---------------------------------------------------------------- pre-round view

def pre_round_view(state, team):
    """What `team` knows before the next round: public scoreboard/round info and its OWN settled economy.

    The settlement is replayed on copies (economy.settle_round needs both sides, as in emsim_adapter.preview_buy);
    only the own team's numbers and the public round facts are returned.
    """
    D, G, EM, N, S, E = _emsim()
    team = int(team)
    opp = 1 - team
    r = state['round'] + 1
    played = r - 1
    att_i = EM.attack_team_for_round(state, r)
    side = 0 if team == att_i else 1
    s = state['score']
    view = {'v': OBS_VERSION, 'team': team, 'map': state['map'], 'round': r, 'side': 'T' if side == 0 else 'CT',
            'score': [s[team], s[opp]], 'half_rounds': E.H, 'last_result': state.get('last_result_name') or _result_name(S, state.get('last_result')),
            'last_won': None if state.get('last_winner') is None else state['last_winner'] == team,
            'pistol': E.half_number(r) != -1 and r <= 2 * E.H, 'half_start': E.half_number(r) != -1,
            'half_last': E.half_number(r + 1) != -1, 'overtime': r > 2 * E.H}
    dec = E.is_decisive_round(played, s[0], s[1], att_i == 0)
    # decisive for us (original StartNextRoundFromUi: AI Eco -> Force on these rounds)
    view['decisive_me'] = dec in ((E.FOR_ATTACK if side == 0 else E.FOR_DEFENCE), E.FOR_BOTH)
    view['decisive_opp'] = dec in ((E.FOR_DEFENCE if side == 0 else E.FOR_ATTACK), E.FOR_BOTH)
    if state.get('winner') is not None:
        view['finished'] = True
        return view
    ts = copy.deepcopy(state['tstate'])
    def_i = 1 - att_i
    att = {'handicap': ts[att_i]['handicap'], 'loseBonus': ts[att_i]['loseBonus'], 'players': copy.deepcopy(state['pstate'][att_i])}
    dfn = {'handicap': ts[def_i]['handicap'], 'loseBonus': ts[def_i]['loseBonus'], 'players': copy.deepcopy(state['pstate'][def_i])}
    lose_bonus_before = (att if side == 0 else dfn)['loseBonus']
    if E.half_number(r) != -1:
        E.half_reset(att, dfn, played)
        lose_bonus_before = 1
    else:
        E.settle_round(att, dfn, copy.deepcopy(state['pstate'][att_i]), copy.deepcopy(state['pstate'][def_i]),
                       state['last_result'], played, 0.075, 0.09)      # rA/rD only move handicap (not exported)
    mine = att if side == 0 else dfn
    view['players'] = [{'aid': f'{team}:{j}', 'money': int(p['money']), 'weapon': p['weapon'], 'pistol': p['pistol'],
                        'items': list(p['items']), 'armor': p['armor']} for j, p in enumerate(mine['players'])]
    view['team_money'] = sum(p['money'] for p in view['players'])
    view['equip_value'] = sum(E.equip_value(p) for p in mine['players']) if hasattr(E, 'equip_value') else \
        sum(D.cost(p['weapon']) + D.cost(p['pistol']) + sum(D.cost(i) for i in p['items']) for p in mine['players'])
    view['lose_bonus'] = mine['loseBonus']
    view['lose_bonus_paid'] = lose_bonus_before
    rec = E.recommend(mine, side, played, state['last_result'])
    view['recommended'] = 'Pistol' if view['pistol'] else E.BT_NAMES[rec]
    view['recommended_ai'] = 'Force' if view['recommended'] == 'Eco' and view['decisive_me'] else view['recommended']
    return view


def _result_name(S, res):
    if res is None:
        return None
    try:
        return S.RESULT_NAMES[res]
    except (IndexError, TypeError):
        return None
