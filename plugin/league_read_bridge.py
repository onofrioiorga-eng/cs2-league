"""Same-origin GET routes for the independently deployed league read service."""
import asyncio
import re

from aiohttp import ClientError, ClientSession, ClientTimeout, TCPConnector, web


def register(app):
    upstream = 'http://cs-league-reads:6193/cs-league/read/'
    client = None

    async def session(_):
        nonlocal client
        async with ClientSession(timeout=ClientTimeout(total=6), connector=TCPConnector(limit=12, ttl_dns_cache=3)) as client:
            yield

    async def read(request):
        path = request.match_info['path']
        if len(path) > 240 or not re.fullmatch(r'[A-Za-z0-9_-]+(?:[./][A-Za-z0-9_-]+)*', path):
            raise web.HTTPNotFound()
        headers = {name: request.headers[name] for name in ('Authorization', 'X-Manager-Token', 'If-None-Match', 'If-Modified-Since')
                   if name in request.headers}
        try:
            async with client.request(request.method, upstream + path, params=request.query, headers=headers, allow_redirects=False) as result:
                metadata = {name: result.headers[name] for name in ('Content-Type', 'ETag', 'Last-Modified') if name in result.headers}
                return web.Response(status=result.status, headers=metadata, body=await result.read())
        except (ClientError, asyncio.TimeoutError):
            raise web.HTTPServiceUnavailable(text='数据服务暂时不可用，请稍后重试。')

    app.cleanup_ctx.append(session)
    app.router.add_get('/cs-league/read/{path:.+}', read)
