"""TEST ONLY: fixed clock and fixed seeds for the plugin (enabled in the worker by LR_DET=1; the original-path
driver imports it directly).  Simplest working version; another session (A) is building the general injector, the
interface is install() once after the plugin is imported, then set(now=..., seed=...) before each request.

- time.time() returns the clock set by set(now) (frozen during a request);
- datetime.now/utcnow/today and date.today in the plugin modules follow it (their `datetime` / `date` names are
  replaced by subclasses);
- secrets.token_hex/token_bytes/token_urlsafe/choice/randbelow/SystemRandom() and the module-level random.* draw
  from one random.Random seeded by set(seed): the same request sequence draws the same values on both paths.
LR_SQLLOG=file: every SQL statement logged with the request's message_id.
Kill test (worker only): a request carrying "die_at_sql": N makes the worker os._exit(9) at its N-th SQL statement."""
import datetime as _dt, hashlib, os, random, secrets, sys, time

_real_time = time.time
CLOCK = [None]
RNG = random.Random(0)


def _time():
    return CLOCK[0] if CLOCK[0] is not None else _real_time()


class FakeDateTime(_dt.datetime):
    @classmethod
    def now(cls, tz=None):
        return _dt.datetime.fromtimestamp(_time(), tz)
    @classmethod
    def utcnow(cls):
        return _dt.datetime.fromtimestamp(_time(), _dt.timezone.utc).replace(tzinfo=None)
    @classmethod
    def today(cls):
        return _dt.datetime.fromtimestamp(_time())


class FakeDate(_dt.date):
    @classmethod
    def today(cls):
        return _dt.date.fromtimestamp(_time())


class _SysRandom(random.Random):
    """secrets.SystemRandom() stand-in: draws from the shared seeded stream."""
    def __init__(self, *a, **kw):
        super().__init__(0)
    def random(self):
        return RNG.random()
    def getrandbits(self, k):
        return RNG.getrandbits(k)
    def seed(self, *a, **kw):
        pass


def _token_bytes(n=None):
    return RNG.getrandbits(8 * (32 if n is None else n)).to_bytes(32 if n is None else n, 'little')


def install(prefix='astrbot_plugin_daily_player'):
    time.time = _time
    secrets.token_bytes = _token_bytes
    secrets.token_hex = lambda n=None: _token_bytes(n).hex()
    secrets.token_urlsafe = lambda n=None: __import__('base64').urlsafe_b64encode(_token_bytes(n)).rstrip(b'=').decode('ascii')
    secrets.choice = lambda seq: RNG.choice(seq)
    secrets.randbelow = lambda n: RNG.randrange(n)
    secrets.SystemRandom = _SysRandom
    for name, mod in list(sys.modules.items()):
        if not (name == prefix or name.startswith(prefix + '.')) or mod is None:
            continue
        if getattr(mod, 'datetime', None) is _dt.datetime:
            mod.datetime = FakeDateTime
        if getattr(mod, 'date', None) is _dt.date:
            mod.date = FakeDate


def set(now=None, seed=None):
    CLOCK[0] = now
    if seed is not None:
        s = int(hashlib.sha256(f'lr-det-{seed}'.encode()).hexdigest()[:16], 16)
        RNG.seed(s)
        random.seed(s)


DIE = {'at': None, 'n': 0, 'id': None}
SQLLOG = open(os.environ['LR_SQLLOG'], 'a', encoding='utf-8') if os.environ.get('LR_SQLLOG') else None


def on_request(req):
    DIE['at'], DIE['n'] = req.get('die_at_sql'), 0
    DIE['id'] = (req.get('event') or {}).get('message_id')


def on_sql(sql=''):
    """every statement the worker sends (LR_SQLLOG: logged per request, for the command inventory)"""
    if SQLLOG:
        SQLLOG.write(f"{DIE['id']}\t{' '.join(sql.split())}\n"); SQLLOG.flush()
    DIE['n'] += 1
    if DIE['at'] is not None and DIE['n'] >= DIE['at']:
        os._exit(9)
