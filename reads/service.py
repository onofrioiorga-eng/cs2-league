"""Read-only league endpoints. Only the derived standings database is writable."""
import asyncio
from contextlib import closing
import json
import logging
import secrets
import sqlite3
from pathlib import Path

from aiohttp import ClientSession, ClientTimeout, web

from . import tourney_players


LIVE = 'file:/league/dream_team.db?mode=ro'
CACHE = '/cache/standings-v1.db'
CORE = 'http://astrbot:6190/cs-league/cards'
ROOT = Path(__file__).resolve().parent
ASSETS = {'event_players.js': 'text/javascript', 'event_players.css': 'text/css'}
LOGGER = logging.getLogger('league.reads')


def connect(read_only=True):
    uri = 'file:' + CACHE + ('?mode=ro' if read_only else '?mode=rwc')
    db = sqlite3.connect(uri, uri=True, timeout=2, isolation_level=None)
    try:
        db.execute('ATTACH DATABASE ? AS live', (LIVE,))
        if read_only:
            db.execute('PRAGMA query_only=ON')
        return db
    except BaseException:
        db.close()
        raise


def initialize():
    with closing(connect(False)) as db:
        db.execute('PRAGMA main.journal_mode=WAL')
        db.execute('CREATE TABLE IF NOT EXISTS cs_tourney_player_stats(mid INTEGER PRIMARY KEY, stats TEXT NOT NULL)')
        db.execute('SELECT mid FROM live.cs_tourney_matches LIMIT 1').fetchone()


def index_batch():
    # Close each live SELECT before decoding a replay, so writers can advance the match.
    with closing(connect(False)) as db:
        pending = db.execute('''SELECT m.mid FROM live.cs_tourney_matches m
            JOIN live.cs_matches g ON g.id=m.mid
            LEFT JOIN main.cs_tourney_player_stats p ON p.mid=m.mid
            WHERE p.mid IS NULL ORDER BY m.mid DESC LIMIT 8''').fetchall()
        for (mid,) in pending:
            rec = db.execute('SELECT state FROM live.cs_matches WHERE id=?', (mid,)).fetchone()
            if rec:
                tourney_players.save(db, mid, tourney_players.summarize(json.loads(rec[0])))
        return len(pending)


async def index_loop():
    while True:
        try:
            busy = await asyncio.to_thread(index_batch)
        except Exception:
            LOGGER.exception('Standings indexing delayed')
            busy = False
        await asyncio.sleep(.2 if busy else 5)


def check_group(db, gid, token):
    row = db.execute('SELECT token FROM live.league_groups WHERE gid=?', (gid,)).fetchone()
    if not row or not secrets.compare_digest(row[0], token):
        raise web.HTTPForbidden()


def read_availability(gid, token):
    with closing(connect()) as db:
        db.execute('BEGIN')
        check_group(db, gid, token)
        rows = db.execute('''SELECT l.uid, m.status FROM live.cs_match_locks l
            LEFT JOIN live.cs_matches m ON m.id=l.mid AND m.gid=l.gid
            WHERE l.gid=?''', (gid,))
        busy = {}
        for uid, status in rows:
            if status == 'invite':
                busy[uid] = 'invited'
            elif status in (None, 'finished', 'cancelled'):
                busy[uid] = 'unavailable'
            else:
                busy[uid] = 'playing'
        return {'busy': busy}


def read_board(gid, token, tid, phase, tiers):
    with closing(connect()) as db:
        db.execute('BEGIN')
        check_group(db, gid, token)
        if tid is None:
            return tourney_players.events(db, gid)
        result = tourney_players.standings(db, gid, tid, phase, tiers, cached_only=True)
        if result is None:
            raise web.HTTPNotFound()
        return result


@web.middleware
async def headers(request, handler):
    try:
        response = await handler(request)
    except web.HTTPException as exc:
        response = exc
    except sqlite3.OperationalError:
        LOGGER.exception('Read database unavailable')
        response = web.Response(status=503)
    response.headers.setdefault('Cache-Control', 'no-store')
    response.headers.update({'X-Content-Type-Options': 'nosniff', 'X-Frame-Options': 'DENY',
                             'Referrer-Policy': 'no-referrer', 'Content-Security-Policy': "default-src 'none'; frame-ancestors 'none'"})
    return response


async def create_app():
    app = web.Application(middlewares=[headers], client_max_size=4096)
    slots = asyncio.Semaphore(4)
    tiers = {}

    async def resources(app):
        await asyncio.to_thread(initialize)
        async with ClientSession(timeout=ClientTimeout(total=8)) as client:
            async def refresh():
                etag = ''
                while True:
                    try:
                        async with client.get(CORE, headers={'If-None-Match': etag} if etag else {}) as response:
                            if response.status != 304:
                                response.raise_for_status()
                                data = await response.json()
                                updated = {r['id']: r['tier'] for r in data['cards']}
                                if not updated:
                                    raise ValueError('empty card catalog')
                                tiers.clear()
                                tiers.update(updated)
                                etag = response.headers.get('ETag', '')
                    except Exception:
                        LOGGER.exception('Card catalog refresh delayed')
                    await asyncio.sleep(60 if tiers else 3)

            tasks = [asyncio.create_task(refresh()), asyncio.create_task(index_loop())]
            try:
                yield
            finally:
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)

    def group_access(request):
        gid = request.match_info['gid']
        auth = request.headers.get('Authorization', '')
        token = auth[7:] if auth.startswith('Bearer ') else ''
        if not gid.isascii() or not gid.isdigit() or not token or not token.isascii() or len(token) > 100:
            raise web.HTTPForbidden()
        return gid, token

    async def availability(request):
        gid, token = group_access(request)
        async with slots:
            result = await asyncio.to_thread(read_availability, gid, token)
        return web.json_response(result)

    async def standings(request):
        gid, token = group_access(request)
        tid = request.match_info.get('tid')
        phase = request.query.get('phase', 'all')
        if tid is not None and (not tid.isascii() or not tid.isdigit() or len(tid) > 18):
            raise web.HTTPNotFound()
        if phase not in ('all', 'early', 'playoff'):
            raise web.HTTPBadRequest()
        async with slots:
            result = await asyncio.to_thread(read_board, gid, token, int(tid) if tid else None, phase, tiers.copy())
        if tid and not tiers:
            raise web.HTTPServiceUnavailable()
        return web.json_response(result)

    async def asset(request):
        name = request.match_info['name']
        if name not in ASSETS:
            raise web.HTTPNotFound()
        return web.FileResponse(ROOT / name, headers={'Content-Type': ASSETS[name] + '; charset=utf-8',
                                                      'Cache-Control': 'public, no-cache'})

    async def ready(request):
        return web.json_response({'ready': bool(tiers)}, status=200 if tiers else 503)

    app.cleanup_ctx.append(resources)
    app.router.add_get('/cs-league/read/opponent-availability/{gid}', availability)
    app.router.add_get('/cs-league/read/event-players/{gid}', standings)
    app.router.add_get('/cs-league/read/event-players/{gid}/{tid}', standings)
    app.router.add_get('/cs-league/read/assets/{name}', asset)
    app.router.add_get('/cs-league/read/health', ready)
    return app


if __name__ == '__main__':
    logging.basicConfig(level=logging.INFO)
    web.run_app(create_app(), host='0.0.0.0', port=6193, access_log=None)
