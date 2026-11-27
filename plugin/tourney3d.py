"""Group tournament series in 3D (emsim): auto-vs-auto BO3 rounds and BO5 grand finals, stored like a normal 3D match.

Flow (see tournaments.py):
  1. When a round's pairings are known, every series is simulated OUTSIDE any database transaction - in a worker
     process (tourney_worker.py, `nice`d, a few in parallel) or inline (tests / fallback).  The finished series is
     written to the staging tables cs_tourney_series + cs_tourney_replays in one short transaction.
  2. When the round is due and all of its series are staged, tournaments.py publishes them in one short
     transaction: a finished cs_matches row (mode 'tourney') + its cs_match_replays rows per series, the bracket
     advance, prizes, and the group announcement.  Staging rows are deleted in the same transaction.

The series is driven by MatchStore's own 3D state machine (veto -> side -> prep/round/playback), both teams auto,
so tournament series use exactly what matches.py uses for 托管 teams (original AI today, the smart coach when
matches.py passes smart= to the engine).  Everything is derived from the series seed, so a series recomputed after
a restart is identical.

cs_matches rows of mode 'tourney' have uids ['', ''] (nobody can act on them, no locks, never in #比赛 / #战绩 /
Elo / daily reward counts); the entrants' QQ ids are in state['tourney']['uids'].
"""
import copy
import hashlib
import json
import logging
import os
import subprocess
import sys
import threading
import time
import zlib
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import coach, emsim_adapter
from . import matches as matches_mod
from . import match_insights

MODE = 'tourney'
REPLAY_DAYS = 14            # 0.25 s frames + raw engine events (cs_match_replays) of tournament series
DETAIL_DAYS = 30            # per-round events / start rows in the state; afterwards only scores and stats stay
STAGE_TTL = 3 * 86400       # orphaned staging rows (e.g. a cancelled tournament) are dropped after this
# Parallel series workers (separate `nice`d processes: real parallelism, the bot process keeps its GIL).  A BO3 is
# ~40-85 rounds x ~1.05 s CPU; 4 workers finish a round of 8 series in ~2-3 min (sequential: ~8-12 min).
# Up to 16 since 2026-11-19 (32-team 每日杯: 16 series per group in round 1, all groups start at 20:00; host: 32 cores).
WORKERS = max(1, min(16, int(os.environ.get('TOURNEY3D_WORKERS', 0) or max(1, (os.cpu_count() or 2) // 2))))
WORKER_TIMEOUT = 1200       # s per series; killed and retried afterwards
WORKER = Path(__file__).with_name('tourney_worker.py')
log = logging.getLogger('astrbot')


def schema(db):
    db.executescript('''
    CREATE TABLE IF NOT EXISTS cs_tourney_series(tid INTEGER NOT NULL,idx INTEGER NOT NULL,gid TEXT NOT NULL,spec TEXT NOT NULL,
      state BLOB NOT NULL,created REAL NOT NULL,PRIMARY KEY(tid,idx));
    CREATE TABLE IF NOT EXISTS cs_tourney_replays(tid INTEGER NOT NULL,idx INTEGER NOT NULL,map_index INTEGER NOT NULL,round INTEGER NOT NULL,
      data BLOB NOT NULL,PRIMARY KEY(tid,idx,map_index,round));
    CREATE TABLE IF NOT EXISTS cs_tourney_matches(mid INTEGER PRIMARY KEY,gid TEXT NOT NULL,tid INTEGER NOT NULL,idx INTEGER NOT NULL,
      ended REAL NOT NULL,detail INTEGER NOT NULL DEFAULT 2,UNIQUE(tid,idx));
    ''')


def series_seed(tourney_seed, idx):
    return hashlib.sha256(f'tourney-3d|{tourney_seed}|{idx}'.encode()).hexdigest()


def spec_key(spec):
    """Fingerprint of everything that determines the result (rosters, seed, engine) - a staged series is only
    published for the identical pairing."""
    core = {k: spec[k] for k in ('seed', 'rosters', 'engine')}
    core['overtime_sides'] = 'carry-at-start'
    core['coach_revision'] = emsim_adapter.seven_map_coach.CALIBRATED_COACH
    if spec.get('team_powers') is not None:
        core['team_powers'] = spec['team_powers']
    if any(spec.get('style_profiles', [])):
        core['style_profiles'] = spec['style_profiles']
    if spec['meta'].get('best_of', 3) != 3:
        core['best_of'] = spec['meta']['best_of']
    return hashlib.sha256(json.dumps(core, sort_keys=True, separators=(',', ':')).encode()).hexdigest()[:24]


def _machine():
    # The state machine methods used here (_veto/_side/_start_map/_prepare_round/_plan/_round) do not touch the
    # database or the store's attributes; a bare instance avoids opening a connection in worker processes.
    return matches_mod.MatchStore.__new__(matches_mod.MatchStore)


def simulate(spec):
    """Simulate until a side wins the series and collect per-round replay frames."""
    ms = _machine()
    now = float(spec['now'])
    seed = spec['seed']
    best_of = spec['meta'].get('best_of', 3)
    wins_needed = best_of // 2 + 1
    s = {'id': None, 'gid': spec['gid'], 'status': 'veto', 'mode': MODE, 'created': now, 'uids': ['', ''],
         'names': list(spec['names']), 'rosters': copy.deepcopy(spec['rosters']), 'seed': seed, 'commit': matches_mod.digest(seed),
         'engine': emsim_adapter.VERSION, 'deadline': now + 30, 'rev': 0, 'winner': None, 'series': [0, 0],
         'remaining': list(emsim_adapter.MAP_NAMES), 'veto': [], 'maps': [], 'map_index': 0, 'completed': [],
         'coach_version': coach.VERSION, 'manual_override': [False, False], 'coach_notes': [None, None],
         'auto': [True, True], 'commands': [dict(matches_mod.DEFAULT), dict(matches_mod.DEFAULT)], 'ready': [False, False],
         'focus_used': [False, False], 'pause_used': [], 'settlement': None, 'tourney': copy.deepcopy(spec['meta'])}
    emsim_adapter.lock_calibration(s, spec.get('team_powers'))
    if any(spec.get('style_profiles', [])):
        s['style_profiles'] = copy.deepcopy(spec['style_profiles'])
    # Both teams ban once. In a final they then pick twice each, leaving the decider.
    while s['status'] == 'veto':
        ms._veto(s, emsim_adapter.rng_for(seed, 'veto', len(s['veto'])).choice(s['remaining']), now)
    while s['status'] == 'side':
        ms._side(s, 'CT', now)
    replays = []
    for _ in range(67 * best_of):
        ms._round(s, now)                       # no db: frames stay on the result and are collected here
        m = s['current']
        last = m['history'][-1]
        detail = {k: last.pop(k) for k in matches_mod.REPLAY_KEYS if k in last}
        if detail:
            replays.append((s['map_index'], last['number'], zlib.compress(json.dumps(detail, separators=(',', ':')).encode(), 6)))
        if m['winner'] is not None:
            s['series'][m['winner']] += 1
            s['completed'].append(m)
            s.pop('current')
            if max(s['series']) == wins_needed:
                break
            s['map_index'] += 1
            ms._start_map(s, now)
        else:
            ms._prepare_round(s, now)
    else:
        raise RuntimeError('series did not finish')
    s.update(winner=s['series'].index(wins_needed), status='finished', ended=now, deadline=None, rev=1,
             settlement={'rated': False, 'rewards': [0, 0], 'elo_delta': [0, 0]})
    return s, replays


# ---------------------------------------------------------------- results


def _rating(st, rounds):
    """HLTV 1.0-style rating from the engine stats (the multi-kill term is replaced by ADR / 76)."""
    rounds = max(rounds, 1)
    kpr = st['kills'] / rounds
    spr = (rounds - st['deaths']) / rounds
    adr = st['damage'] / rounds
    return round((kpr / 0.679 + 0.7 * spr / 0.317 + adr / 76) / 2.7, 2)


def players(s):
    """Series totals per player: [{team, id, name, kills, deaths, assists, damage, rounds, adr, rating}]."""
    rows = {}
    for m in s['completed']:
        for t, squad in enumerate(m['teams']):
            for p in squad:
                r = rows.setdefault((t, p['id']), dict(team=t, id=p['id'], name=p['name'], role=p['role'],
                                                       kills=0, deaths=0, assists=0, damage=0, first=0, rounds=0))
                for k in ('kills', 'deaths', 'assists', 'damage', 'first'):
                    r[k] += int(p['stats'].get(k, 0))
                r['rounds'] += m['round']
    out = list(rows.values())
    for r in out:
        r['adr'] = round(r['damage'] / max(r['rounds'], 1), 1)
        r['rating'] = _rating(r, r['rounds'])
    return sorted(out, key=lambda r: (-r['rating'], -r['kills']))


def series_mvp(s, team=None):
    """(name, rating, team) of the match page's series MVP (2026-11-18, web/match.js renderStats): per map
    match_insights.map_insights (maps without round detail skipped), players merged by team + name, the highest
    round-weighted average Rating among `team` (user: winning team only; None = both), the first one on ties.
    None when no map has round detail."""
    acc = {}
    for m in s['completed']:
        ins = match_insights.map_insights(m)
        if not ins:
            continue
        for p in ins['players']:
            a = acc.setdefault((p['team'], p['name']), [p['name'], p['team'], 0.0, 0])
            a[2] += p['rating'] * ins['rounds']
            a[3] += ins['rounds']
    best = None
    for a in acc.values():
        if a[3] and (team is None or a[1] == team) and (best is None or a[2] / a[3] > best[2] / best[3]):
            best = a
    return None if best is None else (best[0], round(best[2] / best[3], 2), best[1])


def result(s):
    """Compact series result for the tournament state (same keys as the former quick-mode entries).  MVP: the match
    page's series MVP of the winning side; without round detail the best rating of the winning side as before."""
    ps = players(s)
    win = s['winner']
    sm = series_mvp(s, win)
    if sm is not None:
        mvp_name, mvp_rating = sm[0], sm[1]
    else:
        mvp = next((p for p in ps if p['team'] == win), None)
        mvp_name, mvp_rating = (mvp['name'], mvp['rating']) if mvp else ('', None)
    return {'winner_side': win, 'score': list(s['series']),
            'maps': [{'name': m['name'], 'score': list(m['score'])} for m in s['completed']],
            'mvp': mvp_name, 'mvp_rating': mvp_rating,
            'rounds': sum(m['round'] for m in s['completed'])}


# ---------------------------------------------------------------- storage


def stage(db, spec, s, replays, now=None):
    """Write a computed series to the staging tables (caller holds a short transaction)."""
    key = (spec['tid'], spec['idx'])
    db.execute('DELETE FROM cs_tourney_replays WHERE tid=? AND idx=?', key)
    db.execute('INSERT OR REPLACE INTO cs_tourney_series VALUES(?,?,?,?,?,?)',
               (*key, spec['gid'], json.dumps({'key': spec_key(spec), 'a': spec['a'], 'b': spec['b']}),
                zlib.compress(json.dumps(s, separators=(',', ':'), ensure_ascii=False).encode(), 6), spec['now'] if now is None else now))
    db.executemany('INSERT OR REPLACE INTO cs_tourney_replays VALUES(?,?,?,?,?)', [(*key, mi, rn, data) for mi, rn, data in replays])


def run(connect, spec):
    """Simulate (no transaction held) and stage the result in one short transaction.  `connect` is a context
    manager factory (LeagueStore.connect or sqlite3 in the worker)."""
    s, replays = simulate(spec)
    with connect() as db:
        db.execute('BEGIN IMMEDIATE')
        stage(db, spec, s, replays)
    return s


def staged(db, tid):
    """{idx: spec fingerprint} of the staged series of a tournament."""
    return {idx: json.loads(raw)['key'] for idx, raw in db.execute('SELECT idx,spec FROM cs_tourney_series WHERE tid=?', (tid,))}


def publish(db, ms, spec, now):
    """Move one staged series into cs_matches / cs_match_replays (inside the caller's publication transaction).
    Returns (mid, state).  Idempotent: an already published (tid, idx) returns the existing match."""
    row = db.execute('SELECT mid FROM cs_tourney_matches WHERE tid=? AND idx=?', (spec['tid'], spec['idx'])).fetchone()
    if row:
        return row[0], json.loads(db.execute('SELECT state FROM cs_matches WHERE id=?', (row[0],)).fetchone()[0])
    raw = db.execute('SELECT spec,state FROM cs_tourney_series WHERE tid=? AND idx=?', (spec['tid'], spec['idx'])).fetchone()
    if not raw or json.loads(raw[0])['key'] != spec_key(spec):
        raise LookupError('series not staged')
    s = json.loads(zlib.decompress(raw[1]))
    s['created'] = s['ended'] = now
    mid = db.execute('INSERT INTO cs_matches(gid,status,created,updated,state) VALUES(?,?,?,?,?)', (spec['gid'], 'finished', now, now, '{}')).lastrowid
    s['id'] = mid
    matches_mod.player_training.credit(ms.league, db, s, range(len(s['completed'])), now)
    ms._save(db, s)
    db.execute('INSERT INTO cs_match_replays SELECT ?,map_index,round,data FROM cs_tourney_replays WHERE tid=? AND idx=?', (mid, spec['tid'], spec['idx']))
    db.execute('INSERT INTO cs_tourney_matches VALUES(?,?,?,?,?,2)', (mid, spec['gid'], spec['tid'], spec['idx'], now))
    db.execute('DELETE FROM cs_tourney_replays WHERE tid=? AND idx=?', (spec['tid'], spec['idx']))
    db.execute('DELETE FROM cs_tourney_series WHERE tid=? AND idx=?', (spec['tid'], spec['idx']))
    return mid, s


def _strip(s):
    """Keep scores, per-map stats and the round list (number/side/winner/reason/score) of an old series."""
    for m in s.get('completed', []):
        m['history'] = [{k: r.get(k) for k in ('number', 'ct', 'winner', 'reason', 'score', 'duration', 'tactic')} for r in m['history']]
        m.pop('sim', None)
    s['detail_pruned'] = True
    return s


def prune(db, ms, now):
    """Retention (call in a short transaction): replays after REPLAY_DAYS, round detail after DETAIL_DAYS, stale staging.
    Returns the number of series touched."""
    n = 0
    for (mid,) in db.execute('SELECT mid FROM cs_tourney_matches WHERE detail=2 AND ended<? LIMIT 200', (now - REPLAY_DAYS * 86400,)).fetchall():
        db.execute('DELETE FROM cs_match_replays WHERE mid=?', (mid,))
        db.execute('UPDATE cs_tourney_matches SET detail=1 WHERE mid=?', (mid,))
        row = db.execute('SELECT state FROM cs_matches WHERE id=?', (mid,)).fetchone()
        if row:
            s = json.loads(row[0])
            s['replay_pruned'] = True
            ms._save(db, s)
        n += 1
    for (mid,) in db.execute('SELECT mid FROM cs_tourney_matches WHERE detail=1 AND ended<? LIMIT 200', (now - DETAIL_DAYS * 86400,)).fetchall():
        row = db.execute('SELECT state FROM cs_matches WHERE id=?', (mid,)).fetchone()
        if row:
            ms._save(db, _strip(json.loads(row[0])))
        db.execute('UPDATE cs_tourney_matches SET detail=0 WHERE mid=?', (mid,))
        n += 1
    old = db.execute('SELECT tid,idx FROM cs_tourney_series WHERE created<?', (now - STAGE_TTL,)).fetchall()
    for tid, idx in old:
        db.execute('DELETE FROM cs_tourney_replays WHERE tid=? AND idx=?', (tid, idx))
        db.execute('DELETE FROM cs_tourney_series WHERE tid=? AND idx=?', (tid, idx))
    return n + len(old)


# ---------------------------------------------------------------- background computation


class Runner:
    """Computes series in the background: up to WORKERS worker processes (tourney_worker.py) at a time, each
    writing its staged series itself.  A series that fails twice in a worker is computed in-process (thread) as a
    fallback.  submit() never blocks; the scheduler simply resubmits whatever is still missing on its next tick."""

    def __init__(self, connect, db_path, workers=None, processes=True):
        self.connect = connect
        self.db_path = str(db_path)
        self.processes = processes
        self.pool = ThreadPoolExecutor(max_workers=workers or WORKERS, thread_name_prefix='tourney3d')
        self.jobs = {}
        self.fails = {}
        self.procs = set()
        self.lock = threading.Lock()
        self.closed = False

    def busy(self):
        with self.lock:
            return [k for k, f in self.jobs.items() if not f.done()]

    def submit(self, key, spec):
        with self.lock:
            f = self.jobs.get(key)
            if self.closed or f is not None and not f.done():
                return False
            self.jobs[key] = self.pool.submit(self._job, key, spec)
            return True

    def _job(self, key, spec):
        started = time.monotonic()
        try:
            if self.processes and self.fails.get(key, 0) < 2:
                self._process(spec)
            else:
                run(self.connect, spec)
            self.fails.pop(key, None)
            log.info('赛事 3D 系列赛 %s 计算完成，用时 %.0f 秒', key, time.monotonic() - started)
        except Exception:
            self.fails[key] = self.fails.get(key, 0) + 1
            if not self.closed:
                log.exception('赛事 3D 系列赛 %s 计算失败（第 %s 次），稍后重试', key, self.fails[key])

    def _process(self, spec):
        payload = json.dumps({'spec': spec, 'path': [p for p in sys.path if isinstance(p, str) and p]}, ensure_ascii=False).encode()
        env = dict(os.environ, PYTHONDONTWRITEBYTECODE='1')
        proc = subprocess.Popen([sys.executable, '-I', '-B', str(WORKER), self.db_path], stdin=subprocess.PIPE,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env)
        with self.lock:
            self.procs.add(proc)
        try:
            out, err = proc.communicate(payload, timeout=WORKER_TIMEOUT)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.communicate()
            raise
        finally:
            with self.lock:
                self.procs.discard(proc)
        if proc.returncode or self.closed:
            raise RuntimeError(f'worker exit {proc.returncode}: ' + err.decode('utf8', 'replace')[-1500:])

    def stop(self):
        with self.lock:
            self.closed = True
            procs = list(self.procs)
        self.pool.shutdown(wait=False, cancel_futures=True)
        for p in procs:
            try:
                p.kill()
            except OSError:
                pass
