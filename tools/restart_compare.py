"""Normalised result of a run, for comparing runs.  Usage: restart_compare.py STATE_DIR > result.json"""
import hashlib, json, sqlite3, sys
from restart_common import load_json

state = sys.argv[1]
scenario = load_json(f'{state}/scenario.json', None)
ids = [m['id'] for m in scenario['matches']]
TIME_KEYS = {'created', 'updated', 'ended', 'deadline', 'pause_until', 'native_poll_at', 'rev', 'at', 'time'}


def strip(v):
    if isinstance(v, dict):
        return {k: strip(x) for k, x in v.items() if k not in TIME_KEYS}
    if isinstance(v, list):
        return [strip(x) for x in v]
    return v


db = sqlite3.connect(f'file:{state}/dream_team.db?mode=ro', uri=True)
q = ','.join(map(str, ids))
out = {'matches': {}}
for mid, status, raw in db.execute(f'SELECT id,status,state FROM cs_matches WHERE id IN ({q}) ORDER BY id'):
    s = json.loads(raw)
    norm = json.dumps(strip(s), sort_keys=True)
    out['matches'][mid] = {'status': status, 'series': s.get('series'), 'winner': s.get('winner'),
                           'maps': [mp.get('name') for mp in s.get('maps', [])], 'reason': s.get('reason'),
                           'rounds': [len(m.get('history', [])) for m in s.get('completed', [])],
                           'settlement': s.get('settlement'), 'state_sha': hashlib.sha256(norm.encode()).hexdigest()[:16]}
rep = hashlib.sha256()
for row in db.execute(f'SELECT mid,map_index,round,data FROM cs_match_replays WHERE mid IN ({q}) ORDER BY 1,2,3'):
    rep.update(repr(row[:3]).encode()); rep.update(row[3])
out['replays'] = [db.execute(f'SELECT count(*) FROM cs_match_replays WHERE mid IN ({q})').fetchone()[0], rep.hexdigest()[:16]]
def table(sql):
    return hashlib.sha256(json.dumps(db.execute(sql).fetchall()).encode()).hexdigest()[:16]
out['tables'] = {
    'cs_ratings': table('SELECT * FROM cs_ratings ORDER BY 1,2'),
    'league_wallet': table('SELECT * FROM league_wallet ORDER BY 1,2'),
    'cs_rewards': table(f'SELECT mid,uid,gid,amount FROM cs_rewards WHERE mid IN ({q}) ORDER BY 1,2'),
    'cs_settlements': table(f'SELECT mid,gid,pair,detail FROM cs_settlements WHERE mid IN ({q}) ORDER BY 1'),
    'league_ledger_new': table(f"SELECT gid,uid,delta,kind,ref FROM league_ledger WHERE ref IN ({','.join(repr(str(i)) for i in ids)}) ORDER BY 1,2,4,5,3"),
    'cs_match_locks': table('SELECT * FROM cs_match_locks ORDER BY 1,2'),
}
out['ledger_rows'] = db.execute(f"SELECT count(*) FROM league_ledger WHERE ref IN ({','.join(repr(str(i)) for i in ids)})").fetchone()[0]
out['locks_left'] = db.execute(f'SELECT count(*) FROM cs_match_locks WHERE mid IN ({q})').fetchone()[0]
out['integrity'] = db.execute('PRAGMA integrity_check').fetchone()[0]
h = load_json(f'{state}/harness.json', {})
out['starts'] = h.get('starts'); out['active'] = h.get('active')
out['late_actions'] = [a for a in h.get('actions', []) if a[4] != 'ok']
print(json.dumps(out, ensure_ascii=False, indent=1, sort_keys=True))
