"""Delivery test of the plugin's run_outbox on a run's real league_core_outbox: every row sent once, in id order,
picture rows rendered, rows marked; a second pass sends nothing.  QQ sending is replaced by a recorder.
Runs in the AstrBot image with the stage-5 plugin at /plugins and the run's state at /AstrBot/data/plugin_data/daily_player."""
import asyncio, json, sqlite3, sys, types
sys.path.insert(0, '/plugins')
from astrbot_plugin_daily_player import main as M, league as L
STATE = '/AstrBot/data/plugin_data/daily_player'
players = json.load(open('/plugins/astrbot_plugin_daily_player/players.json'))
bot = M.Main.__new__(M.Main)
bot.store = L.LeagueStore(M.STATE, players)
sent = []
async def send_group(gid, message):
    kinds = [seg['type'] for seg in message] if isinstance(message, list) else ['text']
    sent.append((gid, kinds, len(json.dumps(message, ensure_ascii=False)) if isinstance(message, list) else len(message)))
    return True
bot.send_group = send_group
async def run_for(seconds):
    task = asyncio.create_task(bot.run_outbox())
    await asyncio.sleep(seconds); task.cancel()
    try: await task
    except asyncio.CancelledError: pass
db = sqlite3.connect(f'{STATE}/dream_team.db')
rows = db.execute('SELECT id,gid,card IS NOT NULL FROM league_core_outbox ORDER BY id').fetchall()
db.execute('UPDATE league_core_outbox SET sent=NULL,delivered=NULL'); db.commit()
asyncio.run(run_for(25))
first = len(sent)
asyncio.run(run_for(5))
marked = db.execute('SELECT count(*), sum(delivered) FROM league_core_outbox WHERE sent IS NOT NULL').fetchone()
pictures = sum(1 for _, kinds, _ in sent if 'image' in kinds)
print(f'outbox rows {len(rows)} (with card {sum(c for *_, c in rows)}); sent {first}, of which with picture {pictures}; '
      f'second pass sent {len(sent) - first}; marked sent {marked[0]}, delivered {marked[1]}; '
      f'order kept: {[g for g, *_ in sent[:first]] == [g for _, g, _ in rows]}')
