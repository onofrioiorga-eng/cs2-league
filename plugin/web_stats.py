"""6190 access statistics (2026-11-26, league-core migration planning): requests per minute by route template,
method and status, with total and maximum latency.  Route templates only (e.g. /cs-league/betting/{gid}): no group
ids, tokens, IPs or bodies are recorded.  Files: <state>/web-stats/YYYYMMDD.jsonl, one JSON object per row."""
import asyncio
import json
import os
import time
from collections import defaultdict
from pathlib import Path

from aiohttp import web

INTERVAL = float(os.environ.get('LEAGUE_WEB_STATS_INTERVAL', '60'))


def _append(path, text):
    with open(path, 'a', encoding='utf-8') as fh:
        fh.write(text)


def install(state):
    """(middleware, cleanup_ctx) for web.Application; the middleware never changes a response."""
    out = Path(state) / 'web-stats'
    rows = defaultdict(lambda: [0, 0.0, 0.0])

    @web.middleware
    async def stats(request, handler):
        if os.environ.get('LEAGUE_CORE_IN_WORKER') == '1':
            return await handler(request)          # counted once, by AstrBot's front
        started = time.monotonic()
        status = 500
        try:
            response = await handler(request)
            status = response.status
            return response
        except web.HTTPException as exc:
            status = exc.status
            raise
        finally:
            try:
                route = request.match_info.route
                resource = getattr(route, 'resource', None)
                name = resource.canonical if resource is not None else 'unmatched'
                kind = request.match_info.get('kind')
                if kind and '{kind}' in name and len(kind) <= 24 and kind.replace('-', '').isalnum():
                    name = name.replace('{kind}', kind)   # the fixed action name (view / action / draw ...), not an id
                ms = (time.monotonic() - started) * 1000
                row = rows[(name, request.method, status)]
                row[0] += 1
                row[1] += ms
                row[2] = max(row[2], ms)
            except Exception:
                pass

    async def flusher(app):
        async def loop():
            while True:
                await asyncio.sleep(INTERVAL)
                if not rows:
                    continue
                batch = dict(rows)
                rows.clear()
                now = time.time()
                text = ''.join(json.dumps({'t': round(now), 'route': r, 'method': m, 'status': s, 'n': v[0],
                                           'ms': round(v[1], 1), 'max': round(v[2], 1)}, ensure_ascii=False) + '\n'
                               for (r, m, s), v in batch.items())
                try:
                    out.mkdir(exist_ok=True)
                    await asyncio.to_thread(_append, out / (time.strftime('%Y%m%d', time.localtime(now)) + '.jsonl'), text)
                except Exception:
                    pass
        task = asyncio.create_task(loop())
        yield
        task.cancel()

    return stats, flusher
