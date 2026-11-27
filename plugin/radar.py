import hashlib
import json
import math
import re
from datetime import datetime
from zoneinfo import ZoneInfo
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from . import mod_ratings

AXES = [('kills', '击杀'), ('damage', '伤害'), ('first_kills', '首杀'),
        ('assists', '助攻'), ('trade_kills', '补枪'), ('survival', '生存')]
# AstrBot container fonts first; Windows fallbacks only matter for local sample rendering.
_FONTS = (('/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc', '/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc'),
          ('C:/Windows/Fonts/msyh.ttc', 'C:/Windows/Fonts/msyhbd.ttc'),
          ('C:/Windows/Fonts/simhei.ttf', 'C:/Windows/Fonts/simhei.ttf'))
FONT, BOLD = next((pair for pair in _FONTS if Path(pair[0]).is_file()), _FONTS[0])
CARD_VERSION = 'mod-radar-3'


def panel(player, dataset):
    """Secondary view: HLTV/bo3 real-match percentile radar (the v6 card, unchanged)."""
    row=dataset.get('players',{}).get(player['id'],{})
    adjusted=bool(row.get('adjusted'))
    height=1140 if adjusted else 920
    im = Image.new('RGB', (720, height), '#141c2a')
    d = ImageDraw.Draw(im)
    def text(x, y, value, size=20, color='#c3cfde', center=False, bold=False):
        font = ImageFont.truetype(BOLD if bold else FONT, size)
        if center:
            x -= d.textlength(value, font=font)/2
        d.text((x,y),value,font=font,fill=color)
    d.rounded_rectangle((30,15,690,height-20),radius=26,fill='#202b3d')
    text(360,32,'2026 年度雷达 · '+player['name'],28,'#f2c765',True,True)
    if 'raw' not in row:
        text(360,190,'暂无完整比赛统计，未生成评分',24,center=True)
        text(360,235,'缺失数据不按零分处理',20,center=True)
        return im
    text(360,80,f"年内 {row['matches']} 场 · {row['rounds']} 回合 · 池内 {row['reference_count']} 人比较",19,center=True)
    cx,cy,radius=360,330,140
    angles=[-math.pi/2+i*math.pi/3 for i in range(6)]
    def point(angle,r):return cx+math.cos(angle)*r,cy+math.sin(angle)*r
    for ratio in [.25,.5,.75,1]:
        points=[point(a,radius*ratio) for a in angles]
        d.line(points+[points[0]],fill='#495b72',width=1)
    for a in angles:d.line([(cx,cy),point(a,radius)],fill='#495b72',width=1)
    if adjusted:
        original=[point(a,radius*row['raw_percentiles'][key]/100) for a,(key,label) in zip(angles,AXES)]
        d.line(original+[original[0]],fill='#8995a6',width=2)
    vertices=[point(a,radius*row['percentiles'][key]/100) for a,(key,label) in zip(angles,AXES)]
    overlay=Image.new('RGBA',im.size,(0,0,0,0));od=ImageDraw.Draw(overlay)
    od.polygon(vertices,fill=(76,191,215,75));im=Image.alpha_composite(im.convert('RGBA'),overlay).convert('RGB');d=ImageDraw.Draw(im)
    d.line(vertices+[vertices[0]],fill='#64d5e6',width=3)
    for x,y in vertices:d.ellipse((x-4,y-4,x+4,y+4),fill='#f2c765')
    for a,(key,label) in zip(angles,AXES):
        x,y=point(a,radius+40)
        text(x,y-20,label,22,'#eef3fa',True,True)
        text(x,y+11,f"P{row['percentiles'][key]:.0f}",18,'#64d5e6',True)
    if adjusted:text(360,545,'青色：对手强度校正后    灰色：原始百分位',18,center=True)
    # Keep original measurements inspectable alongside the calibrated estimates.
    for i,(key,label) in enumerate(AXES):
        value=row.get('adjusted',row['raw'])[key]
        value_text=f'{value*100:.1f}%' if key=='survival' else (f'{value:.1f}' if key=='damage' else f'{value:.3f}')
        unit='存活比例' if key=='survival' else ('ADR' if key=='damage' else '/回合')
        x=58+(i%2)*315;y=(590 if adjusted else 555)+(i//2)*(60 if adjusted else 44)
        text(x,y,f'{label}  {value_text} {unit}',20)
        if adjusted:
            original=row['raw'][key]
            original_text=f'{original*100:.1f}%' if key=='survival' else (f'{original:.1f}' if key=='damage' else f'{original:.3f}')
            text(x,y+25,f'原始 {original_text}',16,'#8995a6')
    dy=80 if adjusted else 0
    text(55,704+dy,f"统计口径：{row['period_start'][:10]} 至 {row['period_end'][:10]}（UTC）",17)
    text(55,734+dy,f"实际比赛：{row['first_match'][:10]} 至 {row['last_match'][:10]}",17)
    stamp=datetime.fromisoformat(row['fetched_at']).astimezone(ZoneInfo('Asia/Shanghai')).strftime('%m-%d %H:%M')
    text(55,764+dy,f'BO3.gg · {stamp} 快照 · 回合加权 · 百分位越外越高',17)
    text(55,794+dy,f"年内可用 {row['available_matches']} 场；排除缺失或异常统计 {len(row['excluded_match_ids'])} 场。",17)
    if adjusted:
        o=row['opposition']
        text(55,824+dy,f"赛前 Valve 积分覆盖 {o['coverage']:.1%} · 对阵前20回合 {o['top20_round_share']:.1%}",17)
        avg=f"{o['average_points']:.0f}" if o['average_points'] is not None else '未知'
        ref=f"{o['reference_points']:.0f}" if o['reference_points'] is not None else '未知'
        text(55,854+dy,f'已知对手平均积分 {avg} · 校正基准 {ref}（前20均值）',17)
        text(55,884+dy,'逐场使用此前月度积分；缺失、重名不明的队伍不扣分。',17)
        text(55,914+dy,'补枪未通过校正验证，保持原值；其他维度采用保守校正。',17)
        text(55,944+dy,'不是官方能力评分；角色、地图及阵容变化仍会影响结果。',17)
        text(55,974+dy,'比赛能力使用校正值；已创建比赛的阵容属性保持冻结。',17)
        return im
    stale_days=(datetime.fromisoformat(row['fetched_at'])-datetime.fromisoformat(row['last_match'])).days
    if stale_days>30:
        text(55,824+dy,f'最新可用比赛距采集已 {stale_days} 天，不代表近期状态。',17,'#f2c765')
    else:
        text(55,824+dy,'仅比较池内年内可用统计；对手、赛区和角色会影响结果。',17)
    text(55,854+dy,'非官方能力评分；不衡量指挥、KAST或残局能力。',17)
    return im


# ------------------------------------------------------------------ v7 mod-attribute card
BG, CARD, INK, MUTED, GOLD, CYAN, GRID = '#141c2a', '#1d2738', '#eef3fa', '#9fb0c4', '#f2c765', '#64d5e6', '#3a4a60'
S = 2  # supersampling factor; the card is drawn at 2x and downsampled


def _font(size, bold=False):
    return ImageFont.truetype(BOLD if bold else FONT, int(size * S))


def _value_color(v):
    if v >= 17:
        return (100, 213, 230)
    if v >= 14:
        return (242, 199, 101)
    if v >= 10:
        return (160, 174, 194)
    return (226, 122, 104)


def _age(birth_iso):
    if not birth_iso:
        return None
    b = datetime.fromisoformat(birth_iso).date()
    today = datetime.now(ZoneInfo('Asia/Shanghai')).date()
    return today.year - b.year - ((today.month, today.day) < (b.month, b.day))


def card_profile(player, dataset=None):
    """Radar content of a pool card (mod-ratings.json; team/country from players.json)."""
    pid = player['id']
    row = mod_ratings.get(pid)
    if not row:
        return None
    t = mod_ratings.table()
    info = t['players'][pid]
    lines = [f'数据：{mod_ratings.SOURCE}（第三方 mod，阵容截至 2026-10；队伍以卡池为准）',
             '星级：mod RoleStars，按本角色权重表 Growth.W 加权属性；IGL 另计指挥能力。',
             '维度沿用同一权重表的分组与比例；“残局与心态”“身体素质”含插件展示权重。']
    if row.get('low_confidence'):
        lines.append(('注意：此条目为社区补录或缺少公众评价，可信度较低。', '#ff9b84'))
    pct = (dataset or {}).get('players', {}).get(pid, {}).get('percentiles')
    return {'name': player['name'], 'team': player.get('team') or row['mod_team'],
            'country': player.get('country') or row.get('country_zh') or row['country'], 'birth': row.get('birth_iso'),
            'subtitle': f"{row['name']} · 数据库条目 {row['db_nick']}", 'attributes': row['attributes'],
            'role': info['role'], 'is_igl': info['is_igl'], 'stars': info['stars'], 'potential': row.get('potential'),
            'low_confidence': bool(row.get('low_confidence')), 'lc_label': '低可信度条目', 'dims': info['dims'],
            'pct': info['pct'], 'role_avg': t['role_avg'].get(info['role']), 'role_count': t['role_count'].get(info['role'], 0),
            'count': t['count'], 'lines': lines,
            'strip': '   '.join(f'{label} P{pct[k]:.0f}' for k, label in AXES) if pct else '暂无完整比赛统计'}


def entry_profile(entry):
    """Radar content of a non-card player of the whole mod database (mod-players-db.json)."""
    from . import mod_players
    st = mod_players.stats(entry)
    b = mod_players.baseline()
    lines = [f'数据：{mod_ratings.SOURCE}（第三方 mod，队伍为 mod 阵容，截至 2026-10）',
             '星级：mod RoleStars，按本角色权重表 Growth.W 加权属性；IGL 另计指挥能力。',
             '该选手不在抽卡池中，仅供查看属性，不能抽取或上阵。']
    if entry['faceit']:
        lines.append(('注意：此条目由 FACEIT 数据自动生成，属性可信度低。', '#ff9b84'))
    elif entry['lc']:
        lines.append(('注意：此条目为社区补录或缺少公众评价，可信度较低。', '#ff9b84'))
    sub = entry['name'] + (' · ' if entry['name'] else '') + f"数据库条目 {entry['id']}"
    return {'name': entry['nick'], 'team': entry['team'] or '自由选手', 'country': entry['country'] or '国籍未知',
            'birth': entry['birth'], 'subtitle': sub, 'attributes': entry['attributes'], 'role': entry['role'],
            'is_igl': entry['igl'], 'stars': entry['stars'], 'potential': entry['potential'],
            'low_confidence': entry['lc'], 'lc_label': '低可信度 · FACEIT 生成' if entry['faceit'] else '低可信度条目',
            'dims': st['dims'], 'pct': st['pct'], 'role_avg': b['role_avg'].get(entry['role']),
            'role_count': b['role_count'].get(entry['role'], 0), 'count': b['count'], 'lines': lines,
            'strip': '暂无实战数据（不在卡池；实战雷达仅覆盖 107 张卡）'}


def silhouette(size=300):
    """Default portrait: neutral head-and-shoulders silhouette."""
    im = Image.new('RGBA', (size, size), (42, 56, 77, 255))
    d = ImageDraw.Draw(im)
    c = (88, 104, 128, 255)
    d.ellipse((size * .32, size * .16, size * .68, size * .54), fill=c)
    d.ellipse((size * .14, size * .58, size * .86, size * 1.25), fill=c)
    return im


def _fit(d, value, size, bold, width):
    while size > 12 and d.textlength(value, font=_font(size, bold)) / S > width:
        size -= 1
    return size


def mod_panel(player, dataset=None, profile=None, photo=None):
    """v7 radar card: 7 mod-attribute dimensions vs. the same-role average, RoleStars, 20-attribute bars.

    profile: card_profile / entry_profile dict (default: the card `player`).  photo: path of a portrait for the
    header, False for the default silhouette, None for no portrait (daily-draw combined card)."""
    pr = profile if profile is not None else card_profile(player, dataset)
    lines = pr['lines'] if pr else []
    W, H = 720, 1156 + 22 * len(lines) + 38   # mod data only (no HLTV/bo3 strip)
    im = Image.new('RGBA', (W * S, H * S), BG)
    d = ImageDraw.Draw(im)

    def txt(x, y, value, size=20, color=INK, anchor='la', bold=False):
        d.text((x * S, y * S), str(value), font=_font(size, bold), fill=color, anchor=anchor)

    def box(b, radius, **kw):
        d.rounded_rectangle([v * S for v in b], radius=radius * S, **kw)

    if not pr:
        box((24, 18, 696, 240), 26, fill=CARD)
        txt(360, 100, player['name'], 40, GOLD, 'mm', True)
        txt(360, 160, '该选手尚未匹配 mod 数据库，比赛按中性 10 处理。', 20, MUTED, 'mm')
        return im.crop((0, 0, W * S, 260 * S)).resize((W, 260), Image.Resampling.LANCZOS).convert('RGB')
    attrs = pr['attributes']
    role = pr['role']
    role_zh = mod_ratings.ROLE_ZH.get(role, role)
    box((24, 18, 696, H - 18), 26, fill=CARD)
    # ---------------- header
    box((24, 18, 696, 66), 26, fill='#243149')
    d.rectangle([24 * S, 44 * S, 696 * S, 66 * S], fill='#243149')
    txt(52, 42, 'MOD ATTRIBUTE RADAR · ' + mod_ratings.SOURCE, 15, GOLD, 'lm', True)
    txt(668, 42, 'v7', 15, MUTED, 'rm')
    x0 = 52
    if photo is not None:
        portrait = None
        if photo:
            try:
                with Image.open(photo) as src:
                    portrait = src.convert('RGBA')
            except Exception:
                portrait = None
        if portrait is None:
            portrait = silhouette()
        side = 160
        portrait.thumbnail((side * S, side * S), Image.Resampling.LANCZOS)
        frame = Image.new('RGBA', (side * S, side * S), (42, 56, 77, 255))
        frame.alpha_composite(portrait, ((side * S - portrait.width) // 2, side * S - portrait.height))
        mask = Image.new('L', frame.size, 0)
        ImageDraw.Draw(mask).rounded_rectangle((0, 0, side * S - 1, side * S - 1), radius=18 * S, fill=255)
        im.paste(frame, (44 * S, 86 * S), mask)
        x0 = 44 + side + 18
    name_size = _fit(d, pr['name'], 54, True, 520 - x0)
    txt(x0, 84 + (54 - name_size) * 0.6, pr['name'], name_size, GOLD, 'la', True)
    age = _age(pr.get('birth'))
    info_line = f"{pr['team']} · {pr['country']}" + (f' · {age} 岁' if age is not None else '')
    txt(x0 + 2, 160, info_line, _fit(d, info_line, 22, False, 520 - x0), '#c3cfde')
    txt(x0 + 2, 192, pr['subtitle'], _fit(d, pr['subtitle'], 16, False, 520 - x0), MUTED)
    x = x0 + 2
    chips = [(f'{role_zh} · {role}', '#253c45', CYAN)]
    if pr['is_igl'] and role != 'IGL':
        chips.append(('IGL 指挥', '#4a3b1d', GOLD))
    if pr['low_confidence']:
        chips.append((pr['lc_label'], '#4a2620', '#ff9b84'))
    for label, fill, color in chips:
        w = d.textlength(label, font=_font(16, True)) / S + 26
        box((x, 222, x + w, 254), 8, fill=fill)
        txt(x + w / 2, 238, label, 16, color, 'mm', True)
        x += w + 10
    # stars (RoleStars, 0-5 scale)
    st = pr['stars']
    txt(668, 92, f'{st:.2f}', 46, INK, 'ra', True)
    txt(668, 148, 'RoleStars 总评 / 5 星', 14, MUTED, 'ra')
    base_x = 668 - 4 * 30 - 13
    for k in range(5):
        fill_ratio = max(0.0, min(1.0, st - k))
        cx, cy, r = (base_x + k * 30) * S, 186 * S, 13 * S
        pts = []
        for j in range(10):
            a = -math.pi / 2 + j * math.pi / 5
            q = r if j % 2 == 0 else r * 0.45
            pts.append((cx + math.cos(a) * q, cy + math.sin(a) * q))
        d.polygon(pts, fill='#3a475a')
        if fill_ratio > 0:
            mask = Image.new('L', im.size, 0)
            md = ImageDraw.Draw(mask)
            md.polygon(pts, fill=255)
            md.rectangle([cx - r + 2 * r * fill_ratio, cy - r - 2, cx + r + 2, cy + r + 2], fill=0)
            im.paste(GOLD, (0, 0), mask)
            d = ImageDraw.Draw(im)
    if pr.get('potential'):
        txt(668, 205, f"潜力上限 {pr['potential']}/20", 14, MUTED, 'ra')
    # ---------------- radar
    dims = mod_ratings.DIMENSIONS
    n = len(dims)
    cx, cy, R = 360, 485, 160
    ang = [-math.pi / 2 + 2 * math.pi * i / n for i in range(n)]

    def P(a, r):
        return ((cx + math.cos(a) * r) * S, (cy + math.sin(a) * r) * S)
    box((44, 274, 676, 724), 18, fill='#18212f')
    txt(62, 298, '七维能力雷达', 19, INK, 'lm', True)
    txt(658, 298, f"0–20 · P：{pr['count']} 名在队选手内百分位", 13, MUTED, 'rm')
    for v in (5, 10, 15, 20):
        pts = [P(a, R * v / 20) for a in ang]
        d.polygon(pts, outline=GRID, width=S if v < 20 else 2 * S)
        txt(cx + 5, cy - R * v / 20 - 1, v, 11, '#6f8197', 'lb')
    for a in ang:
        d.line([P(a, 0), P(a, R)], fill=GRID, width=S)
    vals = pr['dims']
    poly = [P(a, R * max(0.0, min(20.0, vals[k])) / 20) for a, (k, _, _) in zip(ang, dims)]
    layer = Image.new('RGBA', im.size, (0, 0, 0, 0))
    ImageDraw.Draw(layer).polygon(poly, fill=(100, 213, 230, 72))
    im.alpha_composite(layer)
    d = ImageDraw.Draw(im)
    avg = pr['role_avg']
    if avg:
        apts = [P(a, R * avg[k] / 20) for a, (k, _, _) in zip(ang, dims)]
        for p, q in zip(apts, apts[1:] + apts[:1]):
            segs = 16
            for j in range(0, segs, 2):
                a0, a1 = j / segs, (j + 1) / segs
                d.line([(p[0] + (q[0] - p[0]) * a0, p[1] + (q[1] - p[1]) * a0),
                        (p[0] + (q[0] - p[0]) * a1, p[1] + (q[1] - p[1]) * a1)], fill='#d0ad5f', width=2 * S)
    d.line(poly + poly[:1], fill=CYAN, width=3 * S, joint='curve')
    for x1, y1 in poly:
        d.ellipse([x1 - 5 * S, y1 - 5 * S, x1 + 5 * S, y1 + 5 * S], fill=GOLD, outline=CARD, width=S)
    for a, (k, label, _) in zip(ang, dims):
        lx, ly = cx + math.cos(a) * (R + 62), cy + math.sin(a) * (R + 38)
        txt(lx, ly - 12, label, 17, INK, 'mm', True)
        txt(lx, ly + 11, f"{vals[k]:.1f} · P{pr['pct'][k]:.0f}", 15, CYAN, 'mm')
    txt(360, 706, f"青色：{pr['name']}    金色虚线：在队选手同角色平均（{role_zh} · {pr['role_count']} 人）", 14, MUTED, 'mm')
    # ---------------- 20 attributes
    top = 750
    txt(52, top, '20 项属性明细', 19, INK, 'lm', True)
    txt(668, top, '1–20 · mod 数据库原值', 13, MUTED, 'rm')
    col_x = (52, 376)
    y = [top + 26, top + 26]
    groups = mod_ratings.ATTR_GROUPS
    for col, (title, names) in ((0, groups[0]), (1, groups[1]), (1, groups[2])):
        xc = col_x[col]
        txt(xc, y[col], title, 14, GOLD, 'la', True)
        y[col] += 26
        for a in names:
            v = float(attrs[a])
            txt(xc, y[col] + 8, mod_ratings.ATTR_ZH[a], 15, '#c3cfde', 'lm')
            bx = xc + 76
            box((bx, y[col] + 3, bx + 186, y[col] + 14), 5, fill='#2a3648')
            box((bx, y[col] + 3, bx + max(10, 186 * v / 20), y[col] + 14), 5, fill=_value_color(v))
            txt(xc + 292, y[col] + 8, f'{v:.0f}', 15, INK, 'rm', True)
            y[col] += 24
        y[col] += 10
    bottom = max(y) + 4
    fy = bottom + 16
    for i, line in enumerate(lines):
        text, color = line if isinstance(line, tuple) else (line, MUTED)
        txt(52, fy + 22 * i, text, 13, color)
    return im.resize((W, H), Image.Resampling.LANCZOS).convert('RGB')


def _photo_tag(photo):
    if photo is None:
        return None
    if not photo:
        return 'silhouette'
    try:
        st = Path(photo).stat()
        return f'{Path(photo).name}:{st.st_size}:{int(st.st_mtime)}'
    except OSError:
        return 'silhouette'


def _save(chart, path):
    temp = path.with_suffix('.tmp')
    chart.save(temp, format='PNG')
    temp.replace(path)
    return path


def render_radar(player, dataset, state, base=None, kind='mod', photo=None):
    """Card pool player.  kind='mod' (v7 default): mod attribute card; kind='stats': the HLTV/bo3 percentile radar
    of v6.  photo: portrait path for the header of the single radar; None (combined daily-draw card) for none."""
    folder=Path(state)/'radar-cards'
    folder.mkdir(parents=True,exist_ok=True)
    if kind=='stats':
        payload=dataset.get('players',{}).get(player['id'],{})
    else:
        payload={'v':CARD_VERSION,'mod':mod_ratings.get(player['id']),'stats':dataset.get('players',{}).get(player['id'],{}).get('percentiles'),
                 'team':player.get('team'),'country':player.get('country'),'day':datetime.now(ZoneInfo('Asia/Shanghai')).date().isoformat(),
                 'base':mod_ratings.table()['count'],'photo':_photo_tag(photo)}
    fingerprint=hashlib.sha256(json.dumps(payload,sort_keys=True,ensure_ascii=False).encode()).hexdigest()[:12]
    suffix=('combined-'+Path(base).stem if base else 'radar')+('' if kind=='stats' else '-mod')
    path=folder/f"{player['id']}-{fingerprint}-{suffix}.png"
    if path.exists():return path
    chart=panel(player,dataset) if kind=='stats' else mod_panel(player,dataset,photo=photo)
    if base:
        with Image.open(base) as top:
            canvas=Image.new('RGB',(720,top.height+chart.height),'#141c2a')
            canvas.paste(top,(0,0));canvas.paste(chart,(0,top.height));chart=canvas
    return _save(chart, path)


def render_entry_radar(entry, state, photo=False):
    """Non-card player of mod-players-db.json.  photo: cached portrait path, or False/None for the silhouette."""
    folder = Path(state) / 'radar-cards' / 'db'
    folder.mkdir(parents=True, exist_ok=True)
    profile = entry_profile(entry)
    photo = photo or False
    payload = {'v': CARD_VERSION, 'profile': profile, 'photo': _photo_tag(photo),
               'day': datetime.now(ZoneInfo('Asia/Shanghai')).date().isoformat()}
    fingerprint = hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:12]
    safe = re.sub(r'[^0-9A-Za-z_-]', '_', entry['id'])[:40] + '-' + hashlib.sha1(entry['id'].encode()).hexdigest()[:6]
    path = folder / f'{safe}-{fingerprint}-mod.png'
    if path.exists():
        return path
    chart = mod_panel({'id': entry['id'], 'name': entry['nick']}, None, profile=profile, photo=photo)
    for old in folder.glob(f'{safe}-*-mod.png'):
        old.unlink(missing_ok=True)
    return _save(chart, path)
