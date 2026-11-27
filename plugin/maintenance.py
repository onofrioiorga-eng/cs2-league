"""Maintenance support for updates while matches are running (2026-11-26).

Drain switch
    While the file ``maintenance-drain`` exists in the plugin data directory, no new BO3 match can be
    created (every creation path goes through ``MatchStore._new``).  Matches already running keep
    going.  Create it with ``touch``, remove it to reopen; no restart is needed either way.

Heartbeat and deadline shift
    The match loop records the time of its last tick in ``match-heartbeat`` (atomic replace of a
    small file, no database write).  ``MatchStore.resume_after_downtime`` runs once at plugin start,
    before the web server and the match loop.  Every phase deadline and pause end still pending at
    the moment the old process stopped is moved forward by the downtime, so players keep the time
    they had left (invites, veto, side choice, round prep, playback, pause).
"""
import os
import time
from pathlib import Path

DRAIN_FILE = 'maintenance-drain'
HEARTBEAT_FILE = 'match-heartbeat'
DRAIN_MESSAGE = '联赛正在维护更新，暂停开新比赛，进行中的比赛不受影响。请几分钟后再试。'
# A restart shorter than this is not worth a shift (one tick of the match loop is 1 s).
MIN_GAP = 3.0


def draining(state):
    return (Path(state) / DRAIN_FILE).exists()


def beat(state, now=None):
    """Record that the match loop is alive at `now`.  Failures are ignored: the heartbeat is advisory."""
    now = time.time() if now is None else now
    target = Path(state) / HEARTBEAT_FILE
    temp = target.with_name(f'{HEARTBEAT_FILE}.{os.getpid()}.tmp')
    try:
        temp.write_text(repr(float(now)), encoding='ascii')
        os.replace(temp, target)
    except OSError:
        try:
            temp.unlink()
        except OSError:
            pass


def last_beat(state):
    try:
        value = float((Path(state) / HEARTBEAT_FILE).read_text(encoding='ascii'))
    except (OSError, ValueError):
        return None
    return value if value > 0 else None


def shift_state(s, last, gap):
    """Move every deadline of state `s` that was still pending at `last` forward by `gap` seconds.
    Returns True when something changed."""
    changed = False
    for key in ('deadline', 'pause_until'):
        value = s.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool) and value > last:
            s[key] = value + gap
            changed = True
    return changed


# League-core match loop (stage 3).  While league-core runs it rewrites ALIVE_FILE every tick; the
# plugin then leaves the match loop to it, and takes over again OWNER_GRACE seconds after it stops.
ALIVE_FILE = 'league-core-alive'
OWNER_GRACE = 5.0


def league_core_alive(state, now=None):
    now = time.time() if now is None else now
    try:
        beat_at = float((Path(state) / ALIVE_FILE).read_text(encoding='ascii'))
    except (OSError, ValueError):
        return False
    return 0 <= now - beat_at < OWNER_GRACE


ASTRBOT_FILE = 'astrbot-alive'


def astrbot_beat(state, now=None):
    """The plugin is up (managers can act).  league-core pauses its loop while this goes stale."""
    now = time.time() if now is None else now
    target = Path(state) / ASTRBOT_FILE
    temp = target.with_name(f'{ASTRBOT_FILE}.{os.getpid()}.tmp')
    try:
        temp.write_text(repr(float(now)), encoding='ascii')
        os.replace(temp, target)
    except OSError:
        pass


# League-core tournament loop (stage 5): `league-core tourney-loop` rewrites this file every tick (30 s); the
# plugin's run_tourneys stands by while it is fresh and takes over again when it stops.
TOURNEY_ALIVE_FILE = 'league-core-tourney-alive'
TOURNEY_GRACE = 75.0


def league_core_tourneys_alive(state, now=None):
    now = time.time() if now is None else now
    try:
        beat_at = float((Path(state) / TOURNEY_ALIVE_FILE).read_text(encoding='ascii'))
    except (OSError, ValueError):
        return False
    return 0 <= now - beat_at < TOURNEY_GRACE


# main.py's background loops (payroll, trade digest, academy notices, member sync, VAC) run in league-core while its
# jobs heartbeat is fresh (switch file league-core-jobs-enable there); AstrBot takes over 75 s after it stops.
JOBS_ALIVE_FILE = 'league-core-jobs-alive'


def league_core_jobs_alive(state, now=None):
    now = time.time() if now is None else now
    try:
        beat_at = float((Path(state) / JOBS_ALIVE_FILE).read_text(encoding='ascii'))
    except (OSError, ValueError):
        return False
    return 0 <= now - beat_at < TOURNEY_GRACE
