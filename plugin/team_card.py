"""Dream-team lineup image for the QQ group (2026-11-17): team emblem + team name + the five fielded cards.

The emblem is drawn exactly like web/emblem.js (same shapes, icons, colours and the automatic emblem derived from
the QQ id when a manager never saved one); an uploaded logo (teams.py) wins over the preset emblem.
Pure PIL: SVG paths are flattened to polygons here (no SVG library in the container).
"""
import io
import math
import re
import time
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from .dream_team import ROLES
from . import economy as eco
from . import teams as team_profiles
from . import academy, coaches, player_training, reserves
from .league import money
from .radar import FONT, BOLD

ROOT = Path(__file__).parent

# ---- web/emblem.js (keep in sync) ------------------------------------------------------------------------------
SHAPES = ['M50 4 92 17v31c0 25-17 41-42 49C25 89 8 73 8 48V17z',
          'M50 3 91 26v48L50 97 9 74V26z',
          'M50 4a46 46 0 1 1-.01 0z',
          'M50 3 96 50 50 97 4 50z',
          'M20 4h60l16 16v60L80 96H20L4 80V20z',
          'M9 5h82v58L50 96 9 63z']
ICONS = ['M50 26v14M50 60v14M26 50h14M60 50h14M50 33a17 17 0 1 0 .01 0z',
         'M50 24l7.6 15.6 17.2 2.5-12.4 12.1 2.9 17.1L50 63.2l-15.3 8.1 2.9-17.1-12.4-12.1 17.2-2.5z',
         'M55 22 33 54h15l-5 24 24-34H52z',
         'M50 22c4 12 18 18 18 33a18 18 0 0 1-36 0c0-9 6-13 8-20 3 6 6 8 9 9-2-9-1-15 1-22z',
         'M28 66h44M30 60l-4-28 14 12 10-16 10 16 14-12-4 28z',
         'M50 20v40M42 60h16M50 60v14M46 74h8M50 20l-5 8M50 20l5 8',
         'M50 66C40 52 28 44 18 42c6 10 14 18 32 24zM50 66c10-14 22-22 32-24-6 10-14 18-32 24zM50 66V36',
         'M22 50c8-11 17-16 28-16s20 5 28 16c-8 11-17 16-28 16S30 61 22 50zM50 43a7 7 0 1 0 .01 0z',
         'M20 70 40 38l10 14 8-10 22 28z',
         'M44 74V44c0-10 3-17 6-20 3 3 6 10 6 20v30zM42 62h16',
         'M50 38a17 17 0 1 0 .01 0zM46 32h8v6h-8zM54 34l8-6',
         'M36 38h28v30H36zM42 46h16M42 54h10M60 30l4-6',
         'M50 24 70 31v15c0 13-9 21-20 25-11-4-20-12-20-25V31zM41 47l7 7 12-13',
         'M32 70 42 30M46 72l8-44M60 70l10-36',
         'M50 26a24 24 0 1 0 .01 0zM50 38a12 12 0 1 0 .01 0zM50 48a2 2 0 1 0 .01 0z',
         'M28 40 50 28l22 12M28 54l22-12 22 12M28 68l22-12 22 12',
         'M50 24v52M36 30v14c0 6 6 10 14 10s14-4 14-10V30M36 30l-3 5M64 30l3 5M50 24l-4 6M50 24l4 6',
         'M34 36h32l10 12-26 28-26-28zM24 48h52M42 36l-4 12 12 28 12-28-4-12',
         'M30 30l10 12h20l10-12v26L50 74 30 56zM42 52h3M55 52h3',
         'M50 26c-13 0-21 9-21 20 0 7 3 11 7 14v8h28v-8c4-3 7-7 7-14 0-11-8-20-21-20zM42 48a4 4 0 1 0 .01 0zM58 48a4 4 0 1 0 .01 0zM46 68v-6M54 68v-6']
COLORS = ['#ffb23a', '#ff7b1c', '#ff5d5d', '#d6336c', '#b26cff', '#5b5bff', '#3f9bff', '#41d1ff', '#3fe0a0', '#7ed957',
          '#f2f5f9', '#8b97a8', '#2b3a4c', '#151d27', '#0b0f15', '#c9a227']
HEX = re.compile(r'^#[0-9a-fA-F]{6}$')


def _hash(s):
    h = 2166136261
    for ch in str(s):
        h = ((h ^ (ord(ch) if ord(ch) < 0x10000 else 0xD800 + ((ord(ch) - 0x10000) >> 10))) * 16777619) & 0xFFFFFFFF
    return h


def initials(name):
    words = re.findall(r'[A-Za-z0-9]+', str(name or ''))
    if not words:
        return ''
    return ''.join(w[0] for w in words)[:3].upper() or str(name)[:2].upper()


def auto(uid, name):
    h = _hash(uid)
    return {'shape': h % 6, 'icon': (h >> 8) % 20, 'c1': COLORS[h % 10], 'c2': ['#0b0f15', '#f2f5f9', '#151d27'][(h >> 4) % 3],
            'text': initials(name)}


def fix(e, uid, name):
    a = auto(uid, name)
    o = dict(a, **(e or {}))
    if not (isinstance(o.get('shape'), int) and 0 <= o['shape'] < len(SHAPES)):
        o['shape'] = a['shape']
    if not (isinstance(o.get('icon'), int) and 0 <= o['icon'] < len(ICONS)):
        o['icon'] = a['icon']
    for k in ('c1', 'c2'):
        if not HEX.match(str(o.get(k) or '')):
            o[k] = a[k]
    o['text'] = re.sub(r'[^0-9A-Za-z]', '', str(o.get('text') or ''))[:3].upper()
    return o


# ---- SVG path -> polylines -----------------------------------------------------------------------------------
_TOKEN = re.compile(r'[MmLlHhVvCcSsZzAa]|[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?')
_ARGS = {'M': 2, 'L': 2, 'H': 1, 'V': 1, 'C': 6, 'S': 4, 'A': 7, 'Z': 0}


def _arc(x1, y1, rx, ry, phi, large, sweep, x2, y2):
    """Endpoint arc -> points (SVG spec F.6), first point excluded."""
    if rx == 0 or ry == 0:
        return [(x2, y2)]
    phi = math.radians(phi)
    cp, sp = math.cos(phi), math.sin(phi)
    dx, dy = (x1 - x2) / 2, (y1 - y2) / 2
    x1p, y1p = cp * dx + sp * dy, -sp * dx + cp * dy
    rx, ry = abs(rx), abs(ry)
    lam = x1p ** 2 / rx ** 2 + y1p ** 2 / ry ** 2
    if lam > 1:
        rx, ry = rx * math.sqrt(lam), ry * math.sqrt(lam)
    num = rx ** 2 * ry ** 2 - rx ** 2 * y1p ** 2 - ry ** 2 * x1p ** 2
    den = rx ** 2 * y1p ** 2 + ry ** 2 * x1p ** 2
    co = math.sqrt(max(0, num / den)) if den else 0
    if large == sweep:
        co = -co
    cxp, cyp = co * rx * y1p / ry, -co * ry * x1p / rx
    cx, cy = cp * cxp - sp * cyp + (x1 + x2) / 2, sp * cxp + cp * cyp + (y1 + y2) / 2

    def ang(ux, uy, vx, vy):
        a = math.atan2(ux * vy - uy * vx, ux * vx + uy * vy)
        return a
    t1 = ang(1, 0, (x1p - cxp) / rx, (y1p - cyp) / ry)
    dt = ang((x1p - cxp) / rx, (y1p - cyp) / ry, (-x1p - cxp) / rx, (-y1p - cyp) / ry)
    if not sweep and dt > 0:
        dt -= 2 * math.pi
    elif sweep and dt < 0:
        dt += 2 * math.pi
    n = max(8, int(abs(dt) / (math.pi / 48)))
    pts = []
    for i in range(1, n + 1):
        t = t1 + dt * i / n
        x, y = rx * math.cos(t), ry * math.sin(t)
        pts.append((cp * x - sp * y + cx, sp * x + cp * y + cy))
    pts[-1] = (x2, y2)
    return pts


def _cubic(p0, p1, p2, p3, n=24):
    out = []
    for i in range(1, n + 1):
        t = i / n
        u = 1 - t
        out.append((u ** 3 * p0[0] + 3 * u * u * t * p1[0] + 3 * u * t * t * p2[0] + t ** 3 * p3[0],
                    u ** 3 * p0[1] + 3 * u * u * t * p1[1] + 3 * u * t * t * p2[1] + t ** 3 * p3[1]))
    return out


def path_polys(d):
    """[(points, closed)] for an SVG path string (M L H V C S A Z, absolute and relative)."""
    toks = _TOKEN.findall(d)
    i, cmd = 0, None
    x = y = sx = sy = 0.0
    last_c2 = None
    polys, cur = [], None

    def num():
        nonlocal i
        v = float(toks[i]); i += 1
        return v
    while i < len(toks):
        if toks[i].isalpha():
            cmd = toks[i]; i += 1
        elif cmd is None:
            raise ValueError('bad path')
        C, rel = cmd.upper(), cmd.islower()
        if C == 'Z':
            if cur:
                polys.append((cur, True))
            cur = None
            x, y = sx, sy
            last_c2 = None
            continue
        ox, oy = (x, y) if rel else (0.0, 0.0)
        if C == 'M':
            if cur:
                polys.append((cur, False))
            x, y = ox + num(), oy + num()
            sx, sy = x, y
            cur = [(x, y)]
            cmd = 'l' if rel else 'L'   # further pairs are implicit line-tos
            last_c2 = None
            continue
        if cur is None:
            cur = [(x, y)]
        if C == 'L':
            x, y = ox + num(), oy + num(); cur.append((x, y)); last_c2 = None
        elif C == 'H':
            x = ox + num(); cur.append((x, y)); last_c2 = None
        elif C == 'V':
            y = oy + num(); cur.append((x, y)); last_c2 = None
        elif C == 'C':
            c1 = (ox + num(), oy + num()); c2 = (ox + num(), oy + num()); p = (ox + num(), oy + num())
            cur += _cubic((x, y), c1, c2, p); last_c2 = c2; x, y = p
        elif C == 'S':
            c1 = (2 * x - last_c2[0], 2 * y - last_c2[1]) if last_c2 else (x, y)
            c2 = (ox + num(), oy + num()); p = (ox + num(), oy + num())
            cur += _cubic((x, y), c1, c2, p); last_c2 = c2; x, y = p
        elif C == 'A':
            rx, ry, phi, large, sweep = num(), num(), num(), num(), num()
            p = (ox + num(), oy + num())
            cur += _arc(x, y, rx, ry, phi, int(large), int(sweep), p[0], p[1]); x, y = p; last_c2 = None
    if cur and len(cur) > 1:
        polys.append((cur, False))
    return polys


def _rgb(hex_, a=255):
    n = int(hex_[1:], 16)
    return (n >> 16, n >> 8 & 255, n & 255, a)


def _shade(hex_, f):
    n = int(hex_[1:], 16)
    return tuple(max(0, min(255, round(v * f))) for v in (n >> 16, n >> 8 & 255, n & 255))


def _stroke(d, polys, k, width, fill):
    w = max(1, round(width * k))
    for pts, closed in polys:
        p = [(px * k, py * k) for px, py in pts]
        if closed:
            p = p + [p[0]]
        d.line(p, fill=fill, width=w, joint='curve')
        r = w / 2
        for px, py in p:   # round joins / caps
            d.ellipse((px - r, py - r, px + r, py + r), fill=fill)


def emblem_image(e, size):
    """RGBA size x size, same drawing as CSEmblem.svg()."""
    k = size * 4 / 100   # supersample
    S = size * 4
    shape = path_polys(SHAPES[e['shape']])
    icon = path_polys(ICONS[e['icon']])
    c1, c2, text = e['c1'], e['c2'], e['text']
    img = Image.new('RGBA', (S, S), (0, 0, 0, 0))
    # gradient fill clipped to the shape
    top, bot = _shade(c1, 1.18), _shade(c1, .72)
    grad = Image.new('RGBA', (1, S))
    for yy in range(S):
        t = yy / (S - 1)
        grad.putpixel((0, yy), tuple(round(top[j] + (bot[j] - top[j]) * t) for j in range(3)) + (255,))
    grad = grad.resize((S, S))
    mask = Image.new('L', (S, S), 0)
    md = ImageDraw.Draw(mask)
    for pts, _ in shape:
        md.polygon([(px * k, py * k) for px, py in pts], fill=255)
    img.paste(grad, (0, 0), mask)
    d = ImageDraw.Draw(img)
    _stroke(d, shape, k, 4, _rgb(c2))
    inner = [([((px - 50) * .84 + 50, (py - 50) * .84 + 50) for px, py in pts], c) for pts, c in shape]
    over = Image.new('RGBA', (S, S), (0, 0, 0, 0))
    _stroke(ImageDraw.Draw(over), inner, k, 1.5, (255, 255, 255, 72))
    img = Image.alpha_composite(img, over)
    d = ImageDraw.Draw(img)
    if text:
        icon = [([((px - 50) * .78 + 50, (py - 50) * .78 + 44) for px, py in pts], c) for pts, c in icon]
        _stroke(d, icon, k, 5 * .78, _rgb(c2))
        font = ImageFont.truetype(BOLD, round((15 if len(text) > 2 else 18) * k))
        d.text((50 * k, 84 * k), text, font=font, fill=_rgb(c2), anchor='ms')
    else:
        _stroke(d, icon, k, 5, _rgb(c2))
    return img.resize((size, size), Image.Resampling.LANCZOS)


def team_badge(db, gid, uid, display_name, size):
    """(RGBA image, team name or '') for a manager: uploaded logo, else saved emblem, else the automatic emblem."""
    row = None
    try:
        row = db.execute('SELECT name,emblem,logo FROM league_teams WHERE gid=? AND uid=?', (gid, str(uid))).fetchone()
    except Exception:
        row = None
    name, emblem, logo = (row or ('', None, None))
    if logo:
        try:
            with Image.open(io.BytesIO(logo)) as im:
                im = im.convert('RGBA')
                im.thumbnail((size, size), Image.Resampling.LANCZOS)
                out = Image.new('RGBA', (size, size), (0, 0, 0, 0))
                out.paste(im, ((size - im.width) // 2, (size - im.height) // 2), im)
                return out, name or ''
        except Exception:
            pass
    try:
        import json
        emblem = json.loads(emblem) if emblem else None
    except ValueError:
        emblem = None
    return emblem_image(fix(emblem, uid, name or display_name), size), name or ''


# ---- lineup card ----------------------------------------------------------------------------------------------
TIER_COLOR = {'L': '#e9c46a', 'S': '#ffb020', 'A': '#b26cff', 'B': '#3f9bff', 'C': '#8b97a8'}
BG, PANEL, PANEL2, MUTED, TEXT = '#0d131c', '#182231', '#1f2c3e', '#8fa0b6', '#eef3fa'
W, H = 1520, 900


def _font(size, bold=False):
    return ImageFont.truetype(BOLD if bold else FONT, size)


def _fit_text(d, xy, value, size, fill, bold=False, width=400, anchor='la'):
    font = _font(size, bold)
    while d.textlength(value, font=font) > width and size > 12:
        size -= 1
        font = _font(size, bold)
    if d.textlength(value, font=font) > width:
        while value and d.textlength(value + '…', font=font) > width:
            value = value[:-1]
        value += '…'
    d.text(xy, value, font=font, fill=fill, anchor=anchor)


def _portrait(player, w, h):
    photo = player.get('photo')
    path = ROOT / photo if photo else None
    if path and path.is_file():
        try:
            with Image.open(path) as im:
                im = im.convert('RGBA')
                # size by height: portraits come as 354x455 and 384x400 with the head ~22% of the height in both, so
                # fitting the width shrank the wider format (2026-11-19); a wider result is cropped at the sides
                r = h / im.height
                im = im.resize((max(1, int(im.width * r)), h), Image.Resampling.LANCZOS)
                if im.width > w:
                    left = (im.width - w) // 2
                    im = im.crop((left, 0, left + w, h))
                return im
        except Exception:
            pass
    sil = Image.new('RGBA', (w, h), (0, 0, 0, 0))   # same idea as web/silhouette.svg
    d = ImageDraw.Draw(sil)
    c = (70, 86, 108, 255)
    d.ellipse((w * .32, h * .14, w * .68, h * .50), fill=c)
    d.rounded_rectangle((w * .14, h * .56, w * .86, h * 1.2), radius=int(w * .3), fill=c)
    return sil


def _stars(d, x, y, value, size=17):
    full = max(0.0, min(5.0, float(value or 0)))
    font = _font(size, True)
    for i in range(5):
        fill = '#ffcc4d' if full >= i + .75 else ('#a68433' if full >= i + .25 else '#3a475a')
        d.text((x + i * (size + 2), y), '★', font=font, fill=fill)

# ---- legend (tier L) card: restrained black and gold - matte black, a fine double gold rule with deco corners,
#      a soft spotlight, gold-foil serif lettering, outlined badge (palette of the web draw page: #e9c46a / #fff3c4 / #8a5a12)
L_FOIL = ('#fff3c4', '#e9c46a', '#b8862b', '#e9c46a', '#f7e7a1')
L_LINE, L_DIM, L_SOFT = (214, 178, 96), (150, 122, 62), '#b39a66'
_SERIF = '/usr/share/fonts/opentype/noto/NotoSerifCJK-Bold.ttc'


def _serif(size):
    try:
        return ImageFont.truetype(_SERIF, size, index=2)   # SC face
    except OSError:
        return _font(size, True)


def _mix(stops, t):
    t = max(0.0, min(1.0, t)) * (len(stops) - 1)
    i = min(int(t), len(stops) - 2)
    a, b = _rgb(stops[i]), _rgb(stops[i + 1])
    f = t - i
    return tuple(int(a[k] + (b[k] - a[k]) * f) for k in range(3)) + (255,)


def _gradient(w, h, stops, diagonal=True):
    im = Image.new('RGBA', (max(1, w), max(1, h)))
    d = ImageDraw.Draw(im)
    if diagonal:
        n = w + h
        for k in range(n):
            d.line((k, 0, k - h, h), fill=_mix(stops, k / n), width=2)
    else:
        for y in range(h):
            d.line((0, y, w, y), fill=_mix(stops, y / max(1, h - 1)))
    return im


def _spaced(text, font, spacing):
    """Glyph positions for letter-spaced text: (width, [(x, ch)])."""
    xs, x = [], 0
    for ch in text:
        xs.append((x, ch))
        x += ImageDraw.Draw(Image.new('L', (1, 1))).textlength(ch, font=font) + spacing
    return max(0, x - spacing), xs


def _foil_text(canvas, cx, y, text, font, spacing=0, stops=L_FOIL, shadow=True):
    """Gold-foil text centred on cx (top at y), optional letter spacing and a soft dark shadow."""
    w, xs = _spaced(text, font, spacing)
    asc, desc = font.getmetrics()
    h = asc + desc + 4
    mask = Image.new('L', (int(w) + 4, h), 0)
    md = ImageDraw.Draw(mask)
    for x, ch in xs:
        md.text((x + 2, 0), ch, font=font, fill=255)
    x0 = int(cx - w / 2) - 2
    if shadow:
        sh = Image.new('RGBA', mask.size, (0, 0, 0, 0))
        sh.putalpha(mask.point(lambda v: v * 0.7))
        canvas.alpha_composite(sh, (x0 + 1, y + 2))
    canvas.paste(_gradient(mask.width, h, stops, diagonal=False), (x0, y), mask)
    return w


def _legend_card(canvas, x, top, cw, ch, role, label, p, pid, store, slot):
    from PIL import ImageFilter
    d = ImageDraw.Draw(canvas)
    # faint warm shadow under the card
    pad = 14
    sh = Image.new('RGBA', (cw + 2 * pad, ch + 2 * pad), (0, 0, 0, 0))
    ImageDraw.Draw(sh).rounded_rectangle((pad, pad + 4, cw + pad, ch + pad + 4), radius=14, fill=(201, 150, 47, 46))
    canvas.alpha_composite(sh.filter(ImageFilter.GaussianBlur(10)), (x - pad, top - pad))
    # matte black body
    body = _gradient(cw, ch, ('#17130c', '#0c0a07', '#080706'), diagonal=False)
    m = Image.new('L', (cw, ch), 0)
    ImageDraw.Draw(m).rounded_rectangle((0, 0, cw - 1, ch - 1), radius=14, fill=255)
    canvas.paste(body, (x, top), m)
    # header: spaced role caps between two hairlines
    hy = top + 20
    rw = _foil_text(canvas, x + cw / 2, hy - 11, role.upper(), _font(17, True), spacing=3, shadow=False)
    for side in (-1, 1):
        x1 = x + cw / 2 + side * (rw / 2 + 10)
        x2 = x + cw / 2 + side * (cw / 2 - 18)
        d.line((x1, hy + 1, x2, hy + 1), fill=L_DIM, width=1)
    d.text((x + cw / 2, top + 38), label, font=_font(13), fill=L_SOFT, anchor='ma')
    # portrait: soft spotlight on black, gentle floor shadow, fades into the card
    ph, py = 236, top + 58
    plate = Image.new('RGBA', (cw, ph), (0, 0, 0, 0))
    spot = Image.new('RGBA', (cw, ph), (0, 0, 0, 0))
    ImageDraw.Draw(spot).ellipse((cw * .08, ph * .02, cw * .92, ph * .92), fill=(233, 196, 106, 54))
    plate.alpha_composite(spot.filter(ImageFilter.GaussianBlur(24)))
    por = _portrait(p, cw - 24, ph - 6)
    plate.alpha_composite(por, ((cw - por.width) // 2, ph - por.height))
    fade = Image.new('L', (cw, ph), 255)
    fd = ImageDraw.Draw(fade)
    for yy in range(ph - 40, ph):   # melt the bottom of the photo into the black
        fd.line((0, yy, cw, yy), fill=int(255 * (ph - yy) / 40))
    plate.putalpha(Image.composite(plate.getchannel('A'), Image.new('L', (cw, ph), 0), fade))
    canvas.alpha_composite(plate, (x, py))
    # name in gold-foil serif
    y = py + ph + 4
    size = 30
    font = _serif(size)
    while _spaced(p['name'], font, 0.5)[0] > cw - 26 and size > 14:
        size -= 1
        font = _serif(size)
    _foil_text(canvas, x + cw / 2, y, p['name'], font, spacing=0.5)
    y += 46
    # era between hairlines
    era = p.get('era')
    off = role != store.position(pid)
    if era or off:
        t = (f'{era}  巅峰' if era else '') + ('  ·  ' if era and off else '') + (f'此位置 {store.grade_at(pid, role)} 级' if off else '')
        ew = d.textlength(t, font=_font(13))
        d.text((x + cw / 2, y), t, font=_font(13), fill='#ffb23a' if off else L_SOFT, anchor='ma')
        for side in (-1, 1):
            d.line((x + cw / 2 + side * (ew / 2 + 8), y + 9, x + cw / 2 + side * (ew / 2 + 30), y + 9), fill=L_DIM, width=1)
    y += 24
    # outlined badge
    lab = f'传 说 · {eco.POSITION_ZH.get(store.position(pid), "")}'
    bf = _serif(16)
    bw = d.textlength(lab, font=bf) + 30
    d.rounded_rectangle((x + (cw - bw) / 2, y, x + (cw + bw) / 2, y + 28), radius=14, outline=L_LINE, width=1)
    _foil_text(canvas, x + cw / 2, y + 3, lab, bf, shadow=False)
    y += 38
    star = slot['rating'] if slot else store.lineup_fit(pid).get(role, 0)
    _stars(d, x + 37, y, star)
    d.text((x + cw - 37, y), f'{star:.2f}', font=_font(17, True), fill=L_SOFT, anchor='ra')
    y += 28
    _fit_text(d, (x + cw // 2, y), (p.get('team') or '自由选手') + f'  ·  日薪 {money(eco.SALARY["L"])}', 13, L_SOFT, False, cw - 44, 'ma')
    if slot:
        title, detail = player_training.training_text(slot)
        _fit_text(d, (x + cw // 2, y + 35), title, 20, L_SOFT, True, cw - 28, 'ma')
        if detail:
            _fit_text(d, (x + cw // 2, y + 64), detail, 15, L_SOFT, False, cw - 28, 'ma')
    # fine double gold rule + art-deco corners
    gold = _gradient(cw + 2, ch + 2, L_FOIL)
    for inset, wdt, r in ((0, 2, 14), (6, 1, 9)):
        ring = Image.new('L', (cw + 2, ch + 2), 0)
        ImageDraw.Draw(ring).rounded_rectangle((inset, inset, cw + 1 - inset, ch + 1 - inset), radius=r, outline=255, width=wdt)
        canvas.paste(gold, (x - 1, top - 1), ring)
    c = 14
    for (cx, cy, sx, sy) in ((x + 10, top + 10, 1, 1), (x + cw - 10, top + 10, -1, 1), (x + 10, top + ch - 10, 1, -1), (x + cw - 10, top + ch - 10, -1, -1)):
        d.line((cx, cy, cx + sx * c, cy), fill=L_LINE, width=2)
        d.line((cx, cy, cx, cy + sy * c), fill=L_LINE, width=2)
        d.polygon([(cx + sx * 4, cy + sy * 4 - 3), (cx + sx * 4 + 3, cy + sy * 4), (cx + sx * 4, cy + sy * 4 + 3), (cx + sx * 4 - 3, cy + sy * 4)], fill=L_LINE)


def _coach_card(canvas, x, top, cw, ch, cid, *, youth=False):
    """教练栏 (2026-11-20): the fielded coach (coaches.py) next to the five cards; empty slot shows the no-coach penalty."""
    d = ImageDraw.Draw(canvas)
    c = coaches.BY_ID.get(cid) if cid else None
    pen = coaches.penalty_of(cid)
    pen_txt = '首发属性不扣' if not pen else f'首发每项属性 −{pen:g}'
    if not c:
        d.rounded_rectangle((x, top, x + cw, top + ch), radius=16, outline='#33445a', width=2, fill='#141d2a')
        d.text((x + cw // 2, top + 30), 'COACH', font=_font(24, True), fill=MUTED, anchor='ma')
        d.text((x + cw // 2, top + 62), '教练', font=_font(18), fill=MUTED, anchor='ma')
        d.text((x + cw // 2, top + ch // 2), '未上教练', font=_font(32, True), fill='#4b5d75', anchor='mm')
        d.text((x + cw // 2, top + ch // 2 + 44), pen_txt, font=_font(17, True), fill='#ff7b1c', anchor='mm')
        if not youth:
            d.text((x + cw // 2, top + ch // 2 + 74), '#教练 上阵 名字', font=_font(15), fill='#4b5d75', anchor='mm')
        return
    col = TIER_COLOR[c['tier']]
    d.rounded_rectangle((x, top, x + cw, top + ch), radius=16, fill=PANEL)
    d.rounded_rectangle((x, top, x + cw, top + 44), radius=16, fill=PANEL2)
    d.rectangle((x, top + 28, x + cw, top + 44), fill=PANEL2)
    d.text((x + 14, top + 10), 'COACH', font=_font(20, True), fill=TEXT)
    d.text((x + cw - 14, top + 12), '教练', font=_font(17), fill=MUTED, anchor='ra')
    ph = 250
    plate = Image.new('RGBA', (cw, ph), (0, 0, 0, 0))
    pd = ImageDraw.Draw(plate)
    r, g, b, _ = _rgb(col)
    for yy in range(ph):
        pd.line((0, yy, cw, yy), fill=(r, g, b, int(10 + 60 * yy / ph)))
    por = _portrait({'photo': f'assets/coaches/{cid}.png'}, cw - 16, ph - 8)
    plate.alpha_composite(por, ((cw - por.width) // 2, ph - por.height))
    canvas.alpha_composite(plate, (x, top + 44))
    d.rectangle((x, top + 44 + ph - 3, x + cw, top + 44 + ph), fill=col)
    y = top + 44 + ph + 14
    _fit_text(d, (x + cw // 2, y), c['name'], 30, TEXT, True, cw - 20, 'ma')
    y += 44
    lab = f'{c["tier"]}·教练'
    bw = d.textlength(lab, font=_font(19, True)) + 22
    d.rounded_rectangle((x + (cw - bw) / 2, y, x + (cw + bw) / 2, y + 30), radius=8, fill=col)
    d.text((x + cw // 2, y + 15), lab, font=_font(19, True), fill='#10151d', anchor='mm')
    y += 40
    d.text((x + cw // 2, y), pen_txt, font=_font(17, True), fill='#3fe0a0' if not pen else '#ffb23a', anchor='ma')
    y += 28
    d.text((x + cw // 2, y), f'执教评分 {float(c.get("score") or 0):.1f}', font=_font(16), fill=MUTED, anchor='ma')
    y += 26
    _fit_text(d, (x + cw // 2, y), c.get('team') or '自由教练', 15, MUTED, False, cw - 16, 'ma')


def render_lineup(store, gid, uid, display_name, out_dir):
    """PNG path of the manager's current lineup in this group."""
    gid, uid = str(gid), str(uid)
    youth = gid.startswith(academy.PREFIX)
    with store.connect() as db:
        db.execute('BEGIN')
        rows = dict(db.execute('SELECT role,pid FROM league_lineup WHERE gid=? AND uid=?', (gid, uid)))
        training = player_training.lineup_progress(store, db, gid, uid, rows)
        club_gid = academy.parent(gid)
        badge, team_name = team_badge(db, club_gid, uid, display_name, 168)
        title = (academy.display_name(db, club_gid, uid, main_name=team_name or display_name) if youth
                 else team_name or f'{display_name} 的战队')
        bench = reserves.public(store,db,gid,uid)
        try:
            coach = coaches.picked(db, gid, uid)
        except Exception:   # old db without the coach tables
            coach = None
        record = None
        try:
            record = db.execute('SELECT elo FROM cs_ratings WHERE gid=? AND uid=?', (gid, uid)).fetchone()
        except Exception:
            record = None
    canvas = Image.new('RGBA', (W, H), BG)
    d = ImageDraw.Draw(canvas)
    # header backdrop: faint diagonal hatching (drawn on an overlay: ImageDraw does not blend alpha)
    hatch = Image.new('RGBA', (W, 238), (0, 0, 0, 0))
    hd = ImageDraw.Draw(hatch)
    for i in range(0, W + 240, 14):
        hd.line((i, 0, i - 240, 240), fill=(255, 255, 255, 9), width=2)
    canvas.alpha_composite(hatch)
    d.rectangle((0, 238, W, 240), fill='#ffb23a')
    # header
    glow = Image.new('RGBA', (220, 220), (0, 0, 0, 0))
    ImageDraw.Draw(glow).ellipse((10, 10, 210, 210), fill=(255, 178, 58, 28))
    canvas.alpha_composite(glow, (24, 10))
    canvas.alpha_composite(badge, (50, 36))
    _fit_text(d, (250, 58), title, 58, TEXT, True, 640)
    name_hint = '' if team_name or youth else '  ·  #队名 新队名 可设置队名，队徽在抽卡网页设置'
    _fit_text(d, (252, 140), f'经理 {display_name}' + name_hint, 22, MUTED, False, 620)
    total = sum(eco.SALARY[store.tier(p)] for p in rows.values())+(bench['salary'] if bench else 0)
    filled = [r for r in ROLES if r in rows]
    fit = [training[r]['rating'] if r in training else store.lineup_fit(rows[r]).get(r, 0) for r in filled]
    rating = sum(fit) / 5 if fit else 0
    d.text((W - 50, 56), '青训阵容' if youth else 'DREAM TEAM', font=_font(20, True), fill='#ffb23a', anchor='ra')
    d.text((W - 50, 84), f'{len(filled)}/5', font=_font(56, True), fill=TEXT, anchor='ra')
    d.text((W - 50, 166), f'阵容 ★{rating:.1f}  ·  日薪 {money(total)}', font=_font(22), fill=MUTED, anchor='ra')
    if record:
        d.text((W - 50, 201), f'排位 Elo {int(record[0])}', font=_font(20), fill=MUTED, anchor='ra')
    # five cards
    cw, gap, top = 232, 14, 268
    ccw, cgap = 216, 30   # coach column, set apart by a thin rule
    x0 = (W - 5 * cw - 4 * gap - cgap - ccw) // 2
    ch = 566
    for i, (role, label) in enumerate(ROLES.items()):
        x = x0 + i * (cw + gap)
        pid = rows.get(role)
        if not pid or pid not in store.by_id:
            d.rounded_rectangle((x, top, x + cw, top + ch), radius=16, outline='#33445a', width=2, fill='#141d2a')
            d.text((x + cw // 2, top + 30), f'{role}', font=_font(24, True), fill=MUTED, anchor='ma')
            d.text((x + cw // 2, top + 62), label, font=_font(18), fill=MUTED, anchor='ma')
            d.text((x + cw // 2, top + ch // 2), '空位', font=_font(34, True), fill='#4b5d75', anchor='mm')
            d.text((x + cw // 2, top + ch // 2 + 44), '在联赛网页设置' if youth else f'#梦之队 选手:{role}', font=_font(15), fill='#4b5d75', anchor='mm')
            continue
        p = store.by_id[pid]
        tier = store.tier(pid)
        if tier == 'L':   # legend: its own black-gold card
            _legend_card(canvas, x, top, cw, ch, role, label, p, pid, store, training.get(role))
            continue
        col = TIER_COLOR[tier]
        d.rounded_rectangle((x, top, x + cw, top + ch), radius=16, fill=PANEL)
        d.rounded_rectangle((x, top, x + cw, top + 44), radius=16, fill=PANEL2)
        d.rectangle((x, top + 28, x + cw, top + 44), fill=PANEL2)
        d.text((x + 14, top + 10), role, font=_font(20, True), fill=TEXT)
        d.text((x + cw - 14, top + 12), label, font=_font(17), fill=MUTED, anchor='ra')
        # portrait on a tier-tinted plate
        ph = 250
        plate = Image.new('RGBA', (cw, ph), (0, 0, 0, 0))
        pd = ImageDraw.Draw(plate)
        r, g, b, _ = _rgb(col)
        for yy in range(ph):
            a = int(10 + 60 * yy / ph)
            pd.line((0, yy, cw, yy), fill=(r, g, b, a))
        por = _portrait(p, cw - 16, ph - 8)
        plate.alpha_composite(por, ((cw - por.width) // 2, ph - por.height))
        canvas.alpha_composite(plate, (x, top + 44))
        d.rectangle((x, top + 44 + ph - 3, x + cw, top + 44 + ph), fill=col)
        y = top + 44 + ph + 14
        _fit_text(d, (x + cw // 2, y), p['name'], 30, TEXT, True, cw - 20, 'ma')
        y += 44
        lab = f'{tier}·{eco.POSITION_ZH.get(store.position(pid), "")}'
        bw = d.textlength(lab, font=_font(19, True)) + 22
        d.rounded_rectangle((x + (cw - bw) / 2, y, x + (cw + bw) / 2, y + 30), radius=8, fill=col)
        d.text((x + cw // 2, y + 15), lab, font=_font(19, True), fill='#10151d', anchor='mm')
        y += 40
        slot = training.get(role)
        star = slot['rating'] if slot else store.lineup_fit(pid).get(role, 0)
        _stars(d, x + 30, y, star)
        d.text((x + cw - 30, y), f'{star:.2f}', font=_font(17, True), fill=TEXT, anchor='ra')
        y += 34
        off = role != store.position(pid)
        note = f'此位置 {store.grade_at(pid, role)} 级' if off else '主位置'
        d.text((x + cw // 2, y), note, font=_font(16), fill='#ffb23a' if off else MUTED, anchor='ma')
        y += 32
        if slot:
            title, detail = player_training.training_text(slot)
            d.text((x + cw // 2, y), title, font=_font(20, True),
                   fill='#70d7c7' if slot['target'] else MUTED, anchor='ma')
            if detail:
                _fit_text(d, (x + cw // 2, y + 33), detail, 15, MUTED, False, cw - 16, 'ma')
        y = top + ch - 34
        _fit_text(d, (x + cw // 2, y), (p.get('team') or '自由选手') + f' · 日薪 {money(eco.SALARY[tier])}', 15, MUTED, False, cw - 16, 'ma')
    cx = x0 + 5 * cw + 4 * gap + cgap
    d.line((cx - cgap // 2, top + 20, cx - cgap // 2, top + ch - 20), fill='#2a384b', width=2)
    _coach_card(canvas, cx, top, ccw, ch, coach, youth=youth)
    tip = '联赛网页 → 我的 → 阵容 → 青训队' if youth else '#梦之队 选手:位置 上阵  ·  #梦之队 青训 查看青训队  ·  #教练 上阵 名字'
    if bench:
        use = f'代打 {bench["role"]}' if bench['role'] in rows else '待命'
        tip = f'替补 {store.tag(bench["pid"])}  ·  {use}  ·  今日 {bench["used"]}/{bench["limit"]} 场  ·  半薪 {money(bench["salary"])}'
    d.text((W // 2, H - 26), tip, font=_font(17), fill='#5d6f86', anchor='ms')
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    now = time.time()
    for old in out_dir.glob('*.png'):   # sent within seconds; keep a short tail
        try:
            if old.stat().st_mtime < now - 600:
                old.unlink()
        except OSError:
            pass
    target = out_dir / f'{gid.replace(":", "-")}-{uid}-{int(now * 1000)}.png'
    tmp = target.with_suffix('.tmp')
    canvas.convert('RGB').save(tmp, format='PNG', optimize=True)
    tmp.replace(target)
    return target
