"""DRAFT (task B, not deployed): the wrapper put under each command handler of main.py (main-adapter.real.diff).

    @filter.regex(...)
    @forwarded
    async def dream_command(self, event): ...        # body unchanged: the fallback, and what league-core runs

The league-core worker loads the same main.py and calls `wrapper.__lr_local__` (the original body), never the
wrapper.  Rules for falling back to the local body: see league_qq_bridge.py."""
import asyncio, functools, sys
from astrbot.api import logger
from . import league_qq_bridge as bridge


def forwarded(fn):
    name = fn.__name__

    @functools.wraps(fn)
    async def wrapper(self, event, *args, **kw):
        state = sys.modules[fn.__module__].STATE          # main.STATE, read at call time
        info = bridge.event_info(event)
        key = bridge.dedupe_key(info)
        resp = None
        if bridge.alive(state):
            try:
                resp = await bridge.post(state, {'handler': name, 'event': info, 'admins': bridge.admins(self.context),
                                                 'dedupe_key': key})
            except bridge.NotDelivered as exc:            # not received or rolled back: safe to run here
                logger.warning('QQ 指令转发 league-core 失败（%s），改由本地执行：%s', exc, name)
            except Exception as exc:                      # delivered, no answer: it may have been committed
                logger.error('QQ 指令转发 league-core 结果未知（%s）：%s %r', type(exc).__name__, name, info['text'][:60])
                event.stop_event()
                yield event.plain_result(bridge.UNKNOWN_REPLY)
                return
        if resp is None:                                  # league-core down: the original handler, as before
            if key and bridge.enabled(state) and not await asyncio.to_thread(bridge.claim_local, self.store, key):
                logger.warning('QQ 指令 %s 已由 league-core 处理，本地不再执行', key)
                event.stop_event()
                return
            async for r in fn(self, event, *args, **kw):
                yield r
            return
        if resp.get('duplicate'):
            logger.info('QQ 指令 %s 是重复消息（%s 已处理），按已存的回复发送', key, resp.get('owner'))
        if resp.get('stopped'):
            event.stop_event()
        if resp.get('exception'):
            logger.error('QQ 指令 %s 在 league-core 出错：%s', name, resp['exception'].get('message'))
        for reply in resp.get('replies', []):
            yield event.chain_result(bridge.components(reply, state))
        for text in resp.get('prefetch', []):            # #战队 / #挑战战队: warm the photo cache (needs network)
            self.prefetch_team_photos(text)

    wrapper.__lr_local__ = fn
    return wrapper
