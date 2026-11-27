(() => {
  const nav = document.querySelector('[data-tab="major"]'), dialog = $('majorTicket');
  const states = {open:'可竞猜', tbd:'待定对阵', closed:'已封盘', live:'进行中', finished:'已完赛', refund:'已取消 · 退款', stale:'同步延迟 · 暂停下注'};
  const ticketStates = {open:'待结算', won:'已押中', lost:'未押中', refund:'已退款'};
  const at = t => new Date(t*1000).toLocaleString('zh-CN',{timeZone:'Asia/Shanghai',month:'numeric',day:'numeric',hour:'2-digit',minute:'2-digit',hour12:false});
  const owner = () => CSLogin.token() || '';
  const percent = n => (n*100).toLocaleString('zh-CN',{maximumFractionDigits:1})+'%';
  const quoteTime = t => new Date(t*1000).toLocaleTimeString('zh-CN',{timeZone:'Asia/Shanghai',hour12:false});
  const shortTime = new Intl.DateTimeFormat('zh-CN',{timeZone:'Asia/Shanghai',hour:'2-digit',minute:'2-digit',hourCycle:'h23'});
  const windowSeconds = 24*3600, gapSeconds = 15*60;
  let board, draft, timer, revision=0, sending=false, chosenStage=false;

  async function api(body, manager) {
    const headers={Authorization:'Bearer '+token};
    if (manager) headers['X-Manager-Token']=manager;
    if (body) headers['Content-Type']='application/json';
    const res=await fetch('/cs-league/major/'+gid,{method:body?'POST':'GET',headers,body:body?JSON.stringify(body):undefined,cache:'no-store'});
    if (!res.ok) {const err=new Error(await res.text());err.status=res.status;throw err;}
    return res.json();
  }
  function ticket(f,team) {
    if (!owner() || !board.mine) {CSLogin.open('登录后可用本群游戏币参与 Major 竞猜。');return;}
    draft={id:f.id,team:team.key,owner:owner(),uid:board.mine.uid};
    $('majorPair').textContent=f.teams.map(t=>t.name).join(' vs ')+' · '+at(f.start);
    $('majorChoice').textContent='押 '+team.name+' 获胜';
    $('majorAmount').value='';$('majorError').textContent='';quote();dialog.showModal();$('majorAmount').focus();
  }
  function quote() {
    if (!draft) return;
    const f=board?.fixtures.find(m=>m.id===draft.id),team=f?.teams.find(t=>t.key===draft.team);
    const open=f?.state==='open' && team && owner()===draft.owner;
    $('majorPrice').textContent=open?'本群赔率 '+(team.odds==null?'待形成':team.odds.toFixed(2)+' 倍')+' · 以封盘奖池为准':'该场已暂停或封盘';
    if(open && f.polymarket) $('majorPrice').textContent+='。Polymarket '+percent(f.polymarket.prices[f.teams.indexOf(team)])+'（'+(f.polymarket.stale?'延迟 · ':'')+quoteTime(f.polymarket.seen)+'）';
    $('majorFunds').textContent='可用游戏币 '+cash(board?.mine?.available||0);
    $('majorSubmit').disabled=sending||!open;
  }
  function trend(f) {
    const pm=f.polymarket, end=pm.seen, start=end-windowSeconds;
    const history=pm.history || [[],[]];
    if (!history.some(side=>side.some(([t])=>t>=start && t<end))) return el('small','major-no-trend','近 24 小时暂无历史报价');
    const series=history.map((side,i)=>[...side.filter(([t])=>t>=start && t<end),[end,pm.prices[i]]]);
    const figure=el('figure','major-trend'), caption=el('figcaption'), stamp=el('span','','近 24 小时');
    caption.append(el('strong','','市场概率走势'),stamp);
    const chart=el('div','major-trend-chart'), axis=el('div','major-trend-axis'), plot=el('div','major-trend-plot');
    for (const text of ['100%','50%','0%']) axis.append(el('span','',text));
    const svgNS='http://www.w3.org/2000/svg', svg=document.createElementNS(svgNS,'svg');
    svg.setAttribute('viewBox','0 0 1000 100');svg.setAttribute('preserveAspectRatio','none');svg.setAttribute('aria-hidden','true');
    const latest=()=>f.teams.map((t,i)=>t.name+' '+percent(pm.prices[i])).join('，');
    plot.tabIndex=0;plot.setAttribute('role','slider');plot.setAttribute('aria-label','两队历史市场概率，北京时间');
    plot.setAttribute('aria-valuemin',String(start));plot.setAttribute('aria-valuemax',String(end));
    plot.setAttribute('aria-valuenow',String(end));plot.setAttribute('aria-valuetext',at(end)+'，'+latest());
    const cursor=el('i','major-trend-cursor');cursor.hidden=true;
    for (const [i,side] of series.entries()) {
      const path=document.createElementNS(svgNS,'path');
      path.setAttribute('class','major-series-'+i);
      const commands=[];
      for (const [j,[t,p]] of side.entries()) {
        const x=((t-start)*1000/windowSeconds).toFixed(2), y=((1-p)*100).toFixed(2);
        const begins=!j || t-side[j-1][0]>gapSeconds;
        commands.push((begins?'M':'L')+x+' '+y);
        if (begins && (!side[j+1] || side[j+1][0]-t>gapSeconds)) commands.push('l0 0');
      }
      path.setAttribute('d',commands.join(' '));svg.append(path);
      const dot=el('i','major-trend-dot major-series-'+i);dot.style.top=(1-pm.prices[i])*100+'%';plot.append(dot);
    }
    const tooltip=el('div','major-trend-tooltip');tooltip.hidden=true;
    plot.append(svg,cursor,tooltip);chart.append(axis,plot);
    const ticks=el('div','major-trend-times');
    for (const t of [start,start+windowSeconds/2,end]) ticks.append(el('span','',shortTime.format(t*1000)));
    figure.append(caption,chart,ticks);
    const readouts=f.teams.map((_,i)=>{const item=el('span','major-series-'+i);tooltip.append(item);return item;});
    let selected=end;
    function inspect(t) {
      selected=Math.min(end,Math.max(start,Math.round(t)));
      const when=at(selected), labels=[];
      series.forEach((side,i)=>{
        const closest=side.reduce((a,b)=>Math.abs(a[0]-selected)<=Math.abs(b[0]-selected)?a:b);
        const value=Math.abs(closest[0]-selected)<=180?percent(closest[1]):'暂无采样';
        const label=f.teams[i].name+' '+value;
        readouts[i].textContent=label;labels.push(label);
      });
      stamp.textContent=when;cursor.hidden=false;cursor.style.left=(selected-start)*100/windowSeconds+'%';
      tooltip.hidden=false;tooltip.classList.toggle('major-tooltip-left',selected>start+windowSeconds/2);
      plot.setAttribute('aria-valuenow',String(selected));plot.setAttribute('aria-valuetext',when+'，'+labels.join('，'));
    }
    function reset() {
      if(cursor.hidden) return;
      selected=end;cursor.hidden=true;stamp.textContent='近 24 小时';
      tooltip.hidden=true;
      plot.setAttribute('aria-valuenow',String(end));plot.setAttribute('aria-valuetext',at(end)+'，'+latest());
    }
    function point(event){const r=plot.getBoundingClientRect();inspect(start+(event.clientX-r.left)/r.width*windowSeconds);}
    plot.onpointerdown=point;plot.onpointermove=point;plot.onpointerleave=event=>{if(event.pointerType==='mouse')reset();};
    plot.onblur=reset;plot.onkeydown=event=>{
      const target={ArrowLeft:selected-300,ArrowRight:selected+300,Home:start,End:end}[event.key];
      if(target!==undefined){event.preventDefault();inspect(target);}
    };
    return figure;
  }
  function render() {
    if (!board) return;
    const list=$('majorMatches'),mine=$('majorMine'),all=board.fixtures;
    const open=all.filter(f=>f.state==='open');
    if (!chosenStage && all.length) $('majorStage').value=String((open[0]||all.find(f=>f.state==='live')||all.find(f=>f.start>board.now)||all[all.length-1]).stage);
    const stage=Number($('majorStage').value), fixtures=all.filter(f=>f.stage===stage && (!$('majorOpen').checked||f.state==='open'));
    $('majorCount').textContent=all.length+' 场 · '+open.length+' 场可竞猜';
    const stageRows=all.filter(f=>f.stage===stage);
    $('majorSync').textContent=stageRows.length?'北京时间 · 本阶段更新于 '+at(Math.min(...stageRows.map(f=>f.seen))):'等待 PGL 赛程';
    list.replaceChildren();mine.replaceChildren();
    if (!fixtures.length) list.append(el('p','detail-note',all.length?'本阶段暂无符合条件的场次。':'正在等待官方赛程。'));
    for (const f of fixtures) {
      const row=el('article','major-game'),head=el('header'),sides=el('div','major-teams');
      head.append(el('span','',at(f.start)+' · '+f.title+' · '+f.format),el('strong',f.state==='open'?'major-open':'',states[f.state]));
      for (const [index,team] of f.teams.entries()) {
        const side=el('div','major-side');
        if (f.state==='open') {
          const pick=button(team.name,()=>ticket(f,team),'outline');
          pick.append(el('small','',team.odds==null?'本群赔率待形成':'本群 '+team.odds.toFixed(2)+' 倍'));side.append(pick);
        } else side.append(el('strong',team.key===f.winner?'major-winner':'',team.name));
        if(f.polymarket) side.append(el('small','major-prob major-series-'+index,'市场概率 '+percent(f.polymarket.prices[index])));
        if(team.systemStake) side.append(el('small','major-system-stake','系统已押 '+cash(team.systemStake)));
        sides.append(side);
      }
      if (!f.teams.length) sides.append(el('span','detail-note','对阵待公布'));
      row.append(head,sides);
      if (f.polymarket) row.append(trend(f));
      if (f.teams.length) {
        const foot=el('div','major-pool');
        if (['live','finished'].includes(f.state)) foot.append(el('strong','',f.score));
        foot.append(el('span','','本群奖池 '+cash(f.teams.reduce((n,t)=>n+t.amount,0))));
        if(f.state==='open' && !f.teams[0].systemStake) foot.append(el('small','',board.now<f.start-900?'系统下注 '+at(f.start-900):'系统下注等待有效行情'));
        if (!['finished','refund'].includes(f.state)) {
          const pm=f.polymarket;
          foot.append(el('small',pm?.stale?'major-delayed':'',pm?'Polymarket · '+(pm.stale?'行情延迟 · ':'')+quoteTime(pm.seen):'Polymarket · 暂无行情'));
        }
        row.append(foot);
      }
      list.append(row);
    }
    if (board.mine) {
      const m=board.mine, wallet=el('div','major-wallet');wallet.append(el('span','','可用游戏币'),el('strong','',cash(m.available)));mine.append(wallet);
      if (!m.tickets.length) mine.append(el('p','detail-note','暂无注单'));
      else {
        const history=el('details'), summary=el('summary','','我的注单（'+m.tickets.length+'）'); history.append(summary);
        for (const t of m.tickets) {const row=el('div','major-slip');row.append(el('strong','',t.team+' · '+ticketStates[t.status]),el('small','','#'+t.id+' · 已押 '+cash(t.stake)+(t.payout==null?'':' · 到账 '+cash(t.payout))));history.append(row);}
        history.open=rememberHistory;history.ontoggle=()=>{if(history.isConnected)rememberHistory=history.open;};mine.append(history);
      }
    } else mine.append(button('登录查看注单',()=>CSLogin.open('登录后查看 Major 注单。')));
    quote();
  }
  let rememberHistory=false;
  async function load() {
    clearTimeout(timer);if(tab!=='major'||document.hidden||!gid||!token)return;
    const rev=++revision,session=owner();
    try {const result=await api(null,session);if(revision!==rev||owner()!==session||tab!=='major')return;
      board=result;render();$('majorStatus').textContent='';
    } catch(e) {if(revision!==rev||owner()!==session)return;
      $('majorStatus').textContent=e.message||'加载失败，请刷新。';
      if(e.status===401||e.status===403){clear();if(e.status===401)CSLogin.expired();}
    } finally {if(revision===rev&&tab==='major'&&!document.hidden)timer=setTimeout(load,60_000);}
  }
  function clear(){board=null;draft=null;if(dialog.open)dialog.close();$('majorMine').replaceChildren();$('majorMatches').replaceChildren();}
  $('majorForm').onsubmit=async event=>{
    event.preventDefault();if(sending||!draft||draft.owner!==owner()||$('majorSubmit').disabled)return;
    const d=draft,raw=$('majorAmount').value.trim(),parts=/^(\d+)(?:\.(\d{1,4}))?$/.exec(raw);
    const stake=parts?Number(parts[1])*10000+Number((parts[2]||'').padEnd(4,'0')):0;
    if (!Number.isSafeInteger(stake)||stake<board.minimum||stake>board.maximum){$('majorError').textContent='请输入 1 至 200 万游戏币。';return;}
    const body={id:d.id,team:d.team,stake},key='cs-major-pending:'+gid+':'+d.uid,signature=JSON.stringify(body);
    let pending;try{pending=JSON.parse(sessionStorage.getItem(key));}catch{}
    if (pending?.signature!==signature) pending={signature,id:crypto.randomUUID()};
    sessionStorage.setItem(key,JSON.stringify(pending));sending=true;quote();$('majorCancel').disabled=true;$('majorError').textContent='正在提交…';
    try {const r=await api({...body,request_id:pending.id},d.owner);sessionStorage.removeItem(key);
      if(d===draft&&owner()===d.owner){dialog.close();rememberHistory=true;toast('下注成功，注单 #'+r.id);await load();}
    } catch(e) {if(d!==draft||owner()!==d.owner)return;if(e.status&&e.status<500)sessionStorage.removeItem(key);
      $('majorError').textContent=e.status?e.message:'未收到确认，可用相同金额重试。';if(e.status===401){clear();CSLogin.expired();}else await load();
    } finally {sending=false;$('majorCancel').disabled=false;quote();}
  };
  dialog.onclose=()=>{draft=null;};dialog.oncancel=e=>{if(sending)e.preventDefault();};$('majorCancel').onclick=()=>dialog.close();
  $('majorStage').onchange=()=>{chosenStage=true;render();};$('majorOpen').onchange=render;$('majorReload').onclick=load;
  nav.addEventListener('click',()=>{const strip=nav.parentElement;if(strip.scrollWidth>strip.clientWidth)strip.scrollLeft=nav.offsetLeft-strip.offsetLeft;load();});window.addEventListener('cs-login',()=>{++revision;clear();load();});
  document.addEventListener('visibilitychange',()=>{if(document.hidden)clearTimeout(timer);else load();});
})();
