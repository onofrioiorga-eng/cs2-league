"""league-core engine worker.

Runs the plugin's own match code (MatchStore._advance, _commit_round, _simulate_live_round,
player_training.credit, settlement) for league-core.  The worker never opens the league database:
every SQL statement is sent to league-core, which executes it inside the transaction it owns, so the
service keeps a single writer and the Python code keeps its exact behaviour (amounts, Elo, training).

Protocol: one JSON object per line.  league-core -> worker: {"op": ..., ...}.  worker -> league-core:
{"sql": s, "params": [...]} / {"script": s} (answered with {"rows","rowcount","lastrowid"} or {"error","kind"}),
then {"ok": result} or {"err": message, "type": exception class}.
Usage: league_worker.py PLUGIN_ROOT STATE_DIR ENGINE
"""
import base64, json, os, sqlite3, sys, time, traceback
os.environ['LEAGUE_CORE_IN_WORKER'] = '1'   # plugin code checks it (league_proxy: never forward to league-core from here)
from pathlib import Path

PROTO = os.fdopen(os.dup(1), 'w', buffering=1, encoding='utf-8')
os.dup2(2, 1)                      # stray prints of the plugin go to stderr, never into the protocol
sys.stdout = sys.stderr
ROOT, STATE, ENGINE = sys.argv[1], Path(sys.argv[2]), sys.argv[3]
sys.path.insert(0, ROOT)
from astrbot_plugin_daily_player import matches as M, league as L, economy as eco          # noqa: E402
from astrbot_plugin_daily_player import player_training, card_overrides                     # noqa: E402
PLUGIN = Path(ROOT) / 'astrbot_plugin_daily_player'
from astrbot_plugin_daily_player import seven_map_coach                                     # noqa: E402


# ---------------------------------------------------------------- long-lived round runner (stage 4)
# The 3D rounds of the live engine are played by the plugin's seven_map runner binaries, one process per
# call (seven_map_coach._run).  With LEAGUE_CORE_RUNNER set, calls that the rebuilt runner answers byte for
# byte the same (LEAGUE_CORE_RUNNER_EQUIV: binary sha256 -> operations) go to one --serve process instead;
# everything else (other binaries, other operations, unknown hashes) runs the shipped binary as before.
import hashlib, select, subprocess as _subprocess, types                                   # noqa: E402
RUNNER = os.environ.get('LEAGUE_CORE_RUNNER')
EQUIV = json.loads(Path(os.environ['LEAGUE_CORE_RUNNER_EQUIV']).read_text())['binaries'] if os.environ.get('LEAGUE_CORE_RUNNER_EQUIV') else {}
_SHA = {}
RUNNER_STATS = {'served': 0, 'spawned': 0, 'restarts': 0}


def _sha(path):
    key = str(path)
    st = os.stat(key)
    if _SHA.get(key, (None,))[0] != (st.st_mtime_ns, st.st_size):
        _SHA[key] = ((st.st_mtime_ns, st.st_size), hashlib.sha256(Path(key).read_bytes()).hexdigest())
    return _SHA[key][1]


class Served:
    proc = None

    def call(self, payload, env, timeout):
        """The runner is a pure function of the request: when it dies during a call, ask a fresh one once more
        (the shipped one-process-per-call path has no retry, and the plugin then falls back to the original AI)."""
        try:
            return self._call(payload, env, timeout)
        except _subprocess.TimeoutExpired:
            RUNNER_STATS['retries'] = RUNNER_STATS.get('retries', 0) + 1
            return self._call(payload, env, timeout)

    def _call(self, payload, env, timeout):
        if self.proc is None or self.proc.poll() is not None:
            if self.proc is not None:
                RUNNER_STATS['restarts'] += 1
            self.proc = _subprocess.Popen([RUNNER, '--serve'], stdin=_subprocess.PIPE, stdout=_subprocess.PIPE, env=env)
        try:
            self.proc.stdin.write(payload.replace(b'\n', b'') + b'\n'); self.proc.stdin.flush()
            ready, _, _ = select.select([self.proc.stdout], [], [], timeout or 30)
            line = self.proc.stdout.readline() if ready else b''
        except OSError:
            line = b''
        if not line:
            self.proc.kill(); self.proc.wait()
            raise _subprocess.TimeoutExpired([RUNNER], timeout or 30)
        return line.rstrip(b'\n')


SERVED = Served()
_real_run = _subprocess.run


def _run(args, input=None, capture_output=False, env=None, timeout=None, **kw):
    op = json.loads(input).get('operation') if RUNNER else None
    entry = EQUIV.get(_sha(args[0])) if RUNNER else None
    if entry and op in entry['ops']:
        out = SERVED.call(input, env, timeout)
        RUNNER_STATS['served'] += 1
        if out.startswith(b'{"error":'):
            return _subprocess.CompletedProcess(args, 1, b'', json.loads(out)['error'].encode())
        return _subprocess.CompletedProcess(args, 0, out, b'')
    RUNNER_STATS['spawned'] += 1
    return _real_run(args, input=input, capture_output=capture_output, env=env, timeout=timeout, **kw)


seven_map_coach.subprocess = types.SimpleNamespace(run=_run)


def send(obj):
    PROTO.write(json.dumps(obj, ensure_ascii=False, separators=(',', ':')) + '\n')


def recv():
    line = sys.stdin.readline()
    if not line:
        sys.exit(0)
    return json.loads(line)


def enc(v):
    return {'$b': base64.b64encode(v).decode()} if isinstance(v, (bytes, bytearray, memoryview)) else v


def dec(v):
    return base64.b64decode(v['$b']) if isinstance(v, dict) and '$b' in v else v


ERRORS = {'constraint': sqlite3.IntegrityError, 'busy': sqlite3.OperationalError}


class Cursor:
    def __init__(self, rows, rowcount, lastrowid, cols=None):
        self._rows, self.rowcount, self.lastrowid = rows, rowcount, lastrowid
        self._i = 0
        # sqlite3: 7-tuples with the column name first; None for statements without result columns
        self.description = tuple((c, None, None, None, None, None, None) for c in cols) if cols else None
    def fetchone(self):
        if self._i >= len(self._rows):
            return None
        self._i += 1
        return self._rows[self._i - 1]
    def fetchall(self):
        out, self._i = self._rows[self._i:], len(self._rows)
        return out
    def fetchmany(self, n=1):
        out = self._rows[self._i:self._i + n]; self._i += len(out); return out
    def __iter__(self):
        while True:
            row = self.fetchone()
            if row is None:
                return
            yield row
    def close(self):
        pass


import threading                                                                            # noqa: E402
RPC_LOCK = threading.Lock()
DET = None                          # lr_det (tests only, LR_DET=1): fixed clock / seeds, see op_qq_command


class _Row(tuple):
    """sqlite3.Row look-alike: index by position or (case-insensitive) column name, keys(), dict(row)."""
    def __new__(cls, values, cols):
        r = super().__new__(cls, values)
        r._cols = cols
        return r
    def keys(self):
        return list(self._cols)
    def __getitem__(self, k):
        if isinstance(k, str):
            low = k.lower()
            for i, c in enumerate(self._cols):
                if c.lower() == low:
                    return tuple.__getitem__(self, i)
            raise IndexError('No item with that key')
        return tuple.__getitem__(self, k)


class RpcDb:
    """sqlite3.Connection look-alike whose statements run in league-core's transaction."""
    in_transaction = True
    row_factory = None
    def execute(self, sql, params=()):
        with RPC_LOCK:
            return self._execute(sql, params)

    def _execute(self, sql, params=()):
        if isinstance(params, dict):
            raise TypeError('named parameters are not supported by the league-core bridge')
        if DET:
            DET.on_sql(sql)
        send({'sql': sql, 'params': [enc(p) for p in params]})
        r = recv()
        if 'error' in r:
            raise ERRORS.get(r.get('kind'), sqlite3.OperationalError)(r['error'])
        rows = [tuple(dec(x) for x in row) for row in r['rows']]
        if self.row_factory is sqlite3.Row and r.get('cols'):
            rows = [_Row(row, r['cols']) for row in rows]
        elif self.row_factory is not None and self.row_factory is not sqlite3.Row:
            raise NotImplementedError('row_factory other than sqlite3.Row is not supported by the league-core bridge')
        return Cursor(rows, r['rowcount'], r['lastrowid'], r.get('cols'))
    def executemany(self, sql, seq):
        n = 0
        for p in seq:
            n += max(0, self.execute(sql, p).rowcount)
        return Cursor([], n, None)
    def executescript(self, script):
        send({'script': script})
        r = recv()
        if 'error' in r:
            raise sqlite3.OperationalError(r['error'])
        return Cursor([], -1, None)
    def commit(self): pass
    def rollback(self): pass
    def close(self): pass
    def __enter__(self): return self
    def __exit__(self, *exc): return False


DB = RpcDb()


_DML = ('INSERT', 'UPDATE', 'DELETE', 'REPLACE')


class SessionDb(RpcDb):
    """One `with store.connect() as db:` block in session mode (tournaments): league-core runs no outer
    transaction, the plugin's own BEGIN / COMMIT run as written, and sqlite3's legacy implicit transactions are
    reproduced (BEGIN before the first DML statement, COMMIT at the end of the block, ROLLBACK on an exception)."""
    def __init__(self):
        self.in_transaction = False

    def execute(self, sql, params=()):
        head = sql.lstrip()[:8].upper()
        if head.startswith('BEGIN'):
            cur = super().execute(sql, params); self.in_transaction = True; return cur
        if head.startswith(('COMMIT', 'END', 'ROLLBACK')):
            cur = super().execute(sql, params); self.in_transaction = False; return cur
        if head.startswith(_DML) and not self.in_transaction:
            super().execute('BEGIN'); self.in_transaction = True
        return super().execute(sql, params)

    def executescript(self, script):
        self.commit()                       # sqlite3.executescript commits a pending transaction first
        return super().executescript(script)

    def commit(self):
        if self.in_transaction:
            super().execute('COMMIT'); self.in_transaction = False

    def rollback(self):
        if self.in_transaction:
            super().execute('ROLLBACK'); self.in_transaction = False

    def __exit__(self, exc_type, *exc):
        if exc_type is None:
            self.commit()
        else:
            self.rollback()
        return False


class CommandDb(SessionDb):
    """One `with store.connect() as db:` block of a QQ command in "outer" mode: league-core holds BEGIN IMMEDIATE
    around the whole command, and each block reproduces sqlite3's legacy transactions with a savepoint, so the
    plugin code sees the same in_transaction / BEGIN / COMMIT / ROLLBACK behaviour and the same partial results
    (an earlier block's writes stay when a later block raises) as with its own connection:
      BEGIN... -> SAVEPOINT lr_qq            COMMIT / END / db.commit() / end of block -> RELEASE lr_qq
      first INSERT/UPDATE/DELETE/REPLACE outside a transaction -> SAVEPOINT lr_qq   (sqlite3's implicit BEGIN)
      ROLLBACK / db.rollback() / exception at the end of the block -> ROLLBACK TO lr_qq; RELEASE lr_qq
    Statements outside a (virtual) transaction run directly in league-core's transaction, as autocommit
    statements would.  Whatever the command leaves is committed or rolled back as one by league-core."""
    def _raw(self, sql):
        return RpcDb.execute(self, sql)

    def execute(self, sql, params=()):
        head = sql.lstrip()[:9].upper()
        if head.startswith('BEGIN'):
            if self.in_transaction:
                raise sqlite3.OperationalError('cannot start a transaction within a transaction')
            self._raw('SAVEPOINT lr_qq'); self.in_transaction = True
            return Cursor([], -1, None)
        if head.startswith(('COMMIT', 'END')):
            if not self.in_transaction:
                raise sqlite3.OperationalError('cannot commit - no transaction is active')
            self.commit(); return Cursor([], -1, None)
        if head.startswith('ROLLBACK') and not head.startswith('ROLLBACK T'):
            if not self.in_transaction:
                raise sqlite3.OperationalError('cannot rollback - no transaction is active')
            self.rollback(); return Cursor([], -1, None)
        if head.startswith(_DML) and not self.in_transaction:
            self._raw('SAVEPOINT lr_qq'); self.in_transaction = True
        return RpcDb.execute(self, sql, params)

    def commit(self):
        if self.in_transaction:
            self._raw('RELEASE lr_qq'); self.in_transaction = False

    def rollback(self):
        if self.in_transaction:
            self._raw('ROLLBACK TO lr_qq'); self._raw('RELEASE lr_qq'); self.in_transaction = False


MODE = {'session': False, 'cmd': None}


class _Connect:
    """store.connect(): the transaction league-core holds (match ops), a fresh session block (tournaments, 6190,
    QQ commands with tx=session) or a savepoint-emulated block inside league-core's transaction (QQ commands)."""
    def __enter__(self):
        if MODE['cmd'] == 'outer':
            self.db = CommandDb()
        elif MODE['session'] or MODE['cmd'] == 'session':
            self.db = SessionDb()
        else:
            self.db = DB
        return self.db
    def __exit__(self, *exc):
        if self.db is DB:
            DB.row_factory = None          # the shared non-session connection: a block's row_factory ends with it
            return False
        return self.db.__exit__(*exc)


def direct_connect():
    """Real connection for the tournament Runner's in-process fallback thread (the series worker processes
    connect themselves, exactly as in the plugin)."""
    from contextlib import contextmanager
    @contextmanager
    def connect():
        db = sqlite3.connect(STATE / 'dream_team.db', timeout=30)
        try:
            with db:
                yield db
        finally:
            db.close()
    return connect


def _pristine_cards():
    """Module state of card_overrides / mod_ratings as before any card_overrides.init: the startup grading of a
    (re)built store must use the mod data WITHOUT approved attribute overrides (as AstrBot's start-up does);
    otherwise the base grades and the per-position cuts include the overridden cards and other cards' tiers move."""
    from astrbot_plugin_daily_player import mod_ratings
    for d in (card_overrides._ATTRS, card_overrides._TIERS, card_overrides._POS, card_overrides._COACH):
        d.clear()
    mod_ratings.load.cache_clear()
    mod_ratings.table.cache_clear()


def build_store():
    """The LeagueStore state the AstrBot process has after start-up, without its write migrations:
    grades, admin card overrides (card_overrides.init), frozen training limits (player_training.season_start)."""
    _pristine_cards()
    players = json.loads((PLUGIN / 'players.json').read_text(encoding='utf-8'))
    store = L.LeagueStore.__new__(L.LeagueStore)
    store.state, store.path, store.players = STATE, STATE / 'dream_team.db', players
    store.by_id = {p['id']: p for p in players}
    store.drawable = list(players)[:eco.DRAW_POOL] + [p for p in players if p.get('pool') == 'legend']
    grades = eco.build_grades(players)
    store.tiers, store.positions, store.fit, store.cuts = grades['tier'], grades['position'], grades['fit'], grades['cuts']
    store.training_limits = player_training.limits(store)
    store.training_plans = {}
    store.connect = _Connect
    card_overrides.migrate = lambda db: None          # tables exist in production; never write here
    card_overrides._S['on_change'] = []
    card_overrides.init(store, players)
    rows = DB.execute('SELECT tier,role,stars FROM player_training_limits').fetchall()
    if rows:
        store.training_limits = {(tier, role): cap for tier, role, cap in rows}
    store.training_plans.clear()
    return store


RADAR = json.loads((PLUGIN / 'radar-data.json').read_text(encoding='utf-8'))
STORE = MS = None
FINGERPRINT = None


def ensure_store():
    """(Re)build the store when the admin overrides or training limits changed since the last build."""
    global STORE, MS, FINGERPRINT
    fp = (DB.execute('SELECT count(*), max(updated) FROM card_overrides').fetchone(),
          DB.execute('SELECT count(*) FROM player_training_limits').fetchone())
    if fp != FINGERPRINT or MS is None:
        STORE = build_store()
        MS = M.MatchStore.__new__(M.MatchStore)
        MS.league, MS.radar, MS.duel_data = STORE, RADAR, M.duels.load()
        MS.round_workers, MS._round_pool, MS._pool_retry_at, MS._closed = 1, None, 0, False
        FINGERPRINT = fp


from astrbot_plugin_daily_player import tournaments as TN, betting as BT, tourney3d as T3           # noqa: E402
TS = None
OUTBOX_SCHEMA = """CREATE TABLE IF NOT EXISTS league_core_outbox(id INTEGER PRIMARY KEY AUTOINCREMENT, gid TEXT NOT NULL,
  text TEXT NOT NULL, short TEXT, card TEXT, source TEXT NOT NULL, created REAL NOT NULL, sent REAL, delivered INTEGER)"""


def tourneys():
    """TourneyStore as main.py wires it (store.tourneys, BetStore attached), without its start-up writes."""
    global TS
    ensure_store()
    if TS is None:
        TS = TN.TourneyStore.__new__(TN.TourneyStore)
        TS._vrs_cache, TS.sync, TS._pruned_at = {}, False, 0
        TS.runner = T3.Runner(direct_connect(), STATE / 'dream_team.db')
        TS.betting = BT.BetStore.__new__(BT.BetStore)
    TS.league, TS.matches = STORE, MS
    TS.betting.league, TS.betting.tourneys = STORE, TS
    STORE.tourneys = TS
    return TS


def op_tourney_tick(req):
    """TourneyStore.tick (main.run_tourneys) in session mode; its announcements go to league_core_outbox in one
    transaction, for the plugin to send to the QQ groups."""
    MODE['session'] = True
    try:
        ts = tourneys()
        ts.sync = bool(req.get('sync'))
        notes = ts.tick(req['now'])
        with _Connect() as db:
            db.execute('BEGIN IMMEDIATE')
            db.execute(OUTBOX_SCHEMA)
            for gid, note in notes:
                card = getattr(note, 'card', None)
                db.execute('INSERT INTO league_core_outbox(gid,text,short,card,source,created) VALUES(?,?,?,?,?,?)',
                           (str(gid), str(note), getattr(note, 'short', None) or None,
                            json.dumps(card, ensure_ascii=False) if card else None, 'tourney', req['now']))
        return {'notes': len(notes), 'busy': len(ts.runner.busy())}
    finally:
        MODE['session'] = False


def op_tourney_idle(req):
    """Background series still computing (tests wait for them)."""
    return len(TS.runner.busy()) if TS else 0


def op_hello(req):
    return {'engine': ENGINE, 'emsim': M.emsim_adapter.VERSION, 'pid': os.getpid(), 'runner': RUNNER, 'runner_stats': RUNNER_STATS}


def op_advance(req):
    """One due match, as in MatchStore._tick: load, _advance, _save.  league-core holds BEGIN IMMEDIATE."""
    ensure_store()
    s = MS._load(DB, req['gid'], req['mid'])
    if MS._advance(DB, s, req['now']):
        MS._save(DB, s)
        return True
    return False


SIM_OVERRIDES = None


def apply_overrides(rows):
    """Simulation workers have no database: league-core sends the card_overrides rows with each round.
    Load them as AstrBot's main process has them (attribute overrides change the position fit at a map's
    first round, emsim_adapter._seed_sim), so every round is computed as on the main process path."""
    global SIM_OVERRIDES
    key = json.dumps(rows, sort_keys=True)
    if key == SIM_OVERRIDES:
        return
    mem = sqlite3.connect(':memory:')
    mem.execute('CREATE TABLE card_overrides(pid TEXT PRIMARY KEY,tier TEXT,attrs TEXT,pos TEXT,updated REAL)')
    mem.executemany('INSERT INTO card_overrides VALUES(?,?,?,?,?)', [tuple(r) for r in rows])
    players = json.loads((PLUGIN / 'players.json').read_text(encoding='utf-8'))
    store = L.LeagueStore.__new__(L.LeagueStore)
    store.state, store.players, store.by_id = STATE, players, {p['id']: p for p in players}
    g = eco.build_grades(players)
    store.tiers, store.positions, store.fit, store.cuts = g['tier'], g['position'], g['fit'], g['cuts']
    class C:
        def __enter__(self): return mem
        def __exit__(self, *exc): return False
    store.connect = C
    card_overrides.migrate = lambda db: None
    card_overrides._S['on_change'] = []
    card_overrides.init(store, players)
    SIM_OVERRIDES = key


def op_sim(req):
    """A ready 3D round: the arguments MatchStore._tick builds, then _simulate_live_round."""
    if req.get('overrides') is not None:
        apply_overrides(req['overrides'])
    s = json.loads(req['state'])
    args = (dict(s['current'], history=[]), M._round_commands(s), s['seed'], s['map_index'], M.smart_teams(s))
    current, replay = M._simulate_live_round(*args)
    return {'current': json.dumps(current, separators=(',', ':'), ensure_ascii=False),
            'replay': base64.b64encode(replay).decode() if replay is not None else None}


def op_commit(req):
    """MatchStore._commit_round for a simulated round; conditional on the state it was computed from."""
    ensure_store()
    source = req['source']
    replay = base64.b64decode(req['replay']) if req['replay'] is not None else None
    MS._commit_round((json.loads(source), source, None), (json.loads(req['current']), replay), req['now'])
    return True


def op_resume(req):
    """Start of league-core after a stop: shift pending deadlines by the downtime (as maintenance.py)."""
    ensure_store()
    last, gap, shifted = req['last'], req['gap'], 0
    for gid, mid in DB.execute("SELECT gid,id FROM cs_matches WHERE status NOT IN ('finished','cancelled')").fetchall():
        s = MS._load(DB, gid, mid)
        changed = False
        for key in ('deadline', 'pause_until'):
            v = s.get(key)
            if isinstance(v, (int, float)) and not isinstance(v, bool) and v > last:
                s[key] = v + gap; changed = True
        if changed:
            s['rev'] += 1; MS._save(DB, s); shifted += 1
    return shifted


# ---------------------------------------------------------------- 6190: the plugin's own web app, without a socket
# league-core receives every 6190 request and hands it here; the handler runs in session mode, so its BEGIN /
# COMMIT are executed on league-core's connection (league-core is the only writer).  The app is built once per
# process, as AstrBot's start_web builds it (one card_overrides.init), and rebuilt when overrides change.
WEB = {'app': None, 'runner': None, 'fp': None, 'loop': None}


def _web_store():
    """A LeagueStore like build_store() but WITHOUT card_overrides.init: start_web does the one init itself."""
    _pristine_cards()
    players = json.loads((PLUGIN / 'players.json').read_text(encoding='utf-8'))
    store = L.LeagueStore.__new__(L.LeagueStore)
    store.state, store.path, store.players = STATE, STATE / 'dream_team.db', players
    store.by_id = {p['id']: p for p in players}
    store.drawable = list(players)[:eco.DRAW_POOL] + [p for p in players if p.get('pool') == 'legend']
    grades = eco.build_grades(players)
    store.tiers, store.positions, store.fit, store.cuts = grades['tier'], grades['position'], grades['fit'], grades['cuts']
    store.training_limits = player_training.limits(store)
    store.training_plans = {}
    store.connect = _Connect
    return store


def _web_app():
    import asyncio
    from aiohttp import web as _web
    from astrbot_plugin_daily_player import league_web
    fp = DB.execute('SELECT count(*), max(updated) FROM card_overrides').fetchone()
    if WEB['app'] is not None and fp == WEB['fp']:
        return WEB['app']
    if WEB['loop'] is None:
        WEB['loop'] = asyncio.new_event_loop()
    store = _web_store()
    card_overrides.migrate = lambda db: None
    card_overrides._S['on_change'] = []
    ms = M.MatchStore.__new__(M.MatchStore)
    ms.league, ms.radar, ms.duel_data = store, RADAR, M.duels.load()
    ms.round_workers, ms._round_pool, ms._pool_retry_at, ms._closed = 1, None, 0, False
    ts = TN.TourneyStore.__new__(TN.TourneyStore)
    ts._vrs_cache, ts.sync, ts._pruned_at = {}, False, 0
    ts.runner = T3.Runner(direct_connect(), STATE / 'dream_team.db')
    ts.league, ts.matches = store, ms
    ts.betting = BT.BetStore.__new__(BT.BetStore)
    ts.betting.league, ts.betting.tourneys = store, ts
    store.tourneys = ts
    players = store.players

    class _Site:                          # start_web's TCPSite: no socket in the worker
        def __init__(self, *a, **k): pass
        async def start(self): pass
    real_site = league_web.web.TCPSite
    league_web.web.TCPSite = _Site
    try:
        runner = WEB['loop'].run_until_complete(league_web.start_web(store, players, RADAR, PLUGIN, ms, photo_state=STATE))
    finally:
        league_web.web.TCPSite = real_site
    # AstrBot admins (admin-only pages: card suggestion review, alt panel): start_web looks for cmd_config.json two
    # levels above the plugin, which in a league-core container is not AstrBot's data directory.  Deployment mounts a
    # copy holding only admins_id and names it here.
    if os.environ.get('LEAGUE_CORE_CMD_CONFIG'):
        card_overrides._S['admins_path'] = Path(os.environ['LEAGUE_CORE_CMD_CONFIG'])
        card_overrides._S['admins'] = (None, frozenset())
    WEB.update(app=runner.app, runner=runner, fp=fp)
    return WEB['app']


def _file_response(resp, headers):
    """aiohttp FileResponse, served from here: ETag / Last-Modified / 304 as aiohttp computes them."""
    import email.utils, mimetypes
    path = Path(resp._path)
    try:
        st = path.stat()
    except OSError:
        return {'status': 404, 'headers': [['Content-Type', 'text/plain; charset=utf-8']], 'body': enc(b'404: Not Found')}
    etag = f'"{st.st_mtime_ns:x}-{st.st_size:x}"'
    import math
    last = time.strftime('%a, %d %b %Y %H:%M:%S GMT', time.gmtime(math.ceil(st.st_mtime)))
    out = [[k, v] for k, v in resp.headers.items() if k.lower() not in ('content-length', 'content-type', 'etag', 'last-modified')]
    ctype = resp.headers.get('Content-Type') or mimetypes.guess_type(str(path))[0] or 'application/octet-stream'
    out += [['Content-Type', ctype], ['ETag', etag], ['Last-Modified', last], ['Accept-Ranges', 'bytes']]
    inm = headers.get('If-None-Match')
    if inm and (inm.strip() == '*' or etag in [t.strip() for t in inm.split(',')]):
        return {'status': 304, 'headers': [h for h in out if h[0] != 'Content-Type'], 'body': enc(b'')}
    return {'status': resp.status, 'headers': out, 'body': enc(path.read_bytes())}


def op_web(req):
    """One 6190 request: {method, path (with query), headers [[k, v]...], body (base64), remote}."""
    from aiohttp import web as _web
    from aiohttp.test_utils import make_mocked_request
    from multidict import CIMultiDict
    from unittest import mock
    from astrbot_plugin_daily_player import gacha_web
    outer = req.get('tx') == 'outer'          # writes (POST ...): league-core holds BEGIN IMMEDIATE around the request
    MODE['session'], MODE['cmd'] = (False, 'outer') if outer else (True, None)
    try:
        app = _web_app()
        headers = CIMultiDict((k, v) for k, v in req.get('headers') or [])
        body = dec(req['body']) if req.get('body') else b''
        if len(body) > app._client_max_size:
            return {'status': 413, 'headers': [['Content-Type', 'text/plain; charset=utf-8']],
                    'body': enc(f'413: Request Entity Too Large'.encode())}
        transport = mock.Mock()
        transport.get_extra_info.side_effect = lambda k, d=None: (req.get('remote') or '127.0.0.1', 0) if k == 'peername' else d
        from aiohttp.streams import StreamReader
        proto = mock.Mock(); proto._reading_paused = False
        payload = StreamReader(proto, 2 ** 16, loop=WEB['loop'])
        if body:
            payload.feed_data(body)
        payload.feed_eof()
        request = make_mocked_request(req['method'], req['path'], headers=headers, app=app, transport=transport, payload=payload)
        try:
            resp = WEB['loop'].run_until_complete(app._handle(request))
        except Exception:
            # what aiohttp's request handler does with an unhandled exception (no middleware headers)
            sys.stderr.write(f"web {req['method']} {req['path']}: " + traceback.format_exc())
            return {'status': 500, 'headers': [['Content-Type', 'text/plain; charset=utf-8']],
                    'body': enc(b'500 Internal Server Error\n\nServer got itself in trouble')}
        if isinstance(resp, _web.FileResponse):
            out = _file_response(resp, headers)
        else:
            b = resp.body
            if b is None:
                b = b''
            elif not isinstance(b, (bytes, bytearray)):
                b = getattr(b, '_value', b'')    # BytesPayload
            out = {'status': resp.status, 'headers': [[k, v] for k, v in resp.headers.items() if k.lower() != 'content-length'],
                   'body': enc(bytes(b))}
        # rare-draw and other group notices: the in-memory queue of this process -> the league-core outbox
        notes = gacha_web.drain()
        if notes:
            db = DB if outer else SessionDb()     # outer: in the request's own transaction
            if not outer:
                db.execute('BEGIN IMMEDIATE')
            db.execute(OUTBOX_SCHEMA)
            for gid, text in notes:
                db.execute('INSERT INTO league_core_outbox(gid,text,short,card,source,created) VALUES(?,?,?,?,?,?)',
                           (str(gid), str(text), None, None, 'web', time.time()))
            if not outer:
                db.commit()
        return out
    finally:
        MODE['session'], MODE['cmd'] = False, None


# ---------------------------------------------------------------- QQ commands (task B)
import asyncio                                                                              # noqa: E402
import qq_fake                                                                              # noqa: E402
PM = gacha_web = None


def _qq_init():
    """First QQ command: load main.py (with stub astrbot.api) only in workers that serve commands."""
    global PM, gacha_web, DET
    if PM is not None:
        return
    qq_fake.install_stubs()         # main.py imports astrbot.api; the worker never loads AstrBot itself
    from astrbot_plugin_daily_player import main as pm, gacha_web as gw
    pm.STATE = STATE                # main.py hard-codes AstrBot's path of the state directory
    pm.render.__defaults__ = (STATE,)
    if os.environ.get('LR_DET') == '1':
        import lr_det               # tests only
        lr_det.install()
        DET = lr_det
    PM, gacha_web = pm, gw


LOOP = asyncio.new_event_loop()
BOT = None
QQ_STATS = {'commands': 0}


def qq_bot():
    """main.Main as AstrBot builds it (store, matches, tourneys, bets wired the same way), without __init__ /
    initialize (no migrations, no background tasks, no web server).  In-memory state of the plugin object
    (draw_link_sent: the 10-minute #抽卡 reply limit) lives as long as this worker process."""
    global BOT
    ts = tourneys()
    if BOT is None:
        BOT = PM.Main.__new__(PM.Main)
        BOT.context = None
        BOT.draw_link_sent = {}
        BOT.photo_tasks = set()
    BOT.players, BOT.store, BOT.radar_data = STORE.players, STORE, RADAR
    BOT.matches, BOT.tourneys, BOT.bets = MS, ts, ts.betting
    MS.photo_state = STATE          # as league_web.start_web: #挑战战队 rosters use the cached db portraits
    if not hasattr(MS, '_tick_lock'):
        MS._tick_lock = threading.Lock()
    return BOT


QQ_REQ_SCHEMA = """CREATE TABLE IF NOT EXISTS league_core_qq_requests(key TEXT PRIMARY KEY, owner TEXT NOT NULL,
  created REAL NOT NULL, response TEXT)"""


def _claim(key, owner='league-core'):
    """At most once per QQ message: the adapter sends dedupe_key (bot id + message id) and claims the same key
    before it ever runs a command locally (fallback).  In outer mode the claim commits together with the
    command, so a command league-core rolled back can still be run again.  None = claimed now, else the
    earlier owner and its stored reply."""
    with _Connect() as db:
        db.execute(QQ_REQ_SCHEMA)
        try:
            db.execute('INSERT INTO league_core_qq_requests(key,owner,created) VALUES(?,?,?)', (key, owner, time.time()))
            return None
        except sqlite3.IntegrityError:
            return db.execute('SELECT owner,response FROM league_core_qq_requests WHERE key=?', (key,)).fetchone()


def _stored(out):
    """the reply kept for a repeated request: images by path only (no bytes)"""
    return json.dumps({k: ([[{a: b for a, b in seg.items() if a != 'b64'} for seg in rep] for rep in v] if k == 'replies' else v)
                       for k, v in out.items() if k != 'exception'}, ensure_ascii=False)


def op_qq_command(req):
    """One QQ command: main.Main.<handler>(fake event) run to the end; returns what it would send, nothing is sent.
    req: {"handler": name, "event": {...} (qq_fake.FakeEvent), "tx": "outer" (default; league-core holds BEGIN
    IMMEDIATE around the request) | "session" (no outer transaction, the plugin's own transactions as written),
    "admins": [AstrBot admin QQ ids] (cmd_config.json admins_id, read by the adapter), "bytes": true}
    -> {"replies": [[segment, ...], ...] (one list per message, in order: text / at / image with sha256, b64, path),
        "stopped", "exception" (escaped the handler; AstrBot would only log it), "target": where the replies go,
        "announce": group announcements queued in gacha_web.ANNOUNCE (written to league_core_outbox here),
        "prefetch": texts whose team photos the adapter may prefetch (#战队 / #挑战战队)}
    With "dedupe_key": a key seen before is not run again -> {"duplicate": true, "owner": ..., + the stored reply}."""
    if req['handler'] not in qq_fake.HANDLERS:
        raise ValueError(f"unknown QQ handler {req['handler']!r}")
    mode = req.get('tx', 'outer')
    if mode not in ('outer', 'session'):
        raise ValueError(f'unknown tx mode {mode!r}')
    _qq_init()
    if DET:
        DET.on_request(req)
        if req.get('det'):
            DET.set(**req['det'])
    MODE['cmd'] = mode
    real_admins = card_overrides.admins
    if req.get('admins') is not None:
        fixed = frozenset(str(a) for a in req['admins'])
        card_overrides.admins = lambda: fixed
    prefetch = []
    try:
        key = req.get('dedupe_key')
        if key:
            seen = _claim(str(key))
            if seen is not None:
                stored = json.loads(seen[1]) if seen[1] else {'replies': [], 'stopped': True}
                return dict(stored, duplicate=True, owner=seen[0])
        bot = qq_bot()
        bot.prefetch_team_photos = prefetch.append     # network side effect: left to the adapter
        bot.lock = asyncio.Lock()                      # commands are serialised by league-core's transaction
        event = qq_fake.FakeEvent(req['event'])
        out = LOOP.run_until_complete(qq_fake.run_handler(bot, req['handler'], event, req.get('bytes', True), STATE))
        notes = gacha_web.drain()        # group notices queued in memory (as op_web): -> league_core_outbox
        if notes:
            with _Connect() as db:
                db.execute('BEGIN IMMEDIATE')
                db.execute(OUTBOX_SCHEMA)
                for gid, note in notes:
                    db.execute('INSERT INTO league_core_outbox(gid,text,short,card,source,created) VALUES(?,?,?,?,?,?)',
                               (str(gid), str(note), None, None, 'qq_command', time.time()))
        ev = req['event']
        out.update(announce=len(notes), prefetch=prefetch,
                   target={'gid': ev.get('gid') or None, 'uid': None if ev.get('gid') else str(ev['uid'])})
        if key:
            with _Connect() as db:
                db.execute('UPDATE league_core_qq_requests SET response=? WHERE key=?', (_stored(out), str(key)))
        QQ_STATS['commands'] += 1
        return out
    finally:
        MODE['cmd'] = None
        card_overrides.admins = real_admins


# ---------------------------------------------------------------- background jobs (single writer, 2026-11-27)
# main.py's loops run_payroll / run_trade_digest / run_academy_notices / sync_group_members / run_vac, one iteration
# per request, in league-core.  What only AstrBot has (QQ group lists, the LLM provider) is asked from the AstrBot
# adapter over its unix socket in the state directory (astrbot_capabilities.py); notices go to league_core_outbox.
ADAPTER_SOCKET = 'astrbot-adapter.sock'


def adapter_call(method, path, body=None, timeout=200):
    """HTTP over the adapter's unix socket -> parsed JSON (raises on any failure)."""
    import http.client, socket
    class Conn(http.client.HTTPConnection):
        def connect(self):
            self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            self.sock.settimeout(timeout)
            self.sock.connect(str(STATE / ADAPTER_SOCKET))
    c = Conn('astrbot', timeout=timeout)
    data = json.dumps(body, ensure_ascii=False).encode() if body is not None else None
    c.request(method, path, body=data, headers={'Content-Type': 'application/json'} if data else {})
    r = c.getresponse()
    out = r.read()
    if r.status != 200:
        raise RuntimeError(f'adapter {path}: {r.status} {out[:200]!r}')
    return json.loads(out)


def _outbox(notes, source):
    """[(gid, text)] -> league_core_outbox, one transaction (session mode: its own BEGIN IMMEDIATE)."""
    if not notes:
        return 0
    db = SessionDb()
    db.execute('BEGIN IMMEDIATE')
    db.execute(OUTBOX_SCHEMA)
    for gid, text in notes:
        db.execute('INSERT INTO league_core_outbox(gid,text,short,card,source,created) VALUES(?,?,?,?,?,?)',
                   (str(gid), str(text), None, None, source, time.time()))
    db.commit()
    return len(notes)


def sync_groups():
    """Group ids main.py's sync_group_members always syncs (first = the original main group), from
    LEAGUE_CORE_SYNC_GROUPS="id,id" or else STATE/league-core-sync-groups (one id per line); none if neither is set."""
    raw = os.environ.get('LEAGUE_CORE_SYNC_GROUPS')
    if raw is None:
        try:
            raw = (STATE / 'league-core-sync-groups').read_text(encoding='utf-8')
        except OSError:
            raw = ''
    return [g for g in (x.strip() for x in raw.replace(',', '\n').splitlines()) if g.isdigit()]


def op_job(req):
    """{"name": payroll | trade_digest | academy_notices | member_sync | vac}: one iteration of the main.py loop."""
    _qq_init()
    MODE['session'] = True
    try:
        bot = qq_bot()
        store, name = bot.store, req['name']
        from astrbot_plugin_daily_player import trade_digest, academy, departures
        if name == 'payroll':                                   # run_payroll
            released = store.settle_salaries()
            return {'released': [list(map(str, r)) for r in released or []]}
        if name == 'trade_digest':                              # run_trade_digest: notes were ANNOUNCE'd
            return {'notes': _outbox(trade_digest.run(store), 'trade_digest')}
        if name == 'academy_notices':                           # run_academy_notices: sent by the outbox now
            n = 0
            for notice_id, gid, message in academy.pending_disband_notices(store):
                _outbox([(gid, message)], 'academy_notice')
                academy.finish_disband_notice(store, notice_id, True)
                n += 1
            return {'notices': n}
        if name == 'member_sync':                               # sync_group_members (lists from the adapter)
            groups = adapter_call('GET', '/groups')['groups']
            with _Connect() as db:
                wanted = {g for g, in db.execute('SELECT gid FROM league_groups')}
            extra = sync_groups()                                # groups synced even before they have a league
            wanted.update(extra)
            first = extra[0] if extra else None                  # synced first (receives legacy assets first)
            groups.sort(key=lambda g: (str(g.get('group_id')) != first, str(g.get('group_id'))))
            synced, notes = 0, []
            for group in groups:
                gid = str(group.get('group_id', ''))
                if gid not in wanted:
                    continue
                members = adapter_call('GET', f'/members?gid={gid}')['members']
                if isinstance(members, list) and members:
                    store.sync_members(gid, str(group.get('group_name') or gid), members)
                    synced += 1
                    note = departures.sweep(store, gid)          # 退群拆队 (main.py held self.lock: single writer here)
                    if note:
                        notes.append((gid, note))
            return {'groups': synced, 'notes': _outbox(notes, 'departures')}
        if name == 'outbox_render':                             # pictures of outbox rows, rendered here (thin adapter)
            from astrbot_plugin_daily_player import tourney_card
            with _Connect() as db:
                db.execute(OUTBOX_SCHEMA)
                if not any(c[1] == 'image' for c in db.execute('PRAGMA table_info(league_core_outbox)').fetchall()):
                    db.execute('ALTER TABLE league_core_outbox ADD COLUMN image TEXT')
                rows = db.execute('SELECT id,card FROM league_core_outbox WHERE card IS NOT NULL AND image IS NULL AND sent IS NULL '
                                  'ORDER BY id LIMIT 20').fetchall()
            done = 0
            for rid, card in rows:
                try:
                    path = str(tourney_card.render_file(json.loads(card), store.connect, STATE / 'tourney-cards'))
                except Exception:
                    traceback.print_exc()
                    path = ''                                   # the adapter sends the text instead
                with _Connect() as db:
                    db.execute('UPDATE league_core_outbox SET image=? WHERE id=? AND image IS NULL', (path, rid))
                done += 1
            return {'rendered': done}
        if name == 'vac':                                       # run_vac (the model answers through the adapter)
            from astrbot_plugin_daily_player import vac
            async def ask(system, prompt):
                r = await asyncio.to_thread(adapter_call, 'POST', '/llm', {'model': vac.MODEL, 'system': system,
                                                                         'prompt': prompt, 'timeout': 180}, 200)
                return r['text']
            notices = LOOP.run_until_complete(vac.run(store, ask))
            return {'notices': len(notices or [])}
        raise ValueError(f'unknown job {name}')
    finally:
        MODE['session'] = False


def op_startup(req):
    """The start-up migrations AstrBot's Main.__init__ / initialize / start_web run (the stores' constructors,
    card_overrides.init with its migrate, player_training.season_start), once, through league-core's connection
    (session mode): with the single writer, AstrBot no longer needs to build these stores.  The objects are discarded."""
    from astrbot_plugin_daily_player import dream_team as DT, tournaments as TN2, betting as BT2
    MODE['session'] = True
    orig = DT.TeamStore.connect
    DT.TeamStore.connect = lambda self: _Connect()
    try:
        players = json.loads((PLUGIN / 'players.json').read_text(encoding='utf-8'))
        _pristine_cards()
        league = L.LeagueStore(STATE, players)
        ms = M.MatchStore(league, RADAR, round_workers=1)
        ts = TN2.TourneyStore(league, ms); league.tourneys = ts
        BT2.BetStore(league, ts)
        saved = card_overrides.migrate
        try:
            card_overrides._S['on_change'] = []
            card_overrides.init(league, players)
        finally:
            card_overrides.migrate = saved
        player_training.season_start(league)
        try:
            ts.runner.stop()
        except Exception:
            pass
        return {'ok': True}
    finally:
        DT.TeamStore.connect = orig
        MODE['session'] = False
        _pristine_cards()        # the next build_store / _web_store starts from the raw card data again


OPS = {'hello': op_hello, 'qq_command': op_qq_command, 'advance': op_advance, 'sim': op_sim, 'commit': op_commit, 'resume': op_resume,
       'tourney_tick': op_tourney_tick, 'tourney_idle': op_tourney_idle, 'job': op_job, 'startup': op_startup, 'web': op_web}

if os.environ.get('LEAGUE_CORE_MAJOR_SRC') or os.environ.get('LEAGUE_CORE_READS_SRC'):
    import major_ops                 # 6194 / 6193 in league-core (engine _major): league-major / league-reads release code
    OPS.update(major_ops.install(sys.modules[__name__]))

while True:
    req = recv()
    try:
        send({'ok': OPS[req['op']](req)})
    except SystemExit:
        raise
    except BaseException as exc:
        send({'err': f'{type(exc).__name__}: {exc}', 'type': type(exc).__name__, 'trace': traceback.format_exc()[-2000:]})
