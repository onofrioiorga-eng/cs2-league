"""Create the scripted matches in the base copy at virtual time T0.  Usage: restart_setup.py STATE_DIR"""
import json, sys, uuid
from restart_common import stores, save_json
if __name__ == "__main__":

    state = sys.argv[1]
    league, ms = stores(state)
    T0 = 2_000_000_000.0   # virtual clock (2033), far from any real deadline in the copy
    with league.connect() as db:
        live = [r[0] for r in db.execute("SELECT id FROM cs_matches WHERE status NOT IN ('finished','cancelled')")]
        # Two active members of one group with a full lineup, no running match and no automatic acceptance.
        rows = db.execute("""
            SELECT l.gid, l.uid FROM league_lineup l JOIN league_members m ON m.gid=l.gid AND m.uid=l.uid AND m.active
            WHERE l.gid NOT LIKE 'academy:%' AND NOT EXISTS(SELECT 1 FROM cs_match_locks k WHERE k.gid=l.gid AND k.uid=l.uid)
              AND NOT EXISTS(SELECT 1 FROM cs_auto_accept a WHERE a.gid=l.gid AND a.uid=l.uid)
            GROUP BY l.gid, l.uid HAVING count(*)=5 ORDER BY l.gid, l.uid""").fetchall()
    by_gid = {}
    for gid, uid in rows:
        by_gid.setdefault(gid, []).append(uid)
    gid = max(by_gid, key=lambda g: len(by_gid[g]))
    created = []
    for a in by_gid[gid]:
        for b in by_gid[gid]:
            if a == b or created:
                continue
            try:
                r = ms.action(gid, a, {'action': 'create', 'mode': 'friendly', 'target': b}, uuid.uuid4().hex, now=T0)
                created.append({'id': r['id'], 'gid': gid, 'uids': [a, b], 'kind': 'friendly-manual'})
            except ValueError as exc:
                print('skip', a, b, exc)
    r = ms.action(gid, by_gid[gid][-1], {'action': 'create', 'mode': 'exhibition', 'clubs': ['Vitality', 'Spirit']}, uuid.uuid4().hex, now=T0)
    created.append({'id': r['id'], 'gid': gid, 'uids': [by_gid[gid][-1], ''], 'kind': 'exhibition-auto'})
    with league.connect() as db:
        for mid in live:
            g, = db.execute('SELECT gid FROM cs_matches WHERE id=?', (mid,)).fetchone()
            s = json.loads(db.execute('SELECT state FROM cs_matches WHERE id=?', (mid,)).fetchone()[0])
            # Copied live matches: rebase their deadlines onto the virtual clock (same time left as in the copy).
            created.append({'id': mid, 'gid': g, 'uids': s['uids'], 'kind': 'copied-' + s['mode'] + '-' + s['status']})
        copy_time = db.execute('SELECT max(updated) FROM cs_matches').fetchone()[0]
        db.execute('BEGIN IMMEDIATE')
        for mid in live:
            s = json.loads(db.execute('SELECT state FROM cs_matches WHERE id=?', (mid,)).fetchone()[0])
            for k in ('deadline', 'pause_until'):
                if isinstance(s.get(k), (int, float)):
                    s[k] = s[k] - copy_time + T0
            ms._save(db, s)
    ms.close()
    save_json(f'{state}/scenario.json', {'t0': T0, 'matches': created})
    print(json.dumps(created, ensure_ascii=False))
