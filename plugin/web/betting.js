// Board helpers and the manager session are shared with app.js.
(()=>{
 const nav=document.querySelector('[data-tab="betting"]'),dialog=$('betTicket');
 const when=t=>new Date(t*1000).toLocaleString('zh-CN',{timeZone:'Asia/Shanghai',month:'numeric',day:'numeric',hour:'2-digit',minute:'2-digit',hour12:false});
 const signed=n=>(n<0?'−':n>0?'+':'')+cash(Math.abs(n)),odds=n=>n==null?'待形成':n.toFixed(2)+' 倍';
 const marketName=m=>m.code==='CHAMP'?'冠军盘':'场次 '+m.no+' · '+m.label;
 const session=()=>CSLogin.token()||'';
 let state=null,draft=null,revision=0,timer=null,posting=false;
 const localTime=(stamp,options)=>new Intl.DateTimeFormat('zh-CN',{timeZone:'Asia/Shanghai',...options}).format(stamp*1000);
 const shanghaiDay=new Intl.DateTimeFormat('en-GB',{timeZone:'Asia/Shanghai',day:'2-digit'});
 function metric(label,value,cls=''){
  const node=el('div','bet-metric'),number=el('strong',cls,value);
  node.append(el('small','',label),number);return node;
 }
 const tone=n=>n>0?'bet-profit':n<0?'bet-loss':'';

 async function call(body,owner){
  const headers={Authorization:'Bearer '+token};
  if(owner)headers['X-Manager-Token']=owner;
  if(body)headers['Content-Type']='application/json';
  const res=await fetch('/cs-league/betting/'+gid,{method:body?'POST':'GET',headers,body:body?JSON.stringify(body):undefined,cache:'no-store'});
  if(!res.ok){
   const error=new Error((await res.text())||'竞猜服务暂时不可用。');
   error.status=res.status;throw error;
  }
  return res.json();
 }
 function ticketRow(b){
  const label=b.market==='CHAMP'?'冠军盘':'场次 '+(Number(b.market.slice(1))+1);
  const item=el('div','bet-ticket-row'),top=el('div','bet-row-head');
  const status={open:'待结算',won:'已押中',lost:'未押中',refund:'已退款'}[b.status]||b.status;
  top.append(el('strong','',b.pick),el('span','bet-status '+b.status,status));
  item.append(top,el('small','bet-ticket-info','#'+b.id+' · '+b.event+' · '+label),
   el('div','bet-ticket-money','已押 '+cash(b.stake)+(b.payout==null?'':' · 到账 '+cash(b.payout))));
  return item;
 }
 function openTicket(event,market,pick){
  if(!state?.mine||!session()){CSLogin.open('登录后可用本群游戏资金参与竞猜。');return;}
  draft={tid:event.id,market:market.code,pick:pick.id,owner:session(),uid:state.mine.uid};
  $('betEventName').textContent=event.name+' #'+event.id+' · '+marketName(market);
  $('betPickName').textContent=pick.name;
  $('betStake').value='';$('betError').textContent='';updateQuote();dialog.showModal();$('betStake').focus();
 }
 function updateQuote(){
  if(!dialog.open&&!draft)return;
  const m=state?.events.find(e=>e.id===draft?.tid)?.markets.find(x=>x.code===draft.market);
  const pick=m?.options.find(x=>x.id===draft.pick);
  $('betSubmit').disabled=posting||!pick;
  $('betQuote').textContent=pick?'奖池 '+cash(m.pool)+' · 即时赔率 '+odds(pick.odds)+'，以封盘时为准。':'该场竞猜已截止。';
  $('betFunds').textContent=state?.mine?'可用 '+cash(state.mine.available)+' · 单注 '+cash(state.minimum)+'–'+cash(state.maximum):'请重新登录经理账号。';
 }
 function marketCard(event,m){
  const champ=m.code==='CHAMP',card=el('article','bet-card'+(champ?' champ':'')),head=el('header'),picks=el('div','bet-picks');
  head.append(el('h4','',champ?'冠军归属':m.label+' · 第 '+m.no+' 场'),el('small','bet-pool','奖池 '+cash(m.pool)));
  if(m.code==='CHAMP'){
   const select=el('select');select.setAttribute('aria-label','选择冠军队伍');select.add(new Option('选择冠军队伍',''));
   for(const p of m.options)select.add(new Option(p.name+' · 已押 '+cash(p.pool)+' · 赔率 '+odds(p.odds),String(p.id)));
   select.onchange=()=>{const pick=m.options.find(o=>String(o.id)===select.value);select.value='';if(pick)openTicket(event,m,pick);};picks.append(select);
  }else for(const p of m.options){
   const b=button('',()=>openTicket(event,m,p),'bet-side');
   const price=el('div','bet-odds');
   price.append(el('span','bet-price'+(p.odds==null?' pending':''),p.odds==null?'待形成':p.odds.toFixed(2)+'×'),el('small','','赔率'));
   b.append(el('strong','bet-team',p.name),price,el('small','','已押 '+cash(p.pool)));
   b.setAttribute('aria-label','选择 '+p.name+'，即时赔率'+odds(p.odds)+'，已押 '+cash(p.pool));picks.append(b);
  }
  card.append(head,picks);
  if(!champ&&m.pool>0&&m.options.length===2){
   const left=Math.round(m.options[0].pool/m.pool*100);
   const distribution=el('div','bet-distribution'),bar=el('progress');
   bar.max=100;bar.value=left;bar.setAttribute('aria-label',m.options[0].name+' 的奖池占比');
   distribution.append(el('small','','奖池占比'),el('span','',left+'%'),bar,el('span','',(100-left)+'%'));
   distribution.title='双方已押金额占奖池的比例';card.append(distribution);
  }
  return card;
 }
 function render(){
  const book=$('betMarkets'),mine=$('betMine'),ranking=$('betRanking');book.replaceChildren();mine.replaceChildren();ranking.replaceChildren();
  const markets=state.events.flatMap(e=>e.markets);
  $('betSummary')?.replaceChildren(metric('开放盘口',String(markets.length)),metric('开放奖池',cash(markets.reduce((sum,m)=>sum+m.pool,0))));
  for(const e of state.events){
   const section=el('section','bet-event'),grid=el('div','bet-grid'),head=el('header','bet-event-head'),title=el('div','bet-event-title');
   title.append(el('h3','',e.name),el('small','','#'+e.id));
   head.append(title,el('span','bet-status '+(e.markets.length?'open':'closed'),e.markets.length?'可竞猜':'已封盘'));
   section.append(head);
   if(e.due)section.append(el('p','bet-time','预计 '+when(e.due)+' 公布赛果 · 北京时间'));
   for(const m of e.markets)grid.append(marketCard(e,m));
   if(!e.markets.length)grid.append(el('p','detail-note','本轮已封盘，等待赛果公布。'));
   section.append(grid);book.append(section);
  }
  if(!state.events.length||state.upcoming.length){
   const schedule=el('section','bet-schedule'),header=el('header','bet-event-head');
   header.append(el('h3','',state.upcoming.length?'即将开赛':'暂无开放盘口'),button('查看群赛程',()=>document.querySelector('[data-tab="tourneys"]').click(),'outline'));
   schedule.append(header);
   if(!state.events.length)schedule.append(el('p','bet-time','对阵确定后开放竞猜。'));
   for(const e of state.upcoming){
    const row=el('div','bet-fixture'),date=el('div','bet-date'),info=el('div','bet-fixture-name');
    date.append(el('strong','',shanghaiDay.format(e.start*1000)),el('small','',localTime(e.start,{month:'short'})));
    info.append(el('strong','',e.name),el('small','','赛事 #'+e.id));
    const start=el('time','',localTime(e.start,{hour:'2-digit',minute:'2-digit',hourCycle:'h23'}));start.dateTime=new Date(e.start*1000).toISOString();
    row.append(date,info,start);schedule.append(row);
   }
   if(state.upcoming.length)schedule.append(el('small','bet-timezone','开赛时间均为北京时间'));
   book.append(schedule);
  }
  if(!state.mine)mine.append(button('登录查看我的竞猜',()=>CSLogin.open('登录后查看注单和可用资金。')));
  else{
   const m=state.mine;
   const balance=el('div','bet-wallet'),metrics=el('div','bet-account');
   balance.append(el('small','','可用游戏币'),el('strong','',cash(m.available)));
   metrics.append(metric('累计盈亏',signed(m.net),tone(m.net)),metric('已结算',m.count+' 注'));
   mine.append(balance,metrics);
   for(const [open,label] of [[true,'待结算'],[false,'近期已结算']]){
    const rows=m.tickets.filter(b=>(b.status==='open')===open);
    if(rows.length){mine.append(el('h4','',label));for(const b of rows)mine.append(ticketRow(b));}
   }
   if(!m.tickets.length)mine.append(el('p','detail-note','还没有竞猜记录。'));
  }
  if(!state.ranking.length)ranking.append(el('p','detail-note','本群尚无已结算的竞猜。'));
  state.ranking.forEach((p,i)=>{
   const row=el('div','bet-rank'),name=el('div','bet-rank-name');
   name.append(el('strong','',p.name),el('small','',p.count+' 注已结算'));
   row.append(el('span','bet-place',String(i+1)),name,el('b',tone(p.net),signed(p.net)));ranking.append(row);
  });
  $('betRuleText').textContent='单注 '+cash(state.minimum)+'–'+cash(state.maximum)+'。押中者按比例分享对方奖池，扣除输方奖池的 '+(state.rake*100)+'%。无人押中或全部押中时退回本金。冠军盘在第一轮公布时截止，预选赛只开放场次竞猜。';
  if(draft&&dialog.open)updateQuote();
 }
 function clearPrivate(){
  state=null;draft=null;if(dialog.open)dialog.close();$('betMine').replaceChildren();$('betMarkets').replaceChildren();$('betRanking').replaceChildren();$('betSummary')?.replaceChildren();
 }
 async function load(){
  clearTimeout(timer);
  if(tab!=='betting'||document.hidden)return;
  if(!gid||!token){$('betStatus').textContent='请从本群的 #联赛网页 链接进入。';return;}
  const id=++revision,owner=session();if(!state)$('betStatus').textContent='正在读取竞猜…';
  try{
   const snapshot=await call(null,owner);if(id!==revision||session()!==owner||tab!=='betting')return;
   if(JSON.stringify(state)!==JSON.stringify(snapshot)){state=snapshot;render();}else if(draft&&dialog.open)updateQuote();
   $('betStatus').textContent='';
  }catch(e){
   if(id!==revision||session()!==owner)return;
   if(e.status===401){clearPrivate();CSLogin.expired();}else if(e.status===403)clearPrivate();
   $('betStatus').textContent=e.message;
  }finally{if(id===revision&&tab==='betting'&&!document.hidden)timer=setTimeout(load,state?.events.length?15000:60000);}
 }
 function coins(raw){
  const hit=/^(\d+)(?:\.(\d{1,4}))?$/.exec(raw.trim());
  if(!hit)return 0;
  return Number(hit[1])*10000+Number((hit[2]||'').padEnd(4,'0'));
 }
 $('betForm').onsubmit=async e=>{
  e.preventDefault();if(!draft||posting||draft.owner!==session()||!state?.mine)return;
  const d=draft,stake=coins($('betStake').value),error=$('betError');
  if(!Number.isSafeInteger(stake)||stake<state.minimum||stake>state.maximum){error.textContent='请输入 '+cash(state.minimum)+' 到 '+cash(state.maximum)+' 之间的金额。';return;}
  const operation={tid:d.tid,market:d.market,pick:d.pick,stake},signature=JSON.stringify(operation);
  const key='cs-bet-pending:'+gid+':'+d.uid;
  let pending;try{pending=JSON.parse(sessionStorage.getItem(key));}catch{}
  if(pending?.signature!==signature)pending={signature,id:crypto.randomUUID()};
  sessionStorage.setItem(key,JSON.stringify(pending));
  posting=true;updateQuote();$('betClose').disabled=true;error.textContent='正在提交…';
  try{
   const result=await call({...operation,request_id:pending.id},d.owner);
   sessionStorage.removeItem(key);
   if(draft===d&&session()===d.owner){dialog.close();toast('下注成功，注单 #'+result.id);await load();}
  }catch(ex){
   if(draft!==d||session()!==d.owner)return;
   if(ex.status&&ex.status<500)sessionStorage.removeItem(key);
   if(ex.status===401){clearPrivate();CSLogin.expired();}
   else{error.textContent=ex.status?ex.message:'未收到确认。可用相同金额重试，系统会核对原注单。';await load();}
  }finally{posting=false;$('betClose').disabled=false;if(dialog.open)updateQuote();}
 };
 dialog.oncancel=e=>{if(posting)e.preventDefault();};
 dialog.onclose=()=>{draft=null;};
 $('betClose').onclick=()=>dialog.close();$('betReload').onclick=load;
 for(const b of document.querySelectorAll('[data-bet-jump]'))b.onclick=()=>{
  const section=$(b.dataset.betJump);section.focus({preventScroll:true});section.scrollIntoView({block:'start'});
 };
 nav.addEventListener('click',load);$('tourneyBetLink').onclick=()=>nav.click();
 window.addEventListener('cs-login',()=>{++revision;clearPrivate();if(tab==='betting')load();});
 document.addEventListener('visibilitychange',()=>{if(document.hidden)clearTimeout(timer);else if(tab==='betting')load();});
 if(new URLSearchParams(location.search).get('tab')==='betting')nav.click();
})();
