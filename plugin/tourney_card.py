"""Group tournament picture for the QQ group (2026-11-18): the round just published (series results with map scores and
MVP), the event's progress (bracket, GSL groups or the swiss table), the next round or the final standings.

Pure PIL in the palette and fonts of team_card.py.  Input is a `card` dict built by tournaments.py (a frozen copy of
the tournament state): {'gid', 'tid', 'st', 'status', 'next_at', 'highlight', 'now'}.  Team emblems: a manager's
uploaded logo or emblem (team_card.team_badge), real teams get the automatic emblem of their name.
"""
import io
import tempfile
import unicodedata
from functools import lru_cache
from pathlib import Path

import regex
from PIL import Image, ImageDraw, ImageFont

from .radar import FONT, BOLD
from .team_card import emblem_image, fix, team_badge, _rgb
from . import tournaments as TN

W = 1200
M = 40                                     # page margin
BG, PANEL, PANEL2, LINE = '#0d131c', '#172130', '#1f2c3e', '#2c3b51'
TEXT, MUTED, DIM = '#f3f7fc', '#afbed0', '#92a3b9'
GOLD, HUMAN, WIN, LOSS = '#ffb23a', '#ffd27a', '#45d49f', '#ff6b6b'
TIER = {'T4': '#3f9bff', 'T2': '#b26cff', 'T1': '#ffb020', 'MAJOR': '#ff5d5d'}
FMT_ZH = {'se': '单败淘汰', 'qual': '单败淘汰', 'gsl': 'GSL 小组赛 + 淘汰赛',     # team count is shown before it
          'swiss': '瑞士轮（3 胜晋级）+ 八强淘汰赛', 'daily_swiss': '3 轮瑞士 + {cut} 强单败',
          TN.DAILY_FORMAT: '三胜晋级 · 三负淘汰 · 单败决赛 BO5'}
MEDAL = {1: '#ffcc4d', 2: '#cfd8e3', 3: '#d99a5b', 4: '#d99a5b'}


@lru_cache(maxsize=160)
def _font(size, bold=False, family='text'):
    if family == 'emoji':
        return ImageFont.truetype(str(Path(__file__).with_name('NotoEmoji.ttf')), size)
    if family == 'han':
        return ImageFont.truetype(str(Path(__file__).with_name('LeagueHanSupplement.ttf')), size)
    path = BOLD if bold else FONT
    return ImageFont.truetype(path, size, index=2 if 'NotoSansCJK' in path else 0)


@lru_cache(maxsize=2048)
def _glyph(family, char):
    font = _font(28, False, family)
    missing = font.getmask('\u0378')
    glyph = font.getmask(char)
    return glyph.size != missing.size or bytes(glyph) != bytes(missing)


@lru_cache(maxsize=2048)
def _cluster(cluster):
    if cluster.isascii():
        return cluster, 'text'
    visible = [c for c in cluster if unicodedata.category(c) not in ('Cf', 'Mn', 'Me')]
    if visible and (regex.search(r'\p{Extended_Pictographic}|\p{Regional_Indicator}|\u20e3', cluster)
                    or not all(_glyph('text', c) for c in visible)):
        if all(_glyph('emoji', c) for c in visible):
            return cluster, 'emoji'
        if not all(_glyph('text', c) for c in visible):
            if all(ord(c) >= 0x20000 and _glyph('han', c) for c in visible):
                return cluster, 'han'
            plain = unicodedata.normalize('NFKC', cluster)
            if plain != cluster and all(_glyph('text', c) for c in plain):
                return plain, 'text'
            return '/'.join(f'U+{ord(c):04X}' for c in visible), 'text'
    return cluster, 'text'


def _runs(clusters, size, bold):
    groups = []
    for value, family in clusters:
        if groups and groups[-1][0] == family:
            groups[-1][1].append(value)
        else:
            groups.append((family, [value]))
    return [(''.join(parts), _font(size, bold, family)) for family, parts in groups]


def _text(d, xy, text, size, fill, width, bold=False, anchor='la'):
    clusters = [_cluster(c) for c in regex.findall(r'\X', TN.display_text(text))]
    runs = _runs(clusters, size, bold)
    length = sum(f.getlength(s) for s, f in runs)
    if length > width:
        size = max(13, int(size * width / length))
        runs = _runs(clusters, size, bold)
        length = sum(f.getlength(s) for s, f in runs)
        if length > width:
            lo, hi = 0, len(clusters)
            while lo < hi:
                mid = (lo + hi + 1) // 2
                candidate = _runs(clusters[:mid] + [('…', 'text')], size, bold)
                if sum(f.getlength(s) for s, f in candidate) <= width:
                    lo = mid
                else:
                    hi = mid - 1
            runs = _runs(clusters[:lo] + [('…', 'text')], size, bold)
            length = sum(f.getlength(s) for s, f in runs)
    x, y = xy
    x -= {'l': 0, 'm': length / 2, 'r': length}[anchor[0]]
    for s, f in runs:
        d.text((x, y), s, font=f, fill=fill, anchor='l' + anchor[1])
        x += f.getlength(s)


class _Badges:
    """Team emblems of one picture (cached per team and size)."""

    def __init__(self, connect, gid, teams):
        self.connect, self.gid, self.teams, self.cache = connect, str(gid), teams, {}

    def get(self, i, size):
        key = (i, size)
        if key not in self.cache:
            t = self.teams[i]
            img = None
            if t.get('uid') and self.connect is not None:
                try:
                    with self.connect() as db:
                        img, _ = team_badge(db, self.gid, t['uid'], t['name'], size)
                except Exception:
                    img = None
            if img is None:
                img = emblem_image(fix(None, t.get('key') or t['name'], t['name']), size)
            self.cache[key] = img
        return self.cache[key]


def _local(ts):
    return TN._local(ts)


# ---------------------------------------------------------------- sections

def _header(canvas, d, card):
    st, tid = card['st'], card['tid']
    k = TN.KINDS[st['kind']]
    H = 186
    hatch = Image.new('RGBA', (W, H), (0, 0, 0, 0))
    hd = ImageDraw.Draw(hatch)
    for i in range(0, W + 260, 14):
        hd.line((i, 0, i - 260, 260), fill=(255, 255, 255, 8), width=2)
    canvas.alpha_composite(hatch)
    col = TIER.get(st.get('tier'), GOLD)
    r, g, b, _ = _rgb(col)
    glow = Image.new('RGBA', (W, H), (0, 0, 0, 0))
    gd = ImageDraw.Draw(glow)
    for x in range(0, 520):
        gd.line((x, 0, x, H), fill=(r, g, b, int(46 * (1 - x / 520) ** 2)))
    canvas.alpha_composite(glow)
    d.rectangle((0, H - 4, W, H), fill=col)
    chip = f'{st.get("tier", "")}  ·  {k["name"]}'
    cw = d.textlength(chip, font=_font(19, True)) + 28
    d.rounded_rectangle((M, 30, M + cw, 62), radius=8, fill=col)
    d.text((M + 14, 46), chip, font=_font(19, True), fill='#0d131c', anchor='lm')
    _text(d, (M, 76), st['name'], 52, TEXT, 640, True)
    pool = st.get('prize', TN.event_prize(st['kind'], len(st['teams'])))   # per-event pool; states before 2026-11-19 have none
    prize = f'奖池 {TN._fmt_money(pool)}' if pool else ('2 个周赛席位' if st.get('circuit') else '前 4 名群友获周赛席位')
    n = st.get('size') or len(st['teams'])
    fmt = TN.event_format(st['kind'], st)
    label = FMT_ZH.get(fmt, '').format(cut=st.get('playoff_size'))
    d.text((M + 2, 148), f'#{tid}  ·  {n} 队  ·  {label}  ·  {prize}',
           font=_font(20), fill=MUTED)
    # right: what this picture reports
    hi = card.get('highlight')
    rounds = st['rounds']
    if card['status'] == 'finished':
        cap, big = ('GRAND FINAL', '决赛战报') if card.get('grand_final') else ('FINAL', '赛事结束')
    elif hi is not None and 0 <= hi < len(rounds):
        cap, big = 'ROUND REPORT', rounds[hi]['label'] + ' 战报'
    else:
        cap, big = 'LIVE', '赛事进行中'
    d.text((W - M, 42), cap, font=_font(18, True), fill=col, anchor='ra')
    _text(d, (W - M, 70), big, 40, TEXT, 420, True, 'ra')
    when = rounds[hi]['at'] if hi is not None and 0 <= hi < len(rounds) else card['now']
    d.text((W - M, 150), f'{_local(when):%m月%d日 %H:%M}', font=_font(20), fill=MUTED, anchor='ra')
    return H + 28


def _section(d, y, title, right=''):
    d.rectangle((M, y + 4, M + 6, y + 30), fill=GOLD)
    _text(d, (M + 18, y + 17), title, 26, TEXT, 510, True, 'lm')
    if right:
        _text(d, (W - M, y + 17), right, 19, MUTED, 550, False, 'rm')
    return y + 50


def _match_card(canvas, d, bad, T, m, x, y, w, big=False):
    h = 150 if big else 128
    human = T[m['a']].get('uid') or T[m['b']].get('uid')
    d.rounded_rectangle((x, y, x + w, y + h), radius=14, fill=PANEL, outline=LINE, width=2)
    if human:
        d.rounded_rectangle((x, y, x + 6, y + h), radius=3, fill=HUMAN)
    es = 40 if big else 34
    rows = [(m['a'], m['score'][0]), (m['b'], m['score'][1])]
    for k, (i, sc) in enumerate(rows):
        ry = y + 12 + k * (es + 10)
        won = m['winner'] == i
        canvas.alpha_composite(bad.get(i, es), (x + 18, ry))
        t = T[i]
        name = ('★ ' if t.get('uid') else '') + t['name']
        fill = (HUMAN if t.get('uid') else TEXT) if won else MUTED
        _text(d, (x + 30 + es, ry + es // 2), name, 26 if big else 23, fill, w - es - 140, won, 'lm')
        if won:
            d.text((x + w - 70, ry + es // 2), 'WIN', font=_font(14, True), fill=WIN, anchor='rm')
        d.text((x + w - 22, ry + es // 2), str(sc), font=_font(34 if big else 30, True), fill=GOLD if won else MUTED, anchor='rm')
    fy = y + h - 22
    maps = '   '.join(f'{mp["name"]} {mp["score"][0]}:{mp["score"][1]}' for mp in m.get('maps', []))
    _text(d, (x + 18, fy), maps, 16, MUTED, (w - 48) * 0.62, False, 'lm')
    if m.get('mvp'):
        rt = m.get('mvp_rating')
        mvp = f'MVP {m["mvp"]}' + (f' {rt:.2f}' if isinstance(rt, (int, float)) else '')
        _text(d, (x + w - 18, fy), mvp, 16, GOLD, (w - 48) * 0.38, True, 'rm')
    return h


def _round_section(canvas, d, bad, card, y):
    st = card['st']
    hi = card.get('highlight')
    if hi is None or not (0 <= hi < len(st['rounds'])):
        return y
    rnd = st['rounds'][hi]
    T = st['teams']
    mids = [str(m['mid']) for m in rnd['matches'] if m.get('mid')]
    detail = (f'{len(rnd["matches"])} 场 BO{rnd["matches"][0].get("best_of", 3)}  ·  回放 #' +
              '、#'.join(mids[:6])[:60] + (' 等' if len(mids) > 6 else '')) if rnd['matches'] else '本轮轮空'
    y = _section(d, y, f'本轮战报 · {rnd["label"]}', detail)
    if (bye := rnd.get('bye')) is not None:
        _text(d, (M, y + 15), f'{T[bye]["name"]} 轮空（计 1 胜）', 20, MUTED, W - 2 * M, False, 'lm')
        y += 40
    ms = rnd['matches']
    if len(ms) == 1:
        h = _match_card(canvas, d, bad, T, ms[0], M, y, W - 2 * M, big=True)
        return y + h + 30
    cw, gap = (W - 2 * M - 20) // 2, 20
    h = 0
    for k, m in enumerate(ms):
        x = M + (k % 2) * (cw + gap)
        yy = y + (k // 2) * (128 + 14)
        h = _match_card(canvas, d, bad, T, m, x, yy, cw)
    return y + ((len(ms) + 1) // 2) * (h + 14) + 16


# ---- bracket (single elimination: daily, qualifier, playoffs of weekly / major)

def _se_rounds(st):
    if TN.event_format(st['kind'], st) in ('se', 'qual'):
        return list(st['rounds'])
    return [r for r in st['rounds'] if r['matches'] and r['matches'][0].get('stage') != 'GROUP']


def _col_label(st, n_matches, first):
    if st['kind'] == 'qualifier':
        return f'{n_matches * 2} 进 {n_matches}'
    return {8: '16 强', 4: '八强', 2: '半决赛', 1: '决赛'}.get(n_matches, f'{n_matches * 2} 强')


def _bracket(canvas, d, bad, card, y, pending):
    st = card['st']
    T = st['teams']
    se = _se_rounds(st)
    pend = pending if (pending and st['phase']['type'] == 'se') else None
    draw = st.get('playoff_draw')
    if draw:
        n0 = len(draw) // 2
    elif se:
        n0 = len(se[0]['matches'])
    elif pend:
        n0 = len(pend)
    else:
        return y
    stop = (2 if st.get('circuit') else 4) if st['kind']=='qualifier' else 1
    cols = []
    m = n0
    while m * 2 > stop:
        cols.append(m)
        m //= 2
    hi = card.get('highlight')
    hi_round = st['rounds'][hi] if hi is not None and 0 <= hi < len(st['rounds']) else None
    title = '晋级之路' if stop == 1 else f'晋级之路（{stop} 个周赛席位）'
    y = _section(d, y, title)
    ncol = len(cols) + 1
    colw = (W - 2 * M) / ncol
    small = ncol >= 6                      # 32-team 每日杯: 32 强 / 16 强 / 八强 / 半决赛 / 决赛 / 冠军
    bw = int(colw - (22 if small else 30))
    bh = 52 if small else 60
    H = max(cols[0] * (62 if small else 74), 300)
    top = y + 34
    centers = []
    for c, n in enumerate(cols):
        x = int(M + c * colw)
        d.text((x + bw // 2, y + 10), _col_label(st, n, c == 0), font=_font(18, True), fill=MUTED, anchor='mm')
        cs = []
        rnd = se[c] if c < len(se) else None
        pairs = None
        if rnd is None and pend is not None and c == len(se):
            pairs = pend
        game_index = 0
        for j in range(n):
            cy = top + (j + 0.5) * H / n
            cs.append(cy)
            bx, by = x, int(cy - bh / 2)
            if c == 0 and draw and None in draw[j*2:j*2+2]:
                a, b = draw[j*2:j*2+2]
                _bracket_box(canvas, d, bad, T, bx, by, bw, bh, [(a, None), (b, None)], a if b is None else b, False, small=small, empty='轮空')
            elif rnd is not None:
                mt = rnd['matches'][game_index]
                game_index += 1
                hl = rnd is hi_round
                _bracket_box(canvas, d, bad, T, bx, by, bw, bh, [(mt['a'], mt['score'][0]), (mt['b'], mt['score'][1])], mt['winner'], hl, small=small)
            elif pairs is not None:
                a, b = pairs[game_index][:2]
                game_index += 1
                _bracket_box(canvas, d, bad, T, bx, by, bw, bh, [(a, None), (b, None)], None, False, pending=True, small=small)
            else:
                _bracket_box(canvas, d, bad, T, bx, by, bw, bh, [(None, None), (None, None)], None, False, small=small)
            if c + 1 < ncol:
                nx = int(M + (c + 1) * colw)
                if c + 1 < len(cols):
                    ny = top + (j // 2 + 0.5) * H / (n // 2)     # winner meets the neighbour in the next round
                else:
                    ny = top + (j + 0.5) * H / n                 # last round: each box feeds one final slot
                mx = bx + bw + (11 if small else 14)
                d.line((bx + bw, cy, mx, cy), fill=LINE, width=2)
                d.line((mx, cy, mx, ny), fill=LINE, width=2)
                d.line((mx, ny, nx, ny), fill=LINE, width=2)
        centers.append(cs)
    # final column: champion / qualified teams
    x = int(M + len(cols) * colw)
    d.text((x + bw // 2, y + 10), '冠军' if stop == 1 else f'最后 {stop} 队', font=_font(18, True), fill=GOLD, anchor='mm')
    last = se[len(cols) - 1] if len(se) >= len(cols) else None
    winners = [mt['winner'] for mt in last['matches']] if last else [None] * stop
    for j, wi in enumerate(winners):
        cy = top + (j + 0.5) * H / len(winners)
        bx, by = x, int(cy - 34)
        if wi is None:
            d.rounded_rectangle((bx, by, bx + bw, by + 68), radius=12, outline=LINE, width=2, fill='#121a26')
            d.text((bx + bw // 2, by + 34), '?', font=_font(30, True), fill=DIM, anchor='mm')
            continue
        d.rounded_rectangle((bx, by, bx + bw, by + 68), radius=12, fill='#2a2312' if stop == 1 else PANEL2,
                            outline=GOLD, width=3 if stop == 1 else 2)
        canvas.alpha_composite(bad.get(wi, 44), (bx + 12, by + 12))
        t = T[wi]
        _text(d, (bx + 66, by + 34), ('★ ' if t.get('uid') else '') + t['name'], 20 if small else 22, HUMAN if t.get('uid') else TEXT, bw - 76, True, 'lm')
    return top + H + 26


def _bracket_box(canvas, d, bad, T, x, y, w, h, rows, winner, hl, pending=False, small=False, empty='待定'):
    es, fs, ss = (18, 15, 17) if small else (20, 17, 19)    # emblem, name and score sizes
    if pending:
        d.rounded_rectangle((x, y, x + w, y + h), radius=10, fill='#141d2a', outline='#3e5068', width=2)
    else:
        d.rounded_rectangle((x, y, x + w, y + h), radius=10, fill=PANEL, outline=GOLD if hl else None, width=2 if hl else 0)
    rh = h // 2
    for k, (i, sc) in enumerate(rows):
        ry = y + k * rh
        if k:
            d.line((x + 8, ry, x + w - 8, ry), fill=LINE, width=1)
        if i is None:
            d.text((x + 12, ry + rh // 2), empty, font=_font(fs - 1), fill=DIM, anchor='lm')
            continue
        canvas.alpha_composite(bad.get(i, es), (x + 8, ry + (rh - es) // 2))
        t = T[i]
        won = winner == i
        lost = winner is not None and not won
        fill = '#66758a' if lost else (HUMAN if t.get('uid') else TEXT)
        _text(d, (x + 14 + es, ry + rh // 2), ('★' if t.get('uid') else '') + t['name'], fs, fill, w - 50 - es, won, 'lm')
        if sc is not None:
            d.text((x + w - 10, ry + rh // 2), str(sc), font=_font(ss, True), fill=GOLD if won else '#59677b', anchor='rm')
        elif pending:
            d.text((x + w - 10, ry + rh // 2), '·', font=_font(ss, True), fill=DIM, anchor='rm')


# ---- GSL groups and the swiss table

def _group_records(st):
    rec = {}
    for r in st['rounds']:
        for m in r['matches']:
            if m.get('stage') != 'GROUP':
                continue
            for i in (m['a'], m['b']):
                rec.setdefault(i, [0, 0])
            rec[m['winner']][0] += 1
            rec[m['b'] if m['winner'] == m['a'] else m['a']][1] += 1
    return rec


def _groups(canvas, d, bad, card, y):
    st = card['st']
    ph = st['phase']
    groups = ph.get('groups') if ph.get('type') == 'gsl' else None
    if not groups:
        return y
    T = st['teams']
    rec = _group_records(st)
    G = len(groups)                        # 4 groups (16 teams) or 8 groups in two rows (32 teams, 2026-11-19)
    y = _section(d, y, 'GSL 小组赛', '每组前 2 名进入' + f'{2 * G} 强')
    gw = (W - 2 * M - 3 * 16) // 4
    y0 = y
    for gi, g in enumerate(groups):
        x = M + (gi % 4) * (gw + 16)
        y = y0 + (gi // 4) * (250 + 16)
        d.rounded_rectangle((x, y, x + gw, y + 250), radius=14, fill=PANEL)
        d.text((x + 16, y + 22), f'{chr(65+gi)} 组', font=_font(22, True), fill=GOLD, anchor='lm')

        def status(i):
            if g.get('first') == i:
                return 0, '第 1 出线', WIN
            if g.get('second') == i:
                return 1, '第 2 出线', WIN
            if str(i) in st['place']:
                return 3, '淘汰', LOSS
            return 2, '', MUTED
        order = sorted(g['teams'], key=lambda i: (status(i)[0], -rec.get(i, [0, 0])[0], rec.get(i, [0, 0])[1], T[i]['seed']))
        for k, i in enumerate(order):
            ry = y + 50 + k * 48
            canvas.alpha_composite(bad.get(i, 30), (x + 12, ry + 4))
            t = T[i]
            s = status(i)
            out = s[0] == 3
            _text(d, (x + 50, ry + 19), t['name'], 18, '#66758a' if out else (HUMAN if t.get('uid') else TEXT), gw - 130, not out, 'lm')
            w_, l_ = rec.get(i, [0, 0])
            d.text((x + gw - 14, ry + (10 if s[1] else 19)), f'{w_}-{l_}', font=_font(18, True), fill=TEXT if not out else '#66758a',
                   anchor='rm' if not s[1] else 'rt')
            if s[1]:
                d.text((x + gw - 14, ry + 40), s[1], font=_font(13, True), fill=s[2], anchor='rb')
    return y + 250 + 26


def _swiss(canvas, d, bad, card, y):
    st = card['st']
    ph = st['phase']
    rec = ph.get('rec') if ph.get('type') == 'swiss' else ph.get('swiss')
    if not rec or ph.get('type') != 'swiss':
        return y
    T = st['teams']
    y = _section(d, y, '瑞士轮战绩', '3 胜晋级八强  ·  3 负淘汰')
    order = sorted(rec, key=lambda i: (-rec[i][0], rec[i][1], T[int(i)]['seed']))
    cw = (W - 2 * M - 20) // 2
    for k, si in enumerate(order):
        i = int(si)
        w_, l_ = rec[si]
        x = M + (k // 8) * (cw + 20)
        ry = y + (k % 8) * 50
        d.rounded_rectangle((x, ry, x + cw, ry + 42), radius=10, fill=PANEL)
        canvas.alpha_composite(bad.get(i, 30), (x + 10, ry + 6))
        t = T[i]
        out = l_ >= 3
        _text(d, (x + 50, ry + 21), ('★ ' if t.get('uid') else '') + t['name'], 19, '#66758a' if out else (HUMAN if t.get('uid') else TEXT), cw - 200, not out, 'lm')
        tag, col = ('晋级', WIN) if w_ >= 3 else (('淘汰', LOSS) if out else ('', MUTED))
        if tag:
            d.text((x + cw - 76, ry + 21), tag, font=_font(15, True), fill=col, anchor='rm')
        d.text((x + cw - 14, ry + 21), f'{w_}-{l_}', font=_font(22, True), fill=TEXT if not out else '#66758a', anchor='rm')
    return y + 8 * 50 + 20


def _daily_swiss(canvas, d, bad, card, y):
    st = card['st']
    three_wins = st.get('format') == TN.DAILY_FORMAT
    cut = st.get('playoff_size') or min(16, len(st['teams']))
    complete = st['phase']['type'] != 'daily_swiss'
    title = '瑞士轮晋级名单' if complete else '瑞士轮暂列排名'
    note = '三胜晋级，三负淘汰' if three_wins else f'前 {cut} 名晋级'
    y = _section(d, y, title, note + ' · 完整排名见联赛网页')
    cw = (W - 2 * M - 20) // 2
    for k, row in enumerate(TN.daily_swiss_standings(st)[:cut]):
        i = row['team']
        team = st['teams'][i]
        x = M + (k % 2) * (cw + 20)
        ry = y + (k // 2) * 46
        d.rounded_rectangle((x, ry, x + cw, ry + 40), radius=8, fill=PANEL)
        d.text((x + 20, ry + 20), str(k + 1), font=_font(16, True), fill=GOLD, anchor='mm')
        canvas.alpha_composite(bad.get(i, 28), (x + 40, ry + 6))
        _text(d, (x + 78, ry + 20), team['name'], 19, HUMAN if team.get('uid') else TEXT, cw - 230, True, 'lm')
        opp = str(row['opponents']) if three_wins else f'{row["opponents"]:.2f}'
        score = f'{row["wins"]}-{row["losses"]}  ·  {opp}  ·  {row["map_diff"]:+d}'
        d.text((x + cw - 14, ry + 20), score, font=_font(18), fill=TEXT, anchor='rm')
    y += ((cut + 1) // 2) * 46
    d.text((W - M, y + 8), '战绩  ·  ' + ('对手总胜场' if three_wins else '对手平均胜场') + '  ·  净胜地图', font=_font(15), fill=MUTED, anchor='rt')
    return y + 30


# ---- next round / final standings

def _next(canvas, d, bad, card, y, pending, label):
    st = card['st']
    if card['status'] != 'running' or not pending:
        return y
    at = card.get('next_at')
    eta = f'约 {_local(at):%H:%M} 公布' if at else '3D 模拟中，算完即公布'
    T = st['teams']
    if st['phase']['type'] == 'se':
        d.rounded_rectangle((M, y, W - M, y + 56), radius=12, fill=PANEL2)
        d.text((M + 20, y + 28), f'下一轮：{label}', font=_font(22, True), fill=TEXT, anchor='lm')
        d.text((W - M - 20, y + 28), f'{eta}  ·  对阵见上方晋级之路', font=_font(19), fill=MUTED, anchor='rm')
        return y + 56 + 26
    y = _section(d, y, f'下一轮 · {label}', eta)
    if st['phase']['type'] == 'daily_swiss':
        _, bye = TN._daily_pairings(st)
        if bye is not None:
            _text(d, (M, y + 15), f'{T[bye]["name"]} 本轮轮空', 20, MUTED, W - 2 * M, False, 'lm')
            y += 40
    cw = (W - 2 * M - 20) // 2
    for k, (a, b, _) in enumerate(pending):
        x = M + (k % 2) * (cw + 20)
        ry = y + (k // 2) * 50
        d.rounded_rectangle((x, ry, x + cw, ry + 42), radius=10, fill='#141d2a', outline='#3e5068', width=1)
        canvas.alpha_composite(bad.get(a, 28), (x + 10, ry + 7))
        canvas.alpha_composite(bad.get(b, 28), (x + cw - 38, ry + 7))
        ta, tb = T[a], T[b]
        _text(d, (x + 46, ry + 21), ('★' if ta.get('uid') else '') + ta['name'], 18, HUMAN if ta.get('uid') else TEXT, cw / 2 - 74, True, 'lm')
        d.text((x + cw / 2, ry + 21), 'VS', font=_font(16, True), fill=GOLD, anchor='mm')
        _text(d, (x + cw - 46, ry + 21), ('★' if tb.get('uid') else '') + tb['name'], 18, HUMAN if tb.get('uid') else TEXT, cw / 2 - 74, True, 'rm')
    return y + ((len(pending) + 1) // 2) * 50 + 20


def _standings(canvas, d, bad, card, y):
    st = card['st']
    if card['status'] != 'finished' or not st['place']:
        return y
    T = st['teams']
    ranked = sorted(st['place'].items(), key=lambda kv: (kv[1][0], T[int(kv[0])]['seed']))
    show = [(int(i), lo, hi) for i, (lo, hi) in ranked if lo <= 4 or T[int(i)].get('uid')]
    y = _section(d, y, '最终排名', '★ 为本群经理')
    cw = (W - 2 * M - 20) // 2
    for k, (i, lo, hi) in enumerate(show):
        x = M + (k % 2) * (cw + 20)
        ry = y + (k // 2) * 58
        t = T[i]
        d.rounded_rectangle((x, ry, x + cw, ry + 50), radius=12, fill=PANEL2 if lo <= 2 else PANEL)
        col = MEDAL.get(lo, MUTED)
        place = f'{lo}' if lo == hi else f'{lo}-{hi}'
        d.rounded_rectangle((x + 10, ry + 9, x + 74, ry + 41), radius=8, fill=col if lo <= 4 else '#2a374a')
        d.text((x + 42, ry + 25), place, font=_font(19, True), fill='#10151d' if lo <= 4 else TEXT, anchor='mm')
        canvas.alpha_composite(bad.get(i, 32), (x + 84, ry + 9))
        _text(d, (x + 126, ry + 25), ('★ ' if t.get('uid') else '') + t['name'], 20, HUMAN if t.get('uid') else TEXT, cw - 330, True, 'lm')
        prize, pts = TN.event_reward(st, i, lo, hi)
        if t.get('uid'):
            if st.get('seat_target'):
                seat = TN.KINDS[st['seat_target']]['name']+'席位' if i in st['seats'] else None
            elif st['kind'] == 'qualifier' and 'seats' in st:
                seat = '周赛席位' if i in st['seats'] else None
            else:
                seat = {'qualifier': '周赛席位', 'weekly': 'Major 席位'}.get(st['kind']) if lo <= 4 else None
            info = (f'{TN._fmt_money(prize)}  ·  ' if prize else '') + f'交手 {pts:+.2f}' + (f'  ·  {seat}' if seat else '')
        else:
            info = '真实战队'
        d.text((x + cw - 14, ry + 25), info, font=_font(17, True), fill=GOLD if t.get('uid') else MUTED, anchor='rm')
    return y + ((len(show) + 1) // 2) * 58 + 18


def _final_scorecard(canvas, d, bad, card, y):
    st = card['st']
    match = st['rounds'][-1]['matches'][0]
    d.rounded_rectangle((M, y, W-M, y+242), radius=22, fill=PANEL, outline=LINE, width=2)
    for side, i in enumerate((match['a'], match['b'])):
        cx = 264 if side == 0 else W-264
        won = i == match['winner']
        tint = GOLD if won else MUTED
        d.rounded_rectangle((cx-53, y+17, cx+53, y+123), radius=23, fill=PANEL2, outline=tint, width=2)
        canvas.alpha_composite(bad.get(i, 84), (cx-42, y+28))
        _text(d, (cx, y+157), st['teams'][i]['name'], 37, TEXT, 382, True, 'mm')
        d.rounded_rectangle((cx-45, y+191, cx+45, y+224), radius=16, fill=tint)
        d.text((cx, y+207), '冠军' if won else '亚军', font=_font(20, True), fill=BG, anchor='mm')
    for x in (466, W-466):
        d.line((x, y+50, x, y+189), fill=LINE, width=2)
    d.text((W//2, y+66), '总比分', font=_font(22), fill=MUTED, anchor='mm')
    d.text((W//2, y+131), ' : '.join(str(s) for s in match['score']), font=_font(63, True), fill=TEXT, anchor='mm')
    y += 272
    maps = match.get('maps') or []
    if maps:
        y = _section(d, y, '地图比分', f'BO{match.get("best_of", 3)}' + (f' #{match["mid"]}' if match.get('mid') else ''))
        gap = 16
        w = (W - M*2 - (len(maps)-1)*gap) // len(maps)
        for n, row in enumerate(maps):
            x = M + n*(w+gap)
            d.rounded_rectangle((x, y, x+w, y+99), radius=14, fill=PANEL2)
            _text(d, (x+w//2, y+27), row['name'], 23, MUTED, w-24, True, 'mm')
            _text(d, (x+w//2, y+70), ' : '.join(str(s) for s in row['score']), 35, TEXT, w-24, True, 'mm')
        y += 119
    if match.get('mvp'):
        d.rounded_rectangle((M, y, W-M, y+68), radius=12, fill='#26241f')
        d.text((M+22, y+34), 'MVP', font=_font(23, True), fill=GOLD, anchor='lm')
        _text(d, (M+102, y+34), match['mvp'], 30, TEXT, 715, True, 'lm')
        rating = match.get('mvp_rating')
        if isinstance(rating, (int, float)):
            d.text((W-M-22, y+34), f'评分  {rating:.2f}', font=_font(22), fill=GOLD, anchor='rm')
        y += 88
    return y


def render(card, connect=None):
    """PNG bytes of the tournament picture described by `card` (see the module docstring)."""
    st = card['st']
    final = card.get('grand_final')
    canvas = Image.new('RGBA', (W, 1024 if final else 4200 + 140 * max(0, len(st['teams']) - 16)), BG)
    d = ImageDraw.Draw(canvas)
    bad = _Badges(connect, card['gid'], st['teams'])
    pending, label = None, ''
    if card['status'] == 'running' and st.get('phase'):
        pending = TN.TourneyStore._pairs(None, st)
        if pending:
            label = TN.TourneyStore._round_label(None, st, pending)
    y = _header(canvas, d, card)
    if final:
        y = _final_scorecard(canvas, d, bad, card, y)
    else:
        y = _round_section(canvas, d, bad, card, y)
        if st['phase'] and st['phase'].get('type') == 'gsl':
            y = _groups(canvas, d, bad, card, y)
        elif st['phase'] and st['phase'].get('type') == 'swiss':
            y = _swiss(canvas, d, bad, card, y)
        elif st.get('swiss_state'):
            y = _daily_swiss(canvas, d, bad, card, y)
        y = _bracket(canvas, d, bad, card, y, pending)
        y = _next(canvas, d, bad, card, y, pending, label)
        y = _standings(canvas, d, bad, card, y)
    d.line((M, y, W - M, y), fill=LINE, width=1)
    d.text((W // 2, y + 30), f'3D 回放：#联赛网页 → 赛事     ·     完整对阵与排名：#对阵 {card["tid"]}',
           font=_font(18), fill=DIM, anchor='mm')
    out = canvas.crop((0, 0, W, y + 60)).convert('RGB')
    buf = io.BytesIO()
    out.save(buf, 'PNG', optimize=True)
    return buf.getvalue()


def render_file(card, connect, out_dir):
    """render() saved under out_dir (old pictures beyond the newest 60 are removed); returns the path."""
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    data = render(card, connect)
    with tempfile.NamedTemporaryFile(dir=out_dir, prefix=f'{card["gid"]}-{card["tid"]}-', suffix='.tmp', delete=False) as f:
        tmp = Path(f.name)
    path = tmp.with_suffix('.png')
    try:
        with tmp.open('wb') as f:
            f.write(data)
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)
    old = []
    for p in out_dir.glob('*.png'):
        try:
            old.append((p.stat().st_mtime_ns, p))
        except FileNotFoundError:
            continue
    for _, p in sorted(old)[:-60]:
        try:
            p.unlink()
        except OSError:
            pass
    return path
