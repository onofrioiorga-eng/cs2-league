'use strict';
/* Team emblems (shared by the league board and the recruit page).
   A team = {name, emblem:{shape,icon,c1,c2,text}, logo}; logo (uploaded image URL) wins over the preset emblem.
   Managers without a saved emblem get a stable automatic one derived from their QQ id. Pure SVG DOM (CSP-safe). */
window.CSEmblem=(()=>{
 const NS='http://www.w3.org/2000/svg';
 const SHAPES=[
  ['盾牌','M50 4 92 17v31c0 25-17 41-42 49C25 89 8 73 8 48V17z'],
  ['六边形','M50 3 91 26v48L50 97 9 74V26z'],
  ['圆形','M50 4a46 46 0 1 1-.01 0z'],
  ['菱形','M50 3 96 50 50 97 4 50z'],
  ['切角','M20 4h60l16 16v60L80 96H20L4 80V20z'],
  ['锦旗','M9 5h82v58L50 96 9 63z']];
 // icons drawn in a 100x100 box, stroked with the second colour
 const ICONS=[
  ['准星','M50 26v14M50 60v14M26 50h14M60 50h14M50 33a17 17 0 1 0 .01 0z'],
  ['星','M50 24l7.6 15.6 17.2 2.5-12.4 12.1 2.9 17.1L50 63.2l-15.3 8.1 2.9-17.1-12.4-12.1 17.2-2.5z'],
  ['闪电','M55 22 33 54h15l-5 24 24-34H52z'],
  ['火焰','M50 22c4 12 18 18 18 33a18 18 0 0 1-36 0c0-9 6-13 8-20 3 6 6 8 9 9-2-9-1-15 1-22z'],
  ['王冠','M28 66h44M30 60l-4-28 14 12 10-16 10 16 14-12-4 28z'],
  ['利剑','M50 20v40M42 60h16M50 60v14M46 74h8M50 20l-5 8M50 20l5 8'],
  ['羽翼','M50 66C40 52 28 44 18 42c6 10 14 18 32 24zM50 66c10-14 22-22 32-24-6 10-14 18-32 24zM50 66V36'],
  ['战眼','M22 50c8-11 17-16 28-16s20 5 28 16c-8 11-17 16-28 16S30 61 22 50zM50 43a7 7 0 1 0 .01 0z'],
  ['山峰','M20 70 40 38l10 14 8-10 22 28z'],
  ['子弹','M44 74V44c0-10 3-17 6-20 3 3 6 10 6 20v30zM42 62h16'],
  ['手雷','M50 38a17 17 0 1 0 .01 0zM46 32h8v6h-8zM54 34l8-6'],
  ['炸弹','M36 38h28v30H36zM42 46h16M42 54h10M60 30l4-6'],
  ['护盾','M50 24 70 31v15c0 13-9 21-20 25-11-4-20-12-20-25V31zM41 47l7 7 12-13'],
  ['利爪','M32 70 42 30M46 72l8-44M60 70l10-36'],
  ['靶心','M50 26a24 24 0 1 0 .01 0zM50 38a12 12 0 1 0 .01 0zM50 48a2 2 0 1 0 .01 0z'],
  ['军衔','M28 40 50 28l22 12M28 54l22-12 22 12M28 68l22-12 22 12'],
  ['三叉戟','M50 24v52M36 30v14c0 6 6 10 14 10s14-4 14-10V30M36 30l-3 5M64 30l3 5M50 24l-4 6M50 24l4 6'],
  ['钻石','M34 36h32l10 12-26 28-26-28zM24 48h52M42 36l-4 12 12 28 12-28-4-12'],
  ['狼头','M30 30l10 12h20l10-12v26L50 74 30 56zM42 52h3M55 52h3'],
  ['骷髅','M50 26c-13 0-21 9-21 20 0 7 3 11 7 14v8h28v-8c4-3 7-7 7-14 0-11-8-20-21-20zM42 48a4 4 0 1 0 .01 0zM58 48a4 4 0 1 0 .01 0zM46 68v-6M54 68v-6']];
 const COLORS=['#ffb23a','#ff7b1c','#ff5d5d','#d6336c','#b26cff','#5b5bff','#3f9bff','#41d1ff','#3fe0a0','#7ed957','#f2f5f9','#8b97a8','#2b3a4c','#151d27','#0b0f15','#c9a227'];
 function hash(s){let h=2166136261;for(const c of String(s))h=Math.imul(h^c.charCodeAt(0),16777619);return h>>>0;}
 function initials(name){const w=String(name||'').match(/[A-Za-z0-9]+/g);return w?w.map(x=>x[0]).join('').slice(0,3).toUpperCase()||String(name).slice(0,2).toUpperCase():'';}
 function auto(uid,name){const h=hash(uid)>>>0;const c1=COLORS[h%10],c2=['#0b0f15','#f2f5f9','#151d27'][(h>>>4)%3];return {shape:h%6,icon:(h>>>8)%20,c1,c2,text:initials(name)};}
 function node(tag,attrs){const n=document.createElementNS(NS,tag);for(const [k,v]of Object.entries(attrs))n.setAttribute(k,String(v));return n;}
 function shade(hex,f){const n=parseInt(hex.slice(1),16),c=[n>>16,n>>8&255,n&255].map(v=>Math.max(0,Math.min(255,Math.round(v*f))));return '#'+c.map(v=>v.toString(16).padStart(2,'0')).join('');}
 let gid=0;
 function svg(e,size=48){
  e=e||{};const shape=SHAPES[e.shape]?.[1]||SHAPES[0][1],icon=ICONS[e.icon]?.[1]||ICONS[0][1],c1=e.c1||COLORS[0],c2=e.c2||'#0b0f15',text=(e.text||'').slice(0,3);
  const id='emg'+(++gid),s=node('svg',{viewBox:'0 0 100 100',width:size,height:size,class:'emblem','aria-hidden':'true'});
  const defs=node('defs',{}),g=node('linearGradient',{id,x1:0,y1:0,x2:0,y2:1});g.append(node('stop',{offset:0,'stop-color':shade(c1,1.18)}),node('stop',{offset:1,'stop-color':shade(c1,.72)}));defs.append(g);s.append(defs);
  s.append(node('path',{d:shape,fill:`url(#${id})`,stroke:c2,'stroke-width':4,'stroke-linejoin':'round'}));
  s.append(node('path',{d:shape,fill:'none',stroke:'rgba(255,255,255,.28)','stroke-width':1.5,transform:'translate(50 50) scale(.84) translate(-50 -50)'}));
  const ic=node('path',{d:icon,fill:'none',stroke:c2,'stroke-width':5,'stroke-linecap':'round','stroke-linejoin':'round'});
  if(text){ic.setAttribute('transform','translate(50 44) scale(.78) translate(-50 -50)');s.append(ic);const t=node('text',{x:50,y:84,'text-anchor':'middle','font-size':text.length>2?15:18,'font-weight':800,'font-family':'Bahnschrift,Arial Narrow,sans-serif',fill:c2,'letter-spacing':1});t.textContent=text;s.append(t);}
  else s.append(ic);
  return s;
 }
 // team: server team object (may be null); uid/name: for the automatic fallback
 function fix(e,uid,name){const a=auto(uid,name),o={...a,...(e||{})};if(!(o.shape>=0&&o.shape<SHAPES.length))o.shape=a.shape;if(!(o.icon>=0&&o.icon<ICONS.length))o.icon=a.icon;for(const k of ['c1','c2'])if(!/^#[0-9a-f]{6}$/i.test(o[k]||''))o[k]=a[k];o.text=String(o.text||'').replace(/[^0-9A-Za-z]/g,'').slice(0,3).toUpperCase();return o;}
 function render(team,uid,name,size=48){
  if(team?.logo){const i=document.createElement('img');i.src=team.logo;i.alt='';i.width=size;i.height=size;i.className='emblem emblem-img';i.loading='lazy';
   i.addEventListener('error',()=>i.replaceWith(svg(team.emblem||auto(uid,name),size)),{once:true});return i;}
  return svg(team?.emblem||auto(uid,team?.name||name),size);
 }
 return {SHAPES,ICONS,COLORS,svg,render,auto,initials,fix};
})();
