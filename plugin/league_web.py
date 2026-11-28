import asyncio
import hashlib
import logging
import json
import secrets
import time
from collections import defaultdict, deque
from pathlib import Path
from urllib.parse import urlencode
from aiohttp import web
from . import academy, team_style, world_teams
from . import manager_engine, emsim_adapter, emquick_adapter, mod_ratings, mod_players, player_photos
from . import teams as team_profiles
from .economy import POSITION_ZH, TIER_ZH
from . import card_overrides, coaches, inbox, manager_activity


_PHOTO_V={}  # card id -> version of its photo file when the web started (see photo_url)
def _file_ver(path):
    try:st=Path(path).stat()
    except OSError:return ''
    return '%x%x'%(int(st.st_mtime),st.st_size)
def photo_url(pid):
    """Card photo URL with the file version (?v=): the browser keeps it 30 days; a replaced photo file gets a new
    URL on the next restart. Unversioned /cs-league/photo/<id> URLs (built in JS) still work with a 1-day cache."""
    v=_PHOTO_V.get(pid);return f'/cs-league/photo/{pid}'+(f'?v={v}' if v else '')
def _referenced(obj,table,out=None):
    out={} if out is None else out
    if isinstance(obj,str):
        if obj in table:out[obj]=table[obj]
    elif isinstance(obj,dict):
        for k,v in obj.items():
            if k in table:out[k]=table[k]
            _referenced(v,table,out)
    elif isinstance(obj,(list,tuple)):
        for v in obj:_referenced(v,table,out)
    return out


def manager_listings(store, db, gid, uid, names):
    from . import card_versions, player_training
    listings = {}
    for lid,pid,price,oid,amount,buyer,seller_note in db.execute("""
        SELECT l.id,l.pid,l.min_price,o.id,o.amount,o.buyer,coalesce(n.seller_note,'') FROM league_listings l
        LEFT JOIN league_listing_notes n ON n.listing_id=l.id
        LEFT JOIN league_offers o ON o.gid=l.gid AND o.listing_id=l.id AND o.status='active'
        WHERE l.gid=? AND l.seller=? AND l.status='open' ORDER BY l.id DESC,o.amount DESC,o.id
    """,(gid,uid)):
        if lid not in listings:
            listings[lid] = {'id':lid,'pid':pid,'price':price,'offers':0,'top':None,'quotes':[],'seller_note':seller_note}
        if oid is not None:
            listing = listings[lid]
            if not listing['offers']:
                listing['top'] = {'id':oid,'amount':amount,'buyer':buyer,'buyer_name':names.get(buyer,buyer)}
            listing['quotes'].append({'buyer_name':names.get(buyer,buyer),'amount':amount})
            listing['offers'] += 1
    if listings:
        for pid,copies in card_versions.cards(db,gid,uid).get(uid,{}).items():
            for c in copies:
                if c['listing'] in listings:
                    listings[c['listing']].update(copy_id=c['id'],copy_label=player_training.version_label(store,pid,c))
    return list(listings.values())


def manager_profile(store, db, gid, uid, section, before=None):
    """Read only this manager's activity. History uses the underlying records and stable ID cursors."""
    def rows(sql, params):
        cur = db.execute(sql, params)
        keys = [c[0] for c in cur.description]
        return [dict(zip(keys, row)) for row in cur]

    names = team_profiles.group_display_names(db,gid)
    manager = db.execute('SELECT card,nickname FROM league_members WHERE gid=? AND uid=?',(gid,uid)).fetchone()
    identity = dict(uid=uid,manager=(manager[0] or manager[1] or uid) if manager else uid,team=team_profiles.name(db,gid,uid))
    def card(pid):
        info = store.by_id.get(pid) or coaches.BY_ID.get(pid)
        return (store.tier(pid)+' · '+('教练 ' if pid in coaches.BY_ID else '')+info['name']) if info else pid

    def describe_swap(item):
        sent = item['sender'] == uid
        peer = item['recipient'] if sent else item['sender']
        item.update(sent=sent,peer=names.get(peer,peer),offered=card(item['offered']),wanted=card(item['wanted']))

    if section == 'current':
        from . import card_swaps
        listings = manager_listings(store,db,gid,uid,names)
        bids = rows("""SELECT o.id,o.amount,l.id AS listing,l.pid,l.seller,l.min_price AS price,coalesce(n.seller_note,'') AS seller_note
                       FROM league_offers o JOIN league_listings l ON l.id=o.listing_id AND l.gid=o.gid
                       LEFT JOIN league_listing_notes n ON n.listing_id=l.id
                       WHERE o.gid=? AND o.buyer=? AND o.status='active' AND l.status='open'
                       ORDER BY o.id DESC""", (gid,uid))
        wants = rows("""SELECT id,pid,price FROM league_wants WHERE gid=? AND buyer=? AND status='open'
                        ORDER BY id DESC""", (gid,uid))
        for item in listings + bids + wants:
            item['card'] = card(item['pid'])
        book={}
        if bids:
            for lid,buyer,amount in db.execute("""
                SELECT o.listing_id,o.buyer,o.amount FROM league_offers o
                JOIN league_listings l ON l.id=o.listing_id AND l.gid=o.gid
                WHERE o.gid=? AND o.status='active' AND l.status='open' AND EXISTS (
                    SELECT 1 FROM league_offers mine WHERE mine.listing_id=l.id AND mine.gid=o.gid
                    AND mine.buyer=? AND mine.status='active')
                ORDER BY o.listing_id,o.amount DESC,o.id""",(gid,uid)):
                book.setdefault(lid,[]).append({'name':names.get(buyer,buyer),'amount':amount,'mine':buyer==uid})
        for item in bids:
            item['offers']=book.get(item['listing'],[])
            item['seller_name'] = names.get(item['seller'],item['seller'])
        swaps = [s for s in card_swaps.recent(db,gid,uid) if s['status']=='open']
        for item in swaps:
            describe_swap(item)
        counters=store.counteroffers(db,gid,uid)
        for c in counters:c['buyer_name']=names.get(c['buyer'],c['buyer'])
        return dict(**identity,listings=listings,bids=bids,wants=wants,swaps=swaps,counters=counters)

    upper = before-1 if before is not None else 2**63-1
    if section == 'trades':
        items = rows("""SELECT id,created,pid,amount,seller,buyer,listing_id FROM league_trades
                        WHERE gid=? AND (seller=? OR buyer=?) AND id<=? ORDER BY id DESC LIMIT 31""",
                     (gid,uid,uid,upper))
        for item in items:
            sale = item['seller'] == uid
            peer = item['buyer'] if sale else item['seller']
            item.update(card=card(item['pid']),sale=sale,peer=names.get(peer,peer))
    elif section == 'swaps':
        items = rows("""SELECT s.id,s.closed,s.sender,s.recipient,s.offered,s.wanted,s.cash,c.offered_label,c.wanted_label
                        FROM league_swaps s LEFT JOIN swap_copies c ON c.sid=s.id
                        WHERE s.gid=? AND (s.sender=? OR s.recipient=?) AND s.status='accepted' AND s.id<=?
                        ORDER BY s.id DESC LIMIT 31""", (gid,uid,uid,upper))
        for item in items:
            describe_swap(item)
    elif section == 'tourneys':
        from .tournaments import KINDS
        items = rows("""SELECT r.tid AS id,r.kind,r.place,r.prize,r.points,r.day,t.start,v.total AS vrs_total,v.ranked AS vrs_ranked
                        FROM cs_tourney_results r LEFT JOIN cs_tourneys t ON t.id=r.tid AND t.gid=r.gid
                        LEFT JOIN cs_vrs_results v ON v.tid=r.tid AND v.uid=r.uid
                        WHERE r.gid=? AND r.uid=? AND r.tid<=? ORDER BY r.tid DESC LIMIT 31""",(gid,uid,upper))
        for item in items:
            item['event'] = KINDS.get(item['kind'],{}).get('name',item['kind'])
    else:  # individual series, including live matches
        items = rows("""SELECT id,created,status,json_extract(summary,'$.mode') AS mode,
                               json_extract(summary,'$.names') AS names,json_extract(summary,'$.series') AS score,
                               json_extract(summary,'$.uids[0]') AS first,json_extract(summary,'$.winner') AS winner
                        FROM cs_matches WHERE gid=? AND id<=?
                          AND (json_extract(summary,'$.uids[0]')=? OR json_extract(summary,'$.uids[1]')=?)
                        ORDER BY id DESC LIMIT 31""", (gid,upper,uid,uid))
        for item in items:
            side = 0 if item.pop('first') == uid else 1
            labels = json.loads(item.pop('names') or '[]')
            score = json.loads(item['score'] or '[]')
            item['peer'] = labels[1-side] if len(labels)==2 else ''
            item['score'] = score if side==0 else list(reversed(score))
            item['won'] = item['winner']==side if item['winner'] in (0,1) else None
    return dict(**identity,entries=items[:30],next_before=items[29]['id'] if len(items)>30 else None)


async def start_web(store, players, radar, root, matches=None, port=6190, photo_state=None, host='0.0.0.0'):
    root=Path(root)
    if matches is not None and photo_state:matches.photo_state=photo_state  # #挑战战队 rosters: cached db portraits
    def photo_file(p):return (root/p['photo']).resolve() if p.get('photo') else root/'web/silhouette.svg'
    _PHOTO_V.update({p['id']:_file_ver(photo_file(p)) for p in players})
    public_players={p['id']:{'id':p['id'],'name':p['name'],'team':p.get('team',''),'country':p.get('country',''),'photo':photo_url(p['id']),
                           'radar':{k:v for k,v in radar['players'].get(p['id'],{}).items() if k in ('raw','adjusted','raw_percentiles','opposition','percentiles','matches','rounds','first_match','last_match','period_start','period_end','reference_count','source')}} for p in players}
    by_id={p['id']:p for p in players}
    for pid,row in public_players.items():
        row['manager_rating']=manager_engine.RATINGS.get(pid)  # legacy v5 attributes (old matches)
        row['mod_rating']=mod_ratings.public(pid)  # v7 match attributes + radar (iamgri mod 4.1.1)
        src=by_id[pid];row.update({k:src[k] for k in ('pool','era','person','photo_credit') if src.get(k)})  # legend cards; licensed photos need credit
        if src.get('photo_credit') and src.get('photo_source'):row['photo_source']=src['photo_source']
    catalog_revision = secrets.token_hex(16)
    def overrides_changed(pids):  # an approved / reverted card suggestion: refresh what the pages show
        nonlocal catalog_revision
        if any(card in pids for _, _, card in world_teams.ASTRALIS_STARTERS):
            world_teams.load.cache_clear()
        for pid in pids:
            if pid not in public_players:continue
            row = public_players[pid].copy()
            row['mod_rating']=mod_ratings.public(pid)
            row.pop('override',None)
            ov=card_overrides.public(pid)
            if ov:row['override']=ov
            public_players[pid] = row
        catalog_revision = secrets.token_hex(16)
    # card overrides (approved suggestions) are applied before anything else reads ratings or tiers;
    # reviewers = AstrBot admins (admins_id in <AstrBot data>/cmd_config.json, two levels above the plugin)
    card_overrides.init(store,players,root.resolve().parents[1]/'cmd_config.json',overrides_changed)
    from . import player_training
    player_training.season_start(store)
    radar_table=mod_ratings.table()
    mod_radar={'source':mod_ratings.SOURCE,'dimensions':mod_ratings.dimension_meta(),'role_avg':radar_table['role_avg'],
               'role_count':radar_table['role_count'],'role_zh':mod_ratings.ROLE_ZH,'attr_zh':mod_ratings.ATTR_ZH,
               'attr_groups':[[title,list(names)] for title,names in mod_ratings.ATTR_GROUPS],'count':radar_table['count']}
    @web.middleware
    async def headers(request,handler):
        try:response=await handler(request)
        except web.HTTPException as error:response=error
        # 2.5D map models / textures / libs are requested with a content-hash ?v= and never change under one URL: let browsers keep them
        # player photos keep one URL per player (built in several places, incl. JS), so they get a 1-day browser cache plus ETag
        # revalidation (304, no body) afterwards; a replaced photo shows up within a day. Team logos are addressed by content hash.
        path,ok=request.path,response.status in (200,304)
        if ok and (path.startswith('/cs-league/map3d/') or path.startswith('/cs-league/teamlogo/')):cache='public, max-age=2592000, immutable'
        elif ok and request.get('photo_v_ok'):cache='public, max-age=2592000, immutable'  # ?v= matches the file on disk
        elif ok and (path.startswith('/cs-league/photo/') or path=='/cs-league/players/photo'):cache='public, max-age=86400, stale-while-revalidate=604800'
        # the 抽卡 reel's filler pool (draw.js asks ?pool=1): decoration only, a day old is fine; 图鉴 / market keep 60 s
        elif ok and path=='/cs-league/cards' and request.query.get('pool')=='1':cache='public, max-age=86400'
        elif ok and (path=='/cs-league/cards' or path.startswith('/cs-league/card/')):cache='public, max-age=60'  # 图鉴 (approved suggestions change it)
        elif ok and path.startswith(('/cs-league/static/','/cs-league/gacha/static/','/cs-league/coach-photo/')):
            cache='public, no-cache'  # Revalidate public files with FileResponse's ETag.
        else:cache='no-store'
        response.headers.update({'Cache-Control':cache,'X-Content-Type-Options':'nosniff','Referrer-Policy':'no-referrer','X-Frame-Options':'DENY',
            'Content-Security-Policy':"default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' https://q1.qlogo.cn data:; connect-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'"})
        return response
    from . import web_stats  # access statistics by route template (2026-11-26), no ids/tokens/IPs
    stats_mw,stats_flush=web_stats.install(photo_state or root)
    from . import league_proxy  # single writer (2026-11-26): forward to league-core while it is alive
    proxy_mw,proxy_client=league_proxy.install(photo_state or root)
    # gzip text replies before they leave this host (2026-11-28): the public relay's Caddy compressed only after the slow
    # tunnel hop, so e.g. the 228 KB card list crossed it raw. Outermost, so it also covers what league_proxy brings back
    # from league-core (its worker returns plain bodies). Skips encoded bodies, ranges, streams, images, small replies.
    zip_suffix=('.js','.css','.html','.json','.svg','.txt')
    zip_types=('application/json','application/javascript','text/javascript','text/html','text/css','text/plain','image/svg+xml')
    @web.middleware
    async def compress(request,handler):
        response=await handler(request)
        if type(response) not in (web.Response,web.FileResponse) or response.prepared or response.status!=200:return response
        if request.method!='GET' or 'Content-Encoding' in response.headers:return response
        if type(response) is web.FileResponse:
            # FileResponse decides 304 / 206 only while sending; compressing those would leave an empty gzip trailer in the connection
            if any(h in request.headers for h in ('Range','If-Range','If-None-Match','If-Modified-Since')):return response
            if not str(getattr(response,'_path','')).endswith(zip_suffix):return response
        else:
            body=response.body
            if response.content_type not in zip_types or not isinstance(body,(bytes,bytearray)) or len(body)<1024:return response
        vary=response.headers.get('Vary','')
        if 'accept-encoding' not in vary.lower():response.headers['Vary']=vary+', Accept-Encoding' if vary else 'Accept-Encoding'
        if 'gzip' in request.headers.get('Accept-Encoding','').lower():response.enable_compression(web.ContentCoding.gzip)
        return response
    app=web.Application(middlewares=[compress,stats_mw,proxy_mw,headers],client_max_size=4096)
    app.cleanup_ctx.append(stats_flush)
    app.cleanup_ctx.append(proxy_client)
    async def index(request):return web.FileResponse(root/'web/index.html')
    async def asset(request):
        name=request.match_info['name']
        if name not in ('app.js','workspace.js','discussion.js','team_style.js','team_style.css','betting.js','inbox.js','inbox.css','login.js','login.css','style.css','match.js','opponents.js','match.css','match_v7.js','emsim_layouts.json','silhouette.svg','emblem.js','training.js','training.css'):raise web.HTTPNotFound()
        response=web.FileResponse(root/'web'/name)
        if name.endswith('.svg'):response.content_type='image/svg+xml'
        return response
    m3d_root=(root/'web'/'map3d').resolve()
    async def map3d(request):
        # 2.5D replay assets (map models, textures, local three.js/pako); read-only, confined to web/map3d
        path=(m3d_root/request.match_info['path']).resolve()
        if not path.is_relative_to(m3d_root) or not path.is_file():raise web.HTTPNotFound()
        response=web.FileResponse(path,headers={'Cache-Control':'public, max-age=86400'})
        if path.suffix=='.bin':response.content_type='application/octet-stream'
        return response
    async def photo(request):
        player=by_id.get(request.match_info['pid'])
        if not player:raise web.HTTPNotFound()
        if not player.get('photo'):  # 600-card pool: some new cards have no usable portrait
            path=root/'web/silhouette.svg'
            if request.query.get('v') and request.query['v']==_file_ver(path):request['photo_v_ok']=True
            response=web.FileResponse(path);response.content_type='image/svg+xml';return response
        path=(root/player['photo']).resolve()
        if not path.is_relative_to(root.resolve()) or not path.is_file():raise web.HTTPNotFound()
        if request.query.get('v') and request.query['v']==_file_ver(path):request['photo_v_ok']=True
        return web.FileResponse(path)
    # 图鉴 (card codex): every card with its tier / main position / mod stars; public, no group link needed
    def card_list():
        draw={p['id'] for p in getattr(store,'drawable',players)}
        rows=[]
        for p in players:
            pid=p['id'];q=public_players[pid].get('mod_rating') or {}
            rows.append({'id':pid,'name':p['name'],'team':p.get('team',''),'country':p.get('country',''),'photo':public_players[pid]['photo'],
                'tier':store.tiers.get(pid,'C'),'pos':store.positions.get(pid,''),'stars':q.get('stars'),'role_zh':q.get('role_zh',''),
                'legend':p.get('pool')=='legend','era':p.get('era',''),'draw':pid in draw,'adjusted':bool(public_players[pid].get('override')),
                'fit':store.lineup_fit(pid)})
        out={'cards':rows,'tier_zh':TIER_ZH,'position_zh':POSITION_ZH,'mod_radar':mod_radar,'cuts':store.cuts}
        try:   # 图鉴 · 教练卡 (coaches.py, gacha session): public card data, no group fields
            from . import coaches
            keep=('cid','name','team','tier','penalty','photo','story','source','score','honors')
            out['coaches']=[{k:v for k,v in coaches.card(c['id']).items() if k in keep} for c in coaches.COACHES]
            for row in out['coaches']:   # 教练卡提建议: 已调级 C→B (score / honors stay as they were)
                try:row['override']=card_overrides.public(row['cid'])
                except Exception:row['override']=None
            out['coach_meta']={'rate':coaches.COACH_RATE,'pool':len(coaches.COACHES),'penalties':{k or 'none':v for k,v in coaches.PENALTY.items()}}
        except (ImportError,AttributeError):pass
        return out
    async def cards(request):
        revision=catalog_revision
        etag='"'+revision+'"'
        if request.headers.get('If-None-Match')==etag:
            return web.Response(status=304,headers={'ETag':etag})
        response=as_json(card_list())
        response.headers['ETag']=etag
        response.enable_compression()
        return response
    async def bio_api(request):
        # 人物介绍 (bios.py, gacha session): story (Liquipedia, CC BY-SA, `source` = attribution) + data text; public like /card
        pid=request.match_info['pid']
        if pid not in public_players:raise web.HTTPNotFound()
        try:
            from . import bios
            out=await asyncio.to_thread(bios.bio,store,pid)
        except ImportError:out={'text':'','story':'','source':''}
        return as_json(out)
    # 转会成交曲线 (2026-11-20): this group's sales of one card (挂牌成交 + 求购成交, league_trades), oldest first.
    # Outliers (friends passing money at 1 or 9亿) are dropped on a log scale: farther than 5.19 MAD (modified z 3.5)
    # and more than 3x off the median.  Needs 3+ sales; with fewer nothing can be called an outlier.
    def price_history(gid,group_token,pid):
        import math,secrets
        from statistics import median
        with store.connect() as db:
            row=db.execute('SELECT token FROM league_groups WHERE gid=?',(gid,)).fetchone()
            if not row or not secrets.compare_digest(str(row[0]),group_token):raise PermissionError
            rows=db.execute('SELECT amount,created,listing_id FROM league_trades WHERE gid=? AND pid=? AND amount>0 ORDER BY created DESC,id DESC LIMIT 300',(gid,pid)).fetchall()
        pts=[{'t':round(c,1),'price':a,'kind':'want' if l<0 else 'listing'} for a,c,l in reversed(rows)]
        keep,drop=pts,[]
        if len(pts)>=3:
            logs=[math.log(p['price']) for p in pts];mid=median(logs);mad=median(abs(x-mid) for x in logs)
            lim=max(5.19*mad,math.log(3))
            keep=[p for p,x in zip(pts,logs) if abs(x-mid)<=lim];drop=[p for p,x in zip(pts,logs) if abs(x-mid)>lim]
        prices=sorted(p['price'] for p in keep)
        return {'pid':pid,'points':keep,'outliers':drop,'count':len(pts),
                'median':round(median(prices)) if prices else None,'low':prices[0] if prices else None,'high':prices[-1] if prices else None,
                'last':keep[-1]['price'] if keep else None}
    async def price_api(request):
        gid=request.match_info['gid'];pid=request.match_info['pid']
        auth=request.headers.get('Authorization','');token=auth[7:] if auth.startswith('Bearer ') else ''
        if not gid.isdigit() or not token or len(token)>100:raise web.HTTPUnauthorized(text='群访问链接无效，请在QQ群发送 #联赛网页 获取。')
        if pid not in public_players and pid not in coaches.BY_ID:raise web.HTTPNotFound()
        try:out=await asyncio.to_thread(price_history,gid,token,pid)
        except PermissionError:raise web.HTTPUnauthorized(text='群访问链接无效，请在QQ群发送 #联赛网页 获取。')
        return as_json(out)
    async def card(request):
        row=public_players.get(request.match_info['pid'])
        if not row:raise web.HTTPNotFound()
        return as_json(row)
    async def training_attributes(request):
        gid, uid, pid = (request.match_info[k] for k in ('gid', 'uid', 'pid'))
        auth = request.headers.get('Authorization', '')
        token = auth[7:] if auth.startswith('Bearer ') else ''
        if not token or not token.isascii() or len(token)>100 or not matches:
            raise web.HTTPUnauthorized()
        def read():
            with store.connect() as db:
                db.execute('BEGIN')
                matches.group_auth(db, gid, token)
                return player_training.attribute_preview(store, db, gid, uid, pid)
        try:
            out = await asyncio.to_thread(read)
        except PermissionError:
            raise web.HTTPUnauthorized()
        if out is None:
            raise web.HTTPNotFound()
        return as_json(out)
    # 图鉴 → 提建议: managers suggest tier / attribute changes, AstrBot admins review (card_overrides.py)
    suggest_hits=defaultdict(deque)
    def suggest_io(gid,group_token,manager,body):
        with store.connect() as db:
            matches.group_auth(db,gid,group_token)
            if not manager:raise PermissionError('请先登录经理账号。')
            uid=matches._auth(db,gid,manager)
            if body is None:return card_overrides.state(db,gid,uid)
            act,sid=body.get('action'),body.get('id')
            if act in ('withdraw','approve','reject') and (isinstance(sid,bool) or not isinstance(sid,int)):raise card_overrides.Rejected('建议编号无效。')
            if act=='submit':out=card_overrides.submit(db,gid,uid,str(body.get('pid',''))[:80],body.get('tier'),body.get('attrs'),str(body.get('reason','')),body.get('pos'))
            elif act=='withdraw':out=card_overrides.withdraw(db,gid,uid,sid)
            elif act in ('approve','reject'):
                out={'changed':card_overrides.decide(db,uid,sid,act=='approve',body.get('tier'),body.get('attrs'),str(body.get('note','')),bool(body.get('edited')),body.get('pos'))}
            elif act=='adjust':  # admin edits a card directly (no suggestion)
                pid=str(body.get('pid',''))[:80];out={'applied':card_overrides.admin_set(db,uid,pid,body.get('tier'),body.get('attrs'),body.get('pos')),'changed':[pid]}
            elif act=='revert':out={'changed':card_overrides.revert(db,uid,str(body.get('pid',''))[:80])}
            else:raise card_overrides.Rejected('未知操作。')
            return dict(out,state=card_overrides.state(db,gid,uid))
    async def suggest(request):
        gid=request.match_info['gid'];auth=request.headers.get('Authorization','')
        token=auth[7:] if auth.startswith('Bearer ') else '';manager=request.headers.get('X-Manager-Token','')
        if matches is None:raise web.HTTPNotFound()
        if not gid.isdigit() or len(token)>100 or len(manager)>100:raise web.HTTPUnauthorized(text='登录信息无效。')
        body=None
        if request.method=='POST':
            bucket=suggest_hits[gid+':'+manager[:16]];now=time.time()
            while bucket and bucket[0]<now-60:bucket.popleft()
            if len(bucket)>=60:raise web.HTTPTooManyRequests(text='操作太频繁，请稍后再试。')  # an admin clearing a queue
            bucket.append(now)
            try:body=await request.json()
            except ValueError:raise web.HTTPBadRequest(text='请求格式无效。')
            if not isinstance(body,dict):raise web.HTTPBadRequest(text='请求格式无效。')
        elif request.method!='GET':raise web.HTTPMethodNotAllowed(request.method,['GET','POST'])
        try:return as_json(await asyncio.to_thread(suggest_io,gid,token,manager,body))
        except PermissionError as e:raise web.HTTPForbidden(text=str(e))
        except card_overrides.Rejected as e:raise web.HTTPBadRequest(text=str(e))
        except ValueError as e:raise web.HTTPForbidden(text=str(e))  # not an active member of the group
    market_hits=defaultdict(deque)
    def market_io(gid,group_token,manager,body):
        # 转会市场 on the page (2026-11-19): the store methods behind #挂牌 / #出价 / #撤回报价 / #接受报价 / #取消挂牌,
        # so the rules (reserved copies, frozen bids, match locks, funds) stay in one place; what would be visible in the
        # group as a command (a listing, a bid, a sale) is announced there.
        from . import card_swaps
        from .league import parse_money,money,quote_money
        from . import gacha_web
        with store.connect() as db:
            db.execute('BEGIN')
            matches.group_auth(db,gid,group_token)
            if not manager:raise PermissionError('请先登录经理账号。')
            uid=matches._auth(db,gid,manager)
            if body is None:
                names=team_profiles.group_display_names(db,gid)
                members=[{'uid':u,'name':names.get(u,u),'n':k} for u,k in db.execute("SELECT m.uid,(SELECT count(*) FROM league_lineup l WHERE l.gid=m.gid AND l.uid=m.uid) FROM league_members m WHERE m.gid=? AND coalesce(m.active,1)<>0 ORDER BY m.uid",(gid,))]
                wants=[{'id':i,'pid':p,'price':v,'buyer':b,'buyer_name':names.get(b,b)} for i,p,v,b in db.execute("SELECT id,pid,price,buyer FROM league_wants WHERE gid=? AND status='open' ORDER BY price DESC,id",(gid,))] if hasattr(store,'want') else []
                listings = manager_listings(store,db,gid,uid,names)
                swaps=card_swaps.recent(db,gid,uid)
                swap_coaches=card_swaps.spare_coaches(db,gid)
                return {'uid':uid,'members':members,'wants':wants,'listings':listings,'swaps':swaps,'coach_cards':swap_coaches.get(uid,[]),'swap_coaches':swap_coaches,'counters':store.counteroffers(db,gid,uid)}
            who=team_profiles.display_name(db,gid,uid)
        def num(key):
            v=body.get(key)
            if isinstance(v,bool) or not isinstance(v,int) or not 0<v<2**63:raise ValueError('编号无效。')
            return v
        def amount(key):
            v=body.get(key)
            if isinstance(v,int) and not isinstance(v,bool):
                if not 1<=v<=1_000_000_000_000:raise ValueError('金额必须是1至1万亿之间的整数游戏币。')   # same range as parse_money
                return v
            if not isinstance(v,str) or not v.strip():raise ValueError('请输入金额，例如 120万。')
            return parse_money(v.strip()[:24])
        def nick(u):
            with store.connect() as db:return team_profiles.display_name(db,gid,u)
        act,note=body.get('action'),None
        if act=='swap':
            target=body.get('recipient')
            if not isinstance(target,str) or not target.isdigit():raise ValueError('请选择本群经理。')
            paid=body.get('cash')
            cash=0 if paid=='0' or (type(paid) is int and paid==0) else amount('cash')
            offered,wanted=body.get('offered'),body.get('wanted')
            sid=card_swaps.propose(store,gid,uid,target,offered,wanted,cash,body.get('offered_copy'),body.get('wanted_copy'),listing_id=body.get('listing_id'))
            msg=f'换卡报价 #{sid} 已发给 {nick(target)}：{card_swaps.describe(store,offered,wanted,cash)}。'
        elif act in ('swap_accept','swap_reject','swap_withdraw'):
            msg=card_swaps.respond(store,gid,uid,num('id'),act.removeprefix('swap_'))
        elif act in ('batch_list','reprice'):
            msg=store.manage_listings(gid,uid,act,body.get('items'),body.get('request_id'))
        elif act=='list':
            pid=str(body.get('pid',''))[:80]
            auto_accept=body.get('auto_accept',False)
            price=amount('price')
            lid=store.listing(gid,uid,pid,price,copy_id=body.get('copy_id'),
                              seller_note=body.get('seller_note',''),auto_accept=auto_accept)
            version=f" · 版本 #{body['copy_id']}" if pid in store.by_id and body.get('copy_id') else ''
            mode='达到挂牌价的首个有效报价会自动成交。' if auto_accept else '买方出价后你可以在这里接受。'
            msg=f'挂牌成功 #{lid}：{store.tag(pid)} ×1{version}，底价 {money(price)}。{mode}'
            best=store.best_want(gid,pid,exclude=uid) if hasattr(store,'best_want') else None
            if best and best[1]>=price:
                action='取消这条教练挂牌后可以直接卖给他' if pid in coaches.BY_ID else f'可以在挂牌 #{lid} 点「供给求购」成交'
                msg+=f' 提示：求购#{best[0]} 出价 {money(best[1])}，{action}。'
            note=f'【转会】{who} 挂牌 #{lid}：{store.tag(pid)} ×1，底价 {money(price)}。#联赛网页 → 转会 出价'
        elif act in ('offer','bargain'):
            a=amount('amount')
            oid,sale=store.submit_offer(gid,uid,num('id'),a,bargain=act=='bargain')
            msg=sale or f'报价成功 #{oid}：{quote_money(a)} 已冻结，等待卖方确认。'
        elif act=='counter':
            cid=store.counter(gid,uid,num('id'),amount('amount'))
            msg=f'已发出回价 #{cid}，等待买家回应。'
        elif act in ('counter_accept','counter_decline','counter_withdraw'):
            msg=store.respond_counter(gid,uid,num('id'),act.removeprefix('counter_'))
        elif act=='decline_offer':msg=store.decline_offer(gid,uid,num('id'))
        elif act=='accept':
            oid=num('id')
            with store.connect() as db:r=db.execute('SELECT o.buyer,o.amount,l.pid FROM league_offers o JOIN league_listings l ON l.id=o.listing_id WHERE o.id=? AND o.gid=?',(oid,gid)).fetchone()
            msg=store.accept(gid,uid,oid)
            if r:note=f'【转会】成交：{store.tag(r[2])} ×1 {who} → {nick(r[0])}，成交价 {money(r[1])}。'
        elif act=='withdraw':msg=store.withdraw(gid,uid,num('id'))
        elif act=='cancel':msg=store.cancel_listing(gid,uid,num('id'))
        # 求购 (2026-11-20, league.py store.want / fill_want / cancel_want): the buyer freezes a price, a holder sells at once
        elif act in ('want','sell','cancel_want') and not hasattr(store,'want'):raise ValueError('求购功能尚未开放。')
        elif act=='want':
            pid=str(body.get('pid',''))[:80]
            if pid not in store.by_id and pid not in coaches.BY_ID:
                q=str(body.get('name','')).strip()[:40]
                if not q:raise ValueError('请输入要求购的卡名，例如 NiKo 或 教练 zonic。')
                pid=store.resolve_want_card(q)
            price=amount('price');wid=store.want(gid,uid,pid,price)
            from . import league as _league
            with store.connect() as db:cheap=db.execute("SELECT id,min_price FROM league_listings WHERE gid=? AND pid=? AND status='open' AND seller<>? AND min_price<=? ORDER BY min_price,id LIMIT 1",(gid,pid,uid,price)).fetchone()
            msg=f'求购成功 #{wid}：{store.tag(pid)} ×1，出价 {money(price)} 已冻结。有这张卡的经理可以直接卖给你；{getattr(_league,"WANT_DAYS",7)} 天未成交自动取消。'
            if cheap:msg+=f' 提示：挂牌 #{cheap[0]} 底价只要 {money(cheap[1])}，也可以直接出价。'
            note=f'【求购】{who} 求购 {store.tag(pid)} ×1，出价 {money(price)}（求购#{wid}）。有卡可 #出售 {wid}'
        elif act=='sell':
            wid=num('id');msg,buyer,pid,price=store.fill_want(gid,uid,wid,copy_id=body.get('copy_id'),listing_id=body.get('listing_id'))
            note=f'【转会】成交（求购#{wid}）：{store.tag(pid)} ×1 {who} → {nick(buyer)}，{money(price)}'
        elif act=='cancel_want':msg=store.cancel_want(gid,uid,num('id'))
        else:raise ValueError('未知操作。')
        # 2026-11-20 (user): market actions no longer post to the group; main.py sends a daily 转会日报 (trade_digest.py)
        return {'ok':True,'msg':msg}
    async def market(request):
        gid=request.match_info['gid'];auth=request.headers.get('Authorization','')
        token=auth[7:] if auth.startswith('Bearer ') else '';manager=request.headers.get('X-Manager-Token','')
        if matches is None:raise web.HTTPNotFound()
        if not gid.isdigit() or len(token)>100 or len(manager)>100:raise web.HTTPUnauthorized(text='登录信息无效。')
        body=None
        if request.method=='POST':
            bucket=market_hits[gid+':'+manager[:16]];now=time.time()
            while bucket and bucket[0]<now-60:bucket.popleft()
            if len(bucket)>=30:raise web.HTTPTooManyRequests(text='操作太频繁，请稍后再试。')
            bucket.append(now)
            try:body=await request.json()
            except ValueError:raise web.HTTPBadRequest(text='请求格式无效。')
            if not isinstance(body,dict):raise web.HTTPBadRequest(text='请求格式无效。')
        elif request.method!='GET':raise web.HTTPMethodNotAllowed(request.method,['GET','POST'])
        try:return as_json(await asyncio.to_thread(market_io,gid,token,manager,body))
        except PermissionError as e:raise web.HTTPForbidden(text=str(e))
        except ValueError as e:raise web.HTTPBadRequest(text=str(e))
    # 小号反作弊 (anti_alt.py, 2026-11-20).  Behind the SSH tunnel request.remote is the same local address for
    # everyone, so the client IP is the rightmost X-Forwarded-For entry (added by the front proxy; left ones can be forged).
    def client_ip(request):
        remote=request.remote or ''
        local=remote in ('','::1') or remote.startswith(('127.','10.','192.168.','172.'))
        fwd=[x.strip() for x in request.headers.get('X-Forwarded-For','').split(',') if x.strip()]
        if fwd:return fwd[-1][:64]
        return '' if local else remote[:64]
    async def daily_entry(request):
        gid = request.match_info['gid']
        auth = request.headers.get('Authorization', '')
        token = auth[7:] if auth.startswith('Bearer ') else ''
        manager = request.headers.get('X-Manager-Token', '')
        if not gid.isascii() or not gid.isdigit() or not token.isascii() or len(token) > 100:
            raise web.HTTPForbidden(text='请从本群联赛链接进入。')
        if not manager or not manager.isascii() or len(manager) > 100:
            raise web.HTTPUnauthorized(text='请先登录经理账号。')
        try:
            body = await request.json()
        except ValueError:
            raise web.HTTPBadRequest(text='报名请求无效。')
        if (not isinstance(body, dict) or type(body.get('id')) is not int or not 0 < body['id'] < 2**63
                or body.get('action') not in ('join', 'leave')):
            raise web.HTTPBadRequest(text='报名请求无效。')
        def io():
            with store.connect() as db:
                db.execute('BEGIN IMMEDIATE')
                matches.group_auth(db, gid, token)
                try:
                    uid = matches._auth(db, gid, manager)
                except PermissionError as exc:
                    raise web.HTTPUnauthorized(text=str(exc)) from exc
                return store.tourneys.daily_entry(db, gid, uid, body['id'], body['action'] == 'join', time.time())
        try:
            return as_json({'msg': await asyncio.to_thread(io)})
        except PermissionError as exc:
            raise web.HTTPForbidden(text=str(exc)) from exc
        except ValueError as exc:
            raise web.HTTPBadRequest(text=str(exc)) from exc

    async def academy_cup_api(request):
        gid = request.match_info['gid']
        auth = request.headers.get('Authorization', '')
        token = auth[7:] if auth.startswith('Bearer ') else ''
        if not gid.isascii() or not gid.isdigit() or not token.isascii() or not token or len(token) > 100:
            raise web.HTTPUnauthorized(text='请从本群联赛链接进入。')
        if not matches or not getattr(store, 'tourneys', None):
            raise web.HTTPServiceUnavailable(text='青训杯赛况暂不可用。')

        def read():
            with store.connect() as db:
                db.execute('BEGIN')
                matches.group_auth(db, gid, token)
                return store.tourneys.academy_board(db, gid)

        try:
            return as_json(await asyncio.to_thread(read))
        except PermissionError:
            raise web.HTTPUnauthorized(text='请从本群联赛链接进入。')

    async def bet_api(request):
        bets=getattr(getattr(store,'tourneys',None),'betting',None)
        if bets is None or matches is None:raise web.HTTPServiceUnavailable(text='竞猜服务尚未就绪。')
        gid=request.match_info['gid']
        auth=request.headers.get('Authorization','')
        token=auth[7:] if auth.startswith('Bearer ') else ''
        manager=request.headers.get('X-Manager-Token','')
        if not gid.isdigit() or not token.isascii() or len(token)>100:raise web.HTTPForbidden(text='请从本群联赛链接进入。')
        if manager and (not manager.isascii() or len(manager)>100):raise web.HTTPUnauthorized(text='请重新登录经理账号。')
        submit=request.method=='POST'
        body=None
        if submit:
            try:body=await request.json()
            except ValueError:raise web.HTTPBadRequest(text='注单格式无效。')
            if not isinstance(body,dict):raise web.HTTPBadRequest(text='注单格式无效。')
        def io():
            with store.connect() as db:
                db.execute('BEGIN IMMEDIATE' if submit else 'BEGIN')
                try:matches.group_auth(db,gid,token)
                except PermissionError as exc:raise web.HTTPForbidden(text=str(exc))
                uid=None
                if manager:
                    try:uid=matches._auth(db,gid,manager)
                    except (PermissionError,ValueError) as exc:raise web.HTTPUnauthorized(text=str(exc))
                if submit:
                    if not uid:raise web.HTTPUnauthorized(text='请先登录经理账号。')
                    return bets.web_place(db,gid,uid,body)
                return bets.web_view(db,gid,uid)
        try:return as_json(await asyncio.to_thread(io))
        except ValueError as exc:raise web.HTTPBadRequest(text=str(exc))

    from . import discussion

    async def discussion_api(request):
        if matches is None:raise web.HTTPServiceUnavailable()
        gid=request.match_info['gid']
        auth=request.headers.get('Authorization','')
        token=auth[7:] if auth.startswith('Bearer ') else ''
        manager=request.headers.get('X-Manager-Token','')
        if not gid.isdigit() or not token.isascii() or len(token)>100:
            raise web.HTTPForbidden(text='请从本群联赛链接进入。')
        if manager and (not manager.isascii() or len(manager)>100):
            raise web.HTTPUnauthorized(text='请重新登录经理账号。')
        submit=request.method=='POST'
        body, before=None,None
        if submit:
            try:body=await request.json()
            except ValueError:raise web.HTTPBadRequest(text='讨论区请求无效。')
            if not isinstance(body,dict):raise web.HTTPBadRequest(text='讨论区请求无效。')
        elif 'before' in request.query:
            priority, separator, raw = request.query['before'].rpartition(':')
            if not raw.isascii() or not raw.isdecimal() or len(raw)>19 or not 0<int(raw)<2**63:
                raise web.HTTPBadRequest(text='翻页参数无效。')
            if separator and priority not in ('0','1','2','3'):
                raise web.HTTPBadRequest(text='翻页参数无效。')
            before=(int(priority),int(raw)) if separator else int(raw)

        def io():
            with store.connect() as db:
                db.execute('BEGIN IMMEDIATE' if submit else 'BEGIN')
                try:matches.group_auth(db,gid,token)
                except PermissionError as exc:raise web.HTTPForbidden(text=str(exc)) from exc
                uid=None
                if manager:
                    try:uid=matches._auth(db,gid,manager)
                    except (PermissionError,ValueError) as exc:raise web.HTTPUnauthorized(text=str(exc)) from exc
                can_resolve = bool(uid and card_overrides.is_admin(uid))
                if submit:
                    if not uid:raise web.HTTPUnauthorized(text='请先登录经理账号。')
                    try:return discussion.apply(db,gid,uid,body,can_resolve=can_resolve)
                    except PermissionError as exc:raise web.HTTPForbidden(text=str(exc)) from exc
                return discussion.view(db,gid,uid,before,can_resolve=can_resolve)

        try:return as_json(await asyncio.to_thread(io))
        except ValueError as exc:raise web.HTTPBadRequest(text=str(exc)) from exc

    async def private_page(request, profile=False, messages=False, activity=False):
        if matches is None:
            raise web.HTTPServiceUnavailable()
        gid = request.match_info['gid']
        auth = request.headers.get('Authorization', '')
        group_token = auth[7:] if auth.startswith('Bearer ') else ''
        manager = request.headers.get('X-Manager-Token', '')
        if not gid.isdigit() or not group_token or not group_token.isascii() or len(group_token) > 100:
            raise web.HTTPForbidden(text='请从本群的联赛链接进入。')
        if not manager or not manager.isascii() or len(manager) > 100:
            raise web.HTTPUnauthorized(text='请先登录经理账号。')
        action=None
        if messages and request.method=='POST':
            try:body=await request.json()
            except ValueError:raise web.HTTPBadRequest(text='消息操作无效。')
            if not isinstance(body,dict) or body.get('action') not in ('read','read_all'):
                raise web.HTTPBadRequest(text='消息操作无效。')
            action=body['action']
            message_id=body.get('id')
            if type(message_id) is not int or not 0<message_id<2**63:raise web.HTTPBadRequest(text='消息编号无效。')
        summary=request.query.get('summary')=='1'
        direction = request.query.get('direction', 'all')
        cursor = request.query.get('before')
        section = request.query.get('section','current')
        if profile and section not in ('current','trades','swaps','tourneys','matches'):
            raise web.HTTPBadRequest(text='个人主页栏目无效。')
        if not profile and direction not in ('all', 'income', 'expense'):
            raise web.HTTPBadRequest(text='收支筛选无效。')
        if cursor is not None and (len(cursor) > 19 or not cursor.isascii() or not cursor.isdigit()
                                   or not 0 < int(cursor) < 2**63):
            raise web.HTTPBadRequest(text='页码无效。')

        def read():
            with store.connect() as db:
                db.execute('BEGIN IMMEDIATE' if action or activity else 'BEGIN')
                try:
                    matches.group_auth(db, gid, group_token)
                except PermissionError as exc:
                    raise web.HTTPForbidden(text=str(exc))
                try:
                    uid = matches._auth(db, gid, manager)
                except (PermissionError, ValueError) as exc:
                    raise web.HTTPUnauthorized(text=str(exc))
                if activity:
                    manager_activity.touch(db,gid,uid)
                    return {'ok':True}
                before = int(cursor) if cursor else None
                if messages:
                    if action:inbox.mark(db,gid,uid,action,message_id)
                    return inbox.read(db,gid,uid,before,summary or bool(action))
                if profile:
                    return manager_profile(store,db,gid,uid,section,before)
                return store.ledger_page(db, gid, uid, direction, before)
        return as_json(await asyncio.to_thread(read))

    async def activity(request):
        return await private_page(request,activity=True)

    async def messages(request):
        return await private_page(request,messages=True)

    async def profile(request):
        return await private_page(request,profile=True)

    async def me(request):
        # who is logged in (the shared header chip, web/login.js): 401 when the manager session is missing or expired
        gid=request.match_info['gid'];auth=request.headers.get('Authorization','')
        ip=client_ip(request);device=request.headers.get('X-Device','')[:64]
        token=auth[7:] if auth.startswith('Bearer ') else '';manager=request.headers.get('X-Manager-Token','')
        if matches is None:raise web.HTTPNotFound()
        if not gid.isdigit() or len(token)>100 or len(manager)>100:raise web.HTTPUnauthorized(text='登录信息无效。')
        def io():
            with store.connect() as db:
                matches.group_auth(db,gid,token)
                if not manager:return None
                try:uid=matches._auth(db,gid,manager)
                except (PermissionError,ValueError):return None
                row=db.execute('SELECT nickname,card FROM league_members WHERE gid=? AND uid=?',(gid,uid)).fetchone()
                team=team_profiles.name(db,gid,uid)
                frozen=False
                try:
                    from . import anti_alt
                    anti_alt.record(db,gid,uid,ip,device);frozen=bool(anti_alt.frozen(db,gid,uid))
                except Exception as exc:logging.getLogger(__name__).warning('anti_alt record skipped: %r',exc)
            return {'uid':uid,'name':(row[1] or row[0]) if row else uid,'team':team or None,'admin':card_overrides.is_admin(uid),'frozen':frozen}
        try:out=await asyncio.to_thread(io)
        except PermissionError as e:raise web.HTTPForbidden(text=str(e))
        if out is None:return web.json_response({'error':'经理登录已过期，请重新登录。'},status=401)
        return as_json(out)
    # 小号审核 (AstrBot admins): suspects / rings / frozen list / log of this group; freeze, unfreeze, mark checked
    def enforced():
        # the market limits live in league.py (gacha session): until it calls anti_alt.check_trade a freeze changes nothing
        import inspect
        try:return 'check_trade' in inspect.getsource(type(store)._settle_offer) and 'check_active' in inspect.getsource(type(store)._check_listing_owner)
        except (TypeError,OSError,AttributeError):return False
    def alt_io(gid,group_token,manager,body):
        from . import anti_alt, vac
        with store.connect() as db:
            matches.group_auth(db,gid,group_token)
            if not manager:raise PermissionError('请先登录经理账号。')
            uid=matches._auth(db,gid,manager)
            if not card_overrides.is_admin(uid):raise LookupError('仅 AstrBot 管理员可以查看小号审核。')
            db.execute('BEGIN IMMEDIATE' if body is not None else 'BEGIN')
            names={u:(c or n or u) for u,n,c in db.execute('SELECT uid,nickname,card FROM league_members WHERE gid=?',(gid,))}
            if body is not None:
                act=body.get('action');who=str(body.get('uid') or '')[:24]
                if act in ('freeze','unfreeze') and who not in names:raise ValueError('本群没有这个经理。')
                if act=='freeze':anti_alt.freeze(db,gid,who,uid,str(body.get('reason') or '')[:80])
                elif act=='unfreeze':anti_alt.unfreeze(db,gid,who,uid)
                elif act in ('approve_review','dismiss_review'):
                    vac.decide(db,gid,body.get('id'),uid,act=='approve_review')
                elif act=='clear':
                    key=str(body.get('key') or '')[:80];hit=next((x for x in anti_alt.suspects(db,gid,store.tier) if x['key']==key),None)
                    if not hit:raise ValueError('这条可疑记录已不存在，请刷新。')
                    anti_alt.clear(db,gid,key,hit['score'],uid)
                else:raise ValueError('未知操作。')
            fs=anti_alt.suspects(db,gid,store.tier)
            used={u for x in fs for u in x['uids']}|{x['uid'] for x in anti_alt.frozen_list(db,gid)}
            rules={'enforced':enforced(),'pair_days':anti_alt.PAIR_DAYS,'pair_cap':anti_alt.PAIR_CAP,'new_days':anti_alt.NEW_DAYS,'new_cap':anti_alt.NEW_CAP,'fair':anti_alt.FAIR,'low':anti_alt.LOW,'high':anti_alt.HIGH,'s_player_high':anti_alt.eco.PRICE_BAND['S'][1]}
            queue=vac.pending(db,gid)
            used.update(q['uid'] for q in queue)
            return {'activity':manager_activity.report(db,gid),'reviews':queue,'findings':fs,'rings':anti_alt.clusters(fs),'frozen':anti_alt.frozen_list(db,gid),'log':anti_alt.log(db,gid),
                    'names':{u:names.get(u,u) for u in used|{x['by'] for x in anti_alt.log(db,gid) if x['by']}},'rules':rules}
    async def alt_api(request):
        gid=request.match_info['gid'];auth=request.headers.get('Authorization','')
        token=auth[7:] if auth.startswith('Bearer ') else '';manager=request.headers.get('X-Manager-Token','')
        if matches is None:raise web.HTTPNotFound()
        if not gid.isdigit() or len(token)>100 or len(manager)>100:return web.json_response({'error':'登录信息无效。'},status=401)
        body=None
        if request.method=='POST':
            try:body=await request.json()
            except Exception:body=None
            if not isinstance(body,dict):return web.json_response({'error':'请求格式错误。'},status=400)
        elif request.method!='GET':raise web.HTTPMethodNotAllowed(request.method,['GET','POST'])
        try:out=await asyncio.to_thread(alt_io,gid,token,manager,body)
        except LookupError as exc:return web.json_response({'error':str(exc)},status=403)
        except PermissionError as exc:return web.json_response({'error':str(exc)},status=401)
        except (ValueError,TypeError) as exc:return web.json_response({'error':str(exc)},status=400)
        return as_json(out)
    def board_json(gid,token,known_catalog,market_only):
        revision = catalog_revision
        snapshot=store.snapshot(gid,token,include_tourneys=not market_only)
        players=public_players
        if market_only:
            snapshot={k:snapshot[k] for k in ('members','listings','offers','wants','trades','economy','market_coaches')}
            snapshot['members']=[{k:m[k] for k in ('uid','nickname','card','active','team','balance','held','inventory','lineup','copies')}
                                 for m in snapshot['members']]
            snapshot['economy']={k:snapshot['economy'][k] for k in ('tiers','positions','position_zh','price_band')}
            players={pid:{k:p[k] for k in ('id','name','team','photo')} for pid,p in public_players.items()}
        # 600-card pool: only the cards this group's snapshot mentions (lineups, listings, trades...), not all 600
        referenced = _referenced(dict(snapshot,economy={k:v for k,v in snapshot.get('economy',{}).items() if k not in ('tiers','positions')}),players)
        version = hashlib.sha256('\0'.join([revision, 'market' if market_only else 'board', *sorted(referenced)]).encode()).hexdigest()
        if version != known_catalog:
            snapshot['players'] = referenced
            snapshot['training_plans'] = {pid: plan for pid in referenced if (plan := player_training.plan(store, pid))}
        fielded = {pid for m in snapshot.get('members',[]) for pid in m.get('lineup',{}).values()}
        snapshot['fit'] = {pid:store.lineup_fit(pid) for pid in fielded if pid in store.fit}
        snapshot['catalog_revision']=revision
        if not market_only:
            snapshot['period_end']=radar.get('period_end')
            snapshot['rating_method']=radar.get('method')
            snapshot['mod_radar']=mod_radar
        return json.dumps(snapshot,ensure_ascii=False,separators=(',',':')).encode('utf-8'), version
    async def data(request):
        auth=request.headers.get('Authorization','')
        token=auth[7:] if auth.startswith('Bearer ') else ''
        gid=request.match_info['gid']
        if not gid.isdigit() or not token.isascii() or len(token)>100:raise web.HTTPUnauthorized(text='群访问链接无效，请在QQ群发送 #联赛网页 获取。')
        try:body,version=await asyncio.to_thread(board_json,gid,token,request.headers.get('X-Player-Catalog'),request.query.get('view')=='market')
        except PermissionError:raise web.HTTPUnauthorized(text='群访问链接无效，请在QQ群发送 #联赛网页 获取。')
        response = web.Response(body=body,content_type='application/json',charset='utf-8',zlib_executor_size=16384)
        response.headers['X-Player-Catalog'] = version
        response.headers['Vary'] = 'Accept-Encoding, X-Player-Catalog'
        if len(body) >= 8192:
            response.enable_compression()
        return response
    def opponents(gid, youth=False):
        scope = academy.PREFIX + gid if youth else gid
        with store.connect() as db:
            db.execute('BEGIN')
            members, lineups = {}, defaultdict(dict)
            if youth:
                rows = db.execute('''SELECT m.uid,coalesce(nullif(t.name,''),coalesce(nullif(main.name,''),nullif(m.card,''),
                    nullif(m.nickname,''),m.uid) || '青训队'),m.card,m.nickname,l.role,l.pid,0 FROM academy_clubs c
                    JOIN league_members m USING(gid,uid) JOIN league_lineup l ON l.uid=c.uid AND l.gid=?
                    JOIN league_inventory i ON i.gid=l.gid AND i.uid=l.uid AND i.pid=l.pid AND i.qty>0
                    LEFT JOIN league_teams t ON t.uid=l.uid AND t.gid=l.gid
                    LEFT JOIN league_teams main ON main.gid=c.gid AND main.uid=c.uid
                    WHERE c.gid=? AND m.active<>0 ORDER BY m.uid''', (scope,gid))
            else:
                rows = db.execute("""
                    SELECT m.uid,t.name,m.card,m.nickname,l.role,l.pid,a.uid IS NOT NULL FROM league_lineup l
                    JOIN league_members m USING(gid,uid) LEFT JOIN league_teams t USING(gid,uid)
                    LEFT JOIN cs_auto_accept a USING(gid,uid)
                    WHERE l.gid=? AND m.active<>0 ORDER BY m.uid
                """, (gid,))
            for uid, team, card, nick, role, pid, auto in rows:
                members[uid] = dict(uid=uid, team=team, card=card, nickname=nick, auto_accept=bool(auto))
                lineups[uid][role] = pid
            roles = player_training.ROLES
            required = set(roles)
            eligible = {uid: lineup for uid, lineup in lineups.items()
                        if lineup.keys() == required and all(pid in public_players for pid in lineup.values())
                        and (not youth or not academy.friendly_lineup_error(store,lineup))}
            if not eligible:
                return []
            progress = player_training.read(db, scope)
        results = []
        for uid, lineup in eligible.items():
            slots = player_training.lineup_slots(store, lineup, progress.get(uid, {}))
            ratings = []
            for role in roles:
                pid = lineup[role]
                if role in slots:
                    stars = slots[role]['rating']
                else:
                    stars = store.lineup_fit(pid).get(role)
                    if stars is None:
                        stars = (public_players[pid]['mod_rating'] or {}).get('stars')
                if stars is not None:
                    ratings.append(stars)
            results.append(dict(members[uid], stars=sum(ratings)/len(ratings) if ratings else None))
        return results

    def academy_availability(gid):
        with store.connect() as db:
            rows = db.execute("""SELECT l.uid,max(m.status <> 'invite') FROM cs_match_locks l
                JOIN cs_matches m ON m.id=l.mid WHERE l.gid IN (?,?) GROUP BY l.uid""",(gid,academy.PREFIX+gid))
            return {'busy': {uid:'playing' if playing else 'invited' for uid,playing in rows}}

    limits=defaultdict(deque)
    async def match_api(request):
        if matches is None:raise web.HTTPServiceUnavailable()
        gid=request.match_info['gid'];kind=request.match_info['kind']
        if not gid.isdigit():raise web.HTTPBadRequest()
        auth=request.headers.get('Authorization','');group_token=auth[7:] if auth.startswith('Bearer ') else ''
        manager=request.headers.get('X-Manager-Token','')
        if len(group_token)>100 or len(manager)>100:raise web.HTTPUnauthorized()
        # Group quota does not trust spoofable forwarded IP headers.
        bucket=limits[(gid,'write' if request.method=='POST' else 'read')];now=time.monotonic()
        while bucket and bucket[0]<now-60:bucket.popleft()
        if len(bucket)>=(180 if request.method=='POST' else 1200):raise web.HTTPTooManyRequests(text='请求过于频繁，请稍后重试。')
        bucket.append(now)
        if len(limits)>1000:
            for key in list(limits):
                if not limits[key] or limits[key][-1]<now-60:limits.pop(key,None)
        try:
            with store.connect() as db:matches.group_auth(db,gid,group_token)
            payload=await request.json() if request.method=='POST' else {}
            if not isinstance(payload,dict):raise ValueError('请求格式无效。')
            if kind=='pair' and request.method=='POST':result=await asyncio.to_thread(matches.pair,gid,group_token)
            elif kind=='poll' and request.method=='POST':
                code=payload.get('code','');secret=payload.get('secret','')
                if not isinstance(code,str) or not isinstance(secret,str) or len(code)>16 or len(secret)>100:raise ValueError('配对参数无效。')
                result=await asyncio.to_thread(matches.poll,gid,code,secret)
            elif kind=='logout' and request.method=='POST':result=await asyncio.to_thread(matches.logout,gid,manager)
            elif kind=='style' and request.method in ('GET','POST'):
                result=await asyncio.to_thread(team_style.settings,matches,gid,manager,payload if request.method=='POST' else None)
            elif kind=='action' and request.method=='POST':result=await asyncio.to_thread(matches.action,gid,None,payload.get('payload'),payload.get('nonce'),manager)
            elif kind=='opponents' and request.method=='GET':
                result=await asyncio.to_thread(opponents,gid,request.query.get('squad')=='academy')
            elif kind=='academy-availability' and request.method=='GET':
                result=await asyncio.to_thread(academy_availability,gid)
            elif kind=='view' and request.method=='GET':
                mid=request.query.get('id');replay=request.query.get('replay')
                if mid is not None and (not mid.isdigit() or len(mid)>12):raise ValueError('比赛编号无效。')
                result=await asyncio.to_thread(matches.view,gid,group_token,manager,int(mid) if mid else None,replay)
            else:raise web.HTTPNotFound()
            return web.json_response(result,dumps=lambda obj:json.dumps(obj,ensure_ascii=False,separators=(',',':')))
        except PermissionError as exc:return web.json_response({'error':str(exc)},status=401)
        except (ValueError,TypeError) as exc:return web.json_response({'error':str(exc)},status=400)
    # ---- public, read-only player database (no group link needed; data loaded per search / per player)
    anon=defaultdict(deque)
    def anon_quota(request):
        now=time.monotonic()
        for key,cap in ((request.remote or '?',240),('*',3000)):
            bucket=anon[key]
            while bucket and bucket[0]<now-60:bucket.popleft()
            if len(bucket)>=cap:raise web.HTTPTooManyRequests(text='请求过于频繁，请稍后重试。')
            bucket.append(now)
        if len(anon)>2000:
            for key in list(anon):
                if not anon[key] or anon[key][-1]<now-60:anon.pop(key,None)
    def as_json(obj):return web.json_response(obj,dumps=lambda o:json.dumps(o,ensure_ascii=False,separators=(',',':')))
    async def player_search(request):
        anon_quota(request)
        q=request.query.get('q','');page=request.query.get('page','1')
        if len(q)>40 or not page.isdigit() or len(page)>4:raise web.HTTPBadRequest(text='搜索参数无效。')
        return as_json(mod_players.search(q,int(page)))
    def cached_photo(entry):
        if not photo_state or not entry.get('photo'):return None
        path,_=player_photos.cache_paths(photo_state,entry)
        return path if path.is_file() else None
    async def player_detail(request):
        anon_quota(request)
        pid=request.query.get('id','')
        if not pid or len(pid)>80:raise web.HTTPBadRequest(text='选手编号无效。')
        entry=mod_players.get(pid)
        if not entry:raise web.HTTPNotFound(text='未找到该选手。')
        body=mod_players.public(entry)
        if entry['card'] in by_id:body['photo']=photo_url(entry['card'])
        elif cached_photo(entry):body['photo']='/cs-league/players/photo?'+urlencode({'id':pid})
        else:body['photo']=None
        body['meta']=mod_players.meta()
        return as_json(body)
    async def player_photo(request):
        anon_quota(request)
        entry=mod_players.get(request.query.get('id','')[:80])
        path=cached_photo(entry) if entry else None
        if not path:raise web.HTTPNotFound()
        response=web.FileResponse(path);response.content_type='image/png'
        return response
    async def health(request):return web.json_response({'ok':True,'version':'7.0.0','match_engine':emsim_adapter.VERSION,'quick_engine':emquick_adapter.VERSION,
        'legacy_engines':[],'match_modes':['3d'],'attribute_source':mod_ratings.SOURCE,
        'headless':True,'match_duels':True,'match_details':True,'club_simulation':True,'radar_version':radar.get('adjustment_model',{}).get('version')})
    def team_logo_row(h):
        with store.connect() as db:return team_profiles.logo(db,h)
    async def team_logo(request):
        # uploaded team logos, addressed by content hash (teams.py)
        row=await asyncio.to_thread(team_logo_row,request.match_info['name'].split('.')[0])
        if not row:raise web.HTTPNotFound()
        return web.Response(body=bytes(row[0]),content_type=row[1])
    with store.connect() as db:
        team_profiles.ensure(db)
        db.executescript(discussion.SCHEMA)
    app.router.add_get('/cs-league/teamlogo/{name}',team_logo)
    from . import gacha_web  # web draw page (draws moved out of the QQ group)
    gacha_web.register(app,store,matches,root)
    from . import league_read_bridge
    league_read_bridge.register(app)
    app.router.add_route('*','/cs-league/match/{gid}/{kind}',match_api)
    app.router.add_get('/cs-league/health',health)
    app.router.add_get('/cs-league/players/search',player_search)
    app.router.add_get('/cs-league/players/detail',player_detail)
    app.router.add_get('/cs-league/players/photo',player_photo)
    app.router.add_get('/cs-league/api/{gid}',data)
    app.router.add_get('/cs-league/photo/{pid}',photo)
    app.router.add_get('/cs-league/cards',cards)
    app.router.add_get('/cs-league/card/{pid}',card)
    app.router.add_get('/cs-league/training/{gid}/{uid}/{pid}',training_attributes)
    app.router.add_get('/cs-league/bio/{pid}',bio_api)
    app.router.add_get('/cs-league/price/{gid}/{pid}',price_api)
    app.router.add_route('*','/cs-league/suggest/{gid}',suggest)
    app.router.add_route('*','/cs-league/market/{gid}',market)
    app.router.add_route('*','/cs-league/alt/{gid}',alt_api)
    app.router.add_get('/cs-league/me/{gid}',me)
    app.router.add_post('/cs-league/activity/{gid}',activity)
    app.router.add_get('/cs-league/academy-cup/{gid}',academy_cup_api)
    app.router.add_post('/cs-league/daily-entry/{gid}',daily_entry)
    app.router.add_get('/cs-league/betting/{gid}',bet_api)
    app.router.add_post('/cs-league/betting/{gid}',bet_api)
    app.router.add_get('/cs-league/discussion/{gid}',discussion_api)
    app.router.add_post('/cs-league/discussion/{gid}',discussion_api)
    app.router.add_get('/cs-league/ledger/{gid}',private_page)
    app.router.add_get('/cs-league/profile/{gid}',profile)
    app.router.add_get('/cs-league/messages/{gid}',messages)
    app.router.add_post('/cs-league/messages/{gid}',messages)
    app.router.add_get('/cs-league/static/{name}',asset)
    app.router.add_get('/cs-league/map3d/{path:.+}',map3d)
    app.router.add_get('/cs-league/g/{gid}',index)
    app.router.add_get('/cs-league/',index)
    runner=web.AppRunner(app,access_log=None)
    await runner.setup()
    try:await web.TCPSite(runner,host,port).start()
    except Exception:
        await runner.cleanup()
        raise
    return runner
