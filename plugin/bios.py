"""人物介绍 (2026-11-20): a short Chinese bio for every card.

Built from the plugin's own data (players.json: team / country / birth date / world rank; mod-ratings.json: full name,
attributes, IGL flag; the card's tier and position; radar-data.json: this year's match stats) plus an optional
hand-written career story from bios.json.  Facts that change (team, rank, stats) are always read from the data, so a
roster refresh updates the bio without touching bios.json.
"""
import json
import time
from pathlib import Path

from . import mod_ratings

STORIES_PATH = Path(__file__).with_name('bios.json')
RADAR_PATH = Path(__file__).with_name('radar-data.json')
POS_ZH = {'IGL': '指挥', 'AWPer': '狙击手', 'Entry': '突破手', 'Lurker': '自由人', 'Support': '辅助'}
# attributes worth naming (physical / personality ones say little about how a player plays)
SHOWN = ('Skill', 'Awp', 'Rifle', 'Pistol', 'Grenades', 'Creativity', 'Clutch', 'Tactic', 'Leader', 'Teamwork',
         'StressResistance', 'Reaction', 'Eyesight')
TTL = 600            # refresh the career stories and historical match data from disk
STORY_SOURCE = '生涯资料：Liquipedia（CC BY-SA 3.0）'   # attribution shown with a story (bios.json is derived from it)
_sources = None


def _json(path):
    try:
        return json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {}


def _age(birth, now):
    try:
        y, m, d = (int(x) for x in birth[:10].split('-'))
    except ValueError:
        return None
    t = time.localtime(now)
    return t.tm_year - y - ((t.tm_mon, t.tm_mday) < (m, d))


def _traits(attrs, pos, igl):
    rows = [(k, attrs[k]) for k in SHOWN if isinstance(attrs.get(k), (int, float))]
    if not rows:
        return ''
    top = sorted(rows, key=lambda kv: (-kv[1], SHOWN.index(kv[0])))[:3]
    # a weakness only among what the position actually needs (a rifler's AWP or a non-IGL's leadership is no flaw)
    skip = {'Awp'} if pos != 'AWPer' else {'Rifle'}
    if not igl and pos != 'IGL':
        skip |= {'Leader', 'Tactic'}
    low = min((kv for kv in rows if kv[0] not in skip and kv not in top), key=lambda kv: kv[1], default=None)
    out = '强项：' + '、'.join(f'{mod_ratings.ATTR_ZH[k]} {v:g}' for k, v in top)
    if low and low[1] <= 12 and low[1] <= top[0][1] - 5:     # only a real gap, not "everything is 11-13"
        out += f'；短板：{mod_ratings.ATTR_ZH[low[0]]} {low[1]:g}'
    return out + '（满分 20）。'


def _stats(r):
    raw = r.get('raw') or {}
    if not r.get('matches') or not raw.get('kills'):
        return ''
    year = (r.get('period_start') or '')[:4]
    parts = [f'每回合 {raw["kills"]:.2f} 杀']
    if raw.get('damage'):
        parts.append(f'场均伤害 {raw["damage"]:.1f}')
    if raw.get('first_kills'):
        parts.append(f'首杀 {raw["first_kills"] * 100:.0f}% 回合')
    return f'{year + " 年" if year else "近期"}职业比赛 {r["matches"]} 场：' + '、'.join(parts) + '。'


def _source_data(now):
    global _sources
    if _sources is None or now - _sources[0] > TTL:
        stories = {k:v for k,v in _json(STORIES_PATH).items() if isinstance(v,str) and not k.startswith('_')}
        _sources = (now, stories, _json(RADAR_PATH).get('players', {}))
    return _sources[1:]


def _describe(store, p, now, stories, radar):
    pid = p['id']
    m = mod_ratings.get(pid) or {}
    nick = p['name'].split('(')[0]
    full = (m.get('name') or '').strip()
    who = f'{full}（{nick}）' if full and full.casefold() != nick.casefold() else nick
    pos = store.position(pid)
    igl = bool(m.get('is_igl'))
    if p.get('pool') == 'legend':
        head = f'{who}，{p.get("country") or "国籍未知"}选手。这张传说卡是他 {p.get("era") or ""} 年的巅峰版本（{p.get("team") or "当年战队"}）。'
    else:
        age = _age(p.get('birth_date') or m.get('birth_iso') or '', now)
        head = f'{who}，{p.get("country") or "国籍未知"}选手' + (f'，{age} 岁' if age and 14 <= age <= 60 else '') + '。'
        if p.get('team'):
            rank = str(p.get('team_rank') or '')
            head += f'现效力 {p["team"]}' + (f'（世界排名第 {rank}）' if rank.isdigit() else '') + '。'
    role = f'卡面【{store.label(pid)}】，主位置{POS_ZH.get(pos, pos)}' + ('，也能担任指挥' if igl and pos != 'IGL' else '') + '。'
    parts = [head, role, _traits(m.get('attributes') or {}, pos, igl)]
    if p.get('pool') != 'legend':
        parts.append(_stats(radar.get(pid) or {}))
    story = stories.get(pid)
    return {'text': ''.join(x for x in parts if x), 'story': story or '', 'source': STORY_SOURCE if story else ''}


def build(store, now=None):
    """{pid: bio} for every card of the store."""
    now = time.time() if now is None else now
    sources = _source_data(now)
    return {p['id']:_describe(store,p,now,*sources) for p in store.players}


def bio(store, pid):
    p = store.by_id.get(pid)
    if not p:return {'text':'','story':'','source':''}
    now = time.time()
    return _describe(store,p,now,*_source_data(now))


def text(store, pid):
    """One string: story first (when there is one), then the data bio."""
    b = bio(store, pid)
    return (b['story'] + '\n' if b['story'] else '') + b['text']
