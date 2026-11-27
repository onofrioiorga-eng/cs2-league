'use strict';
window.CSTeamStyle = (() => {
  const amber='#ffbd66', blue='#81d6ed';
  // Each plan has five team markers. Paths show intent on an illustrative two-site layout.
  const plans={
    T:{
      balanced:{p:[[51,102],[78,130],[132,111],[168,132],[205,103]],r:[[51,94,51,74],[132,103,132,83],[205,95,205,75]]},
      fast:{p:[[38,105],[48,98],[52,109],[62,101],[73,112]],r:[[44,89,44,59,59,44],[58,88,58,71,73,54]]},
      control:{p:[[44,91],[86,108],[128,89],[162,108],[205,90]],r:[[78,105,93,93],[128,80,128,70],[171,105,185,94]],areas:[[128,75,23]]},
      split:{p:[[41,109],[57,103],[129,99],[146,103],[166,111]],r:[[47,96,47,66,62,49],[132,90,132,71,98,71,79,49]]},
      fake:{p:[[49,91],[150,109],[165,98],[187,115],[204,101]],r:[[169,96,184,77,206,77,206,52]],d:[[50,80,50,58,61,48]]},
      lurk:{p:[[47,101],[61,111],[72,102],[84,113],[211,88]],r:[[57,92,57,69,69,52]],d:[[211,78,211,65,178,65,167,53]]}
    },
    CT:{
      balanced:{p:[[47,61],[80,46],[123,73],[180,46],[211,63]],r:[[120,79,110,88],[84,49,94,61]]},
      push:{p:[[46,66],[65,72],[124,75],[181,60],[209,62]],r:[[48,76,48,99,60,110],[124,84,124,103],[208,72,208,93]]},
      hold:{p:[[47,54],[82,43],[114,68],[180,47],[211,60]],r:[],areas:[[65,47,25],[191,50,24]]},
      info:{p:[[46,56],[78,48],[123,83],[156,80],[207,59]],r:[[123,92,123,106],[162,85,175,96]],areas:[[145,105,19]]},
      utility:{p:[[47,58],[76,48],[127,69],[182,47],[210,59]],r:[],d:[[76,57,88,68,91,85],[182,55,173,67,173,84]],areas:[[91,87,12],[173,85,11]]},
      retake:{p:[[124,113],[145,110],[166,102],[203,104],[220,97]],r:[[149,101,149,73,176,73,184,56],[211,93,211,72,200,56]],bomb:true}
    }
  };

  function diagram(canvas,side,key) {
    const g=canvas.getContext('2d');
    if(!g)return;
    const plan=plans[side][key]||plans[side].balanced;
    g.setTransform(3,0,0,3,0,0);
    g.clearRect(0,0,260,159);
    const accent=side==='T'?amber:blue;
    const path=(pts,color,width=1,dash=[])=>{
      g.beginPath();g.setLineDash(dash);g.strokeStyle=color;g.lineWidth=width;
      g.moveTo(pts[0],pts[1]);for(let i=2;i<pts.length;i+=2)g.lineTo(pts[i],pts[i+1]);
      g.stroke();g.setLineDash([]);
    };
    function shape(pts,fill,edge) {
      g.beginPath(); g.moveTo(pts[0],pts[1]);
      for(let i=2;i<pts.length;i+=2)g.lineTo(pts[i],pts[i+1]);
      g.closePath();g.fillStyle=fill;g.fill();g.strokeStyle=edge;g.lineWidth=1;g.stroke();
    }
    function circle(x,y,r,fill,edge) {
      g.beginPath();g.arc(x,y,r,0,Math.PI*2);
      if(fill){g.fillStyle=fill;g.fill();}
      if(edge){g.lineWidth=1;g.strokeStyle=edge;g.stroke();}
    }
    for(let i=2;i<260;i+=12)path([i,0,i,159],'#25343a',.5);
    for(let i=3;i<159;i+=12)path([0,i,260,i],'#25343a',.5);
    shape([25,41,45,22,87,22,103,37,103,50,154,50,154,37,176,23,216,23,237,42,237,94,220,110,220,128,191,142,153,138,133,148,93,143,69,137,45,138,24,116], '#203138','#55656a');
    // Wall outlines and cover are schematic; the selected map controls the saved override.
    path([28,52,37,52,37,42,46,33,53,33],'#65777a',1.2);
    path([91,27,96,33,96,46,86,46],'#65777a',1.2);
    path([226,38,226,47,217,47,217,54],'#65777a',1.2);
    path([35,113,35,122,49,131,68,131],'#52686c',1);
    path([207,129,190,135,171,132],'#52686c',1);
    for(const [x,y] of [[34,36],[82,55],[177,35],[213,50],[101,115],[84,67],[156,71]]){
      g.fillStyle='#394b50';g.fillRect(x,y,7,5);g.strokeStyle='#637579';g.strokeRect(x,y,7,5);
    }
    const wall='#101d23',edge='#41555c';
    shape([72,74,81,62,101,62,112,73,105,84,87,84,82,96,72,92],wall,edge);
    shape([147,63,166,63,176,73,175,89,162,95,157,83,144,83],wall,edge);
    shape([92,112,111,99,119,110,117,124,102,129,91,124],wall,edge);
    shape([27,76,36,70,37,84,26,92],wall,edge);
    shape([219,68,236,58,236,78,224,84],wall,edge);
    function site(x,label,active) {
      g.fillStyle=active?'#815735':'#354950';g.fillRect(x,31,27,25);
      g.strokeStyle=active?amber:'#789197';g.lineWidth=1;g.strokeRect(x,31,27,25);
      g.fillStyle=active?'#ffe0b0':'#d2e0df';g.font='bold 14px sans-serif';g.textAlign='center';g.fillText(label,x+13.5,49);
    }
    site(54,'A',false);site(178,'B',!!plan.bomb);
    for(const [x,y,r] of plan.areas||[])circle(x,y,r,accent+'13',accent+'90');
    function arrow(pts,dashed) {
      path(pts,accent,2,dashed?[4,4]:[]);
      const n=pts.length,x=pts[n-2],y=pts[n-1],ang=Math.atan2(y-pts[n-3],x-pts[n-4]);
      path([x-6*Math.cos(ang-.5),y-6*Math.sin(ang-.5),x,y,x-6*Math.cos(ang+.5),y-6*Math.sin(ang+.5)],accent,2);
    }
    for(const pts of plan.r)arrow(pts,false);
    for(const pts of plan.d||[])arrow(pts,true);
    for(const [x,y] of plan.p){
      circle(x,y,5.3,'#142126',accent+'90');circle(x,y,2.7,accent);
    }
  }

  let active;
  function node(tag,cls,text){
    const n=document.createElement(tag);
    if(cls)n.className=cls;
    if(text!==undefined)n.textContent=text;
    return n;
  }
  function button(cls,text,fn){
    const b=node('button',cls,text);b.type='button';b.addEventListener('click',fn);return b;
  }
  function select(label,options,value,onChange){
    const wrap=node('label','ts-field'), input=node('select');
    for(const [key,text] of options)input.add(new Option(text,key));
    input.value=value;input.addEventListener('change',()=>onChange(input.value));
    wrap.append(node('span','',label),input);return wrap;
  }
  async function open(gid,groupToken,managerToken){
    const token=managerToken(); if(!token||active)return;
    const opener=document.activeElement, dlg=node('dialog','team-style');active=dlg;
    dlg.setAttribute('aria-labelledby','ts-title');
    const head=node('header','ts-head'),heading=node('div'),title=node('h2','','战术风格');
    title.id='ts-title';heading.append(title,node('p','','为全装局的智能托管选择打法。'));
    const close=button('ts-close','×',()=>dlg.close());close.setAttribute('aria-label','关闭');
    head.append(heading,close);
    const content=node('div','ts-content'),foot=node('footer','ts-foot'),status=node('span','ts-status','正在读取设置…');
    status.setAttribute('role','status');
    const save=button('ts-save','保存设置',persist);save.disabled=true;
    foot.append(status,save);dlg.append(head,content,foot);document.body.append(dlg);dlg.showModal();
    const valid=()=>dlg.open&&active===dlg&&managerToken()===token;
    const sessionChanged=()=>{if(managerToken()!==token&&dlg.open)dlg.close();};
    addEventListener('cs-login',sessionChanged);
    dlg.addEventListener('close',()=>{
      removeEventListener('cs-login',sessionChanged);if(active===dlg)active=null;dlg.remove();
      if(opener?.isConnected)opener.focus({preventScroll:true});
    },{once:true});
    let info, draft, revision, original,scope='team',side='T',map,writing=false,enlarged=false;
    dlg.addEventListener('cancel',e=>{if(writing)e.preventDefault();});
    async function request(body){
      const headers={Authorization:'Bearer '+groupToken,'X-Manager-Token':token};
      if(body)headers['Content-Type']='application/json';
      const r=await fetch('/cs-league/match/'+gid+'/style',{method:body?'POST':'GET',headers,cache:'no-store',body:body?JSON.stringify(body):undefined});
      const data=await r.json();
      if(!r.ok)throw Error(data.error||'读取或保存失败，请重试。');return data;
    }
    function local(){return draft.maps[map]||{};}
    function setLocal(key,value){
      const row=local();
      if(value)row[key]=value;else delete row[key];
      if(Object.keys(row).length)draft.maps[map]=row;else delete draft.maps[map];
    }
    function effective(s){return scope==='map'?(local()[s]||draft[s]):draft[s];}
    function changed(){
      const dirty=JSON.stringify(draft)!==original;
      save.disabled=!dirty;status.textContent=dirty?'有未保存的修改':'新建对局生效 · 群赛锁定阵容时生效';
    }
    function choiceButton(cls,label,chosen,fn,key){
      const b=button(cls,label,fn);b.setAttribute('aria-pressed',String(chosen));
      b.dataset.focus=key;return b;
    }
    function render(restore){
      const scroll=content.scrollTop;
      const bar=node('div','ts-bar'),modes=node('div','ts-modes');
      for(const [id,label] of [['team','全队默认'],['map','逐图设置']]){
        modes.append(choiceButton('ts-mode',label,scope===id,()=>{scope=id;enlarged=false;render('mode-'+id);},'mode-'+id));
      }
      bar.append(modes);
      if(scope==='map'){
        const picker=select('地图',Object.keys(info.catalog).map(n=>[n,n]),map,v=>{map=v;render('map');});
        picker.classList.add('ts-map');picker.querySelector('select').dataset.focus='map';bar.append(picker);
      }
      const columns=node('div','ts-columns'),preview=node('figure','ts-preview');
      const selected=effective(side), [label]=info.styles[side][selected];
      const cap=node('figcaption');cap.append(node('span','ts-plate',scope==='map'?map+' · 打法示意':'打法示意'),node('strong','',label));
      const zoom=button('ts-zoom',enlarged?'收起':'放大',()=>{enlarged=!enlarged;render('zoom');});
      zoom.setAttribute('aria-label',enlarged?'收起打法示意图':'放大打法示意图');zoom.setAttribute('aria-expanded',String(enlarged));
      zoom.dataset.focus='zoom';cap.append(zoom);
      const canvas=node('canvas','ts-diagram');canvas.width=780;canvas.height=477;
      canvas.setAttribute('role','img');canvas.setAttribute('aria-label',label+'的站位与行动方向示意');
      preview.append(cap,canvas);
      const editor=node('div','ts-editor'),sides=node('div','ts-sides');
      for(const [id,name] of [['T','进攻'],['CT','防守']]){
        const b=choiceButton('ts-side','',side===id,()=>{side=id;render('side-'+id);},'side-'+id);
        b.dataset.side=id;
        b.append(node('b','',id),node('span','',name),node('small','',info.styles[id][effective(id)][0]));sides.append(b);
      }
      editor.append(sides);
      if(scope==='map'){
        const inherit=node('label','ts-inherit'),input=node('input');input.type='checkbox';input.checked=!local()[side];
        input.dataset.focus='inherit';input.onchange=()=>{
          setLocal(side,input.checked?'':draft[side]);changed();render('inherit');
        };
        inherit.append(input,node('span','','沿用全队默认（'+info.styles[side][draft[side]][0]+'）'));editor.append(inherit);
      }
      const cards=node('fieldset','ts-cards');
      cards.append(node('legend','ts-sr',side+' 方风格'));
      for(const [id,[name,desc]] of Object.entries(info.styles[side])){
        const tile=node('label','ts-card'), radio=node('input');radio.type='radio';radio.name='ts-style';
        radio.value=id;radio.checked=id===selected;radio.setAttribute('aria-label',name);
        radio.dataset.focus='style-'+id;
        const apply=()=>{
          if(scope==='map')setLocal(side,id);else draft[side]=id;
          changed();render('style-'+id);
        };
        radio.onchange=apply;
        // Choosing the already-active inherited card explicitly pins it to this map.
        radio.onclick=()=>{if(scope==='map'&&!local()[side]&&id===selected)apply();};
        tile.append(radio,node('strong','',name),node('small','',desc));cards.append(tile);
      }
      editor.append(cards);
      if(scope==='map'){
        const picks=info.catalog[map][side].map(([id,no,name])=>[id,'#'+no+' '+name]);
        editor.append(select(side+' 方招牌',[['','无招牌'],...picks],local()[side+'_pick']||'',v=>{setLocal(side+'_pick',v);changed();}));
      }
      if(enlarged){
        columns.classList.add('ts-enlarged');
        const explanations={
          split:'两组队员从不同入口向同一包点收拢。',fast:'队员在同一路线集结，争取尽早进点。',
          control:'队员分散占位，掌握区域后再决定落点。',fake:'虚线是佯攻方向，实线是主攻方向。',
          lurk:'虚线是自由人的侧翼路线，主队从另一侧推进。',
          hold:'区域圈标出两侧希望守住的位置。',info:'前探队员查点时，其余队员保留防守位置。',
          utility:'虚线和圆圈表示准备留给关键区域的道具。',retake:'高亮的是对方已下包的点，两路队员向它回防。',
          push:'队员从防区向外前压，主动争夺空间。'
        };
        const legend=explanations[selected]||'队伍在两侧保留人数，后续根据局面调整。';
        preview.append(node('p','ts-key','圆点为己方队员。'+legend));
        columns.append(preview);
      }else columns.append(preview,editor);
      dlg.dataset.side=side;
      content.replaceChildren(bar,columns);diagram(canvas,side,selected);
      content.scrollTop=scroll;
      if(restore)content.querySelector('[data-focus="'+restore+'"]')?.focus({preventScroll:true});
    }
    async function persist(){
      if(!valid()||!draft||writing||save.disabled)return;
      writing=true;save.disabled=close.disabled=true;content.inert=true;status.textContent='正在保存…';
      try{
        const result=await request({revision,profile:draft});
        if(!valid())return;
        draft=result.profile;revision=result.revision;original=JSON.stringify(draft);status.textContent='已保存，将在新比赛中生效。';
      }catch(e){if(valid()){status.textContent=e.message;save.disabled=false;}}
      finally{writing=false;if(valid()){close.disabled=false;content.inert=false;}}
    }
    async function load(){
      try{
        info=await request();if(!valid())return;
        draft=info.profile;revision=info.revision;original=JSON.stringify(draft);map=Object.keys(info.catalog).find(n=>n==='Mirage')||Object.keys(info.catalog)[0];
        changed();render();
      }catch(e){if(valid()){status.textContent=e.message;content.replaceChildren(button('ts-retry','重新读取',load));}}
    }
    await load();
  }
  return {open};
})();
