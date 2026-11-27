"""Read-only guard: every process that loads the plugin's Python code must have loaded it after the latest change
of any plugin .py file; otherwise it runs old logic (2026-11-26: cs-league-major kept the pre-"persistent login"
_auth and logged everybody out).  Prints one line per run; 'STALE' lines name what to restart.
Usage (root): code_freshness.py"""
import json, os, subprocess, time
from datetime import datetime
PLUGIN = '/opt/qq-bot/data/plugins/astrbot_plugin_daily_player'
latest, latest_file = 0.0, ''
for root, dirs, files in os.walk(PLUGIN):
    dirs[:] = [d for d in dirs if d != '__pycache__']
    for f in files:
        if f.endswith('.py'):
            m = os.stat(os.path.join(root, f)).st_mtime
            if m > latest: latest, latest_file = m, os.path.relpath(os.path.join(root, f), PLUGIN)
def started(name):
    out = subprocess.run(['docker', 'inspect', name, '--format', '{{.State.Running}} {{.State.StartedAt}}'], capture_output=True, text=True)
    if out.returncode: return None
    running, at = out.stdout.split()
    if running != 'true': return None
    return datetime.fromisoformat(at[:26].rstrip('Z') + '+00:00').timestamp()
def last_reload(name):
    out = subprocess.run(['docker', 'logs', '--since', '72h', name], capture_output=True, text=True)
    t = None
    for line in (out.stdout + out.stderr).splitlines():
        if 'workers reloaded' in line:
            t = datetime.fromisoformat(line[:26].rstrip('Z') + '+00:00').timestamp()
    return t
fix = {'qq-bot-astrbot-1': 'docker restart -t 25 qq-bot-astrbot-1', 'cs-league-major': 'systemctl restart league-major.service',
       'league-core-loop': 'touch /opt/qq-bot/data/plugin_data/daily_player/league-core-reload',
       'league-core-tourney': 'docker restart league-core-tourney'}
stale, report = [], []
for name in fix:
    t = started(name)
    if t is None:
        report.append(f'{name}=down'); continue
    if name == 'league-core-loop':
        r = last_reload(name)
        t = max(t, r or 0)
    report.append(f'{name}={time.strftime("%m-%d %H:%M", time.localtime(t))}')
    if t < latest - 1:
        stale.append(f'STALE {name}: loaded plugin code at {time.strftime("%m-%d %H:%M:%S", time.localtime(t))}, '
                     f'older than {latest_file} ({time.strftime("%m-%d %H:%M:%S", time.localtime(latest))}); fix: {fix[name]}')
print(time.strftime('%Y-%m-%d %H:%M:%S'), f'plugin .py latest {time.strftime("%m-%d %H:%M:%S", time.localtime(latest))} ({latest_file})',
      ' '.join(report), 'OK' if not stale else f'{len(stale)} STALE')
for s in stale: print(s)
