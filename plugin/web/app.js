'use strict';
const $=id=>document.getElementById(id);
const gid=location.pathname.match(/\/g\/(\d+)/)?.[1]||'';
// one login for the whole site: the group link and the manager session live in localStorage, shared by every page and tab
const keep={get(k){try{return localStorage.getItem(k)||'';}catch(e){return '';}},set(k,v){try{v?localStorage.setItem(k,v):localStorage.removeItem(k);}catch(e){}}};
let token=location.hash.slice(1)||sessionStorage.getItem('league:'+gid)||keep.get('league:'+gid)||keep.get('cs-draw-group:'+gid)||'';
if(token&&gid){sessionStorage.setItem('league:'+gid,token);keep.set('league:'+gid,token);}
let data=null,tab='members',detailState=null,boardRequest=null,playerCatalog=null;
let cardCache={};
const codex={cards:null,meta:null,posZh:{},tiers:{},tier:'',pos:'',q:'',owned:false,stopped:false,pending:null,serial:0,revision:null,inited:false,key:''};
const radarMeta=()=>data?.mod_radar||codex.meta;
function cardOf(pid){return data?.players?.[pid]||cardCache[pid];}
const roles=['IGL','AWPer','Entry','Lurker','Support'];
const axes=[['kills','击杀'],['damage','伤害'],['first_kills','首杀'],['assists','助攻'],['trade_kills','补枪'],['survival','生存']];
const fmt=n=>Number(n).toLocaleString('zh-CN',{maximumFractionDigits:2});
const cash=n=>n>=10000?fmt(n/10000)+'万':fmt(n);
function el(tag,cls,text){const n=document.createElement(tag);if(cls)n.className=cls;if(text!==undefined)n.textContent=String(text);return n;}
function button(label,fn,cls='outline'){const b=el('button',cls,label);b.type='button';b.addEventListener('click',fn);return b;}
function img(src,cls,alt){const n=el('img',cls);n.src=src;n.alt=alt;n.loading='lazy';n.referrerPolicy='no-referrer';return n;}
function name(uid){const m=data?.members.find(x=>x.uid===uid);return m?(m.team?.name||m.card||m.nickname):'QQ '+uid;}
// custom team emblem (emblem.js); managers without one get a stable automatic emblem
function emblemOf(uid,size=48){const m=data?.members.find(x=>x.uid===uid);return window.CSEmblem?CSEmblem.render(m?.team,uid,m?(m.card||m.nickname):uid,size):el('span');}
function teamBadge(member,size){const box=el('div','team-emblem');box.append(emblemOf(member.uid,size),img(member.avatar,'avatar mini',member.card||member.nickname));return box;}
function toast(text){$('toast').textContent=text;$('toast').classList.add('show');clearTimeout(toast.timer);toast.timer=setTimeout(()=>$('toast').classList.remove('show'),3000);}
async function copy(text){try{await navigator.clipboard.writeText(text);toast('已复制，请粘贴到本 QQ 群发送');}catch{toast('无法访问剪贴板，请手动复制：'+text);}}
function svgNode(tag,attrs,text){const n=document.createElementNS('http://www.w3.org/2000/svg',tag);for(const [k,v]of Object.entries(attrs))n.setAttribute(k,String(v));if(text!==undefined)n.textContent=text;return n;}
function radarChart(values,opts={}){
 // opts: axes [[key,label]], max (100 = percentiles), compare (outline values), sub (key=>text under the label)
 const ax=opts.axes||axes,max=opts.max||100,n=ax.length,R=96;
 const svg=svgNode('svg',{viewBox:'0 0 360 315',class:'radar',role:'img','aria-label':n+'维雷达图'});
 const point=(i,r)=>[180+Math.cos(-Math.PI/2+i*2*Math.PI/n)*r,151+Math.sin(-Math.PI/2+i*2*Math.PI/n)*r];
 const clamp=v=>Math.max(0,Math.min(max,Number(v)||0))/max;
 for(const f of [.25,.5,.75,1])svg.append(svgNode('polygon',{points:ax.map((_,i)=>point(i,R*f).join(',')).join(' '),fill:'none',stroke:'#344454','stroke-width':'1'}));
 ax.forEach((_,i)=>{const p=point(i,R);svg.append(svgNode('line',{x1:180,y1:151,x2:p[0],y2:p[1],stroke:'#344454'}));});
 if(opts.compare)svg.append(svgNode('polygon',{points:ax.map(([k],i)=>point(i,R*clamp(opts.compare[k])).join(',')).join(' '),fill:'none',stroke:'#d0ad5f','stroke-width':1.5,'stroke-dasharray':'4 3'}));
 if(values){const points=ax.map(([k],i)=>point(i,R*clamp(values[k])));svg.append(svgNode('polygon',{points:points.map(p=>p.join(',')).join(' '),fill:'#76d7d1','fill-opacity':'.15',stroke:'#76d7d1','stroke-width':2}));points.forEach(p=>svg.append(svgNode('circle',{cx:p[0],cy:p[1],r:3,fill:'#eac06b'})));}
 ax.forEach(([k,label],i)=>{const p=point(i,128);svg.append(svgNode('text',{x:p[0],y:p[1]-3,'text-anchor':'middle',fill:'#dfe9f4','font-size':12},label));svg.append(svgNode('text',{x:p[0],y:p[1]+14,'text-anchor':'middle',fill:'#76d7d1','font-size':10},values?(opts.sub?opts.sub(k):'P'+Math.round(values[k]||0)):'—'));});
 return svg;
}
const modAxes=()=>(radarMeta()?.dimensions||[]).map(d=>[d.key,d.label]);
const modSource=()=>radarMeta()?.source||'iamgri mod 4.1.1 选手数据库';
function stars(v,label='mod RoleStars 总评'){const box=el('span','mod-stars');box.title=label+' '+v.toFixed(2)+' / 5';for(let i=0;i<5;i++){const s=el('i');s.style.setProperty('--fill',Math.max(0,Math.min(1,v-i))*100+'%');box.append(s);}box.append(el('b','',v.toFixed(2)));return box;}
function attributeBars(attrs,meta=radarMeta()){
 const zh=meta?.attr_zh||{},groups=meta?.attr_groups||[['属性',Object.keys(attrs)]],box=el('div','attr-groups');
 for(const [title,names]of groups){const g=el('div','attr-group');g.append(el('small','',title));for(const k of names){const v=Number(attrs[k]??0),row=el('div','attr-row'),bar=el('span','attr-bar'),fill=el('i');fill.style.width=(v/20*100)+'%';fill.className=v>=17?'hi':v>=14?'mid':v>=10?'lo':'weak';bar.append(fill);row.append(el('span','',zh[k]||k),bar,el('b','',v.toFixed(0)));g.append(row);}box.append(g);}
 return box;
}
function lineupAverage(member,kind='stats'){const keys=kind==='mod'?modAxes():axes;const rows=Object.values(member.lineup).map(id=>kind==='mod'?data.players[id]?.mod_rating?.dims:data.players[id]?.radar?.percentiles).filter(Boolean);return rows.length?Object.fromEntries(keys.map(([k])=>[k,rows.reduce((s,r)=>s+r[k],0)/rows.length])):null;}
const TIER_ZH={L:'传说'};
function tierTag(pid){const t=data?.economy?.tiers?.[pid]||codex.tiers[pid];return t?'【'+(TIER_ZH[t]||t)+'】':'';}
// legend (peak-era) cards: chip, link to the present-day card; photo licence credit (CC BY / BY-SA needs attribution)
function legendChip(p){return p.pool==='legend'?el('span','chip legend','传说 · 巅峰 '+(p.era||'')):null;}
function cardExtras(p,backUid){const box=el('div','card-extras');
 if(p.pool==='legend'&&p.person)box.append(button('查看现役卡 '+(cardOf(p.person)?.name||codex.cards?.find(c=>c.id===p.person)?.name||''),()=>openCard(p.person,backUid)));
 if(p.photo_credit){const c=el('p','detail-note photo-credit','照片：'+p.photo_credit);if(/^https:\/\/commons\.wikimedia\.org\//.test(p.photo_source||'')){const a=el('a','',' 来源 ↗');a.href=p.photo_source;a.target='_blank';a.rel='noopener noreferrer';c.append(a);}box.append(c);}
 if(p.override)box.append(el('p','detail-note adjusted-note','管理员已调整：'+diffText(p.override)+(p.override.updated?'（'+dateTxt(p.override.updated)+'）':'')));
 if(gid&&token&&p.mod_rating!==undefined)box.append(button('提建议（评级 / 面板）',()=>openSuggestForm(p.id),'outline sug-open'));
 return box.childNodes.length?box:null;}
let poolSet=[null,null];function inPool(pid){const p=data?.economy?.draw_pool;if(!Array.isArray(p))return true;if(poolSet[0]!==p)poolSet=[p,new Set(p)];return poolSet[1].has(pid);}
const STOP_NOTE='已移出抽卡池：抽不到了，以前抽到的卡照常可上阵、交易和分解。';
const TOUR_STATUS={signup:'即将开赛',running:'进行中',finished:'已结束',scheduled:'未开放'};
const TOUR_FMT={se:'单败淘汰',qual:'单败 · 满阵容超过 32 人时举行，决出 4 个周赛席位',gsl:'GSL 双败小组赛 → 单败淘汰',swiss:'瑞士轮 3 胜/3 负 → 8 强单败'};
const WEEK=['周日','周一','周二','周三','周四','周五','周六'];
function tourTeam(t){return t?(t.uid?'★ '+name(t.uid):t.name):'?';}
function tierBadge(tier){return el('span','tier-badge tier-'+String(tier).toLowerCase(),tier);}
// Tournament times are Beijing time (no DST): shift by +8 h and read the UTC fields.
function cst(ts){return new Date((ts+28800)*1000);}
function md(ts){const d=cst(ts);return `${d.getUTCMonth()+1}月${d.getUTCDate()}日`;}
function hm(ts){const d=cst(ts);return String(d.getUTCHours()).padStart(2,'0')+':'+String(d.getUTCMinutes()).padStart(2,'0');}
function dayNo(ts){return Math.floor((ts+28800)/86400);}
function dayKey(ts){return dayNo(ts);}
function dayLabel(ts){const diff=dayNo(ts)-dayNo(Date.now()/1000),w=WEEK[cst(ts).getUTCDay()];const rel=diff===0?'今天':diff===1?'明天':diff===2?'后天':diff===-1?'昨天':w;return [rel,md(ts)+(diff>=-1&&diff<=2?' · '+w:'')];}


function placeText(pl){return pl[0]===pl[1]?String(pl[0]):pl[0]+'–'+pl[1];}
const signedPoints=n=>(n>0?'+':'')+Number(n).toFixed(2);
function tourPlaces(t){return Object.entries(t.place||{}).sort((a,b)=>a[1][0]-b[1][0]||((t.teams[a[0]]?.seed??99)-(t.teams[b[0]]?.seed??99)));}
// ---- 赛事: 5E-style match centre (赛程 / 赛果 / 积分榜), rows grouped by day
let tourView='sched', myResultUid='';

async function setResultScope(mine){
 if(!mine){myResultUid='';renderTourneys();return;}
 if(!CSLogin.require('登录后可以查看自己的赛事对局。'))return;
 const session=CSLogin.token(), me=CSLogin.me()||await CSLogin.ready();
 if(session!==CSLogin.token()||tourView!=='results')return;
 if(!me?.uid){toast('未能读取经理身份，请重试。');return;}
 myResultUid=String(me.uid);renderTourneys();
}
addEventListener('cs-login',e=>{
 if(myResultUid&&String(e.detail?.uid||'')!==myResultUid)myResultUid='';
 if(tab==='tourneys'&&data)renderTourneys();
});
function tourMeta(t){const k=data.tourneys.kinds?.[t.kind]||{};const prize=t.prize??k.prize,fmt=t.format||k.fmt;
 if(t.kind==='fixture')return '当晚未打主队正赛的满阵队 · 同档 BO3 · 完赛奖 12 万';
 if(t.circuit){
  const details={daily:'公开档 · 真人前二获次日挑战赛门票',challenger:t.awards_weekly_seats?'挑战档 · 本场发放 2 个周赛席位':'挑战档 · 四队双败进淘汰赛',elite:'直邀档 · 四队双败进淘汰赛',weekly:'16/32 队 · 前四获 Major 优先席位',qualifier:'周赛报名超过 32 队时举行 · 2 个周赛席位',major:'三胜瑞士轮 → 八强单败'};
  const label=t.status==='signup'?(t.auto_fill?' · 按当前手动报名估算奖池 ':' · 预计奖池 '):' · 奖池 ';
  return (details[t.kind]||'')+(t.weekly_applicants!=null?' · 周赛已报名 '+t.weekly_applicants+' 队':'')+(prize?label+cash(prize):k.per_team?' · 每支真人计入奖池 '+cash(k.per_team):'');
 }
 if(fmt==='daily_swiss_3w'&&['scheduled','signup'].includes(t.status))return `限 ${t.signup_cap} 队 · 三胜晋级单败，三负淘汰`;
 if(fmt==='daily_swiss_3w')return `${t.size} 队 · 三胜晋级${t.playoff_size?'（'+t.playoff_size+' 队）':''} · 单败淘汰 · 奖池 ${cash(prize)}`;
 const format=fmt==='daily_swiss'?`${t.swiss_rounds} 轮瑞士 → ${t.playoff_size} 强单败`:TOUR_FMT[fmt]||'';
 return `${t.size||k.size} 队 · ${format}${prize?' · 奖池 '+cash(prize):' · 前 4 名群友获周赛席位'}`;}
function openSeries(mid,choice){window.CSMatchOpen?.(mid,choice||'');}
const academyCupClock = new Intl.DateTimeFormat('zh-CN', {timeZone:'Asia/Shanghai', month:'long', day:'numeric', hour:'2-digit', minute:'2-digit', hour12:false});
let academyCupBusy = false, academyCupPrevious = '';

function cupPlace(lo, hi){ return '第 ' + (lo === hi ? lo : lo + '–' + hi) + ' 名'; }

function renderAcademyCup(board){
 const box = $('academyCupEvents');
 const expanded = new Map([...box.querySelectorAll('details[data-cup-key]')].map(node => [node.dataset.cupKey, node.open]));
 const focused = document.activeElement;
 const focusKey = box.contains(focused) && focused.matches('summary') ? focused.parentElement.dataset.cupKey : null;
 const content = document.createDocumentFragment();
 const makeDetails = (key, cls, open = false) => {
  const details = el('details', cls);
  details.dataset.cupKey = key;
  details.open = expanded.get(key) ?? open;
  return details;
 };
 const time = ts => academyCupClock.format(ts * 1000);
 const upcoming = el('section', 'cup-upcoming');
 const kickoff = el('div', 'cup-kickoff');
 kickoff.append(el('h3', '', '下届赛程'), el('strong', '', time(board.next)));
 const preview = board.preview;
 const field = preview.size ? `${preview.eligible} 支群友战队符合条件 · 预计 ${preview.size} 队` : '当前暂无符合条件的青训队';
 kickoff.append(el('p', '', field));
 if(preview.size) kickoff.append(el('p', 'cup-pool', '预计奖池 ' + cash(preview.prize)));
 kickoff.append(el('small', '', '满 5 名且符合等级限制时自动参赛，开赛时确认名单。'));
 const rewards = el('div', 'cup-rewards');
 const prizes = el('dl', 'cup-prizes');
 for(const [lo, hi, amount] of preview.prize_bands){
  const prize = el('div');
  prize.append(el('dt', '', cupPlace(lo, hi)), el('dd', '', cash(amount)));
  prizes.append(prize);
 }
 rewards.append(el('h3', '', '每队名次奖金'), prizes);
 upcoming.append(kickoff, rewards);
 content.append(upcoming);

 for(const [status, title] of [['running', '正在进行'], ['finished', '最近赛果']]){
  const events = board.events.filter(event => event.status === status);
  if(!events.length && status === 'running') continue;
  content.append(el('h3', 'tour-section-title', title));
  if(!events.length) content.append(el('p', 'detail-note', '本群暂无已完赛的青训杯。'));
  events.forEach((event, index) => {
   const running = status === 'running';
   const detail = makeDetails('event-' + event.id, 'cup-event ev-group' + (running ? ' live' : ''), running || index === 0);
   const header = el('summary', 'cup-event-head ev-head');
   const pending = event.rounds.find(round => round.pending);
   const stage = running ? (pending?.label || '进行中') : '已完赛';
   header.append(evEvent({tier:'青训', name:event.name, id:event.id}, time(event.start) + ' · ' + stage));
   const facts = el('div', 'cup-facts');
   const humanCount = event.teams.filter(team => team.human).length;
   facts.append(el('span', '', `${event.size} 队 · 群友 ${humanCount}`));
   if(event.prize != null) facts.append(el('strong', 'cup-pool', '奖池 ' + cash(event.prize)));
   header.append(facts);
   if(event.champion) header.append(el('strong', 'cup-champion', '冠军 · ' + event.champion));
   detail.append(header);

   const body = el('div', 'cup-event-body');
   const bracket = el('div', 'cup-bracket');
   bracket.append(el('h4', '', '分轮对阵'));
   if(!event.rounds.length) bracket.append(el('p', 'detail-note', '等待首轮对阵。'));
   [...event.rounds].reverse().forEach((round, i) => {
    const group = makeDetails(`round-${event.id}-${event.rounds.length - i}`, 'cup-round', i === 0);
    const caption = el('summary');
    caption.append(el('strong', '', round.label), el('small', '', round.pending ? '进行中' : `${round.matches.length} 场`));
    group.append(caption);
    for(const match of round.matches){
     const row = el('div', 'cup-pair');
     const home = el('span', match.winner === 0 ? 'cup-winner' : '', match.home);
     const away = el('span', match.winner === 1 ? 'cup-winner' : '', match.away);
     const score = el('div', 'cup-score');
     score.append(el('b', '', round.pending ? 'VS' : match.score.join(' : ')), el('small', '', 'BO' + match.best_of));
     row.append(home, score, away);
     group.append(row);
    }
    bracket.append(group);
   });

   const entrants = el('div', 'cup-entrants');
   const standings = running ? [...event.teams].sort((a,b) => Number(b.human) - Number(a.human)) : event.teams;
   entrants.append(el('h4', '', running ? '参赛名单' : '最终名次'));
   if(event.paid != null) entrants.append(el('p', 'cup-total', '群友实发奖金 ' + cash(event.paid)));
   const appendTeams = (parent, teams) => {
    const list = el('ul', 'cup-team-list');
    for(const team of teams){
     const row = el('li', 'cup-team');
     if(team.place) row.append(el('small', 'cup-place', cupPlace(...team.place)));
     row.append(el('span', 'cup-team-name', team.name));
     if(team.prize != null) row.append(el('strong', 'cup-pool', cash(team.prize)));
     else if(!team.human) row.append(el('small', 'cup-ai', '职业队'));
     list.append(row);
    }
    parent.append(list);
   };
   appendTeams(entrants, standings.slice(0, 4));
   if(standings.length > 4){
    const more = makeDetails('teams-' + event.id, 'cup-more');
    more.append(el('summary', '', `其余 ${standings.length - 4} 队`));
    appendTeams(more, standings.slice(4));
    entrants.append(more);
   }
   body.append(bracket, entrants);
   detail.append(body);
   content.append(detail);
  });
 }
 box.replaceChildren(content);
 if(focusKey) [...box.querySelectorAll('details[data-cup-key]')].find(node => node.dataset.cupKey === focusKey)?.firstElementChild.focus({preventScroll:true});
}

async function loadAcademyCup(){
 if(tab !== 'academy-cup' || !gid || !token || academyCupBusy) return;
 academyCupBusy = true;
 const notice = $('academyCupStatus');
 if(!academyCupPrevious){ notice.textContent = '正在加载赛况…'; notice.hidden = false; }
 try {
  const response = await fetch('/cs-league/academy-cup/' + gid, {headers:{Authorization:'Bearer ' + token}, cache:'no-store'});
  if(!response.ok) throw new Error(response.status === 401 ? '请从本群联赛链接进入。' : '暂时无法获取赛况，请点刷新重试。');
  const board = await response.json(), latest = JSON.stringify(board);
  if(latest !== academyCupPrevious){ renderAcademyCup(board); academyCupPrevious = latest; }
  notice.hidden = true;
 } catch(error){
  notice.textContent = error instanceof TypeError ? '无法连接服务器，请点刷新重试。' : error.message;
  notice.hidden = false;
 } finally { academyCupBusy = false; }
}

$('academyCupRefresh').addEventListener('click', loadAcademyCup);
$('refresh').addEventListener('click', loadAcademyCup);
setInterval(() => { if(!document.hidden) loadAcademyCup(); }, 30000);
document.addEventListener('visibilitychange', () => { if(!document.hidden) loadAcademyCup(); });

function evDay(ts){const [rel,date]=dayLabel(ts);const h=el('div','ev-day');h.append(el('strong','',rel),el('span','',date));return h;}
function evEvent(t,round){const box=el('div','ev-event');box.append(tierBadge(t.tier));const txt=el('div');txt.append(el('strong','',t.name+(t.id?' #'+t.id:'')),el('small','',round||''));box.append(txt);return box;}
// Tournament results retain the format they were played under.
function evMatchRow(t,round,m,pending){
 const bestOf=m.best_of||3;
 const a=t.teams[m.a],b=t.teams[m.b],mine=!!(a?.uid||b?.uid);
 const row=el('div','ev-row ev-match'+(mine?' mine':'')+(m.mid?' replay':'')+(pending?' pending':''));if(m.mid)row.dataset.mid=m.mid;
 const time=el('div','ev-time');time.append(el('strong','',pending?'LIVE':hm(t.start)),el('small','',md(t.start)));
 time.append(el('small','ev-compact-format','BO'+bestOf));
 const teams=el('div','ev-teams'),series=el('div','ev-series');
 for(const [side,team] of [[0,a],[1,b]]){const cls=m.winner===[m.a,m.b][side]?' win':m.winner!=null?' lose':'';
  const r=el('div','ev-team'+cls+(team?.uid?' human':''));r.append(team?.uid?(()=>{const w=el('i','ev-mark emb');w.append(emblemOf(team.uid,22));return w;})():el('i','ev-mark',(team?.name||'?').slice(0,1).toUpperCase()),el('span','',team?(team.uid?name(team.uid):team.name):'?'));teams.append(r);
  if(team?.uid&&m.points_delta){
   const delta=el('small','ev-points',signedPoints(m.points_delta[side])+'分');
   delta.title='本场交手调整'+(m.vrs_before?' · 重放至本场时 '+m.vrs_before[side].toFixed(2)+' 分':'');
   r.append(delta);
  }
  series.append(el('strong',cls.trim(),pending?'-':(m.score?.[side]??'-')));}
 const maps=el('div','ev-maps');
 for(let i=0;i<bestOf;i++){const x=(m.maps||[])[i],cell=el(x&&m.mid?'button':'div','ev-map'+(x?'':' none'));
  if(x){const w=x.score[0]>x.score[1]?0:1;cell.append(el('small','',x.name));for(const s of [0,1])cell.append(el('b',s===w?'win':'',x.score[s]));
   if(m.mid){cell.type='button';cell.title=x.name+' · 查看这张图的 3D 回放';cell.addEventListener('click',e=>{e.stopPropagation();openSeries(m.mid,i+':'+(x.score[0]+x.score[1]));});}}
  else{cell.append(el('small','','—'),el('b','','–'),el('b','','–'));}
  maps.append(cell);}
 const act=el('div','ev-act');
 if(m.mid)act.append(button('3D 回放',()=>openSeries(m.mid),'ev-btn'));else act.append(el('span','ev-btn ghost',pending?'模拟中':'—'));
 row.append(time,el('div','ev-bo','BO'+bestOf),teams,series,maps,act,evEvent(t,round+(m.mvp?' · MVP '+m.mvp:'')));
 if(m.mid){row.tabIndex=0;row.setAttribute('role','button');row.addEventListener('click',()=>openSeries(m.mid));row.addEventListener('keydown',e=>{if(e.target===row&&(e.key==='Enter'||e.key===' ')){e.preventDefault();openSeries(m.mid);}});}
 return row;}
// a tournament on the calendar (sign-up / scheduled / running)
const entryPending=new Set();
async function changeDailyEntry(t,joined){
 if(!CSLogin.require('请先登录经理账号报名。')||entryPending.has(t.id))return;
 const session=CSLogin.token();entryPending.add(t.id);renderTourneys();
 try{
  const r=await fetch('/cs-league/daily-entry/'+gid,{method:'POST',headers:{Authorization:'Bearer '+token,'X-Manager-Token':session,'Content-Type':'application/json'},body:JSON.stringify({id:t.id,action:joined?'leave':'join'})});
  if(r.status===401){if(session===CSLogin.token())CSLogin.expired();return;}
  if(!r.ok)throw new Error(await r.text());
  const result=await r.json();if(session===CSLogin.token())toast(result.msg);
 }catch(error){toast(error.message||'报名请求失败。');}
 finally{await refresh(true);entryPending.delete(t.id);if(tab==='tourneys'&&data)renderTourneys();}
}
function evEventRow(t){
 const row=el('div','ev-row ev-sched status-'+t.status);const time=el('div','ev-time');time.append(el('strong','',hm(t.start)),el('small','',md(t.start)));
 const info=el('div','ev-info');const title=el('div','ev-title');title.append(tierBadge(t.tier),el('strong','',t.name));if(t.id)title.append(el('small','','#'+t.id));info.append(title,el('p','',tourMeta(t)));
 if(t.kind==='fixture'){
  const side=el('div','ev-side'),uid=window.CSLogin?.me()?.uid,skipped=uid&&t.withdrawn?.includes(String(uid));
  side.append(el('small','',skipped?'本晚已跳过':'自动配对'));
  if(t.status==='signup'&&uid&&t.start*1000>Date.now()){
   const b=button(skipped?'恢复参加':'跳过本晚对阵',()=>changeDailyEntry(t,!skipped),'ev-btn');b.disabled=entryPending.has(t.id);side.append(b);
  }
  row.append(time,info,side);return row;
 }
 const manual=t.manual||t.format==='daily_swiss_3w';
 if(t.status==='signup'&&manual)info.append(el('p','ev-entries',`已报名 ${t.entries.length}${t.signup_cap?'/'+t.signup_cap:''} 队`+(t.entries.length?' · '+t.entries.slice(0,12).map(name).join('、')+(t.entries.length>12?' 等':''):'')));
 else if(t.status==='signup')info.append(el('p','ev-entries',t.entries.length?'满阵容自动参赛 '+t.entries.length+' 人：'+t.entries.slice(0,12).map(name).join('、')+(t.entries.length>12?' 等':'')+'，空位由真实战队补齐':'暂无五人满阵容的群友，空位由真实战队补齐'));
 const side=el('div','ev-side');side.append(el('span','status-pill '+t.status,TOUR_STATUS[t.status]||t.status));
 if(t.status==='signup'&&manual){
  const joined=t.entries.includes(String(window.CSLogin?.me()?.uid||'')),full=t.signup_cap!=null&&t.entries.length>=t.signup_cap,closed=t.start*1000<=Date.now();
  const label=closed?'已截止':joined?'取消报名':full?'报名已满':'报名'+(data.tourneys.kinds?.[t.kind]?.name||t.name.split(' ')[0]);
  if(joined)side.append(el('small','','你已报名'));
  const b=button(label,()=>changeDailyEntry(t,joined),'ev-btn');b.disabled=closed||(!joined&&full)||entryPending.has(t.id);side.append(b);
  if(t.auto_fill){
   info.append(el('small','','开赛时按档位和门票自动补位，奖池按实际真人队数结算。'));
   const me=window.CSLogin?.me()?.uid;
   if(!joined&&me&&t.withdrawn?.includes(String(me)))side.append(el('small','','本届已退出'));
   else if(!joined&&me&&!closed){const skip=button('本届不参加',()=>changeDailyEntry(t,true),'ev-btn');skip.disabled=entryPending.has(t.id);side.append(skip);}
  }
 }else if(t.status==='signup')side.append(el('small','','满阵容自动参赛'));
 else if(t.status==='scheduled')side.append(el('small','',`${md(t.opens)} ${hm(t.opens)} ${manual?'开放报名':'公布参赛名单'}`));
 else if(t.status==='running')side.append(el('small','',t.pending?.label||t.rounds.at(-1)?.label||'即将开赛'));
 row.append(time,info,side);return row;}
function evResultHead(t,uid=''){
 const head=el('div','ev-head');head.append(evEvent(t,`${md(t.start)} ${hm(t.start)} · ${tourMeta(t)}`));
 if(t.kind==='fixture')return head;
 const places=tourPlaces(t),pod=el('div','ev-podium');
 if(uid){const place=places.find(([i])=>String(t.teams[i]?.uid||'')===uid);if(place)head.append(el('p','ev-humans',place[1][1]===1?'我的名次 · 冠军':'我的名次 · 第 '+placeText(place[1])+' 名'));}
 else{
  places.slice(0,3).forEach(([i,pl],n)=>{const team=t.teams[i],p=el('span','ev-place p'+(n+1)+(team?.uid?' mine':''));p.append(el('b','',pl[1]===1?'冠军':placeText(pl)),el('span','',team?.name||tourTeam(team)));pod.append(p);});
  if(places.length)head.append(pod);
  const humans=places.filter(([i])=>t.teams[i]?.uid);if(humans.length)head.append(el('p','ev-humans','群友成绩：'+humans.map(([i,pl])=>(t.teams[i].name||name(t.teams[i].uid))+' 第 '+placeText(pl)+' 名').join('，')));
 }
 const recipients=(t.seats||[]).map(i=>t.teams[i]).filter(team=>team?.uid&&(!uid||String(team.uid)===uid));
 if(t.seat_target&&recipients.length){
  const dest=data.tourneys.kinds?.[t.seat_target]?.name||({challenger:'挑战赛',weekly:'周赛',major:'群 Major'})[t.seat_target];
  const when=t.seat_start?` · ${md(t.seat_start)} ${hm(t.seat_start)}`:'';
  const confirm=t.seat_start>Date.now()/1000?' · 可在赛程中优先报名':'';
  head.append(el('p','ev-humans',`${uid?'我的门票':recipients.map(team=>team.name||name(team.uid)).join('、')} → ${dest}${when}${confirm}`));
 }
 head.append(button('本届选手榜',()=>{tourView='players';renderTourneys(t.id);},'ev-btn'));
 return head;}
function evTableHead(){const h=el('div','ev-row ev-th');for(const [c,t] of [['ev-time','时间'],['ev-bo','赛制'],['ev-teams','对阵'],['ev-series','比分'],['ev-maps','各图比分 · 点击看回放'],['ev-act',''],['ev-event','赛事']])h.append(el('span',c,t));return h;}
// ---- 赛程: full match structure of not-yet-started events (pairings are only drawn at the start, by power seed;
//      empty slots get real teams), mirroring tournaments.py: rounds published every ROUND_GAP (5 min) after the start.
const ROUND_GAP=300,planOpen={};
function bracketOrder(n){let o=[1];while(o.length<n){const m=o.length*2;o=o.flatMap(s=>[s,m+1-s]);}return o.map(s=>s-1);}
function seedPairs(n){const o=bracketOrder(n);const out=[];for(let i=0;i<o.length;i+=2)out.push(['种子 #'+(o[i]+1),'种子 #'+(o[i+1]+1)]);return out;}
function winnersOf(prev,n){const out=[];for(let i=0;i<n;i++)out.push([`${prev} 第${i*2+1}场胜者`,`${prev} 第${i*2+2}场胜者`]);return out;}
function tourneyPlan(fmt,size,cut,swissRounds){
 const NG=size>=32?8:4,G=Array.from({length:NG},(_,g)=>[g,2*NG-1-g,2*NG+g,4*NG-1-g]),gn='ABCDEFGH',s=i=>'种子 #'+(i+1);
 const ko=pre=>[['八强',pre],['半决赛',winnersOf('八强',2)],['决赛',winnersOf('半决赛',1)]];
 if(fmt==='daily_swiss'){
  const rounds=Array.from({length:swissRounds},(_,i)=>[`瑞士轮 第 ${i+1} 轮`,[],Math.floor(size/2)]);
  let pairs=seedPairs(cut).map(pair=>pair.map(seed=>seed.replace('种子 #','瑞士轮第 ')+' 名'));
  for(let n=cut;n>1;n/=2){
   const label={16:'16 强',8:'八强',4:'半决赛',2:'决赛'}[n];
   rounds.push([label,pairs]);
   pairs=winnersOf(label,n/4);
  }
  return rounds;
 }
 if(fmt==='se'){
  const rounds=[];
  let pairs=seedPairs(size);
  for(let teams=size;teams>8;teams/=2){
   const label=teams+' 强';
   rounds.push([label,pairs]);
   pairs=winnersOf(label,teams/4);
  }
  return [...rounds,...ko(pairs)];
 }
 if(fmt==='qual'){const out=[];let m=size>=32?32:size>=16?16:8,prev='';while(m>4){out.push(['预选赛 '+m+' 进 '+m/2,prev?winnersOf(prev,m/2):seedPairs(m)]);prev=m+' 进 '+m/2;m/=2;}return out;}
 if(fmt==='gsl')return [['小组赛 首轮',G.flatMap((g,i)=>[[gn[i]+'组 '+s(g[0]),gn[i]+'组 '+s(g[3])],[gn[i]+'组 '+s(g[1]),gn[i]+'组 '+s(g[2])]])],
  ['小组赛 胜者组/败者组',G.flatMap((g,i)=>[[gn[i]+'组 首轮胜者',gn[i]+'组 首轮胜者'],[gn[i]+'组 首轮败者',gn[i]+'组 首轮败者']])],
  ['小组赛 决胜局',G.map((g,i)=>[gn[i]+'组 胜者组败者',gn[i]+'组 败者组胜者'])],
  ...(NG===8?[['16 强',Array.from({length:8},()=>['小组出线','小组出线'])],...ko(winnersOf('16 强',4))]:ko(Array.from({length:4},()=>['小组出线','小组出线'])))];
 if(fmt==='swiss'){const pool=(rec,n)=>Array.from({length:n},()=>[rec+' 战绩队伍',rec+' 战绩队伍']);
  return [['瑞士轮 第 1 轮',Array.from({length:8},(_,i)=>[s(i),s(15-i)])],['瑞士轮 第 2 轮',[...pool('1-0',4),...pool('0-1',4)]],
   ['瑞士轮 第 3 轮',[...pool('2-0',2),...pool('1-1',4),...pool('0-2',2)]],['瑞士轮 第 4 轮',[...pool('2-1',3),...pool('1-2',3)]],
   ['瑞士轮 第 5 轮',pool('2-2',3)],...ko(Array.from({length:4},()=>['3 胜晋级','3 胜晋级']))];}
 return [];
}
function evPlanRow(t,label,pair,idx,at){
 const row=el('div','ev-row ev-match tbd');const time=el('div','ev-time');time.append(el('strong','',hm(at)),el('small','',md(at)));
 const teams=el('div','ev-teams'),series=el('div','ev-series');
 for(const side of pair){const r=el('div','ev-team');r.append(el('i','ev-mark','?'),el('span','',side));teams.append(r);series.append(el('strong','','-'));}
 const bestOf=label==='决赛'?5:3;
 time.append(el('small','ev-compact-format','BO'+bestOf));
 const maps=el('div','ev-maps');for(let i=0;i<bestOf;i++){const c=el('div','ev-map none');c.append(el('small','','MAP '+(i+1)),el('b','','–'),el('b','','–'));maps.append(c);}
 const act=el('div','ev-act');act.append(el('span','ev-btn ghost','未开赛'));
 row.append(time,el('div','ev-bo','BO'+bestOf),teams,series,maps,act,evEvent(t,`${label} · 第 ${idx+1} 场`));return row;}
function evPlan(t,open){
 if(t.kind==='fixture')return null;
 const kind=data.tourneys.kinds?.[t.kind],fmt=t.format||kind?.fmt,size=t.size||kind?.size;
 if(t.circuit&&['scheduled','signup'].includes(t.status)){
  const notes={daily:'新队和近期群 VRS 后半区可报名，暂定分也参与分档。四队一组，两胜出线、两负结束。真人前二获次日挑战赛门票，个人最近四次公开杯两冠升档。',challenger:'挑战档和持本届门票的满阵主队可参赛。四队一组，两胜出线。周二、周四场各发两个周赛席位。',elite:'每周按近期群 VRS 分档，前四分之一进入直邀档。手动报名优先，开赛时同档满阵主队自动补位。四队一组，两胜出线，冠军决赛 BO5。',qualifier:'先报名周赛。周赛报名超过 32 队时开预选，空位从已报周赛且尚无席位的满阵主队中补。',weekly:'手动报名超过 32 队时按原席位规则入围。落选主队可按档位自动补入当晚分档杯。',major:'16 队瑞士轮，8 个真人席位。空位从持本届门票和高档满阵主队中补入，三胜晋级八强、三负淘汰。'};
  const det=el('details','ev-plan');det.append(el('summary','','参赛资格与赛制'),el('p','ev-note',notes[t.kind]||''));return det;
 }
 if(fmt==='daily_swiss_3w'){
  const det=el('details','ev-plan');det.append(el('summary','','瑞士轮最多 5 轮 · 单败决赛 BO5'),el('p','ev-note','三胜晋级，三负淘汰。相同战绩按对手总胜场、净胜图、赛前种子排序。对阵按实际参赛人数和每轮结果生成。'));return det;
 }
 const plan=tourneyPlan(fmt,size,t.playoff_size,t.swiss_rounds);if(!plan.length)return null;
 const total=plan.reduce((n,[,pairs,count=pairs.length])=>n+count,0),det=el('details','ev-plan'),key=t.kind+':'+t.start;det.open=planOpen[key]??open;det.addEventListener('toggle',()=>{planOpen[key]=det.open;});
 det.append(el('summary','',`对阵安排 · ${plan.length} 轮 ${total} 场 · 约 ${hm(t.start+ROUND_GAP)}–${hm(t.start+ROUND_GAP*plan.length)} 逐轮公布`));
 const daily=fmt==='daily_swiss';
 const note=daily?'满阵容自动参赛。首轮按种子配对，之后优先匹配战绩接近的队伍，避免重复交手。队数为奇数时每轮一队轮空，计 1 胜。':'开赛时按实力排种子（种子 #1 最强），梦之队五个位置齐全的群友自动参赛（席位不够时：预选/周赛资格优先，其次上一届没打上的，再按群 VRS 排名，积分相同随机），空位由真实战队补齐；对阵、队名与比分在开赛后自动替换为实际结果。';
 det.append(el('p','ev-note',note));
 plan.forEach(([label,pairs,count=pairs.length],r)=>{const at=t.start+ROUND_GAP*(r+1),bye=daily&&r<t.swiss_rounds&&size%2?' · 1 队轮空':'';
  det.append(el('div','ev-round',`${label} · ${hm(at)} 公布 · ${count} 场${bye}`));pairs.forEach((p,i)=>det.append(evPlanRow(t,label,p,i,at)));});
 return det;}
function evSwissStandings(t,open){
 const det=el('details','ev-plan ev-swiss');det.open=open;
 const threeWins=t.format==='daily_swiss_3w';
 const final=t.rounds.length>=t.swiss_rounds;
 const qualified=t.swiss_standings.filter(r=>r.wins===3).length;
 det.append(el('summary','',threeWins?`瑞士轮排名 · 三胜晋级 ${qualified} 队 · 三负淘汰`:`瑞士轮排名 · ${Math.min(t.rounds.length,t.swiss_rounds)}/${t.swiss_rounds} 轮 · 前 ${t.playoff_size} 名晋级`));
 const scroller=el('div','ev-swiss-scroll'),table=el('table');
 const head=el('tr');for(const title of ['排名','战队','胜负',threeWins?'对手总胜场':'对手平均胜场','净胜地图','状态']){const th=el('th','',title);th.scope='col';head.append(th);}
 const thead=el('thead'),body=el('tbody');thead.append(head);table.append(thead,body);
 t.swiss_standings.forEach((r,i)=>{const inCut=threeWins?r.wins===3:i<t.playoff_size;
  const tr=el('tr',inCut?'in-cut':'');
  const status=threeWins?(inCut?'已晋级':r.losses===3?'已淘汰':'继续比赛'):final?(inCut?'晋级':'出局'):(inCut?'暂列晋级区':'');
  for(const value of [i+1,tourTeam(t.teams[r.team])+(r.bye?'（轮空）':''),`${r.wins}–${r.losses}`,threeWins?r.opponents:Number(r.opponents).toFixed(2),r.map_diff>0?'+'+r.map_diff:r.map_diff,status])tr.append(el('td','',value));
  body.append(tr);
 });
 scroller.append(table);det.append(scroller);return det;}
function evRoundByes(parent,t,r,pending=false){
 if(r.bye!=null)parent.append(el('p','ev-note',`${r.label} · ${tourTeam(t.teams[r.bye])}轮空（${pending?'本轮计':'计'} 1 胜）`));
 if(r.playoff_byes?.length)parent.append(el('p','ev-note',`${r.label} · 首轮轮空直接进入下一轮：`+r.playoff_byes.map(i=>tourTeam(t.teams[i])).join('、')));
}
function renderTourneys(playerEventId){const box=$('tourneys'),rank=$('tourneyRanking');if(!box)return;box.replaceChildren();rank.replaceChildren();const td=data.tourneys;
 if(!td){box.append(el('p','empty','赛事数据暂不可用。'));return;}
 const live=td.list.filter(t=>t.status==='running'),done=td.list.filter(t=>t.status==='finished');
 const seg=el('div','ev-seg');
 for(const [k,label,n] of [['sched','赛程',live.length?'LIVE':''],['results','赛果',''],['players','选手榜',''],['rank','积分榜','']]){const b=button('',()=>{tourView=k;renderTourneys();},'ev-seg-btn'+(tourView===k?' selected':''));b.append(el('span','',label));if(n)b.append(el('i','',n));seg.append(b);}
 rank.append(seg);
 if(tourView==='players'){
  const ready=EventPlayers.open(box);
  if(playerEventId)ready.then(()=>{
   const field=box.querySelector('select[aria-label="赛事"]');
   if(field&&[...field.options].some(o=>o.value===String(playerEventId))&&field.value!==String(playerEventId)){
    field.value=String(playerEventId);field.dispatchEvent(new Event('change'));
   }
  });
  return;
 }
 if(tourView==='rank'){
  const grid=el('div','ev-rank-grid');
  const rb=el('section','panel ranking-panel');rb.append(el('h3','panel-title','赛事积分榜'),el('small','panel-sub','群 VRS · 近 180 天'),el('p','detail-note','按已完赛赛事的奖金、战胜对手的奖金和胜场网络确定种子分，再按时间重放每个系列赛。最近 30 天全权重，满 5 场且至少一胜进入正式榜。'));
  if(td.ranking.length){const ol=el('ol','ranking-list');td.ranking.slice(0,20).forEach((x,i)=>{const li=el('li','rank-'+(i+1));li.append(el('span','rank-no',i+1),emblemOf(x.uid,24),el('span','rank-name',name(x.uid)),el('strong','rank-pts',Number(x.points).toFixed(2)));ol.append(li);});rb.append(ol);}
  else rb.append(el('p','panel-empty','暂无达到正式排名条件的战队。'));
  if(td.provisional?.length){const d=el('details','profile-panel');d.append(el('summary','','暂定战队 · '+td.provisional.length));for(const x of td.provisional)d.append(el('p','detail-note',name(x.uid)+' · '+Number(x.points).toFixed(2)+' 分 · '+x.matches+' 场 '+x.wins+' 胜'));rb.append(d);}
  const guide=el('section','panel');guide.append(el('h3','panel-title','群赛历'),el('p','detail-note','主队完赛次日起 7 天，首发工资每天最高抵扣 40 万，再次完赛续期。三个分档杯和预选赛均分六成奖金，周赛和 Major 均分六成五，其余按真人名次发放。青训杯每天 18:30，单独结算。'));
  for(const [kind,when] of [['daily','每天 20:40'],['challenger','每天 21:00'],['elite','每天 21:20'],['qualifier','周三、周五 20:30'],['weekly','周六 20:30'],['major','隔周日 20:30']]){const k=td.kinds?.[kind];if(!k)continue;const r=el('div','cal-row');r.append(tierBadge(k.tier),el('span','cal-name',k.name),el('small','',when),el('em','','每队计入 '+cash(k.per_team)));guide.append(r);}
  grid.append(rb,guide);box.append(grid);return;}
 const list=el('div','ev-list');box.append(list);
 if(tourView==='sched'){
  if(live.length){list.append(el('h3','tour-section-title live-title','正在进行'));
   for(const t of live){const g=el('div','ev-group');
    if(t.swiss_standings?.length)g.append(evSwissStandings(t,true));g.append(evTableHead());
    if(t.pending){evRoundByes(g,t,t.pending,true);for(const p of t.pending.matches)g.append(evMatchRow(t,t.pending.label+' · 3D 模拟中',p,true));}
    for(const r of t.rounds.slice().reverse()){evRoundByes(g,t,r);for(const m of r.matches)g.append(evMatchRow(t,r.label,m));}
    if(t.swiss)g.append(el('p','ev-note','瑞士轮战绩：'+Object.entries(t.swiss).sort((a,b)=>b[1][0]-a[1][0]||a[1][1]-b[1][1]).map(([i,[w,l]])=>tourTeam(t.teams[i])+' '+w+'-'+l).join('，')));
    list.append(g);}}
  const sched=[...td.list.filter(t=>t.status==='signup'),...(td.upcoming||[])].sort((a,b)=>a.start-b.start);
  list.append(el('h3','tour-section-title','近期赛程'));
  const g=el('div','ev-group');let last='';
  const byDay=new Map();
  for(const t of sched){const key=dayKey(t.start);if(!byDay.has(key))byDay.set(key,[]);byDay.get(key).push(t);}
  for(const events of byDay.values()){
   g.append(evDay(events[0].start));
   for(const t of events){g.append(evEventRow(t));const plan=evPlan(t,t.status==='signup'||t===sched[0]);if(plan)g.append(plan);}
  }
  if(!sched.length)g.append(el('p','empty','近期没有赛程。'));list.append(g);return;}
 // 赛果
 rank.append(matchScopeButtons(Boolean(myResultUid),setResultScope));
 const all=[...live,...done].sort((a,b)=>b.start-a.start);
 let last='';
 for(const t of all){
  const owns=i=>i!=null&&String(t.teams[i]?.uid||'')===myResultUid;
  const rounds=myResultUid?t.rounds.map(r=>({...r,bye:owns(r.bye)?r.bye:null,playoff_byes:(r.playoff_byes||[]).filter(owns),matches:r.matches.filter(m=>owns(m.a)||owns(m.b))})).filter(r=>r.bye!=null||r.playoff_byes.length||r.matches.length):t.rounds;
  if(!rounds.length)continue;const key=dayKey(t.start);if(key!==last){last=key;list.append(evDay(t.start));}
  const g=el('div','ev-group'+(t.status==='running'?' live':''));if(t.status==='finished')g.append(evResultHead(t,myResultUid));else{const h=el('div','ev-head');h.append(evEvent(t,'进行中 · '+tourMeta(t)));g.append(h);}
  if(!myResultUid&&t.swiss_standings?.length)g.append(evSwissStandings(t,t.status==='running'));g.append(evTableHead());
  for(const r of rounds.slice().reverse()){evRoundByes(g,t,r);for(const m of r.matches)g.append(evMatchRow(t,r.label,m));}list.append(g);}
 if(!list.childElementCount)list.append(el('p','empty',myResultUid?'当前赛事列表里还没有你的赛果。':'还没有比赛结果。'));
}
// ---- 阵容 page (2026-11-20): photos, 战队综合评分 = average of the five players' stars at their slots (data.fit), full
//      lineups ranked first and incomplete ones below; challenge a manager from his card (same API as the 对战 tab)
const slotStars=(pid,role,m)=>{const v=PlayerTraining.slot(data.training_plans?.[pid],m?.training?.[pid],role)??data.fit?.[pid]?.[role]??data.players[pid]?.mod_rating?.stars;return typeof v==='number'?v:null;};
function teamScore(m){const v=roles.filter(r=>m.lineup[r]).map(r=>slotStars(m.lineup[r],r,m)).filter(x=>x!==null);return {n:roles.filter(r=>m.lineup[r]).length,avg:v.length?v.reduce((a,b)=>a+b,0)/v.length:0};}
function roster(member){const box=el('div','card-roster');for(const role of roles){const pid=member.lineup[role],p=data.players[pid];const row=p?button('',()=>showPlayer(pid,member.uid),'slot'):el('div','slot empty-slot');row.append(el('span','',role));
 if(p)row.append(img(p.photo,'slot-photo',p.name));
 row.append(el('span','player-name'+(data.economy?.tiers?.[pid]==='L'?' legend':''),p?tierTag(pid)+p.name:'等待选手'));
 if(p){const s=slotStars(pid,role,member);row.append(el('small','',(s!==null?'★'+s.toFixed(2)+' · ':'')+(data.economy?'日薪'+cash(data.economy.salary[data.economy.tiers[pid]||'C']):'签约')));}
 box.append(row);}
 const reserve=member.reserve,p=reserve&&data.players[reserve.pid];
 if(p){const row=button('',()=>showPlayer(reserve.pid,member.uid),'slot');row.append(el('span','','替补'),img(p.photo,'slot-photo',p.name),el('span','player-name',tierTag(reserve.pid)+p.name),el('small','',member.lineup[reserve.role]?'代打 '+reserve.role:'待命'));box.append(row);}
 const co=member.coach;if(co){const row=el('div','slot coach-slot'+(co.cid?'':' empty-slot'));row.append(el('span','','Coach'));   // 教练 (gacha_web): tier sets the starters' penalty
  if(co.cid)row.append(img('/cs-league/coach-photo/'+encodeURIComponent(co.cid),'slot-photo',co.name||''));
  const pen=Math.abs(Number(co.penalty)||0);row.append(el('span','player-name',co.cid?(co.tier?'['+co.tier+'] ':'')+(co.name||co.cid):'未上教练'),el('small','',pen?'首发属性 −'+pen:'首发属性不扣'));box.append(row);}
 return box;}
// crypto.randomUUID needs a secure context (https / localhost); getRandomValues works everywhere
const uuid=()=>crypto.randomUUID?crypto.randomUUID():Array.from(crypto.getRandomValues(new Uint8Array(16)),b=>b.toString(16).padStart(2,'0')).join('');
async function challenge(m,mode){
 if(!confirm(`向 ${name(m.uid)} 发起${mode==='ranked'?'排位赛（计 Elo 与奖金）':'友谊赛（不计分）'}？对方开启自动应战时可直接开赛。若你在本群已累计赢过对方两场，则需等待对方确认。手动邀请 5 分钟内有效。`))return;
 const ss=k=>{try{return sessionStorage.getItem(k);}catch{return null;}},a=ss('cs-start-auto:'+gid);   // same per-tab choices as the 对战 tab
 const payload={action:'create',mode,target:m.uid,...(a==='1'||a==='0'?{auto:a==='1'}:{})};
 try{const r=await fetch('/cs-league/match/'+gid+'/action',{method:'POST',headers:{'Authorization':'Bearer '+token,'X-Manager-Token':mgrToken(),'Content-Type':'application/json'},body:JSON.stringify({nonce:uuid(),payload}),cache:'no-store'});
  let d={};try{d=await r.json();}catch{}
  if(r.status===401){window.CSLogin?.expired();return;}
  if(!r.ok)throw new Error(d.error||'发起失败，请稍后再试。');
  toast(d.auto_accepted?'对方已自动应战，比赛已开始':'已发起挑战，等待对方接受');window.CSMatchOpen?.(d.id);}
 catch(e){toast(e.message);}}
function renderMetrics(){const members=data.members;const cards=members.reduce((n,m)=>n+m.inventory.reduce((s,c)=>s+c.qty,0),0);const locks=members.reduce((n,m)=>n+Object.keys(m.lineup).length,0);$('metrics').replaceChildren();for(const [label,value,unit]of [['群内经理',members.length,'人'],['库存卡片',cards,'份'],['签约上阵',locks,'位'],['开放挂牌',data.listings.length,'笔']]){const box=el('div','metric');const strong=el('strong','',value);strong.append(el('small','',unit));box.append(el('span','',label),strong);$('metrics').append(box);}$('memberCount').textContent=members.filter(m=>roles.some(r=>m.lineup[r])).length;}
function renderMembers(){
 const me=CSLogin.me()?.uid,score=new Map(data.members.map(m=>[m.uid,teamScore(m)]));
 const eligible=data.members.filter(m=>score.get(m.uid).n>0);
 const q=$('search').value.trim().toLocaleLowerCase();
 const list=q?eligible.filter(m=>[m.card,m.nickname,m.uid,m.team?.name||'',...m.inventory.map(c=>data.players[c.pid]?.name||'')].join(' ').toLocaleLowerCase().includes(q)):eligible;
 $('members').replaceChildren();$('memberEmpty').hidden=list.length>0;
 const order=(a,b)=>{const x=score.get(a.uid),y=score.get(b.uid);return (a.active===0)-(b.active===0)||(y.n===5)-(x.n===5)||(x.n<5?y.n-x.n:0)||y.avg-x.avg;};
 const rank=new Map(data.members.filter(m=>m.active!==0&&score.get(m.uid).n===5).sort(order).map((m,i)=>[m.uid,i+1]));
 for(const member of [...list].sort(order)){const s=score.get(member.uid),full=s.n===5,mine=!!me&&member.uid===me;
 const card=el('article','member-card'+(full?'':' incomplete')+(mine?' mine':''));const head=el('div','member-header');const who=el('div','member-identity');
 const h=el('h3','',name(member.uid));if(rank.has(member.uid))h.prepend(el('span','team-rank','#'+rank.get(member.uid)));
 who.append(h,el('small','',(member.team?.name?'经理 '+(member.card||member.nickname)+' · ':'')+'QQ '+member.uid+(member.active===0?' · 已离群':member.auto_accept?' · 自动应战':'')));
 const chip=full?el('span','chip score','综合 ★'+s.avg.toFixed(2)):el('span','chip',s.n+'/5 就位');chip.title=full?'战队综合评分：五名首发在各自位置上的星级平均':'阵容不全，排在完整阵容后面';
 head.append(teamBadge(member,52),who,chip);
 const balance=el('div','member-balance');for(const [label,value,cls]of [['可用资金',cash(member.balance-member.held),''],['已冻结',cash(member.held),'secondary']]){const b=el('div');b.append(el('small','',label),el('strong',cls,value));balance.append(b);}
 const foot=el('div','card-bottom');foot.append(el('span','',`${member.inventory.length} 位选手 · ${member.inventory.reduce((n,c)=>n+c.qty,0)} 份库存`),button('资产与雷达 →',()=>showMember(member.uid)));
 card.append(head,balance,roster(member));
 if(mine)card.append(button('战术风格',()=>CSTeamStyle.open(gid,token,mgrToken)));
 if(gid&&token&&full&&member.active&&!mine){const row=el('div','challenge-row');
  if(me)row.append(el('span','','挑战 '+name(member.uid)),button('排位赛',()=>challenge(member,'ranked'),'outline'),button('友谊赛',()=>challenge(member,'friendly'),'quiet'));
  else if(!mgrToken())row.append(el('span','','登录经理后可以直接挑战'),button('挑战',()=>CSLogin.open('登录后可以直接挑战群友。'),'quiet'));
  if(row.childElementCount)card.append(row);}
 card.append(foot);$('members').append(card);}
}
function openDetail(){if(!$('detail').open)$('detail').showModal();$('detail').scrollTop=0;}
function showMember(uid,mode='mod'){mode='mod';/* radar: mod data only */const m=data.members.find(x=>x.uid===uid);if(!m)return;detailState={kind:'member',uid,mode};const out=$('detailContent');out.replaceChildren();const head=el('div','detail-head');const title=el('div');title.append(el('h2','',name(uid)),el('p','',(m.team?.name?`经理 ${m.card||m.nickname} · `:'')+`QQ ${uid} · 总资金 ${cash(m.balance)} · 可用 ${cash(m.balance-m.held)}`));head.append(teamBadge(m,72),title);
 const columns=el('div','detail-columns');const squad=el('div');squad.append(el('h3','','梦之队 · 本群阵容'),roster(m),el('p','detail-note','每个人的卡池独立：用自己的卡上阵，多人可以同时上阵同一名选手。上阵需付日薪，资金不足自动解约。'));
 const chart=el('div','radar-wrap'),toggle=el('div','radar-toggle');toggle.append(button('mod 属性',()=>showMember(uid,'mod'),mode==='mod'?'outline selected':'outline'));
 if(mode==='mod'){const avg=lineupAverage(m,'mod');chart.append(el('h3','','阵容属性雷达 · '+modSource()),toggle,radarChart(avg,{axes:modAxes(),max:20,sub:k=>avg?avg[k].toFixed(1):'—'}),el('p','',`已上阵 ${Object.keys(m.lineup).length} 人的七维均值（0–20）· 空位不按零分计算`));}
 else chart.append(el('h3','','阵容实战雷达 · HLTV/bo3 实战数据 · 对手强度校正'),toggle,radarChart(lineupAverage(m)),el('p','',`已上阵 ${Object.keys(m.lineup).length} 人的百分位均值 · 空位不按零分计算`));
 columns.append(squad,chart);
 const heading=el('div','inventory-title');heading.append(el('h3','',`选手库存 · ${m.inventory.length} 位`),button('复制库存指令',()=>copy('#我的选手')));const inventory=el('div','inventory-grid');
 for(const item of m.inventory){const p=data.players[item.pid];if(!p)continue;const card=button('',()=>showPlayer(p.id,uid),'inventory-item'+(p.pool==='legend'?' legend':''));card.append(img(p.photo,'',p.name),el('strong','',p.name),el('small','',p.team),el('small','qty',`×${item.qty}`+(item.reserved?` · 挂牌${item.reserved}`:'')));
  const progress=PlayerTraining.summary(data.training_plans?.[p.id],m.training?.[p.id]);if(progress)card.append(el('small','training-summary',progress));inventory.append(card);}
 out.append(head,columns,heading,inventory);if(!m.inventory.length)out.append(el('p','detail-note','暂无选手，发送 #cs今日选手 开始抽取。'));openDetail();}
// 转会成交曲线 (2026-11-20): reply of /cs-league/price/<gid>/<pid>; x = sale time, y = price, dashed = median
function priceChart(d,money){
 const box=el('section','price-block'),pts=d.points||[],out=d.outliers||[];box.append(el('h3','','转会成交价'));
 if(!pts.length){box.append(el('p','price-none','无'));return box;}
 const W=560,H=170,L=58,R=14,T=14,B=26,NS='http://www.w3.org/2000/svg';
 const sv=(tag,a,text)=>{const n=document.createElementNS(NS,tag);for(const k in a)n.setAttribute(k,String(a[k]));if(text!==undefined)n.textContent=text;return n;};
 const t0=pts[0].t,t1=pts[pts.length-1].t,byTime=t1-t0>60;
 const X=(p,i)=>pts.length===1?(L+W-R)/2:L+(byTime?(p.t-t0)/(t1-t0):i/(pts.length-1))*(W-L-R);
 let lo=Math.min(...pts.map(p=>p.price)),hi=Math.max(...pts.map(p=>p.price));if(lo===hi){lo*=.8;hi*=1.2;}const pad=(hi-lo)*.08;lo=Math.max(0,lo-pad);hi+=pad;
 const Y=v=>T+(hi-v)/(hi-lo)*(H-T-B);
 const svg=sv('svg',{viewBox:`0 0 ${W} ${H}`,class:'price-chart',role:'img','aria-label':'转会成交价曲线'});
 for(const v of [hi,(hi+lo)/2,lo]){svg.append(sv('line',{x1:L,x2:W-R,y1:Y(v),y2:Y(v),class:'pc-grid'}),sv('text',{x:L-6,y:Y(v)+4,'text-anchor':'end',class:'pc-axis'},money(Math.round(v))));}
 if(d.median!=null)svg.append(sv('line',{x1:L,x2:W-R,y1:Y(d.median),y2:Y(d.median),class:'pc-median'}));
 const day=t=>{const x=new Date(t*1000);return (x.getMonth()+1)+'/'+x.getDate();};
 svg.append(sv('text',{x:L,y:H-6,class:'pc-axis'},day(t0)));if(pts.length>1)svg.append(sv('text',{x:W-R,y:H-6,'text-anchor':'end',class:'pc-axis'},day(t1)));
 if(pts.length>1)svg.append(sv('polyline',{points:pts.map((p,i)=>X(p,i).toFixed(1)+','+Y(p.price).toFixed(1)).join(' '),class:'pc-line'}));
 pts.forEach((p,i)=>{const c=sv('circle',{cx:X(p,i),cy:Y(p.price),r:4,class:'pc-dot '+(p.kind==='want'?'want':'listing')});
  c.append(sv('title',{},money(p.price)+' · '+new Date(p.t*1000).toLocaleString('zh-CN')+' · '+(p.kind==='want'?'求购成交':'挂牌成交')));svg.append(c);});
 box.append(svg);
 let s=`${pts.length} 笔成交 · 最近 ${money(d.last)} · 中位 ${money(d.median)}`+(pts.length>1?` · 区间 ${money(d.low)}–${money(d.high)}`:'');
 const note=el('p','price-stats',s);
 if(out.length){const x=el('span','price-out',` · 已排除 ${out.length} 笔异常价`);x.title='未计入曲线：'+out.map(p=>money(p.price)+'（'+day(p.t)+'）').join('、');note.append(x);}
 box.append(note,el('p','price-legend','实心：挂牌成交 · 空心：求购成交 · 虚线：中位价'));return box;}
function priceBlock(pid){const slot=el('div','price-slot');if(!gid||!token)return slot;
 slot.append(el('p','detail-note','正在读取转会成交记录…'));
 fetch('/cs-league/price/'+gid+'/'+encodeURIComponent(pid),{headers:{Authorization:'Bearer '+token},cache:'no-store'}).then(r=>r.ok?r.json():null)
  .then(d=>slot.replaceChildren(d?priceChart(d,cash):el('p','detail-note','转会成交记录暂时无法读取。'))).catch(()=>slot.replaceChildren());
 return slot;}
// 人物介绍 (bios.py, 2026-11-20): career story first (Liquipedia attribution under it), then the data bio; one fetch per card
let bioCache={};
function bioBlock(pid){const box=el('section','bio-block');box.hidden=true;
 const fill=b=>{box.replaceChildren();if(!b||(!b.story&&!b.text)){box.hidden=true;return;}box.hidden=false;
  if(b.story){box.append(el('p','bio-story',b.story));if(b.source)box.append(el('small','bio-source',b.source));}
  if(b.text)box.append(el('p','bio-text',b.text));};
 if(bioCache[pid])fill(bioCache[pid]);
 else{
  const cache=bioCache;
  fetch('/cs-league/bio/'+encodeURIComponent(pid),{cache:'no-store'}).then(r=>r.ok?r.json():null).then(b=>{if(cache!==bioCache)return;if(b)cache[pid]=b;fill(b);}).catch(()=>{});
 }
 return box;}
function showPlayer(pid,backUid,mode='mod'){
 const p=cardOf(pid);if(!p)return openCard(pid,backUid);
 if(p.mod_rating)return showPlayerMod(pid,backUid);/* radar: mod data only */
 if(mode==='mod')mode='adjusted';
 const r=p.radar,calibrated=!!r.adjusted,original=mode==='raw';
 detailState={kind:'player',pid,backUid,mode};
 const out=$('detailContent');out.replaceChildren();
 if(backUid)out.append(button('← 返回经理资产',()=>showMember(backUid),'back-button'));
 const head=el('div','detail-head'),title=el('div');
 title.append(el('h2','',p.name),el('p','',p.team+' · '+p.country));head.append(img(p.photo,'portrait',p.name),title);
 const columns=el('div','detail-columns'),chart=el('div','radar-wrap');
 chart.append(el('h3','','HLTV/bo3 实战数据 · '+(calibrated&&!original?'2026 对手强度校正 · 池内百分位':'2026 原始表现 · 池内百分位')));
 {const toggle=el('div','radar-toggle');if(p.mod_rating)toggle.append(button('mod 属性',()=>showPlayer(pid,backUid,'mod'),'outline'));if(calibrated)toggle.append(button('实战 · 校正后',()=>showPlayer(pid,backUid,'adjusted'),original?'outline':'outline selected'),button('实战 · 原始数据',()=>showPlayer(pid,backUid,'raw'),original?'outline selected':'outline'));chart.append(toggle);}
 chart.append(radarChart(original&&calibrated?r.raw_percentiles:r.percentiles),el('p','',`${r.matches||0} 场 · ${fmt(r.rounds||0)} 回合 · ${r.reference_count||107} 位选手比较`));
 const info=el('div'),raw=el('div','raw-stats');
 const manager=el('details','match-model-notes');manager.append(el('summary','','经理模式 · 对局属性'));
 if(p.mod_rating){manager.append(el('p','','数据来源：'+p.mod_rating.source+' · 条目 '+p.mod_rating.db_nick+'（3D 比赛）'),attributeBars(p.mod_rating.attributes));}else manager.append(el('p','','尚未匹配 mod 数据库；比赛暂按中性 10 处理。'));
 if(p.manager_rating){const terms=radarMeta()?.attr_zh||{};manager.append(el('p','detail-note','旧版存档属性（v5 及更早比赛使用，'+p.manager_rating.alias+'）：'+Object.entries(p.manager_rating.attributes).map(([k,v])=>(terms[k]||k)+' '+v.toFixed(1)).join(' ｜ ')));}
 info.append(manager);
 const stat=(k,v)=>v===undefined?'—':k==='survival'?(v*100).toFixed(1)+'%':k==='damage'?v.toFixed(2)+' ADR':v.toFixed(3)+'/回合';
 for(const [k,label]of axes){const cell=el('div','raw-stat');cell.append(el('small','',label),el('strong','',stat(k,(calibrated&&!original?r.adjusted:r.raw)?.[k])));if(calibrated)cell.append(el('small','',(original?'校正后 ':'原始 ')+stat(k,(original?r.adjusted:r.raw)?.[k])));raw.append(cell);}
 info.append(raw,el('p','detail-note',`统计口径：${r.period_start?.slice(0,10)||'2026-01-01'} 至 ${r.period_end?.slice(0,10)||'采集日'}（UTC）\n实际比赛：${r.first_match?.slice(0,10)||'—'} 至 ${r.last_match?.slice(0,10)||'—'}`));
 if(calibrated){const o=r.opposition;info.append(el('p','detail-note',`赛前 Valve 全球积分覆盖 ${(o.coverage*100).toFixed(1)}% 回合 · 对阵前20 ${(o.top20_round_share*100).toFixed(1)}% 回合\n已知对手平均积分 ${o.average_points===null?'未知':Math.round(o.average_points)} · 同期前20基准 ${o.reference_points===null?'未知':Math.round(o.reference_points)}`));
 const source=el('a','','查看 Valve 官方历史积分 ↗');source.href='https://github.com/ValveSoftware/counter-strike_regional_standings/tree/main/live/2026';source.target='_blank';source.rel='noopener noreferrer';info.append(source);}
 const owners=(data?.members||[]).filter(m=>Object.values(m.lineup).includes(pid));info.append(el('p','detail-note',(tierTag(pid)?tierTag(pid)+' ':'')+(owners.length?'本群上阵中：'+owners.slice(0,6).map(m=>name(m.uid)).join('、')+(owners.length>6?' 等 '+owners.length+' 人':''):'本群暂无人上阵。')+(inPool(pid)?' 卡池独立，有卡即可上阵。':' '+STOP_NOTE)));
 info.append(button('复制雷达指令',()=>copy('#选手雷达 '+p.name)));{const x=cardExtras(p,backUid);if(x)info.append(x);}
 const source=el('p','detail-note'),a=el('a','','查看 BO3.gg 数据来源 ↗');if(r.source?.startsWith('https://bo3.gg/players/'))a.href=r.source;a.target='_blank';a.rel='noopener noreferrer';source.append(a);info.append(source);columns.append(chart,info);
 out.append(head,bioBlock(pid),priceBlock(pid),columns,el('p','detail-note',calibrated?'按比赛前最近一期 Valve 积分校正到同期前20平均对手水平。采用保守校正；缺失或重名不明的队伍不加减分。补枪未通过验证，保持原值。月度积分存在滞后，角色、地图、阵容变化仍影响数据；不是官方能力评分。此雷达仅用于职业比赛统计；新对局使用 iamgri mod 数据库属性。':'按总回合加权；缺失或异常统计已排除。百分位不是官方能力评分。'));ownerTraining(out,pid,backUid);openDetail();
}
function ownerTraining(out,pid,uid){
 const owner=uid&&data?.members.find(m=>m.uid===uid),plan=data?.training_plans?.[pid];
 if(owner&&plan){
  const pos=Object.keys(owner.lineup).find(r=>owner.lineup[r]===pid);
  out.querySelector('.detail-head')?.after(PlayerTraining.panel(plan,owner.training?.[pid],pos,owner.card||owner.nickname,{gid,uid,pid,token}));
 }
}
function showPlayerMod(pid,backUid){
 const p=cardOf(pid),q=p.mod_rating,meta=radarMeta()||{};
 detailState={kind:'player',pid,backUid,mode:'mod'};
 const out=$('detailContent');out.replaceChildren();
 if(backUid)out.append(button('← 返回经理资产',()=>showMember(backUid),'back-button'));
 const head=el('div','detail-head'),title=el('div');
 const tags=el('p','mod-tags');tags.append(el('span','chip',(q.role_zh||q.role)+' · '+q.role));if(q.is_igl&&q.role!=='IGL')tags.append(el('span','chip gold','IGL 指挥'));if(q.low_confidence)tags.append(el('span','chip warn','低可信度条目'));
 const position=data?.economy?.positions?.[pid]||codex.cards?.find(card=>card.id===pid)?.pos;
 const isIgl=position ? position==='IGL' : q.is_igl||q.role==='IGL';
 const useCalling=isIgl&&Number.isFinite(q.calling_stars);
 const rating=useCalling?q.calling_stars:q.stars;
 tags.append(el('span','','个人总评'),stars(rating,'个人总评'));
 {const c=legendChip(p);if(c)tags.prepend(c);}
 title.append(el('h2','',p.name),el('p','',p.team+' · '+p.country+(q.birth?' · '+q.birth:'')),tags);head.append(img(p.photo,'portrait',p.name),title);
 const columns=el('div','detail-columns'),chart=el('div','radar-wrap');
 const toggle=el('div','radar-toggle');toggle.append(button('mod 属性',()=>showPlayer(pid,backUid,'mod'),'outline selected'));
 chart.append(el('h3','','七维能力雷达 · '+modSource()),toggle,radarChart(q.dims,{axes:modAxes(),max:20,compare:q.role_avg,sub:k=>q.dims[k].toFixed(1)+' · P'+Math.round(q.pct[k])}));
 chart.append(el('p','',`数值 0–20 · P = ${meta.count||1422} 名在队选手内百分位 · 虚线：在队选手同角色平均（${q.role_zh} ${meta.role_count?.[q.role]||''} 人）`));
 const info=el('div');info.append(el('h3','',backUid?'20 项基础属性':'20 项属性'),attributeBars(q.attributes));
 const notes=el('details','match-model-notes');notes.append(el('summary','','维度与星级说明'));
 for(const d of meta.dimensions||[])notes.append(el('p','detail-note',d.label+'：'+Object.entries(d.weights).map(([k,w])=>(meta.attr_zh?.[k]||k)+' '+w).join(' : ')));
 const ratingNote=useCalling?'个人总评按战术、领导力等属性计算，并计入枪法修正，满分五星。':'个人总评采用 mod RoleStars，满分五星。';
 notes.append(el('p','detail-note',ratingNote+
  '“残局与心态”“身体素质”中的抗压、士气、免疫为插件展示权重。'));
 info.append(notes,el('p','detail-note',`数据来源：${q.source}（第三方 mod，阵容截至 2026-10，队伍以卡池为准）· 数据库条目 ${q.db_nick} / ${q.name}`+(q.potential?` · 潜力上限 ${q.potential}`:'')));
 const owners=(data?.members||[]).filter(m=>Object.values(m.lineup).includes(pid));info.append(el('p','detail-note',(tierTag(pid)?tierTag(pid)+' ':'')+(owners.length?'本群上阵中：'+owners.slice(0,6).map(m=>name(m.uid)).join('、')+(owners.length>6?' 等 '+owners.length+' 人':''):'本群暂无人上阵。')+(inPool(pid)?' 卡池独立，有卡即可上阵。':' '+STOP_NOTE)));
 info.append(button('复制雷达指令',()=>copy('#选手雷达 '+p.name)));{const x=cardExtras(p,backUid);if(x)info.append(x);}
 columns.append(chart,info);out.append(head,bioBlock(pid),priceBlock(pid),columns);ownerTraining(out,pid,backUid);openDetail();
}
function renderManagerTab(){
 if(!data)return;
 if(tab==='members')renderMembers();

}
function render(){renderMetrics();renderManagerTab();if(tab==='tourneys')renderTourneys();if(tab==='codex'&&codex.cards&&codexKey()!==codex.key)renderCodex();$('groupTitle').textContent=data.group.name+' · 群 '+data.group.id;$('dataDate').textContent='年度统计截止 '+(data.period_end||'').slice(0,10)+' UTC';$('refreshTime').textContent='更新于 '+new Date().toLocaleTimeString('zh-CN',{hour12:false});if($('detail').open&&detailState&&detailState.kind!=='db'&&detailState.kind!=='suggest'){const old=$('detail').scrollTop;const attrRole=$('detail').querySelector('.training-attrs[open] select')?.value;detailState.kind==='member'?showMember(detailState.uid,detailState.mode):detailState.kind==='coach'?showCoach(detailState.cid):detailState.kind==='coachsug'?void 0:showPlayer(detailState.pid,detailState.backUid,detailState.mode);if(attrRole){const attrs=$('detail').querySelector('.training-attrs');if(attrs){attrs.querySelector('select').value=attrRole;attrs.open=true;}}$('detail').scrollTop=old;}}
function refresh(afterWrite=false){
 if(boardRequest)return afterWrite===true?boardRequest.then(()=>refresh()):boardRequest;
 boardRequest=fetchBoard().finally(()=>{boardRequest=null;});
 return boardRequest;
}
async function fetchBoard(){
 if(!gid||!token){
  if(tab==='codex')await loadCodex(true);
  $('notice').hidden=false;
  $('notice').textContent='请先在 QQ 群发送 #联赛网页，然后打开机器人返回的完整链接。“选手库”无需链接即可浏览。';
  $('connectionText').textContent='等待群访问链接';return;
 }
 try{
  const headers={Authorization:'Bearer '+token};
  if(playerCatalog&&data?.players)headers['X-Player-Catalog']=playerCatalog;
  const response=await fetch('/cs-league/api/'+gid,{headers,cache:'no-store'});
  if(!response.ok)throw new Error(response.status===401?'链接已失效或不完整，请在群内重新获取 #联赛网页。':'暂时无法连接，稍后会自动重试。');
  const next=await response.json(),version=response.headers.get('X-Player-Catalog');
  if(!next.players){
   if(!playerCatalog||version!==playerCatalog||!data?.players){playerCatalog=null;throw new Error('选手资料已变更，请刷新页面。');}
   next.players=data.players;
   next.training_plans=data.training_plans;
  }
  const revisionChanged=next.catalog_revision&&next.catalog_revision!==data?.catalog_revision;
  data=next;playerCatalog=version;
  if(revisionChanged&&codex.revision!==next.catalog_revision)invalidateCodex();
  if(tab==='codex'&&!codex.cards)await loadCodex(true);
  if(tab==='profile')profileEvents();
  render();fillRules();$('notice').hidden=true;$('statusDot').classList.add('live');$('connectionText').textContent='已连接 · 每30秒刷新';
 }catch(err){
  $('notice').hidden=false;$('notice').textContent=err.message||'连接失败';$('statusDot').classList.remove('live');
  $('connectionText').textContent=data?'连接中断 · 显示上次数据':'连接失败';
 }
}
document.querySelectorAll('[data-tab]').forEach(b=>b.addEventListener('click',()=>{tab=b.dataset.tab;document.querySelectorAll('[data-tab]').forEach(n=>{n.classList.toggle('selected',n===b);$(n.dataset.tab+'View').hidden=n!==b;});renderManagerTab();if(tab==='tourneys'&&data)renderTourneys();if(tab==='academy-cup')loadAcademyCup();if(tab==='players'&&!db.loaded)dbSearch(1);if(tab==='codex')loadCodex();}));
document.querySelectorAll('.copy-command').forEach(b=>b.addEventListener('click',()=>copy(b.dataset.command)));
$('search').addEventListener('input',()=>{if(data)renderMembers();});$('refresh').addEventListener('click',refresh);
$('share').addEventListener('click',async()=>{if(!gid||!token)return toast('请先从QQ群获取访问链接');try{await navigator.clipboard.writeText(location.origin+'/cs-league/g/'+gid+'#'+token);toast('本群链接已复制，请仅在本群分享');}catch{toast('请复制浏览器地址栏中的完整链接');}});
$('closeDetail').addEventListener('click',()=>$('detail').close());$('detail').addEventListener('click',e=>{if(e.target===$('detail')){const r=$('detail').getBoundingClientRect();if(e.clientX<r.left||e.clientX>r.right||e.clientY<r.top||e.clientY>r.bottom)$('detail').close();}});
document.querySelector('.brand').addEventListener('click',e=>{e.preventDefault();window.scrollTo({top:0,behavior:'smooth'});});
// ---- player database (public, read-only; fetched per search page / per player, never in the group snapshot)
const db={loaded:false,seq:0,timer:null,page:1};
async function getJSON(url){const r=await fetch(url,{cache:'no-store'});if(!r.ok)throw new Error(r.status===429?'请求过于频繁，请稍后再试。':r.status===404?'未找到该选手。':'选手库暂时无法连接。');return r.json();}
async function dbSearch(page=1){
 const q=$('dbSearch').value.trim().slice(0,40),seq=++db.seq;db.loaded=true;$('dbStatus').textContent='加载中…';
 try{const res=await getJSON('/cs-league/players/search?'+new URLSearchParams({q,page:String(page)}));if(seq!==db.seq)return;db.page=res.page;renderDb(res);}
 catch(err){if(seq===db.seq)$('dbStatus').textContent=err.message;}
}
function renderDb(res){
 $('dbStatus').textContent=res.total?(res.q?`“${res.q}” 共 ${res.total} 名选手`:`数据库共 ${res.total} 名选手（按星级排序）`)+` · 第 ${res.page}/${res.pages} 页`:'没有匹配的选手。';
 $('dbResults').replaceChildren();
 for(const p of res.items){const b=button('',()=>showDbPlayer(p.id),'db-item'),info=el('div'),flags=el('div','db-flags');
  info.append(el('strong','',p.nick),el('small','',(p.team||'自由选手')+' · '+(p.country||'国籍未知')+' · '+p.role_zh+(p.igl&&p.role!=='IGL'?' · IGL':'')));
  if(p.card)flags.append(inPool(p.card)?el('span','chip','卡池'):el('span','chip gold','已停抽'));if(p.lc)flags.append(el('span','chip warn',p.faceit?'FACEIT 生成 · 低可信度':'低可信度'));if(flags.childNodes.length)info.append(flags);
  b.append(info,el('span','db-stars','★'+p.stars.toFixed(2)));$('dbResults').append(b);}
 const pager=$('dbPager');pager.replaceChildren();if(res.pages>1){const prev=button('← 上一页',()=>dbSearch(res.page-1)),next=button('下一页 →',()=>dbSearch(res.page+1));prev.disabled=res.page<=1;next.disabled=res.page>=res.pages;pager.append(prev,el('span','',`${res.page} / ${res.pages}`),next);}
}
async function showDbPlayer(id){
 let q;try{q=await getJSON('/cs-league/players/detail?'+new URLSearchParams({id}));}catch(err){toast(err.message);return;}
 const meta=q.meta,axes7=meta.dimensions.map(d=>[d.key,d.label]);detailState={kind:'db',id};
 const out=$('detailContent');out.replaceChildren();
 const head=el('div','detail-head'),title=el('div'),tags=el('p','mod-tags');
 tags.append(el('span','chip',q.role_zh+' · '+q.role));if(q.igl&&q.role!=='IGL')tags.append(el('span','chip gold','IGL 指挥'));if(q.card)tags.append(inPool(q.card)?el('span','chip','卡池选手'):el('span','chip gold','已停抽 · 旧卡可用'));if(q.lc)tags.append(el('span','chip warn',q.faceit?'低可信度 · FACEIT 生成':'低可信度条目'));tags.append(stars(q.stars));
 title.append(el('h2','',q.nick),el('p','',(q.team||'自由选手')+' · '+(q.country||'国籍未知')+(q.birth?' · '+q.birth:'')+(q.name?' · '+q.name:'')),tags);
 const photo=img(q.photo||'/cs-league/static/silhouette.svg','portrait',q.nick);photo.addEventListener('error',()=>{photo.src='/cs-league/static/silhouette.svg';},{once:true});head.append(photo,title);
 const columns=el('div','detail-columns'),chart=el('div','radar-wrap');
 chart.append(el('h3','','七维能力雷达 · '+meta.source),radarChart(q.dims,{axes:axes7,max:20,compare:q.role_avg,sub:k=>q.dims[k].toFixed(1)+' · P'+Math.round(q.pct[k])}));
 chart.append(el('p','',`数值 0–20 · P = ${meta.count} 名在队选手内百分位 · 虚线：在队选手同角色平均（${q.role_zh} ${q.role_count} 人）`));
 const info=el('div');info.append(el('h3','','20 项属性'),attributeBars(q.attributes,meta));
 const notes=el('details','match-model-notes');notes.append(el('summary','','维度与星级说明'));
 for(const d of meta.dimensions)notes.append(el('p','detail-note',d.label+'：'+Object.entries(d.weights).map(([k,w])=>(meta.attr_zh[k]||k)+' '+w).join(' : ')));
 notes.append(el('p','detail-note','星级为 mod RoleStars：按选手本角色权重加权属性，IGL 另计指挥能力，0–5 星。'));
 info.append(notes,el('p','detail-note',`数据来源：${meta.source}（第三方 mod，阵容截至 2026-10）· 数据库条目 ${q.id}`+(q.potential?` · 潜力上限 ${q.potential}`:'')+(q.pr!==null&&q.pr!==undefined?` · 公众评价 ${q.pr}`:'')));
 if(q.faceit)info.append(el('p','detail-note locked-note','此条目由 FACEIT 数据自动生成，属性可信度低。'));
 if(!q.card)info.append(el('p','detail-note','不在抽卡池：不能抽取、上阵或参赛。'));
 else{if(!inPool(q.card))info.append(el('p','detail-note',STOP_NOTE));if(data?.players?.[q.card])info.append(button('查看卡牌详情',()=>showPlayer(q.card)));}
 if(q.hltv?.startsWith('https://www.hltv.org/')){const a=el('a','','HLTV 资料 ↗');a.href=q.hltv;a.target='_blank';a.rel='noopener noreferrer';const pa=el('p','detail-note');pa.append(a);info.append(pa);}
 info.append(button('复制雷达指令',()=>copy('#选手雷达 '+(q.card?q.nick:q.team?q.nick+'@'+q.team:'id:'+q.id))));
 columns.append(chart,info);out.append(head,columns);openDetail();
}
$('dbSearch').addEventListener('input',()=>{clearTimeout(db.timer);db.timer=setTimeout(()=>dbSearch(1),300);});
if(!gid||!token){tab='players';document.querySelectorAll('[data-tab]').forEach(n=>{n.classList.toggle('selected',n.dataset.tab===tab);$(n.dataset.tab+'View').hidden=n.dataset.tab!==tab;});dbSearch(1);}
refresh();setInterval(()=>{if(!document.hidden){refresh();if(ledgerOpen()&&ledgerState.pages.length===1&&mgrToken())loadLedger();if(tab==='profile'&&profileState.section==='current'&&mgrToken())loadProfile(true);}},30000);document.addEventListener('visibilitychange',()=>{if(!document.hidden)refresh();});

if(gid && token){
 for(const link of document.querySelectorAll('[data-draw-page]')){
  link.href='/cs-league/g/'+gid+'/draw?tab='+link.dataset.drawPage+'#'+encodeURIComponent(token);
  link.hidden=false;
 }
}
// 玩法 page: salary / draw rates come from the live economy (no hard-coded numbers to go stale)
function fillRules(){const e=data&&data.economy;if(!e)return;const T=['L','S','A','B','C'].filter(t=>(e.rates||e.salary||{})[t]!==undefined),s=$('ruleSalary'),r=$('ruleRates'),n=$('ruleTiers');if(n&&T.length)n.textContent=T.join('/')+' '+'零一二三四五'[T.length]+'档'+(T.includes('L')?'（L 为传说：巅峰时期的选手卡）':'');if(s&&e.salary)s.textContent=T.map(t=>t+' '+(+(e.salary[t]/10000).toFixed(2))+'万').join(' / ');if(r&&e.rates)r.textContent=T.map(t=>+(e.rates[t]*100).toFixed(1)+'%').join('/');
 // free / paid draw rule from the live economy (free_every s, free_per_slot, free_cap, free_per_day, paid_prices)
 const f=$('ruleFree');if(f&&e.free_per_slot&&e.free_cap){const h=+((e.free_every||7200)/3600).toFixed(1),p=e.paid_prices||[];f.textContent=`免费抽北京时间每 ${h} 小时发 ${e.free_per_slot} 张，最多存 ${e.free_cap} 张${e.free_per_day?`（每天最多 ${e.free_per_day} 抽）`:''}；没有免费抽时可付费`+(p.length?`（${+(p[0]/10000).toFixed(2)} 万起逐次加价，每天 ${p.length} 次）`:'')+'，抽卡券另算、优先使用。';}}
// 图鉴 (card codex): every card from /cs-league/cards (public; it also carries the mod radar meta for visitors without a group link)
async function openCard(pid,backUid){
 if(!cardOf(pid)){
  const cache=cardCache;
  try{
   const r=await fetch('/cs-league/card/'+encodeURIComponent(pid),{cache:'no-store'});
   if(!r.ok)throw new Error(r.status);
   const card=await r.json();
   if(cache!==cardCache)return openCard(pid,backUid);
   cache[pid]=card;
  }catch(e){toast('卡牌详情加载失败');return;}
 }
 showPlayer(pid,backUid);
}
const CODEX_TIERS=['L','S','A','B','C'];
function invalidateCodex(){
 ++codex.serial;codex.pending=null;codex.cards=null;codex.revision=null;
 cardCache={};bioCache={};
}
function loadCodex(fresh=false){
 if(!fresh)loadSuggest();
 if(codex.pending)return codex.pending;
 if(codex.cards&&gid&&token&&!fresh){renderCodex();return Promise.resolve();}
 const serial=codex.serial;
 if(!codex.cards)$('codexStatus').textContent='正在载入图鉴…';
 codex.pending=(async()=>{
  try{
   const headers={};
   if(codex.cards&&codex.revision)headers['If-None-Match']='"'+codex.revision+'"';
   const r=await fetch('/cs-league/cards',{headers,cache:'no-store'});
   if(serial!==codex.serial)return;
   if(r.status===304){renderCodex();return;}
   if(!r.ok)throw new Error(r.status);
   const j=await r.json();if(serial!==codex.serial)return;
   const revision=r.headers.get('ETag')?.replaceAll('"','')||null;
   if(codex.revision!==revision){cardCache={};bioCache={};}
   codex.revision=revision;
   codex.cards=j.cards;codex.coaches=j.coaches||null;codex.coachMeta=j.coach_meta||{};codex.kind=codex.kind||'player';codex.meta=j.mod_radar;codex.posZh=j.position_zh||{};codex.cuts=j.cuts||{};codex.tiers=Object.fromEntries(j.cards.map(c=>[c.id,c.tier]));
   codex.cardFits=new Map(j.cards.map(c=>[c.id,c.fit]));codex.coachScores=new Map((j.coaches||[]).map(c=>[c.cid,c.score]));
   codexFilters();renderCodex();
   if(!data&&$('detail').open&&detailState?.kind==='player')await openCard(detailState.pid,detailState.backUid);
  }catch(e){if(serial===codex.serial)$('codexStatus').textContent='图鉴载入失败，请稍后刷新。';}
  finally{if(serial===codex.serial)codex.pending=null;}
 })();
 return codex.pending;
}
function codexOwners(){const own={};for(const m of data?.members||[])for(const c of m.inventory)(own[c.pid]=own[c.pid]||new Set()).add(m.uid);return own;}
function codexChips(box,values,label,key){box.replaceChildren();for(const v of values){const b=button(label(v),()=>{codex[key]=v;box.querySelectorAll('button').forEach(n=>n.classList.toggle('selected',n===b));renderCodex();},v===codex[key]?'selected':'');b.dataset.t=v;box.append(b);}}
function codexFilters(){
 codexChips($('codexKind'),codex.coaches?['player','coach']:['player'],k=>k==='coach'?'教练卡':'选手卡','kind');$('codexKind').hidden=!codex.coaches;
 codexChips($('codexTiers'),['',...CODEX_TIERS],t=>t?(t==='L'?'传说':t):'全部等级','tier');
 codexChips($('codexPos'),['',...roles],r=>r?(codex.posZh[r]||r):'全部位置','pos');
 if(codex.inited)return;codex.inited=true;
 $('codexSearch').addEventListener('input',e=>{codex.q=e.target.value.trim();renderCodex();});
 $('codexOwned').addEventListener('change',e=>{codex.owned=e.target.checked;renderCodex();});
 $('codexStopped').addEventListener('change',e=>{codex.stopped=e.target.checked;renderCodex();});}
const codexKey=()=>(data?.members||[]).map(m=>m.uid+':'+m.inventory.map(c=>c.pid).join(',')).join('|');
function renderCodex(){if(!codex.cards)return;codex.key=codexKey();
 const coachMode=codex.kind==='coach'&&!!codex.coaches;$('codexPos').hidden=coachMode;$('codexStopped').closest('label').hidden=coachMode;
 const lchip=$('codexTiers').querySelector('[data-t="L"]');if(lchip)lchip.hidden=coachMode;
 if(coachMode&&codex.tier==='L'){codex.tier='';$('codexTiers').querySelectorAll('button').forEach(n=>n.classList.toggle('selected',n.dataset.t===''));}
 if(coachMode)return renderCoachCodex();
 const own=codexOwners(),q=codex.q.toLocaleLowerCase(),order=Object.fromEntries(CODEX_TIERS.map((t,i)=>[t,i]));
 $('codexOwnedWrap').hidden=!data;
 const pool=codex.cards.filter(c=>c.draw),got=pool.filter(c=>own[c.id]).length;
 const cardStars=c=>c.pos==='IGL'?(c.fit?.IGL??c.stars):c.stars;
 const list=codex.cards.filter(c=>(codex.stopped||c.draw)&&(!codex.tier||c.tier===codex.tier)&&(!codex.pos||c.pos===codex.pos)&&(!codex.owned||!data||own[c.id])&&(!q||(c.name+' '+c.team).toLocaleLowerCase().includes(q)))
  .sort((a,b)=>(order[a.tier]??9)-(order[b.tier]??9)||(cardStars(b)??0)-(cardStars(a)??0)||a.name.localeCompare(b.name));
 $('codexStatus').textContent=`显示 ${list.length} 张 · 卡池共 ${pool.length} 张`+(data?`，本群已收集 ${got} 张（${Math.round(got*100/Math.max(1,pool.length))}%）`:'')+'。点卡片看属性雷达。';
 const grid=$('codexGrid');grid.replaceChildren();
 for(const c of list){const b=button('',()=>openCard(c.id),'codex-card tier-'+c.tier+(c.draw?'':' stopped'));
  const ph=el('div','cc-photo');ph.append(img(c.photo,'',c.name),el('span','cc-tier',c.tier==='L'?'传说':c.tier));
  const n=own[c.id]?.size;if(n)ph.append(el('span','cc-own','本群 '+n+' 人'));if(!c.draw)ph.append(el('span','cc-stop','已停抽'));if(c.adjusted)ph.append(el('span','cc-adj','已调整'));
  const body=el('div','cc-body');body.append(el('strong','',c.name),el('small','',[c.legend&&c.era?c.era+' 巅峰':c.team,codex.posZh[c.pos]||c.pos].filter(Boolean).join(' · ')));
  const rating=cardStars(c);if(rating!=null)body.append(el('small','cc-stars','★ '+rating.toFixed(2)));
  b.append(ph,body);grid.append(b);}
 if(!list.length)grid.append(el('p','empty','没有符合条件的卡牌。'));}
// 图鉴 · 教练卡 (2026-11-20): /cs-league/cards `coaches`; this group's holders from the snapshot (coach_owned, member.coach)
const COACH_HONORS=[['major_win','Major 冠军'],['major_final','Major 亚军'],['major_top4','Major 四强'],['coty','HLTV 年度最佳教练'],['esports_awards','Esports Awards 年度最佳教练'],['s_win','S 级冠军'],['s_top4','S 级前四'],['a_win','A 级冠军'],['b_win','B 级冠军'],['c_win','C 级冠军']];
const coachPen=v=>{v=Math.abs(Number(v)||0);return v?'首发每项属性 −'+v:'首发属性不扣';},penShort=v=>{v=Math.abs(Number(v)||0);return v?'−'+v:'不扣';};
function renderCoachCodex(){
 const q=codex.q.toLocaleLowerCase(),own=data?.coach_owned||{},order={S:0,A:1,B:2,C:3};
 const list=codex.coaches.filter(c=>(!codex.tier||c.tier===codex.tier)&&(!codex.owned||!data||own[c.cid])&&(!q||(c.name+' '+c.team).toLocaleLowerCase().includes(q)))
  .sort((a,b)=>(order[a.tier]??9)-(order[b.tier]??9)||(b.score??0)-(a.score??0)||a.name.localeCompare(b.name));
 const got=codex.coaches.filter(c=>own[c.cid]).length,m=codex.coachMeta;
 $('codexStatus').textContent=`显示 ${list.length} 位教练 · 教练池共 ${codex.coaches.length} 位`+(data?`，本群已收集 ${got} 位`:'')+`。抽到 S/A/B/C 档时有 ${+((m.rate||0)*100).toFixed(1)}% 出教练；点卡片看荣誉与生涯。`;
 const grid=$('codexGrid');grid.replaceChildren();
 for(const c of list){const b=button('',()=>showCoach(c.cid),'codex-card coach tier-'+c.tier);
  const ph=el('div','cc-photo');ph.append(img(c.photo,'',c.name),el('span','cc-tier',c.tier+'·教练'));
  if(own[c.cid])ph.append(el('span','cc-own','本群 '+own[c.cid]+' 人'));if(c.override?.tier)ph.append(el('span','cc-adj','已调级'));
  const body=el('div','cc-body');body.append(el('strong','',c.name),el('small','',c.team||'自由教练'),el('small','cc-stars cc-score','执教评分 '+(+c.score||0).toFixed(1)),el('small','cc-pen',coachPen(c.penalty)));
  b.append(ph,body);grid.append(b);}
 if(!list.length)grid.append(el('p','empty','没有符合条件的教练。'));}
function showCoach(cid){
 const c=codex.coaches?.find(x=>x.cid===cid);if(!c)return;detailState={kind:'coach',cid};
 const out=$('detailContent');out.replaceChildren();
 const head=el('div','detail-head coach-detail'),title=el('div'),tags=el('p','mod-tags');
 tags.append(el('span','chip gold',c.tier+' 档教练'),el('span','chip','执教评分 '+(+c.score||0).toFixed(1)),el('span','chip',coachPen(c.penalty)));
 title.append(el('h2','',c.name),el('p','',c.team||'自由教练'),tags);head.append(img(c.photo,'portrait coach',c.name),title);
 const body=el('div','coach-detail'),h=c.honors||{},hs=COACH_HONORS.filter(([k])=>(+h[k]||0)>0);
 body.append(el('h3','','荣誉'));
 if(hs.length){const box=el('div','honor-list');for(const [k,t]of hs){const s=el('span','',t);s.append(el('b','','×'+(+h[k])));box.append(s);}body.append(box);}
 else body.append(el('p','detail-note','暂无记录在案的主要荣誉。'));
 if(c.story){const bio=el('section','bio-block');bio.append(el('p','bio-story',c.story));if(c.source)bio.append(el('small','bio-source',c.source));body.append(bio);}
 const m=codex.coachMeta||{},p=m.penalties||{},fielded=(data?.members||[]).filter(x=>x.coach?.cid===cid),n=data?.coach_owned?.[cid]||0;
 body.append(el('p','detail-note',`上阵教练的档位决定五名首发每项属性的扣分：S ${penShort(p.S)} · A ${penShort(p.A)} · B ${penShort(p.B)} · C ${penShort(p.C)} · 不上教练 ${penShort(p.none)}。闲置教练可挂牌转会，不领日薪；抽到 S/A/B/C 档时有 ${+((m.rate||0)*100).toFixed(1)}% 出教练。`));
 if(data)body.append(el('p','detail-note',(n?`本群 ${n} 人持有`:'本群暂无人持有')+(fielded.length?' · 上阵中：'+fielded.slice(0,6).map(x=>name(x.uid)).join('、')+(fielded.length>6?' 等 '+fielded.length+' 人':''):'')));
 if(c.override?.tier)body.append(el('p','detail-note adjusted-note','管理员已调级：'+diffText({kind:'coach',tier:c.override.tier})+(c.override.updated?'（'+dateTxt(c.override.updated)+'）':'')+'。执教评分和荣誉不随调级改变。'));
 if(gid&&token)body.append(button('提建议（档位）',()=>openCoachSuggest(cid),'outline sug-open'));
 out.append(head,body);openDetail();}
// 图鉴 → 提建议: logged-in managers suggest a card's tier / attributes; AstrBot admins review here (card_overrides.py)
const sug={state:null,err:''};
const mgrToken=()=>window.CSLogin?.token()||'';   // shared login (web/login.js)
const ledgerState = {request:0, pages:[null], next:null};
const ledgerTime = new Intl.DateTimeFormat('zh-CN', {
 timeZone:'Asia/Shanghai', year:'numeric', month:'2-digit', day:'2-digit', hour:'2-digit', minute:'2-digit', hour12:false
});
function ledgerOpen(){return tab==='profile' && !$('ledgerView').hidden;}
function showPersonalPage(page){
 const funds=page==='ledger';
 $('profileRecords').hidden=funds;
 $('ledgerView').hidden=!funds;
 if(funds)firstLedgerPage();else profileSection('current');
}
const profileState={section:'current',pages:[null],next:null,request:0,uid:null};
const profileTabs=document.querySelectorAll('[data-profile]');
const profilePrice=n=>n>=10000&&n%100!==0?fmt(n):cash(n);
function profileSection(section){
 profileState.section=section;profileState.pages=[null];
 for(const b of profileTabs){
  const selected=b.dataset.profile===section;
  b.classList.toggle('selected',selected);b.setAttribute('aria-pressed',String(selected));
 }
 loadProfile();
}
function profileRow(title,detail,value,sellerNote){
 const row=el('li'),info=el('div');
 info.append(el('strong','',title),el('small','',detail));row.append(info);
 if(sellerNote)info.append(el('small','seller-note','卖家留言：'+sellerNote));
 if(value)row.append(typeof value==='string'?el('b','profile-value',value):value);
 return row;
}
function profileSwap(item){
 const cards=[item.offered,item.wanted],labels=[item.offered_label,item.wanted_label];
 const from=item.sent?0:1,to=1-from;
 const version=i=>cards[i]+(labels[i]?'（'+labels[i]+'）':'');
 return profileRow('换出 '+version(from)+' → 换入 '+version(to),
  [item.closed?ledgerTime.format(item.closed*1000):item.sent?'已发出':'待我回应',item.peer,'换卡 #'+item.id].join(' · '),
  item.cash?(item.sent?'支付补款 ':'收到补款 ')+profilePrice(item.cash):'无补款');
}
function quoteLink(lid){
 const link=el('a','command','处理报价');
 link.href='/cs-league/g/'+gid+'/draw?tab=market&mine=1&listing='+lid+'#'+encodeURIComponent(token);
 return link;
}
function profileMarketButton(label,getPayload){
 const session=mgrToken();
 return button(label,async event=>{
  const control=event.currentTarget;
  if(control.disabled||!session||session!==mgrToken())return;
  const body=getPayload();
  if(!body||session!==mgrToken())return;
  control.disabled=true;
  try{
   const r=await fetch('/cs-league/market/'+gid,{method:'POST',headers:{Authorization:'Bearer '+token,'X-Manager-Token':session,'Content-Type':'application/json'},body:JSON.stringify(body)});
   if(!r.ok)throw Error((await r.text())||'交易操作失败，请刷新后重试。');
   const result=await r.json();
   if(session===mgrToken())toast(result.msg);
  }catch(e){if(session===mgrToken())toast(e.message);}
  finally{
   if(session===mgrToken()&&tab==='profile'&&profileState.section==='current')await loadProfile(true);
   control.disabled=false;
  }
 });
}
function profileListing(x,counters){
 const row=profileRow(x.card,['挂牌 #'+x.id,x.copy_label,'底价 '+profilePrice(x.price)].filter(Boolean).join(' · '),
   x.top?x.offers+' 个报价 · 最高 '+profilePrice(x.top.amount)+'（'+x.top.buyer_name+'）':'暂无报价',x.seller_note);
 for(const q of (x.quotes||[]).slice(1))row.firstElementChild.append(el('small','',q.buyer_name+' · 出价 '+profilePrice(q.amount)));
 if(x.offers){
  const info=row.firstElementChild;
  for(const c of counters)info.append(el('small','','给 '+(c.buyer_name||c.buyer)+' 的回价 '+profilePrice(c.amount)+' · 待买家回应'));
  info.append(quoteLink(x.id));
 }
 const actions=el('div','sug-acts');
 actions.append(profileMarketButton('改价',()=>{
  const price=prompt('挂牌 #'+x.id+' · '+x.card+' 的新底价（支持“万”）。低于新底价的报价会释放。',String(x.price));
  if(price?.trim())return {action:'reprice',request_id:crypto.randomUUID(),items:[{id:x.id,previous:x.price,price:price.trim()}]};
 }),profileMarketButton('取消挂牌',()=>{
  if(confirm('取消挂牌 #'+x.id+'（'+x.card+'）？卡牌将解除占用，已有报价将关闭并释放买家资金。'))return {action:'cancel',id:x.id};
 }));
 row.firstElementChild.append(actions);
 return row;
}
function profileBid(x,counters){
 const offers=x.offers||[],rank=1+offers.filter(o=>o.amount>x.amount).length;
 const row=profileRow(x.card,'挂牌 #'+x.listing+' · 卖家 '+x.seller_name+' · 底价 '+profilePrice(x.price),
   '我的出价 '+profilePrice(x.amount)+' · 第 '+rank+' 名',x.seller_note);
 const info=row.firstElementChild;
 if(offers.length)info.append(el('small','','当前最高 '+profilePrice(offers[0].amount)));
 const others=offers.filter(o=>!o.mine);
 if(others.length){
  for(const o of others)info.append(el('small','',o.name+' · 出价 '+profilePrice(o.amount)));
 }else info.append(el('small','','暂无其他有效报价'));
 for(const c of counters)info.append(el('small','','卖家回价 '+profilePrice(c.amount)+' · 待你回应'));
 info.append(quoteLink(x.listing),document.createTextNode(' '),profileMarketButton('撤回报价',()=>{
  if(confirm('撤回对 '+x.card+' 的报价 #'+x.id+'（'+profilePrice(x.amount)+'）？这笔报价的冻结资金将释放。'))return {action:'withdraw',id:x.id};
 }));
 return row;
}
function profileWant(x){
 const row=profileRow(x.card,'求购 #'+x.id,'求购价 '+profilePrice(x.price));
 row.firstElementChild.append(profileMarketButton('取消求购',()=>{
  if(confirm('取消求购 #'+x.id+'（'+x.card+'）？冻结的 '+profilePrice(x.price)+' 将释放。'))return {action:'cancel_want',id:x.id};
 }));
 return row;
}
function profileCurrent(result,content){
 const grid=el('div','profile-grid');
 const sections=[
  ['我的挂牌',result.listings,'暂无在售卡牌',x=>profileListing(x,(result.counters||[]).filter(c=>c.listing_id===x.id))],
  ['我的出价',result.bids,'暂无有效出价',x=>profileBid(x,(result.counters||[]).filter(c=>c.offer_id===x.id))],
  ['我的求购',result.wants,'暂无求购',profileWant],
  ['待处理换卡',result.swaps,'暂无待处理换卡',profileSwap]
 ];
 for(const [title,items,empty,renderItem] of sections){
  const panel=el('section','profile-panel'),head=el('h3','',title);
  head.append(el('small','',String(items.length)));panel.append(head);
  if(title==='我的挂牌'){
   const link=el('a','command','批量管理');link.href='/cs-league/g/'+gid+'/draw?tab=market&mine=1#'+encodeURIComponent(token);panel.append(link);
  }
  if(items.length){const list=el('ul','ledger-list');list.append(...items.map(renderItem));panel.append(list);}
  else panel.append(el('p','detail-note',empty));
  grid.append(panel);
 }
 content.append(grid);
}
function profileHistory(section,entries,content){
 const list=el('ul','ledger-list profile-history');
 const modes={academy_friendly:'青训友谊赛',training:'训练赛',friendly:'友谊赛',ranked:'排位赛',exhibition:'战队模拟',world:'挑战真实战队'};
 for(const x of entries){
  if(section==='swaps'){list.append(profileSwap(x));continue;}
  if(section==='trades'){
   const action=x.sale?'卖出':'买入',kind=x.listing_id<0?'求购':'挂牌';
   list.append(profileRow(action+' '+x.card,ledgerTime.format(x.created*1000)+' · '+kind+' #'+Math.abs(x.listing_id)+' · '+(x.sale?'买家 ':'卖家 ')+x.peer,'成交 '+profilePrice(x.amount)));
  }else if(section==='tourneys'){
   if(x.kind==='fixture'){
    list.append(profileRow(x.event+' · '+x.place,(x.start?ledgerTime.format(x.start*1000):x.day)+' · 赛事 #'+x.id,'完赛奖 '+cash(x.prize)));continue;
   }
   const total=x.vrs_total==null?'':' · 赛后 VRS '+x.vrs_total.toFixed(2)+(x.vrs_ranked?'':'（暂定）');
   list.append(profileRow(x.event+' · 第 '+x.place+' 名',(x.start?ledgerTime.format(x.start*1000):x.day)+' · 赛事 #'+x.id,'奖金 '+cash(x.prize)+' · 本届交手净分 '+signedPoints(x.points)+total));
  }else{
   const status=x.status==='cancelled'?'已取消':x.status!=='finished'?'进行中':x.won===null?'已结束':x.won?'胜':'负';
   const score=x.score.length===2?' '+x.score.join('∶'):'';
   list.append(profileRow((modes[x.mode]||'对战')+' · '+status+score,ledgerTime.format(x.created*1000)+' · 对手 '+(x.peer||'待定')+' · #'+x.id,button('查看对局',()=>openSeries(x.id))));
  }
 }
 content.append(list);
}
function profileEvents(){
 const box=$('profileEvents');
 if(!box)return;
 box.replaceChildren();
 const items=(data?.tourneys?.list||[]).filter(t=>['signup','running'].includes(t.status)&&t.entries?.includes(profileState.uid));
 if(items.length){
  const list=el('ul','ledger-list');
  for(const t of items)list.append(profileRow(t.name,ledgerTime.format(t.start*1000),t.status==='running'?'进行中':'预计参赛'));
  box.append(el('h3','','当前赛程'),list);
 }
 box.hidden=!items.length;
}
async function loadProfile(background=false){
 if(ledgerOpen())return;
 const manager=mgrToken(),request=++profileState.request,section=profileState.section;
 const ready=Boolean(gid&&token&&manager),content=$('profileContent'),gate=$('profileGate'),status=$('profileStatus');
 $('profileAccount').hidden=!ready;$('profileActions').hidden=!ready;gate.hidden=ready;
 $('profilePager').hidden=true;profileState.next=null;if(!background)content.replaceChildren();
 if(!ready){
  gate.textContent=gid&&token?'登录后可查看本人在本群的记录。':'请在 QQ 群发送 #联赛网页，从本群链接进入。';
  if(gid&&token)gate.append(button('登录经理',()=>CSLogin.open('登录后查看个人主页。')));
  return;
 }
 const query=new URLSearchParams({section}),pages=profileState.pages;
 if(pages[pages.length-1]!==null)query.set('before',String(pages[pages.length-1]));
 if(!background)status.textContent='正在读取…';
 const current=()=>request===profileState.request&&manager===mgrToken();
 try{
  const r=await fetch('/cs-league/profile/'+gid+'?'+query,{headers:{Authorization:'Bearer '+token,'X-Manager-Token':manager},cache:'no-store'});
  if(!current())return;
  if(r.status===401){CSLogin.expired();return;}
  if(!r.ok)throw new Error(r.status===403?'群链接已失效，请重新获取 #联赛网页。':'读取失败，请点「刷新」重试。');
  const result=await r.json();
  if(!current())return;
  status.textContent='';content.replaceChildren();
  profileState.uid=result.uid;
  $('profileIdentity').textContent=[result.team,'经理 '+result.manager].filter(Boolean).join(' · ');
  if(section==='current'){
   profileCurrent(result,content);
  }else{
   if(section==='tourneys'){const box=el('section','profile-panel');box.id='profileEvents';content.append(box);profileEvents();content.append(el('h3','history-title','已结算赛事'));}
   profileHistory(section,result.entries,content);
   if(!result.entries.length)content.append(el('p','detail-note',({trades:'暂无买卖成交。',swaps:'暂无已成交的换卡。',tourneys:'暂无已结算的参赛记录。',matches:'暂无个人对战。'})[section]));
   profileState.next=result.next_before;
   $('profilePager').hidden=pages.length===1&&profileState.next===null;
   $('profilePage').textContent='第 '+pages.length+' 页';
   $('profilePrev').disabled=pages.length===1;$('profileNext').disabled=profileState.next===null;
  }
 }catch(err){if(current())status.textContent=err.message||'读取失败，请重试。';}
}
profileTabs.forEach(b=>b.addEventListener('click',()=>profileSection(b.dataset.profile)));
document.querySelector('[data-tab="profile"]').addEventListener('click',()=>showPersonalPage('records'));
$('profilePrev').addEventListener('click',()=>{if(profileState.pages.length>1){profileState.pages.pop();loadProfile();}});
$('profileNext').addEventListener('click',()=>{if(profileState.next!==null){profileState.pages.push(profileState.next);loadProfile();}});
$('profileRefresh').addEventListener('click',()=>profileSection(profileState.section));

$('refresh').addEventListener('click',()=>{if(tab==='profile')profileSection(profileState.section);});

addEventListener('cs-login',()=>{
 profileState.request++;profileState.uid=null;$('profileIdentity').textContent='';$('profileContent').replaceChildren();$('profileStatus').textContent='';
 $('profileActions').hidden=true;$('profileAccount').hidden=true;$('profilePager').hidden=true;
 if(tab==='profile')profileSection(profileState.section);
});
function ledgerLabel(kind, delta){
 const labels={initial:'初始资金',salary:'选手日薪',salary_support:'赛事工资补贴',release:'欠薪解约',buyout:'买断',refund:'资金补发',
  draw:'付费抽卡',training_reset:'选手洗点',decompose:'卡牌分解',match:'排位奖励',tourney:'赛事奖金',academy_prize:'青训杯奖金',
  bet:'竞猜下注',bet_win:'竞猜派彩',bet_refund:'竞猜退款',
  trade:delta>0?'挂牌卖出':'挂牌买入',want:delta>0?'求购卖出':'求购买入',swap:delta>0?'换卡收到补款':'换卡支付补款'};
 return labels[kind] || '资金调整';
}
function clearLedger(){
 ledgerState.request++;
 ledgerState.pages=[null];ledgerState.next=null;
 $('ledgerSummary').replaceChildren();$('ledgerSummary').hidden=true;
 $('ledgerRows').replaceChildren();$('ledgerStatus').textContent='';
 $('ledgerPager').hidden=true;$('ledgerAccount').hidden=true;
}
async function loadLedger(){
 const manager=mgrToken(),request=++ledgerState.request;
 const gate=$('ledgerGate'),account=$('ledgerAccount'),status=$('ledgerStatus');
 const ready=Boolean(gid && token && manager);
 gate.hidden=ready;account.hidden=!ready;
 if(!ready){
  clearLedger();
  gate.textContent=gid&&token?'登录经理后可查看本人资金流水。':'请在 QQ 群发送 #联赛网页，从本群链接进入。';
  if(gid&&token)gate.append(button('登录经理',()=>CSLogin.open('登录后查看本人在本群的资金流水。')));
  return;
 }
 const pages=ledgerState.pages,cursor=pages[pages.length-1];
 const query=new URLSearchParams({direction:$('ledgerDirection').value});
 if(cursor!==null)query.set('before',String(cursor));
 ledgerState.next=null;
 $('ledgerPrev').disabled=true;$('ledgerNext').disabled=true;
 status.textContent='正在读取流水…';
 try{
  const response=await fetch('/cs-league/ledger/'+gid+'?'+query,{
   headers:{Authorization:'Bearer '+token,'X-Manager-Token':manager},cache:'no-store'
  });
  if(request!==ledgerState.request||manager!==mgrToken())return;
  if(response.status===401){CSLogin.expired();return;}
  if(!response.ok)throw new Error(response.status===403?'群链接已失效，请重新获取 #联赛网页。':'读取失败，请点「刷新流水」重试。');
  const result=await response.json();
  if(request!==ledgerState.request||manager!==mgrToken())return;
  const summary=$('ledgerSummary');
  summary.replaceChildren();summary.hidden=false;
  for(const [label,amount] of [['可用资金',result.available],['钱包余额',result.balance],['冻结资金',result.held]]){
   const cell=el('div');cell.append(el('dt','',label),el('dd','',fmt(amount)));summary.append(cell);
  }
  const rows=$('ledgerRows');rows.replaceChildren();
  if(result.support_through){const cell=el('div');cell.append(el('dt','','工资补贴有效至'),el('dd','',result.support_through));summary.append(cell);}
  for(const entry of result.entries){
   const row=el('li'),info=el('div'),sign=entry.delta>0?'income':entry.delta<0?'expense':'';
   const line=[ledgerTime.format(entry.created*1000),entry.detail].filter(Boolean).join(' · ');
   info.append(el('strong','',ledgerLabel(entry.kind,entry.delta)),el('small','',line));
   row.append(info,el('strong','ledger-amount '+sign,(entry.delta>0?'+':'')+fmt(entry.delta)));rows.append(row);
  }
  status.textContent=result.entries.length?'':'当前范围暂无流水。';
  ledgerState.next=result.next_before;
 }catch(error){
  if(request!==ledgerState.request||manager!==mgrToken())return;
  $('ledgerRows').replaceChildren();$('ledgerSummary').hidden=true;status.textContent=error.message;
 }
 $('ledgerPager').hidden=pages.length===1 && ledgerState.next===null;
 $('ledgerPage').textContent='第 '+pages.length+' 页';
 $('ledgerPrev').disabled=pages.length===1;$('ledgerNext').disabled=ledgerState.next===null;
}
function firstLedgerPage(){ledgerState.pages=[null];loadLedger();}
$('ledgerDirection').addEventListener('change',firstLedgerPage);
$('ledgerRefresh').addEventListener('click',firstLedgerPage);
$('refresh').addEventListener('click',()=>{if(ledgerOpen())firstLedgerPage();});
$('ledgerPrev').addEventListener('click',()=>{if(ledgerState.pages.length>1){ledgerState.pages.pop();loadLedger();}});
$('ledgerNext').addEventListener('click',()=>{if(ledgerState.next!==null){ledgerState.pages.push(ledgerState.next);loadLedger();}});
addEventListener('cs-login',()=>{clearLedger();if(ledgerOpen())loadLedger();});
addEventListener('cs-login',()=>{loadSuggest();renderManagerTab();});
const SUG_STATUS={pending:'待审核',approved:'已采纳',rejected:'已驳回',withdrawn:'已撤回'};
async function sugApi(body){
 const h={'Authorization':'Bearer '+token,'X-Manager-Token':mgrToken()};if(body)h['Content-Type']='application/json';
 const r=await fetch('/cs-league/suggest/'+gid,{method:body?'POST':'GET',headers:h,body:body?JSON.stringify(body):undefined,cache:'no-store'});
 const t=await r.text();if(!r.ok)throw new Error(t||('请求失败 '+r.status));return JSON.parse(t);}
async function loadSuggest(){if(!gid||!token||!mgrToken()){sug.state=null;renderSuggestPanel();return;}
 try{sug.state=await sugApi();sug.err='';}catch(e){sug.state=null;sug.err=e.message;}renderSuggestPanel();}
const attrZh=k=>radarMeta()?.attr_zh?.[k]||k;
const numTxt=v=>v===null||v===undefined?'—':String(+(+v).toFixed(1));
function diffText(d){const parts=[];if(d?.kind==='coach'&&d?.tier){const p=codex.coachMeta?.penalties||{},pen=t=>penShort(p[t]);return '档位 '+d.tier[0]+'→'+d.tier[1]+(p[d.tier[0]]!==undefined&&p[d.tier[1]]!==undefined?'（上阵扣分 '+pen(d.tier[0])+'→'+pen(d.tier[1])+'）':'');}
 if(d?.tier)parts.push('评级 '+d.tier[0]+'→'+d.tier[1]);if(d?.pos)parts.push('位置 '+(codex.posZh[d.pos[0]]||d.pos[0])+'→'+(codex.posZh[d.pos[1]]||d.pos[1]));for(const [k,[a,b]] of Object.entries(d?.attrs||{}))parts.push(attrZh(k)+' '+numTxt(a)+'→'+numTxt(b));return parts.join('，')||'无改动';}
const dateTxt=t=>t?new Date(t*1000).toLocaleString('zh-CN',{month:'numeric',day:'numeric',hour:'2-digit',minute:'2-digit',hour12:false}):'';
async function sugAct(body,okText){try{const r=await sugApi(body);sug.state=r.state;renderSuggestPanel();if(okText)toast(okText);
  if(r.changed?.length){invalidateCodex();await refresh(true);if(tab==='codex'&&!codex.cards)await loadCodex(true);}
  return r;}catch(e){toast(e.message);return null;}}
function sugItem(it,admin){const box=el('div','sug-item '+it.status);
 const top=el('div','sug-top'),name=button(it.card,()=>openAnyCard(it),'sug-card');top.append(name,el('span','chip sug-'+it.status,SUG_STATUS[it.status]||it.status),el('small','',dateTxt(it.created)));box.append(top);
 box.append(el('p','sug-diff',diffText(it.status==='approved'&&it.applied?it.applied:it)));
 if(admin&&it.by)box.append(el('p','sug-who',`提议：${it.by}（群 ${it.gid}）· 本人持有 ${it.held} 份 · 全服 ${it.copies} 份 / ${it.holders} 人`));
 box.append(el('p','sug-reason','理由：'+it.reason));if(it.note)box.append(el('p','sug-note','管理员：'+it.note));
 const acts=el('div','sug-acts');
 if(it.status==='pending'&&it.mine)acts.append(button('撤回',()=>sugAct({action:'withdraw',id:it.id},'已撤回')));
 if(admin&&it.status==='pending'){const note=el('input','sug-note-input');note.placeholder='备注（可选，驳回时建议填写）';note.maxLength=200;
  acts.append(note,button('批准',()=>sugAct({action:'approve',id:it.id,note:note.value},'已批准并生效'),'sug-ok'),button('改后批准',()=>it.kind==='coach'?openCoachSuggest(it.pid,it):openSuggestForm(it.pid,it)),button('驳回',()=>sugAct({action:'reject',id:it.id,note:note.value},'已驳回'),'sug-no'));}
 if(acts.childNodes.length)box.append(acts);return box;}
function renderSuggestPanel(){const box=$('suggestPanel');if(!box)return;box.replaceChildren();
 const badge=$('codexCount');const n=sug.state?.admin?(sug.state.queue||[]).length:0;if(badge){badge.textContent=n;badge.hidden=!n;}
 if(!gid||!token)return;
 if(!mgrToken()){const p=el('p','detail-note','想建议调某张卡的评级或面板？登录经理账号后点开卡片里的“提建议”，管理员审核通过后立即生效。');p.append(button('登录经理',()=>CSLogin.open('登录后可以对卡牌提建议。'),'outline login-cta'));box.append(p);return;}
 if(!sug.state){if(sug.err)box.append(el('p','detail-note','建议功能暂不可用：'+sug.err));return;}
 const s=sug.state;
 if(s.admin){const q=el('details','sug-group');q.open=true;q.append(el('summary','',`待审核建议 · ${(s.queue||[]).length} 条`));
  if(!(s.queue||[]).length)q.append(el('p','detail-note','暂时没有待审核的建议。'));for(const it of s.queue||[])q.append(sugItem(it,true));box.append(q);
  const ov=el('details','sug-group');ov.append(el('summary','',`已调整的卡 · ${(s.overrides||[]).length} 张`));
  for(const o of s.overrides||[]){const row=el('div','sug-item');const top=el('div','sug-top');top.append(button(o.card,()=>openAnyCard(o),'sug-card'),el('small','',dateTxt(o.updated)));
   row.append(top,el('p','sug-diff',diffText(o)));const acts=el('div','sug-acts');acts.append(button('撤销调整',()=>{if(confirm(o.kind==='coach'?`撤销 ${o.card} 的档位调整，恢复原始档位？`:`撤销 ${o.card} 的全部调整，恢复原始评级和面板？`))sugAct({action:'revert',pid:o.pid},'已恢复原始数据');},'sug-no'));row.append(acts);ov.append(row);}
  if(!(s.overrides||[]).length)ov.append(el('p','detail-note','还没有调整过的卡。'));box.append(ov);
  const rc=el('details','sug-group');rc.append(el('summary','',`最近处理 · ${(s.recent||[]).length} 条`));for(const it of s.recent||[])rc.append(sugItem(it,true));box.append(rc);}
 const mine=el('details','sug-group');const open=(s.mine||[]).filter(x=>x.status==='pending').length;mine.open=!s.admin&&open>0;
 mine.append(el('summary','',`我的建议 · ${open} 条待审核`+((s.mine||[]).length?`（共 ${(s.mine||[]).length} 条）`:'')));
 if(!(s.mine||[]).length)mine.append(el('p','detail-note','还没有提过建议。点开任意选手卡或教练卡，在详情里点“提建议”。每人同时最多 '+s.limit+' 条待审核。'));
 for(const it of s.mine||[])mine.append(sugItem(it,false));box.append(mine);}
function openSuggestForm(pid,edit){const p=cardOf(pid);if(!p){openCard(pid).then(()=>cardOf(pid)&&openSuggestForm(pid,edit));return;}
 detailState={kind:'suggest',pid};const out=$('detailContent');out.replaceChildren();
 out.append(button('← 返回卡牌详情',()=>showPlayer(pid),'back-button'));
 const head=el('div','detail-head'),title=el('div');title.append(el('h2','',(edit?'审核修改 · ':'提建议 · ')+p.name),el('p','',edit?`修改后批准 ${edit.by||''} 的建议；只会应用和当前不同的项。`:'改评级或面板里你认为不准的项，写明理由。管理员审核通过后立即生效（进行中的比赛不受影响）。'));
 head.append(img(p.photo,'portrait',p.name),title);out.append(head);
 if(!mgrToken()){CSLogin.open('登录后可以对卡牌提建议。');return;}
 const curTier=data?.economy?.tiers?.[pid]||codex.tiers[pid]||'C',legend=p.pool==='legend'||curTier==='L',q=p.mod_rating,cur=q?.attributes||{};
 const want=edit?{tier:edit.tier?.[1],pos:edit.pos?.[1],attrs:Object.fromEntries(Object.entries(edit.attrs||{}).map(([k,v])=>[k,v[1]]))}:{tier:null,pos:null,attrs:{}};
 const curPos=data?.economy?.positions?.[pid]||codex.cards?.find(c=>c.id===pid)?.pos||'Entry';
 const side=el('div','sug-side'),rank=el('div','sug-rank');
 if(q?.dims){const rw=el('div','radar-wrap');rw.append(el('h3','','当前雷达 · '+modSource()),radarChart(q.dims,{axes:modAxes(),max:20,compare:q.role_avg,sub:k=>q.dims[k].toFixed(1)+' · P'+Math.round(q.pct[k])}),el('p','',`虚线：在队选手同角色平均（${q.role_zh}）`));side.append(rw);}
 side.append(rank);
 const form=el('form','sug-form');form.noValidate=true;
 const tierRow=el('div','sug-tier');tierRow.append(el('strong','','评级'));
 let sel=null;if(legend)tierRow.append(el('span','detail-note','传说卡固定为传说级，只能建议面板。'));
 else{sel=el('select');for(const t of ['','S','A','B','C']){const o=el('option','',t?(t+(t===curTier?'（当前）':'')):'不改（当前 '+curTier+'）');o.value=t===curTier?'':t;if(t&&want.tier===t)o.selected=true;sel.append(o);}tierRow.append(sel);}
 const posRow=el('div','sug-tier');posRow.append(el('strong','','主位置'));const psel=el('select');
 for(const r of ['',...roles]){const o=el('option','',r?((codex.posZh[r]||r)+(r===curPos?'（当前）':'')):'不改（当前 '+(codex.posZh[curPos]||curPos)+'）');o.value=r===curPos?'':r;if(r&&want.pos===r)o.selected=true;psel.append(o);}
 posRow.append(psel,el('span','detail-note','主位置决定卡牌按哪个位置评级；放到其他位置会按那个位置的标准降档。'));
 form.append(tierRow,posRow);
 psel.addEventListener('change',()=>{rankingAt(pid,psel.value||curPos,rank);summary();});rankingAt(pid,want.pos||curPos,rank);
 const inputs={};
 if(q){const groups=radarMeta()?.attr_groups||[['属性',Object.keys(cur)]];const wrap=el('div','sug-attrs');
  for(const [gtitle,names] of groups){const fs=el('fieldset','sug-fs');fs.append(el('legend','',gtitle));
   for(const k of names){if(!(k in cur))continue;const lab=el('label','sug-attr');const inp=el('input');inp.type='number';inp.min='1';inp.max='20';inp.step='1';inp.inputMode='numeric';
    inp.value=numTxt(want.attrs[k]??cur[k]);const mark=()=>{const v=+inp.value;lab.classList.toggle('changed',inp.value!==''&&v!==+cur[k]);lab.classList.toggle('bad',inp.value===''||!Number.isInteger(v)||v<1||v>20);summary();};
    inp.addEventListener('input',mark);inputs[k]=[inp,mark];lab.append(el('span','',attrZh(k)),el('small','','当前 '+numTxt(cur[k])),inp);fs.append(lab);}
   wrap.append(fs);}form.append(wrap);}
 else form.append(el('p','detail-note','这张卡没有 mod 面板数据，只能建议评级。'));
 const reason=el('textarea','sug-reason-input');reason.maxLength=200;reason.rows=3;
 if(edit){reason.value=edit.reason;reason.readOnly=true;}else reason.placeholder='理由（必填，2–200 字），例如近期比赛数据、角色变化等';
 const note=el('input','sug-note-input');note.maxLength=200;note.placeholder='审核备注（可选）';
 const sum=el('p','sug-summary');
 function changes(){const attrs={};for(const [k,[inp]] of Object.entries(inputs)){const v=+inp.value;if(inp.value!==''&&v!==+cur[k])attrs[k]=v;}return {tier:sel&&sel.value||null,pos:psel.value||null,attrs};}
 function summary(){const c=changes();sum.textContent='改动：'+diffText({tier:c.tier?[curTier,c.tier]:null,pos:c.pos?[curPos,c.pos]:null,attrs:Object.fromEntries(Object.entries(c.attrs).map(([k,v])=>[k,[cur[k],v]]))});}
 sel?.addEventListener('change',summary);
 form.append(el('strong','','理由'),reason);if(edit)form.append(note);form.append(sum);
 const direct=!edit&&!!sug.state?.admin;if(direct){reason.placeholder='管理员直接调整无需理由（可留空）';}
 const acts=el('div','sug-acts');const submit=el('button','sug-ok',edit?'按此修改批准':direct?'直接调整（管理员）':'提交建议');submit.type='submit';
 acts.append(submit,button('取消',()=>showPlayer(pid)));form.append(acts);
 form.addEventListener('submit',async e=>{e.preventDefault();if(form.querySelector('.sug-attr.bad'))return toast('面板数值必须是 1–20 的整数');
  const c=changes();if(!c.tier&&!c.pos&&!Object.keys(c.attrs).length&&!edit)return toast('还没有改动任何项');
  submit.disabled=true;const body=edit?{action:'approve',id:edit.id,edited:true,tier:c.tier,pos:c.pos,attrs:c.attrs,note:note.value}:direct?{action:'adjust',pid,tier:c.tier,pos:c.pos,attrs:c.attrs}:{action:'submit',pid,tier:c.tier,pos:c.pos,attrs:c.attrs,reason:reason.value};
  const r=await sugAct(body,edit?'已按修改批准并生效':direct?'已调整并生效':'已提交，等待管理员审核');submit.disabled=false;if(r)showPlayer(pid);});
 for(const [,mark] of Object.values(inputs))mark();summary();const layout=el('div','sug-layout');layout.append(form,side);out.append(layout);openDetail();}
// 教练卡提建议 (2026-11-20): tier only; the starter penalty follows the tier (codex.coachMeta.penalties)
function openAnyCard(it){if(it.kind!=='coach')return openCard(it.pid);if(codex.coaches)return showCoach(it.pid);loadCodex().then(()=>codex.coaches&&showCoach(it.pid));}
function openCoachSuggest(cid,edit){const c=codex.coaches?.find(x=>x.cid===cid);if(!c){loadCodex().then(()=>codex.coaches?.find(x=>x.cid===cid)&&openCoachSuggest(cid,edit));return;}
 if(!mgrToken()){CSLogin.open('登录后可以对教练卡提建议。');return;}
 detailState={kind:'coachsug',cid};const out=$('detailContent');out.replaceChildren();
 out.append(button('← 返回教练详情',()=>showCoach(cid),'back-button'));
 const pens=codex.coachMeta?.penalties||{},cur=c.tier;
 const head=el('div','detail-head coach-detail'),title=el('div');
 title.append(el('h2','',(edit?'审核修改 · ':'提建议 · ')+c.name+'（教练）'),el('p','',edit?`修改后批准 ${edit.by||''} 的建议。`:'教练卡只能建议档位。上阵时五名首发每项属性按档位扣分，档位改了扣分随之改变；管理员审核通过后立即生效（进行中的比赛不受影响）。'));
 head.append(img(c.photo,'portrait coach',c.name),title);out.append(head);
 const form=el('form','sug-form');form.noValidate=true;
 const row=el('div','sug-tier');row.append(el('strong','','档位'));const sel=el('select');
 const want=edit?.tier?.[1]||'';
 for(const t of ['','S','A','B','C']){const o=el('option','',t?`${t} · 首发${penShort(pens[t])==='不扣'?'属性不扣':'每项 '+penShort(pens[t])}`+(t===cur?'（当前）':''):`不改（当前 ${cur} · ${penShort(pens[cur])}）`);o.value=t===cur?'':t;if(t&&t===want)o.selected=true;sel.append(o);}
 row.append(sel);form.append(row);
 const info=el('p','detail-note',`执教评分 ${(+c.score||0).toFixed(1)}`+((()=>{const h=c.honors||{},hs=COACH_HONORS.filter(([k])=>(+h[k]||0)>0).slice(0,4).map(([k,t])=>t+' ×'+(+h[k]));return hs.length?' · '+hs.join(' · '):'';})()));form.append(info);
 const reason=el('textarea','sug-reason-input');reason.maxLength=200;reason.rows=3;
 const direct=!edit&&!!sug.state?.admin;
 if(edit){reason.value=edit.reason;reason.readOnly=true;}else reason.placeholder=direct?'管理员直接调整无需理由（可留空）':'理由（必填，2–200 字），例如近期执教成绩、所在战队变化等';
 const note=el('input','sug-note-input');note.maxLength=200;note.placeholder='审核备注（可选）';
 const sum=el('p','sug-summary');const summary=()=>{sum.textContent='改动：'+(sel.value?diffText({kind:'coach',tier:[cur,sel.value]}):'无改动');};sel.addEventListener('change',summary);summary();
 form.append(el('strong','','理由'),reason);if(edit)form.append(note);form.append(sum);
 const acts=el('div','sug-acts');const submit=el('button','sug-ok',edit?'按此修改批准':direct?'直接调整（管理员）':'提交建议');submit.type='submit';
 acts.append(submit,button('取消',()=>showCoach(cid)));form.append(acts);
 form.addEventListener('submit',async e=>{e.preventDefault();const tier=sel.value||null;
  if(!tier&&!edit)return toast('还没有选新的档位');
  submit.disabled=true;
  const body=edit?{action:'approve',id:edit.id,edited:true,tier,attrs:{},pos:null,note:note.value}:direct?{action:'adjust',pid:cid,tier}:{action:'submit',pid:cid,tier,reason:reason.value};
  const r=await sugAct(body,edit?'已按修改批准并生效':direct?'已调整并生效':'已提交，等待管理员审核');submit.disabled=false;
  if(!r)return;
  if((edit||direct)&&!codex.cards)await loadCodex(true);
  showCoach(cid);});
 out.append(form);openDetail();}
// suggestion form side panel: the card's radar + the ranking at a position (main-position cards, stars there, tier lines)
function rankingAt(pid,pos,box){box.replaceChildren();const cards=codex.cards;if(!cards){box.append(el('p','detail-note','正在载入排行…'));loadCodex().then(()=>codex.cards&&rankingAt(pid,pos,box));return;}
 const me=cards.find(c=>c.id===pid),cuts=codex.cuts?.[pos]||{},posZh=codex.posZh[pos]||pos;
 const group=cards.filter(c=>c.draw&&!c.legend&&c.pos===pos&&c.id!==pid).map(c=>({c,s:c.fit?.[pos]??0}));
 const mine={c:me,s:me?.fit?.[pos]??0,me:true};const list=[...group,mine].sort((a,b)=>b.s-a.s);const at=list.indexOf(mine);
 box.append(el('h3','',`${posZh}位置排行 · 卡池 ${group.length+(me&&!me.legend?1:0)} 人`));
 const caption=pos==='IGL'?'按修正后的指挥位星级排序，徽标显示卡牌当前档位':`按${posZh}位置星级排序（当前面板）。线：S ≥ ${cuts.S??'—'} · A ≥ ${cuts.A??'—'} · B ≥ ${cuts.B??'—'}`;
 box.append(el('p','detail-note',caption+(me?.legend?'。传说卡不参与 S/A/B/C 排行，这里只显示他的位置。':'')));
 const ol=el('ol','sr-list');const show=new Set();for(let i=0;i<Math.min(8,list.length);i++)show.add(i);for(let i=Math.max(0,at-3);i<=Math.min(list.length-1,at+3);i++)show.add(i);
 let last=-1,lastTier=null;
 for(const i of [...show].sort((a,b)=>a-b)){if(i>last+1)ol.append(el('li','sr-gap','…'));last=i;const {c,s}=list[i];
  const g=s>=cuts.S?'S':s>=cuts.A?'A':s>=cuts.B?'B':'C',t=pos==='IGL'?c?.tier||'—':list[i].me&&me?.legend?'L':g;if(pos!=='IGL'&&lastTier&&g!==lastTier)ol.append(el('li','sr-cut',g+' 档'));lastTier=g;
  const li=el('li','sr-row'+(list[i].me?' me':''));li.append(el('span','sr-no',String(i+1)),el('span','sr-tier tier-'+t,t),el('span','sr-name',c?.name||pid),el('span','sr-stars','★ '+s.toFixed(2)));ol.append(li);}
 box.append(ol);}
