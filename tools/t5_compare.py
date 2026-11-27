"""Normalised outcome of a tournament run (time fields dropped; with --exact the timeline is compared too).
Usage: t5_compare.py STATE [--exact] > result.json"""
import hashlib, json, re, sqlite3, sys
state = sys.argv[1]; exact = '--exact' in sys.argv
sc = json.load(open(f'{state}/t5.json')); tid = sc['tid']
db = sqlite3.connect(f'file:{state}/dream_team.db?mode=ro', uri=True)
TIME = set() if exact else {'at', 'now', 'next_at', 'created', 'ended', 'updated', 'settled', 'joined'}
def strip(v):
    if isinstance(v, dict): return {k: strip(x) for k, x in v.items() if k not in TIME}
    if isinstance(v, list): return [strip(x) for x in v]
    return v
def h(x): return hashlib.sha256(json.dumps(x, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:16]
def vrs_results(raw):
    v = json.loads(raw)
    if not exact:
        v.pop('end', None)
        v['matches'] = [m[1:] for m in v.get('matches', [])]     # [time, a, b, winner] -> without the time
    return v
status, raw = db.execute('SELECT status,state FROM cs_tourneys WHERE id=?', (tid,)).fetchone()
st = json.loads(raw)
mids = [m for m, in db.execute('SELECT mid FROM cs_tourney_matches WHERE tid=? ORDER BY idx', (tid,))]
series = [strip(json.loads(r)) for r, in db.execute(f"SELECT state FROM cs_matches WHERE id IN ({','.join(map(str, mids)) or 'NULL'}) ORDER BY id")]
rep = hashlib.sha256()
for row in db.execute(f"SELECT mid,map_index,round,data FROM cs_match_replays WHERE mid IN ({','.join(map(str, mids)) or 'NULL'}) ORDER BY 1,2,3"):
    rep.update(repr(row[:3]).encode()); rep.update(row[3])
bets = db.execute('SELECT id,uid,market,pick,stake,status,payout FROM cs_bets WHERE tid=? ORDER BY id', (tid,)).fetchall()
bet_ids = [str(b[0]) for b in bets]
ledger = db.execute(f"""SELECT gid,uid,delta,kind,ref FROM league_ledger WHERE ref IN ({','.join("'" + i + "'" for i in bet_ids) or 'NULL'})
                        OR kind NOT IN ('bet','bet_win','bet_refund','match') AND created>=? ORDER BY gid,uid,kind,ref,delta""", (sc['start'],)).fetchall()
out = {'status': status, 'rounds': len(st.get('rounds', [])), 'place': st.get('place'),
       'state': h(strip(st)), 'series': [len(mids), h(series)], 'replays': rep.hexdigest()[:16],
       'results': db.execute('SELECT uid,place,best,prize,points FROM cs_tourney_results WHERE tid=? ORDER BY uid', (tid,)).fetchall(),
       'bets': {'count': len(bets), 'open': sum(b[5] == 'open' for b in bets), 'hash': h(bets),
                'staked': sum(b[4] for b in bets), 'paid': sum(b[6] or 0 for b in bets)},
       'ledger': [len(ledger), h(ledger)],
       'wallet': h(db.execute('SELECT gid,uid,balance FROM league_wallet ORDER BY 1,2').fetchall()),
       'vrs': h([(tid_, gid_, *(() if not exact else (ended,)), vrs_results(res)) for tid_, gid_, ended, res in
                 db.execute("SELECT tid,gid,ended,results FROM cs_vrs_events ORDER BY 1,2")]) if db.execute("SELECT 1 FROM sqlite_master WHERE name='cs_vrs_events'").fetchone() else None,
       'payroll_qual': h(db.execute('SELECT * FROM league_payroll_qual ORDER BY 1,2,3').fetchall()),
       'integrity': db.execute('PRAGMA integrity_check').fetchone()[0]}
# announcements: python run -> py-notes.jsonl, rust run -> league_core_outbox
notes = []
try:
    notes = [json.loads(l) for l in open(f'{state}/py-notes.jsonl')]
except OSError:
    pass
if db.execute("SELECT 1 FROM sqlite_master WHERE name='league_core_outbox'").fetchone():
    notes += [{'gid': g, 'text': t, 'short': s, 'card': c is not None} for g, t, s, c in
              db.execute('SELECT gid,text,short,card FROM league_core_outbox ORDER BY id')]
norm = (lambda s: s) if exact else (lambda s: re.sub(r'\d{1,2}:\d{2}', 'HH:MM', s) if s else s)
out['notes'] = {'count': len(notes), 'hash': h([{**n, 'text': norm(n['text']), 'short': norm(n['short'])} for n in notes])}
print(json.dumps(out, ensure_ascii=False, indent=1, default=str))
