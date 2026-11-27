"""AstrBot-only capabilities for league-core (single writer, 2026-11-27).  league-core runs the plugin's background
jobs (VAC, member sync, ...) itself; what only AstrBot has is asked here, over a unix socket in the state directory:
  POST /llm      {"model", "system", "prompt", "timeout"} -> {"text"}       (AstrBot provider by id)
  GET  /groups                                           -> {"groups": [...]} (OneBot get_group_list)
  GET  /members?gid=N                                    -> {"members": [...]} (OneBot get_group_member_list)
No database access and no game logic here."""
import asyncio
import os
from pathlib import Path

from aiohttp import web

SOCKET = 'astrbot-adapter.sock'


def _client(context):
    for platform in context.platform_manager.platform_insts:
        if hasattr(platform, 'get_client'):
            client = platform.get_client()
            if hasattr(client, 'call_action'):
                return client
    raise web.HTTPServiceUnavailable(text='no QQ client')


async def start(context, state):
    """Start the socket server; returns the runner (cleanup() on terminate)."""
    async def llm(request):
        q = await request.json()
        provider = context.get_provider_by_id(q['model'])
        if provider is None:
            raise web.HTTPNotFound(text=f"no provider {q['model']}")
        resp = await asyncio.wait_for(provider.text_chat(prompt=q['prompt'], system_prompt=q['system']), float(q.get('timeout') or 180))
        return web.json_response({'text': resp.completion_text})

    async def groups(request):
        rows = await asyncio.wait_for(_client(context).call_action('get_group_list'), 15)
        return web.json_response({'groups': rows if isinstance(rows, list) else []})

    async def members(request):
        gid = request.query.get('gid', '')
        if not gid.isdigit():
            raise web.HTTPBadRequest()
        rows = await asyncio.wait_for(_client(context).call_action('get_group_member_list', group_id=int(gid)), 20)
        return web.json_response({'members': rows if isinstance(rows, list) else []})

    app = web.Application(client_max_size=1 << 20)
    app.router.add_post('/llm', llm)
    app.router.add_get('/groups', groups)
    app.router.add_get('/members', members)
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    path = Path(state) / SOCKET
    try:
        path.unlink()
    except OSError:
        pass
    await web.UnixSite(runner, str(path)).start()
    os.chmod(path, 0o660)
    return runner
