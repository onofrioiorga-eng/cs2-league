"""Test hooks for the Major replay (par-D), never loaded in production (league_worker loads it only with LRD_MAJOR_TEST=1).
  LRD_CLOCK_FILE: time.time() returns the number in this file (the driver advances it), in every module of the process.
  LRD_PAUSE_FILE: while this file exists, a bet stops after its ticket, ledger row and wallet update are written and before
                  the request row and the commit (the kill test SIGKILLs league-core there)."""
import os
import time

_real_time = time.time


def install():
    import random, secrets
    rng = random.Random(int(os.environ.get('LRD_SEED', '20261127')))
    secrets.SystemRandom = lambda *a: rng          # coaches.ensure_starter: the starter coach of a new account
    path = os.environ.get('LRD_CLOCK_FILE')
    if path:
        def fake():
            with open(path) as fh:
                return float(fh.read().strip())
        time.time = fake


def _hold(pause, note):
    if os.path.exists(pause):
        with open(pause + '.hit', 'w') as fh:
            fh.write(str(note))
        while os.path.exists(pause):
            time.sleep(0.05)


def patch(wallet, major_betting=None):
    pause = os.environ.get('LRD_PAUSE_FILE')
    if not pause or getattr(wallet.Wallet, '_lrd_patched', False):
        return
    if major_betting is not None:
        real_settle = major_betting.settle

        def settle(*a, **k):                       # inside apply_stage's transaction, after one market is settled
            out = real_settle(*a, **k)
            _hold(pause + '-sync', a[2])
            return out
        major_betting.settle = settle
    real = wallet.Wallet._stake

    def _stake(self, *a, **k):
        out = real(self, *a, **k)
        _hold(pause, out[0])
        return out
    wallet.Wallet._stake = _stake
    wallet.Wallet._lrd_patched = True
