"""Thin AstrBot adapter (single writer, final shape; DRAFT 2026-11-27, NOT deployed, NOT tested).
league-core holds all game logic and is the only writer.  This plugin only:
  - forwards the 10 command entry points (same regexes as the full plugin) to league-core over the unix socket;
  - sends league_core_outbox rows (pictures rendered by league-core) and reports delivery through league-core's API;
  - offers AstrBot-only capabilities to league-core (LLM provider, QQ group / member lists): astrbot_capabilities.py.
No store, no database connection, no fallback: when league-core is down, commands answer that the service is
unavailable (the full plugin with its local fallback stays the rollback).  6190 is served by league-core directly."""
import asyncio
import base64
import logging
from pathlib import Path

import aiohttp
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.star import Context, Star

from . import league_qq_bridge as bridge

logger = logging.getLogger(__name__)
STATE = Path('/AstrBot/data/plugin_data/daily_player')
SOCKET = STATE / 'league-core-web.sock'
ASSIGNMENT_PATTERN = '(?i)^(?:#梦之队\\s+.+|(?:igl|指挥|awper|awp|狙击手|狙击|主狙|entry|突破手|突破|lurker|自由人|lurking|断后|support|辅助)\\s*[:：]\\s*[^\\n]+|[^\\n:：]+\\s*[:：]\\s*(?:igl|指挥|awper|awp|狙击手|狙击|主狙|entry|突破手|突破|lurker|自由人|lurking|断后|support|辅助)(?:\\s*[,，;；\\n].*)?)\\s*$'   # dream_team.ASSIGNMENT_PATTERN (generated)


class Main(Star):
    def __init__(self, context: Context):
        super().__init__(context)
        self.tasks = []
        self.capabilities = None

    async def initialize(self):
        from . import astrbot_capabilities
        self.capabilities = await astrbot_capabilities.start(self.context, STATE)
        self.tasks.append(asyncio.create_task(self.run_outbox()))

    async def terminate(self):
        for t in self.tasks:
            t.cancel()
        if self.capabilities:
            await self.capabilities.cleanup()

    async def _forward(self, name, event):
        info = bridge.event_info(event)
        try:
            resp = await bridge.post(STATE, {'handler': name, 'event': info, 'admins': bridge.admins(self.context),
                                             'dedupe_key': bridge.dedupe_key(info)})
        except Exception as exc:
            logger.error('league-core 不可用（%s）：%s', type(exc).__name__, name)
            event.stop_event()
            yield event.plain_result('联赛服务暂时不可用，请稍后再试。')
            return
        if resp.get('stopped'):
            event.stop_event()
        for reply in resp.get('replies', []):
            yield event.chain_result(bridge.components(reply, STATE))

    @filter.regex(r'^#(?:训练赛|挑战战队|战队列表|战队|战队模拟|战队模拟赛|模拟战队|挑战|友谊赛|青训友谊赛|接受挑战|拒绝挑战|取消挑战|比赛|比赛网页|对局帮助|禁图|选图|选边|战术|经济|道具|准备|托管|默认托管|自动应战|暂停|认输|战绩|排行榜|网页登录)(?:\s.*)?$')
    async def match_command(self, event: AstrMessageEvent):
        async for r in self._forward('match_command', event):
            yield r

    @filter.regex(r'^#(?:赛事|赛事帮助|报名|退赛|赛程|对阵|赛事积分)(?:\s.*)?$')
    async def tourney_command(self, event: AstrMessageEvent):
        async for r in self._forward('tourney_command', event):
            yield r

    @filter.regex(r'^#(?:竞猜|竞猜帮助|押注|下注|我的竞猜|竞猜榜)(?:\s.*)?$')
    async def bet_command(self, event: AstrMessageEvent):
        async for r in self._forward('bet_command', event):
            yield r

    @filter.regex(r'^#(?:队名|队徽|重置队徽)(?:\s.*)?$')
    async def team_profile_command(self, event: AstrMessageEvent):
        async for r in self._forward('team_profile_command', event):
            yield r

    @filter.regex(r'^#(?:小号名单|冻结交易|解冻交易)(?:\s.*)?$')
    async def anti_alt_command(self, event: AstrMessageEvent):
        async for r in self._forward('anti_alt_command', event):
            yield r

    @filter.regex(r'^#选手雷达(?:\s.*)?$')
    async def radar_command(self, event: AstrMessageEvent):
        async for r in self._forward('radar_command', event):
            yield r

    @filter.regex(r'^#(?:梦之队|我的梦之队|我的选手|联赛网页|群库存|资产网页|联赛帮助|拍卖帮助|资金|市场|拍卖市场|我的报价|换卡|我的换卡|接受换卡|拒绝换卡|撤回换卡|挂牌|出价|还价|回价|接受回价|拒绝回价|撤回回价|拒绝报价|接受报价|撤回报价|取消挂牌|求购|求购市场|求购列表|出售|取消求购|选手介绍|教练|教练介绍|卡池|爆率|卡池爆率|汰换合同|汰换|分解|买断)(?:\s.*)?$')
    async def dream_command(self, event: AstrMessageEvent):
        async for r in self._forward('dream_command', event):
            yield r

    @filter.regex(ASSIGNMENT_PATTERN)
    async def assign_position(self, event: AstrMessageEvent):
        async for r in self._forward('assign_position', event):
            yield r

    @filter.regex(r'^#(?:cs今日选手|CS今日选手|今日选手)\s*$')
    async def today_player(self, event: AstrMessageEvent):
        async for r in self._forward('today_player', event):
            yield r

    @filter.regex(r'^#(?:抽卡|抽卡网页)\s*$')
    async def daily_player(self, event: AstrMessageEvent):
        async for r in self._forward('daily_player', event):
            yield r

    # ---------------------------------------------------------------- outbox (rows and delivery through league-core)
    async def run_outbox(self):
        connector = aiohttp.UnixConnector(path=str(SOCKET))
        async with aiohttp.ClientSession(connector=connector, timeout=aiohttp.ClientTimeout(total=30)) as s:
            while True:
                try:
                    async with s.get('http://league-core/outbox/pending') as r:
                        rows = (await r.json())['rows'] if r.status == 200 else []
                    for row in rows:
                        sent = False
                        if row.get('image'):
                            try:
                                data = base64.b64encode(Path(row['image']).read_bytes()).decode()
                                sent = await self.send_group(row['gid'], [{'type': 'image', 'data': {'file': 'base64://' + data}},
                                                                         {'type': 'text', 'data': {'text': row.get('short') or row['text']}}])
                            except OSError:
                                sent = False
                        if not sent:
                            sent = await self.send_group(row['gid'], row['text'])
                        async with s.post('http://league-core/outbox/done', json={'id': row['id'], 'delivered': bool(sent)}) as r:
                            await r.read()
                except Exception:
                    logger.exception('league-core 播报发送失败，将重试')
                await asyncio.sleep(3)

    async def send_group(self, gid, message):
        if isinstance(message, str):
            message = [{'type': 'text', 'data': {'text': message}}]
        for platform in self.context.platform_manager.platform_insts:
            if not hasattr(platform, 'get_client'):
                continue
            try:
                client = platform.get_client()
                if hasattr(client, 'call_action'):
                    await asyncio.wait_for(client.call_action('send_group_msg', group_id=int(gid), message=message), 20)
                    return True
            except Exception as exc:
                logger.warning('播报发送失败（群%s）：%s', gid, type(exc).__name__)
        return False
