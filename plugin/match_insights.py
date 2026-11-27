"""Per-map match insights for the match page, computed from the round events already kept in the match state.

Only reads m['teams'] and m['history'][*]['events'] (the compact kill / round_end events of every round), so it works for
matches played before this module existed.  Rounds whose detail was dropped (old tournament series) are skipped; a map with
no round detail at all returns None.

Per player: K/D/A from the kill events, 2K-5K multi-kills, 1vN clutches (attempts and wins), KAST and an HLTV 2.0 style
rating (published approximation; ADR from the engine's damage total).  The map MVP is the highest rating on the team that
won the map (any team while the map is still being played); kills, then ADR break ties.  `duels[a][b]` = kills of player a on player b.
"""

TRADE_WINDOW = 5.0


def _aid(t, i):
    return f'{t}:{i}'


def map_insights(m):
    teams = m.get('teams') or []
    if len(teams) != 2:
        return None
    players = {}
    for t, squad in enumerate(teams):
        for i, p in enumerate(squad):
            st = p.get('stats') or {}
            players[_aid(t, i)] = {'aid': _aid(t, i), 'team': t, 'id': p.get('id'), 'name': p.get('name'), 'role': p.get('role'),
                                   'kills': 0, 'deaths': 0, 'assists': 0, 'kast': 0, 'multi': [0, 0, 0, 0], 'clutch': {},
                                   'damage': int(st.get('damage') or 0)}
    duels = {a: {} for a in players}
    highlights = []
    rounds = 0
    for r in m.get('history') or []:
        events = r.get('events')
        if not events:
            continue
        rounds += 1
        end = next((e for e in events if e.get('kind') == 'round_end'), None)
        winner = end.get('winner') if end else r.get('winner')
        alive = [{a for a, p in players.items() if p['team'] == t} for t in (0, 1)]
        kills_in = {a: 0 for a in players}
        died_at, killed_by, assisted, killed_any = {}, {}, set(), set()
        last_one = {}                       # team -> (aid, enemies alive when he became the last one)
        for e in sorted((e for e in events if e.get('kind') == 'kill'), key=lambda e: e.get('t', 0)):
            a, v = e.get('actor'), e.get('target')
            if v not in players:
                continue
            vt = players[v]['team']
            if v in alive[vt]:
                alive[vt].discard(v)
            players[v]['deaths'] += 1
            died_at[v], killed_by[v] = float(e.get('t', 0)), a
            if a in players and players[a]['team'] != vt:
                players[a]['kills'] += 1
                kills_in[a] += 1
                killed_any.add(a)
                duels[a][v] = duels[a].get(v, 0) + 1
            if e.get('assist') in players and players[e['assist']]['team'] != vt:
                players[e['assist']]['assists'] += 1
                assisted.add(e['assist'])
            for t in (0, 1):
                if len(alive[t]) == 1 and t not in last_one and alive[1 - t]:
                    last_one[t] = (next(iter(alive[t])), len(alive[1 - t]))
        # KAST: kill, assist, survived, or traded (killer died within 5 s)
        for aid in players:
            traded = aid in died_at and killed_by.get(aid) in died_at and 0 <= died_at[killed_by[aid]] - died_at[aid] <= TRADE_WINDOW
            if aid in killed_any or aid in assisted or aid not in died_at or traded:
                players[aid]['kast'] += 1
        for aid, n in kills_in.items():
            if n >= 2:
                players[aid]['multi'][min(n, 5) - 2] += 1
                highlights.append({'round': r.get('number'), 'aid': aid, 'kind': 'multi', 'n': n})
        for t, (aid, n) in last_one.items():
            won = winner == t
            c = players[aid]['clutch'].setdefault(str(n), [0, 0])
            c[0] += 1
            c[1] += 1 if won else 0
            highlights.append({'round': r.get('number'), 'aid': aid, 'kind': 'clutch', 'n': n, 'won': won})
    if not rounds:
        return None
    out = []
    for p in players.values():
        kpr, dpr, apr = p['kills'] / rounds, p['deaths'] / rounds, p['assists'] / rounds
        kast, adr = p['kast'] / rounds * 100, p['damage'] / max(m.get('round') or rounds, 1)
        impact = 2.13 * kpr + 0.42 * apr - 0.41
        rating = 0.0073 * kast + 0.3591 * kpr - 0.5329 * dpr + 0.2372 * impact + 0.0032 * adr + 0.1587
        att = sum(c[0] for c in p['clutch'].values())
        won = sum(c[1] for c in p['clutch'].values())
        out.append(dict(p, kast_rounds=p['kast'], kast=round(kast), adr=round(adr, 1), rating=round(rating, 2), clutch_att=att, clutch_won=won))
    pool = [p for p in out if p['team'] == m.get('winner')] or out   # MVP from the map winner only
    mvp = max(pool, key=lambda p: (p['rating'], p['kills'], p['adr']))
    return {'rounds': rounds, 'players': out, 'duels': duels, 'highlights': highlights, 'mvp': mvp['aid'], 'mvp_name': mvp['name']}
