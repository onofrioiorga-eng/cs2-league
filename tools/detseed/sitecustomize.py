"""TEST ONLY (PYTHONPATH=/tools/detseed): deterministic secrets.token_hex(16), the per-event seed drawn when a
tournament starts (tournaments.py), so a Python run and a league-core run of the same schedule draw the same seeds
in the same order.  Each call is logged to $DETSEED_LOG.  Other sizes stay random."""
import hashlib, os, secrets, traceback
_orig = secrets.token_hex
_n = [0]
def token_hex(nbytes=None):
    if nbytes != 16:
        return _orig(nbytes)
    _n[0] += 1
    v = hashlib.sha256(f'lr-detseed-{_n[0]}'.encode()).hexdigest()[:32]
    log = os.environ.get('DETSEED_LOG')
    if log:
        where = next((f'{f.name}:{f.lineno}' for f in reversed(traceback.extract_stack()[:-1])), '?')
        with open(log, 'a') as fh:
            fh.write(f'{_n[0]} {v} {os.getpid()} {where}\n')
    return v
secrets.token_hex = token_hex
