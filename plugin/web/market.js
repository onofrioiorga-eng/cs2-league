import { $, ask, btn, cash, el, fmt, gid, groupToken, mcall, moneyOk, refreshState, toast } from './draw.js';
// Transfer market in the recruitment centre; use draw.js's group session, wallet refresh and UI controls.
const CODEX_TIERS=['L','S','A','B','C'], roles=['IGL','AWPer','Entry','Lurker','Support'];
const mkt={uid:null,counters:new Map(),swaps:[],swapCoaches:{},coachCards:[],listingDraft:null};
const codex={cards:null,posZh:{}};
let data=null,catalogVersion='',catalogRequest=null,catalogRevision=null,pending=null,writing=false,owner;
let marketSection='listings';
const defaults=()=>({q:'',tier:'',pos:'',sort:'',canSell:false,mine:false});
const filters={listings:defaults(),wants:defaults()};
let mf=filters.listings;
const mgrToken=()=>CSLogin.token();
const active=()=>!$('drawSurface').hidden && !$('marketView').hidden;
const name=uid=>{const m=data?.members.find(x=>x.uid===uid);return m?.team?.name||m?.card||m?.nickname||'QQ '+uid;};
const button=(label,fn,cls='outline')=>btn(label,cls,fn,false);
function img(src,cls,alt){const n=el('img',cls);n.alt=alt;n.loading='lazy';n.src=src||'/cs-league/static/silhouette.svg';return n;}
function cardHref(pid){return '/cs-league/g/'+gid+'?card='+encodeURIComponent(pid)+'#'+encodeURIComponent(groupToken);}
async function copy(text){try{await navigator.clipboard.writeText(text);toast('已复制群指令');}catch{toast(text);}}
function setMine(value){
 mf.mine=value;
 $('mineOrders').setAttribute('aria-pressed',String(value));
}
$('mineOrders').onclick=()=>{setMine(!mf.mine);renderMarket(true);};

function syncMarketSection(){
 const params=new URLSearchParams(location.search);
 const section=params.get('view')==='wants'&&!params.has('listing')&&!params.has('swap')?'wants':'listings';
 const changed=marketSection!==section;
 marketSection=section;mf=filters[section];
 for(const link of $('marketNav').querySelectorAll('a')){
  if(link.dataset.section===section)link.setAttribute('aria-current','page');else link.removeAttribute('aria-current');
 }
 for(const panel of $('marketView').querySelectorAll('[data-market-section]'))panel.hidden=panel.dataset.marketSection!==section;
 $('mineOrders').textContent=section==='wants'?'我的求购':'我的挂牌和出价';
 setMine(mf.mine);
 if(changed){mktBarBuilt=false;if(data)renderMarket();renderAlt();}
}
$('marketNav')?.addEventListener('click',event=>{
 const link=event.target.closest('a[data-section]');
 if(!link||event.button!==0||event.ctrlKey||event.metaKey||event.shiftKey||event.altKey)return;
 event.preventDefault();
 if(link.dataset.section===marketSection)return;
 history.pushState(null,'',link.href);
 syncMarketSection();
});

async function loadMarketCatalog(revision){
 if(catalogRequest||catalogRevision===revision)return;
 const controller=new AbortController();
 catalogRequest=controller;
 const timer=setTimeout(()=>controller.abort(),12000);
 try{
  const response=await fetch('/cs-league/cards',{signal:controller.signal});
  if(!response.ok)throw Error('卡牌资料加载失败');
  const j=await response.json();
  if(revision!==data?.catalog_revision)return;
  codex.cards=j.cards;codex.coaches=j.coaches||[];codex.posZh=j.position_zh||{};
  codex.cardFits=new Map(j.cards.map(c=>[c.id,c.fit]));
  codex.coachScores=new Map((j.coaches||[]).map(c=>[c.cid,c.score]));
  catalogRevision=revision;
  if(active())renderMarket();
 }catch(error){
  if(error.name!=='AbortError')console.warn('转会图鉴加载失败',error);
 }finally{clearTimeout(timer);catalogRequest=null;}
}

export function resetAccount(){
 pending?.abort();pending=null;owner=mgrToken();
 Object.assign(mkt,{uid:null,counters:new Map(),swaps:[],swapCoaches:{},coachCards:[],listingDraft:null,swapListing:null});
 if($('batchBox').open)$('batchBox').close();
 $('sellerTools').hidden=true;mkt.mineOpened=false;setMine(false);$('marketTools').open=false;alt.me=null;alt.state=null;
 $('mineOrders').hidden=true;$('marketContent').hidden=true;$('altPanel').hidden=true;
 $('swapMarket').replaceChildren();delete $('swapMarket').dataset.owner;
 $('marketSell').replaceChildren();
 filters.listings.mine=filters.wants.mine=false;filters.wants.canSell=false;mktBarBuilt=false;
 if($('wantForm')){$('wantForm').reset();$('wantTools').open=false;}
}

export async function loadMarket(){
 if(!active()||!gid||!groupToken||!$('marketNav'))return;
 const session=mgrToken();
 if(owner!==session)resetAccount();
 pending?.abort();
 const controller=new AbortController(),{signal}=controller,headers={Authorization:'Bearer '+groupToken};
 pending=controller;
 const timer=setTimeout(()=>controller.abort(),12000);
 if(data&&catalogVersion)headers['X-Player-Catalog']=catalogVersion;
 const current=()=>pending===controller&&session===mgrToken()&&active();
 if($('marketContent').hidden)$('marketStatus').textContent='正在读取本群市场…';
 const accountRead=session?mcall('/cs-league/market/'+gid,undefined,signal).then(account=>({account}),error=>({error})):null;
 try{
  const response=await fetch('/cs-league/api/'+gid+'?view=market',{headers,cache:'no-store',signal});
  if(!response.ok)throw Error(response.status===401?'群链接已失效，请从群内重新打开。':'市场读取失败，请重试。');
  const next=await response.json();
  if(!current())return;
  const version=response.headers.get('X-Player-Catalog')||'';
  if(!next.players){
   if(!data?.players||version!==catalogVersion){catalogVersion='';throw Error('卡牌资料已更新，请重试。');}
   next.players=data.players;next.training_plans=data.training_plans;
  }
  data=next;catalogVersion=version;
  $('marketStatus').replaceChildren();$('marketContent').hidden=false;
  renderMarket();
  loadMarketCatalog(next.catalog_revision);
  const {account,error}=accountRead?await accountRead:{};
  if(!current())return;
  if(error)throw error;
  mkt.uid=account?.uid||null;
  mkt.counters=new Map((account?.counters||[]).map(c=>[c.offer_id,c]));mkt.swaps=account?.swaps||[];mkt.swapCoaches=account?.swap_coaches||{};mkt.coachCards=account?.coach_cards||[];
  if(mkt.uid&&new URLSearchParams(location.search).has('mine')&&!mkt.mineOpened){setMine(true);mkt.mineOpened=true;}
  $('sellerTools').hidden=!mkt.uid;
  $('mineOrders').hidden=!mkt.uid;
  $('marketTools').open=mkt.uid ? $('marketTools').open : true;
  if(accountRead)renderMarket();
  const params=new URLSearchParams(location.search);
  const swap=params.get('swap');
  if(swap&&mkt.uid&&!mkt.focusedSwap){
   $('marketTools').open=true;
   ($('swap-'+swap)||$('swapInbox'))?.scrollIntoView({block:'center'});mkt.focusedSwap=true;
  }
  const target=params.get('listing');
  if(target&&!mkt.focusedListing){
   const card=$('listing-'+target);
   if(card)card.scrollIntoView({block:'center'});
    else if(!data.listings.some(l=>String(l.id)===target))toast('这条挂牌已结束。');
    mkt.focusedListing=true;
  }
 }catch(e){
  if(!current())return;
  if(e.login){CSLogin.expired();return;}
  const message=e.name==='AbortError'?'转会市场读取超时。':e.message;
  $('marketStatus').replaceChildren(document.createTextNode(message+' '),button('重试',loadMarket,'secondary small'));
 }finally{clearTimeout(timer);controller.abort();if(pending===controller)pending=null;}
}

async function mktAct(body,question){
 if(writing)return;
 const session=mgrToken();
 if(!session||session!==owner)return;
 writing=true;
 try{
  if(question&&!await ask(question))return;
  if(session!==mgrToken())return;
  const r=await mcall('/cs-league/market/'+gid,body);
  if(session!==mgrToken())return;
  if(body.action==='list')mkt.listingDraft=null;
  if(body.action==='want'){$('wantForm').reset();$('wantTools').open=false;}
  document.activeElement?.blur();toast(r.msg||'已完成');
  await Promise.all([loadMarket(),refreshState()]);
 }catch(e){if(session===mgrToken()){if(e.login)CSLogin.expired();else toast(e.message);}}
 finally{writing=false;}
}

function spareCopies(m,it){return it?it.qty-(it.reserved||0)-(Object.values(m.lineup||{}).includes(it.pid)?1:0):0;}
function spareOf(m,pid){
 if(mktCoach(pid))return mkt.coachCards.find(c=>c.pid===pid)?.spare||0;
 const copies=m?.copies?.[pid];
 return copies?copies.filter(c=>!c.fielded&&!c.bench).length:spareCopies(m,m?.inventory?.find(x=>x.pid===pid));
}
const wantsOf=()=>data.wants||[];
function swapCard(pid){
 const tier=mktTier(pid);
 return `【${tier==='L'?'传说':tier||'等级未知'}】${mktCoach(pid)?'教练 ':''}${mktCard(pid).name}`;
}
function swapMinimum(give,want){
 const bands=data.economy?.price_band,a=mktTier(give),b=mktTier(want);
 if(!bands?.[a]||!bands[b]||give===want||CODEX_TIERS.indexOf(a)<CODEX_TIERS.indexOf(b))return null;
 return bands[b][0]-bands[a][0];
}
function swapAmount(text){
 const match=/^(\d+)(?:\.(\d{1,4}))?(万|w)?$/i.exec(text.trim());
 if(!match)return null;
 const [,whole,fraction='',unit]=match;
 const coins=unit?Number(whole)*10000+Number(fraction.padEnd(4,'0')):Number(whole+'.'+fraction);
 return Number.isSafeInteger(coins)&&coins<=1e12?coins:null;
}
function renderSwaps(me){
 const host=$('swapMarket');
 if(!host)return;
 if(!me){host.replaceChildren();delete host.dataset.owner;return;}
 const owner=host.dataset.owner===me;
 const panel=owner?host.firstElementChild:el('section','panel mkt-sell');
 if(!owner){
  host.dataset.owner=me;host.replaceChildren(panel);
  panel.append(el('h3','panel-title','换卡报价'),el('p','panel-sub','可交换选手或闲置教练。同档可直接换，低档换高档须补两档市场底价之差。报价 7 天有效。换走首发后，同名闲置副本会接替，没有可用副本则腾出位置。'));
  const form=el('div','offer-input');
  form.style.flexWrap='wrap';
  for(const [id,label] of [['swapPeer','对方经理'],['swapGive','我付出的卡'],['swapGiveCopy','我方版本'],['swapCash','我的补款'],['swapWant','我换回的卡'],['swapWantCopy','对方版本']]){
   const field=el('label','',label),control=el(id==='swapCash'?'input':'select');
   field.style.display='grid';control.id=id;
   if(id==='swapCash'){control.value='0';control.placeholder='例如 50万';control.maxLength=24;}
   field.append(control);form.append(field);
  }
  const send=button('发送换卡报价',()=>{
   const recipient=$('swapPeer').value,offered=$('swapGive').value,wanted=$('swapWant').value;
   const amount=swapAmount($('swapCash').value),minimum=swapMinimum(offered,wanted);
   if(!recipient||minimum===null||amount===null||amount<minimum)return;
   const a=$('swapGiveCopy').selectedOptions[0],b=$('swapWantCopy').selectedOptions[0];
   mktAct({action:'swap',recipient,offered,wanted,cash:amount,offered_copy:Number(a?.value)||undefined,wanted_copy:Number(b?.value)||undefined,listing_id:mkt.swapListing?.id},
     `向 ${name(recipient)} 提议：你付出 ${swapCard(offered)}（${a?.text}）和 ${fmt(amount)} 游戏币，换回 ${swapCard(wanted)}（${b?.text}）？成交时相关挂牌会自动撤下。`);
  },'primary');
  send.id='swapSend';form.append(send);
  const reset=button('退出本次挂牌换卡',()=>{mkt.swapListing=null;renderSwaps(me);},'outline');
  reset.id='swapUnpin';form.append(reset);
  const hint=el('p','detail-note');hint.id='swapHint';hint.setAttribute('aria-live','polite');
  panel.append(form,hint);
  for(const id of ['swapPeer','swapGive'])$(id).onchange=()=>{
   $('swapWant').selectedIndex=-1;delete $('swapWant').dataset.options;renderSwaps(me);
  };
  $('swapWant').onchange=()=>renderSwaps(me);
  const inbox=el('div','offers');inbox.id='swapInbox';panel.append(inbox);
 }
 const options=(id,rows)=>{
  const sel=$(id),old=sel.value;
  const signature=JSON.stringify(rows);
  if(sel.dataset.options===signature)return;
  sel.dataset.options=signature;sel.replaceChildren();
  for(const [value,label] of rows){const opt=el('option','',label);opt.value=value;sel.append(opt);}
  if(rows.some(([v])=>v===old))sel.value=old;
 };
 const pin=mkt.swapListing;
 const pinGive=pin?.seller===me, pinWant=!!pin&&!pinGive;
 const listed=pin&&data.listings.some(l=>l.id===pin.id&&l.copy_id===pin.copy_id&&l.seller===pin.seller);
 const possible=m=>[...(m?.inventory||[]).filter(i=>m.copies?.[i.pid]?m.copies[i.pid].some(c=>!c.bench):i.qty>(i.reserved||0)),...(mkt.swapCoaches[m?.uid]||[])];
 const choices=m=>possible(m).map(i=>[i.pid,swapCard(i.pid)+(Object.values(m.lineup||{}).includes(i.pid)?' · 含首发版本':'')]).sort((a,b)=>a[1].localeCompare(b[1]));
 const peers=data.members.filter(m=>m.uid!==me&&m.active!==0&&(pinWant?m.uid===pin.seller:
  possible(m).some(i=>!pinGive||swapMinimum(pin.pid,i.pid)!==null)));
 options('swapPeer',peers.map(m=>[m.uid,name(m.uid)+' · '+m.uid]));
 const ownCards=choices(data.members.find(m=>m.uid===me));
 options('swapGive',pinGive?[[pin.pid,swapCard(pin.pid)]]:pinWant?ownCards.filter(([pid])=>!mktCoach(pid)&&swapMinimum(pid,pin.pid)!==null):ownCards);
 const give=$('swapGive').value;
 const targets=choices(peers.find(m=>m.uid===$('swapPeer').value))
  .filter(([pid])=>swapMinimum(give,pid)!==null)
  .sort(([a],[b])=>swapMinimum(give,a)-swapMinimum(give,b));
 options('swapWant',pinWant?[[pin.pid,swapCard(pin.pid)]]:targets);
 const want=$('swapWant').value,minimum=swapMinimum(give,want),input=$('swapCash');
 for(const [key,owner,pid] of [['swapGiveCopy',me,give],['swapWantCopy',$('swapPeer').value,want]]){
  const copies=data.members.find(m=>m.uid===owner)?.copies?.[pid];
  const fixedCopy=pin&&(pinGive?key==='swapGiveCopy':key==='swapWantCopy');
  const variants=copies?copies.filter(c=>!c.bench&&(!fixedCopy||c.id===pin.copy_id))
   .sort((a,b)=>Number(a.fielded)-Number(b.fielded)||Number(!!a.listing)-Number(!!b.listing))
   .map(c=>[String(c.id),'#'+c.id+' '+c.label+(c.listing?' · 挂牌 #'+c.listing:c.fielded?' · 首发':' · 闲置')]):[['','普通副本']];
  options(key,variants);$(key).parentElement.hidden=!copies;
 }
 for(const id of ['swapPeer','swapWant','swapWantCopy'])$(id).disabled=pinWant;
 for(const id of ['swapGive','swapGiveCopy'])$(id).disabled=pinGive;
 $('swapUnpin').hidden=!pin;
 // Carry the suggested minimum to a new selection, preserving a manually edited offer.
 if(minimum!==null&&(input.dataset.minimum===undefined||swapAmount(input.value)===Number(input.dataset.minimum))){
  if(input.dataset.minimum!==String(minimum))input.value=minimum?String(minimum/10000)+'万':'0';
 }
 if(minimum!==null)input.dataset.minimum=String(minimum);
 const updateCash=()=>{
  const amount=swapAmount(input.value);
  $('swapSend').disabled=!$('swapPeer').value||minimum===null||amount===null||amount<minimum||!!pin&&(!listed||Number($(pinGive?'swapGiveCopy':'swapWantCopy').value)!==pin.copy_id);
  const rule=minimum?`${mktTier(give)} → ${mktTier(want)} 至少补款 ${cash(minimum)}。`:'同档换卡，可填 0。';
  $('swapHint').textContent=pin&&!listed?'这条挂牌已结束。':pin&&!give?'没有符合这条挂牌换卡条件的选手。':!give?'你没有可交换的选手或闲置教练。':!peers.length?'暂无持有可交换卡牌的对方经理。':
   minimum===null?'对方没有可换的同档或更高档卡牌。':rule+(amount===null?'请输入整数游戏币，支持「万」。':amount<minimum?'当前补款不足。':'');
  if(pin&&listed)$('swapHint').prepend(`挂牌 #${pin.id} · ${pinGive?'付出':'换回'} ${mktCard(pin.pid).name} #${pin.copy_id}。`);
 };
 input.oninput=updateCash;updateCash();
 const inbox=$('swapInbox');inbox.replaceChildren(el('h4','','我的换卡'));
 if(!mkt.swaps.length)inbox.append(el('small','detail-note','暂无换卡报价。'));
 for(const s of mkt.swaps){
  const incoming=s.recipient===me;
  const terms=`${name(s.sender)} 付出 ${swapCard(s.offered)}（${s.offered_label||'普通副本'}）+ ${cash(s.cash)}，换 ${name(s.recipient)} 的 ${swapCard(s.wanted)}（${s.wanted_label||'普通副本'}）`;
  const row=el('div','offer-row');row.id='swap-'+s.id;row.append(el('span','',`#${s.id} · ${s.status==='accepted'?'已成交':incoming?'待你确认':'已发出'} · ${terms}`));
  if(s.status==='open'){
   const min=swapMinimum(s.offered,s.wanted),valid=min!==null&&s.cash>=min;
   if(!valid)row.append(el('small','detail-note',min===null?'当前档位不允许此方向换卡。':`补款不足，当前至少需 ${cash(min)}。`));
   if(incoming){
    if(valid)row.append(button('接受换卡',()=>mktAct({action:'swap_accept',id:s.id},'确认成交？'+terms),'mkt-accept'));
    row.append(button('拒绝',()=>mktAct({action:'swap_reject',id:s.id}),''));
   }
   else row.append(button('撤回',()=>mktAct({action:'swap_withdraw',id:s.id}),''));
  }
  inbox.append(row);
 }
}
const matchingWants=(pid,me)=>wantsOf().filter(w=>w.pid===pid&&w.buyer!==me).sort((a,b)=>b.price-a.price||a.id-b.id);
const bestWant=(pid,me)=>matchingWants(pid,me)[0];
function copyPicker(m,pid,allowListed=false){
 const select=el('select');select.setAttribute('aria-label','出售版本');
 const copies=(m?.copies?.[pid]||[]).filter(c=>!c.fielded&&!c.bench&&(allowListed||!c.listing));
 for(const c of copies.sort((a,b)=>Number(!!a.listing)-Number(!!b.listing))){
  const opt=new Option('#'+c.id+' '+c.label+(c.listing?' · 挂牌 #'+c.listing:''),c.id);
  if(c.listing)opt.dataset.listing=c.listing;
  select.add(opt);
 }
 select.hidden=!select.length;return select;
}
function sellWant(w,select){sellVersion(w,select?.selectedOptions[0]);}
function sellVersion(w,opt){const p=mktCard(w.pid).name;
 const coach=mktCoach(w.pid),card=coach?`教练 ${p}`:`${p} ${opt?.text||'普通副本'}`;
 const note=opt?.dataset.listing?`成交将撤下挂牌 #${opt.dataset.listing}，释放该挂牌的冻结出价。`:coach?'':'培养进度随所选卡转移。';
 mktAct({action:'sell',id:w.id,copy_id:opt?Number(opt.value):undefined,listing_id:opt?.dataset.listing?Number(opt.dataset.listing):undefined},`以 ${quoteMoney(w.price)} 把 ${card} 卖给 ${name(w.buyer)}（求购#${w.id}）？${note}`);}
function autoAcceptToggle(text){
 const label=el('label','launch-check',text),input=el('input');
 input.type='checkbox';label.prepend(input);return [label,input];
}
function marketSell(me){const box=$('marketSell');if(!box)return;box.replaceChildren();if(!gid||!groupToken)return;
 if(!me){const p=el('p','detail-note',mgrToken()?'正在确认经理登录…':'登录经理账号后可以挂牌、出价和换卡。');if(!mgrToken())p.append(button('登录经理',()=>CSLogin.open('登录后可以在网页挂牌、出价、求购和出售。'),'outline login-cta'));box.append(p);return;}
 const m=data.members.find(x=>x.uid===me);if(!m)return;
 const tierOf=mktTier;
 const items=(m.inventory||[]).map(it=>({pid:it.pid,spare:spareCopies(m,it)})).concat(mkt.coachCards).filter(it=>it.spare>=1)
  .sort((a,b)=>(MKT_TIER[tierOf(a.pid)]??9)-(MKT_TIER[tierOf(b.pid)]??9)||mktCard(a.pid).name.localeCompare(mktCard(b.pid).name));
 const panel=el('section','panel mkt-sell');panel.append(el('h3','panel-title','挂牌出售'),el('small','panel-sub',`经理 ${name(me)} · 可用资金 ${cash(m.balance-m.held)} · 每次挂牌 1 份，上阵的那一份不能卖`));
 if(!items.length)panel.append(el('p','detail-note','没有可挂牌的库存：只剩上阵中的选手或教练时，需先下阵。'));
 else{const row=el('div','offer-input'),sel=el('select'),price=el('input');sel.setAttribute('aria-label','选择要挂牌的选手或教练');
  for(const it of items){const w=bestWant(it.pid,me);const o=el('option','',`${tierOf(it.pid)?tierOf(it.pid)+' · ':''}${mktCoach(it.pid)?'教练 · ':''}${mktCard(it.pid).name} · 可挂 ${it.spare} 份`+(w?` · 有求购 ${cash(w.price)}`:''));o.value=it.pid;sel.append(o);}
  price.placeholder='底价，例如 100万';price.maxLength=24;price.setAttribute('aria-label','挂牌底价');
  const draft=mkt.listingDraft;
  if(items.some(it=>it.pid===draft?.pid))sel.value=draft.pid;
  let versions=copyPicker(m,sel.value);
  const noteLabel=el('label','listing-note-field','卖家留言（选填）'),note=el('input');
  note.placeholder='买家可见，最多 80 个字符';noteLabel.append(note);
  const [autoLabel,autoAccept]=autoAcceptToggle('自动接受报价（达到挂牌价即成交）');
  const saveDraft=()=>{mkt.listingDraft={pid:sel.value,copy:versions.value,price:price.value,note:note.value,autoAccept:autoAccept.checked};};
  const resetFields=()=>{price.value='';note.value='';autoAccept.checked=false;saveDraft();};
  if(draft?.pid===sel.value){
   if(Array.from(versions.options).some(o=>o.value===draft.copy))versions.value=draft.copy;
   if(versions.value===draft.copy){price.value=draft.price;note.value=draft.note;autoAccept.checked=!!draft.autoAccept;}
  }
  price.addEventListener('input',saveDraft);note.addEventListener('input',saveDraft);
  autoAccept.addEventListener('change',saveDraft);
  versions.addEventListener('change',resetFields);
  row.append(sel,versions,price,noteLabel,button('挂牌',()=>{const v=price.value.trim();if(!moneyOk(v)){toast('请输入底价，例如 100万');return;}
   const sellerNote=note.value.trim().replace(/\s+/gu,' ');
   if(Array.from(sellerNote).length>80){toast('卖家留言最多 80 个字符');note.focus();return;}
   const option=versions.selectedOptions[0];
   const mode=autoAccept.checked?'首个达到挂牌价的有效报价会按报价金额直接成交。':'';
   const question=option||mode?`挂牌 ${mktCard(sel.value).name} ${option?.text||''}，底价 ${v}？${mode}`:undefined;
   mktAct({action:'list',pid:sel.value,price:v,seller_note:sellerNote,copy_id:option?Number(option.value):undefined,auto_accept:autoAccept.checked},question);},'primary'));
  const hint=el('p','mkt-hint');const showHint=()=>{hint.replaceChildren();const w=bestWant(sel.value,me);if(w)hint.append(el('span','',`求购#${w.id}：${name(w.buyer)} 出价 ${cash(w.price)}，不用挂牌，可以直接卖出。`),button('直接卖给他',()=>sellWant(w,versions),'want-sell'));};
  sel.addEventListener('change',()=>{const next=copyPicker(m,sel.value);versions.replaceWith(next);versions=next;versions.addEventListener('change',resetFields);resetFields();showHint();});
  showHint();panel.append(row,autoLabel,hint);}
 box.append(panel);}
let wantCatalog;
function renderWantForm(me){
 const form=$('wantForm');
 form.hidden=!me;$('wantLogin').hidden=!!me;
 if(!me)return;
 $('wantLimit').textContent=`你的求购 ${wantsOf().filter(w=>w.buyer===me).length}/10 · 金额在发布时冻结，7 天未成交自动取消。`;
 if(wantCatalog!==codex.cards){
  wantCatalog=codex.cards;
  const names=[...(wantCatalog||[]).map(p=>p.name),...(codex.coaches||[]).map(c=>`教练 ${c.name}`)];
  $('wantNames').replaceChildren(...names.map(n=>new Option(n,n)));
 }
}
$('wantLogin')?.addEventListener('click',()=>CSLogin.open('登录后可发布求购。'));
$('wantForm')?.addEventListener('submit',event=>{
 event.preventDefault();
 const {player,price}=event.currentTarget.elements,n=player.value.trim(),v=price.value.trim();
 if(!n){toast('请输入选手或教练卡名');player.focus();return;}
 if(!moneyOk(v)){toast('请输入出价，例如 120万');price.focus();return;}
 mktAct({action:'want',name:n,price:v},`求购 ${n} ×1，出价 ${v}？\n金额将冻结至成交或取消。`);
});
function inventoryRows(me){
 const manager=data.members.find(m=>m.uid===me);
 if(!manager)return [];
 const result=[];
 for(const item of [...manager.inventory,...mkt.coachCards]){
  const spare=item.spare??spareCopies(manager,item);
  if(spare<1)continue;
  const variants=manager.copies?.[item.pid]||[];
  const trained=variants.filter(c=>!c.fielded&&!c.bench&&!c.listing&&(Object.keys(c.roles||{}).length||Object.keys(c.pending||{}).length));
  const ordinary=spare-trained.length;
  if(ordinary>0)result.push({pid:item.pid,label:mktCoach(item.pid)?'教练':'普通副本',max:ordinary});
  for(const c of trained)result.push({pid:item.pid,label:'#'+c.id+' '+c.label,copy_id:c.id,max:1});
 }
 return result;
}

function openBatch(action,listing){
 if(!mkt.uid||mgrToken()!==owner)return;
 const session=owner,dialog=$('batchBox'),host=$('batchBody'),selling=action==='batch_list';
 const rows=selling?inventoryRows(mkt.uid):data.listings.filter(l=>l.seller===mkt.uid&&(!listing||l.id===listing.id))
  .map(l=>({id:l.id,pid:l.pid,previous:l.min_price,label:'挂牌 #'+l.id+' · '+(l.copy_label||'普通'+(mktCoach(l.pid)?'教练卡':'副本')),max:1}));
 const title=el('h2','',selling?'批量挂牌':listing?'调整挂牌底价':'批量改价');title.id='batchTitle';
 const filters=el('div','batch-controls'),search=el('input'),tier=el('select'),all=el('input'),allLabel=el('label','','全选当前结果');
 search.type='search';search.placeholder='搜索卡名或挂牌号';search.setAttribute('aria-label',search.placeholder);
 tier.setAttribute('aria-label','筛选档位');tier.add(new Option('全部档位',''));for(const t of CODEX_TIERS)tier.add(new Option(t+' 档',t));
 all.type='checkbox';allLabel.prepend(all);filters.append(search,tier,allLabel);
 const tools=el('div','batch-controls'),mode=el('select'),value=el('input');
 mode.setAttribute('aria-label','批量定价方式');
 for(const [k,v] of [['fixed','统一底价'],['floor','各档最低价'],...(selling?[]:[['percent','原价调整百分比']])])mode.add(new Option(v,k));
 value.placeholder='例如 100万';value.setAttribute('aria-label','批量定价数值');
 mode.onchange=()=>{value.hidden=mode.value==='floor';value.placeholder=mode.value==='percent'?'例如 -10 或 5':'例如 100万';};
 const list=el('div','batch-rows'),status=el('p','batch-status'),count=el('span',''),foot=el('div','batch-foot');
 const [autoLabel,autoAccept]=autoAcceptToggle('本批挂牌自动接受达到各自挂牌价的报价');
 status.setAttribute('role','alert');
 let sending=false,lastBody='',requestId='';
 const save=button(selling?'确认挂牌':'保存改价',submit,'primary'),close=button('关闭',()=>dialog.close(),'secondary');
 const visible=()=>rows.filter(r=>!r.node.hidden);
 function summary(){
  const selected=rows.filter(r=>r.check.checked),num=selected.reduce((n,r)=>n+Number(r.qty?.value||1),0);
  count.textContent='已选 '+num+' 张';save.disabled=sending||!num||num>100;
  const vs=visible();all.checked=!!vs.length&&vs.every(r=>r.check.checked);all.indeterminate=!all.checked&&vs.some(r=>r.check.checked);
 }
 function filter(){
  const q=search.value.trim().toLowerCase();
  for(const r of rows)r.node.hidden=(!!tier.value&&tier.value!==mktTier(r.pid))||!(mktCard(r.pid).name+' '+r.label).toLowerCase().includes(q);
  summary();
 }
 all.onchange=()=>{for(const r of visible())r.check.checked=all.checked;summary();};
 search.oninput=tier.onchange=filter;
 function apply(){
  const chosen=rows.filter(r=>r.check.checked);
  if(!chosen.length){status.textContent='请先勾选要定价的卡。';return;}
  const raw=value.value.trim(),pct=Number(raw),fixed=swapAmount(raw);
  if((mode.value==='fixed'&&!(fixed>0))||(mode.value==='percent'&&(!raw||!Number.isFinite(pct)||pct<=-100))){status.textContent='请输入有效的价格或调整百分比。';return;}
  for(const r of chosen){
   const price=mode.value==='floor'?data.economy.price_band[mktTier(r.pid)][0]:mode.value==='fixed'?fixed:Math.round(r.previous*(1+pct/100));
   r.price.value=String(price);
  }
  status.textContent='已填入所选卡牌，可逐张修改后提交。';
 }
 tools.append(mode,value,button('应用到已选',apply,'secondary'));
 for(const r of rows){
  const node=el('div','batch-row'),check=el('input'),pick=el('label'),info=el('span'),price=el('input');
  const card=mktCard(r.pid),t=mktTier(r.pid),[lo,hi]=data.economy.price_band[t];
  check.type='checkbox';check.checked=!!listing;check.onchange=summary;
  info.append(el('strong','',t+' · '+card.name),el('small','',r.label+' · '+cash(lo)+'–'+cash(hi)));
  pick.append(check,info);node.append(pick);price.placeholder='底价';price.maxLength=24;price.setAttribute('aria-label',card.name+' 底价');
  if(!selling)price.value=String(r.previous);
  Object.assign(r,{node,check,price});
  if(selling){
   const qty=el('input');qty.type='number';qty.min='1';qty.max=String(r.max);qty.value='1';qty.setAttribute('aria-label',card.name+' 挂牌数量');
   qty.title='可挂 '+r.max+' 张';qty.disabled=r.max===1;qty.oninput=()=>{check.checked=true;summary();};
   const ql=el('label','batch-qty','数量');ql.append(qty);node.append(ql);r.qty=qty;
  }
  price.oninput=()=>{check.checked=true;summary();};node.append(price);list.append(node);
 }
 if(!rows.length)list.append(el('p','muted',selling?'没有可挂牌的闲置卡牌。':'没有在售挂牌。'));
 async function submit(){
  if(sending||mgrToken()!==session)return;
  const items=[];let qtyTotal=0,release=0;
  for(const r of rows.filter(r=>r.check.checked)){
   const price=swapAmount(r.price.value),[lo,hi]=data.economy.price_band[mktTier(r.pid)],qty=Number(r.qty?.value??1);
   if(price===null||price<lo||price>hi||!Number.isInteger(qty)||qty<1||qty>r.max){status.textContent=mktCard(r.pid).name+' 的数量或底价无效，底价范围 '+cash(lo)+'–'+cash(hi)+'。';return;}
   if(!selling&&price===r.previous)continue;
   qtyTotal+=qty;
   if(!selling)release+=data.offers.filter(o=>o.listing_id===r.id&&o.amount<price).length;
   items.push(selling?{pid:r.pid,copy_id:r.copy_id,qty,price,auto_accept:autoAccept.checked}:{id:r.id,previous:r.previous,price});
  }
  if(!items.length||qtyTotal>100){status.textContent=items.length?'每批最多 100 张。':'请先选卡并填写新的底价。';return;}
  sending=true;summary();
  try{
   const listingQuestion='确认按所填底价挂牌 '+qtyTotal+' 张卡？'+(autoAccept.checked?'达到挂牌价的首个有效报价会自动成交。':'');
   if(!await ask(selling?listingQuestion:'确认修改 '+qtyTotal+' 条挂牌？低于新底价的报价会自动释放（当前 '+release+' 笔）。'))return;
   if(session!==mgrToken())return;
   const signature=JSON.stringify(items);
   if(signature!==lastBody){requestId=crypto.randomUUID();lastBody=signature;}
   const out=await mcall('/cs-league/market/'+gid,{action,items,request_id:requestId});
   if(session!==mgrToken())return;
   dialog.close();setMine(true);toast(out.msg);await Promise.all([loadMarket(),refreshState()]);
  }catch(e){status.textContent=e.message;if(e.login)CSLogin.expired();}
  finally{sending=false;summary();}
 }
 foot.append(count,close,save);host.replaceChildren(title);
 if(!listing)host.append(filters,tools);
 host.append(list);if(selling)host.append(autoLabel);
 host.append(status,foot);dialog.oncancel=e=>{if(sending)e.preventDefault();};
 summary();dialog.showModal();
}
$('batchList').onclick=()=>openBatch('batch_list');
$('batchPrice').onclick=()=>openBatch('reprice');

function renderWants(me){const box=$('wants');if(!box)return;box.replaceChildren();const all=wantsOf();const m=me&&data.members.find(x=>x.uid===me);
 const ws=mktSorted(all.filter(w=>(!mf.mine||w.buyer===me)&&mktPass(w.pid)&&(!mf.canSell||(!!me&&w.buyer!==me&&spareOf(m,w.pid)>0))),w=>w.price);
 $('wantsTitle').textContent=mktCount('求购单',ws.length,all.length);
 if(!all.length){box.append(el('div','empty',me?'暂无求购。在上方“发布求购”冻结出价，有卡的经理可以直接卖给你。':'暂无求购。登录经理账号后可以发布选手或教练卡求购。'));return;}
 if(!ws.length){box.append(mktNone('求购'));return;}
 const now=Date.now()/1000;
 for(const w of ws){const player=mktCard(w.pid);const mine=!!me&&w.buyer===me;const card=el('article','listing want'+(mine?' mine':''));
  const top=el('a','listing-top');const info=el('div');info.append(el('small','','求购 #'+w.id+(mine?' · 你的求购':'')),el('h3','',player.name),el('small','',mktMeta(w)));
  top.append(img(player.photo,'portrait',player.name),info);top.href=cardHref(w.pid);
  const price=el('div','listing-price');price.append(el('small','','求购价 / 1份'),el('strong','',cash(w.price)));
  const left=Math.max(0,w.created+7*86400-now);
  const acts=el('div','want-actions');
  if(mine)acts.append(button('取消求购',()=>mktAct({action:'cancel_want',id:w.id},`取消求购 #${w.id}（${player.name}）？冻结的 ${cash(w.price)} 会释放。`),'outline'));
  else if(me){const n=spareOf(m,w.pid);if(n>0){const versions=copyPicker(m,w.pid,true);acts.append(versions,button(`卖给他（你可卖 ${n} 份）`,()=>sellWant(w,versions),'primary'));}else acts.append(el('p','detail-note','你没有可供给这条求购的卡牌。'));}
  else acts.append(button('复制出售指令',()=>copy('#出售 '+w.id),'outline'));
  card.append(top,el('p','seller',`买方 ${name(w.buyer)} · ${left>=86400?'剩 '+Math.ceil(left/86400)+' 天':'剩 '+Math.max(1,Math.ceil(left/3600))+' 小时'}`),price,acts);box.append(card);}}
// ---- 转会 filter bar (2026-11-20): one bar for 挂牌 and 求购 — search, tier, position, sort, 只看我能卖的求购
const mktCoach=pid=>data.market_coaches?.[pid];
const mktCard=pid=>mktCoach(pid)||data.players[pid]||{id:pid,name:pid};
const mktTier=pid=>mktCoach(pid)?.tier||data.economy?.tiers?.[pid]||'',mktPos=pid=>mktCoach(pid)?'教练':data.economy?.positions?.[pid]||'';
const posZhOf=r=>data.economy?.position_zh?.[r]||codex.posZh[r]||r;
function mktRating(order){
 const {pid}=order;
 if(mktCoach(pid))return codex.coachScores?.get(pid)??null;
 const role=mktPos(pid),plan=data.training_plans?.[pid];
 const version=order.copy_id?data.members.find(m=>m.uid===order.seller)?.copies?.[pid]?.find(c=>c.id===order.copy_id):null;
 const stars=PlayerTraining.slot(plan,version,role)??data.fit?.[pid]?.[role]??codex.cardFits?.get(pid)?.[role]??data.players[pid]?.mod_rating?.stars;
 return Number.isFinite(stars)?Number(stars.toFixed(2)):null;
}
function mktMeta(order){
 const {pid}=order,rating=mktRating(order),t=mktTier(pid),r=mktPos(pid);
 const score=Number.isFinite(rating)?(mktCoach(pid)?'执教评分 '+rating.toFixed(1):'主位置 ★'+rating.toFixed(2)):'';
 return [mktCard(pid).team,t&&(t==='L'?'传说':t+' 档'),r&&posZhOf(r),score].filter(Boolean).join(' · ');
}
const mktFiltered=()=>!!(mf.mine||mf.q||mf.tier||mf.pos||mf.canSell);
function mktPass(pid){if(mf.tier&&mktTier(pid)!==mf.tier)return false;if(mf.pos&&mktPos(pid)!==mf.pos)return false;
 if(mf.q){const p=mktCard(pid),q=mf.q.toLowerCase();if(![p.name,p.team,pid].some(v=>String(v||'').toLowerCase().includes(q)))return false;}return true;}
const MKT_TIER={L:0,S:1,A:2,B:3,C:4};
function mktSorted(arr,price){const t=x=>MKT_TIER[mktTier(x.pid)]??9,r=x=>{const i=roles.indexOf(mktPos(x.pid));return i<0?9:i;};
 const newest=(a,b)=>b.created-a.created||b.id-a.id;
 const ratings=mf.sort.startsWith('rating-')?new Map(arr.map(order=>[order,mktRating(order)])):null;
 const byRating=(a,b)=>{
  const ra=ratings.get(a),rb=ratings.get(b),hasA=Number.isFinite(ra),hasB=Number.isFinite(rb);
  if(hasA!==hasB)return hasA?-1:1;
  if(hasA&&ra!==rb)return mf.sort==='rating-desc'?rb-ra:ra-rb;
  return newest(a,b);
 };
 const by={
  'price-desc':(a,b)=>price(b)-price(a)||b.id-a.id,
  'price-asc':(a,b)=>price(a)-price(b)||a.id-b.id,
  'rating-desc':byRating,'rating-asc':byRating,
  new:newest,old:(a,b)=>newest(b,a),
  tier:(a,b)=>t(a)-t(b)||price(b)-price(a),
  pos:(a,b)=>r(a)-r(b)||t(a)-t(b)||price(b)-price(a)
 }[mf.sort];
 return by?[...arr].sort(by):arr;}
const mktCount=(label,n,total)=>total?(mktFiltered()&&n!==total?`${label} · ${n}/${total} 条`:`${label} · ${total} 条`):label;
let mktBarBuilt=false;
function mktNone(label){const d=el('div','empty');d.append(el('span','',`没有符合筛选条件的${label}。`),button('清除筛选',()=>{setMine(false);Object.assign(mf,{q:'',tier:'',pos:'',canSell:false});mktBarBuilt=false;renderMarket(true);},'outline'));return d;}
function mktBar(me){const bar=$('marketBar');if(!bar)return;
 if(!mktBarBuilt){mktBarBuilt=true;bar.replaceChildren();
  const q=el('input','mkt-q');q.type='search';q.placeholder='搜索选手、教练或战队';q.maxLength=30;q.value=mf.q;q.setAttribute('aria-label','搜索选手、教练或战队');q.addEventListener('input',()=>{mf.q=q.value.trim();renderMarket(true);});
  const chips=(values,label,key)=>{const box=el('div','codex-chips');for(const v of values){const b=button(label(v),()=>{mf[key]=v;box.querySelectorAll('button').forEach(n=>n.classList.toggle('selected',n===b));renderMarket(true);},v===mf[key]?'selected':'');b.dataset.t=v;box.append(b);}return box;};
  const sort=el('select','mkt-sort');sort.id='marketSort';
  const sortLabel=el('label','', '排序 ');sortLabel.htmlFor=sort.id;
  for(const [v,t] of [['','默认排序'],['price-desc','最高价优先'],['price-asc','最低价优先'],['rating-desc','最高评分优先'],['rating-asc','最低评分优先'],['new','最新发布'],['old','最早发布'],['tier','档位 高→低'],['pos','按位置']]){const o=new Option(t,v);o.selected=v===mf.sort;sort.append(o);}
  sort.addEventListener('change',()=>{mf.sort=sort.value;renderMarket(true);});
  const can=el('label','codex-check mkt-can'),ci=el('input');ci.type='checkbox';ci.checked=mf.canSell;ci.addEventListener('change',()=>{mf.canSell=ci.checked;renderMarket(true);});can.append(ci,document.createTextNode('只看我能卖的求购'));
  sortLabel.append(sort);
  bar.append(q,sortLabel,chips(['','L','S','A','B','C'],t=>t?(t==='L'?'传说':t):'全部档位','tier'),chips(['',...roles,'教练'],r=>r?posZhOf(r):'全部位置','pos'),can);}
 const can=bar.querySelector('.mkt-can');can.hidden=!me||marketSection!=='wants';if(!me&&mf.canSell){mf.canSell=false;can.querySelector('input').checked=false;}}
const quoteMoney=n=>n>=10000&&n%100!==0?fmt(n):cash(n);
function replyPrice(offer,listing){
 const [low,high]=data.economy.price_band[mktTier(listing.pid)];
 const value=prompt('给 '+name(offer.buyer)+' 的回价（原报价 '+quoteMoney(offer.amount)+'，档位范围 '+quoteMoney(low)+' 至 '+quoteMoney(high)+'）',String(Math.max(listing.min_price,offer.amount+1)));
 if(value===null)return;
 const amount=swapAmount(value);
 if(!amount||amount<=offer.amount||amount>high||amount<low){toast('回价须高于买家报价，并在档位价格范围内。');return;}
 mktAct({action:'counter',id:offer.id,amount},'向 '+name(offer.buyer)+' 回价 '+quoteMoney(amount)+'？对方接受后将按此价成交。');
}
function renderQuote(box,offer,listing,me,player){
 const mine=listing.seller===me,own=offer.buyer===me,c=mkt.counters.get(offer.id);
 const row=el('div','offer-row'+(own?' own':''));
 const money=quoteMoney(offer.amount);
 row.append(el('span','','#'+offer.id+' '+name(offer.buyer)+' · '+(offer.amount<listing.min_price?'买家还价 ':'')+money+(own?' · 你的报价':'')));
 if(mine){
  row.append(button('接受',()=>mktAct({action:'accept',id:offer.id},'按买家报价 '+money+' 把 '+player.name+' 卖给 '+name(offer.buyer)+'？确认后立即成交。'),'mkt-accept'));
  if(!c&&offer.amount<data.economy.price_band[mktTier(listing.pid)][1])row.append(button('回价',()=>replyPrice(offer,listing),''));
  row.append(button('拒绝报价',()=>mktAct({action:'decline_offer',id:offer.id},'拒绝 '+name(offer.buyer)+' 的 '+money+' 报价并释放冻结资金？'),'')); 
 }else if(own)row.append(button('撤回',()=>mktAct({action:'withdraw',id:offer.id}),''));
 else if(!me)row.append(button('接受指令',()=>copy('#接受报价 '+offer.id),''));
 box.append(row);
 if(!c)return;
 const reply=el('div','offer-row own'),price=quoteMoney(c.amount);
 reply.append(el('span','','卖家回价 '+price));
 if(mine)reply.append(button('撤回回价',()=>mktAct({action:'counter_withdraw',id:c.id},'撤回这次回价？买家的原报价仍有效。'),''));
 if(own)reply.append(button('接受回价',()=>mktAct({action:'counter_accept',id:c.id},'以 '+price+' 买入 '+player.name+'？原报价已冻结 '+money+'，还需支付 '+quoteMoney(c.amount-offer.amount)+'。确认后立即成交。'),'mkt-accept'),
  button('拒绝回价',()=>mktAct({action:'counter_decline',id:c.id},'拒绝卖家回价 '+price+'？你的原报价 '+money+' 会保留，仍可自行撤回。'),''));
 box.append(reply);
}
function submitQuote(listing,input,bargain,me){
 const amount=swapAmount(input.value);
 if(!amount){toast('请输入金额，例如 120万');input.focus();return;}
 const [low,high]=data.economy.price_band[mktTier(listing.pid)];
 if(amount<low||amount>high){toast('该卡价格须在 '+quoteMoney(low)+' 至 '+quoteMoney(high)+' 之间。');return;}
 if(bargain&&amount>=listing.min_price){toast('还价须低于挂牌价，达到挂牌价可点「出价」。');return;}
 if(!bargain&&amount<listing.min_price){toast('金额低于挂牌价，可点「还价」。');return;}
 if(!me){copy('#'+(bargain?'还价':'出价')+' '+listing.id+' '+amount);return;}
 const price=quoteMoney(amount),seller=name(listing.seller),card=mktCard(listing.pid).name;
 const question=bargain?`以 ${price} 向 ${seller} 还价购买 ${card}？金额将公开并冻结，替换你在此挂牌的旧报价。卖家可接受或回价。`
  :listing.auto_accept?`确认以 ${price} 从 ${seller} 买入 ${card}？提交后立即成交。`:undefined;
 mktAct({action:bargain?'bargain':'offer',id:listing.id,amount},question);
}
function renderMarket(listsOnly){
 if(!data)return;
 if(!listsOnly && document.activeElement?.matches('#marketView .offer-input input,#marketView .offer-input select'))return;
 
 const me=mkt.uid;mktBar(me);
 if(marketSection==='wants'){if(!listsOnly)renderWantForm(me);renderWants(me);return;}
 if(!listsOnly){marketSell(me);renderSwaps(me);}
 $('market').replaceChildren();
 const myBids=new Set(data.offers.filter(o=>me&&o.buyer===me).map(o=>o.listing_id));
 const shown=mktSorted(data.listings.filter(l=>mktPass(l.pid)&&(!mf.mine||l.seller===me||myBids.has(l.id))),l=>l.min_price);
 $('listingsTitle').textContent=mktCount('挂牌',shown.length,data.listings.length);
 if(!data.listings.length)$('market').append(el('div','empty',me?'暂无挂牌。在上方“挂牌出售”选择闲置选手或教练。':'暂无挂牌。发送 #挂牌 选手名 底价，让你的选手迎接新经理。'));
 else if(!shown.length)$('market').append(mktNone('挂牌'));
 for(const listing of shown){const player=mktCard(listing.pid);const mine=!!me&&listing.seller===me;const card=el('article','listing'+(mine?' mine':''));const top=el('a','listing-top');const info=el('div');info.append(el('small','','挂牌 #'+listing.id+(mine?' · 你的挂牌':'')),el('h3','',player.name),el('small','',mktMeta(listing)));top.append(img(player.photo,'portrait',player.name),info);top.href=cardHref(listing.pid);
 card.id='listing-'+listing.id;
 const price=el('div','listing-price');price.append(el('small','','挂牌价 / 1份'),el('strong','',quoteMoney(listing.min_price)));
 if(listing.auto_accept)price.append(el('small','','达价即成交'));
 const offers=data.offers.filter(o=>o.listing_id===listing.id);const offerBox=el('div','offers');offerBox.append(el('span','',offers.length?`${offers.length} 份有效报价`:'尚无报价，等待第一位买家'));
 const myOffer=me&&offers.find(o=>o.buyer===me);
 if(myOffer){
  const rank=1+offers.filter(o=>o.amount>myOffer.amount).length;
  offerBox.append(el('small','detail-note','最高 '+cash(Math.max(...offers.map(o=>o.amount)))+' · 我的出价第 '+rank+' 名'));
 }
 offers.forEach(o=>renderQuote(offerBox,o,listing,me,player));
 const inputRow=el('div','offer-input');
 if(mine)inputRow.append(button('改价',()=>openBatch('reprice',listing),'secondary small'),button('取消挂牌',()=>mktAct({action:'cancel',id:listing.id},`取消挂牌 #${listing.id}（${player.name}）？所有买方的冻结报价都会释放。`),'outline'));
 else{
  const input=el('input');input.placeholder=myOffer?'新金额会替换原报价':'输入金额，例如 120万';
  input.setAttribute('aria-label','挂牌'+listing.id+'出价');input.maxLength=24;
  inputRow.append(input,button(me?(listing.auto_accept?'出价并成交':'出价'):'复制出价',()=>submitQuote(listing,input,false,me),'primary'));
  const floor=data.economy.price_band[mktTier(listing.pid)][0];
  if(floor<listing.min_price)inputRow.append(button(me?'还价':'复制还价',()=>submitQuote(listing,input,true,me),'outline'));
  offerBox.append(el('small','detail-note',floor<listing.min_price?'最低可还到 '+quoteMoney(floor):'挂牌价已是本档最低价'));
 }
 const playerActions=el('div','want-actions');
 if(me&&!mktCoach(listing.pid)&&listing.copy_id){
  playerActions.append(button(mine?'用这名选手换人':'用我的选手交换',()=>{
   mkt.swapListing=listing; $('marketTools').open=true;
   const payment=$('swapCash');if(payment){payment.value='0';delete payment.dataset.minimum;}
   renderSwaps(me);
   $(mine?'swapPeer':'swapGive').focus({preventScroll:true}); $('swapMarket').scrollIntoView({block:'start'});
  },'outline'));
  const wants=mine?matchingWants(listing.pid,me):[];
  const supply=want=>button(`供给求购 #${want.id} · ${name(want.buyer)} · ${quoteMoney(want.price)}`,()=>{
   const version=new Option('#'+listing.copy_id+' '+(listing.copy_label||'普通副本'),listing.copy_id);
   version.dataset.listing=listing.id; sellVersion(want,version);
  },'outline');
  if(wants.length===1)playerActions.append(supply(wants[0]));
  if(wants.length>1){
   const details=el('details'),orders=el('div','want-actions');
   details.append(el('summary','',`供给求购（${wants.length} 单，最高 ${quoteMoney(wants[0].price)}）`),orders);
   for(const want of wants)orders.append(supply(want));
   playerActions.append(details);
  }
 }
 card.append(top,el('p','seller','卖方 '+name(listing.seller)+' · QQ '+listing.seller));
 if(listing.seller_note)card.append(el('p','seller-note','卖家留言：'+listing.seller_note));
 if(!mktCoach(listing.pid))card.append(el('p','detail-note',listing.copy_label?'#'+listing.copy_id+' '+listing.copy_label:'普通副本'));
 card.append(price,offerBox,inputRow);if(playerActions.childElementCount)card.append(playerActions);$('market').append(card);}
 $('trades').replaceChildren();if(!data.trades.length)$('trades').append(el('p','detail-note','还没有成交记录。'));
 for(const t of data.trades){const r=el('div','trade');r.append(el('strong','',(mktCoach(t.pid)?'【'+mktTier(t.pid)+'·教练】':'')+mktCard(t.pid).name),el('span','',`${name(t.seller)} → ${name(t.buyer)}`+(t.listing_id<0?` · 求购#${-t.listing_id}`:'')),el('span','',new Date(t.created*1000).toLocaleString('zh-CN')),el('em','',cash(t.amount)));$('trades').append(r);}
}

// ---- 小号审核 (anti_alt.py, 2026-11-20): AstrBot admins see rings / suspects and freeze trading; the server answers
//      403 to everyone else.  A frozen manager sees a note above the market.
const alt={state:null,me:null};
async function altApi(body){const h={'Authorization':'Bearer '+groupToken,'X-Manager-Token':mgrToken()};if(body)h['Content-Type']='application/json';
 const r=await fetch('/cs-league/alt/'+gid,{method:body?'POST':'GET',headers:h,body:body?JSON.stringify(body):undefined,cache:'no-store'});
 let d={};try{d=await r.json();}catch{}
 if(r.status===401){window.CSLogin?.expired();throw new Error('');}
 if(!r.ok)throw new Error(d.error||'请求失败，请稍后再试。');return d;}
async function loadAlt(){
 const session=mgrToken();
 const me=session?await CSLogin.ready():null;
 let next=null;
 if(me?.admin&&session===mgrToken()){try{next=await altApi();}catch{}}
 if(session!==mgrToken())return;
 alt.me=me;alt.state=next;renderAlt();
}
async function altAct(body,ok){const session=mgrToken();try{const next=await altApi(body);if(session!==mgrToken())return;alt.state=next;renderAlt();toast(ok);}catch(e){if(e.message)toast(e.message);}}
const altDate=t=>new Date(t*1000).toLocaleString('zh-CN',{month:'numeric',day:'numeric',hour:'2-digit',minute:'2-digit'});
function renderAlt(){const box=$('altPanel');if(!box)return;box.replaceChildren();const s=alt.state;
 if(!s||marketSection==='wants'){box.hidden=!alt.me?.frozen;if(alt.me?.frozen)box.append(el('p','alt-frozen-note','你的账号因疑似小号交易已被管理员冻结转会功能：不能挂牌、出价、求购或成交，可以撤回自己的挂牌、报价和求购。如有疑问请联系管理员。'));return;}
 box.hidden=false;const nm=u=>(s.names[u]||u)+'（'+u+'）',isFrozen=u=>s.frozen.some(x=>x.uid===u),R=s.rules;
 if(s.activity){
  const a=s.activity,panel=el('details','sug-group'),date=t=>new Date(t*1000).toLocaleString('zh-CN',{timeZone:'Asia/Shanghai',year:'numeric',month:'numeric',day:'numeric',hour:'2-digit',minute:'2-digit',hour12:false});
  panel.append(el('summary','',`本群近 12 小时活跃 · ${a.count} 人`));
  const info=el('p','detail-note',`截至 ${date(a.as_of)}（北京时间）· 按经理去重`);
  info.append(button('刷新',()=>{loadAlt().then(()=>{const d=box.querySelector('details');if(d)d.open=true;});},'quiet'));
  panel.append(info);
  for(const m of a.members){
   const row=el('div','alt-who');
   row.append(el('span','',m.name===m.uid?m.uid:m.name+'（'+m.uid+'）'),el('small','',m.at?'最近活跃 '+date(m.at):'暂无活跃记录'));
   panel.append(row);
  }
  if(!a.members.length)panel.append(el('p','detail-note','本群暂无经理。'));
  box.append(panel);
 }
 const freezeBtn=u=>isFrozen(u)?button('解冻',()=>{if(confirm('解冻 '+nm(u)+' 的转会功能？'))altAct({action:'unfreeze',uid:u},'已解冻');},'outline')
  :button('冻结交易',()=>{const why=prompt('冻结 '+nm(u)+' 的转会功能（不能挂牌、出价、求购、成交）。原因：','疑似小号交易');if(why!==null)altAct({action:'freeze',uid:u,reason:why},'已冻结');},'quiet');
 const find=f=>{const row=el('div','alt-find'+(f.cleared?' cleared':''));row.append(el('span','',({pair:'单向输送',drain:'新号转出',device:'同一浏览器',network:'同一网络'})[f.kind]+'：'+f.uids.map(u=>s.names[u]||u).join(' → ')+' · '+f.text+(f.cleared?' · 已核查':'')));
  if(!f.cleared)row.append(button('标记已核查',()=>altAct({action:'clear',key:f.key},'已标记为核查过；证据再增加一半时会重新出现'),'quiet'));return row;};
 const top=el('details','sug-group');top.open=true;
 top.append(el('summary','',`小号审核 · ${s.rings.length} 个可疑小号簇 · 冻结 ${s.frozen.length} 人`));
 top.append(el('p','detail-note',`自动规则：同一对经理 ${R.pair_days} 天内单向转移价值不超过 ${cash(R.pair_cap)}；新号注册 ${R.new_days} 天内最多给出 ${cash(R.new_cap)}。转移价值只计成交价超出参考价 ${R.high} 倍或低于 ${R.low} 倍的部分。S 级选手的高价免计上限为 ${cash(R.s_player_high)}（参考价 S ${cash(R.fair.S)} · A ${cash(R.fair.A)} · B ${cash(R.fair.B)} · C ${cash(R.fair.C)}）。冻结的账号不能挂牌、出价、求购或成交。`));
 if(!R.enforced)top.append(el('p','alt-frozen-note','交易拦截尚未启用（市场代码还没接入），自动规则和冻结暂时都不会生效；冻结会先记录下来，接入后立即生效。'));
 if(!s.rings.length)top.append(el('p','detail-note','暂时没有可疑的小号簇。'));
 const reviews=el('section','alt-ring');
 reviews.append(el('h4','','AI 待审批 · '+(s.reviews||[]).length),el('p','detail-note','只有管理员批准后才会冻结该账号的转会功能。'));
 if(!s.reviews?.length)reviews.append(el('small','detail-note','暂无待审批建议。'));
 for(const q of s.reviews||[]){
  const row=el('div','alt-find');row.append(el('strong','',q.alias+' · '+nm(q.uid)),el('span','',q.reason),
   button('批准冻结',()=>{if(confirm('确认冻结 '+nm(q.uid)+' 的转会功能？'))altAct({action:'approve_review',id:q.id},'已批准冻结');},'outline'),
   button('驳回',()=>altAct({action:'dismiss_review',id:q.id},'已驳回建议'),'quiet'));
  reviews.append(row);
 }
 top.append(reviews);
 const byKey=Object.fromEntries(s.findings.map(f=>[f.key,f]));
 for(const r of s.rings){const card=el('div','alt-ring');
  card.append(el('h4','',(r.main?'疑似大号 '+nm(r.main):'共用浏览器的账号')+` · ${r.uids.length} 个账号`+(r.value?` · 单向转移价值 ${cash(Math.round(r.value))}`:'')+(r.devices?` · 同一浏览器 ${r.devices} 处`:'')));
  for(const u of r.uids){const w=el('div','alt-who');w.append(el('span',u===r.main?'main':isFrozen(u)?'frozen':'',(u===r.main?'★ ':'')+nm(u)+(isFrozen(u)?' · 已冻结':'')),freezeBtn(u));card.append(w);}
  const d=el('details');d.append(el('summary','',`证据 ${r.keys.length} 条`));for(const k of r.keys)if(byKey[k])d.append(find(byKey[k]));card.append(d);top.append(card);}
 box.append(top);
 const ringKeys=new Set(s.rings.flatMap(r=>r.keys)),rest=s.findings.filter(f=>!ringKeys.has(f.key));
 const other=el('details','sug-group');other.append(el('summary','',`其他可疑记录 · ${rest.filter(f=>!f.cleared).length} 条待核查`));
 if(!rest.length)other.append(el('p','detail-note','没有。'));
 for(const f of rest){const row=find(f);for(const u of f.uids.slice(0,1))row.append(freezeBtn(u));other.append(row);}box.append(other);
 const fz=el('details','sug-group');fz.append(el('summary','',`已冻结 · ${s.frozen.length} 人`));
 if(!s.frozen.length)fz.append(el('p','detail-note','没有被冻结的账号。'));
 for(const x of s.frozen){const w=el('div','alt-who');w.append(el('span','frozen',nm(x.uid)),el('small','',`${altDate(x.at)} · ${s.names[x.by]||x.by} · ${x.reason}`),freezeBtn(x.uid));fz.append(w);}box.append(fz);
 const lg=el('details','sug-group');lg.append(el('summary','',`操作记录 · ${s.log.length} 条`));
 for(const x of s.log)lg.append(el('p','detail-note',`${altDate(x.at)} · ${s.names[x.by]||x.by} · ${({freeze:'冻结',unfreeze:'解冻',clear:'标记已核查'})[x.action]||x.action}`+(x.uid?' '+nm(x.uid):'')+(x.action==='freeze'&&x.detail?' · '+x.detail:'')));
 box.append(lg);}

export function openMarket(){
 if(owner!==mgrToken())resetAccount();
 syncMarketSection();loadMarket();
 loadAlt();
}
function refreshVisibleMarket(){if(active()&&!document.hidden&&!pending)loadMarket();}
setInterval(refreshVisibleMarket,30000);
document.addEventListener('visibilitychange',refreshVisibleMarket);
