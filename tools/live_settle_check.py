"""Read-only accounting check of matches finished in the last N seconds on the live DB.  Usage: live_settle_check.py DB SECONDS"""
import json, sqlite3, sys, time
db = sqlite3.connect(f'file:{sys.argv[1]}?mode=ro', uri=True, timeout=5)
for mid, raw in db.execute("SELECT id,state FROM cs_matches WHERE status='finished' AND updated>? ORDER BY id", (time.time() - float(sys.argv[2]),)):
    s = json.loads(raw)
    sets = db.execute('SELECT count(*) FROM cs_settlements WHERE mid=?', (mid,)).fetchone()[0]
    rew = db.execute('SELECT count(*),coalesce(sum(amount),0) FROM cs_rewards WHERE mid=?', (mid,)).fetchone()
    led = db.execute("SELECT count(*),coalesce(sum(delta),0) FROM league_ledger WHERE kind='match' AND ref=?", (str(mid),)).fetchone()
    locks = db.execute('SELECT count(*) FROM cs_match_locks WHERE mid=?', (mid,)).fetchone()[0]
    inbox = db.execute("SELECT count(*) FROM league_messages WHERE event='match_result' AND ref=?", (mid,)).fetchone()[0]
    reps = all(db.execute('SELECT count(*) FROM cs_match_replays WHERE mid=? AND map_index=?', (mid, i)).fetchone()[0] == len(m['history'])
               for i, m in enumerate(s.get('completed', [])) if s['engine'] == 'emsim-1.0')
    st = s.get('settlement') or {}
    ok = sets == (1 if st.get('rated') else 0) and rew == led and rew[1] == sum(st.get('rewards', [0, 0])) and locks == 0 and reps
    print(f"match {mid} {s['mode']} {s['series']} ended {time.strftime('%T', time.localtime(s['ended']))}: settlement={st} "
          f"rows={sets} rewards={rew} ledger={led} locks={locks} inbox={inbox} replays_complete={reps} -> {'OK' if ok else 'CHECK'}")
