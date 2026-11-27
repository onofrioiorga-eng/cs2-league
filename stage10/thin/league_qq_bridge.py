"""DRAFT (task B, not deployed): AstrBot side of the QQ command channel.

main.py's command handlers stay registered in AstrBot exactly as now (same @filter.regex, same order), so AstrBot
keeps doing the routing.  Each handler is wrapped by `forwarded` (see main-adapter.diff): the event is reduced to
the fields below and sent to league-core, which runs the same handler of the same main.py in its worker, inside its
own write transaction, and returns the messages to send.  This module only sends them.

Transport: HTTP over the unix socket STATE/league-core-web.sock (both containers already share the state directory;
league-core containers stay --network none).  Override with LEAGUE_CORE_QQ_URL=http://host:port for tests.

Falling back to the local code (as the match / tournament loops' "自动接手"):
  - league-core not alive (heartbeat file league-core-qq-alive older than GRACE s) or the request was not
    delivered (no socket, connection refused)                         -> run the original handler locally;
  - league-core answered 5xx: its transaction was rolled back (worker error, worker killed at its timeout)
                                                                     -> run locally as well (nothing happened);
  - no answer within ADAPTER_TIMEOUT after the request was delivered   -> do NOT run locally (it may have been
    committed); tell the user the result is unknown.
Before running locally, the adapter claims the dedupe key (bot id + QQ message id) in league_core_qq_requests; if
league-core already claimed it, the command is not run twice.  league-core claims the same key in the command's own
transaction (worker op qq_command, dedupe_key), so every QQ message is executed at most once by either side.
"""
import asyncio, base64, json, os, sqlite3, time
from pathlib import Path

GRACE = 5.0                 # seconds without a league-core heartbeat before the local code takes over
ADAPTER_TIMEOUT = 75.0      # > league-core's worker timeout for commands (60 s), so 5xx arrives first
ALIVE_FILE = 'league-core-qq-alive'
SOCK_FILE = 'league-core-web.sock'   # league-core all / web listens here (6190, QQ, outbox)
UNKNOWN_REPLY = '操作已提交，但暂时没有拿到结果。请稍后用 #资金 / #比赛 / #我的报价 查看是否已生效，不要重复发送。'
QQ_REQ_SCHEMA = """CREATE TABLE IF NOT EXISTS league_core_qq_requests(key TEXT PRIMARY KEY, owner TEXT NOT NULL,
  created REAL NOT NULL, response TEXT)"""


class NotDelivered(Exception):
    """league-core did not get (or rolled back) the request: the local code may run it."""


def event_info(event):
    """The fields of an AstrBot event the command handlers use (worker side: qq_fake.FakeEvent)."""
    from astrbot.api.message_components import At
    raw = getattr(event.message_obj, 'raw_message', None)
    sender = raw.get('sender', {}) if isinstance(raw, dict) else {}
    sender = sender if isinstance(sender, dict) else {}
    return {'gid': str(event.get_group_id() or ''), 'uid': str(event.get_sender_id()),
            'nickname': str(event.get_sender_name() or ''), 'card': str(sender.get('card') or ''),
            'role': str(sender.get('role') or 'member'), 'text': event.message_str,
            'at': [str(c.qq) for c in (event.get_messages() or []) if isinstance(c, At)],
            'self_id': str(event.get_self_id() or ''),
            'message_id': str(getattr(event.message_obj, 'message_id', '') or '')}


def dedupe_key(info):
    return f"{info['self_id']}:{info['message_id']}" if info['message_id'] else None


ENABLE_FILE = 'league-core-qq-enable'   # rollout switch: QQ commands go to league-core only while this file exists


def enabled(state):
    return (Path(state) / ENABLE_FILE).exists()


def alive(state, now=None):
    if not enabled(state):
        return False
    try:
        beat = float((Path(state) / ALIVE_FILE).read_text().strip())
    except (OSError, ValueError):
        return False
    return (time.time() if now is None else now) - beat < GRACE


async def post(state, body):
    """POST /qq/command; returns the decoded reply.  NotDelivered: safe to run locally."""
    import aiohttp
    url = os.environ.get('LEAGUE_CORE_QQ_URL')
    connector = None if url else aiohttp.UnixConnector(path=str(Path(state) / SOCK_FILE))
    timeout = aiohttp.ClientTimeout(total=ADAPTER_TIMEOUT, sock_connect=2)
    try:
        async with aiohttp.ClientSession(connector=connector, timeout=timeout) as s:
            async with s.post((url or 'http://league-core') + '/qq/command', json=body) as r:
                if r.status >= 500:
                    raise NotDelivered(f'league-core {r.status}: {(await r.text())[:200]}')
                r.raise_for_status()
                return await r.json()
    except (aiohttp.ClientConnectorError, FileNotFoundError, ConnectionRefusedError) as exc:
        raise NotDelivered(type(exc).__name__) from exc
    # asyncio.TimeoutError / ServerDisconnectedError after delivery propagate: result unknown


def claim_local(store, key):
    """True: this process may run the command (key claimed for 'astrbot'); False: league-core already has it."""
    with store.connect() as db:
        db.execute('BEGIN IMMEDIATE')
        db.execute(QQ_REQ_SCHEMA)
        return db.execute("INSERT OR IGNORE INTO league_core_qq_requests(key,owner,created) VALUES(?, 'astrbot', ?)",
                          (key, time.time())).rowcount == 1


def components(reply, state):
    """One reply of league-core -> AstrBot message components (images from the bytes; else from the shared state dir)."""
    from astrbot.api.message_components import At, Plain, Image
    out = []
    for seg in reply:
        if seg['type'] == 'text':
            out.append(Plain(seg['text']))
        elif seg['type'] == 'at':
            out.append(At(qq=seg['qq']))
        elif seg['type'] == 'image':
            if seg.get('b64'):
                out.append(Image.fromBase64(seg['b64']))
            elif seg.get('state_rel'):
                out.append(Image.fromFileSystem(str(Path(state) / seg['state_rel'])))
            elif seg.get('url'):
                out.append(Image.fromURL(seg['url']))
    return out


def admins(context):
    try:     # None: league-core uses its own copy of admins_id (LEAGUE_CORE_CMD_CONFIG)
        return [str(a) for a in (context.get_config().get('admins_id') or [])]
    except Exception:
        return None
