import asyncio
import json
from pathlib import Path

from aiohttp import web
from astrbot_plugin_daily_player.league import LeagueStore
from astrbot_plugin_daily_player.matches import MatchStore

from .major_betting import MajorBook
from .wallet import Wallet


class WalletAccounts(LeagueStore):
    """Use the existing league account methods without running the game startup migrations."""
    def __init__(self, state, catalog):
        self.state = state
        self.path = state / 'dream_team.db'
        if not self.path.is_file():
            raise RuntimeError('League wallet database is missing')
        self.by_id = {p['id']:p for p in json.loads(catalog.read_bytes())}


class Sessions:
    group_auth = MatchStore.group_auth
    _auth = MatchStore._auth
    _member = MatchStore._member


def application(league, *, poll=True):
    book = MajorBook(Wallet(league))
    sessions = Sessions()
    assets = Path(__file__).resolve().parent
    app = web.Application(client_max_size=4096)
    if poll:
        app.cleanup_ctx.append(book.lifecycle)

    def execute(gid, token, manager, submit, body):
        with league.connect() as db:
            db.execute('BEGIN IMMEDIATE' if submit else 'BEGIN')
            try:
                sessions.group_auth(db, gid, token)
            except PermissionError as exc:
                raise web.HTTPForbidden(text=str(exc))
            try:
                uid = sessions._auth(db, gid, manager) if manager else None
            except (PermissionError, ValueError) as exc:
                raise web.HTTPUnauthorized(text=str(exc))
            if submit and not uid:
                raise web.HTTPUnauthorized(text='请先登录经理账号。')
            try:
                return book.web_place(db,gid,uid,body) if submit else book.web_view(db,gid,uid)
            except ValueError as exc:
                raise web.HTTPBadRequest(text=str(exc))

    async def api(request):
        bearer = request.headers.get('Authorization','')
        token = bearer[7:] if bearer.startswith('Bearer ') else ''
        manager = request.headers.get('X-Manager-Token','')
        if not token or len(token)>100 or not token.isascii():
            raise web.HTTPForbidden(text='请从本群联赛链接进入。')
        if manager and (len(manager)>100 or not manager.isascii()):
            raise web.HTTPUnauthorized(text='请重新登录经理账号。')
        submit = request.method=='POST'
        body = None
        if submit:
            try:
                body = await request.json()
            except (ValueError, UnicodeError):
                raise web.HTTPBadRequest(text='注单格式无效。')
            if not isinstance(body,dict):
                raise web.HTTPBadRequest(text='注单格式无效。')
        data = await asyncio.to_thread(execute,request.match_info['gid'],token,manager,submit,body)
        return web.json_response(data,headers={'Cache-Control':'no-store','X-Content-Type-Options':'nosniff'})

    async def asset(request):
        return web.FileResponse(assets / Path(request.path).name,headers={'Cache-Control':'no-cache','X-Content-Type-Options':'nosniff'})

    app.router.add_get('/cs-league/major/{gid:[0-9]+}',api)
    app.router.add_post('/cs-league/major/{gid:[0-9]+}',api)
    app.router.add_get('/cs-league/static/major.js',asset)
    app.router.add_get('/cs-league/static/major.css',asset)
    return app


if __name__=='__main__':
    accounts = WalletAccounts(Path('/league'), Path('/plugins/astrbot_plugin_daily_player/players.json'))
    web.run_app(application(accounts),host='0.0.0.0',port=6194,access_log=None)
