"""league-core worker ops for the PGL Singapore Major service (6194) and the league read service's standings index (6193).

Loaded by league_worker.py when LEAGUE_CORE_MAJOR_SRC or LEAGUE_CORE_READS_SRC is set (engine `_major`).  The deployed
release code runs here unchanged and only here (single code copy):
  LEAGUE_CORE_MAJOR_SRC = the league-major release (service.py, wallet.py, major_betting.py, major_prices.py, major.js/css)
  LEAGUE_CORE_READS_SRC = the league-reads release (tourney_players.py; match_insights comes from the plugin)
Every SQL statement goes over the bridge into league-core's connection and transaction.  Login checks
(MatchStore.group_auth / _auth / _member), accounts (LeagueStore._account: starter coach, legacy inventory), funds,
money(), RAKE / MIN_STAKE / MAX_STAKE are the plugin's, from the copy loaded in this worker: the same code as 6190, and
replaced together with it when AstrBot reloads the plugin (league-core-web-reload).

Ops:
  major_http {method, path, headers, body, remote, tx}: one request to league-major's own aiohttp application
      (service.application(..., poll=False)): routes, status codes, error texts, headers and static files as the service.
      tx "outer": league-core holds BEGIN IMMEDIATE around the request (POST), the service's BEGIN IMMEDIATE is a savepoint.
  major_sync {stage, rows, tx: "outer"}: MajorBook.sync (parse_stage + apply_stage + settle) of one PGL response.
  major_seed {}: MajorBook.seed_due (system pools); session mode (its own BEGIN IMMEDIATE, as written) -> seconds to wait.
  major_complete {}: MajorBook.complete -> bool (all 107 series resolved: polling stops).
  reads_summarize {state}: tourney_players.summarize of one cs_matches.state -> the cs_tourney_player_stats.stats text,
      serialised exactly as tourney_players.save does (no SQL: the cache database is league-core's).
"""
import asyncio
import json
import os
import sys
import traceback
import types
from pathlib import Path


def _package(name, src):
    """A namespace package `name` rooted at `src` (the releases have no __init__.py; the services ran as -m name.service)."""
    pkg = sys.modules.get(name)
    if pkg is None:
        pkg = types.ModuleType(name)
        pkg.__path__ = [str(src)]
        pkg.__package__ = name
        sys.modules[name] = pkg
    return pkg


def install(W):
    """W = the league_worker module (bridge, MODE, _Connect, STATE, PLUGIN, enc/dec, _file_response)."""
    S = {'app': None, 'book': None, 'loop': None, 'tp': None}
    test = None
    if os.environ.get('LRD_MAJOR_TEST') == '1':
        import lrd_major_test as test   # tests only (never set in production): fixed clock, pause point for kill tests
        test.install()

    def build():
        if S['app'] is not None:
            return
        _package('standalone', Path(os.environ['LEAGUE_CORE_MAJOR_SRC']))
        from standalone import service, major_betting, wallet
        if test:
            test.patch(wallet, major_betting)
        S['loop'] = asyncio.new_event_loop()
        saved = dict(W.MODE)
        W.MODE['session'], W.MODE['cmd'] = True, None      # the constructors' CREATE TABLE IF NOT EXISTS scripts
        try:
            # as service.__main__: WalletAccounts(/league, players.json); its connect() is league-core's connection
            accounts = service.WalletAccounts(W.STATE, W.PLUGIN / 'players.json')
            accounts.connect = W._Connect
            app = service.application(accounts, poll=False)    # the poll / seed tasks are league-core's (majorsvc.rs)
            book = major_betting.MajorBook(wallet.Wallet(accounts))
        finally:
            W.MODE.update(saved)
        S.update(app=app, book=book)

    def mode(tx):
        if tx == 'outer':
            W.MODE['session'], W.MODE['cmd'] = False, 'outer'
        else:
            W.MODE['session'], W.MODE['cmd'] = True, None

    def op_major_http(req):
        from aiohttp import web as _web
        from aiohttp.test_utils import make_mocked_request
        from aiohttp.streams import StreamReader
        from multidict import CIMultiDict
        from unittest import mock
        build()
        mode(req.get('tx'))
        try:
            app, loop = S['app'], S['loop']
            headers = CIMultiDict((k, v) for k, v in req.get('headers') or [])
            body = W.dec(req['body']) if req.get('body') else b''
            transport = mock.Mock()
            transport.get_extra_info.side_effect = lambda k, d=None: (req.get('remote') or '127.0.0.1', 0) if k == 'peername' else d
            proto = mock.Mock(); proto._reading_paused = False
            payload = StreamReader(proto, 2 ** 16, loop=loop)
            if body:
                payload.feed_data(body)
            payload.feed_eof()
            request = make_mocked_request(req['method'], req['path'], headers=headers, app=app, transport=transport,
                                          payload=payload, client_max_size=app._client_max_size)
            try:
                resp = loop.run_until_complete(app._handle(request))
            except _web.HTTPException as exc:
                resp = exc                      # aiohttp's request handler sends a raised HTTPException as the response
            except Exception:
                sys.stderr.write(f"major {req['method']} {req['path']}: " + traceback.format_exc())
                return {'status': 500, 'headers': [['Content-Type', 'text/plain; charset=utf-8']],
                        'body': W.enc(b'500 Internal Server Error\n\nServer got itself in trouble')}
            if isinstance(resp, _web.FileResponse):
                out = W._file_response(resp, headers)
                if out['status'] == 304:      # aiohttp's 304 (_not_modified) has no Accept-Ranges
                    out['headers'] = [h for h in out['headers'] if h[0].lower() != 'accept-ranges']
                return out
            b = resp.body
            if b is None:
                b = b''
            elif not isinstance(b, (bytes, bytearray)):
                b = getattr(b, '_value', b'')
            return {'status': resp.status, 'headers': [[k, v] for k, v in resp.headers.items() if k.lower() != 'content-length'],
                    'body': W.enc(bytes(b))}
        finally:
            W.MODE['session'], W.MODE['cmd'] = False, None

    def op_major_sync(req):
        build()
        mode(req.get('tx', 'outer'))
        try:
            S['book'].sync(int(req['stage']), req['rows'])
            return {'stage': int(req['stage'])}
        finally:
            W.MODE['session'], W.MODE['cmd'] = False, None

    def op_major_seed(req):
        build()
        mode(req.get('tx', 'session'))
        try:
            return {'wait': S['book'].seed_due()}
        finally:
            W.MODE['session'], W.MODE['cmd'] = False, None

    def op_major_complete(req):
        build()
        mode('session')
        try:
            return {'complete': bool(S['book'].complete())}
        finally:
            W.MODE['session'], W.MODE['cmd'] = False, None

    def op_reads_summarize(req):
        if S['tp'] is None:
            _package('reads', Path(os.environ['LEAGUE_CORE_READS_SRC']))
            # one copy of the rating rules: the plugin's match_insights (the release's copy is byte-identical, 2026-11-27)
            from astrbot_plugin_daily_player import match_insights
            sys.modules['reads.match_insights'] = match_insights
            from reads import tourney_players
            S['tp'] = tourney_players
        rows = S['tp'].summarize(json.loads(req['state']))
        return {'stats': json.dumps(rows, ensure_ascii=False, separators=(',', ':'))}

    ops = {}
    if os.environ.get('LEAGUE_CORE_MAJOR_SRC'):
        ops.update(major_http=op_major_http, major_sync=op_major_sync, major_seed=op_major_seed, major_complete=op_major_complete)
    if os.environ.get('LEAGUE_CORE_READS_SRC'):
        ops['reads_summarize'] = op_reads_summarize
    return ops
