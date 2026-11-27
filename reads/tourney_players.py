"""Per-event player standings, built exclusively from published series."""
import json

from . import match_insights


PLAYOFF = {'ROUND_OF_16', 'QUARTER_FINAL', 'SEMI_FINAL', 'GRAND_FINAL'}
TOTALS = ('maps', 'rounds', 'kills', 'deaths', 'damage', 'rating_points', 'rated_rounds')


def summarize(state, insights=None):
    """One small record per side and card, with integer hundredths of Rating × rounds."""
    rows = {}
    for i, m in enumerate(state.get('completed', [])):
        rounds = m.get('round', 0)
        if not rounds or not any(m.get('teams') or []):
            continue
        ins = match_insights.map_insights(m) if insights is None else insights[i]
        grades = {(p['team'], p['id']): p for p in ins['players']} if ins and ins['rounds'] == rounds else {}
        for side, squad in enumerate(m['teams']):
            for p in squad:
                engine_id = p['id']
                pid = engine_id.removesuffix('~2') if side == 1 else engine_id
                row = rows.setdefault((side, pid), dict(side=side, pid=pid, name=p['name'], **dict.fromkeys(TOTALS, 0)))
                row['maps'] += 1
                row['rounds'] += rounds
                grade = grades.get((side, engine_id))
                stats = p['stats']
                for field in ('kills', 'deaths', 'damage'):
                    row[field] += stats[field]
                if grade is not None:
                    row['rated_rounds'] += rounds
                    row['rating_points'] += round(grade['rating'] * 100) * rounds
    return list(rows.values())


def save(db, mid, rows):
    db.execute('INSERT OR IGNORE INTO cs_tourney_player_stats(mid,stats) VALUES(?,?)',
               (mid, json.dumps(rows, ensure_ascii=False, separators=(',', ':'))))


def events(db, gid):
    rows = db.execute("""SELECT id,kind,start,status,json_extract(state,'$.name'),
        coalesce(json_array_length(state,'$.rounds'),0) FROM cs_tourneys
        WHERE gid IN (?,?) AND status IN ('running','finished') ORDER BY start DESC,id DESC LIMIT 80""",
                      (gid, 'academy:' + gid))
    return [{'id': tid, 'name': name or kind, 'start': start, 'status': status, 'rounds': rounds}
            for tid, kind, start, status, name, rounds in rows]


def standings(db, gid, tid, phase, tiers, *, cached_only=False):
    event = db.execute("""SELECT gid,state FROM cs_tourneys WHERE id=? AND gid IN (?,?)
        AND status IN ('running','finished')""", (tid, gid, 'academy:' + gid)).fetchone()
    if event is None:
        return None
    gid, raw = event
    st = json.loads(raw or '{}')
    teams = st.get('teams', [])
    cached = dict(db.execute('''SELECT m.mid,s.stats FROM cs_tourney_matches m
        LEFT JOIN cs_tourney_player_stats s ON s.mid=m.mid WHERE m.tid=? AND m.gid=?''', (tid, gid)))
    rows = {}
    series = covered = 0
    for rnd in st.get('rounds', []):
        for match in rnd['matches']:
            playoff = match.get('stage') in PLAYOFF
            if (phase == 'playoff' and not playoff) or (phase == 'early' and playoff):
                continue
            series += 1
            mid = match.get('mid')
            if mid not in cached:
                continue
            if cached[mid] is None and cached_only:
                continue
            if cached[mid] is None:  # historical database before backfill
                record = db.execute('SELECT state FROM cs_matches WHERE id=? AND gid=?', (mid, gid)).fetchone()
                parts = summarize(json.loads(record[0])) if record else []
            else:
                parts = json.loads(cached[mid])
            if not parts:
                continue
            covered += 1
            for part in parts:
                ti = match['a'] if part['side'] == 0 else match['b']
                team = teams[ti]
                uid, pid = team.get('uid'), part['pid']
                if not uid or pid.startswith('trainee-'):
                    continue
                key = (uid, pid)
                if key not in rows:
                    snapshot = team.get('card_tiers', {}).get(pid)
                    rows[key] = dict(uid=uid, pid=pid, name=part['name'], team=team['name'],
                                     tier=snapshot or tiers.get(pid), historic_tier=bool(snapshot),
                                     series=0, **dict.fromkeys(TOTALS, 0))
                r = rows[key]
                r['series'] += 1
                for field in TOTALS:
                    r[field] += part[field]
    for r in rows.values():
        points, rated = r.pop('rating_points'), r.pop('rated_rounds')
        r['rating'] = round(points / (100 * rated), 2) if rated == r['rounds'] and rated else None
        r['adr'] = round(r.pop('damage') / r['rounds'], 1)
        r['small'] = r['series'] < 2 or r['maps'] < 5
    return {'series': series, 'covered': covered, 'rows': list(rows.values())}
