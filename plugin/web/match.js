'use strict';
function matchScopeButtons(mine, change){
 const group=el('div','auto-switch');group.setAttribute('role','group');group.setAttribute('aria-label','对局范围');
 for(const [value,label] of [[false,'全部对局'],[true,'只看我的']]){
  const b=button(label,()=>change(value),'auto-seg'+(mine===value?' on':''));
  b.setAttribute('aria-pressed',String(mine===value));group.append(b);
 }
 return group;
}
function aggregateCsSeries(completed,winner){
 const maps=completed.filter(m=>m.round>0);
 const rows=new Map(), duels={}, totals=['kills','deaths','assists','first','trades','headshots','plants','defuses'];
 const key=p=>JSON.stringify([p.team,p.id??p.name]);
 let detailed=maps.length>0, missingMaps=0;
 for(const map of maps){
  if(!map.stats?.length){missingMaps++;detailed=false;continue;}
  const ins=map.insights, covered=ins?.rounds===map.round;
  const detail=new Map((ins?.players||[]).map(p=>[key(p),p]));
  const actors=new Map((ins?.players||[]).map(p=>[p.aid,key(p)]));
  for(const p of map.stats){
   const id=key(p);
   if(!rows.has(id)){
    const row={id:p.id,name:p.name,role:p.role,team:p.team,aid:id,rounds:0,damage:0,
     kastRounds:0,ratingSum:0,multi:[0,0,0,0],clutch_won:0,clutch_att:0};
    for(const col of totals)row[col]=0;
    rows.set(id,row);
   }
   const a=rows.get(id);
   a.rounds+=map.round;
   for(const col of totals)a[col]=a[col]!==null&&Number.isFinite(p[col])?a[col]+p[col]:null;
   const damage=Number.isFinite(p.damage)?p.damage:Number.isFinite(p.adr)?p.adr*map.round:null;
   a.damage=a.damage!==null&&damage!==null?a.damage+damage:null;
   const q=detail.get(id);
   if(!covered||!q){detailed=false;continue;}
   a.kastRounds+=q.kast_rounds??q.kast*map.round/100;
   a.ratingSum+=q.rating*map.round;
   a.clutch_won+=q.clutch_won; a.clutch_att+=q.clutch_att;
   q.multi.forEach((count,i)=>a.multi[i]+=count);
  }
  if(covered)for(const [attacker,victims] of Object.entries(ins.duels||{})){
   const a=actors.get(attacker);
   if(!a)continue;
   const counts=duels[a]??(duels[a]={});
   for(const [victim,count] of Object.entries(victims)){
    const v=actors.get(victim);if(v)counts[v]=(counts[v]||0)+count;
   }
  }
 }
 const stats=[...rows.values()];
 for(const p of stats){
  p.adr=p.damage===null?'—':+(p.damage/p.rounds).toFixed(1);
  p.kast=Math.round(100*p.kastRounds/p.rounds);
  p.rating=p.ratingSum/p.rounds;
 }
 stats.sort((a,b)=>detailed?b.rating-a.rating||b.kills-a.kills:b.kills-a.kills);
 const best=stats.find(p=>p.team===winner);
 return {name:'全图汇总',seriesSummary:true,mapCount:maps.length,missingMaps,
  round:maps.reduce((n,m)=>n+m.round,0),stats,
  insights:detailed&&stats.length?{rounds:maps.reduce((n,m)=>n+m.round,0),players:stats,duels,mvp:best?.aid,mvp_name:best?.name}:null};
}
// Pure aggregation of captured original-engine kills, shared by UI and tests.
function aggregateNativeDuels(rosters,rounds,mapIndex=null,roundNumber=null){
 const teams=new Map(rosters.flatMap((team,i)=>team.map(p=>[p.id,i]))),pairs=new Map(),seen=new Set();
 for(const a of rosters[0])for(const b of rosters[1])pairs.set(JSON.stringify([a.id,b.id]),{a:a.id,b:b.id,kills:[0,0],headshots:[0,0],weapons:[{},{}],events:[]});
 let counted=0,excluded=0;
 const selected=rounds.filter(r=>(mapIndex===null||r.map_index===mapIndex)&&(roundNumber===null||r.number===roundNumber));
 for(const r of selected)for(const e of r.events||[]){
  if(e.kind!=='kill')continue;
  if(Number.isInteger(e.seq)){const key=`${r.map_index}:${e.seq}`;if(seen.has(key))continue;seen.add(key);}
  const side=teams.get(e.actor),victimSide=teams.get(e.target);
  if(side===undefined||victimSide===undefined||side===victimSide){excluded++;continue;}
  const pair=pairs.get(JSON.stringify(side===0?[e.actor,e.target]:[e.target,e.actor]));
  pair.kills[side]++;if(e.headshot===true)pair.headshots[side]++;
  const weapon=e.weapon||'unknown';pair.weapons[side][weapon]=(pair.weapons[side][weapon]||0)+1;
  pair.events.push({...e,map_index:r.map_index,round:r.number});counted++;
 }
 for(const p of pairs.values())p.events.sort((a,b)=>a.map_index-b.map_index||a.round-b.round||a.t-b.t||(a.seq||0)-(b.seq||0));
 return {pairs,counted,excluded,rounds:selected.length};
}

/* Original presentation layouts. Simulation zones and server results stay authoritative. */
const CSMatchMap = (() => {
 const LAYOUTS={
  Dust2:{theme:['#37332b','#554b38','#a89566'],subtitle:'沙漠通道 · 长廊与中路',nodes:{T:[470,680],CT:[460,105],A:[760,225],B:[190,225],mid:[460,425],Aentry:[780,495],Bentry:[190,510],link:[465,235]},labels:{T:'T 出生区',CT:'CT 出生区',A:'A 包点',B:'B 包点',mid:'中路',Aentry:'A 侧长廊',Bentry:'B 侧隧道',link:'防守连接区'},bends:{'T|Aentry':[[780,680]],'T|Bentry':[[190,680]],'Aentry|A':[[805,360]],'mid|Aentry':[[620,425],[620,495]],'mid|Bentry':[[350,425],[350,510]]}},
  Mirage:{theme:['#36312d','#5c4b3d','#b09a76'],subtitle:'庭院布局 · 两翼与中路',nodes:{T:[780,680],CT:[180,100],A:[770,230],B:[185,300],mid:[465,440],Aentry:[790,480],Bentry:[210,620],link:[460,205]},labels:{T:'T 出生区',CT:'CT 出生区',A:'A 包点',B:'B 包点',mid:'中路庭院',Aentry:'A 侧坡道',Bentry:'B 侧公寓',link:'拱门连接区'},bends:{'T|Bentry':[[540,680],[540,620]],'T|mid':[[635,680],[635,440]],'Aentry|A':[[840,360]],'Bentry|B':[[135,490],[135,300]],'mid|link':[[490,310]],'link|CT':[[180,205]]}},
  Inferno:{theme:['#34312a','#554a3c','#a29d76'],subtitle:'街区布局 · 狭长通道',nodes:{T:[200,680],CT:[680,110],A:[780,355],B:[270,190],mid:[495,470],Aentry:[740,585],Bentry:[225,425],link:[550,245]},labels:{T:'T 出生区',CT:'CT 出生区',A:'A 包点',B:'B 包点',mid:'中路街区',Aentry:'A 侧走廊',Bentry:'B 侧蕉道',link:'回防连接区'},bends:{'T|Aentry':[[510,680],[740,680]],'T|mid':[[395,680],[395,470]],'Aentry|A':[[815,475]],'Bentry|B':[[165,330],[270,330]],'A|link':[[670,355],[670,245]],'B|link':[[405,190],[405,245]],'mid|link':[[550,370]],'link|CT':[[680,245]]}},
  Nuke:{theme:['#25343b','#3e5967','#7babb6'],subtitle:'工业设施 · 上下层合并示意',nodes:{T:[460,680],CT:[465,95],A:[235,230],B:[750,270],mid:[465,455],Aentry:[200,505],Bentry:[765,545],link:[470,230]},labels:{T:'T 出生区',CT:'CT 出生区',A:'A 区 / 上层',B:'B 区 / 下层',mid:'外场区域',Aentry:'大厅入口',Bentry:'坡道区域',link:'回防连接区'},bends:{'T|Aentry':[[200,680]],'T|Bentry':[[765,680]],'Aentry|A':[[155,365],[235,365]],'Bentry|B':[[825,415],[750,415]],'mid|Aentry':[[350,455],[350,505]],'A|link':[[365,230]],'B|link':[[615,270],[615,230]]}},
  Ancient:{theme:['#2a3530','#405449','#8da586'],subtitle:'遗迹庭院 · 中路与侧道',nodes:{T:[475,680],CT:[465,100],A:[200,260],B:[770,220],mid:[475,445],Aentry:[205,525],Bentry:[755,485],link:[470,235]},labels:{T:'T 出生区',CT:'CT 出生区',A:'A 包点',B:'B 包点',mid:'中央遗迹',Aentry:'A 侧主道',Bentry:'B 侧洞穴',link:'防守连接区'},bends:{'T|Aentry':[[205,680]],'T|Bentry':[[755,680]],'mid|Bentry':[[615,445],[615,485]],'Bentry|B':[[815,350]],'Aentry|A':[[150,405],[200,405]],'A|link':[[340,260],[340,235]],'B|link':[[610,220],[610,235]]}},
  Anubis:{theme:['#30383a','#4d6060','#9fae93'],subtitle:'水道庭院 · 双通道连接',nodes:{T:[475,680],CT:[465,100],A:[195,235],B:[765,265],mid:[475,440],Aentry:[205,510],Bentry:[770,515],link:[475,225]},labels:{T:'T 出生区',CT:'CT 出生区',A:'A 包点',B:'B 包点',mid:'桥区中路',Aentry:'A 侧水道',Bentry:'B 侧长廊',link:'神庙连接区'},bends:{'T|Aentry':[[205,680]],'T|Bentry':[[770,680]],'Aentry|Bentry':[[205,585],[770,585]],'Aentry|A':[[135,365],[195,365]],'Bentry|B':[[825,390],[765,390]],'mid|Aentry':[[340,440],[340,510]],'mid|Bentry':[[615,440],[615,515]]}},
  Overpass:{theme:['#2b343b','#455864','#8fa6b2'],subtitle:'城市园区 · 上下通道合并示意',nodes:{T:[200,680],CT:[470,100],A:[220,240],B:[775,285],mid:[465,440],Aentry:[205,485],Bentry:[765,560],link:[470,235]},labels:{T:'T 出生区',CT:'CT 出生区',A:'A 区 / 上路',B:'B 区 / 下路',mid:'中央连接区',Aentry:'A 侧公园',Bentry:'B 侧水道',link:'防守连接区'},bends:{'T|Bentry':[[470,680],[765,680]],'T|mid':[[350,680],[350,440]],'Aentry|Bentry':[[205,600],[765,600]],'Aentry|A':[[150,370],[220,370]],'Bentry|B':[[825,420],[775,420]],'mid|Aentry':[[350,440],[350,485]],'mid|Bentry':[[620,440],[620,560]],'B|link':[[620,285],[620,235]]}}
 };
 const COLORS=['#efc475','#72d9db'];
 const WEAPONS={pistol:'手枪',heavy:'重型手枪',smg:'冲锋枪',rifle:'步枪',awp:'AWP',ak47:'AK-47',m4a4:'M4A4',mp9:'MP9',mac10:'MAC-10'};
 let serial=0;
 const pathData=pts=>pts.map((p,i)=>(i?'L':'M')+p.join(',')).join(' ');
 function create(host,graph,mapName,round,names){
  const base=LAYOUTS[mapName]||LAYOUTS.Dust2,modern=graph.schema===2;
  const layout=modern?{...base,nodes:Object.fromEntries(Object.entries(graph.nodes).map(([k,p])=>[k,[38+p[0]*8.8,38+p[1]*7.5]])),labels:graph.labels,bends:{},subtitle:'区域路线图 · '+graph.revision}:base,id='map-'+(++serial),nodes=layout.nodes;
  const header=el('div','arena-map-header');header.append(el('div','',mapName),el('span','',layout.subtitle));host.append(header);
  if(modern){host.append(el('p','detail-note',graph.note+' '+graph.limitations));const ref=el('a','detail-note','区域名称与连接参考');ref.href=graph.source;ref.target='_blank';ref.rel='noopener noreferrer';host.append(ref);}
  const controls=el('div','arena-map-tools'),hint=el('span','','点击队员查看状态 · 放大后可拖动');
  const svg=svgNode('svg',{viewBox:'0 0 960 800',class:'tactical-map',role:'img','aria-label':mapName+' 俯视区域示意图'});
  const viewport=el('div','map-viewport');viewport.append(svg);host.append(controls,viewport);
  const defs=svgNode('defs',{}),pattern=svgNode('pattern',{id:id+'-grid',width:40,height:40,patternUnits:'userSpaceOnUse'});
  pattern.append(svgNode('path',{d:'M 40 0 L 0 0 0 40',fill:'none',stroke:'#53636d','stroke-opacity':.09,'stroke-width':1}));defs.append(pattern);
  const stripes=svgNode('pattern',{id:id+'-site',width:12,height:12,patternUnits:'userSpaceOnUse',patternTransform:'rotate(45)'});
  stripes.append(svgNode('rect',{width:3,height:12,fill:'#f2c774',opacity:.12}));defs.append(stripes);svg.append(defs);
  svg.append(svgNode('rect',{width:960,height:800,fill:'#0c151d'}),svgNode('rect',{x:18,y:18,width:924,height:764,rx:12,fill:layout.theme[0],opacity:.35}),svgNode('rect',{width:960,height:800,fill:`url(#${id}-grid)`}));
  // Each visible corridor corresponds to a real edge of the server zone graph.
  const paths={};
  for(const [a,b]of graph.edges){
   let bends=layout.bends[a+'|'+b]||layout.bends[b+'|'+a]?.slice().reverse()||[];
   const points=[nodes[a],...bends,nodes[b]];paths[a+'|'+b]=points;paths[b+'|'+a]=points.slice().reverse();
   svg.append(svgNode('path',{d:pathData(points),fill:'none',stroke:'#111a20','stroke-width':modern?25:83,'stroke-linejoin':'round','stroke-linecap':'butt'}));
   svg.append(svgNode('path',{d:pathData(points),fill:'none',stroke:layout.theme[1],'stroke-width':modern?17:65,'stroke-linejoin':'round','stroke-linecap':'butt'}));
   svg.append(svgNode('path',{d:pathData(points),fill:'none',stroke:layout.theme[2],'stroke-opacity':.18,'stroke-width':1,'stroke-dasharray':'5 10'}));
  }
  if(modern)for(const [key,type]of Object.entries(graph.edge_types||{})){const [a,b]=key.split('|'),pts=paths[a+'|'+b];if(pts){svg.append(svgNode('path',{d:pathData(pts),fill:'none',stroke:'#f4d38b','stroke-width':4,'stroke-dasharray':'5 5'}));const x=(nodes[a][0]+nodes[b][0])/2,y=(nodes[a][1]+nodes[b][1])/2;svg.append(svgNode('text',{x,y:y-5,fill:'#ffe0a0','text-anchor':'middle','font-size':9},{stairs:'楼梯',ladder:'梯子',vent:'通风管'}[type]||type));}}
  for(const [zone,[x,y]]of Object.entries(nodes)){
   const w=modern?(['A','B'].includes(zone)?106:85):(zone==='A'||zone==='B'?190:zone==='T'?184:168),h=modern?(['A','B'].includes(zone)?72:46):(zone==='A'||zone==='B'?155:118);
   const pts=[[x-w/2+16,y-h/2],[x+w/2,y-h/2],[x+w/2,y+h/2-14],[x+w/2-14,y+h/2],[x-w/2,y+h/2],[x-w/2,y-h/2+16]];
   svg.append(svgNode('polygon',{points:pts.map(p=>p.join(',')).join(' '),fill:modern&&graph.levels[zone]===-1?'#233e4c':layout.theme[1],stroke:modern&&graph.levels[zone]===-1?'#78bacb':layout.theme[2],'stroke-opacity':.65,'stroke-width':3}));
   svg.append(svgNode('line',{x1:x-w/2+12,y1:y+h/2-9,x2:x+w/2-24,y2:y+h/2-9,stroke:layout.theme[2],'stroke-opacity':.22,'stroke-width':1}));
   if(['A','B'].includes(zone)){
    svg.append(svgNode('rect',{x:x-(modern?40:67),y:y-(modern?19:35),width:modern?80:134,height:modern?38:80,rx:4,fill:`url(#${id}-site)`,stroke:'#c6aa65','stroke-opacity':.5,'stroke-width':1,'stroke-dasharray':'6 4'}));
    svg.append(svgNode('text',{x:x-(modern?44:72),y:y-h/2+26,fill:'#e5c480','font-size':24,'font-weight':700},zone));
   }
   svg.append(svgNode('text',{x,y:y-h/2-10,'text-anchor':'middle',fill:'#d1d5cc','font-size':modern?10:13,'font-weight':600},layout.labels[zone]));
   svg.append(svgNode('text',{x:x+w/2-12,y:y+h/2-14,'text-anchor':'end',fill:'#c4cfc9','fill-opacity':.4,'font-size':9},modern?(graph.levels[zone]===-1?'下层':graph.levels[zone]===1?'高层':'地面'):zone));
  }
  svg.append(svgNode('text',{x:40,y:760,fill:'#87969b','font-size':11},modern?'区域拓扑示意 · 蓝色区域为下层 · 虚线为跨层通道 · 图上交叉不等于连通':'旧版八区域示意 · 非真实地图 · 路线弯折不代表真实距离'));
  const trailLayer=svgNode('g',{'pointer-events':'none'}),actorLayer=svgNode('g',{}),effectLayer=svgNode('g',{'pointer-events':'none'});svg.append(trailLayer,actorLayer,effectLayer);
  const selectedInfo=el('div','map-selected','选择队员，查看位置、生命值和当前武器。');selectedInfo.setAttribute('aria-live','polite');host.append(selectedInfo);
  const roster=el('div','map-live-rosters');host.append(roster);const cells={};let selected=null,lastState=null,zoom=1,cx=480,cy=400,drag=null,showNames=false;
  function setView(){const w=960/zoom,h=800/zoom;cx=Math.max(w/2,Math.min(960-w/2,cx));cy=Math.max(h/2,Math.min(800-h/2,cy));svg.setAttribute('viewBox',`${cx-w/2} ${cy-h/2} ${w} ${h}`);viewport.classList.toggle('zoomed',zoom>1);}
  function zoomBy(factor){zoom=Math.max(1,Math.min(3,zoom*factor));if(selected&&lastState){const p=nodes[lastState.actors[selected].node];cx=p[0];cy=p[1];}setView();}
  controls.append(button('−',()=>zoomBy(1/1.4),'quiet'),button('＋',()=>zoomBy(1.4),'quiet'),button('复位',()=>{zoom=1;cx=480;cy=400;setView();},'quiet'),button('显示 / 隐藏名字',()=>{showNames=!showNames;if(lastState)draw(lastState);},'quiet'),hint);
  svg.addEventListener('pointerdown',e=>{if(zoom<=1)return;drag={x:e.clientX,y:e.clientY,cx,cy};svg.setPointerCapture(e.pointerId);});
  svg.addEventListener('pointermove',e=>{if(!drag)return;const box=svg.getBoundingClientRect();cx=drag.cx-(e.clientX-drag.x)*960/zoom/box.width;cy=drag.cy-(e.clientY-drag.y)*800/zoom/box.height;setView();});
  const endDrag=()=>{drag=null;};svg.addEventListener('pointerup',endDrag);svg.addEventListener('pointercancel',endDrag);
  function selectActor(aid){selected=selected===aid?null:aid;if(lastState)draw(lastState);}
  for(const team of [0,1]){
   const group=el('div','map-roster team-'+team),head=el('div','map-roster-head');head.append(el('strong','',names[team]),el('span','',team===round.ct?'CT · 防守':'T · 进攻'));group.append(head);
   const row=el('div','map-roster-players');
   for(const p of round.start.filter(a=>a.team===team)){
    const b=button('',()=>selectActor(p.aid),'map-player'),number=Number(p.aid.split(':')[1])+1;
    const label=el('strong','',number+'. '+p.name),role=el('small','',p.role),status=el('span',''),bar=el('progress');bar.max=100;bar.value=100;bar.setAttribute('aria-label',p.name+'生命值');b.append(label,role,bar,status);b.title=p.name+' · '+p.role;b.setAttribute('aria-label','选择 '+p.name+' '+(team===0?'主队':'客队'));row.append(b);cells[p.aid]={b,status,bar};
   }
   group.append(row);roster.append(group);
  }
  function offset(a){const idx=Number(a.aid.split(':')[1]);return [(idx-2)*(modern?16:29),a.team===0?(modern?-9:-18):(modern?10:19)];}
  function position(a){const n=nodes[a.node]||nodes.T,o=offset(a);return [n[0]+o[0],n[1]+o[1]];}
  function draw(state){
   lastState=state;const {actors,events,time,bomb,explodeAt}=state;trailLayer.replaceChildren();actorLayer.replaceChildren();effectLayer.replaceChildren();
   for(const e of events){
    if(e.t>time)continue;
    if(e.kind==='grenade'&&e.until>time&&nodes[e.node]){
     const fire=['molotov','incendiary'].includes(e.grenade),smoke=e.grenade==='smoke';
     const extinguished=fire&&events.some(x=>x.kind==='extinguish'&&x.node===e.node&&x.t>=e.t&&x.t<=time);
     const gap=smoke&&events.some(x=>x.kind==='smoke_gap'&&x.node===e.node&&x.t>=e.t&&x.t<=time&&x.until>time);
     if((fire||smoke)&&!extinguished){const [x,y]=nodes[e.node];effectLayer.append(svgNode('ellipse',{cx:x,cy:y,rx:92,ry:55,fill:fire?'#ef7633':'#ced8df','fill-opacity':gap?.06:fire?.28:.36,stroke:fire?'#ffae50':'#d8e3eb','stroke-dasharray':fire?'4 3':'9 5'}),svgNode('text',{x,y:y-42,'text-anchor':'middle',fill:'#fff2cc','font-size':12},`${fire?'燃烧':gap?'破烟':'烟雾'} ${Math.ceil(e.until-time)}s`));}
    }
    if(time-e.t>2)continue;
    if(e.kind==='move'){
     const path=paths[e.source+'|'+e.node];if(path)trailLayer.append(svgNode('path',{d:pathData(path),fill:'none',stroke:COLORS[actors[e.actor].team],'stroke-width':3,'stroke-dasharray':'8 9',opacity:.35*(1-(time-e.t)/2)}));
    }
    if(e.kind==='hit'&&time-e.t<.7){const a=actors[e.actor],v=actors[e.target],p=position(a),q=position(v);effectLayer.append(svgNode('line',{x1:p[0],y1:p[1],x2:q[0],y2:q[1],stroke:COLORS[a.team],'stroke-width':2,opacity:.8}),svgNode('text',{x:q[0]+13,y:q[1]-14,fill:'#ff9b87','font-size':11},'−'+e.damage));}
    if(e.kind==='utility'&&time-e.t<1.2){const p=position(actors[e.actor]);effectLayer.append(svgNode('circle',{cx:p[0],cy:p[1],r:20+(time-e.t)*30,fill:'#e5efbd','fill-opacity':.07,stroke:'#e5efbd','stroke-opacity':.35,'stroke-width':2}));}
   }
   for(const a of Object.values(actors)){
    const [x,y]=position(a),number=Number(a.aid.split(':')[1])+1,alive=a.hp>0,color=COLORS[a.team],g=svgNode('g',{});
    if(alive){
     if(a.blindUntil>time)g.append(svgNode('circle',{cx:x,cy:y,r:22,fill:'#fff9d1','fill-opacity':.8}));
     g.append(svgNode('circle',{cx:x,cy:y,r:selected===a.aid?(modern?12:16):(modern?9:12),fill:selected===a.aid?'#eef5ef':'#0e171e',stroke:color,'stroke-width':selected===a.aid?3:2}));
     g.append(svgNode('text',{x,y:y+4,'text-anchor':'middle',fill:selected===a.aid?'#111923':color,'font-size':11,'font-weight':700},number));
     g.append(svgNode('rect',{x:x-12,y:y+16,width:24,height:3,rx:1,fill:'#17212a'}),svgNode('rect',{x:x-12,y:y+16,width:24*a.hp/100,height:3,rx:1,fill:a.hp<30?'#ff846f':color}));
    }else g.append(svgNode('path',{d:`M${x-5},${y-5}l10,10 M${x+5},${y-5}l-10,10`,stroke:color,'stroke-width':2,opacity:.35}));
    if((showNames||selected===a.aid)&&alive){const labelY=y+(a.team===0?-25-(number%2)*18:35+(number%2)*18);g.append(svgNode('rect',{x:x-28,y:labelY-11,width:56,height:15,rx:3,fill:'#09111b','fill-opacity':.9}),svgNode('text',{x,y:labelY,'text-anchor':'middle',fill:color,'font-size':8.5,textLength:48,lengthAdjust:'spacingAndGlyphs'},a.name.slice(0,10)));}
    g.append(svgNode('title',{},`${a.name} · ${a.role} · ${a.hp} HP · ${WEAPONS[a.weapon]}`));g.addEventListener('pointerdown',e=>e.stopPropagation());g.addEventListener('click',()=>selectActor(a.aid));actorLayer.append(g);
    const cell=cells[a.aid];cell.b.classList.toggle('dead',!alive);cell.b.classList.toggle('selected',selected===a.aid);cell.bar.value=a.hp;cell.status.textContent=alive?(a.blindUntil>time?'致盲 · ':'')+a.hp+' HP · '+WEAPONS[a.weapon]:'阵亡';
   }
   if(bomb){const [x,y]=nodes[bomb];effectLayer.append(svgNode('rect',{x:x+40,y:y-65,width:60,height:24,rx:4,fill:'#7c302c'}),svgNode('text',{x:x+70,y:y-49,'text-anchor':'middle',fill:'#ffe1c4','font-size':12},'C4 '+Math.max(0,Math.ceil(explodeAt-time))+'s'));}
   if(selected){const a=actors[selected];selectedInfo.textContent=`${a.name} · ${a.role} · ${layout.labels[a.node]} · ${a.hp>0?a.hp+' HP / '+WEAPONS[a.weapon]+(a.kit?' / 拆弹器':'')+(a.grenades?' / 道具 '+a.grenades.length:''):'已阵亡'}`;selectedInfo.classList.toggle('team-1',a.team===1);}
   else selectedInfo.textContent='选择队员，查看位置、生命值和当前武器。';
  }
  return {draw};
 }
 return {create};
})();

(() => {
 const modeName={training:'训练赛',friendly:'友谊赛',academy_friendly:'青训友谊赛',ranked:'排位赛',exhibition:'战队模拟',world:'挑战真实战队',tourney:'群赛事'};
 const teamLabel=(m,i)=>m.names[i]+(m.world&&i===1?' 【真实战队】':'');
 const statusName={invite:'等待应战',veto:'地图禁选',side:'选择攻守',prep:'回合准备',playback:'回合回放',native_queued:'原游戏任务排队',native_running:'原游戏比赛进行中',quick:'快速结算中',finished:'系列赛结束',cancelled:'已取消'};
 const EMSIM='emsim-1.0',EMQUICK='emquick-1.0';
 const engineName=e=>e===EMSIM?'3D 模式':e===EMQUICK?'快速模式':e==='em2026-1.1.6'?'原游戏':'旧版 '+e;
 const reasonName={elimination:'全歼',timeout:'时间耗尽',defuse:'拆除炸弹',explosion:'炸弹爆炸'};
 const grenadeName={smoke:'烟雾',flash:'闪光',he:'HE',molotov:'燃烧瓶',incendiary:'燃烧弹',decoy:'诱饵'};
 const tacticName={default:'默认控图',execute:'爆弹进点',split:'中路夹击',fake:'假打转点',contact:'静步接触',rush:'快攻',push:'非常规前压',stack:'重防一侧',retake:'放点回防'};
 const weaponName={pistol:'手枪',heavy:'重型手枪',smg:'冲锋枪',rifle:'步枪',awp:'AWP',ak47:'AK-47',m4a4:'M4A4',mp9:'MP9',mac10:'MAC-10'};
 let manager=window.CSLogin?.token()||'',uid=null,selected=null,current=null,busy=false,pairing=null,revision='',frameRev='',worldPick='',replayChoice='',replayKey='',replayTimer=null,clockOffset=0,deadline=null,board=[],loadingMatch=false,pairPolling=false;
 let statsMatchId=null,statsIndex=null,seriesSource=null,seriesData=null;
 const view=$('matchesView');
 const intro=el('div','match-intro'),introText=el('div','match-intro-text');introText.append(el('div','eyebrow','MATCH DAY / BEST OF THREE'),el('h2','','把梦之队带上赛场。'),el('p','','选定阵容与地图：3D 模式逐回合模拟并可回放。先赢两图，拿下这一场。'));
 const account=el('div','match-account'),pairBox=el('div','pair-box');pairBox.hidden=true;intro.append(introText,account);
 const toolbar=el('div','match-toolbar'),errors=el('div','notice');errors.hidden=true;errors.setAttribute('role','alert');
 // 发起新对战: one collapsible launcher with mode tabs (replaces the flat toolbar + always-open club panel)
 let launchMode=sessionStorage.getItem('cs-launch')||'training';
 const opponents=createOpponentPicker(gid,token);
 const academyOpponents=createOpponentPicker(gid,token,true);
 // 开局托管 / 手操 (2026-11-19): a per-match choice that starts at the manager's saved default (view.auto_pref);
 // undefined autoPref = backend without the feature -> old form (quick-mode 自动禁图 box)
 let autoPref,startAuto=(()=>{const v=sessionStorage.getItem('cs-start-auto:'+gid);return v==='1'?true:v==='0'?false:null;})();
 const autoKnown=()=>autoPref===true||autoPref===false,autoNow=()=>startAuto===null?autoPref:startAuto,autoOpt=()=>autoKnown()?{auto:autoNow()}:{};
 function autoSwitch(){
  const box=el('div','auto-switch');
  const draw=()=>{box.replaceChildren(el('span','auto-label','开局'));
   for(const [v,t,hint]of [[false,'手操','禁图、选边和每回合指令由你操作'],[true,'托管','禁图、选边和每回合都由智能托管；比赛中可随时 #托管 关']]){
    const on=autoNow()===v,b=button(t,()=>{startAuto=v;sessionStorage.setItem('cs-start-auto:'+gid,v?'1':'0');draw();},'auto-seg'+(on?' on':''));b.title=hint;b.setAttribute('aria-pressed',String(on));box.append(b);}
   if(autoNow()!==autoPref)box.append(button('设为默认',async()=>{try{const r=await api('action',{nonce:crypto.randomUUID(),payload:{action:'auto_pref',enabled:autoNow()}});autoPref=r.auto_pref;startAuto=null;sessionStorage.removeItem('cs-start-auto:'+gid);draw();}catch(e){error(e);}},'quiet auto-save'));
   else box.append(el('small','auto-default','默认'+(autoPref?'托管':'手操')+' · #默认托管 开|关'));};
  draw();return box;}
 const clubPanel=el('details','match-launcher');clubPanel.open=sessionStorage.getItem('cs-launch-open')==='1';clubPanel.addEventListener('toggle',()=>sessionStorage.setItem('cs-launch-open',clubPanel.open?'1':'0'));
 const launchSummary=el('summary','');launchSummary.append(el('strong','','＋ 发起新对战'),el('span','','训练赛 · 挑战群友 · 青训约战 · 真实战队 · 战队模拟'));
 const launchTabs=el('div','launch-tabs'),clubBody=el('div','club-sim-body');clubPanel.append(launchSummary,launchTabs,toolbar,clubBody);
 let clubs=[],mapPool=[],clubKey='';
 const layout=el('div','match-layout'),sidebar=el('aside','match-sidebar'),list=el('div','match-list'),ranking=el('div','match-ranking'),arena=el('section','match-arena');
 const practice=button('继续我的训练赛',()=>{selected=ownTraining;replayChoice='';revision='';setDrawer(false);load();},'outline');
 let ownTraining=null;practice.hidden=true;
 let mine=false, pages=[null], nextPage=null, pageRequest=0, pageBusy=false, refreshedAt=0, groupMatches=[];
 const scope=el('div'), pager=el('div','auto-switch');
 const prev=button('上一页',()=>{pages.pop();loadMine();},'quiet'), pageLabel=el('small'), next=button('下一页',()=>{pages.push(nextPage);loadMine();},'quiet');
 pager.append(prev,pageLabel,next);pager.hidden=true;
 function drawScope(){scope.replaceChildren(matchScopeButtons(mine,changeScope));}
 drawScope();
 sidebar.append(practice,el('h3','','群内赛程'),scope,list,pager,el('h3','','排位榜'),ranking);layout.append(sidebar,arena);
 // 赛程 / 排位榜 live in a slide-out drawer so the match (and its replay) gets the full page width
 sidebar.id='matchDrawer';const drawerBtn=button('☰ 群内赛程 · 排位榜',()=>setDrawer(!layout.classList.contains('drawer-open')),'drawer-toggle');drawerBtn.setAttribute('aria-expanded','false');drawerBtn.setAttribute('aria-controls','matchDrawer');
 const drawerClose=button('×',()=>setDrawer(false),'drawer-close');drawerClose.setAttribute('aria-label','收起赛程');sidebar.prepend(drawerClose);
 const scrim=el('div','drawer-scrim');scrim.addEventListener('click',()=>setDrawer(false));layout.prepend(drawerBtn);layout.append(scrim);
 function setDrawer(on){layout.classList.toggle('drawer-open',on);drawerBtn.setAttribute('aria-expanded',String(on));if(on){drawerClose.focus();refreshMine();}else if(document.activeElement&&sidebar.contains(document.activeElement))drawerBtn.focus();}
 sidebar.addEventListener('click',e=>{if(e.target.closest('.match-card'))setDrawer(false);});
 document.addEventListener('keydown',e=>{if(e.key==='Escape'&&layout.classList.contains('drawer-open'))setDrawer(false);});
 const rulesBox=el('details','match-rules');rulesBox.append(el('summary','','规则与命令'));view.append(intro,pairBox,clubPanel,errors,layout,rulesBox);
 rulesBox.append(button('复制 #对局帮助',()=>copy('#对局帮助'),'quiet'),el('p','detail-note','规则：禁选/选边 30 秒，超时自动执行；MR12，12:12 进入 MR3 加时。3D 模式（emsim，原版实时比赛复刻）逐回合指挥并可回放。选手属性来自 iamgri mod 4.1.1 数据库。梦之队比赛期间锁定上阵阵容，替补和同名闲置副本可以出售；战队模拟不占用卡片，不计资金与排位。QQ 发送 #挑战战队 队名（如 NAVI、Vitality）用梦之队挑战 mod 数据库里的真实战队，同样不计资金与排位；#战队列表 查看可挑战的战队。'));
 async function api(kind,body,query=''){
  const session=manager;
  const r=await fetch(`/cs-league/match/${gid}/${kind}${query}`,{method:body?'POST':'GET',headers:{Authorization:'Bearer '+token,'X-Manager-Token':manager,...(body?{'Content-Type':'application/json'}:{})},body:body?JSON.stringify(body):undefined,cache:'no-store'});
  let result;try{result=await r.json();}catch{throw new Error('对战服务暂时无法连接。');}
  if(!r.ok){if(r.status===401&&session&&session===manager&&session===CSLogin.token())CSLogin.expired();throw new Error(result.error||'请求失败');}return result;
 }
 // the session lives in web/login.js (shared header login); follow its changes, in this tab or another
 addEventListener('cs-login',e=>{const v=e.detail?.token||'';if(v===manager)return;manager=v;uid=null;ownTraining=null;practice.hidden=true;selected=null;current=null;arena.replaceChildren();mine=false;resetMine();drawScope();list.replaceChildren();revision='';frameRev='';startAuto=null;sessionStorage.removeItem('cs-start-auto:'+gid);autoPref=null;renderAccount();load().catch(()=>{});});
 function error(e){errors.textContent=e.message||String(e);errors.hidden=false;}
 async function act(payload){if(busy)return;busy=true;errors.hidden=true;try{const r=await api('action',{nonce:crypto.randomUUID(),payload:{...(current?{id:current.id,rev:current.rev}:{}),...payload}});selected=r.id;revision='';await load();}catch(e){error(e);}finally{busy=false;}}
 function controlsButton(text,payload,cls='outline'){return button(text,()=>act(payload),cls);}
 function renderAccount(){
  account.replaceChildren(el('span','',uid?`经理：${name(uid)} · QQ ${uid}`:'观战模式 · 登录后可指挥自己的战队'));
  if(!uid)account.append(button('登录经理',login,'primary'));   // 退出 is in the header
  const opts=el('div','launch-opts');if(autoKnown())opts.append(autoSwitch());
  launchTabs.replaceChildren();
  for(const [k,label,hint]of [['training','训练赛','临时选手补位 · 不耗卡'],['group','挑战群友','排位 / 友谊赛'],['academy','青训约战','双方青训首发 · BO3'],['world','真实战队','挑战职业战队'],['club','战队模拟','任选两队对战']]){const b=button('',()=>{launchMode=k;sessionStorage.setItem('cs-launch',k);renderAccount();},'launch-tab'+(launchMode===k?' selected':''));b.append(el('strong','',label),el('small','',hint));launchTabs.append(b);}
  clubBody.hidden=launchMode!=='club';toolbar.hidden=launchMode==='club';toolbar.replaceChildren();
  if(launchMode==='training'){
   const go=button('开始 BO3 训练赛',()=>act({action:'create',mode:'training',...autoOpt()}),'primary');go.disabled=!uid;
   toolbar.append(el('p','launch-hint','训练赛用临时真实选手补齐空位，不消耗卡片，也不影响游戏资金。'),opts,el('div','launch-row'));toolbar.lastChild.append(go);
  }else if(launchMode==='group'){
   const challenge=mode=>{if(!uid){login();return;}if(opponents.target)act({action:'create',mode,target:opponents.target,...autoOpt()});};
   const row=el('div','launch-row');
   opponents.mount(row,uid,[button('发起排位',()=>challenge('ranked'),'primary'),button('友谊赛',()=>challenge('friendly'),'outline')]);
   const hint=el('p','launch-hint','排位赛计 Elo 与奖金，友谊赛不计分。对方开启自动应战时可直接开赛。若你在本群已累计赢过对方两场，则需等待对方确认。手动邀请 5 分钟内有效。 ');
   const settings=el('a','','自动应战设置');settings.href='/cs-league/g/'+gid+'/draw?tab=lineup#'+encodeURIComponent(token);
   hint.append(settings);toolbar.append(hint,opts,row);
  }else if(launchMode==='academy'){
   const row=el('div','launch-row');
   const challenge=()=>{if(academyOpponents.target)act({action:'create',mode:'academy_friendly',target:academyOpponents.target,...autoOpt()});};
   academyOpponents.mount(row,uid,[button('邀请青训队',challenge,'primary')],!uid);
   toolbar.append(el('p','launch-hint','双方各派五名青训首发，使用各自的青训教练。对方须在 5 分钟内接受邀请。友谊赛不计 Elo 和奖金。'),opts,row);
  }else if(launchMode==='world'){
   // Real iamgri team challenge (same as QQ #挑战战队): no Elo / money, counted in #战绩. List loaded once on demand.
   const worldSelect=createWorldTeamPicker(error,worldPick);
   worldSelect.addEventListener('change',()=>{worldPick=worldSelect.value;});
   const challengeWorld=()=>{if(!uid){login();return;}if(!worldSelect.value)return error(new Error('先选择一支真实战队。'));act({action:'create',mode:'world',team:worldSelect.value,...autoOpt()});};
   const row=el('div','launch-row');row.append(worldSelect,button('挑战真实战队',challengeWorld,'primary'));
   toolbar.append(el('p','launch-hint','用梦之队挑战现役战队或历史阵容。结果计入 #战绩，不计 Elo 与奖金。'),opts,row);
  }
  if(!uid&&launchMode!=='club')toolbar.append(el('p','detail-note','访客模式只能观战。点右上角“登录经理”后可以发起对战。'));
 }
 function renderClubs(){
  const key=JSON.stringify([uid,clubs,mapPool]);if(key===clubKey)return;clubKey=key;
  clubBody.replaceChildren(el('p','detail-note','使用当前卡池的战队阵容与 iamgri mod 数据库属性，位置按数据库角色自动安排。双方由原版 AI 指挥，模拟赛不改变库存、资金和 Elo。'));
  if(!clubs.length){clubBody.append(el('p','','正在读取战队名单…'));return;}
  const grid=el('div','club-sim-grid'),selects=[];
  for(const [i,label]of ['主队','客队'].entries()){
   const box=el('label','club-choice'),select=el('select'),roster=el('span','detail-note');select.setAttribute('aria-label',label+'战队');
   for(const c of clubs){const opt=new Option(c.name+(c.available?'':' · '+c.reason),c.id);opt.disabled=!c.available;select.append(opt);}
   const available=clubs.filter(c=>c.available);select.value=available.find(c=>c.name===(i?'Spirit':'Vitality'))?.id||available[i]?.id||'';
   const show=()=>{roster.textContent=clubs.find(c=>c.id===select.value)?.players.map(p=>p.name).join(' / ')||'';};select.addEventListener('change',show);show();
   box.append(el('strong','',label),select,roster);grid.append(box);selects.push(select);
  }
  const plan=el('select');plan.setAttribute('aria-label','模拟赛地图方案');plan.append(new Option('随机三图 · 每场重新选图','random'),new Option('手动指定三图','custom'));
  const mapFields=el('div','club-map-fields');mapFields.hidden=true;const mapSelects=[];
  for(let i=0;i<3;i++){const label=el('label'),select=el('select');select.setAttribute('aria-label','模拟赛第'+(i+1)+'张地图');for(const map of mapPool)select.append(new Option(map,map));select.value=['Mirage','Inferno','Nuke'][i];label.append(el('span','','地图 '+(i+1)),select);mapFields.append(label);mapSelects.push(select);}
  plan.addEventListener('change',()=>{mapFields.hidden=plan.value!=='custom';});
  const options=el('div','club-sim-grid'),mapPlan=el('label','club-choice');mapPlan.append(el('strong','','地图方案'),plan);options.append(mapPlan);
  const start=button('开始战队 BO3 模拟',()=>{if(selects[0].value===selects[1].value)return error(new Error('请选择两支不同的战队。'));const maps=mapSelects.map(s=>s.value);if(plan.value==='custom'&&new Set(maps).size!==3)return error(new Error('三张地图不能重复。'));act({action:'create',mode:'exhibition',clubs:selects.map(s=>s.value),...(plan.value==='custom'?{maps}:{})});},'primary');start.disabled=!uid;
  clubBody.append(grid,options,mapFields,start,el('p','detail-note',uid?'每人同时可运行一场战队模拟；第三图仅在 1:1 时进行。':'登录经理后可以发起模拟。'));
 }
 function login(){window.CSLogin?.open('登录后可以发起对战、指挥自己的战队。');}
 function pairPoll(){}   // pairing moved to web/login.js
 function resetMine(){pageRequest++;pages=[null];nextPage=null;refreshedAt=0;pageBusy=false;pager.hidden=true;}
 function changeScope(personal){
  if(personal&&!CSLogin.require('登录后可以查看自己的对局。'))return;
  if(personal===mine)return;
  mine=personal;resetMine();drawScope();
  if(!mine){renderList(groupMatches);load();return;}
  selected=null;current=null;revision='';frameRev='';replayChoice='';arena.replaceChildren();clearInterval(replayTimer);
  loadMine();
 }
 function refreshMine(){if(mine&&!pageBusy&&pages.length===1&&Date.now()-refreshedAt>30000)loadMine(true);}
 async function loadMine(background=false){
  const request=++pageRequest, session=manager, query=new URLSearchParams({section:'matches'});
  const valid=()=>mine&&request===pageRequest&&manager===session&&CSLogin.token()===session;
  if(pages.at(-1)!=null)query.set('before',pages.at(-1));
  pageBusy=true;prev.disabled=next.disabled=true;
  if(!background){list.replaceChildren(el('p','','正在读取个人对局…'));pager.hidden=true;}
  try{
   const r=await fetch('/cs-league/profile/'+gid+'?'+query,{headers:{Authorization:'Bearer '+token,'X-Manager-Token':session},cache:'no-store'});
   if(!valid())return;
   if(r.status===401){CSLogin.expired();return;}
   if(!r.ok)throw new Error('读取个人对局失败。');
   const result=await r.json();if(!valid())return;
   nextPage=result.next_before;const entries=result.entries;
   if(selected==null&&entries.length){selected=entries[0].id;load();}
   if(!selected&&!entries.length)arena.replaceChildren(el('p','match-empty','还没有你的对局。'));
   list.replaceChildren();
   for(const m of entries){
    const card=button('',()=>{selected=m.id;replayChoice='';revision='';markSelected();load();},'match-card');card.dataset.mid=m.id;
    const resultLabel=m.status==='finished'&&m.won!=null?(m.won?'胜':'负'):(statusName[m.status]||m.status);
    card.append(el('small','',`#${m.id} / ${modeName[m.mode]||'对战'} / ${resultLabel}`),el('strong','','对手 · '+(m.peer||'待定')),el('span','',[m.score.join(' : '),ledgerTime.format(m.created*1000)].filter(Boolean).join(' · ')));list.append(card);
   }
   markSelected();if(!entries.length)list.append(el('p','','暂无个人对局。'));
   pager.hidden=pages.length===1&&nextPage==null;pageLabel.textContent='第 '+pages.length+' 页';
   prev.disabled=pages.length===1;next.disabled=nextPage==null;
  }catch(e){if(valid()){list.replaceChildren(el('p','','读取个人对局失败。'),button('重试',()=>loadMine()));pager.hidden=true;}}
  finally{if(valid()){pageBusy=false;refreshedAt=Date.now();}}
 }
 function markSelected(){for(const card of list.querySelectorAll('[data-mid]'))card.classList.toggle('active',card.dataset.mid===String(selected));}
 function renderList(items){
  if(!mine){
  list.replaceChildren();if(!items.length)list.append(el('p','','暂无群内赛程。'));
  for(const m of items){const b=button('',()=>{selected=m.id;replayChoice='';revision='';load();},'match-card'+(m.id===selected?' active':''));b.append(el('small','',`#${m.id} / ${modeName[m.mode]} / ${engineName(m.engine)} / ${statusName[m.status]||m.status}`),el('strong','',teamLabel(m,0)+' vs '+teamLabel(m,1)),el('span','',`${m.series.join(' : ')}${m.score?' · '+m.map_name+' '+m.score.join(':'):''}`));list.append(b);}
  }
  ranking.replaceChildren();if(!board.length)ranking.append(el('p','','初始 Elo 1000，等待首场排位。'));
  board.forEach((r,i)=>{const row=el('div','rank-row');row.append(el('span','',`${i+1}. ${r.name||name(r.uid)}`),el('strong','',r.elo),el('small','',`${r.wins}胜 ${r.losses}负`));ranking.append(row);});
 }
 async function load(){
  if(!gid||!token||tab!=='matches'||loadingMatch)return;
  const session=manager;
  loadingMatch=true;try{
   const r=await api('view');if(session!==manager)return;
   ownTraining=r.own_training;practice.hidden=!ownTraining;
   const prefChanged=r.auto_pref!==autoPref;autoPref=r.auto_pref;if(uid!==r.uid||prefChanged){uid=r.uid;revision='';renderAccount();}board=r.ratings;clubs=r.clubs||[];mapPool=r.map_pool||[];renderClubs();
   groupMatches=r.matches;
   if(!mine&&!selected)selected=ownTraining||r.matches.find(m=>uid&&m.uids.includes(uid)&&!['finished','cancelled'].includes(m.status))?.id||r.matches[0]?.id;
   renderList(groupMatches);
   if(mine){if(layout.classList.contains('drawer-open'))refreshMine();markSelected();if(!selected)return;}
   if(!selected){arena.replaceChildren(el('div','match-empty','你的第一场 BO3，从这里开始。'),el('p','','训练赛用临时真实选手补齐空位，不消耗卡片，也不影响游戏资金。'));return;}
   const mid=selected, choice=replayChoice;
   const d=await api('view',null,'?id='+mid+(choice?'&replay='+encodeURIComponent(choice):''));if(session!==manager||selected!==mid||choice!==replayChoice)return;current=d.match;clockOffset=d.server_time-Date.now()/1000;deadline=current.deadline;renderMatch();
  }catch(e){if(session===manager)error(e);}finally{loadingMatch=false;if(session!==manager)load();}
 }
 // Keep a section's current height while it is rebuilt (the v7 replay map loads asynchronously), so the page
 // does not shrink and the browser does not move the scroll position.
 function hold(n){if(!n)return;n.style.minHeight=n.offsetHeight+'px';clearTimeout(n._hold);n._hold=setTimeout(()=>{n.style.minHeight='';},2500);}
 function frame(){
  clearInterval(replayTimer);replayKey='';arena.replaceChildren();
  for(const [tag,id,cls]of [['div','matchScore','match-score'],['div','matchMaps','match-maps'],['div','matchPhase','match-phase'],['div','matchLineups','match-lineups'],['div','matchReplay','match-replay'],['div','matchControls','match-controls'],['div','matchStats','match-stats'],['div','matchDuels','match-duels']]){const n=el(tag,cls);n.id=id;arena.append(n);}
 }
 function renderMatch(){
  const m=current,key=m.id+'|'+m.status+'|'+m.map_index+'|'+(m.completed.at(-1)?.round||0)+'|'+uid+'|'+(m.me?.team??'spectator')+'|'+m.turn+'|'+m.veto.length;
  // Only another match / viewer clears the whole arena.  A new phase or round refreshes the affected sections in
  // place, so live updates no longer collapse the page (scroll jumps) or restart an older round being watched.
  const fkey=m.id+'|'+uid+'|'+(m.me?.team??'spectator');if(frameRev!==fkey){frame();frameRev=fkey;}
  const rebuilding=revision!==key;
  if(rebuilding)revision=key;
  const bestOf=m.tourney?.best_of||3;
  const score=$('matchScore');score.replaceChildren();
  for(const i of [0,1]){const team=el('div','score-team team-'+i);team.append(el('small','',i===0?'HOME / 主队':'AWAY / 客队'),el('h3','',m.names[i]),el('strong','',m.series[i]));if(m.world&&i===1)team.append(el('span','chip gold',m.world.source==='historical'?'历史阵容 · 传奇卡':'真实战队 · mod 数据库'),el('small','world-team-note',[m.world.name,m.world.country,m.world.ers?'ERS '+m.world.ers:'',`平均★${Number(m.world.stars).toFixed(2)}`].filter(Boolean).join(' · ')));if(m.completed.length){const active=m.completed.at(-1);const ct=m.status==='playback'?active.history.at(-1)?.ct:active.ct;if(ct!=null)team.append(el('small','',i===ct?'CT · 防守':'T · 进攻'));}if(m.winner===i)team.append(el('span','chip','WINNER'));score.append(team);if(i===0)score.append(el('div','score-vs','BO'+bestOf));}
  $('matchMaps').replaceChildren();
  if(statsMatchId!==m.id){statsMatchId=m.id;statsIndex=replayChoice?Number(replayChoice.split(':')[0]):null;}
  const viewing=m.status==='finished'&&!m.quick&&!m.native?statsIndex:(replayChoice?Number(replayChoice.split(':')[0]):m.completed.length-1);
  for(let i=0;i<bestOf;i++){const info=m.maps[i],played=m.completed[i],last=played?.history?.at(-1)?.number,hasStats=m.status==='finished'&&!m.quick&&!m.native&&played?.round>0,c=el((last&&!m.quick)||hasStats?'button':'div','map-card'+(i===m.map_index?' current':'')+(played&&i===viewing?' viewing':''));if(c.tagName==='BUTTON'){c.type='button';c.title='查看 '+played.name+' 的回放与本图数据';c.addEventListener('click',()=>{if(hasStats)statsIndex=i;if(last){replayChoice=i+':'+last;load();}else renderMatch();});}c.append(el('small','',`MAP 0${i+1}`),el('strong','',info?.name||'待选图'),el('span','',played?played.score.join(' : '):i===bestOf-1?'决胜图 · 必要时进行':m.quick?'快速结算':'选图方对手选择攻守'));$('matchMaps').append(c);}
  const phase=$('matchPhase');phase.replaceChildren(el('span','chip',modeName[m.mode]),el('span','chip',engineName(m.engine)),el('strong','',statusName[m.status]||m.status));if(m.status==='finished'&&m.completed.length){phase.append(button('查看全图数据',()=>{if(!m.native&&!m.quick){statsIndex=null;renderMatch();}$('matchStats').scrollIntoView({block:'start'});},'outline small'));}const timer=el('span','match-timer');timer.id='matchTimer';phase.append(timer);updateClock();
  if(m.status==='finished'){
   phase.append(el('p','',`${m.names[m.winner]} 获胜${m.forfeit?'（对手认输）':''}。`));
   if(m.settlement?.rated)phase.append(el('p','',m.names.map((n,i)=>`${n}：Elo ${m.settlement.elo_delta[i]>=0?'+':''}${m.settlement.elo_delta[i]}，奖金 ${cash(m.settlement.rewards[i])}`).join(' / ')));
   else if(m.settlement?.reason)phase.append(el('p','',m.settlement.reason+'，本场不重复计分或发奖。'));
   if(m.mode==='world')phase.append(el('p','detail-note','挑战真实战队：不计 Elo 与奖金，不占每日排位次数；结果计入 #战绩 的“对真实战队”胜负。'));
   if(m.tourney){phase.append(el('p','detail-note',`${m.tourney.event} · ${m.tourney.round} · 群赛事系列赛（3D 模式，双方托管，自动禁图）。赛事奖金和积分在该届赛事结束后结算。`+(m.replay_pruned?' 逐回合回放已过保留期，比分与数据仍可查看。':'')),button('← 返回赛事',()=>document.querySelector('[data-tab="tourneys"]')?.click(),'quiet'));}
  }
  if(m.coach_status)phase.append(el('p','detail-note',m.names.map((n,i)=>n+'：'+({manual:'手动指挥',adaptive:'自动指挥 · 每回合调整',legacy:'旧版托管 · 沿用既定战术',original:'原游戏自动指挥',original_ai:'原版 AI 托管',smart:'智能托管 · 只用己方可见信息',quick:'快速结算 · 无局内指挥'}[m.coach_status[i]])).join(' / ')));
  if(m.coach_status?.includes('legacy'))phase.append(el('p','detail-note',['finished','cancelled'].includes(m.status)?'这是旧版比赛记录，更新不会重算历史战术和结果。':'已开启的 v4 托管将在下一回合准备时接入自动指挥。'));
  if(m.status==='cancelled')phase.append(el('p','',m.reason));
  if(rebuilding)renderControls();  // below the replay: its prep/playback height swing no longer moves the replay
  if(rebuilding)renderLineups();
  if(m.me&&$('ownEconomy'))renderEconomy();
  if($('autoButton')&&!m.quick)$('autoButton').textContent=m.auto[m.me.team]?'关闭托管':'开启托管';
  if($('readyState'))$('readyState').textContent=m.ready[m.me.team]?'本回合已准备':'尚未准备 · 超时沿用已提交战术';
  if($('pauseButton'))$('pauseButton').disabled=!!m.me.pause_used;
  if(m.native){renderNative();return;}
  if(m.quick){renderQuick();if(rebuilding)renderDuels();return;}
  if(m.completed.length){renderReplay();renderStats();}
  else if(m.status==='finished')$('matchStats').replaceChildren(el('p','detail-note','本场没有已打地图的统计记录。'));
  if(rebuilding){hold($('matchDuels'));renderDuels();}
 }
 function renderLineups(){
  // both starting fives with photos (card photo / cached db portrait / silhouette), position and mod stars - every mode
  const m=current,host=$('matchLineups');host.replaceChildren();if(!m.rosters?.length)return;
  const lineupInfo=p=>{const pid=String(p.id||'').split('~')[0],card=data?.players?.[pid];
   return {photo:p.photo||(!m.world&&pid&&!pid.startsWith('w-')?'/cs-league/photo/'+encodeURIComponent(pid):null),country:p.country||card?.country,stars:p.stars??card?.mod_rating?.stars};};
  for(const team of [0,1]){
   const box=el('div','lineup team-'+team);box.append(el('h4','',teamLabel(m,team)+(m.world?.source==='historical'&&team===1?' · 历史首发':m.world&&team===1?' · 首发（mod 首发顺序：'+(m.world.start||[]).join('、')+'）':m.mode==='exhibition'?' · 首发':' · 梦之队')));
   const row=el('div','lineup-players');
   for(const p of m.rosters[team]){
    const info=lineupInfo(p),cell=el('div','lineup-player'),pic=img(info.photo||'/cs-league/static/silhouette.svg','lineup-photo',p.name);pic.addEventListener('error',()=>{pic.src='/cs-league/static/silhouette.svg';},{once:true});
    cell.append(pic,el('strong','',p.name),el('small','',p.role+(p.reserve_penalty?' · 替补 −'+p.reserve_penalty:'')+(info.country?' · '+info.country:'')),el('small','',info.stars!=null?`★${Number(info.stars).toFixed(2)}`+(p.position_from?' · '+p.position_from:'')+(p.temporary?' · 临时':''):(p.temporary?'临时':'')));
    if(p.coach_penalty)cell.append(el('small','coach-pen','教练 −'+Math.abs(p.coach_penalty)));   // 教练卡: the shown attributes already include it
    row.append(cell);
   }
   box.append(row);
   {const cp=m.rosters[team].find(p=>p.coach_penalty!=null)?.coach_penalty;if(cp!=null)box.append(el('p','detail-note coach-note',cp?`教练扣分：首发每项属性 −${Math.abs(cp)}（显示的属性已扣除）`:'教练：S 档，属性不扣分'));}
   host.append(box);
  }
 }
 function renderControls(){
  const m=current,c=$('matchControls'),mine=m.me,team=mine?.team;c.replaceChildren();
  if(m.status==='veto'){
   c.append(el('h3','',`${m.names[m.turn]}：${m.veto_kind==='ban'?'禁用':'选择'}一张地图`));
   const grid=el('div','veto-grid');for(const map of m.remaining){const b=controlsButton(map,{action:'veto',map},'map-option');b.disabled=team!==m.turn;grid.append(b);}c.append(grid);
   c.append(el('p','detail-note',m.veto.map(v=>`${m.names[v.team]} ${v.kind==='ban'?'禁':'选'} ${v.map}`).join(' · ')||'禁 → 禁 → 选 → 选 → 禁 → 禁 → 剩余决胜图'));
  }
  if(m.status==='side'){c.append(el('h3','',`${m.maps[m.side_index].name} · ${m.names[m.turn]} 选择起始阵营`));for(const side of ['CT','T']){const b=controlsButton(side==='CT'?'先防守 CT':'先进攻 T',{action:'side',side});b.disabled=team!==m.turn;c.append(b);}}
  if(m.status==='invite'){
   c.append(el('p','','等待对手接受，5 分钟后自动取消。邀请期间双方阵容冻结。'));
   if(team===1){if(autoKnown())c.append(autoSwitch());c.append(button('接受 BO3 挑战',()=>act({action:'accept',...autoOpt()}),'primary'),controlsButton('拒绝',{action:'decline'}));}
   if(team===0)c.append(controlsButton('取消邀请',{action:'cancel'}));
  }
  if(!mine){c.append(el('p','detail-note','当前为观战视角。只有参赛经理登录后能下达指令。'));return;}
  if(['finished','cancelled'].includes(m.status))return;
  if(m.quick){
   const actions=el('div','match-actions');
   if(m.status==='veto'){const auto=button(m.auto[team]?'取消自动禁图':'自动禁图（立即结算）',()=>act({action:'auto',enabled:!current.auto[current.me.team]}),'quiet');auto.id='autoButton';actions.append(auto);}
   if(m.status!=='invite'&&m.mode!=='exhibition')actions.append(button('认输',()=>{if(confirm('确定认输并结束本场 BO3 吗？排位仍计 Elo，认输双方不发奖金。'))act({action:'forfeit',confirm:true});},'quiet'));
   c.append(actions,el('p','detail-note','快速模式：禁图结束后由 emquick（iamgri mod 快速结算模型）一次结算整场 BO3，无选边、回合指令和回放。'));
   return;
  }
  if(m.native){
   if(['native_queued','native_running'].includes(m.status)){
    c.append(el('p','detail-note','电竞经理原游戏自动安排局内战术、购买与道具，比分和战绩持续更新。'));
    if(m.mode!=='exhibition')c.append(button('认输',()=>{if(confirm('确定认输并结束本场 BO3 吗？'))act({action:'forfeit',confirm:true});},'quiet'));
   }
   return;
  }
  const actions=el('div','match-actions');
  // Read latest server state instead of closing over an old auto value.
  const autoLive=button(m.auto[team]?'关闭托管':'开启托管',()=>act({action:'auto',enabled:!current.auto[current.me.team]}),'quiet');autoLive.id='autoButton';actions.append(autoLive);
  if(m.status!=='invite')actions.append(button('认输',()=>{if(confirm('确定认输并结束本场 BO3 吗？排位仍计 Elo，认输双方不发奖金。'))act({action:'forfeit',confirm:true});},'quiet'));
  c.append(actions,el('p','detail-note',m.engine.startsWith('3.')?'此旧版比赛的托管沿用当前战术；新比赛支持自动指挥。':'开启托管：按本队经济、地图和已结束回合自动选择战术与方向。训练赛 AI 也会自动调整。'));
  if(mine.auto_plan)c.append(el('p','detail-note',`自动指挥 · R${mine.auto_plan.round}：${mine.auto_plan.reason}`));
  if(mine.manual_override&&m.auto[team])c.append(el('p','detail-note','本回合采用你的手动指令，下回合恢复自动安排。'));
  if(m.status==='prep'){
   const fields=el('form','tactic-form');fields.addEventListener('submit',e=>e.preventDefault());
   const options={tactic:[['default','默认执行'],['rush','快攻'],['eco','经济局'],['force','强起'],['anti','反经济']],site:[['auto','自动选点'],['A','集中 A 区'],['B','集中 B 区']],pace:[['balanced','均衡节奏'],['slow','稳健推进'],['fast','快速推进']],utility:[['balanced','均衡道具'],['early','提前交道具'],['late','留给后期']],save:[['normal','标准保枪'],['early','提前保枪'],['never','死战到底']]};
   if(m.engine===EMSIM){options.tactic=Object.entries(tacticName).filter(([key])=>(m.completed.at(-1)?.ct===team?['default','push','stack','retake']:['default','execute','split','fake','contact','rush']).includes(key));options.budget=[['auto','原版推荐购买'],['full','全装 FullBuy'],['half','半起 SemiBuy'],['force','强起 Force'],['eco','经济局 Eco'],['anti','反经济 · 按半起']];delete options.pace;delete options.utility;delete options.save;}
   else if(!m.engine.startsWith('3.')){options.tactic=Object.entries(tacticName).filter(([key])=>(m.completed.at(-1)?.ct===team?['default','push','stack','retake']:['default','execute','split','fake','contact','rush']).includes(key));options.budget=[['auto','团队自动购买'],['full','尽力全装'],['eco','纯 E · 上限 $300'],['force','强起'],['half','半起 · 留 $2000'],['anti','反经济 · 优先冲锋枪']];options.loadout=[['balanced','均衡：烟闪火雷'],['execute','爆弹：烟双闪火'],['retake','回防：烟闪火闪'],['damage','伤害：雷火闪烟']];}
   const labels={budget:'购买策略',loadout:'道具组合',tactic:m.engine===EMSIM?'快捷意图':'指挥战术',site:'主攻 / 重点防区',pace:'节奏',utility:'道具时机',save:'保枪倾向'};
   for(const [k,opts]of Object.entries(options)){const label=el('label','',labels[k]);const select=el('select');select.name=k;for(const [value,text]of opts)select.append(new Option(text,value));select.value=opts.some(([value])=>value===mine.command[k])?mine.command[k]:opts[0][0];label.append(select);fields.append(label);}
   let tacticInfo=null;
   if(m.engine===EMSIM&&mine.tactic_menu){
    // 快捷意图 + 具体战术: a concrete original tactic overrides the intent and site above.
    const menu=mine.tactic_menu,label=el('label','tactic-pick','原版具体战术（覆盖快捷意图）'),pick=el('select');pick.name='tactic_id';
    pick.append(new Option('不指定 · 按快捷意图查表',''));
    for(const b of menu.buckets){const group=el('optgroup');group.label=menu.buy_names[b]+(b===menu.buy?' · 本回合买枪':'');for(const t of menu.tactics.filter(t=>t.buy===b))group.append(new Option(`${t.no}. ${t.zh}`,t.id));pick.append(group);}
    pick.value=menu.tactics.some(t=>t.id===mine.command.tactic_id)?mine.command.tactic_id:'';label.append(pick);fields.append(label);
    tacticInfo=el('div','tactic-info');
    const budgetBuy={full:'FullBuy',half:'SemiBuy',force:'Force',eco:'Eco',anti:'SemiBuy'};
    const show=()=>{
     const budget=fields.querySelector('select[name=budget]')?.value||'auto';
     const buy=menu.buy_source==='pistol'?'Pistol':budgetBuy[budget]||menu.recommended;
     const src=menu.buy_source==='pistol'?'半场首局':budgetBuy[budget]?'购买策略指定':'原版推荐';
     const t=menu.tactics.find(t=>t.id===pick.value);tacticInfo.replaceChildren();
     if(!t){tacticInfo.append(el('p','detail-note',`${menu.side==='T'?'T 进攻':'CT 防守'} · 本回合买枪：${menu.buy_names[buy]}（${src}）。具体战术只用于本回合（同原版每回合重置），下回合恢复快捷意图。不指定时按快捷意图查表换成原版战术；“默认”交给原版 default，有 34% 概率由原版按买枪类型随机抽一套。`));return;}
     tacticInfo.append(el('p','tactic-title',`#${t.no} ${t.zh} · ${t.en} · ${menu.buy_names[t.buy]}`),el('p','detail-note','说明：'+t.desc),el('p','detail-note','执行：'+t.plan));
     if(t.buy!==buy){const warn=el('p','detail-note tactic-warn',`本回合买枪为${menu.buy_names[buy]}（${src}），该战术属于${menu.buy_names[t.buy]}。照样执行站位与进攻规则，买枪仍按${menu.buy_names[buy]}。`+(t.zero_buy?'该战术带原版 zeroBuy 规则：全队本回合不买任何东西。':''));tacticInfo.append(warn);}
    };
    pick.addEventListener('change',show);fields.querySelector('select[name=budget]')?.addEventListener('change',show);show();
   }
   const label=el('label','','本图核心资源（一次）'),focus=el('select');focus.name='focus';focus.append(new Option('不使用',''));for(const p of m.rosters[team])focus.append(new Option(p.name+' · '+p.role,p.id));focus.disabled=mine.focus_used;focus.value=mine.command.focus||'';label.append(focus);if(m.engine!==EMSIM)fields.append(label);
   fields.append(button('提交战术',()=>{const command=Object.fromEntries(new FormData(fields));command.focus=command.focus||null;act({action:'command',command});},'primary'),controlsButton('准备完成',{action:'ready'}));
   const pause=controlsButton('战术暂停 · 30 秒',{action:'pause'},'quiet');pause.id='pauseButton';fields.append(pause);c.append(fields);if(tacticInfo)c.append(tacticInfo);c.append(el('p','detail-note','关闭托管时，提交后沿用当前战术；开启托管后，每回合自动安排，手动提交优先本回合，下回合恢复自动。核心资源让指定选手在低资金时优先强起，无额外资金或虚构能力加成。'));
   if(m.engine===EMSIM)c.append(el('p','detail-note','3D 模式：可直接选原版具体战术（按编号对应 #战术 列表），或用快捷意图按地图、攻守、选点、买枪类型查表。默认 = 原版 default（34% 概率由原版抽取战术），具体战术不再重抽，且只用于本回合；开启托管 = 智能托管（每回合按本场战况、己方看到和听到的信息、对手经济估计选择原版具体战术与购买类型；读不到对手战术和准确资金）。节奏、道具时机、保枪、道具组合与核心资源在原版中没有对应项，本模式不生效。'));
   else if(m.engine==='5.0.0')c.append(el('p','detail-note','经理模式：进攻与防守指令影响阶段对位，选点、节奏、道具时机和保枪指令分别生效。'));else if(!m.engine.startsWith('3.'))c.append(el('p','detail-note','默认：分路控图后集结；爆弹：入口集结后协同进点；夹击：两人走中路；假打：两人制造另一侧动静后转点；静步：慢速接触；前压 / 重防 / 放点回防作用于 CT。购买与战术分别设置，换边后不适用的战术自动采用默认。'));
   const state=el('p','detail-note');state.id='readyState';c.append(state);
  }
  if(['prep','playback'].includes(m.status)){const economy=el('div','own-economy');economy.id='ownEconomy';c.append(economy);}
 }
 function renderEconomy(){
  const out=$('ownEconomy');out.replaceChildren(el('small','',`本队局内经济 · 对方估计：${current.me.enemy_economy} · 与经理资金独立`));
  if(current.me.loss_bonus!=null)out.append(el('p','detail-note',`本回合失利基础补偿 $${fmt(current.me.loss_bonus)}；再连败下一次 $${fmt(current.me.next_loss_bonus)}。T 下包后被拆另加 $600；T 超时存活无基础补偿（持包者除外）。`));
  const rows=el('div','economy-grid');for(const p of current.me.economy||[]){const cell=el('div');cell.append(el('strong','',p.name),el('span','','$'+fmt(p.money)),el('small','',(weaponName[p.weapon]||p.weapon)+(p.armor?' / 护甲':'')+(p.helmet?' / 头盔':'')+(p.kit?' / 拆弹器':'')));
   if(p.grenades)cell.append(el('small','',p.grenades.map(g=>grenadeName[g]).join(' · ')||'无投掷物'));
   if(p.last_buy?.length)cell.append(el('small','',`上次购买 $${fmt(p.last_buy.reduce((sum,b)=>sum+b.cost,0))}`));rows.append(cell);
  }out.append(rows);
 }
 // map whose replay/stats are shown (a picked replay round, else the latest map)
 function selMap(){const m=current;
  if(m.status==='finished'&&!m.quick&&!m.native){
   if(statsIndex!==null&&m.completed[statsIndex])return m.completed[statsIndex];
   if(seriesSource!==m){seriesSource=m;seriesData=aggregateCsSeries(m.completed,m.winner);}
   return seriesData;
  }
  const sel=(replayChoice?m.completed[Number(replayChoice.split(':')[0])]:null)||m.completed.at(-1);
  // a map that has not played a round yet has nothing to show: fall back to the latest map with data
  if(sel&&!sel.insights&&!(sel.round>0)){const prev=[...m.completed].reverse().find(x=>x.insights);if(prev)return prev;}return sel;}
 // 对位数据: kills of every player on every opponent on the shown map (server: match_insights.py)
 function renderMatchup(){
  const out=$('matchDuels');if(!out)return;out.replaceChildren();const map=selMap(),ins=map?.insights;if(!ins)return;
  const A=ins.players.filter(p=>p.team===0),B=ins.players.filter(p=>p.team===1),n=current.names;
  out.append(el('h3','',`${map.name} · 对位数据`),el('p','detail-note',`${map.seriesSummary?'全系列':'本图'} ${ins.rounds} 回合的相互击杀。格子里是“左边 ${n[0]} 选手击杀对方 : 被对方击杀”，颜色表示谁占上风。`));
  const wrap=el('div','stat-scroll'),table=el('table','duel-matrix'),head=el('tr');head.append(el('th','',`${n[0]} ＼ ${n[1]}`));
  for(const q of B)head.append(el('th','team-1',q.name));table.append(head);
  for(const p of A){const row=el('tr');row.append(el('th','team-0',p.name));
   for(const q of B){const x=ins.duels[p.aid]?.[q.aid]||0,y=ins.duels[q.aid]?.[p.aid]||0,td=el('td',x>y?'win-0':y>x?'win-1':'even',`${x} : ${y}`);td.title=`${p.name} 击杀 ${q.name} ${x} 次 · ${q.name} 击杀 ${p.name} ${y} 次`;row.append(td);}
   table.append(row);}
  wrap.append(table);out.append(wrap);
 }
 function renderDuels(){
  const out=$('matchDuels'),d=current.duels;out.replaceChildren();
  if(current.engine==='5.0.0'||current.engine===EMSIM||current.engine===EMQUICK){renderMatchup();return;}
  if(!d)return;
  out.append(el('div','eyebrow','2026 / REAL MATCH EVIDENCE'),el('h3','','真实选手对位档案'));
  out.append(el('p','detail-note',`BO3.gg · ${d.from||'2026-01-01'} 至 ${d.through||'尚无数据'} · 数据快照 ${d.version}。下列为职业比赛中的相互击杀，包含团队配合、武器和经济影响，不是纯 1v1 胜率。`));
  if(d.coverage)out.append(el('p','detail-note',`资料库收录 ${fmt(d.coverage.maps)} 张地图、${fmt(d.coverage.pairs)} 组选手对位，来自当前卡池选手的比赛记录；每场比赛固定使用开赛时的数据快照。`));
  const wrap=el('div','stat-scroll'),table=el('table'),head=el('tr');head.append(el('th','','主队 / 客队'));
  for(const p of current.rosters[1])head.append(el('th','',p.name));table.append(head);
  const detail=el('div','duel-detail');detail.append(el('p','detail-note','点击一组对位，查看地图样本、击杀武器和来源。无样本的对位不增加修正。'));
  function open(a,b,row){
   detail.replaceChildren(el('h4','',`${a.name} × ${b.name}`));
   if(!row||!(row.kills_a+row.kills_b)){detail.append(el('p','','暂无可核验的相互击杀样本，采用中性修正。'));return;}
   const forward=row.a===a.id,ka=forward?'kills_a':'kills_b',kb=forward?'kills_b':'kills_a';
   detail.append(el('p','',`${row[ka]} : ${row[kb]} 相互击杀 · ${row.maps} 张共同地图。全年样本按 60 次先验收缩，地图样本另按 30 次收缩；单次交火命中修正上限 ±6 个百分点。`));
   const activeMap=current.completed.at(-1)?.name;if(activeMap&&row.adjustments){const adj=(row.adjustments[activeMap]||0)*(forward?1:-1)*100;detail.append(el('p','',`${activeMap} · ${a.name} 对 ${b.name} 的交火命中修正 ${adj>=0?'+':''}${adj.toFixed(2)} 个百分点（已扣除基础能力差并按样本收缩）。`));}
   const mp=el('div','duel-map-grid');for(const [name,r]of Object.entries(row.by_map)){mp.append(el('div','',`${name.replace('de_','')} · ${r[ka]}:${r[kb]} · ${r.maps} 图`));}detail.append(mp);
   for(const [p,side]of [[a,forward?'a':'b'],[b,forward?'b':'a']])detail.append(el('p','detail-note',p.name+' 主要击杀武器：'+Object.entries(row['weapons_'+side]).sort((a,b)=>b[1]-a[1]).slice(0,8).map(([w,n])=>w+' '+n).join(' / ')));
   const refs=el('details');refs.append(el('summary','',`核验 ${row.sources.length} 张地图的原始记录`));const list=el('div','duel-sources');
   for(const src of row.sources.slice().sort((a,b)=>b.date.localeCompare(a.date))){const line=el('div');const link=el('a','',`${src.date} · ${src.map.replace('de_','')} · ${src[ka]}:${src[kb]}`);link.href=src.url;link.target='_blank';link.rel='noopener noreferrer';line.append(link);list.append(line);}refs.append(list);detail.append(refs);
  }
  for(const a of current.rosters[0]){const tr=el('tr');tr.append(el('th','',a.name));for(const b of current.rosters[1]){const row=d.pairs[[a.id,b.id].sort().join('|')],td=el('td'),forward=row?.a===a.id,k=row?.[forward?'kills_a':'kills_b']||0,v=row?.[forward?'kills_b':'kills_a']||0;const btn=button(k+v?`${k} : ${v}`:'无样本',()=>open(a,b,row),'duel-cell');btn.title=a.name+' 对 '+b.name+(row?' · '+row.maps+' 张地图':'');td.append(btn);tr.append(td);}table.append(tr);}
  wrap.append(table);out.append(wrap,detail);
 }
 let nativeChoice='',nativeFilter='key',nativeMatchId=null,nativeScroll=0,nativeScrollKey='',nativeEquipmentOpen={};
 const nativeCallNames={blank:'等待指令',occupy_start:'进入开局站位',random_start:'变换开局站位',hold:'守住当前位置',late_check:'延后侦查',check_positions:'探查对方位置',retrieve_bomb:'回收炸弹',push:'前压抢位置',check_enemy:'确认敌情',leave_bomb:'撤离炸弹区 / 保枪',defuse:'组织拆包',split_a:'分路夹击 A',group_a:'集结 A 区',engage_a:'进攻 A 区',plant_a:'A 区下包',defend_a:'防守 A 区炸弹',split_b:'分路夹击 B',group_b:'集结 B 区',engage_b:'进攻 B 区',plant_b:'B 区下包',defend_b:'防守 B 区炸弹'};
 const nativeItemNames={ak47:'AK-47',m4a1:'M4A4',m4a1_silencer:'M4A1-S',awp:'AWP',ssg08:'SSG 08',glock:'Glock-18',usp_silencer:'USP-S',hkp2000:'P2000',deagle:'沙漠之鹰',p250:'P250',tec9:'Tec-9',fiveseven:'Five-SeveN',cz75a:'CZ75',elite:'双持贝瑞塔',galilar:'加利尔',famas:'FAMAS',mac10:'MAC-10',mp9:'MP9',mp7:'MP7',ump45:'UMP-45',hegrenade:'高爆手雷',flashbang:'闪光弹',smokegrenade:'烟雾弹',molotov:'燃烧瓶',incgrenade:'燃烧弹',inferno:'燃烧伤害',decoy:'诱饵弹',armor:'防弹衣',armor_helmet:'防弹衣 + 头盔',defusekit:'拆弹器',defuser:'拆弹器',c4:'C4',knife:'匕首'};
 const nativeReasons={bomb_exploded:'炸弹爆炸',bomb_defused:'成功拆包',time_up:'时间耗尽',attack_eliminated_all:'T 方全歼对手',defence_eliminated_all:'CT 方全歼对手',attack_eliminated_all_planted:'下包后全歼 CT',attack_eliminated_all_exploded:'爆炸后全歼 CT'};
 const nativeTactics={'Fast A':'快攻 A','Fast B':'快攻 B','B Safe Hold':'B 区稳守','A Safe Hold':'A 区稳守','Default':'默认展开'};
 const nativeItem=id=>nativeItemNames[id]||id||'—';
 function renderNativeDetails(host,m){
  if(nativeMatchId!==m.id){nativeMatchId=m.id;nativeChoice='';nativeFilter='key';nativeScroll=0;nativeScrollKey='';nativeEquipmentOpen={};}
  const d=m.native.details,rounds=d?.rounds||[],teamName=i=>Number.isInteger(i)?m.names[i]:'未知队伍';
  const box=el('section','native-details');host.append(box);
  const heading=el('div','native-detail-heading');heading.append(el('h3','','回合详情'));
  if(!rounds.length){box.append(heading,el('p','detail-note',m.status==='finished'?'本场没有采集逐回合事件；历史比分和战绩仍可查看。':'等待原游戏开始回合。开局后将显示战术、击杀和道具事件。'));return;}
  if(nativeChoice&&!rounds.some(r=>`${r.map_index}:${r.number}`===nativeChoice))nativeChoice='';
  const select=el('select');select.setAttribute('aria-label','选择地图与回合');select.append(new Option('跟随最新回合',''));
  for(const r of rounds.slice().reverse())select.append(new Option(`${m.maps[r.map_index]?.name||r.map} · R${r.number}${r.complete?' · 已结束':''}`,`${r.map_index}:${r.number}`));
  select.value=nativeChoice;select.addEventListener('change',()=>{nativeChoice=select.value;renderNative();});heading.append(select);box.append(heading);
  const r=rounds.find(r=>`${r.map_index}:${r.number}`===nativeChoice)||rounds.at(-1),mapName=m.maps[r.map_index]?.name||r.map;
  const live=m.native.live,isCurrent=m.status==='native_running'&&live?.map_index===r.map_index&&live?.round===r.number&&!r.complete;
  const state=r.complete?`${nativeReasons[r.reason]||'回合结束'} · ${r.duration??'—'} 秒`:isCurrent&&live.running?`进行中 · ${Math.max(0,live.clock-(r.play_clock??0)).toFixed(1)} 秒`:'购买准备 / 等待开局';
  box.append(el('p','native-round-state',`${mapName} · R${r.number} · ${state}`));
  const tactics=el('div','native-tactics');
  for(const [i,side]of [[r.attack,'T · 进攻'],[r.defence,'CT · 防守']]){
   const t=r.tactics?.[i===r.attack?0:1],card=el('div','native-tactic team-'+i),last=r.events.filter(e=>e.kind==='call'&&e.team===i).at(-1);
   card.append(el('strong','',teamName(i)),el('span','native-side',side));
   card.append(el('p','',`开局战术：${nativeTactics[t?.name]||t?.name||'未采集'}`));
   if(t?.name&&nativeTactics[t.name])card.append(el('small','detail-note',t.name));
   card.append(el('p','native-call',`${r.complete?'最后 call':'当前 call'}：${nativeCallNames[last?.call]||'等待指令'}`));tactics.append(card);
  }box.append(tactics);
  const summary=el('div','native-event-summary'),kills=r.events.filter(e=>e.kind==='kill'),grenades=r.events.filter(e=>e.kind==='grenade');
  summary.append(el('span','',`击杀记录 ${kills.length}`),el('span','',`投掷 ${grenades.length} 次`),el('span','',`call 变化 ${r.events.filter(e=>e.kind==='call').length} 次`));box.append(summary);
  const filters=el('div','native-filters');
  for(const [value,label]of [['key','关键事件'],['kill','击杀'],['call','战术 call'],['utility','道具'],['damage','伤害'],['buy','购买'],['all','全部']]){const b=button(label,()=>{nativeFilter=value;renderNative();},'quiet'+(nativeFilter===value?' selected':''));b.setAttribute('aria-pressed',String(nativeFilter===value));filters.append(b);}box.append(filters);
  const chosen=r.events.filter(e=>nativeFilter==='all'||nativeFilter==='key'&&!['buy','damage','death_traded'].includes(e.kind)||nativeFilter==='utility'&&['grenade','blind'].includes(e.kind)||e.kind===nativeFilter);
  const log=el('div','native-event-log');log.setAttribute('aria-label','真实回合事件');
  const stamp=e=>e.phase==='preparation'?'准备':`${Math.floor(Math.max(0,e.t)/60)}:${String(Math.floor(Math.max(0,e.t)%60)).padStart(2,'0')}${e.phase==='after_round'?' · 回合后':''}`;
  for(const e of chosen){
   const line=el('div','native-event native-event-'+e.kind),when=el('time','',stamp(e)),body=el('div','native-event-body'),who=e.actor_name||'未知选手';
   if(e.kind==='kill'){
    const a=el('strong','team-'+e.actor_team,who),v=el('strong','team-'+e.target_team,e.target_name||'未知选手');
    body.append(a,el('span','native-weapon',` ${nativeItem(e.weapon)} → `),v);
    if(e.headshot)body.append(el('span','native-badge','爆头'));
    if(e.assist_name)body.append(el('small','detail-note',`助攻：${e.assist_name}`));
   }else{
    const text={call:()=>`${teamName(e.team)} · ${nativeCallNames[e.call]||e.call}`,grenade:()=>`${who} 投掷 ${nativeItem(e.item)}`,buy:()=>`${who} 购买 ${nativeItem(e.item)}`,blind:()=>`${who} 的闪光造成 ${e.duration} 秒致盲（目标未提供）`,damage:()=>`${who} 使用 ${nativeItem(e.weapon)} 造成 ${e.damage} 伤害`,plant:()=>`${who} 安装炸弹`,defuse:()=>`${who} 成功拆包`,planting:()=>`开始下包`,defusing:()=>`开始拆包`,clutch:()=>`${who} 进入 1 对 ${e.opponents} 残局`,death_traded:()=>`${who} 的阵亡被队友补枪`}[e.kind];
    body.append(el('span','',text?text():e.kind));
   }line.append(when,body);log.append(line);
  }
  if(!chosen.length)log.append(el('p','detail-note','本回合暂无此类事件。'));box.append(log);
  const scrollKey=`${r.map_index}:${r.number}:${nativeFilter}`;
  if(nativeScrollKey!==scrollKey){nativeScrollKey=scrollKey;nativeScroll=0;}
  log.scrollTop=nativeChoice?nativeScroll:log.scrollHeight;
  log.addEventListener('scroll',()=>{nativeScroll=log.scrollTop;});
  const equipment=(label,teams,open=false)=>{
   if(!teams?.some(t=>t.players?.length))return;
   const details=el('details','native-equipment');details.open=nativeEquipmentOpen[label]??open;details.addEventListener('toggle',()=>{nativeEquipmentOpen[label]=details.open;});details.append(el('summary','',label));
   const wrap=el('div','stat-scroll'),table=el('table'),head=el('tr');for(const title of ['选手','主武器 / 副武器','携带道具','HP / 护甲','资金'])head.append(el('th','',title));table.append(head);
   for(const t of teams)for(const p of t.players){const row=el('tr','team-'+t.team);for(const v of [p.name,`${nativeItem(p.weapon)} / ${nativeItem(p.pistol)}`,p.items.map(nativeItem).join(' · ')||'—',`${p.hp} / ${p.armor}`,'$'+p.money])row.append(el('td','',v));table.append(row);}wrap.append(table);details.append(wrap);box.append(details);
  };
  equipment('开局装备 · 购买完成后',r.loadouts);
  equipment(isCurrent?'当前装备与经济':'回合结束装备与经济',isCurrent?live.teams:r.end_loadouts,isCurrent);
  box.append(el('p','detail-note','记录来自原游戏。时间从本回合正式开局计起；“准备”为购买阶段。部分伤害与闪光事件没有目标 ID，道具落点尚未采集。'));
  if(d.truncated||d.parse_errors)box.append(el('p','native-warning','部分事件未能完整采集，本页记录可能不完整。'));
 }

 let nativeDuelMatch=null,nativeDuelMap='',nativeDuelRound='',nativeDuelPair='';
 function renderNativeDuels(){
  const m=current,out=$('matchDuels'),d=m.native.details;out.replaceChildren(el('h3','','本场选手对位'));
  if(nativeDuelMatch!==m.id){nativeDuelMatch=m.id;nativeDuelMap='';nativeDuelRound='';nativeDuelPair='';}
  if(!d?.rounds?.length){out.append(el('p','detail-note','本场尚无逐回合击杀记录，暂不能生成对位数据。'));return;}
  out.append(el('p','detail-note',`行：${m.names[0]}，列：${m.names[1]}。每格为“行选手击杀列选手 : 列选手击杀行选手”。包括枪械和道具击杀，反映本场团队交战结果。`));
  const controls=el('div','native-duel-controls'),mapSelect=el('select'),roundSelect=el('select');
  mapSelect.setAttribute('aria-label','对位地图');roundSelect.setAttribute('aria-label','对位回合');
  mapSelect.append(new Option('整场比赛',''));
  const mapIds=[...new Set(d.rounds.map(r=>r.map_index))].sort((a,b)=>a-b);
  if(nativeDuelMap&&!mapIds.includes(Number(nativeDuelMap))){nativeDuelMap='';nativeDuelRound='';}
  for(const i of mapIds)mapSelect.append(new Option(m.maps[i]?.name||`地图 ${i+1}`,String(i)));
  mapSelect.value=nativeDuelMap;
  mapSelect.addEventListener('change',()=>{nativeDuelMap=mapSelect.value;nativeDuelRound='';renderNativeDuels();});
  roundSelect.append(new Option('全部回合',''));roundSelect.disabled=nativeDuelMap==='';
  const roundIds=nativeDuelMap===''?[]:d.rounds.filter(r=>r.map_index===Number(nativeDuelMap)).map(r=>r.number);
  if(nativeDuelRound&&!roundIds.includes(Number(nativeDuelRound)))nativeDuelRound='';
  for(const n of roundIds)roundSelect.append(new Option(`第 ${n} 回合`,String(n)));
  roundSelect.value=nativeDuelRound;roundSelect.addEventListener('change',()=>{nativeDuelRound=roundSelect.value;renderNativeDuels();});
  controls.append(mapSelect,roundSelect);out.append(controls);
  const summary=aggregateNativeDuels(m.rosters,d.rounds,nativeDuelMap===''?null:Number(nativeDuelMap),nativeDuelRound===''?null:Number(nativeDuelRound));
  out.append(el('p','detail-note',`已采集 ${summary.rounds} 回合 · ${summary.counted} 次双方击杀${m.status==='native_running'?' · 随比赛更新':''}${summary.excluded?` · ${summary.excluded} 条自杀、友伤或未匹配记录未计入`:''}`));
  if(d.truncated||d.parse_errors)out.append(el('p','native-warning','事件采集不完整，对位表仅统计已获取的击杀。'));
  if(!summary.pairs.has(nativeDuelPair))nativeDuelPair=[...summary.pairs].find(([,p])=>p.events.length)?.[0]||[...summary.pairs.keys()][0];
  const wrap=el('div','stat-scroll'),table=el('table','native-duel-matrix'),thead=el('thead'),header=el('tr');header.append(el('th','',`${m.names[0]} ↓ / ${m.names[1]} →`));
  for(const b of m.rosters[1]){const th=el('th','',b.name);th.scope='col';header.append(th);}thead.append(header);table.append(thead);
  const body=el('tbody');
  for(const a of m.rosters[0]){const row=el('tr'),th=el('th','',a.name);th.scope='row';row.append(th);
   for(const b of m.rosters[1]){
    const key=JSON.stringify([a.id,b.id]),pair=summary.pairs.get(key),td=el('td'),total=pair.kills[0]+pair.kills[1];
    const cls=pair.kills[0]>pair.kills[1]?'ahead':pair.kills[0]<pair.kills[1]?'behind':'even';
    const cell=button(total?pair.kills.join(' : '):'—',()=>{nativeDuelPair=key;renderNativeDuels();},'native-duel-cell '+cls+(key===nativeDuelPair?' selected':''));
    cell.setAttribute('aria-label',`${a.name} 对 ${b.name}：${pair.kills[0]} 比 ${pair.kills[1]}`);cell.setAttribute('aria-pressed',String(key===nativeDuelPair));cell.title=total?'点击查看武器和逐次击杀':'尚无相互击杀记录';td.append(cell);row.append(td);
   }body.append(row);
  }table.append(body);wrap.append(table);out.append(wrap);
  const pair=summary.pairs.get(nativeDuelPair);if(!pair)return;
  const a=m.rosters[0].find(p=>p.id===pair.a),b=m.rosters[1].find(p=>p.id===pair.b),detail=el('div','duel-detail native-pair-detail');
  detail.append(el('h4','',`${a.name} × ${b.name} · ${pair.kills.join(' : ')}`));
  const total=pair.kills[0]+pair.kills[1];
  if(!total){detail.append(el('p','detail-note','当前范围内尚无这两位选手的相互击杀记录。'));out.append(detail);return;}
  detail.append(el('p','',`${a.name} 占相互击杀的 ${(pair.kills[0]/total*100).toFixed(1)}% · 爆头击杀 ${pair.headshots.join(' : ')}`));
  for(const [i,p]of [[0,a],[1,b]])detail.append(el('p','detail-note',`${p.name} 的击杀武器：`+(Object.entries(pair.weapons[i]).sort((a,b)=>b[1]-a[1]).map(([w,n])=>`${nativeItem(w)} × ${n}`).join(' / ')||'暂无')));
  const log=el('div','native-pair-log');log.setAttribute('aria-label','对位击杀明细');
  for(const e of pair.events){const t=Math.max(0,e.t||0),time=`${Math.floor(t/60)}:${String(Math.floor(t%60)).padStart(2,'0')}`;log.append(el('p','',`${m.maps[e.map_index]?.name||'地图'} R${e.round} · ${time}${e.phase==='after_round'?'（回合后）':''} · ${e.actor_name} → ${e.target_name} · ${nativeItem(e.weapon)}${e.headshot?' · 爆头':''}${e.assist_name?' · 助攻 '+e.assist_name:''}`));}
  detail.append(log,el('p','detail-note','占比以这两人的相互击杀为分母，包含队友配合、装备与道具影响，不代表纯 1v1 胜率。'));out.append(detail);
 }

 function renderNative(){
  const m=current,live=$('matchReplay'),stats=$('matchStats');
  live.replaceChildren(el('h3','','电竞经理 2026 · 原引擎对局'));
  live.append(el('p','detail-note',m.native.error||(['native_queued','native_running'].includes(m.status)?'服务器正在运行原游戏，无画面模式。地图、寻路、交火、经济和道具由原游戏计算。':'本场采用电竞经理原游戏的选手属性与比赛规则。')));
  live.append(el('p','detail-note',m.native.pace==='fast'?'速度：原生逐回合快进 · 每一步仍由原游戏计算':'速度：原游戏标准 4 倍速'));
  renderNativeDetails(live,m);
  stats.replaceChildren();renderNativeDuels();
  const nativeMaps=m.status==='finished'&&m.completed.length?[aggregateCsSeries(m.completed,m.winner),...m.completed]:m.completed;
  for(const map of nativeMaps){
   stats.append(el('h3','',map.seriesSummary?`全图汇总 · ${map.mapCount} 张地图 · ${map.round} 回合`:`${map.name} · ${map.score.join(' : ')} · 已结束 ${map.round} 回合`));
   const wrap=el('div','stat-scroll'),table=el('table'),head=el('tr');
   const inProgress=m.status==='native_running'&&map===m.completed.at(-1);
   for(const title of ['选手','队伍','K / D / A','ADR',...(inProgress?['当前 HP','局内资金']:[])])head.append(el('th','',title));
   table.append(head);
   for(const p of map.stats){const row=el('tr','team-'+p.team);for(const value of [p.name+' · '+p.role,m.names[p.team],`${p.kills} / ${p.deaths} / ${p.assists}`,p.adr,...(inProgress?[p.hp??'—',p.money==null?'—':'$'+p.money]:[])])row.append(el('td','',value));table.append(row);}
   wrap.append(table);stats.append(wrap);
  }
  if(!m.completed.length)stats.append(el('p','detail-note',['veto','side','invite'].includes(m.status)?'完成禁选后，提交 BO3 比赛。':'等待原游戏完成加载并开始第一张地图。'));
 }
 function renderQuick(){
  const m=current,q=m.quick||{},live=$('matchReplay'),stats=$('matchStats');
  live.replaceChildren(el('h3','','快速模式 · 整场一次结算'));
  live.append(el('p','detail-note',`${q.engine||'emquick'} · 属性：${q.attribute_source||'iamgri mod 4.1.1 选手数据库'} · 无回合回放`));
  if(q.error)live.append(el('p','notice','快速结算失败，本场已取消，阵容已释放。'));
  if(!q.score){live.append(el('p','',['invite','veto'].includes(m.status)?'禁图结束后立即结算整场 BO3。':m.status==='cancelled'?(m.reason||'已取消'):'等待结算…'));stats.replaceChildren();return;}
  const pct=v=>(v*100).toFixed(0)+'%';
  live.append(el('p','',`赛前胜率：${m.names[0]} ${pct(q.chances.series)} · 单图 ${q.chances.maps.map((c,i)=>(m.maps[i]?.name||'')+' '+pct(c)).join(' / ')}`));
  if(q.mvp_name)live.append(el('p','',`系列赛 MVP：${q.mvp_name}`));
  stats.replaceChildren();
  const cols=[['选手',p=>p.name+' · '+p.role],['队伍',p=>m.names[p.team]],['K / D / A',p=>`${p.kills} / ${p.deaths} / ${p.assists}`],['ADR',p=>p.adr],['KAST',p=>p.kast+'%'],['爆头',p=>p.hs_pct+'%'],['首杀',p=>p.first],['残局',p=>p.clutches],['Rating',p=>p.rating.toFixed(2)]];
  for(const map of m.completed){
   const h=map.halves||[[0,0],[0,0]],ot=(map.overtimes||[]).map((o,i)=>`加时${i+1} ${o[0]}-${o[1]}`).join(' · ');
   stats.append(el('h3','',`${map.name} · ${map.score.join(' : ')} · ${m.names[map.winner]} 胜${map.mvp_name?' · MVP '+map.mvp_name:''}`));
   stats.append(el('p','detail-note',`上半场 ${h[0][0]}-${h[0][1]} · 下半场 ${h[1][0]}-${h[1][1]}${ot?' · '+ot:''}（${m.names[0]} - ${m.names[1]}）`));
   const wrap=el('div','stat-scroll'),table=el('table'),head=el('tr');for(const [t]of cols)head.append(el('th','',t));table.append(head);
   for(const p of map.stats){const row=el('tr','team-'+p.team);for(const [,f]of cols)row.append(el('td','',f(p)));if(p.id===map.mvp)row.classList.add('mvp');table.append(row);}
   wrap.append(table);stats.append(wrap);
  }
  if(q.players?.length){
   const seriesTitle=el('h3','','全图汇总'),wrap=el('div','stat-scroll'),table=el('table'),head=el('tr');
   for(const t of ['选手','队伍','地图','K / D / A','ADR','爆头','Rating'])head.append(el('th','',t));table.append(head);
   const roles=Object.fromEntries(m.rosters.flat().map(p=>[p.id,p]));
   for(const p of q.players.slice().sort((a,b)=>b.rating-a.rating)){const row=el('tr','team-'+p.team);for(const v of [(roles[p.id]?.name||p.nick)+' · '+(roles[p.id]?.role||''),m.names[p.team],p.maps,`${p.kills} / ${p.deaths} / ${p.assists}`,p.adr,p.hs_pct+'%',p.rating.toFixed(2)])row.append(el('td','',v));if(p.id===q.mvp)row.classList.add('mvp');table.append(row);}
   wrap.append(table);stats.prepend(seriesTitle,wrap);
  }
  const model=el('details','match-model-notes');model.append(el('summary','','快速模式如何计算？'));
  model.append(el('p','','emquick 复刻《电竞经理 2026》快速模拟，并采用 iamgri mod 4.1.1 + Increased Realism Pack 的胜率模型（mode=mod）：按角色星级（RoleStars）、指挥、化学反应、近况、入队时长与状态计算每张图胜率，逐图抽签决定胜负，再按 mod 的比赛统计模型生成比分、半场、加时、选手数据、Rating 与 MVP。'));
  model.append(el('p','','战队近况、入队日期与状态保存在数据库（每个经理一份），会影响之后的快速模式比赛。只有选手属性、阵容和这些状态影响结果，不做按胜率的硬性调平。'));
  stats.append(model);
  if(m.status==='finished'){const verify=el('details');verify.append(el('summary','','公平性记录'));verify.append(el('p','detail-note','开赛前公布种子 SHA-256，结束后公开种子；同一种子与输入得到完全相同的结果。'),el('code','','承诺 '+m.commit),el('code','','种子 '+(m.seed||'')),el('code','','引擎 '+m.engine));stats.append(verify);}
 }
 function renderStats(){
  const m=current,map=selMap(),out=$('matchStats'),ins=map.insights;
  const playerKey=p=>JSON.stringify([p.team,p.id??p.name]);
  const I=ins?Object.fromEntries(ins.players.map(p=>[playerKey(p),p])):{};
  out.replaceChildren();
  if(m.status==='finished'){
   const tabs=el('div','replay-buttons');tabs.setAttribute('role','group');tabs.setAttribute('aria-label','赛后统计范围');
   for(const [index,label] of [[null,'全图汇总'],...m.completed.map((item,i)=>[i,item.name]).filter(([i])=>m.completed[i].round>0)]){
    const b=button(label,()=>{statsIndex=index;renderMatch();},'quiet'+(statsIndex===index?' selected':''));
    b.setAttribute('aria-pressed',String(statsIndex===index));tabs.append(b);
   }
   out.append(tabs);
  }
  out.append(el('h3','',map.seriesSummary?`全图汇总 · ${map.mapCount} 张地图 · ${map.round} 回合`:map.name+' · 本图数据'+(ins?' · MVP '+ins.mvp_name:'')));
  if(map.seriesSummary){
   if(map.missingMaps)out.append(el('p','detail-note',`有 ${map.missingMaps} 张已打地图缺少选手记录，合计仅含有记录的地图。`));
   if(!ins&&map.round)out.append(el('p','detail-note','逐回合记录不完整，仅展示存档中可核对的数据。'));
   if(ins?.mvp_name)out.append(el('p','mi-series',`系列赛 MVP · ${ins.mvp_name}（${m.names[m.winner]}）`));
  }
  if(map.style_review?.length){
   out.append(el('h4','','我的战术风格'));
   for(const line of map.style_review)out.append(el('p','detail-note',line));
  }
  // series MVP: round-weighted average Rating over the maps played so far
  const maps=m.completed.filter(x=>x.insights);
  if(!map.seriesSummary&&(maps.length>1||(maps.length&&m.status==='finished'))){const acc={};for(const x of maps)for(const p of x.insights.players){const k=playerKey(p),a=acc[k]||(acc[k]={name:p.name,team:p.team,r:0,n:0});a.r+=p.rating*x.insights.rounds;a.n+=x.insights.rounds;}
   // finished series: MVP from the series winner only; still running: best so far across both teams
   const done=m.status==='finished'&&(m.winner===0||m.winner===1),best=Object.values(acc).filter(a=>!done||a.team===m.winner).sort((a,b)=>b.r/b.n-a.r/a.n)[0];out.append(el('p','mi-series',`${done?'系列赛 MVP':'目前系列赛表现最佳'}：${best.name}（${m.names[best.team]} · 平均 Rating ${(best.r/best.n).toFixed(2)}）`));}
  const multi=p=>p?['5K','4K','3K','2K'].map((t,i)=>[t,p.multi[3-i]]).filter(([,c])=>c).map(([t,c])=>t+(c>1?'×'+c:'')).join(' ')||'—':'—';
  const cols=ins?['选手','阵营','K / D / A','ADR','KAST','首杀','补枪','多杀','残局','Rating']:['选手','阵营','K / D / A','ADR','首杀','补枪'];
  const objectives=map.seriesSummary&&map.stats.some(p=>p.headshots!=null||p.plants!=null||p.defuses!=null);
  if(objectives)cols.push('爆头击杀','下包 / 拆包');
  const wrap=el('div','stat-scroll'),table=el('table');const head=el('tr');for(const h of cols)head.append(el('th','',h));table.append(head);
  const rows=map.stats.slice();if(ins)rows.sort((a,b)=>(I[playerKey(b)]?.rating??0)-(I[playerKey(a)]?.rating??0));
  for(const p of rows){const q=I[playerKey(p)],row=el('tr','team-'+p.team);
   const vals=[p.name+' · '+p.role,m.names[p.team],`${p.kills??'—'} / ${p.deaths??'—'} / ${p.assists??'—'}`,p.adr];
   if(ins)vals.push(q?q.kast+'%':'—',p.first,p.trades,multi(q),q&&q.clutch_att?`${q.clutch_won} / ${q.clutch_att}`:'—',q?q.rating.toFixed(2):'—');else vals.push(p.first,p.trades);
   if(objectives)vals.push(p.headshots??'—',`${p.plants??'—'} / ${p.defuses??'—'}`);
   for(const v of vals)row.append(el('td','',v??'—'));if(q&&q.aid===ins.mvp)row.classList.add('mvp');table.append(row);}
  wrap.append(table);out.append(wrap);
  if(ins&&!map.seriesSummary){
   const name=Object.fromEntries(ins.players.map(p=>[p.aid,p])),hl=ins.highlights.filter(h=>h.kind==='clutch'?h.won:h.n>=3);
   out.append(el('h3','',map.name+' · 残局与多杀'));
   if(!hl.length)out.append(el('p','detail-note','本图还没有残局胜利或三杀以上。'));
   else{const box=el('div','mi-highlights');for(const h of hl){const p=name[h.aid],chip=el('span','mi-hl team-'+p.team+(h.kind==='clutch'?' clutch':h.n>=5?' ace':''));
     chip.append(el('b','','R'+h.round),el('span','',' '+p.name+' · '),el('strong','',h.kind==='clutch'?`1v${h.n} 残局胜`:h.n>=5?'5 杀 ACE':`${h.n} 杀`));box.append(chip);}out.append(box);}
  }
  renderMatchup();
  const model=el('details','match-model-notes');model.append(el('summary','','对局数据如何计算？'));
  if(m.engine===EMSIM){
   model.append(el('p','','3D 模式（emsim-1.0）：复刻《电竞经理 2026》实时比赛模拟。选手在原版地图节点图上移动、索敌、交火、投掷道具、下包与拆包；买枪、战术指令与回合经济按原版规则。属性来自 iamgri mod 4.1.1 选手数据库，位置决定原版角色（AWPer=狙击手，IGL=指挥）。回放每 0.25 秒采样一次位置。'));
   model.append(el('p','','K/D/A、ADR、首杀、下包与拆包来自引擎统计；补枪 = 5 秒内击杀刚刚击杀队友的对手（插件按击杀事件计算）。'));
   model.append(el('p','','KAST = 有击杀、助攻、存活或被队友 5 秒内补枪的回合占比；多杀按单回合击杀数统计；残局 = 本队只剩自己、对面还有 N 人（1vN）时，残局胜/尝试次数。Rating 采用 HLTV 2.0 的公开近似公式（KPR、DPR、KAST、Impact、ADR），每张图 MVP 是该图胜方 Rating 最高的选手；系列赛 MVP 是系列赛胜方按回合加权平均 Rating 最高的选手。'));
  }else if(m.engine==='5.0.0'){
   model.append(el('p','','经理模式：开局接触、控图、争点、残局逐段结算。位置决定参与机会；武器专长、反应、配合和装备影响交锋，指挥和战术影响局势。回放位置代表交锋区域。比赛使用游戏存档属性，胜负公式为独立实现。'));
  }else{
  if(m.engine!=='4.1.0')model.append(el('p','','基础来自 2026 年度雷达百分位：击杀与伤害影响枪法，首杀影响突破，道具表现参考助攻，补枪与生存参与交火修正。百分位先压缩到 55–85，避免差距被过度放大；缺失数据取中性值 70。'));
  if(m.engine==='4.1.0')model.append(el('p','','v4.1 枪法使用 2026 年度实际 KPR、ADR，并按回合数收缩、限制在 50–92；避免顶尖选手百分位接近而丢失原始差距。首杀、助攻、补枪、生存仍参考百分位。无数据取中性值，不按名字加成。能力映射是游戏规则，非官方评分。'));
  model.append(el('p','','队员按指令与位置分配路线，在同一区域遭遇后交火。武器、护甲、道具、同区人数、攻守方、节奏和随机波动共同影响命中及伤害；生命值归零产生击杀和死亡。'));
  model.append(el('p','','K/D/A 从实际模拟事件累加，ADR = 总伤害 ÷ 已完成回合。助攻要求对该目标造成至少 30 伤害；补枪要求 5 秒内击杀刚击杀队友的人。全歼、拆包、爆炸或时间耗尽决定回合胜负。'));
  if(m.engine.startsWith('3.'))model.append(el('p','','当前 AWPer 会优先买狙并在远距离区域获得加成，Entry 参与首杀加成，Support 可多带道具，Lurker 会先走中路。IGL 暂无独立指挥加成，也尚无真实位置适配惩罚、精确视线与掩体碰撞。地图路线用于区域观战，模型数值并非官方能力评价。'));
  if(!m.engine.startsWith('3.')){model.append(el('p','','v4：真实相互击杀记录按样本量收缩后参与交火，最多修正 ±6 个百分点；当年总体能力仍作为基础。战术改变集结、分路、假打与回防时机，防守方依据已发现的接触转点。烟雾阻挡同区射击 18 秒，HE 短暂破烟；闪光致盲，燃烧弹封路并持续伤害，烟可灭火。')); model.append(el('p','','局内现金上限 $16000，半场 $800、加时半场 $10000；保枪与剩余道具保留，队友可在预算内发枪。每人最多 4 颗投掷物，闪光最多 2 颗；有钳拆包 5 秒，无钳 10 秒。投掷位置、视线、伤害采用区域近似，友伤关闭；价格为本版本规则快照。'));}
  if(m.engine==='4.1.0')model.append(el('p','','地图 v4.1：七张图使用独立区域拓扑和通行时间；中路夹击经过各图对应连接。上下层为展开示意，不同层不因画面重叠而交火。默认战术的狙击手随主攻，仅自由人默认绕中。投掷物作用于区域内的抽象局部位置，投掷后不能同秒开枪；AWP 区分躯干与腿部。仍未实现官方 navmesh、真实坐标、跳跃/架枪视线和精确碰撞。'));
  }out.append(model);
  if(m.status==='finished'){
   const verify=el('details');verify.append(el('summary','','公平性记录'));verify.append(el('p','detail-note','开赛前公布种子 SHA-256，结束后公开种子；采用固定版本模拟器，服务器保存全部回合输入。'),el('code','','承诺 '+m.commit),el('code','','种子 '+m.seed),el('code','','引擎 '+m.engine));out.append(verify);
  }
 }
 function renderReplay(){
  const m=current;let found=null,graph=null,mapIndex=0;
  m.completed.forEach((map,i)=>map.history.forEach(r=>{if(r.events){found=r;graph=map.graph;mapIndex=i;}}));
  if(!found){$('matchReplay').replaceChildren(el('p','',m.status==='finished'?'逐回合回放已过保留期，仅保留比分与选手数据。':'等待首回合结束，随后可观看回放。'));return;}
  const key=m.id+':'+mapIndex+':'+found.number;if(replayKey===key)return;replayKey=key;clearInterval(replayTimer);
  const out=$('matchReplay');hold(out);out.replaceChildren();const heading=el('div','replay-heading');heading.append(el('h3','',`R${found.number} · ${found.score.join(' : ')} · ${reasonName[found.reason]}`));
  const v7replay=m.engine===EMSIM&&typeof CSMatchV7!=='undefined';
  const strip=el('div','round-strip');strip.setAttribute('role','group');strip.setAttribute('aria-label',m.completed[mapIndex].name+' 回合');
  const latest=button('最新',()=>{replayChoice='';load();},'rchip latest'+(replayChoice?'':' active'));latest.title='跟随最新回合';strip.append(latest);
  m.completed[mapIndex].history.forEach((r,ri)=>{if(ri===12||(ri>=24&&(ri-24)%3===0))strip.append(el('span','rsep'));const c=button(String(r.number),()=>{replayChoice=mapIndex+':'+r.number;load();},'rchip win-'+r.winner+(r===found?' active':''));c.title=`${m.completed[mapIndex].name} R${r.number} · ${r.score.join(':')}`+(r.tactic_zh?` · ${m.names[0]}：${r.tactic_zh[0]} / ${m.names[1]}：${r.tactic_zh[1]}`:'');strip.append(c);});
  heading.append(strip);if(found.tactic_zh)heading.append(el('p','detail-note round-tactic',`本回合战术 · ${m.names[0]}：${found.tactic_zh[0]} / ${m.names[1]}：${found.tactic_zh[1]}`));
  if(v7replay){out.append(heading);CSMatchV7.replay(out,found,m,mapIndex,id=>{replayTimer=id;});return;}out.append(heading);
  const executed=found.events.filter(e=>e.kind==='tactic');if(executed.length)out.append(el('p','detail-note','本回合实际执行：'+executed.map(e=>m.names[e.team]+' · '+(tacticName[e.tactic]||e.tactic)+' '+e.site).join(' / ')));
  const area=el('div','replay-area detailed-replay'),mapHost=el('div','detailed-map-host'),log=el('div','kill-log');area.append(mapHost,log);out.append(area);
  const mapRenderer=CSMatchMap.create(mapHost,graph,m.completed[mapIndex].name,found,m.names);
  const replayControls=el('div','replay-buttons'),stamp=el('span',''),speed=el('select');speed.setAttribute('aria-label','播放速度');for(const n of [.5,1,2,4,12])speed.append(new Option(n+'×',n));speed.value='1';let t=0,running=true;
  const play=button('暂停回放',()=>{running=!running;play.textContent=running?'暂停回放':'继续回放';},'quiet');replayControls.append(play,button('重新播放',()=>{t=0;running=true;play.textContent='暂停回放';},'quiet'),button('下一次伤害',()=>{const next=found.events.find(e=>e.t>t&&['hit','bomb_death'].includes(e.kind));t=next?next.t:found.duration;running=false;play.textContent='继续回放';draw();},'quiet'),speed,stamp);const seek=el('input','replay-seek');seek.type='range';seek.min=0;seek.max=found.duration;seek.step=1;seek.value=0;seek.setAttribute('aria-label','回放进度');seek.addEventListener('input',()=>{t=Number(seek.value);running=false;play.textContent='继续回放';draw();});out.append(seek,replayControls);
  function draw(){
   const actors=Object.fromEntries(found.start.map(p=>[p.aid,{...p,grenades:p.grenades?.slice()}]));let bomb=null,explodeAt=null;const logs=[];
   for(const e of found.events){if(e.t>t)break;const a=actors[e.actor],v=actors[e.target];if(e.kind==='move'&&a)a.node=e.node;if(e.kind==='pickup'&&a)a.weapon=e.weapon;if(e.kind==='hit'&&v)v.hp=e.hp;if(['kill','grenade_kill','bomb_death'].includes(e.kind)&&v)v.hp=0;
    if(['kill','grenade_kill'].includes(e.kind))logs.push(`${e.t}s ${actors[e.actor]?.name||'?'} → ${v?.name||'?'} · ${weaponName[e.weapon]||e.weapon||'道具'}${e.trade?' · 补枪':''}`);
    if(e.kind==='hit')logs.push(`${e.t}s ${a?.name||'?'} → ${v?.name||'?'} −${e.damage} HP · ${weaponName[e.weapon]||grenadeName[e.weapon]||e.weapon}${e.hitgroup==='leg'?' · 腿部':''}`);
    if(e.kind==='bomb_death')logs.push(`${e.t}s ${v?.name||'?'} · C4 爆炸阵亡`);
    if(e.kind==='grenade'){if(a?.grenades){const i=a.grenades.indexOf(e.grenade);if(i>=0)a.grenades.splice(i,1);}logs.push(`${a?.name||''} · ${grenadeName[e.grenade]} → ${e.node}`);}
    if(e.kind==='blind'&&v)v.blindUntil=e.until;
    if(e.kind==='kit_pickup'&&a)a.kit=true;
    if(e.kind==='grenade_pickup'&&a)(a.grenades||=[]).push(e.grenade);
    if(e.kind==='extinguish')logs.push(e.node+' · 烟雾灭火');
    if(e.kind==='defusing')logs.push(`${a?.name} 开始拆包 · ${e.duration||8} 秒`);
    if(e.kind==='plant'){bomb=e.node;explodeAt=e.explode_at;logs.push('炸弹已安装 · '+e.node);}
    if(e.kind==='defuse'){bomb=null;logs.push('炸弹已拆除');}if(e.kind==='explode'){bomb=null;logs.push('炸弹爆炸');}
   }
   mapRenderer.draw({actors,events:found.events,time:t,bomb,explodeAt});
   log.replaceChildren(el('small','','回合事件'));for(const text of logs.slice(-9))log.append(el('div','',text));if(t>=found.duration)log.append(el('strong','',m.names[found.winner]+' · '+reasonName[found.reason]));stamp.textContent=`${Math.floor(t)} / ${found.duration} 秒`;seek.value=t;
  }
  draw();replayTimer=setInterval(()=>{if(document.hidden||tab!=='matches'||!running)return;t=Math.min(found.duration,t+.1*Number(speed.value));draw();if(t>=found.duration){running=false;play.textContent='回放结束';}},100);
 }
 function updateClock(){const timer=$('matchTimer');if(timer)timer.textContent=current?.native&&['native_queued','native_running'].includes(current.status)?'自动更新战况':deadline?Math.max(0,Math.ceil(deadline-Date.now()/1000-clockOffset))+' 秒':'BO'+(current?.tourney?.best_of||3)+' 完成';}
 document.querySelector('[data-tab="matches"]').addEventListener('click',()=>{renderAccount();load();});
 // 赛事 tab: a tournament series (finished 3D match, not in the BO3 list) opens in this same view.
 window.CSAcademyChallenge=()=>{
  launchMode='academy';sessionStorage.setItem('cs-launch',launchMode);clubPanel.open=true;
  window.CSWorkspace.open('matches');renderAccount();clubPanel.scrollIntoView({block:'start'});
 };
 window.CSMatchOpen=(mid,choice)=>{selected=mid;replayChoice=choice||'';statsMatchId=null;revision='';document.querySelector('[data-tab="matches"]')?.click();};
 setInterval(()=>{if(!document.hidden&&tab==='matches')load();},3000);
 setInterval(()=>{if(!document.hidden)pairPoll();},3000);
 setInterval(updateClock,1000);
 renderAccount();
})();
