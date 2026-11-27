"""QQ command channel, worker side (task B): fake AstrBot event / context for main.py's command handlers.

league-core sends {"op": "qq_command", "handler": <main.Main method name>, "event": {...}}; the worker builds the
event below, runs the plugin's own handler (an async generator) and returns what it would have sent, serialised:
nothing is sent from here.  The same FakeEvent and serialiser are used by the original-path test driver with the
real astrbot package, so both paths go through one piece of code.

event fields (all strings unless noted; only `text` and `uid` are required):
  gid          group number, '' for a private chat          uid        sender QQ number
  nickname     sender nickname (event.get_sender_name())   card       group card (raw_message.sender.card)
  role         'owner' | 'admin' | 'member' (raw_message.sender.role)
  text         event.message_str                           at         list of @-mentioned QQ numbers, in order
  self_id      the bot's QQ number                          message_id event id (message_obj.message_id)
"""
import asyncio, base64, hashlib, logging, sys, types
from pathlib import Path


# ------------------------------------------------------------------ minimal astrbot.api (worker only)
class Plain:
    type = 'Plain'
    def __init__(self, text, convert=True, **kw):
        self.text = text


class At:
    type = 'At'
    def __init__(self, qq, name='', **kw):
        self.qq, self.name = qq, name


class Image:
    type = 'Image'
    def __init__(self, file=None, path=None, data=None, url=None, **kw):
        self.file, self.path, self.data, self.url = file, path, data, url
    @classmethod
    def fromFileSystem(cls, path, **kw):
        return cls(file='file:///' + str(Path(path).resolve()).lstrip('/'), path=str(path))
    @classmethod
    def fromBytes(cls, data, **kw):
        return cls(file='base64://' + base64.b64encode(data).decode(), data=bytes(data))
    @classmethod
    def fromBase64(cls, b64, **kw):
        return cls(file='base64://' + b64, data=base64.b64decode(b64))
    @classmethod
    def fromURL(cls, url, **kw):
        return cls(file=url, url=url)


class MessageEventResult:
    def __init__(self, chain=None):
        self.chain = list(chain or [])
        self.stopped = False
    def message(self, text):
        self.chain.append(Plain(text)); return self
    def stop_event(self):
        self.stopped = True; return self


class _Filter:
    """@filter.regex(...) etc.: the routing stays in AstrBot (the adapter names the handler), so the decorators
    only record the pattern."""
    def __getattr__(self, name):
        def deco_factory(*args, **kw):
            def deco(fn):
                fn.__lr_filter__ = (name, args)
                return fn
            return deco
        return deco_factory


class Star:
    def __init__(self, context=None, config=None):
        self.context = context


class AstrMessageEvent:   # only the type annotation of the handlers uses it
    pass


def install_stubs():
    """Put the astrbot.api names main.py imports into sys.modules (the worker never loads AstrBot itself)."""
    if 'astrbot.api' in sys.modules and not getattr(sys.modules['astrbot.api'], '__lr_stub__', False):
        return False                      # the real package is already loaded (original-path driver)
    mods = {name: types.ModuleType(name) for name in
            ('astrbot', 'astrbot.api', 'astrbot.api.event', 'astrbot.api.message_components', 'astrbot.api.star')}
    mods['astrbot.api'].__lr_stub__ = True
    mods['astrbot.api'].logger = logging.getLogger('astrbot')
    mods['astrbot.api.event'].AstrMessageEvent = AstrMessageEvent
    mods['astrbot.api.event'].MessageEventResult = MessageEventResult
    mods['astrbot.api.event'].filter = _Filter()
    for c in (Plain, At, Image):
        setattr(mods['astrbot.api.message_components'], c.__name__, c)
    mods['astrbot.api.star'].Star = Star
    mods['astrbot'].api = mods['astrbot.api']
    sys.modules.update(mods)
    return True


# ------------------------------------------------------------------ the event
class FakeEvent:
    """The parts of AstrMessageEvent main.py's handlers use.  `result_cls` / `components`: the stubs above in the
    worker, the real astrbot classes in the original-path driver."""
    def __init__(self, info, result_cls=MessageEventResult, at_cls=At, plain_cls=Plain):
        self.info = dict(info)
        self.message_str = info['text']
        self._result_cls = result_cls
        self.stopped = False
        uid = str(info['uid'])
        sender = {'user_id': int(uid) if uid.isdigit() else uid, 'nickname': info.get('nickname') or '',
                  'card': info.get('card') or '', 'role': info.get('role') or 'member'}
        message = [at_cls(qq=q) for q in info.get('at') or []] + [plain_cls(info['text'])]
        self.message_obj = types.SimpleNamespace(
            raw_message={'sender': sender, 'message_id': info.get('message_id') or '', 'group_id': info.get('gid') or ''},
            message=message, message_id=info.get('message_id') or '', group_id=info.get('gid') or '',
            self_id=info.get('self_id') or '', sender=types.SimpleNamespace(user_id=uid, nickname=sender['nickname']))

    def get_group_id(self):
        return self.info.get('gid') or ''
    def get_sender_id(self):
        return str(self.info['uid'])
    def get_sender_name(self):
        return self.info.get('nickname') or ''
    def get_self_id(self):
        return str(self.info.get('self_id') or '')
    def get_messages(self):
        return self.message_obj.message
    def stop_event(self):
        self.stopped = True
    def plain_result(self, text):
        return self._result_cls().message(text)
    def chain_result(self, chain):
        r = self._result_cls()
        r.chain = chain
        return r


# ------------------------------------------------------------------ serialised replies
def segment(c, with_bytes=True, state=None):
    kind = getattr(c, 'type', None)
    kind = getattr(kind, 'name', kind) or type(c).__name__
    if kind == 'Plain':
        return {'type': 'text', 'text': c.text}
    if kind == 'At':
        return {'type': 'at', 'qq': str(c.qq)}
    if kind == 'Image':
        data, path = getattr(c, 'data', None), getattr(c, 'path', None)
        f = getattr(c, 'file', None) or ''
        if data is None and not path and f.startswith('file://'):
            path = f[len('file://'):]
        if data is None and f.startswith('base64://'):
            data = base64.b64decode(f[len('base64://'):])
        if data is None and path:
            data = Path(path).read_bytes()
        seg = {'type': 'image', 'sha256': hashlib.sha256(data).hexdigest() if data is not None else None,
               'size': len(data) if data is not None else None}
        if path:
            seg['path'] = str(path)
            if state is not None:
                try:
                    seg['state_rel'] = str(Path(path).resolve().relative_to(Path(state).resolve()))
                except ValueError:
                    pass
        if with_bytes and data is not None:
            seg['b64'] = base64.b64encode(data).decode()
        if getattr(c, 'url', None):
            seg['url'] = c.url
        return seg
    return {'type': 'unknown', 'class': type(c).__name__, 'repr': repr(c)[:200]}


def serialise(result, with_bytes=True, state=None):
    chain = getattr(result, 'chain', None) or []
    return [segment(c, with_bytes, state) for c in chain]


async def run_handler(bot, handler, event, with_bytes=True, state=None):
    """Run one handler of main.Main to the end: the replies it yields, in order.  An exception escaping the
    handler (AstrBot would log it and send nothing more) is returned beside the replies made so far."""
    replies, error = [], None
    try:
        meth = getattr(type(bot), handler)
        meth = getattr(meth, '__lr_local__', meth)     # the adapter's @forwarded wrapper -> the plugin's own code
        gen = meth(bot, event)
        async for r in gen:
            if r is not None:
                replies.append(serialise(r, with_bytes, state))
    except Exception as exc:          # noqa: BLE001 - reported to league-core / the adapter
        import traceback
        error = {'type': type(exc).__name__, 'message': str(exc), 'trace': traceback.format_exc()[-1500:]}
    return {'replies': replies, 'stopped': event.stopped, 'exception': error}


async def run_handler_wrapped(bot, handler, event, with_bytes=True, state=None):
    """As run_handler, but through the adapter wrapper as AstrBot calls it (tests of the adapter)."""
    replies, error = [], None
    try:
        async for r in getattr(bot, handler)(event):
            if r is not None:
                replies.append(serialise(r, with_bytes, state))
    except Exception as exc:          # noqa: BLE001
        import traceback
        error = {'type': type(exc).__name__, 'message': str(exc), 'trace': traceback.format_exc()[-1500:]}
    return {'replies': replies, 'stopped': event.stopped, 'exception': error}


# main.Main methods that are QQ command entry points (the @filter handlers), with the filter each is registered by
HANDLERS = ('match_command', 'tourney_command', 'bet_command', 'team_profile_command', 'anti_alt_command',
            'radar_command', 'dream_command', 'assign_position', 'today_player', 'daily_player')
