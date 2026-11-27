"""Connection between the v7 plugin and its stateless seven-map round runner."""
import json
import os
from pathlib import Path
import subprocess
from functools import lru_cache

_ROOT = Path(__file__).resolve().parent
REVISION = 'pro7-1'
CLASSIC_COACH = 'pre-demo'
LINEAR_COACH = 'pro7-cal14-v1'
CALIBRATED_COACH = 'pro7-awp-close35-v4'
CALIBRATED_COACHES = (LINEAR_COACH, CALIBRATED_COACH)
STAR_REACTION_AMPLITUDE = 0.14
CLOSE_STAR_REACTION = 0.065
FLAGS = ('mirage_teamplay', 'pool_teamplay')

def star_reaction_amplitude(revision, gap_milli):
    gap = abs(gap_milli)
    if revision == CALIBRATED_COACH and 100 < gap < 250:
        return STAR_REACTION_AMPLITUDE * ((gap - 100) / 150) ** 1
    return STAR_REACTION_AMPLITUDE


def enabled(m):
    return m.get('teamplay_revision') == REVISION

def uses_demo_coach(m):
    # A running pro7 series predating the coach rollback has no coach_revision.
    return enabled(m) and m.get('coach_revision') != CLASSIC_COACH

@lru_cache(maxsize=1)
def tactic_names():
    return json.loads((_ROOT / 'seven_map' / 'names.json').read_bytes())

def _run(operation, **data):
    state = data['state']
    if state['round'] >= 24:
        from .emsim.match import attack_team_for_round
        from .manager_engine import phase

        # The shipped runners alternate sides at every half. Translate their input
        # for this one call, keeping the map's original first attacker in saved state.
        attacker = attack_team_for_round(state, state['round'] + 1)
        data['state'] = dict(state, first_attack=attacker ^ (phase(state['round']) % 2))
    request = json.dumps(dict(operation=operation, **data), separators=(',', ':'), allow_nan=False).encode()
    env = dict(os.environ, EMSIM_DATA=str(_ROOT / 'emsim' / 'data'))
    runner = 'coach-style' if operation == 'decide' and data.get('weights') else 'coach-seven'
    if operation == 'play' and data['state']['rules'].get('rifler_awp_neutral') is True:
        runner = 'coach-seven-close35' if data['state']['rules'].get('all_roles_awp_neutral') is True else 'coach-seven-cal14'
    result = subprocess.run([_ROOT / 'seven_map' / runner], input=request, capture_output=True, env=env, timeout=30)
    if result.returncode:
        raise RuntimeError(f'{operation} failed ({result.returncode}): '+result.stderr.decode(errors='replace')[-500:])
    payload = json.loads(result.stdout)
    if operation == 'play':
        payload['state']['first_attack'] = state['first_attack']
    return payload

def decide(state, team, memory, weights=None):
    payload = _run('decide', state=state, team=team, memory=memory, **({'weights':weights} if weights else {}))
    memory.update(payload['memory'])
    return payload['decision']

def play(state, orders, memories):
    payload = _run('play', state=state, orders=orders, memories=memories)
    return payload['state'], payload['report'], payload['memories']
