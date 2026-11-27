"""Portraits for non-card players of the mod database (`#选手雷达`): download PhotoUrl once, cache, fall back safely.

- Only https URLs whose host is one of the PhotoUrl hosts of mod-players-db.json (`photo_hosts`) are fetched;
  redirects are followed only to https on the same host (max 3), no credentials, default port.
- Async (aiohttp), total timeout TIMEOUT s, body capped at MAX_BYTES, at most 3 downloads at once.
- The body must decode as PNG / JPEG / WEBP / GIF (PIL verify, size limits); it is re-encoded as a 400 px PNG.
- Cache: <state>/db-photos/<sha1>.png.  Failures leave a `.fail` marker and are not retried for FAIL_TTL seconds.
- Any failure returns None; the radar card then draws the default silhouette.
"""
import asyncio
import hashlib
import io
import time
import urllib.parse
from pathlib import Path

from PIL import Image

TIMEOUT = 8.0
MAX_BYTES = 3 * 1024 * 1024
MAX_SIDE = 4096
FAIL_TTL = 6 * 3600
FORMATS = {'PNG', 'JPEG', 'WEBP', 'GIF'}
_SEM = None
_LOCKS = {}


class PhotoError(Exception):
    pass


def allowed(url, hosts):
    try:
        u = urllib.parse.urlsplit(url or '')
        port = u.port
    except ValueError:
        return False
    return (u.scheme == 'https' and bool(u.hostname) and u.hostname in hosts and not u.username and not u.password
            and port in (None, 443))


def cache_paths(state, entry):
    key = hashlib.sha1((entry['id'] + '\n' + (entry.get('photo') or '')).encode('utf-8')).hexdigest()[:20]
    folder = Path(state) / 'db-photos'
    return folder / f'{key}.png', folder / f'{key}.fail'


async def fetch(url, hosts, timeout=TIMEOUT, max_bytes=MAX_BYTES):
    """Default network fetcher (aiohttp).  Tests replace it via get_photo(fetcher=...)."""
    import aiohttp
    host = urllib.parse.urlsplit(url).hostname
    client_timeout = aiohttp.ClientTimeout(total=timeout, sock_connect=min(5.0, timeout))
    headers = {'User-Agent': 'Mozilla/5.0 (compatible; cs-radar-bot/1.0)', 'Accept': 'image/*'}
    async with aiohttp.ClientSession(timeout=client_timeout, headers=headers) as session:
        for _ in range(4):
            if not allowed(url, hosts) or urllib.parse.urlsplit(url).hostname != host:
                raise PhotoError('host not allowed')
            async with session.get(url, allow_redirects=False) as resp:
                if resp.status in (301, 302, 303, 307, 308):
                    url = urllib.parse.urljoin(url, resp.headers.get('Location', ''))
                    continue
                if resp.status != 200:
                    raise PhotoError(f'http {resp.status}')
                if resp.content_length and resp.content_length > max_bytes:
                    raise PhotoError('too large')
                data = bytearray()
                async for chunk in resp.content.iter_chunked(65536):
                    data += chunk
                    if len(data) > max_bytes:
                        raise PhotoError('too large')
                return bytes(data)
        raise PhotoError('too many redirects')


def decode(data):
    """Validate an untrusted image body and return a normalised RGBA thumbnail."""
    if not data or len(data) > MAX_BYTES:
        raise PhotoError('empty or too large')
    with Image.open(io.BytesIO(data)) as probe:
        if probe.format not in FORMATS:
            raise PhotoError(f'format {probe.format}')
        if not (16 <= probe.width <= MAX_SIDE and 16 <= probe.height <= MAX_SIDE):
            raise PhotoError('bad size')
        probe.verify()
    with Image.open(io.BytesIO(data)) as im:
        im.seek(0)
        im.draft('RGB', (800, 800))
        out = im.convert('RGBA')
    out.thumbnail((400, 400), Image.Resampling.LANCZOS)
    return out


async def get_photo(entry, state, hosts, fetcher=None, timeout=TIMEOUT, now=None):
    """Cached portrait path for a database entry, or None (no URL, disallowed host, failure, timeout)."""
    global _SEM
    url = entry.get('photo') or ''
    if not url or not allowed(url, hosts):
        return None
    path, fail = cache_paths(state, entry)
    if path.is_file():
        return path
    now = time.time() if now is None else now
    try:
        if fail.is_file() and now - fail.stat().st_mtime < FAIL_TTL:
            return None
    except OSError:
        pass
    lock = _LOCKS.setdefault(path.name, asyncio.Lock())
    if _SEM is None:
        _SEM = asyncio.Semaphore(3)
    async with lock:
        if path.is_file():
            return path
        try:
            async with _SEM:
                data = await asyncio.wait_for((fetcher or fetch)(url, hosts, timeout, MAX_BYTES), timeout)
            image = await asyncio.to_thread(decode, data)
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix('.tmp')
            await asyncio.to_thread(image.save, tmp, 'PNG')
            tmp.replace(path)
            fail.unlink(missing_ok=True)
            return path
        except asyncio.CancelledError:
            raise
        except Exception:
            try:
                fail.parent.mkdir(parents=True, exist_ok=True)
                fail.write_text(str(int(now)), encoding='ascii')
            except OSError:
                pass
            return None
        finally:
            _LOCKS.pop(path.name, None)
