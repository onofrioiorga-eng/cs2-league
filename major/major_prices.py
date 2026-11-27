"""Public Singapore Major moneylines. Collector runs outside the game process."""
import argparse
import json
import logging
import math
import os
import re
import tempfile
import time
import unicodedata
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import Request, urlopen


SEARCH = 'https://gamma-api.polymarket.com/public-search'
MIDPOINTS = 'https://clob.polymarket.com/midpoints'
HISTORY = 'https://clob.polymarket.com/batch-prices-history'
DAY = 24 * 3600
QUOTE_INTERVAL = 60
ALIASES = {'nip':'ninjasinpyjamas', '9z':'9zglobant', 'imperial':'imperialesports',
           'lynnvision':'lynnvisiongaming', 'dendelecs':'dendele', 'faze':'fazeclan',
           'teamliquid':'liquid', 'navi':'natusvincere', 'mibr':'madeinbrazil', 'g2':'g2esports',
           'falcons':'teamfalcons','vitality':'teamvitality','spirit':'teamspirit','mongolz':'themongolz'}


def team_key(name):
    key=re.sub('[^a-z0-9]','',unicodedata.normalize('NFKD', name).lower())
    return ALIASES.get(key,key)


def request_json(url, body=None):
    headers={'Accept':'application/json', 'User-Agent':'CS-League-Major/1.0'}
    if body is not None: headers['Content-Type']='application/json'
    req=Request(url,data=json.dumps(body).encode() if body is not None else None,headers=headers)
    with urlopen(req,timeout=9) as response: return json.load(response)


def discover():
    markets={}
    for page in range(1,21):
        data=request_json(SEARCH+'?'+urlencode(dict(q='PGL Major Singapore',events_status='active',limit_per_type=60,page=page)))
        for event in data['events']:
            title=event.get('title','').lower()
            if not (title.startswith('counter-strike:') and 'pgl major singapore' in title and ' vs ' in title): continue
            for m in event.get('markets',[]):
                if m.get('sportsMarketType')!='moneyline' or not m.get('acceptingOrders') or m.get('closed'): continue
                try:
                    teams=json.loads(m['outcomes']); tokens=json.loads(m['clobTokenIds'])
                    start=datetime.fromisoformat(m['gameStartTime'].replace('Z','+00:00'))
                    if start.tzinfo is None or not '2026-11-24'<=start.date().isoformat()<='2026-12-16': continue
                    if len(teams)!=2 or len(tokens)!=2 or not all(isinstance(v,str) and v for v in teams+tokens): continue
                    if team_key(teams[0])==team_key(teams[1]) or tokens[0]==tokens[1]: continue
                    fmt=re.search(r'\((bo[135])\)',title)
                    stage=re.search(r'\bstage ([123])\b',title)
                    markets[m['id']]=dict(teams=teams,tokens=tokens,start=int(start.timestamp()),fmt=fmt[1].upper() if fmt else None,
                        stage=int(stage[1]) if stage else (4 if 'playoff' in title else None))
                except (KeyError,ValueError,TypeError): continue
        if not data.get('pagination',{}).get('hasMore'): break
    return list(markets.values())


def collect(markets, history=None):
    tokens=list(dict.fromkeys(t for m in markets for t in m['tokens']))
    mids={}
    for n in range(0,len(tokens),100):
        mids.update(request_json(MIDPOINTS,[{'token_id':t} for t in tokens[n:n+100]]))
    quotes=[]
    for m in markets:
        try: prices=[float(mids[t]) for t in m['tokens']]
        except (TypeError,KeyError,ValueError): continue
        if not all(math.isfinite(p) and 0<p<1 for p in prices): continue
        quotes.append(dict(teams=m['teams'],start=m['start'],fmt=m['fmt'],stage=m['stage'],prices=prices,
                           tokens=m['tokens'],history=[(history or {}).get(t, []) for t in m['tokens']]))
    return dict(seen=int(time.time()),markets=quotes)


def history_points(rows, now):
    samples={}
    for row in rows:
        if not isinstance(row,dict): continue
        stamp,price=row.get('t'),row.get('p')
        if type(stamp) is int and now-DAY<=stamp<=now and type(price) in (int,float) and 0<=price<=1:
            samples[stamp]=price
    return sorted(samples.items())


class QuoteFeed:
    def __init__(self,path):
        self.path=path
        self.markets=[]
        self.discovery_due=self.history_due=0
        self.history={token:series for market in load(path).get('markets',[])
                      for token,series in zip(market.get('tokens',[]),market.get('history',[]))}

    def update(self):
        tick=time.monotonic()
        if tick>=self.discovery_due:
            try: self.markets=discover()
            except Exception:
                if not self.markets: raise
                logging.exception('Market discovery failed; refreshing previously matched quotes')
            self.discovery_due=tick+60
        if tick>=self.history_due:
            tokens=list(dict.fromkeys(t for m in self.markets for t in m['tokens']))
            now=int(time.time())
            self.history={t:[p for p in self.history.get(t,[]) if p[0]>=now-DAY] for t in tokens}
            self.history_due=tick+300
            for offset in range(0,len(tokens),20):
                batch=tokens[offset:offset+20]
                try:
                    rows=request_json(HISTORY,dict(markets=batch,interval='1d',fidelity=5))['history']
                    for token in batch:
                        points=history_points(rows.get(token) or [],int(time.time()))
                        if points: self.history[token]=points
                except Exception:
                    self.history_due=tick+60
                    logging.exception('Polymarket history unavailable; retaining cached samples')
        refresh(self.path,collect(self.markets,self.history))


def refresh(path, snapshot):
    with tempfile.NamedTemporaryFile(mode='w',dir=path.parent,encoding='utf-8',delete=False) as out:
        tmp=Path(out.name)
        try:
            json.dump(snapshot,out,separators=(',',':'));out.close()
            os.chmod(tmp,0o644);os.replace(tmp,path)
        finally: tmp.unlink(missing_ok=True)


def run(path,once=False):
    path.parent.mkdir(parents=True,exist_ok=True)
    feed=QuoteFeed(path)
    while True:
        if datetime.now(timezone.utc).date().isoformat()>'2026-12-17': return
        started=time.monotonic()
        try:
            feed.update()
        except Exception:
            logging.exception('Polymarket public quote refresh failed')
            if once: raise
        if once: return
        time.sleep(max(1,QUOTE_INTERVAL-(time.monotonic()-started)))


def load(path):
    try:
        with path.open(encoding='utf-8') as stream: return json.load(stream)
    except (OSError,ValueError): return {}


def attach(fixtures, snapshot, now):
    seen=snapshot.get('seen',0)
    if not seen or not 0<=now-seen<3600: return
    candidates={}
    for f in fixtures:
        if len(f['teams'])!=2 or f['state'] in ('finished','refund'): continue
        keys=tuple(team_key(t['name']) for t in f['teams']); pair=frozenset(keys)
        for i,m in enumerate(snapshot['markets']):
            sides=[team_key(t) for t in m['teams']]
            if frozenset(sides)!=pair or abs(f['start']-m['start'])>3600: continue
            if m['stage'] and m['stage']!=f['stage'] or m['fmt'] and m['fmt']!=f['format']: continue
            candidates.setdefault(f['id'],[]).append((i,[sides.index(k) for k in keys]))
    uses={}
    for hits in candidates.values():
        for i,_ in hits: uses[i]=uses.get(i,0)+1
    for f in fixtures:
        hits=candidates.get(f['id'],[])
        if len(hits)==1 and uses[hits[0][0]]==1:
            i,order=hits[0]
            market=snapshot['markets'][i]
            history=market.get('history') or [[],[]]
            f['polymarket']=dict(prices=[market['prices'][s] for s in order],
                                 history=[history[s] for s in order],seen=seen,stale=now-seen>=3*QUOTE_INTERVAL)


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('path',type=Path);parser.add_argument('--once',action='store_true')
    args=parser.parse_args();run(args.path,args.once)
