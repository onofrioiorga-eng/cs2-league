"""`#选手雷达` lookup and reply: card pool first, then every in-team player of the mod database.

    #选手雷达 NiKo            mod attribute radar (card pool wins over database namesakes)
    #选手雷达 niko@Millennium  pick a namesake by team (mod team name; NAVI/Natus Vincere etc. accepted)
    #选手雷达 id:byali         exact database id (only needed when nick and team are both identical)
    #选手雷达 NiKo 实战        HLTV/bo3 real-match radar - cards with radar-data only

Names are matched case-, accent- and punctuation-insensitively; a second pass folds digit-for-letter spellings
(m0NESY / monesy).  No state is written except rendered PNGs and the photo cache.
"""
import asyncio
from pathlib import Path

from . import mod_players, mod_ratings, player_photos
from .radar import render_entry_radar, render_radar

ROOT = Path(__file__).parent
STATS_SUFFIXES = (' 实战', ' HLTV', ' hltv', ' 数据')
USAGE = ('用法：#选手雷达 NiKo（mod 属性雷达，可查卡池及 mod 数据库内全部在队选手）；'
         '重名时用 #选手雷达 名字@队名 指定。雷达只使用 mod 选手数据库。不消耗抽取次数。')
MAX_CANDIDATES = 10


class Ambiguous(ValueError):
    pass


def parse(text):
    """'#选手雷达 niko@Millennium 实战' -> ('niko', 'Millennium', 'stats')."""
    parts = text.strip().removeprefix('#').split(maxsplit=1)
    if len(parts) < 2 or not parts[1].strip():
        return None, None, 'mod'
    query, kind = parts[1].strip(), 'mod'
    for suffix in STATS_SUFFIXES:
        if query.endswith(suffix) and query[:-len(suffix)].strip():
            query, kind = query[:-len(suffix)].strip(), 'stats'
            break
    query = query.replace('＠', '@')
    team = None
    if '@' in query[1:]:
        query, team = (s.strip() for s in query.rsplit('@', 1))
        team = team or None
    return query[:60], (team or '')[:60] or None, kind


def _keys_card(p):
    row = mod_ratings.get(p['id']) or {}
    # 600-card pool: namesake cards are named 'Lucky(Envy)'; the mod nick ('Lucky') still finds them
    return [p['name'], p['id'], row.get('db_nick', ''), row.get('nick', '')]


def _keys_entry(e):
    return [e['nick'], e['id']]


def _hits(items, keys, query):
    q1 = mod_players.norm(query)
    q1 = mod_players.NAME_ALIASES.get(q1, q1)
    if not q1:
        return []
    exact = [x for x in items if q1 in {mod_players.norm(k) for k in keys(x)}]
    if exact:
        return exact
    q2 = mod_players.loose(q1)
    return [x for x in items if q2 in {mod_players.loose(k) for k in keys(x)}]


def _team_match(items, team_of, team):
    tk = mod_players.team_key(team)
    if not tk:
        return items
    exact = [x for x in items if tk in {mod_players.team_key(t) for t in team_of(x) if t}]
    if exact:
        return exact
    return [x for x in items if any(t and mod_players.team_key(t).startswith(tk) for t in team_of(x))]


def _card_teams(p):
    row = mod_ratings.get(p['id']) or {}
    return [p.get('team', ''), row.get('mod_team', '')]


def _describe(c):
    """(nick, team, country, role_zh + stars, id, is_card) of a candidate."""
    if c[0] == 'card':
        p = c[1]
        e = mod_players.for_card(p['id']) or {}
        role = mod_ratings.ROLE_ZH.get(e.get('role') or '', e.get('role') or '') + (f" {e['stars']:.2f}★" if e else '')
        return e.get('nick') or p['name'], p.get('team') or '', p.get('country') or '', role, e.get('id', p['id']), True
    e = c[1]
    role = mod_ratings.ROLE_ZH.get(e['role'], e['role']) + f" {e['stars']:.2f}★"
    return e['nick'], e['team'] or '自由选手', e['country'] or '国籍未知', role, e['id'], False


def candidate_text(query, cands, team=None):
    head = f'“{query}”' + (f'（{team}）' if team else '') + f' 有 {len(cands)} 名同名选手，请指定：'
    rows = [_describe(c) for c in cands]
    team_counts = {}
    for r in rows:
        team_counts[mod_players.team_key(r[1])] = team_counts.get(mod_players.team_key(r[1]), 0) + 1
    out = [head]
    for i, (nick, tm, country, role, pid, card) in enumerate(rows[:MAX_CANDIDATES], 1):
        cmd = f'#选手雷达 {nick}@{tm}' if team_counts[mod_players.team_key(tm)] == 1 and tm != '自由选手' else f'#选手雷达 id:{pid}'
        out.append(f'{i}. {nick} · {tm} · {country} · {role}' + (' · 卡池' if card else '') + f'  →  {cmd}')
    if len(rows) > MAX_CANDIDATES:
        out.append(f'……另有 {len(rows) - MAX_CANDIDATES} 人，请加 @队名 缩小范围。')
    return '\n'.join(out)


def resolve(query, team, cards):
    """Return {'kind': 'card'|'db', 'player'?, 'entry', 'others'}; raise ValueError / Ambiguous with a reply text."""
    query = (query or '').strip()
    if not query:
        raise ValueError(USAGE)
    db_rows = [e for e in mod_players.entries() if not e['card']]
    if query.casefold().startswith('id:'):
        pid = query[3:].strip()
        e = mod_players.get(pid) or next((x for x in mod_players.entries() if x['id'].casefold() == pid.casefold()), None)
        if not e:
            raise ValueError(f'未找到数据库条目 id:{pid}。')
        if e['card']:
            card = next((p for p in cards if p['id'] == e['card']), None)
            if card:
                return {'kind': 'card', 'player': card, 'entry': e, 'others': []}
        return {'kind': 'db', 'entry': e, 'others': []}
    card_hits = [('card', p) for p in _hits(cards, _keys_card, query)]
    db_hits = [('db', e) for e in _hits(db_rows, _keys_entry, query)]
    if not card_hits and not db_hits:
        qn = mod_players.norm(query)
        db_hits = [('db', e) for e in db_rows if qn and qn == mod_players.norm(e['name'])]
    if team:
        cands = ([c for c in card_hits if c[1] in _team_match([c[1] for c in card_hits], _card_teams, team)] +
                 [c for c in db_hits if c[1] in _team_match([c[1] for c in db_hits], lambda e: [e['team']], team)])
        if not cands:
            if card_hits or db_hits:
                raise ValueError(f'队伍“{team}”中没有“{query}”。\n' + candidate_text(query, card_hits + db_hits))
            raise ValueError(_not_found(query))
        if len(cands) > 1:
            raise Ambiguous(candidate_text(query, cands, team))
        return _result(cands[0], [])
    if len(card_hits) == 1:
        return _result(card_hits[0], db_hits)
    if card_hits:
        raise Ambiguous(candidate_text(query, card_hits + db_hits))
    if len(db_hits) == 1:
        return _result(db_hits[0], [])
    if db_hits:
        raise Ambiguous(candidate_text(query, db_hits))
    raise ValueError(_not_found(query))


def _result(c, others):
    if c[0] == 'card':
        return {'kind': 'card', 'player': c[1], 'entry': mod_players.for_card(c[1]['id']), 'others': [o[1] for o in others]}
    return {'kind': 'db', 'entry': c[1], 'others': []}


def _not_found(query):
    qn = mod_players.norm(query)
    near = []
    if len(qn) >= 2:
        near = [e for e in mod_players.entries() if e['in_team'] and mod_players.norm(e['nick']).startswith(qn)][:5]
    msg = f'未找到选手“{query}”。可查卡池及 mod 数据库内的在队选手（不含退役和无队伍选手）。'
    if near:
        msg += '\n相近：' + '、'.join(f"{e['nick']}（{e['team']}）" for e in near)
    return msg


def others_hint(res):
    others = res.get('others') or []
    if not others:
        return None
    names = '；'.join(f"#选手雷达 {e['nick']}@{e['team'] or 'id:' + e['id']}" for e in others[:5])
    return f'另有同名选手（非卡池）：{names}'


async def handle(text, cards, radar_data, state, lock=None, fetcher=None):
    """Return {'text': str | None, 'image': Path | None} for a `#选手雷达 ...` message."""
    query, team, kind = parse(text)
    if not query:
        return {'text': USAGE, 'image': None}
    try:
        res = resolve(query, team, cards)
    except ValueError as exc:
        return {'text': str(exc), 'image': None}
    stats_note = None
    if kind == 'stats':  # radar uses mod data only (user decision 2026-11-16); old "实战" suffix shows the mod card
        kind, stats_note = 'mod', '雷达现在只使用 mod 选手数据库，已显示 mod 属性雷达。'
    if res['kind'] == 'card':
        p = res['player']
        photo = (ROOT / p['photo']) if p.get('photo') and (ROOT / p['photo']).is_file() else False
        job = lambda: render_radar(p, radar_data, state, None, 'mod', photo=photo)
    else:
        e = res['entry']
        photo = await player_photos.get_photo(e, state, mod_players.photo_hosts(), fetcher=fetcher)
        job = lambda: render_entry_radar(e, state, photo or False)
    if lock is not None:
        async with lock:
            path = await asyncio.to_thread(job)
    else:
        path = await asyncio.to_thread(job)
    hint = others_hint(res) if kind == 'mod' else None
    return {'text': chr(10).join(t for t in (stats_note, hint) if t) or None, 'image': path}
