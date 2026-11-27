"""6190 -> league-core (2026-11-26, single writer): while league-core's web service is alive (heartbeat file
younger than 5 s), every request is forwarded unchanged over the unix socket in the state directory and answered
from there; league-core runs this plugin's own handlers in its worker, inside its transactions.  When the
heartbeat is stale or the socket refuses, the request is served here as before (same takeover rule as the match
loop).  The original client address travels in X-League-Core-Remote."""
import os
import time
from pathlib import Path

import aiohttp
from aiohttp import web

ALIVE = 'league-core-web-alive'
SOCKET = 'league-core-web.sock'
WRITES = 'league-core-web-writes'   # rollout batch 2: forward writes too
GRACE = 5.0
RELOAD = 'league-core-web-reload'
IN_WORKER = os.environ.get('LEAGUE_CORE_IN_WORKER') == '1'   # league-core runs this app itself: never forward
_HOP = {'connection', 'keep-alive', 'transfer-encoding', 'content-length', 'host', 'upgrade', 'te', 'trailer',
        'proxy-authorization', 'proxy-authenticate'}


def _alive(state):
    try:
        return time.time() - float((Path(state) / ALIVE).read_text().strip()) < GRACE
    except (OSError, ValueError):
        return False


def install(state):
    """(middleware, cleanup_ctx) for web.Application."""
    state = Path(state)
    session = {'s': None}

    async def client(app):
        if not IN_WORKER:     # AstrBot (re)loaded this plugin: league-core replaces its workers (same code as here)
            try:
                (state / RELOAD).write_text(repr(time.time()))
            except OSError:
                pass
        connector = aiohttp.UnixConnector(path=str(state / SOCKET), limit=32)
        async with aiohttp.ClientSession(connector=connector, timeout=aiohttp.ClientTimeout(total=90),
                                         auto_decompress=False) as s:
            session['s'] = s
            yield
        session['s'] = None

    @web.middleware
    async def forward(request, handler):
        s = session['s']
        if IN_WORKER or s is None or not _alive(state) or not request.path.startswith('/cs-league/'):
            return await handler(request)          # only the public 6190 routes; league-core's internal endpoints never
        if request.headers.get('X-League-Core-Bypass') == '1' and (request.remote or '').startswith('127.') \
                and not request.headers.get('X-Forwarded-For') and request.method in ('GET', 'HEAD'):
            return await handler(request)          # the read-only monitor compares both paths (local requests only)
        if request.method not in ('GET', 'HEAD') and not (state / WRITES).exists():
            return await handler(request)          # rollout switch: writes go to league-core only with this file
        headers = [(k, v) for k, v in request.headers.items() if k.lower() not in _HOP and k.lower() != 'x-league-core-remote']
        headers.append(('X-League-Core-Remote', request.remote or ''))
        body = await request.read() if request.can_read_body else None
        try:
            async with s.request(request.method, 'http://league-core' + request.path_qs, headers=headers, data=body,
                                 allow_redirects=False) as r:
                data = await r.read()
                out = web.Response(status=r.status, body=data)
                for k, v in r.headers.items():
                    if k.lower() not in _HOP:
                        out.headers.add(k, v)
                return out
        except (aiohttp.ClientConnectionError, FileNotFoundError, ConnectionRefusedError):
            return await handler(request)        # not delivered: serve here (nothing ran in league-core)

    return forward, client
