"""Web draw page (/cs-league/g/{gid}/draw): draws moved out of the QQ group to stop chat spam.

Auth = group link token (Authorization: Bearer, same as the league board) + manager session (X-Manager-Token,
from the existing #网页登录 pairing flow in matches.py).  Economy rules are the same as in the group: league.draw()
with the per-minute anti-spam limit off (the free-draw stock and the daily paid draws still apply).
S-tier pulls are queued as one-line group announcements (drained by main.py).
"""
import asyncio
import json
import secrets
import time
from collections import defaultdict, deque

from aiohttp import web

from . import economy as eco
from .dream_team import ROLES
from .league import money
from . import teams as team_profiles
from . import academy, player_training, card_versions, card_origins, reserves

STATIC = ('draw.js', 'draw.css', 'market.js', 'market.css', 'academy.js')
ANNOUNCE = deque(maxlen=200)   # (gid, text) for main.py to post


def drain():
    out = []
    while ANNOUNCE:
        out.append(ANNOUNCE.popleft())
    return out


def _state(store, gid, uid):
    from . import coaches
    now = time.time()
    with store.connect() as db:
        coaches.ensure_starter(db, gid, uid, now)
        if not db.in_transaction:
            db.execute('BEGIN')
        balance, held = store._funds(db, gid, uid)
        count, spent = store._draw_day(db, gid, uid, eco.today(now))
        since_a, since_s, total = store._pity(db, gid, uid)
        s_pity = store.s_pity_limit(db, gid, uid)
        vouchers,guaranteed,_=store.draw_tickets(db,gid,uid)
        quota = store.draw_quota(db, gid, uid, now)
        name = db.execute('SELECT nickname,card FROM league_members WHERE gid=? AND uid=?', (gid, uid)).fetchone()
        inv = db.execute('SELECT pid,qty FROM league_inventory WHERE gid=? AND uid=?', (gid, uid)).fetchall()
        reserved = eco.listed_inventory(db, gid, uid)
        lineup = dict(db.execute('SELECT role,pid FROM league_lineup WHERE gid=? AND uid=?', (gid, uid)))
        bench = reserves.public(store,db,gid,uid,now)
        fielded = set(lineup.values()) | ({bench['pid']} if bench else set())
        in_match = bool(db.execute('SELECT 1 FROM cs_match_locks WHERE gid=? AND uid=?', (gid, uid)).fetchone())
        log = db.execute('SELECT pid,tier,price,voucher,at FROM league_draw_log WHERE gid=? AND uid=? ORDER BY id DESC LIMIT 30', (gid, uid)).fetchall()
        coach_state = coaches.state(db, gid, uid, reserved)
        versions=card_versions.cards(db,gid,uid,now)
        origins=card_origins.for_owner(store,db,gid,uid)
        training = player_training.read(db, gid, uid, now, versions).get(uid, {})
        salvage = store.duplicate_decompose_preview(store.duplicate_decompose_plan(
            db,gid,uid,versions.get(uid,{}),inv=inv,reserved=reserved,fielded=fielded))
    spare = {}
    for pid, qty in inv:
        keep = max(1, reserved.get(pid,0) + (pid in fielded))
        if pid in store.by_id and qty > keep:
            spare[pid] = min(qty - keep, card_versions.ordinary_count(versions.get(uid,{}).get(pid,[])))
    tradeup_spare={**spare, **{c['cid']:min(c['spare'],c['qty']-1) for c in coach_state['cards']}}
    # what the next draws cost right now (vouchers come on top): the free stock, then today's remaining paid draws
    upcoming = [0] * quota['free'] + list(eco.PAID_PRICES[quota['paid']:])
    return {
        'uid': uid, 'name': (name[1] or name[0]) if name else uid,
        'balance': balance, 'held': held, 'available': balance - held,
        'drawn': count, 'spent': spent, 'daily': eco.DAILY_DRAWS, 'free': quota['free'], 'free_cap': eco.FREE_CAP,
        'free_per_day': eco.FREE_PER_DAY, 'free_per_slot': eco.FREE_PER_SLOT, 'next_free_at': quota['next_free_at'], 'paid': quota['paid'],
        'paid_max': quota['paid_max'], 'upcoming': upcoming,
        'vouchers': vouchers, 'guaranteed': guaranteed, 'since_a': since_a, 'since_s': since_s, 'total': total,
        'a_pity': eco.A_PITY, 's_pity': s_pity, 's_remaining': eco.s_pity_remaining(since_s,s_pity),
        's_pity_step': eco.S_PITY_STEP, 's_pity_max': eco.S_PITY_MAX,
        's_soft_start': eco.s_soft_start(s_pity), 's_soft_step': eco.S_SOFT_STEP, 'rates': eco.RATES, 'salary': eco.SALARY, 'decompose': eco.DECOMPOSE,
        **salvage,
        'collection': len(inv), 'pool': len(store.drawable),
        'roles': list(ROLES), 'lineup': lineup, 'in_match': in_match,
        'reserve': bench,
        'reset_fees': player_training.RESET_FEES,
        'training_settles_at': (int(now + 8*3600)//86400 + 1)*86400 - 8*3600,
        'salary_total': sum(eco.SALARY[store.tier(p)] for p in lineup.values() if p in store.by_id)+(bench['salary'] if bench else 0),
        'positions': list(eco.POSITIONS), 'position_zh': eco.POSITION_ZH,
        'cards': sorted(({'pid': pid, 'name': store.by_id[pid]['name'], 'team': store.by_id[pid].get('team') or '', 'tier': store.tier(pid),
                         'pos': store.position(pid), 'grades': {r: store.grade_at(pid, r) for r in ROLES},
                         'qty': qty, 'free': qty - reserved.get(pid,0), 'fit': store.lineup_fit(pid),
                         'auto_igl': store.fit.get(pid, {}).get('IGL'),
                         'training_plan': player_training.plan(store, pid), 'training': training.get(pid),
                         'copies': [dict(v,origin=origins.get(v['id'])) for v in player_training.public_versions(store,pid,versions.get(uid,{}).get(pid,[]))],
                         'spare': max(0, qty - reserved.get(pid,0) - (pid in fielded)), 'value': eco.DECOMPOSE[store.tier(pid)], 'photo': _photo(pid), 'bio': _bio(store, pid)} for pid, qty in inv if pid in store.by_id),
                        key=lambda c: ('LSABC'.index(c['tier']), c['name'].casefold())),
        'history': [{'pid': p, 'name': store.by_id[p]['name'] if p in store.by_id else (coaches.BY_ID[p]['name'] if p in coaches.BY_ID else p),
                     'coach': p in coaches.BY_ID, 'tier': t, 'pos': store.position(p), 'price': pr, 'voucher': bool(v), 'at': at}
                    for p, t, pr, v, at in log],
        'coach': coach_state,
        'tradeup': store.tradeup_counts(tradeup_spare),
    }


def _replace_lineup(store, gid, uid, pairs):
    """Save a whole lineup in one transaction: slots missing from pairs are emptied.  Salary rules as in
    assign_group (players who stay keep today's paid contract; a shortfall rolls the whole change back)."""
    gid, uid = str(gid), str(uid)
    with store.connect() as db:
        db.execute('BEGIN IMMEDIATE')
        store._account(db, gid, uid)
        store._match_free(db, gid, uid)
        if len({p for _, p in pairs}) != len(pairs):
            raise ValueError('同一名选手不能占两个位置。')
        for role, pid in pairs:
            if store._quantity(db, gid, uid, pid) - store._reserved(db, gid, uid, pid) < 1:
                raise ValueError(f'{store.by_id[pid]["name"]} 没有可上阵库存（挂牌份数已预留）。')
        placed = {(r, p): t for r, p, t in db.execute('SELECT role,pid,placed FROM league_lineup WHERE gid=? AND uid=?', (gid, uid))}
        now = time.time()
        db.execute('DELETE FROM league_lineup WHERE gid=? AND uid=?', (gid, uid))
        db.executemany('INSERT INTO league_lineup VALUES(?,?,?,?,?)', [(gid, uid, r, p, placed.get((r, p)) or now) for r, p in pairs])
        store.check_people(db, gid, uid)
        return store._sync_contracts(db, gid, uid)


def _photo(pid):
    """Versioned photo URL (league_web.photo_url): a replaced photo shows up right after the restart."""
    try:
        from .league_web import photo_url
        return photo_url(pid)
    except Exception:
        return f'/cs-league/photo/{pid}'


def _bio(store, pid):
    """人物介绍 (bios.py): {'text': built from the data, 'story': hand-written career story or ''}."""
    try:
        from . import bios
        return bios.bio(store, pid)
    except Exception:
        return {'text': '', 'story': '', 'source': ''}


def _card(store, r):
    p = r['player']
    if r.get('coach'):      # 教练卡 (coaches.py)
        from . import coaches
        return dict(coaches.card(p['id'], r['qty']), pid=p['id'], coach=True, price=r['price'], voucher=r['voucher'], new=r['qty'] == 1, owner=r['owner'])
    return {'pid': p['id'], 'name': p['name'], 'team': p.get('team') or '', 'country': p.get('country') or '', 'tier': r['tier'], 'pos': store.position(p['id']), 'qty': r['qty'],
            'price': r['price'], 'voucher': r['voucher'], 'owner': r['owner'], 'new': r['qty'] == 1,
            'photo': _photo(p['id']), 'bio': _bio(store, p['id'])}


def register(app, store, matches, root):
    limits = defaultdict(deque)

    async def page(request):
        if not request.match_info['gid'].isdigit():
            raise web.HTTPNotFound()
        return web.FileResponse(root / 'web/index.html')

    async def static(request):
        name = request.match_info['name']
        if name not in STATIC:
            raise web.HTTPNotFound()
        return web.FileResponse(root / 'web' / name)

    def auth(gid, request):
        header = request.headers.get('Authorization', '')
        group_token = header[7:] if header.startswith('Bearer ') else ''
        manager = request.headers.get('X-Manager-Token', '')
        if len(group_token) > 100 or len(manager) > 100:
            raise PermissionError('登录信息无效。')
        with store.connect() as db:
            matches.group_auth(db, gid, group_token)
            if not manager:
                raise PermissionError('请先登录经理账号。')
            return matches._auth(db, gid, manager)

    def do_draw(gid, uid, n, nonce):
        cards, error = [], None
        for i in range(n):
            try:
                r = store.draw(gid, uid, f'web:{nonce}:{i}', rate=False)
            except ValueError as exc:
                error = str(exc)
                break
            cards.append(_card(store, r))
            if r['tier'] in ('S', 'L'):
                with store.connect() as db:
                    who = team_profiles.display_name(db,gid,uid)
                if r.get('coach'):
                    from . import coaches
                    ANNOUNCE.append((gid, f'★ {who} 在网页抽卡抽到了 S 级教练{coaches.tag(r["player"]["id"])}！'))
                else:
                    ANNOUNCE.append((gid, (f'★★★ {who} 在网页抽卡抽到了传说级选手' if r['tier'] == 'L' else f'★ {who} 在网页抽卡抽到了 S 级选手') + f'{store.tag(r["player"]["id"])}！'))
        return cards, error

    async def api(request):
        gid, kind = request.match_info['gid'], request.match_info['kind']
        if not gid.isdigit():
            raise web.HTTPBadRequest()
        bucket = limits[gid]
        now = time.monotonic()
        while bucket and bucket[0] < now - 60:
            bucket.popleft()
        if len(bucket) >= 600:
            raise web.HTTPTooManyRequests(text='请求过于频繁，请稍后重试。')
        bucket.append(now)
        try:
            uid = await asyncio.to_thread(auth, gid, request)
            if kind == 'state' and request.method == 'GET':
                result = await asyncio.to_thread(_state, store, gid, uid)
            elif kind == 'academy' and request.method == 'GET':
                result = await asyncio.to_thread(academy.state, store, gid, uid)
            elif kind == 'training-reset' and request.method == 'POST':
                payload = await request.json()
                if not isinstance(payload,dict) or payload.get('team') not in ('main','academy'):
                    raise ValueError('请选择主队或青训队的卡。')
                youth = payload['team']=='academy'
                await asyncio.to_thread(player_training.reset, store, gid, uid, payload.get('copy'),
                                        payload.get('points'), payload.get('nonce'), youth,
                                        quoted_fee=payload.get('fee', 500_000))
                result = await asyncio.to_thread(academy.state if youth else _state, store, gid, uid)
            elif kind == 'academy-event' and request.method == 'GET':
                result = await asyncio.to_thread(academy.fixtures, store, gid, request.query.get('id',''))
            elif kind == 'academy' and request.method == 'POST':
                result = await asyncio.to_thread(academy.act, store, matches, gid, uid, await request.json())
            elif kind == 'purchases' and request.method == 'GET':
                cursor=request.query.get('before')
                if cursor is not None and (not cursor.isascii() or not cursor.isdigit() or len(cursor)>19 or not 0<int(cursor)<2**63):
                    raise ValueError('页码无效。')
                result=await asyncio.to_thread(card_origins.purchases,store,gid,uid,request.query.get('pid'),int(cursor) if cursor else None)
            elif kind == 'draw' and request.method == 'POST':
                payload = await request.json()
                n, nonce = payload.get('count'), payload.get('nonce')
                # vouchers (tournament rewards, admin grants) come on top of the daily draws; 2026-11-17: was + 20
                if not isinstance(n, int) or not 1 <= n <= eco.DAILY_DRAWS + 300:
                    raise ValueError('抽卡次数无效。')
                if not isinstance(nonce, str) or not 8 <= len(nonce) <= 64 or not nonce.replace('-', '').isalnum():
                    raise ValueError('请求编号无效，请刷新页面。')
                cards, error = await asyncio.to_thread(do_draw, gid, uid, n, nonce)
                result = {'cards': cards, 'error': error, 'state': await asyncio.to_thread(_state, store, gid, uid)}
            elif kind == 'reserve' and request.method == 'POST':
                payload = await request.json()
                if not isinstance(payload,dict) or 'pid' not in payload or 'role' not in payload:
                    raise ValueError('替补设置无效。')
                message = await asyncio.to_thread(store.set_reserve,gid,uid,payload['pid'],payload['role'])
                result = {'message': message, 'state': await asyncio.to_thread(_state, store, gid, uid)}
            elif kind == 'lineup' and request.method == 'POST':
                payload = await request.json()
                role, pid = payload.get('role'), payload.get('pid')
                if 'copy_id' in payload:
                    await asyncio.to_thread(store.choose_copy,gid,uid,pid,payload['copy_id'])
                    message='已切换选手版本。'
                elif isinstance(payload.get('lineup'), dict):
                    want = payload['lineup']
                    if not set(want) <= set(ROLES) or not all(p is None or (isinstance(p, str) and p in store.by_id) for p in want.values()):
                        raise ValueError('阵容无效，请刷新页面。')
                    pairs = [(r, p) for r, p in want.items() if p]
                    cost = await asyncio.to_thread(_replace_lineup, store, gid, uid, pairs)
                    message = f'阵容已保存，{len(pairs)}/5 就位' + (f'，已付今日日薪 {money(cost)}。' if cost else '。')
                elif payload.get('clear') is True:
                    await asyncio.to_thread(store.unassign_group, gid, uid)
                    message = '阵容已清空，库存保留（当天已付日薪不退）。'
                elif role not in ROLES:
                    raise ValueError('位置无效。')
                elif pid is None:
                    await asyncio.to_thread(store.unassign_group, gid, uid, role)
                    message = f'{role} 已下阵，卡保留在库存。'
                elif isinstance(pid, str) and pid in store.by_id:
                    cost = await asyncio.to_thread(store.assign_group, gid, uid, [(role, pid)])
                    message = f'{store.by_id[pid]["name"]} 已上阵 {role}' + (f'，已付今日日薪 {money(cost)}。' if cost else '。')
                else:
                    raise ValueError('选手无效。')
                result = {'message': message, 'state': await asyncio.to_thread(_state, store, gid, uid)}
            elif kind == 'team':
                # custom team name / emblem / logo; body can carry a small image, so read past the 4 KB json limit
                def team_io(payload=None):
                    with store.connect() as db:
                        return team_profiles.save(db, gid, uid, payload) if payload is not None else team_profiles.public(db, gid, uid)
                if request.method == 'POST':
                    raw = bytearray()
                    async for chunk in request.content.iter_chunked(16384):
                        if len(raw) + len(chunk) > team_profiles.LOGO_MAX * 2:
                            raise ValueError('图片太大（上限 64 KB）。')
                        raw.extend(chunk)
                    payload = json.loads(raw or b'{}')
                    if not isinstance(payload, dict):
                        raise ValueError('请求无效。')
                    payload = {k: payload[k] for k in ('name', 'emblem', 'logo') if k in payload}
                    result = {'team': await asyncio.to_thread(team_io, payload), 'message': '战队资料已保存。'}
                else:
                    result = {'team': await asyncio.to_thread(team_io)}
            elif kind == 'coach' and request.method == 'POST':
                # 教练卡: {"cid": "coach-zonic"} fields a coach, {"cid": null} leaves the slot empty,
                # {"decompose": "coach-zonic", "n": 1} turns spare copies into funds
                payload = await request.json()
                if not isinstance(payload, dict):
                    raise ValueError('请求无效。')
                from . import coaches
                if 'decompose' in payload:
                    c = payload.get('decompose')
                    if c not in coaches.BY_ID:
                        raise ValueError('教练无效。')
                    n = payload.get('n', 1)
                    text = await asyncio.to_thread(store.coach_command, gid, uid, f'分解 教练 {c} {n if isinstance(n, int) and not isinstance(n, bool) else 0}')
                else:
                    c = payload.get('cid')
                    if c is not None and c not in coaches.BY_ID:
                        raise ValueError('教练无效。')
                    text = await asyncio.to_thread(store.coach_command, gid, uid, f'教练 上阵 {c}' if c else '教练 下阵')
                result = {'message': text, 'state': await asyncio.to_thread(_state, store, gid, uid)}
            elif kind == 'decompose' and request.method == 'POST':
                payload = await request.json() if request.can_read_body else {}
                if payload == {}:   # Older open pages send an empty JSON object.
                    text = await asyncio.to_thread(store.decompose, gid, uid, '重复')
                elif isinstance(payload, dict) and isinstance(payload.get('spare_key'), str):
                    text = await asyncio.to_thread(store.decompose, gid, uid, '重复', expected=payload['spare_key'])
                elif isinstance(payload, dict) and isinstance(payload.get('pid'), str) and type(payload.get('n')) is int:
                    text = await asyncio.to_thread(store.decompose_card, gid, uid, payload.get('pid'), payload.get('n'))
                else:
                    raise ValueError('请选择要分解的卡牌和数量。')
                result = {'message': text, 'state': await asyncio.to_thread(_state, store, gid, uid)}
            elif kind == 'tradeup' and request.method == 'POST':
                # Hand pick by card IDs, or select a tier for automatic contracts.
                payload = await request.json()
                if not isinstance(payload, dict):
                    raise ValueError('请求无效。')
                if 'pids' in payload:
                    text = await asyncio.to_thread(store.tradeup_cards, gid, uid, payload.get('pids'))
                else:
                    if 'coach' in payload:
                        raise ValueError('选手和教练已合并到普通汰换，请刷新后重新确认。')
                    text = await asyncio.to_thread(store.tradeup_auto, gid, uid, payload.get('tier'), payload.get('times', 1))
                result = {'message': text, 'state': await asyncio.to_thread(_state, store, gid, uid)}
            else:
                raise web.HTTPNotFound()
            return web.json_response(result, dumps=lambda o: json.dumps(o, ensure_ascii=False, separators=(',', ':')))
        except PermissionError as exc:
            return web.json_response({'error': str(exc), 'login': True}, status=401)
        except (ValueError, TypeError, json.JSONDecodeError) as exc:
            return web.json_response({'error': str(exc)}, status=400)

    async def world_teams_list(request):
        # Public, read-only: the real iamgri teams #挑战战队 can face (used by the match page's challenge picker).
        from . import world_teams
        rows = [{'id': t['id'], 'name': t['name'], 'no': t['no'], 'stars': t['stars'], 'source': t['source'],
                 'country': t.get('country_zh') or '', 'ers': t.get('ers')}
                for t in world_teams.teams()]
        return web.json_response(rows, dumps=lambda o: json.dumps(o, ensure_ascii=False, separators=(',', ':')))

    async def coach_photo(request):
        # 教练卡 portraits: assets/coaches/<cid>.png when present, else the shared silhouette
        from . import coaches
        cid = request.match_info['cid']
        if cid not in coaches.BY_ID:
            raise web.HTTPNotFound()
        f = root / 'assets' / 'coaches' / f'{cid}.png'
        return web.FileResponse(f if f.is_file() else root / 'web' / 'silhouette.svg', headers={'Cache-Control': 'public, max-age=86400'})

    app.router.add_get('/cs-league/coach-photo/{cid}', coach_photo)
    app.router.add_get('/cs-league/world-teams', world_teams_list)
    app.router.add_get('/cs-league/g/{gid}/draw', page)
    app.router.add_get('/cs-league/gacha/static/{name}', static)
    app.router.add_route('*', '/cs-league/gacha/{gid}/{kind}', api)
