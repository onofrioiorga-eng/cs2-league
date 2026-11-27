"""New path under test (task A's protocol, docs/INTERFACE.md): league-core is the only writer.
  - 6190: the driver talks to `league-core web --replay` directly (--web).
  - POST /__replay/qq: AstrBot's own registry and RegexFilter choose Main's handlers (as AstrBot would); each matched
    handler is one POST /qq/command to league-core (one transaction) - exactly what task B's adapter does in production.
  - POST /__replay/tick: matches / tourneys -> league-core's own loop, one iteration (POST /__lc/tick at the virtual
    time of the clock file); announce -> rows written to league_core_outbox by 6190 requests / QQ commands since the
    last call (the old path's gacha_web.ANNOUNCE).
  - GET /__replay/ready.
Usage: python -B newpath_ctl.py --lc http://127.0.0.1:7190 --ctl-port 7191 --state DIR --clock FILE"""
import argparse, asyncio, hashlib, json, os, sqlite3, struct, sys
sys.path[:0] = ['/AstrBot', '/AstrBot/data/plugins']
os.chdir('/AstrBot')
import aiohttp
from aiohttp import web


def clock(path):
    while True:
        raw = open(path, 'rb').read(64)
        v1, t, step = struct.unpack('<Qd48s', raw)
        if v1 % 2 == 0 and struct.unpack('<Q', open(path, 'rb').read(8))[0] == v1:
            return t, step.rstrip(b'\0').decode()


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--lc', default='http://127.0.0.1:7190'); ap.add_argument('--ctl-port', type=int, default=7191)
    ap.add_argument('--state', required=True); ap.add_argument('--clock', required=True)
    a = ap.parse_args()
    from astrbot.core.star.star_handler import star_handlers_registry
    from astrbot.core.star.filter.regex import RegexFilter
    from astrbot.core.platform.astr_message_event import AstrMessageEvent
    from astrbot.core.platform.astrbot_message import AstrBotMessage, MessageMember, Group
    from astrbot.core.platform.message_type import MessageType
    from astrbot.core.platform.platform_metadata import PlatformMetadata
    from astrbot.api.message_components import Plain, At
    import astrbot_plugin_daily_player.main as M
    handlers = [h for h in star_handlers_registry._handlers if h.handler_module_path == M.__name__]
    meta = PlatformMetadata(name='aiocqhttp', description='replay', id='replay')
    self_id = os.environ.get('REPLAY_SELF_ID', '3999999999')
    admins = [str(x) for x in json.load(open('/AstrBot/data/cmd_config.json', encoding='utf-8-sig')).get('admins_id', [])]
    db_path = os.path.join(a.state, 'dream_team.db')
    mark = os.path.join(a.state, 'newpath-outbox-marks.json')
    def marks():
        try: return json.load(open(mark))
        except (OSError, ValueError): return {'announce': 0, 'tourney': 0}
    def save(m):
        tmp = mark + '.tmp'; json.dump(m, open(tmp, 'w')); os.replace(tmp, mark)
    def outbox_after(last, sources):
        db = sqlite3.connect(f'file:{db_path}?mode=ro', uri=True, timeout=30)
        try:
            if not db.execute("SELECT 1 FROM sqlite_master WHERE name='league_core_outbox'").fetchone():
                return []
            q = f"SELECT id,gid,text FROM league_core_outbox WHERE id>? AND source IN ({','.join('?' * len(sources))}) ORDER BY id"
            return db.execute(q, (last, *sources)).fetchall()
        finally:
            db.close()
    session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=3600))

    def component(s):
        t = s.get('type')
        if t == 'text': return {'type': 'Plain', 'text': s['text']}
        if t == 'at': return {'type': 'At', 'qq': str(s['qq'])}
        if t == 'image': return {'type': 'Image', 'name': os.path.basename(s.get('path') or ''), 'sha256': s.get('sha256'), 'bytes': s.get('size')}
        return {'type': t, 'repr': json.dumps(s, ensure_ascii=False)[:200]}

    async def qq(request):
        q = await request.json()
        gid, uid = str(q['gid']), str(q['uid'])
        msg = AstrBotMessage(); msg.type = MessageType.GROUP_MESSAGE; msg.self_id = self_id; msg.session_id = gid
        msg.message_id = str(q.get('message_id') or ''); msg.group = Group(group_id=gid)
        msg.sender = MessageMember(user_id=uid, nickname=q.get('nickname') or uid)
        msg.message = [At(qq=t) for t in q.get('at') or []] + [Plain(q['text'])]; msg.message_str = q['text']
        msg.raw_message = {'message_id': msg.message_id, 'group_id': int(gid), 'user_id': int(uid),
                           'sender': {'user_id': int(uid), 'nickname': q.get('nickname') or uid, 'card': q.get('card') or '', 'role': q.get('role') or 'member'}}
        ev = AstrMessageEvent(q['text'], msg, meta, gid)
        ran, results = [], []
        for h in handlers:
            if not all(f.filter(ev, None) for f in h.event_filters if isinstance(f, RegexFilter)):
                continue
            ran.append(h.handler_name)
            body = {'handler': h.handler_name, 'admins': admins, 'step': q.get('step'), 'bytes': False,
                    'event': {'gid': gid, 'uid': uid, 'nickname': q.get('nickname') or uid, 'card': q.get('card') or '',
                              'role': q.get('role') or 'member', 'text': q['text'], 'at': [str(x) for x in q.get('at') or []],
                              'self_id': self_id, 'message_id': msg.message_id}}
            async with session.post(a.lc + '/qq/command', json=body) as r:
                if r.status != 200:
                    return web.json_response({'error': f'league-core {r.status}: {(await r.text())[:500]}'}, status=502)
                v = await r.json()
            for rep in v.get('replies') or []:
                results.append([component(s) for s in rep])
            exc = v.get('exception')
            if exc:
                results.append([{'type': 'Exception', 'text': exc.get('trace') or f"{exc.get('type')}: {exc.get('message')}"}])
            if v.get('stopped'):
                break
        return web.json_response({'handlers': ran, 'results': results})

    async def tick(request):
        q = await request.json()
        what = q.get('what')
        if what in ('matches', 'tourneys'):
            m = marks()
            if what == 'tourneys':
                before = outbox_after(m['tourney'], ('tourney',))
                if before: m['tourney'] = before[-1][0]; save(m)
            now, step = clock(a.clock)
            async with session.post(a.lc + '/__lc/tick', json={'what': what, 'now': now, 'step': q.get('step') or step}) as r:
                if r.status != 200:
                    return web.json_response({'error': (await r.text())[:500]}, status=502)
            if what == 'matches':
                return web.json_response({'ok': True})
            rows = outbox_after(m['tourney'], ('tourney',))
            if rows: m['tourney'] = rows[-1][0]; save(m)
            return web.json_response({'ok': True, 'notes': [[str(g), str(t)] for _, g, t in rows]})
        if what == 'announce':
            m = marks()
            rows = outbox_after(m['announce'], ('web', 'qq_command'))
            if rows: m['announce'] = rows[-1][0]; save(m)
            return web.json_response({'ok': True, 'announce': [[str(g), str(t)] for _, g, t in rows]})
        return web.json_response({'error': 'unknown tick'}, status=400)

    async def ready(request):
        try:
            async with session.get(a.lc + '/cs-league/health') as r:
                return web.json_response({'ok': r.status == 200, 'pid': os.getpid()}, status=200 if r.status == 200 else 503)
        except aiohttp.ClientError:
            return web.json_response({'ok': False}, status=503)

    app = web.Application(client_max_size=1 << 20)
    app.router.add_post('/__replay/qq', qq); app.router.add_post('/__replay/tick', tick); app.router.add_get('/__replay/ready', ready)
    runner = web.AppRunner(app, access_log=None); await runner.setup()
    await web.TCPSite(runner, '127.0.0.1', a.ctl_port).start()
    await asyncio.Event().wait()

asyncio.run(main())
