import asyncio
import base64
import secrets
import json
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from PIL import Image, ImageDraw, ImageFont
from astrbot.api import logger
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.message_components import At, Plain, Image as ImageComponent
from astrbot.api.star import Star
from .dream_team import TeamStore, ASSIGNMENT_PATTERN, RateLimited
from .radar import render_radar
from . import player_radar, player_photos, mod_players, world_teams
from .league import LeagueStore, money, PUBLIC_URL
from . import gacha_web
from . import economy as eco
from . import teams as team_profiles
from .team_card import render_lineup
from . import tourney_card
from . import card_overrides
from . import academy, departures
from . import trade_digest
from . import maintenance
from . import league_outbox
from .tournaments import TourneyStore, display_text
from .betting import BetStore
from .league_web import start_web
from .matches import MatchStore, QUICK_WORDS, AUTO_WORDS, live_round_workers
from .forwarded import forwarded   # QQ commands -> league-core (task B draft)

ROOT = Path(__file__).parent
ROSTER_HEAD = '你的本群梦之队'   # first line of LeagueStore.roster_group: such replies are sent as the lineup image
ACADEMY_HEAD = '你的本群青训队'
STATE = Path('/AstrBot/data/plugin_data/daily_player')
TZ = ZoneInfo('Asia/Shanghai')
from .radar import FONT, BOLD  # container Noto CJK, system CJK font as fallback
ALT_KIND_ZH = {'pair': '交易', 'drain': '新号转出', 'device': '同设备', 'network': '同网络'}


def anti_alt_reply(store, gid, uid, text, targets):
    """小号反作弊 group commands (2026-11-20, anti_alt.py by the web session), AstrBot admins only:
    #小号名单 / #冻结交易 @某人 [原因] / #解冻交易 @某人.  targets: @-mentioned QQ ids (bot excluded)."""
    if not card_overrides.is_admin(uid):
        return '只有 AstrBot 管理员可以使用小号审核指令。'
    try:
        from . import anti_alt
    except ImportError:
        return '小号审核功能暂未启用。'
    cmd, *rest = text.strip().split(maxsplit=1)
    words = [w for w in ''.join(rest).split() if not w.startswith('@')]
    if not targets:   # QQ id typed instead of an @
        targets = [w for w in words if w.isdigit()]
    reason = ' '.join(w for w in words if w not in targets)
    with store.connect() as db:
        names = {u: (c or n or u) for u, n, c in db.execute('SELECT uid,nickname,card FROM league_members WHERE gid=?', (gid,))}
        nm = lambda u: names.get(u) or u
        if cmd == '#小号名单':
            findings = anti_alt.suspects(db, gid, store.tier)
            rings = anti_alt.clusters(findings)
            in_ring = {k for r in rings for k in r['keys']}
            singles = [f for f in findings if not f['cleared'] and f['key'] not in in_ring]
            if not rings and not singles:
                return '目前没有可疑记录。'
            lines = [f'小号嫌疑：{len(rings)} 个可疑小号簇，{len(singles)} 条单独记录（只列前 10 条；详情、标记已核查在联赛网页的管理面板）']
            for i, r in enumerate(rings[:10], 1):
                others = [u for u in r['uids'] if u != r['main']]
                head = f'疑似大号 {nm(r["main"])}，' if r['main'] else ''
                line = (f'{i}. {head}{len(r["uids"])} 人：' + '、'.join(nm(u) for u in (others if r['main'] else r['uids'])[:6])
                        + ('等' if len(others) > 6 else '') + (f'；转移价值 {anti_alt.money(r["value"])}' if r['value'] else '')
                        + (f'；同设备 {r["devices"]} 处' if r['devices'] else ''))
                if r['frozen']:
                    line += '；已冻结：' + '、'.join(nm(u) for u in r['frozen'])
                lines.append(line)
            for i, f in enumerate(singles[:max(0, 10 - len(rings))], len(rings[:10]) + 1):
                lines.append(f'{i}. [{ALT_KIND_ZH.get(f["kind"], f["kind"])}] ' + '、'.join(nm(u) for u in f['uids'][:6]) + f'：{f["text"]}'
                             + ('（已冻结：' + '、'.join(nm(u) for u in f['frozen']) + '）' if f.get('frozen') else ''))
            lines.append('#冻结交易 @某人 [原因]  ·  #解冻交易 @某人')
            return '\n'.join(lines)
        if len(targets) != 1:
            return f'用法：{cmd} @某人' + (' [原因]' if cmd == '#冻结交易' else '') + '（一次一人，也可以写 QQ 号）'
        who = targets[0]
        if cmd == '#冻结交易':
            anti_alt.freeze(db, gid, who, uid, reason)
            return f'已冻结 {nm(who)} 的转会交易' + (f'（{reason[:80]}）' if reason else '') + '：不能挂牌、出价、求购或成交，撤单不受影响。#解冻交易 @TA 可解除。'
        anti_alt.unfreeze(db, gid, who, uid)
        return f'已解冻 {nm(who)} 的转会交易。'
COUNTRIES = {'Bosnia and Herzegovina': '波黑', 'France': '法国', 'Russia': '俄罗斯',
             'Ukraine': '乌克兰', 'Denmark': '丹麦', 'Sweden': '瑞典', 'Finland': '芬兰',
             'Estonia': '爱沙尼亚', 'Slovakia': '斯洛伐克', 'Norway': '挪威',
             'Lithuania': '立陶宛', 'Romania': '罗马尼亚', 'Israel': '以色列',
             'United Kingdom': '英国', 'Brazil': '巴西', 'Mongolia': '蒙古',
             'Turkey': '土耳其', 'Türkiye': '土耳其', 'China': '中国',
             'Russian Federation': '俄罗斯', 'Hungary': '匈牙利'}


def age_on(birth, today):
    if not birth:
        return None
    born = date.fromisoformat(birth)
    return today.year - born.year - ((today.month, today.day) < (born.month, born.day))


def choose(players):
    return secrets.choice(players)


def draw_text(r):
    p, tier = r['player'], r['tier']
    head = {'S': '★ S 级出货！', 'A': 'A 级选手！'}.get(tier, '')
    cost = '使用抽卡券' if r.get('voucher') else ('免费' if not r['price'] else f'花费 {money(r["price"])}')
    nxt = r['next_price']
    nxt = '今日付费抽已满' if nxt is None else ('下一抽免费' if nxt == 0 else f'下一抽 {money(nxt)}')
    if 'free_left' in r:
        nxt += f'；免费抽剩 {r["free_left"]}/{eco.FREE_CAP} 张' + ('' if r['free_left'] >= eco.FREE_CAP else f'，下一批 {eco.FREE_PER_SLOT} 张 {eco.clock(r["next_free_at"])} 发放')
    if r.get('vouchers_left'):
        nxt += f'，剩余抽卡券 {r["vouchers_left"]} 张'
    lines = [f'{head}【{tier}】{p["name"]}：已加入本群库存，现有 {r["qty"]} 份。',
             f'今日第 {r["drawn"]} 抽（{cost}），{nxt}；距A+保底 {eco.A_PITY - r["since_a"]} 抽，距S保底 {eco.s_pity_remaining(r["since_s"],r["s_pity"])} 抽。']
    if False:  # independent pools: nobody else blocks this card
        lines.append(f'该选手目前由 QQ {r["owner"]} 签约上阵，你已有这张卡，可 #买断 {p["name"]} 位置（违约金 {money(eco.BUYOUT[tier])}），或留作交易/分解。')
    else:
        lines.append(f'用“{p["name"]}：IGL”签约上阵（日薪 {money(eco.SALARY[tier])}）；#卡池 查看爆率，#梦之队 帮助 查看玩法。')
    return '\n'.join(lines)


def render(player, day, state=STATE):
    folder = state / 'cards-daily-v3'
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / f"{day}-{player['id']}.png"
    if target.exists():
        return target
    canvas = Image.new('RGB', (720, 1040), '#141c2a')
    d = ImageDraw.Draw(canvas)
    def text(x, y, value, size, fill='#eef3fa', bold=False, width=624):
        font = ImageFont.truetype(BOLD if bold else FONT, size)
        while d.textlength(value, font=font) > width and size > 15:
            size -= 1
            font = ImageFont.truetype(BOLD if bold else FONT, size)
        d.text((x, y), value, font=font, fill=fill)
    d.rounded_rectangle((30, 30, 690, 1010), radius=26, fill='#202b3d')
    d.rounded_rectangle((52, 54, 61, 100), radius=4, fill='#f2c765')
    text(79, 49, 'CS2 · 今日选手', 32, bold=True)
    text(52, 119, f'{day}  /  我的今日选手', 20, '#aebed2')
    text(52, 168, player['name'], 56, '#f2c765', bold=True)
    text(54, 249, player.get('team') or '战队资料未收录', 30, bold=True)
    country = COUNTRIES.get(player['country'], player['country'])
    age = age_on(player.get('birth_date'), date.fromisoformat(day))
    text(54, 298, country + (f'  ·  {age} 岁' if age is not None else ''), 23, '#c3cfde')
    d.rounded_rectangle((52, 355, 668, 894), radius=18, fill='#2a384d')
    with Image.open(ROOT / player['photo']) as im:
        portrait = im.convert('RGBA')
        portrait.thumbnail((580, 525), Image.Resampling.LANCZOS)
        # Upscale official small portraits to suit the card without cropping faces.
        ratio = min(580 / portrait.width, 525 / portrait.height)
        portrait = portrait.resize((int(portrait.width * ratio), int(portrait.height * ratio)), Image.Resampling.LANCZOS)
        canvas.paste(portrait, ((720 - portrait.width)//2, 894 - portrait.height), portrait)
    text(54, 916, '每人每天一次 · 与抽卡无关 · 明天再来', 22, '#f2c765')
    text(54, 960, f"资料 / 照片：BO3.gg · 资料快照 {player['updated']}", 16, '#aebed2')
    temp = target.with_suffix('.tmp')
    canvas.save(temp, format='PNG')
    temp.replace(target)
    # Keep only the last seven days of rendered cards.
    for old in folder.glob('*.png'):
        if old.name[:10] < (date.fromisoformat(day) - timedelta(days=7)).isoformat():
            old.unlink(missing_ok=True)
    return target


class Main(Star):
    def __init__(self, context):
        super().__init__(context)
        self.players = json.loads((ROOT / 'players.json').read_text(encoding='utf-8'))
        self.lock = asyncio.Lock()
        if not self.players:
            raise ValueError('今日选手资料库为空')
        self.store = LeagueStore(STATE, self.players)
        self.radar_data = json.loads((ROOT / 'radar-data.json').read_text(encoding='utf-8'))
        self.matches = MatchStore(self.store, self.radar_data, round_workers=live_round_workers())
        self.tourneys = TourneyStore(self.store, self.matches)
        self.store.tourneys = self.tourneys
        self.bets = BetStore(self.store, self.tourneys)
        self.tourneys.betting = self.bets
        self.tourney_task = None
        self.match_task = None
        self.web_runner = None
        self.member_task = None
        self.payroll_task = None
        self.vac_task = None
        self.digest_task = None
        self.academy_notice_task = None
        self.draw_link_sent = {}
        self.photo_tasks = set()

    async def initialize(self):
        try:
            # league-core running: its loop never stopped, nothing to shift
            gap, shifted = (0.0, 0) if maintenance.league_core_alive(STATE) else await asyncio.to_thread(self.matches.resume_after_downtime)
            if shifted:
                logger.info('BO3 比赛恢复：停机 %.1f 秒，%d 场进行中比赛的倒计时已顺延', gap, shifted)
        except Exception:
            logger.exception('BO3 比赛倒计时顺延失败，按原倒计时继续')
        self.web_runner = await start_web(self.store, self.players, self.radar_data, ROOT, self.matches, photo_state=STATE)
        self.member_task = asyncio.create_task(self.sync_group_members())
        self.match_task = asyncio.create_task(self.run_matches())
        self.payroll_task = asyncio.create_task(self.run_payroll())
        self.tourney_task = asyncio.create_task(self.run_tourneys())
        self.vac_task = asyncio.create_task(self.run_vac())
        self.digest_task = asyncio.create_task(self.run_trade_digest())
        self.academy_notice_task = asyncio.create_task(self.run_academy_notices())
        self.outbox_task = asyncio.create_task(self.run_outbox())
        try:   # AstrBot-only capabilities for league-core's background jobs (unix socket in the state directory)
            from . import astrbot_capabilities
            self.capabilities = await astrbot_capabilities.start(self.context, STATE)
        except Exception:
            self.capabilities = None
            logger.exception('league-core 能力接口启动失败')

    async def run_tourneys(self):
        """Tournament scheduler: opens signups, starts events and plays one round every ROUND_GAP; posts to the group."""
        await asyncio.sleep(20)
        owner = None
        while True:
            try:
                # league-core runs the tournaments while alive (its announcements arrive via run_outbox)
                now_owner = 'league-core' if maintenance.league_core_tourneys_alive(STATE) else 'astrbot'
                if now_owner != owner:
                    logger.info('赛事推进由 %s 负责', now_owner)
                    owner = now_owner
                notes = await asyncio.to_thread(self.tourneys.tick) if now_owner == 'astrbot' else []
                notes += gacha_web.drain()
                for gid, text in notes:
                    if getattr(text, 'card', None) and await self.send_tourney_card(gid, text):
                        continue
                    await self.send_group(gid, str(text))
            except Exception:
                logger.exception('赛事推进失败，将重试')
            await asyncio.sleep(30)

    async def run_outbox(self):
        """Announcements written by league-core (league_outbox.py): sent in order, each once, as run_tourneys does."""
        try:
            await asyncio.to_thread(league_outbox.ensure, self.store)
        except Exception:
            logger.exception('league-core 发件箱建表失败')
        while True:
            try:
                for rid, gid, note in await asyncio.to_thread(league_outbox.pending, self.store):
                    if getattr(note, 'card', None) and await self.send_tourney_card(gid, note):
                        sent = True
                    else:
                        sent = await self.send_group(gid, str(note))
                    await asyncio.to_thread(league_outbox.done, self.store, rid, sent)
            except Exception:
                logger.exception('league-core 播报发送失败，将重试')
            await asyncio.sleep(3)

    async def run_academy_notices(self):
        while True:
            try:
                if maintenance.league_core_jobs_alive(STATE):
                    await asyncio.sleep(15); continue           # league-core moves them to the outbox
                notices = await asyncio.to_thread(academy.pending_disband_notices, self.store)
                for notice_id, gid, message in notices:
                    sent = await self.send_group(gid, message)
                    await asyncio.to_thread(academy.finish_disband_notice, self.store, notice_id, sent)
            except Exception:
                logger.exception('青训解散公告发送失败，将重试')
            await asyncio.sleep(15)

    async def send_group(self, gid, text):
        if isinstance(text, str):
            text = [{'type': 'text', 'data': {'text': display_text(text, multiline=True)}}]
        for platform in self.context.platform_manager.platform_insts:
            if not hasattr(platform, 'get_client'):
                continue
            try:
                client = platform.get_client()
                if hasattr(client, 'call_action'):
                    await asyncio.wait_for(client.call_action('send_group_msg', group_id=int(gid), message=text), 20)
                    return True
            except Exception as exc:
                logger.warning('赛事播报发送失败（群%s）：%s', gid, type(exc).__name__)
        return False

    def render_tourney(self, card):
        return tourney_card.render_file(card, self.store.connect, STATE / 'tourney-cards')

    async def send_tourney_card(self, gid, note):
        """Tournament picture + short text (2026-11-18); False -> the caller sends the plain text instead."""
        try:
            path = await asyncio.to_thread(self.render_tourney, note.card)
            data = base64.b64encode(path.read_bytes()).decode()
        except Exception:
            logger.exception('赛事播报图片生成失败，改发文字')
            return False
        message = [{'type': 'image', 'data': {'file': 'base64://' + data}},
                   {'type': 'text', 'data': {'text': display_text(note.short or str(note), multiline=True)}}]
        return await self.send_group(gid, message)

    async def run_vac(self):
        """AI 反作弊 (vac.py): review every group's suspect rings every vac.INTERVAL with the AstrBot provider vac.MODEL.
        Review suggestions stay in the administrator panel until manually decided."""
        from . import vac
        await asyncio.sleep(180)
        while True:
            try:
                if maintenance.league_core_jobs_alive(STATE):
                    await asyncio.sleep(300); continue           # league-core runs VAC (model via astrbot_capabilities)
                provider = self.context.get_provider_by_id(vac.MODEL)
                if provider is None:
                    logger.warning('AI反作弊：找不到模型 %s，本轮跳过', vac.MODEL)
                else:
                    async def ask(system, prompt):
                        resp = await asyncio.wait_for(provider.text_chat(prompt=prompt, system_prompt=system), 180)
                        return resp.completion_text
                    await vac.run(self.store, ask, lock=self.lock)
            except Exception:
                logger.exception('AI反作弊巡检失败，将在下一轮重试')
            await asyncio.sleep(vac.INTERVAL)

    async def run_trade_digest(self):
        """转会日报 (trade_digest.py): one market summary per group a day at trade_digest.HOUR, via gacha_web.ANNOUNCE."""
        await asyncio.sleep(60)
        while True:
            try:
                if maintenance.league_core_jobs_alive(STATE):
                    await asyncio.sleep(60); continue           # league-core writes the digest to the outbox
                for note in await asyncio.to_thread(trade_digest.run, self.store):
                    gacha_web.ANNOUNCE.append(note)
            except Exception:
                logger.exception('转会日报失败，将重试')
            await asyncio.sleep(60)

    async def run_payroll(self):
        """Daily salaries are charged once per Beijing day; checking every 5 minutes also catches matches ending."""
        while True:
            try:
                if maintenance.league_core_jobs_alive(STATE):
                    await asyncio.sleep(300); continue          # league-core runs the payroll
                async with self.lock:
                    released = await asyncio.to_thread(self.store.settle_salaries)
                for gid, uid, pid in released:
                    logger.info('欠薪解约：群%s QQ%s %s', gid, uid, pid)
            except Exception:
                logger.exception('日薪结算失败，将重试')
            await asyncio.sleep(300)

    async def run_matches(self):
        owner = None
        while True:
            try:
                # league-core owns the loop while it is alive (maintenance.py); this process stands by.
                maintenance.astrbot_beat(STATE)
                now_owner = 'league-core' if maintenance.league_core_alive(STATE) else 'astrbot'
                if now_owner != owner:
                    logger.info('BO3 比赛推进由 %s 负责', now_owner)
                    owner = now_owner
                if now_owner == 'astrbot':
                    await asyncio.to_thread(self.matches.tick)
            except Exception:
                logger.exception('BO3比赛推进失败，将重试')
            await asyncio.sleep(1)

    async def terminate(self):
        if getattr(self, 'capabilities', None):
            try:await self.capabilities.cleanup()
            except Exception:pass
        if self.tourney_task:
            self.tourney_task.cancel()
            try:await self.tourney_task
            except asyncio.CancelledError:pass
        self.tourneys.stop()  # kill 3D series workers; unfinished series are recomputed after the restart
        if self.vac_task:
            self.vac_task.cancel()
            try:await self.vac_task
            except asyncio.CancelledError:pass
        if self.digest_task:
            self.digest_task.cancel()
            try:await self.digest_task
            except asyncio.CancelledError:pass
        if getattr(self, 'outbox_task', None):
            self.outbox_task.cancel()
            try:await self.outbox_task
            except asyncio.CancelledError:pass
        if self.academy_notice_task:
            self.academy_notice_task.cancel()
            try:await self.academy_notice_task
            except asyncio.CancelledError:pass
        if self.payroll_task:
            self.payroll_task.cancel()
            try:await self.payroll_task
            except asyncio.CancelledError:pass
        if self.match_task:
            self.match_task.cancel()
            try:await self.match_task
            except asyncio.CancelledError:pass
        await asyncio.to_thread(self.matches.close)
        maintenance.beat(STATE)  # the next start shifts deadlines by the downtime from here
        if self.member_task:
            self.member_task.cancel()
            try:
                await self.member_task
            except asyncio.CancelledError:
                pass
        if self.web_runner:
            await self.web_runner.cleanup()

    async def sync_group_members(self):
        while True:
            success = False
            if maintenance.league_core_jobs_alive(STATE):
                await asyncio.sleep(900); continue              # league-core syncs (lists via astrbot_capabilities)
            for platform in self.context.platform_manager.platform_insts:
                if not hasattr(platform, 'get_client'):
                    continue
                try:
                    client = platform.get_client()
                    if not hasattr(client, 'call_action'):
                        continue
                    groups = await asyncio.wait_for(client.call_action('get_group_list'), 15)
                    if not isinstance(groups, list):
                        continue
                    with self.store.connect() as db:
                        wanted = {g for g, in db.execute('SELECT gid FROM league_groups')}
                    wanted.update(('100000001', '100000002'))
                    # The original main group receives legacy assets before the test group.
                    groups.sort(key=lambda g: (str(g.get('group_id')) != '100000001', str(g.get('group_id'))))
                    for group in groups:
                        gid = str(group.get('group_id', ''))
                        if gid not in wanted:
                            continue
                        members = await asyncio.wait_for(client.call_action('get_group_member_list', group_id=int(gid)), 20)
                        if isinstance(members, list) and members:
                            await asyncio.to_thread(self.store.sync_members, gid, str(group.get('group_name') or gid), members)
                            try:   # 退群拆队 (departures.py): managers gone from the group lose their dream team
                                async with self.lock:
                                    note = await asyncio.to_thread(departures.sweep, self.store, gid)
                                if note:
                                    gacha_web.ANNOUNCE.append((gid, note))
                            except Exception:
                                logger.exception('退群拆队失败：群 %s', gid)
                    success = True
                except Exception as exc:
                    logger.warning('群联赛成员同步暂未完成：%s', type(exc).__name__)
            await asyncio.sleep(900 if success else 30)

    async def register_member(self, event):
        gid = str(event.get_group_id() or '')
        if not gid.isdigit():
            raise ValueError('请在QQ群内使用抽卡、梦之队和交易；#选手雷达 可在私聊查看。')
        raw = getattr(event.message_obj, 'raw_message', None)
        sender = raw.get('sender', {}) if isinstance(raw, dict) else {}
        card = str(sender.get('card') or '') if isinstance(sender, dict) else ''
        await asyncio.to_thread(self.store.member, gid, event.get_sender_id(), event.get_sender_name(), card)
        return gid

    @filter.regex(r'^#(?:训练赛|挑战战队|战队列表|战队|战队模拟|战队模拟赛|模拟战队|挑战|友谊赛|青训友谊赛|接受挑战|拒绝挑战|取消挑战|比赛|比赛网页|对局帮助|禁图|选图|选边|战术|经济|道具|准备|托管|默认托管|自动应战|暂停|认输|战绩|排行榜|网页登录)(?:\s.*)?$')
    @forwarded
    async def match_command(self, event: AstrMessageEvent):
        event.stop_event()
        try:
            gid = await self.register_member(event)
            target = None
            for component in event.get_messages():
                if isinstance(component, At) and str(component.qq) != str(event.get_self_id()):
                    target = str(component.qq); break
            event_id = str(getattr(event.message_obj, 'message_id', '') or '')
            reply = await asyncio.to_thread(self.matches.command, gid, str(event.get_sender_id()), event.message_str, event_id, target)
            self.prefetch_team_photos(event.message_str)
        except (ValueError, PermissionError) as exc:
            reply = str(exc)
        except Exception:
            logger.exception('BO3命令处理失败')
            reply = '比赛操作暂时失败，请稍后重试。'
        yield event.plain_result(reply)

    def prefetch_team_photos(self, text):
        """#战队 / #挑战战队: cache the starters' db portraits in the background (same cache and rules as #选手雷达),
        so the match page can show them; cards use their local photo, failures leave the silhouette."""
        parts = text.strip().removeprefix('#').split()
        if len(parts) < 2 or parts[0] not in ('战队', '挑战战队'):
            return
        name = ' '.join(a for a in parts[1:] if a.lower() not in QUICK_WORDS and a not in AUTO_WORDS)
        try:
            team = world_teams.find(name)
        except Exception:
            return
        hosts = mod_players.photo_hosts()

        async def run():
            for e in world_teams.entries_of(team):
                if not e['card']:
                    try:
                        await player_photos.get_photo(e, STATE, hosts)
                    except Exception:
                        pass
        task = asyncio.create_task(run())
        self.photo_tasks.add(task)
        task.add_done_callback(self.photo_tasks.discard)

    @filter.regex(r'^#(?:赛事|赛事帮助|报名|退赛|赛程|对阵|赛事积分)(?:\s.*)?$')
    @forwarded
    async def tourney_command(self, event: AstrMessageEvent):
        event.stop_event()
        try:
            gid = await self.register_member(event)
            reply = await asyncio.to_thread(self.tourneys.command, gid, str(event.get_sender_id()), event.message_str)
        except ValueError as exc:
            reply = str(exc)
        except Exception:
            logger.exception('赛事指令处理失败')
            reply = '赛事操作暂时失败，请稍后重试。'
        if getattr(reply, 'card', None):
            try:
                path = await asyncio.to_thread(self.render_tourney, reply.card)
                yield event.chain_result([ImageComponent.fromFileSystem(str(path)), Plain('\n' + display_text(reply.short or str(reply), multiline=True))])
                return
            except Exception:
                logger.exception('赛事图片生成失败，改发文字')
        yield event.plain_result(display_text(reply, multiline=True))

    @filter.regex(r'^#(?:竞猜|竞猜帮助|押注|下注|我的竞猜|竞猜榜)(?:\s.*)?$')
    @forwarded
    async def bet_command(self, event: AstrMessageEvent):
        """群赛事竞猜：#竞猜 / #押注 场次 队名 金额 / #我的竞猜 / #竞猜榜（betting.py）。"""
        event.stop_event()
        try:
            gid = await self.register_member(event)
            reply = await asyncio.to_thread(self.bets.command, gid, str(event.get_sender_id()), event.message_str)
        except ValueError as exc:
            reply = str(exc)
        except Exception:
            logger.exception('竞猜指令处理失败')
            reply = '竞猜操作暂时失败，请稍后重试。'
        yield event.plain_result(reply)

    @filter.regex(r'^#(?:队名|队徽|重置队徽)(?:\s.*)?$')
    @forwarded
    async def team_profile_command(self, event: AstrMessageEvent):
        """#队名 [新队名] 设置队名；#队徽 获取网页编辑链接；#重置队徽 @某人/QQ号 [全部]（群主/管理员）清除不当队徽或队名。"""
        event.stop_event()
        try:
            gid = await self.register_member(event)
            uid = str(event.get_sender_id())
            cmd, _, arg = event.message_str.strip().partition(' ')
            arg = arg.strip()
            raw = getattr(event.message_obj, 'raw_message', None)
            sender = raw.get('sender', {}) if isinstance(raw, dict) else {}
            is_admin = isinstance(sender, dict) and sender.get('role') in ('owner', 'admin')
            targets = [str(c.qq) for c in (event.message_obj.message or []) if isinstance(c, At)]
            token = await asyncio.to_thread(self.store.ensure_group, gid)
            link = f'{PUBLIC_URL}/g/{gid}/draw#{token}'
            def run():
                with self.store.connect() as db:
                    if cmd == '#队名':
                        if not arg:
                            cur = team_profiles.public(db, gid, uid)
                            head = f'你的队名：{cur["name"]}' if cur and cur.get('name') else '你还没有设置队名。'
                            return head + '\n设置：#队名 新队名（2–16 字，本群不能重名）\n队徽在网页“招募中心 → 战队设置”里编辑：\n' + link
                        saved = team_profiles.save(db, gid, uid, {'name': arg})
                        return f'队名已改为【{saved["name"]}】。联赛看板和之后新开的比赛都会显示这个队名。'
                    if cmd == '#队徽':
                        return '队徽在网页编辑（预设图案 + 配色，或上传自己的图片）：\n' + link + '\n打开后进入“战队设置”。'
                    if not is_admin:
                        return '只有群主或管理员可以重置他人的队徽。'
                    who = targets or [w for w in arg.split() if w.isdigit()]
                    if not who:
                        return '用法：#重置队徽 @某人（或 QQ号），加“全部”同时清除队名。'
                    for t in who:
                        team_profiles.reset(db, gid, t, 'all' if '全部' in arg else 'logo')
                    return '已重置 ' + '、'.join(who) + (' 的队名与队徽。' if '全部' in arg else ' 的上传队徽（恢复为预设图案）。')
            reply = await asyncio.to_thread(run)
        except ValueError as exc:
            reply = str(exc)
        except Exception:
            logger.exception('队名指令处理失败')
            reply = '队名设置暂时失败，请稍后重试。'
        yield event.plain_result(reply)

    @filter.regex(r'^#(?:小号名单|冻结交易|解冻交易)(?:\s.*)?$')
    @forwarded
    async def anti_alt_command(self, event: AstrMessageEvent):
        """小号反作弊（AstrBot 管理员）：#小号名单；#冻结交易 @某人 [原因]；#解冻交易 @某人。"""
        event.stop_event()
        try:
            gid = await self.register_member(event)
            me = str(event.get_self_id())
            targets = [str(c.qq) for c in (event.message_obj.message or []) if isinstance(c, At) and str(c.qq) != me]
            async with self.lock:   # freezes serialise with trades (dream_command holds the same lock)
                reply = await asyncio.to_thread(anti_alt_reply, self.store, gid, str(event.get_sender_id()), event.message_str, targets)
        except ValueError as exc:
            reply = str(exc)
        except Exception:
            logger.exception('小号审核指令处理失败')
            reply = '小号审核暂时失败，请稍后重试。'
        yield event.plain_result(reply)

    @filter.regex(r'^#选手雷达(?:\s.*)?$')
    async def radar_command(self, event: AstrMessageEvent):
        event.stop_event()
        try:
            reply = await player_radar.handle(event.message_str, self.players, self.radar_data, STATE, self.lock)
        except Exception:
            logger.exception('选手雷达生成失败')
            yield event.plain_result('选手雷达暂时生成失败，请稍后重试。')
            return
        if reply['image'] is None:
            yield event.plain_result(reply['text'])
            return
        chain = [ImageComponent.fromFileSystem(str(reply['image']))]
        if reply['text']:
            chain.append(Plain('\n' + reply['text']))
        yield event.chain_result(chain)

    @filter.regex(r'^#(?:梦之队|我的梦之队|我的选手|联赛网页|群库存|资产网页|联赛帮助|拍卖帮助|资金|市场|拍卖市场|我的报价|换卡|我的换卡|接受换卡|拒绝换卡|撤回换卡|挂牌|出价|还价|回价|接受回价|拒绝回价|撤回回价|拒绝报价|接受报价|撤回报价|取消挂牌|求购|求购市场|求购列表|出售|取消求购|选手介绍|教练|教练介绍|卡池|爆率|卡池爆率|汰换合同|汰换|分解|买断)(?:\s.*)?$')
    @forwarded
    async def dream_command(self, event: AstrMessageEvent):
        event.stop_event()
        try:
            async with self.lock:
                gid = await self.register_member(event)
                reply = await asyncio.to_thread(self.store.command_group, gid, event.get_sender_id(), event.message_str)
        except ValueError as exc:
            yield event.plain_result(str(exc))
            return
        yield await self.lineup_reply(event, gid, reply)

    async def lineup_reply(self, event, gid, reply):
        """A reply that shows the lineup goes out as an image (team emblem + team name + the five cards); the lines
        before the roster (e.g. 签约成功) stay text.  Falls back to the plain text if drawing fails."""
        scopes = [scope for label, scope in ((ROSTER_HEAD,gid),(ACADEMY_HEAD,academy.PREFIX+gid))
                  if label in reply.splitlines()]
        if not scopes:
            return event.plain_result(reply)
        head = reply.splitlines()[:next(i for i,line in enumerate(reply.splitlines()) if line in (ROSTER_HEAD,ACADEMY_HEAD))]
        uid = str(event.get_sender_id())
        try:
            paths = [await asyncio.to_thread(self.render_lineup, scope, uid) for scope in scopes]
        except Exception:
            logger.exception('梦之队图片生成失败')
            return event.plain_result(reply)
        chain = [Plain('\n'.join(head).strip() + '\n')] if head else []
        chain.extend(ImageComponent.fromFileSystem(str(path)) for path in paths)
        return event.chain_result(chain)

    def render_lineup(self, gid, uid):
        with self.store.connect() as db:
            row = db.execute('SELECT nickname,card FROM league_members WHERE gid=? AND uid=?', (academy.parent(str(gid)), uid)).fetchone()
        display = (row[1] or row[0]) if row and (row[0] or row[1]) else uid
        return render_lineup(self.store, gid, uid, display, STATE / 'lineup-cards')

    @filter.regex(ASSIGNMENT_PATTERN)
    @forwarded
    async def assign_position(self, event: AstrMessageEvent):
        # Prefixed commands belong to dream_command, never run them twice.
        if event.message_str.strip().removeprefix('#').startswith('梦之队'):
            return
        event.stop_event()
        try:
            async with self.lock:
                gid = await self.register_member(event)
                reply = await asyncio.to_thread(self.store.command_group, gid, event.get_sender_id(), event.message_str)
        except ValueError as exc:
            yield event.plain_result(str(exc))
            return
        yield await self.lineup_reply(event, gid, reply)

    @filter.regex(r'^#(?:cs今日选手|CS今日选手|今日选手)\s*$')
    @forwarded
    async def today_player(self, event: AstrMessageEvent):
        """每人每天一次的「今日 CS 选手」卡片（北京时间），与抽卡无关：不进库存、不计次数。当天再发只回一行文字。"""
        event.stop_event()
        uid = str(event.get_sender_id())
        day = datetime.now(TZ).date().isoformat()
        try:
            path = None
            async with self.lock:
                pid, first = await asyncio.to_thread(self.pick_today, uid, day)
                player = self.store.by_id[pid]
                if first:
                    try:
                        path = await asyncio.to_thread(render, player, day)
                        path = await asyncio.to_thread(render_radar, player, self.radar_data, STATE, path)
                    except Exception:
                        await asyncio.to_thread(self.pick_today, uid, day, True)  # let the user retry the card
                        raise
            if not first:
                yield event.plain_result(f'你今天的 CS 选手是 {player["name"]}（{player.get("team") or "自由选手"}），每人每天一次，明天再来。抽卡请发 #抽卡。')
                return
            chain = [At(qq=uid)] if event.get_group_id() else []
            chain += [ImageComponent.fromFileSystem(str(path)),
                      Plain('\n' + f'你的今日选手：{player["name"]}。每人每天一次，与抽卡无关；抽卡请发 #抽卡。')]
            yield event.chain_result(chain)
        except Exception:
            logger.exception('今日选手卡片生成失败')
            yield event.plain_result('今日选手卡片暂时生成失败，请稍后重试。')

    def pick_today(self, uid, day, undo=False):
        """(pid, first_time_today); one uniformly random card per QQ account per Beijing day, across groups."""
        with self.store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            db.execute('CREATE TABLE IF NOT EXISTS daily_pick(uid TEXT NOT NULL,day TEXT NOT NULL,pid TEXT NOT NULL,PRIMARY KEY(uid,day))')
            if undo:
                db.execute('DELETE FROM daily_pick WHERE uid=? AND day=?', (uid, day))
                return None, False
            row = db.execute('SELECT pid FROM daily_pick WHERE uid=? AND day=?', (uid, day)).fetchone()
            if row and row[0] in self.store.by_id:
                return row[0], False
            pid = choose([p for p in self.players if p.get('pool') not in ('ext600', 'legend')])['id']  # original 107: local photo + HLTV radar
            db.execute('INSERT OR REPLACE INTO daily_pick VALUES(?,?,?)', (uid, day, pid))
            return pid, True

    @filter.regex(r'^#(?:抽卡|抽卡网页)\s*$')
    @forwarded
    async def daily_player(self, event: AstrMessageEvent):
        """抽卡已移到网页（/cs-league/g/{gid}/draw）；群内只回复链接，同一人 10 分钟内重复发送不再回复。"""
        event.stop_event()
        try:
            gid = await self.register_member(event)
            uid = str(event.get_sender_id())
            now = datetime.now(TZ).timestamp()
            if now - self.draw_link_sent.get((gid, uid), 0) < 600:
                return
            self.draw_link_sent[(gid, uid)] = now
            token = await asyncio.to_thread(self.store.ensure_group, gid)
            state = await asyncio.to_thread(self.store.funds_text, gid, uid)
            today = next((l for l in state.splitlines() if l.startswith('今日抽卡')), '')
            lines = ['抽卡已移到网页，群里不再刷屏：', f'{PUBLIC_URL}/g/{gid}/draw#{token}',
                     '首次打开点“获取配对码”，再在群里发一次 #网页登录 配对码（5 分钟内有效）。配对后可在此浏览器保持登录。']
            if today:
                lines.append(today)
            yield event.plain_result('\n'.join(lines))
        except ValueError as exc:
            yield event.plain_result(str(exc))
