'use strict';
/* v7 3D replay (engine emsim-1.0): original Esports Manager 2026 node layout + 0.25 s position frames.
   v8 presentation: radar-style map (floor by height band), CS-style kill feed (top-left of the map), round HUD
   (alive count / round clock / C4 timer), team tactic cards + comms feed (calls) and a separate event feed. */
const CSMatchV7 = (() => {
 const COLORS=['#ffb23a','#41d1ff'];
 const W=960,H=800,PAD=30,ROUND_TIME=115,C4_TIME=40;
 // Replay state survives the match page's 3 s refresh/rebuild: a pause stays paused (also for the next round).
 const ST={key:null,t:0,running:true,userPaused:false,speed:'2',view:(()=>{try{return localStorage.getItem('cs-replay-view')==='3d'?'3d':'2d';}catch(e){return '2d';}})()};
 // 2.5D view (the game's map model, three.js) is loaded only when picked: /cs-league/map3d/match3d.js
 const MAP3D=['inferno','dust','mirage','nuke','ancient','anubis','overpass'];let m3d=null;
 function load3d(){if(window.CSMatch3D)return Promise.resolve();if(!m3d)m3d=new Promise((ok,no)=>{const s=document.createElement('script');s.src='/cs-league/map3d/match3d.js?v=7';s.onload=ok;s.onerror=()=>{m3d=null;no(new Error('2.5D 组件加载失败'));};document.head.append(s);});return m3d;}
 const WEAPON={glock:'Glock-18',usp_silencer:'USP-S',usp_silencer_off:'USP-S',hkp2000:'P2000',p2000:'P2000',p250:'P250',elite:'双枪',deagle:'沙漠之鹰',fiveseven:'FN57',tec9:'Tec-9',cz75a:'CZ75',revolver:'R8',
  ak47:'AK-47',m4a1:'M4A4',m4a1_silencer:'M4A1-S',m4a1_silencer_off:'M4A1-S',awp:'AWP',ssg08:'SSG 08',famas:'FAMAS',galilar:'加利尔',sg556:'SG 553',aug:'AUG',scar20:'SCAR-20',g3sg1:'G3SG1',
  mp9:'MP9',mac10:'MAC-10',mp7:'MP7',mp5sd:'MP5-SD',ump45:'UMP-45',p90:'P90',bizon:'野牛',nova:'新星',xm1014:'XM1014',mag7:'MAG-7',sawedoff:'截短',negev:'内格夫',m249:'M249',
  knife:'刀',knife_t:'刀',taser:'电击枪',hegrenade:'手雷',molotov:'燃烧瓶',incgrenade:'燃烧弹',inferno:'火焰',c4:'C4',pistol:'手枪'};
 const NADE={smokegrenade:['烟雾','#ced8df',18],smoke:['烟雾','#ced8df',18],flashbang:['闪光','#fff6c4',.8],flash:['闪光','#fff6c4',.8],hegrenade:['手雷','#ff9b6b',.8],he:['手雷','#ff9b6b',.8],
  molotov:['燃烧瓶','#ef7633',7],incgrenade:['燃烧弹','#ef7633',7],incendiary:['燃烧弹','#ef7633',7],decoy:['诱饵','#9fb3c8',3]};
 const RESULT={AttackKilledAll:'进攻方全歼',DefenceKilledAll:'防守方全歼',BombExploded:'炸弹爆炸',BombDefused:'炸弹拆除',TimeUp:'时间耗尽',AttackKilledAllBombPlanted:'下包后全歼',AttackKilledAllBombExploaded:'下包后全歼并爆炸'};
 const BUY={Pistol:'手枪局',FullBuy:'全装',SemiBuy:'半起',Force:'强起',Eco:'经济局'};
 const CALL_DEMO={
  demo_b_mid_info:'中路首次报告敌情',demo_b_flank_info:'B 路首次报告敌情',
  demo_b_approach:'B 路向公寓集结，中路接应',demo_b_wait_mid:'中路报告接触，B 路原位短等',
  demo_b_revealed:'B 路也已接敌，恢复推进',demo_b_resume:'等待结束，B 路恢复推进',
  demo_b_commit:'两名 B 路与一名中路队员到位，进 B',demo_b_support_lost:'接应减员，重组 B 区进攻',
  demo_b_deadline:'两路未能会合，重组进 B',demo_b_pivot:'夹击未能形成，持包人获准转 A',
  demo_b_group:'五人经后巷集结 B',demo_b_split:'三人走 B 侧，两人走中路',
  demo_four_mid:'四人控中，宫殿留人',demo_spread:'双中展开，两翼分控',
  demo_a_heavy:'三 A 单 B，中路机动',demo_mid_screen:'三人控中，两点各留一人',
  demo_site_hold:'三 A 两 B，各自固守',demo_regroup_b:'重新组织 B 区进攻',
  demo_enter_b:'集结就绪，发动 B 区进攻',demo_select_a:'转入 A 区夹击',demo_select_b:'转入 B 区夹击',
  demo_split:'按 A 坡、宫殿两路集结',demo_mid:'三人控中，侧翼展开',demo_anchors:'双点留守，中路机动',
  demo_wait:'先到队员等另一条路线',demo_together:'两路就绪，发动 A 区进攻',
  demo_regroup:'一路失去队员，重新集结',demo_timeout:'集结超时，重组 A 区进攻',
  demo_mid_a:'控中后转入 A 区夹击',demo_mid_b:'收到 A 区敌情，转向 B 区',
  demo_wing_lost:'宫殿侧翼阵亡，转入 B 区夹击',
  demo_mid_pressure:'中路队员受创，改走 B 区',
  demo_cover_a:'中路队员支援 A 区',demo_cover_b:'中路队员支援 B 区',
  demo_hold:'开局结束，转入常规防守',demo_objective:'优先处理 C4',
 };
 const CALL={...CALL_DEMO,OccupyStartPositions:'占据起始点',OccupyRandomStartPositions:'换位',StayOnPosition:'守位',LateCheckOpponentPositions:'后期摸点',CheckOpponentPositions:'摸点',ReturnToTakeBomb:'回捡包',PushPositions:'前压',CheckEnemy:'查人',LeaveBomb:'放弃拆包',DefuseBomb:'拆包',SplitToA:'分路转 A',GroupToA:'A 集结',EngageA:'进攻 A',PlantBombA:'A 下包',DefendBombA:'守 A 包',SplitToB:'分路转 B',GroupToB:'B 集结',EngageB:'进攻 B',PlantBombB:'B 下包',DefendBombB:'守 B 包'};
 // small inline icons for the kill feed (CSP-safe SVG DOM)
 // CS2-like white filled icons (24x24) for the kill feed
 const ICON={
  hs:'M12 2a8 8 0 0 0-8 8c0 2.8 1.4 4.9 3.4 6.2V21h9.2v-4.8c2-1.3 3.4-3.4 3.4-6.2a8 8 0 0 0-8-8zM8.6 9.1a2 2 0 1 1 0 4 2 2 0 0 1 0-4zm6.8 0a2 2 0 1 1 0 4 2 2 0 0 1 0-4zM12 13.6l1.3 2.3h-2.6z',
  wall:'M2 3h7v18H2zM11 10.5h7V7l5 5-5 5v-3.5h-7z',
  flash:'M12 7.5a4.5 4.5 0 1 1 0 9 4.5 4.5 0 0 1 0-9zM11 0h2v5h-2zM11 19h2v5h-2zM0 11h5v2H0zM19 11h5v2h-5zM3.5 2.1 7 5.6 5.6 7 2.1 3.5zM17 17l3.5 3.5-1.4 1.4-3.5-3.5zM2.1 20.5 5.6 17 7 18.4l-3.5 3.5zM17 7l3.5-3.5 1.4 1.4L18.4 8.4z',
  smoke:'M6.5 19a4.5 4.5 0 0 1-.6-9 6 6 0 0 1 11.5-1.6A4.5 4.5 0 1 1 18 19z',
  first:'M5 2h2v20H5zM7 3h12l-3 4.5L19 12H7z',
  armor:'M12 2 20 5v6c0 5.5-3.4 9-8 11-4.6-2-8-5.5-8-11V5z',
  kit:'M5 3h4v7l3 3 3-3V3h4v8l-5 5v5h-4v-5l-5-5z',
  dead:'M12 2a8 8 0 0 0-8 8c0 2.8 1.4 4.9 3.4 6.2V21h9.2v-4.8c2-1.3 3.4-3.4 3.4-6.2a8 8 0 0 0-8-8zM8.6 9.1a2 2 0 1 1 0 4 2 2 0 0 1 0-4zm6.8 0a2 2 0 1 1 0 4 2 2 0 0 1 0-4z'};
 // weapon icons: chunky low-poly silhouettes on a 16-unit-high grid (muzzle right), [width, path]
 const GUN={
  pistol:[17,'M1 3h15v4H9.6l-.4 1.6H7.4L6.2 14H2.2l1.3-6.4L1 7z'],
  usp:[22,'M1 3h12v.6h8v2.8h-8V7H9.6l-.4 1.6H7.4L6.2 14H2.2l1.3-6.4L1 7z'],
  deagle:[20,'M1 2.4h18v4.8H10l-.5 1.8H7.6l-1.4 5.6H1.8l1.5-6.6L1 7.2z'],
  smg:[26,'M1 4h3v1h4V3h14v2h3v2.5h-3V8h-6v3.6h-2.6V8h-3.2l-.3 1h-.4l-1 5.5H5.2L6.2 8H4v1H1z'],
  ak:[40,'M1 5.6 9 4v-.5h15V3h3v.5h5V2h1v2.5h6v2h-6V7h-3l-1 1h-4.4c.4 2.4 1.4 4.6 3.4 6.4l-3 1.2c-1.8-2.2-2.8-4.8-3.1-7.6H18l-.4 1.5h-1l-1.1 4.5h-3l1-6H10l-9 3.6z'],
  m4:[40,'M1 4h2v1l7-.5v-1h3V2h11v1.5h7V1.6h1.5v1.9h.5v1h6v2h-6v1H24l.5 6-3 .5-.5-6.5h-3l-.4 1.7h-1L15.5 14h-3l1-6.5H10l-2 1.5H3v1H1z'],
  m4s:[44,'M1 4h2v1l7-.5v-1h3V2h11v1.5h9V3h10v4H33v.5H24l.5 6-3 .5-.5-6.5h-3l-.4 1.7h-1L15.5 14h-3l1-6.5H10l-2 1.5H3v1H1z'],
  awp:[46,'M1 5h2v.5l9-.5 2 1h12v-.5h19v2H26v1h-4V11h-3V8.5h-2l-.4 1.5h-1l-1.1 4.5h-3l1-5.5L9 10.5l-6 1v.5H1zM5 7.2l5-.2v1.6l-4.5.4zM14 1.5l3 .7h6l3-1.2v3.6l-3-.8h-1V6h-1V3.8h-2.5V6h-1V3.8H17l-3 .6z'],
  ssg:[44,'M1 5.8h2v.4l9-.4 2 .8h11V6h18v1.6H25v1h-3.6v2.2h-2.6V8.6h-1.8l-.4 1.4h-1l-1 4h-2.8l.9-5L9 10.4l-6 .8v.6H1zM5 7.6l4.8-.2v1.2l-4.4.4zM15 2.4l2.6.6h5L25 2v3l-2.4-.7h-.8V6h-.9V4.3H18.6V6h-.9V4.3h-.1L15 5z'],
  shotgun:[40,'M1 6 9 4.5l1-.5h29v1.8h-3v1.6h-5V9h-7V7.4h-6l-.4 1.6h-1l-1.1 4.5h-3l1-6H9l-8 4z'],
  knife:[24,'M1 7h7l1-1.4h1V7h4l9-1.4c-1.2 2-3 3.4-5.4 4H10v1H9L8 9.6H1z'],
  he:[16,'M5 6h6l2 2v4l-2 2H5l-2-2V8zM6.5 3.4h3V6h-3zM9.5 4l4-2 .6 1-4.6 2.2z'],
  fire:[16,'M5.5 7h5l1 2v6h-7V9zM6.8 4.6h2.4V7H6.8zM8 .4l2 2.6-.4 1.4H6.4L6 3z'],
  c4:[18,'M1 4h16v9H1zM10 6v5h5V6zM3 6v2.5h5V6z'],
  zeus:[18,'M1 4h10v3.4H6.4L5.4 13H2l1.2-5.6H1zM15 1l-3 5h2.4L12 11l5-6.4h-2.4L17 1z']};
 const GUN_OF=w=>{w=String(w||'').toLowerCase();
  if(w==='awp')return 'awp';if(/ssg08|scar20|g3sg1/.test(w))return 'ssg';if(/m4a1_silencer/.test(w))return 'm4s';if(/ak47|galil/.test(w))return 'ak';
  if(/m4a1|famas|aug|sg556|negev|m249/.test(w))return 'm4';if(/mp9|mac10|mp7|mp5|ump|p90|bizon/.test(w))return 'smg';if(/nova|xm1014|mag7|sawed/.test(w))return 'shotgun';
  if(/knife|bayonet/.test(w))return 'knife';if(/hegrenade|^he$/.test(w))return 'he';if(/molotov|incgrenade|inferno|incendiary/.test(w))return 'fire';if(w==='c4')return 'c4';if(w==='taser')return 'zeus';
  if(/deagle|revolver/.test(w))return 'deagle';if(/usp/.test(w))return 'usp';return 'pistol';};
 const NADE_KEY={smokegrenade:'smoke',smoke:'smoke',flashbang:'flash',flash:'flash',hegrenade:'he',he:'he',molotov:'fire',incgrenade:'fire',incendiary:'fire',decoy:'decoy'};
 let layoutsPromise=null;
 function loadLayouts(){if(!layoutsPromise)layoutsPromise=fetch('/cs-league/static/emsim_layouts.json',{cache:'force-cache'}).then(r=>{if(!r.ok)throw new Error('地图节点数据加载失败');return r.json();}).catch(e=>{layoutsPromise=null;throw e;});return layoutsPromise;}
 const wname=w=>WEAPON[w]||w||'?';
 const clock=s=>{s=Math.max(0,Math.ceil(s));return Math.floor(s/60)+':'+String(s%60).padStart(2,'0');};
 function icon(name,title,size=16){const s=svgNode('svg',{viewBox:'0 0 24 24',width:size,height:size,class:'kf-ic kf-'+name});s.append(svgNode('path',{d:ICON[name],'fill-rule':'evenodd'}));if(title)s.append(svgNode('title',{},title));return s;}
 function gun(w,h=16){const k=GUN_OF(w),[gw,d]=GUN[k],s=svgNode('svg',{viewBox:`0 0 ${gw} 16`,width:Math.round(h*gw/16),height:h,class:'gun gun-'+k});s.append(svgNode('path',{d,'fill-rule':'evenodd'}),svgNode('title',{},wname(w)));return s;}
 function projector(layout,frames){
  // layout nodes are 0..1; frames are layout*scale when space==='layout', else fit their own bounds
  const flip=layout&&layout.y_up!==false;let fx=v=>v,fy=v=>v;
  if(frames&&frames.space!=='layout'){const xs=frames.x.flat().filter(v=>v!=null),ys=frames.y.flat().filter(v=>v!=null);const lo=[Math.min(...xs),Math.min(...ys)],span=Math.max(Math.max(...xs)-lo[0],Math.max(...ys)-lo[1])||1;fx=v=>(v-lo[0])/span;fy=v=>(v-lo[1])/span;}
  const scale=frames?.scale||1000,size=Math.min(W,H)-2*PAD,ox=(W-size)/2,oy=(H-size)/2;
  const node=p=>[ox+p[0]*size,oy+(flip?1-p[1]:p[1])*size];
  const frame=(x,y)=>x==null||y==null?null:node([fx(x/scale),fy(y/scale)]);
  const w2l=layout?.world_to_layout,tf=layout?.transform;
  const world=(x,y)=>x==null||y==null?null:w2l?node([x*w2l[0]+w2l[1],y*w2l[2]+w2l[3]]):tf?node([(x-tf.x0)/tf.scale,(y-tf.y0)/tf.scale]):null;
  return {node,frame,world};
 }
 function at(frames,t){
  // linear interpolation between 0.25 s samples
  const dt=frames.dt||.25,n=frames.x.length;if(!n)return null;const f=Math.max(0,Math.min(n-1,t/dt)),i=Math.floor(f),j=Math.min(n-1,i+1),w=f-i;
  return frames.players.map((aid,k)=>{const x0=frames.x[i][k],x1=frames.x[j][k],y0=frames.y[i][k],y1=frames.y[j][k];return {aid,x:x0==null?null:x0+(x1-x0)*w,y:y0==null?null:y0+(y1-y0)*w,hp:frames.hp[w<.5?i:j]?.[k]??0};});
 }
 // radar floor: edges grouped into height bands, each drawn as wall outline + floor fill (lower levels darker)
 const MAPTONE={dust:['#c2a26c','#3b3227','#1c1813'],mirage:['#bda67c','#3a352c','#1b1915'],inferno:['#b08868','#3d3029','#1d1714'],nuke:['#97a2a8','#2d3438','#15191c'],
  ancient:['#97a487','#2d342b','#151913'],anubis:['#bba980','#2f3530','#161916'],overpass:['#a2a39c','#2f3133','#16171a']};
 const shadeHex=(h,f)=>'#'+[1,3,5].map(i=>Math.max(0,Math.min(255,Math.round(parseInt(h.slice(i,i+2),16)*f))).toString(16).padStart(2,'0')).join('');
 function drawMap(svg,layout,P){
  const tone=MAPTONE[layout.map]||MAPTONE.dust;
  const defs=svgNode('defs',{}),bg=svgNode('radialGradient',{id:'v8bg',cx:'50%',cy:'45%',r:'70%'});
  bg.append(svgNode('stop',{offset:0,'stop-color':'#111b26'}),svgNode('stop',{offset:1,'stop-color':'#05080c'}));
  const grid=svgNode('pattern',{id:'v8grid',width:40,height:40,patternUnits:'userSpaceOnUse'});grid.append(svgNode('path',{d:'M40 0H0V40',fill:'none',stroke:'#ffffff',opacity:.035}));
  const blur=svgNode('filter',{id:'v8blur',x:'-50%',y:'-50%',width:'200%',height:'200%'});blur.append(svgNode('feGaussianBlur',{stdDeviation:5}));
  const glow=svgNode('filter',{id:'v8glow',x:'-50%',y:'-50%',width:'200%',height:'200%'});glow.append(svgNode('feGaussianBlur',{stdDeviation:2.5}));
  const tex=svgNode('filter',{id:'v8tex',x:0,y:0,width:'100%',height:'100%'});
  tex.append(svgNode('feTurbulence',{type:'fractalNoise',baseFrequency:.8,numOctaves:2,seed:7,result:'n'}),svgNode('feColorMatrix',{in:'n',type:'saturate',values:0,result:'g'}),
   svgNode('feComponentTransfer',{in:'g',result:'a'}),svgNode('feComposite',{in:'a',in2:'SourceGraphic',operator:'in',result:'t'}),svgNode('feBlend',{in:'SourceGraphic',in2:'t',mode:'multiply'}));
  tex.querySelector('feComponentTransfer').append(svgNode('feFuncA',{type:'linear',slope:.35}));
  const roof=svgNode('pattern',{id:'v8roof',width:14,height:14,patternUnits:'userSpaceOnUse',patternTransform:'rotate(35)'});roof.append(svgNode('rect',{width:14,height:14,fill:tone[2]}),svgNode('path',{d:'M0 0V14',stroke:'#ffffff',opacity:.035,'stroke-width':6}));
  defs.append(bg,grid,blur,glow,tex,roof);svg.append(defs,svgNode('rect',{width:W,height:H,fill:'url(#v8roof)'}),svgNode('rect',{width:W,height:H,fill:'url(#v8bg)',opacity:.55}));
  const pts=layout.nodes.map(P.node),z=layout.z||[],zs=z.filter(v=>v!=null).slice().sort((a,b)=>a-b),q=f=>zs.length?zs[Math.floor((zs.length-1)*f)]:0;
  const cut=[q(.34),q(.67)],band=i=>{const v=z[i];return v==null?1:v<cut[0]?0:v<cut[1]?1:2;};
  const paths=['','',''];for(const [a,b]of layout.edges||[]){const p=pts[a],r=pts[b];if(!p||!r)continue;const k=Math.max(band(a),band(b));paths[k]+=`M${p[0].toFixed(1)},${p[1].toFixed(1)}L${r[0].toFixed(1)},${r[1].toFixed(1)}`;}
  const FLOOR=[shadeHex(tone[0],.78),shadeHex(tone[0],.9),tone[0]],floor=svgNode('g',{filter:'url(#v8tex)'});svg.append(floor);
  paths.forEach((d,k)=>{if(!d)return;floor.append(svgNode('path',{d,stroke:tone[1],'stroke-width':30,'stroke-linecap':'round','stroke-linejoin':'round',fill:'none'}),svgNode('path',{d,stroke:FLOOR[k],'stroke-width':23,'stroke-linecap':'round','stroke-linejoin':'round',fill:'none'}));});
  for(const [site,v]of Object.entries(layout.sites||{})){const list=Array.isArray(v)&&Array.isArray(v[0])?v:[v],c=list.map(p=>Array.isArray(p)?p:[p.x,p.y]),p=[c.reduce((a,r)=>a+r[0],0)/c.length,c.reduce((a,r)=>a+r[1],0)/c.length];const [x,y]=P.node(p);
   svg.append(svgNode('circle',{cx:x,cy:y,r:46,fill:'#b3261e','fill-opacity':.22,stroke:'#7a1a12','stroke-opacity':.85,'stroke-width':2.5,'stroke-dasharray':'8 6'}),
    svgNode('text',{x,y:y+13,'text-anchor':'middle',fill:'#fff4ec',stroke:'#5a160e','stroke-width':5,'paint-order':'stroke','font-size':38,'font-weight':900,'font-family':'Bahnschrift,Arial Narrow,sans-serif'},site));}
  for(const [side,list]of Object.entries(layout.spawns||layout.spawn||{}))for(const p of (Array.isArray(list[0])||typeof list[0]==='object'?list:[list]).slice(0,1)){const [x,y]=P.node(Array.isArray(p)?p:[p.x,p.y]);
   svg.append(svgNode('text',{x,y:y-16,'text-anchor':'middle',fill:'#1b1712','fill-opacity':.75,'font-size':13,'font-weight':700,'letter-spacing':2,'font-family':'Bahnschrift,Arial Narrow,sans-serif'},side+' SPAWN'));}
 }
 function replay(out,found,m,mapIndex,setTimer){
  const host=el('div','v7-replay');out.append(host);
  if(!found.frames){host.append(el('p','','本回合没有位置采样数据（可能是旧记录），仅显示事件。'));}
  const area=el('div','replay-area detailed-replay v8-replay'),mapHost=el('div','detailed-map-host'),side=el('aside','replay-side');area.append(mapHost,side);host.append(area);
  // team tactic cards (was a one-line summary)
  const tac=found.tactic||[],buy=found.buy||[],cards=el('div','tac-cards');
  for(const i of [0,1]){const ev=found.events?.find(e=>e.kind==='tactic'&&e.team===i),c=el('div','tac-card team-'+i);
   c.append(el('div','tac-head'));c.firstChild.append(el('b','',m.names[i]),el('span','tac-side side-'+(i===found.attack?'t':'ct'),i===found.attack?'T 进攻':'CT 防守'));
   c.append(el('strong','',found.tactic_zh?.[i]||(tac[i]&&tac[i]!=='default'?tac[i]:'默认战术')),el('small','',(BUY[buy[i]]||buy[i]||'?')+(ev?.auto?(ev.smart?' · 智能托管':' · 原版 AI 托管'):'')));cards.append(c);}
  const comms=el('section','comms'),commsList=el('div','comms-list'),feed=el('section','event-feed'),feedList=el('div','event-list');
  comms.append(el('h4','','战术播报'),commsList);feed.append(el('h4','','回合事件'),feedList);side.append(cards,comms,feed);
  const status=el('p','detail-note','加载地图节点…');mapHost.append(status);
  let timer=null;
  loadLayouts().then(all=>{
   status.remove();const layout=all[m.completed[mapIndex].graph?.emsim]||null;
   if(!layout){mapHost.append(el('p','','缺少该地图的节点数据。'));return;}
   build(layout);
  }).catch(e=>{status.textContent=e.message;});
  function build(layout){
   const P=projector(layout,found.frames);const names=Object.fromEntries((found.start||[]).map(p=>[p.aid,p]));
   const teamOf=aid=>Number(String(aid).split(':')[0]);
   const head=el('div','arena-map-header');head.append(el('div','',m.completed[mapIndex].name),el('span','',`R${found.number} · ${found.score?.join(' : ')||''}`+(found.result?' · '+(RESULT[found.result]||found.result):'')));mapHost.append(head);
   const stage=el('div','map-stage');mapHost.append(stage);
   const svg=svgNode('svg',{viewBox:`0 0 ${W} ${H}`,class:'tactical-map',role:'img','aria-label':m.completed[mapIndex].name+' 俯视回放'});stage.append(svg);drawMap(svg,layout,P);
   // HUD: alive counts + round clock / C4 timer (top centre), kill feed (top left)
   const hud=el('div','map-hud'),alive=[el('b','hud-alive team-0'),el('b','hud-alive team-1')],clockBox=el('div','hud-clock'),clockT=el('strong',''),clockL=el('small','');clockBox.append(clockT,clockL);
   const nm=[el('span','hud-name team-0',m.names[0]),el('span','hud-name team-1',m.names[1])];hud.append(nm[0],alive[0],clockBox,alive[1],nm[1]);
   const killfeed=el('div','killfeed');killfeed.setAttribute('aria-live','polite');stage.append(hud,killfeed);
   const over=svgNode('svg',{viewBox:`0 0 ${W} ${H}`,class:'map-overlay','aria-hidden':'true'});stage.append(over);
   const fx=svgNode('g',{'pointer-events':'none'}),actors=svgNode('g',{});over.append(fx,actors);
   // flat / 2.5D switch; 2.5D follows the same replay clock (draw() hands it the current state)
   let v3=null;const mapKey=m.completed[mapIndex].graph?.emsim,vb={};
   if(MAP3D.includes(mapKey)){const vt=el('div','view-toggle');vb['2d']=button('平面',()=>setView('2d'),'quiet');vb['3d']=button('2.5D',()=>setView('3d'),'quiet');vt.append(vb['2d'],vb['3d']);head.append(vt);}
   function setView(v){if(!vb['3d'])v='2d';ST.view=v;try{localStorage.setItem('cs-replay-view',v);}catch(e){}
    for(const k in vb)vb[k].setAttribute('aria-pressed',String(k===v));stage.classList.toggle('view-3d',v==='3d');
    if(v==='3d'&&!v3)load3d().then(()=>{if(ST.view!=='3d'||v3||!host.isConnected)return;v3=CSMatch3D.mount(stage,{map:mapKey,layout,frames:found.frames});draw();})
     .catch(e=>{const n=el('div','m3d m3d-msg',e.message);stage.append(n);});
    else if(v!=='3d'&&v3){v3.destroy();v3=null;}}
   // tournament HUD under the map: per team a header + 5 player panels (photo, HP, gear, weapon, utility, money, map K/A/D, round kills)
   const bhud=el('div','bhud');mapHost.append(bhud);const cells={};
   const stat=(team,nm)=>(m.completed[mapIndex]?.stats||[]).find(x=>x.team===team&&x.name===nm);
   const photo=(team,nm)=>{const r=(m.rosters?.[team]||[]).find(x=>x.name===nm);if(!r)return null;if(r.photo)return r.photo;const pid=String(r.id||'').split('~')[0];return !m.world&&pid&&!pid.startsWith('w-')?'/cs-league/photo/'+encodeURIComponent(pid):null;};
   for(const team of [0,1]){const col=el('div','bhud-team team-'+team),h=el('div','bhud-head');
    h.append(el('strong','',m.names[team]),el('span','bhud-side side-'+(team===found.ct?'ct':'t'),team===found.ct?'CT':'T'),el('b','bhud-score',found.score?.[team]??''));col.append(h);
    for(const p of (found.start||[]).filter(a=>a.team===team)){const b=el('div','bp'),ava=img(photo(team,p.name)||'/cs-league/static/silhouette.svg','bp-ava',p.name);ava.addEventListener('error',()=>{ava.src='/cs-league/static/silhouette.svg';},{once:true});
     const main=el('div','bp-main'),top=el('div','bp-top'),hp=el('b','bp-hp','100'),nm=el('strong','bp-name',p.name),gear=el('span','bp-gear'),wpn=el('span','bp-wpn'),bar=el('div','bp-bar'),fill=el('i'),bot=el('div','bp-bot'),util=el('span','bp-util'),rk=el('span','bp-rk');
     if(p.armor)gear.append(icon('armor',p.helmet?'护甲+头盔':'护甲',13));if(p.kit)gear.append(icon('kit','拆弹器',13));wpn.append(gun(p.weapon,14));bar.append(fill);top.append(hp,nm,gear,wpn);
     const st=stat(team,p.name);bot.append(el('span','bp-money','$'+(p.money??0)),util,rk,el('span','bp-kad',st?`${st.kills} / ${st.assists} / ${st.deaths}`:''));main.append(top,bar,bot);b.append(ava,main);col.append(b);
     cells[p.aid]={b,hp,fill,util,rk,wpn,weapon:p.weapon,nades:(p.grenades||[]).map(x=>NADE_KEY[x]||x)};}
    const lab=el('div','bhud-legend');lab.append(el('span','','HP · 选手 · 装备 · 武器'),el('span','','$ · 道具 · 本回合击杀 · K / A / D（本图）'));col.append(lab);bhud.append(col);}
   const raw=(found.raw_events||found.events||[]).slice().sort((a,b)=>a.t-b.t),dur=found.duration||((found.frames?.x.length||0)*(found.frames?.dt||.25));
   const controls=el('div','replay-buttons'),stamp=el('span',''),speed=el('select');speed.setAttribute('aria-label','播放速度');for(const n of [.5,1,2,4,8])speed.append(new Option(n+'×',n));const rkey=m.id+':'+mapIndex+':'+found.number;if(ST.key!==rkey){ST.key=rkey;ST.t=0;ST.running=!ST.userPaused;}speed.value=ST.speed;speed.addEventListener('change',()=>{ST.speed=speed.value;});let t=Math.min(ST.t,dur),running=ST.running&&t<dur;const sync=()=>{ST.t=t;ST.running=running;};
   const play=button(running?'暂停回放':(t>=dur?'回放结束':'继续回放'),()=>{if(t>=dur){t=0;}running=!running;ST.userPaused=!running;sync();play.textContent=running?'暂停回放':'继续回放';},'quiet');
   const seek=el('input','replay-seek');seek.type='range';seek.min=0;seek.max=dur;seek.step=.25;seek.value=t;seek.setAttribute('aria-label','回放进度');seek.addEventListener('input',()=>{t=Number(seek.value);running=false;ST.userPaused=true;sync();play.textContent='继续回放';draw();});
   controls.append(play,button('重新播放',()=>{t=0;running=true;ST.userPaused=false;sync();play.textContent='暂停回放';},'quiet'),button('下一次击杀',()=>{const n=raw.find(e=>e.t>t+.01&&e.kind==='kill');t=n?n.t:dur;running=false;ST.userPaused=true;sync();play.textContent='继续回放';draw();},'quiet'),speed,stamp);
   // playback bar right under the map (was below the player panels): play · progress · time · speed
   const rbar=el('div','replay-bar');controls.insertBefore(seek,play.nextSibling);rbar.append(controls);mapHost.insertBefore(rbar,bhud);
   const lastPos={};
   function posOf(aid,frame){const r=frame?.find(p=>p.aid===aid);if(r&&r.x!=null){const q=P.frame(r.x,r.y);if(q){lastPos[aid]=q;return q;}}return lastPos[aid]||null;}
   const GSPEED=43.956,origin=new Map(),scaleW=layout.world_to_layout?.[0]||(layout.transform?1/layout.transform.scale:.01);
   const flyOf=(e,pos)=>{const o=throwFrom(e);if(!o||!pos)return .6;const px=Math.min(W,H)-2*PAD;return Math.max(.3,Math.min(3.5,Math.hypot(pos[0]-o[0],pos[1]-o[1])/px/scaleW/GSPEED));};
   function throwFrom(e){if(!origin.has(e)){const f=found.frames?at(found.frames,e.t):null,r=f?.find(p=>p.aid===e.actor);origin.set(e,r&&r.x!=null?P.frame(r.x,r.y):lastPos[e.actor]||null);}return origin.get(e);}
   function nadeFx(e,[x,y],age,g,FLY){
    const key=NADE_KEY[e.type]||'decoy',o=throwFrom(e);
    if(age<FLY&&o){const k=age/FLY,mx=(o[0]+x)/2,my=(o[1]+y)/2-Math.hypot(x-o[0],y-o[1])*.25,px=(1-k)*(1-k)*o[0]+2*(1-k)*k*mx+k*k*x,py=(1-k)*(1-k)*o[1]+2*(1-k)*k*my+k*k*y;
     fx.append(svgNode('path',{d:`M${o[0]},${o[1]}Q${mx},${my} ${x},${y}`,fill:'none',stroke:g[1],'stroke-width':1.5,'stroke-dasharray':'3 5',opacity:.55}),svgNode('circle',{cx:px,cy:py,r:4,fill:g[1],stroke:'#05080c','stroke-width':1}));return;}
    const a=age-FLY,dur=g[2],fade=Math.max(0,Math.min(1,(dur-a)/1.5));if(a>dur)return;const G=svgNode('g',{});
    if(key==='smoke'){const r=40*Math.min(1,.35+a/1.4);G.setAttribute('opacity',fade);G.append(svgNode('circle',{cx:x,cy:y,r:r+6,fill:'#9aa6b2','fill-opacity':.35,filter:'url(#v8blur)'}));
     for(const [dx,dy,s]of [[-.45,-.2,.62],[.4,-.3,.6],[.05,.35,.66],[-.25,.25,.5],[.3,.2,.52],[0,-.05,.7]])G.append(svgNode('circle',{cx:x+dx*r,cy:y+dy*r,r:r*s,fill:'#d7dde3','fill-opacity':.5,filter:'url(#v8blur)'}));
     G.append(svgNode('text',{x,y:y+4,'text-anchor':'middle',fill:'#1b232c','font-size':12,'font-weight':800,opacity:.8},Math.ceil(dur-a)+'s'));}
    else if(key==='fire'){const r=31*Math.min(1,.4+a/.6);G.setAttribute('opacity',fade);G.append(svgNode('circle',{cx:x,cy:y,r:r+4,fill:'#ff4d1c','fill-opacity':.28,filter:'url(#v8blur)'}));
     for(let i=0;i<7;i++){const ang=i*2.4+e.t,j=.55+.15*Math.sin(t*14+i*1.7);G.append(svgNode('circle',{cx:x+Math.cos(ang)*r*.5,cy:y+Math.sin(ang)*r*.5,r:r*.42*j,fill:i%2?'#ffb23a':'#ff6a1f','fill-opacity':.55,filter:'url(#v8glow)'}));}
     G.append(svgNode('text',{x,y:y+4,'text-anchor':'middle',fill:'#fff3d6','font-size':11,'font-weight':800},Math.ceil(dur-a)+'s'));}
    else if(key==='flash'){const k=Math.min(1,a/dur);G.append(svgNode('circle',{cx:x,cy:y,r:10+k*70,fill:'#fffbe0','fill-opacity':.55*(1-k),filter:'url(#v8glow)'}),svgNode('circle',{cx:x,cy:y,r:6+k*12,fill:'#ffffff','fill-opacity':1-k}));}
    else if(key==='he'){const k=Math.min(1,a/dur);G.append(svgNode('circle',{cx:x,cy:y,r:8+k*46,fill:'none',stroke:'#ff8a3d','stroke-width':4*(1-k)+1,opacity:1-k}),svgNode('circle',{cx:x,cy:y,r:14*(1-k)+2,fill:'#ffd27a','fill-opacity':1-k,filter:'url(#v8glow)'}));}
    else G.append(svgNode('circle',{cx:x,cy:y,r:8,fill:'none',stroke:g[1],'stroke-dasharray':'3 3',opacity:fade}));
    fx.append(G);}
   const who=(aid,cls='')=>el('span','kf-name team-'+teamOf(aid)+cls,names[aid]?.name||aid||'?');
   let feedKey='',commsKey='',eventsKey='';
   function draw(){
    fx.replaceChildren();actors.replaceChildren();const frame=found.frames?at(found.frames,t):null;let bomb=null;const dead=new Set(),blind={},kills=[],calls=[],events=[],thrown={},picked={};
    for(const e of raw){if(e.t>t)break;const A=names[e.actor]?.name||e.actor||'',V=names[e.target]?.name||e.target||'';
     if(e.kind==='kill'){dead.add(e.target);kills.push(e);
      if(t-e.t<1.5){const a=posOf(e.actor,frame),v=posOf(e.target,frame);if(a&&v)fx.append(svgNode('line',{x1:a[0],y1:a[1],x2:v[0],y2:v[1],stroke:COLORS[teamOf(e.actor)]||'#fff','stroke-width':3,'stroke-linecap':'round',opacity:1-(t-e.t)/1.5}));}}
     else if(e.kind==='grenade'){const g=NADE[e.type]||[e.type,'#ddd',2];events.push([e.t,`${A} · ${g[0]}`,'nade',teamOf(e.actor)]);(thrown[e.actor]||=[]).push(NADE_KEY[e.type]);
      {const pos=P.world(e.x,e.y)||(e.lx!=null?P.world(e.lx/1000,e.ly/1000):null);if(pos){const fly=flyOf(e,pos);if(t-e.t<g[2]+fly)nadeFx(e,pos,t-e.t,g,fly);}}}
     else if(e.kind==='blind'){blind[e.target]=e.t+(e.sec||0);if(e.sec>=.5)events.push([e.t,`${V} 被致盲 ${Number(e.sec).toFixed(1)}s`,'blind',teamOf(e.target)]);}
     else if(e.kind==='plant'){bomb={site:e.site,t:e.t,pos:posOf(e.actor,frame)};events.push([e.t,`${A} 在 ${e.site??''} 点安放炸弹`,'bomb',teamOf(e.actor)]);}
     else if(e.kind==='defuse_start'){events.push([e.t,`${A} 开始拆包`,'bomb',teamOf(e.actor)]);}
     else if(e.kind==='defuse'){bomb=null;events.push([e.t,`${A} 拆除炸弹`,'bomb',teamOf(e.actor)]);}
     else if(e.kind==='explode'){bomb=null;events.push([e.t,'炸弹爆炸','bomb',-1]);}
     else if(e.kind==='drop'||e.kind==='pickup'){if(e.kind==='pickup'&&e.weapon&&e.weapon!=='c4')picked[e.actor]=e.weapon;if(e.item==='c4'||e.weapon==='c4'||e.item==='bomb')events.push([e.t,`${A} ${e.kind==='drop'?'掉落':'捡起'} C4`,'bomb',teamOf(e.actor)]);}
     else if(e.kind==='mirage_support' || e.kind==='team_support'){events.push([e.t,A+(e.source==='plant_sound'?' 听到下包声后投出':e.source==='contact'?' 根据队友报点投出':' 按地图投掷点投出')+(NADE[e.type]?.[0]||e.type),'nade',e.team]);}
     else if(e.kind==='mirage_rotate' || e.kind==='team_rotate'){events.push([e.t,A+' 支援 '+e.site+'，另一包点有 '+e.other_anchors+' 人留守','call',e.team]);}
     else if(e.kind==='mirage_retake' || e.kind==='team_retake'){events.push([e.t,A+' 投烟掩护 '+(names[e.defuser]?.name||e.defuser)+' 拆包','nade',e.team]);}
     else if(e.kind==='mirage_fake' || e.kind==='team_fake'){events.push([e.t,A+' 向 '+e.site+' 佯动，持包人准备转向另一侧','call',e.team]);}
     else if(e.kind==='call'){calls.push(e);}
     else if(e.kind==='round_end'){events.push([e.t,`${m.names[e.winner]??''} 赢下本回合 · ${RESULT[e.result]||e.result||''}`,'end',e.winner]);}
    }
    // HUD
    for(const team of [0,1])alive[team].textContent=(found.start||[]).filter(p=>p.team===team&&!dead.has(p.aid)).length;
    const planted=bomb||raw.some(e=>e.kind==='plant'&&e.t<=t)&&!raw.some(e=>(e.kind==='defuse'||e.kind==='explode')&&e.t<=t);
    const plantEv=raw.find(e=>e.kind==='plant'&&e.t<=t);
    if(planted&&plantEv){clockT.textContent=clock(C4_TIME-(t-plantEv.t));clockL.textContent='C4 已安放';clockBox.className='hud-clock bomb';}
    else{clockT.textContent=clock(ROUND_TIME-t);clockL.textContent=t>=dur?'回合结束':'回合时间';clockBox.className='hud-clock';}
    // kill feed: last 5 kills, each for 7 s of replay time (newest at the bottom, like CS)
    const shown=kills.filter(e=>t-e.t<7).slice(-5),fk=shown.map(e=>e.t).join(',');
    if(fk!==feedKey){feedKey=fk;killfeed.replaceChildren();for(const e of shown){const row=el('div','kf-row'+(e.first?' first':''));
      row.append(who(e.actor));if(e.assist){row.append(el('span','kf-plus','+'),who(e.assist,' assist'));}
      if(e.flash_assist&&e.flash_assist!==e.assist){row.append(el('span','kf-plus','+'),icon('flash','闪光助攻'),who(e.flash_assist,' assist'));}
      row.append(gun(e.weapon,17));if(e.flash)row.append(icon('flash','致盲击杀'));if(e.wallbang)row.append(icon('wall','穿墙'));if(e.headshot)row.append(icon('hs','爆头'));
      row.append(who(e.target,' victim'));if(e.first)row.append(icon('first','首杀'));killfeed.append(row);}}
    // comms feed (tactical calls), newest first
    // the engine issues one call per player: merge the same team+call within 4 s into one line (×N)
    const grouped=[];for(const e of calls){const g=grouped.at(-1);if(g&&g.team===e.team&&g.call===e.call&&e.t-g.t<4)g.n++;else grouped.push({...e,n:1});}
    const ck=grouped.length+':'+(grouped.at(-1)?.n??'');
    if(ck!==commsKey){commsKey=ck;commsList.replaceChildren();if(!grouped.length)commsList.append(el('p','comms-empty','等待指令…'));
     grouped.slice().reverse().slice(0,14).forEach((e,i)=>{const r=el('div','comm team-'+e.team+(i===0?' latest':''));r.append(el('time','',clock(e.t)),el('b','',(e.side||(e.team===found.attack?'T':'CT'))),el('span','',(e.call==='LeaveBomb'?((e.side||(e.team===found.attack?'T':'CT'))==='T'?(raw.some(x=>x.kind==='plant'&&x.t<=e.t)?'撤离炸弹':'保枪撤退'):'撤离保枪'):(CALL[e.call]||e.call))));if(e.n>1)r.append(el('i','comm-n','×'+e.n));commsList.append(r);});}
    const ek=events.length+':'+(events.at(-1)?.[0]??'');
    if(ek!==eventsKey){eventsKey=ek;feedList.replaceChildren();if(!events.length)feedList.append(el('p','comms-empty','暂无事件'));
     events.slice().reverse().slice(0,10).forEach(([et,text,kind,team])=>{const r=el('div','rev rev-'+kind+(team>=0?' team-'+team:''));r.append(el('time','',et.toFixed(1)+'s'),el('span','',text));feedList.append(r);});}
    if(bomb&&bomb.pos){const left=Math.max(0,C4_TIME-(t-bomb.t)),[bx,by]=bomb.pos,pulse=.5+.5*Math.sin(t*6);
     fx.append(svgNode('circle',{cx:bx,cy:by,r:18+pulse*8,fill:'none',stroke:'#ff5d5d','stroke-width':2,opacity:.8-pulse*.5}),svgNode('rect',{x:bx-9,y:by-7,width:18,height:14,rx:2,fill:'#ff5d5d'}),
      svgNode('text',{x:bx,y:by-22,'text-anchor':'middle',fill:'#ffd0c4','font-size':13,'font-weight':800},'C4 '+Math.ceil(left)+'s'));}
    for(const p of found.start||[]){const team=p.team,color=COLORS[team],q=posOf(p.aid,frame),row=frame?.find(r=>r.aid===p.aid),hp=dead.has(p.aid)?0:Math.max(0,Math.round(row?.hp??100)),cell=cells[p.aid];
     if(cell){cell.b.classList.toggle('dead',hp<=0);cell.b.classList.toggle('blind',blind[p.aid]>t);cell.b.classList.toggle('low',hp>0&&hp<30);cell.hp.textContent=hp>0?hp:'';cell.fill.style.width=hp+'%';
      const w=picked[p.aid]||p.weapon;if(w!==cell.weapon){cell.weapon=w;cell.wpn.replaceChildren(gun(w,14));}
      const left=cell.nades.slice();for(const k of thrown[p.aid]||[]){const i=left.indexOf(k);if(i>=0)left.splice(i,1);}const uk=hp>0?left.join(','):'';if(cell.util.dataset.k!==uk){cell.util.dataset.k=uk;cell.util.replaceChildren(...(uk?left:[]).map(k=>el('i','u u-'+k)));}
      const n=kills.filter(k=>k.actor===p.aid).length,rk=String(n);if(cell.rk.dataset.k!==rk){cell.rk.dataset.k=rk;cell.rk.replaceChildren(...Array.from({length:n},()=>icon('dead','',12)));}}
     if(!q)continue;const [x,y]=q,g=svgNode('g',{});
     if(hp>0){const r=12,len=2*Math.PI*(r+4);
      if(blind[p.aid]>t)g.append(svgNode('circle',{cx:x,cy:y,r:22,fill:'#fff9d1','fill-opacity':.55}));
      g.append(svgNode('circle',{cx:x+1.5,cy:y+2,r:r+5,fill:'#000',opacity:.35}),svgNode('circle',{cx:x,cy:y,r:r+4,fill:'none',stroke:'#05080c','stroke-width':4,opacity:.7}),
       svgNode('circle',{cx:x,cy:y,r:r+4,fill:'none',stroke:hp<30?'#ff5d5d':color,'stroke-width':3,'stroke-dasharray':`${len*hp/100} ${len}`,transform:`rotate(-90 ${x} ${y})`}),
       svgNode('circle',{cx:x,cy:y,r,fill:color,stroke:'#05080c','stroke-width':2}),
       svgNode('text',{x,y:y+5,'text-anchor':'middle',fill:'#05080c','font-size':14,'font-weight':900,'font-family':'Bahnschrift,Arial Narrow,sans-serif'},Number(p.aid.split(':')[1])+1));}
     else g.append(svgNode('path',{d:`M${x-7},${y-7}l14,14 M${x+7},${y-7}l-14,14`,stroke:color,'stroke-width':3,'stroke-linecap':'round',opacity:.45}));
     g.append(svgNode('title',{},`${p.name} · ${p.role} · ${hp} HP · ${wname(p.weapon)}`));actors.append(g);}
    if(v3)v3.update(t,{frame,dead,blind,raw,start:found.start});
    stamp.textContent=`${t.toFixed(1)} / ${Number(dur).toFixed(1)} 秒`;seek.value=t;
   }
   setView(ST.view);
   draw();timer=setInterval(()=>{if(document.hidden||!running||!host.isConnected){if(!host.isConnected)clearInterval(timer);return;}t=Math.min(dur,t+.1*Number(speed.value));draw();if(t>=dur){running=false;play.textContent='回放结束';}sync();},100);setTimer(timer);
  }
 }
 return {replay,loadLayouts};
})();
