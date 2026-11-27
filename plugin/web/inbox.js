'use strict';
(() => {
 const trigger=document.getElementById('inboxButton'),badge=document.getElementById('inboxBadge');
 if(!trigger||!window.CSLogin?.gid)return;
 const gid=CSLogin.gid,base='/cs-league/g/'+gid,endpoint='/cs-league/messages/'+gid;
 const dialog=document.createElement('dialog');dialog.id='managerInbox';dialog.setAttribute('aria-labelledby','inboxTitle');
 dialog.innerHTML='<header><h2 id="inboxTitle">消息中心</h2><button type="button" data-close aria-label="关闭消息中心">关闭</button></header><div class="inbox-tools"><span data-count></span><button type="button" data-read>全部已读</button></div><p data-status role="status"></p><ul></ul><button type="button" data-more hidden>更早的消息</button>';
 document.body.append(dialog);
 const list=dialog.querySelector('ul'),status=dialog.querySelector('[data-status]'),more=dialog.querySelector('[data-more]'),markAll=dialog.querySelector('[data-read]');
 const find=selector=>dialog.querySelector(selector);
 const timeFmt=new Intl.DateTimeFormat('zh-CN',{timeZone:'Asia/Shanghai',month:'numeric',day:'numeric',hour:'2-digit',minute:'2-digit',hour12:false});
 let owner=null,cursor=null,latest=0,serial=0,bulk=false;
 function groupToken(){
  try{return localStorage.getItem('league:'+gid)||sessionStorage.getItem('league:'+gid)||localStorage.getItem('cs-draw-group:'+gid)||location.hash.slice(1);}
  catch{return location.hash.slice(1);}
 }
 function count(n){
  badge.hidden=!n;badge.textContent=n>99?'99+':n||'';
  trigger.setAttribute('aria-label',n?'消息中心，'+n+' 条未读':'消息中心');
  find('[data-count]').textContent=n?n+' 条未读':'暂无未读';
  markAll.disabled=!n||!latest;
 }
 function destination(m){
  const id=m.target_id;
  if(m.target==='match')return base+'?match='+id;
  if(m.target==='listing')return base+'/draw?tab=market&listing='+id;
  if(m.target==='swap')return base+'/draw?tab=market&swap='+id;
  return base+'?tab=profile&section='+encodeURIComponent(m.target);
 }
 async function api(token,query='',body){
  const headers={Authorization:'Bearer '+groupToken(),'X-Manager-Token':token};
  if(body)headers['Content-Type']='application/json';
  const r=await fetch(endpoint+query,{method:body?'POST':'GET',headers,body:body?JSON.stringify(body):undefined,cache:'no-store'});
  if(!r.ok)throw Error(r.status===401?'请重新登录经理账号。':'消息暂时无法读取，请重试。');
  return r.json();
 }
 function current(token){return token&&token===owner&&token===CSLogin.token();}
 function item(m){
  const li=document.createElement('li'),link=document.createElement('a'),title=document.createElement('strong'),body=document.createElement('span'),time=document.createElement('time');
  li.className=m.is_read?'':'unread';title.textContent=m.title;body.textContent=m.body;
  time.dateTime=new Date(m.created*1000).toISOString();time.textContent=timeFmt.format(m.created*1000);
  link.href=destination(m)+'#'+encodeURIComponent(groupToken());link.append(title,time,body);li.append(link);
  link.addEventListener('click',async e=>{
   if(e.ctrlKey||e.metaKey||e.shiftKey||e.altKey)return;
   e.preventDefault();const token=owner;if(!current(token))return;
   try{
    if(!m.is_read){const d=await api(token,'',{action:'read',id:m.id});if(!current(token))return;count(d.unread);li.classList.remove('unread');m.is_read=1;}
    if (window.CSWorkspace?.follow(link.href)) dialog.close();
    else location.assign(link.href);
   }catch(err){if(current(token))status.textContent=err.message;}
  });
  return li;
 }
 async function refresh(mode='count'){
  const token=owner;if(!current(token)||bulk)return;
  const id=++serial,append=mode==='more',only=mode==='count';
  if(append)more.disabled=true;
  try{
   const d=await api(token,only?'?summary=1':append?'?before='+cursor:'');
   if(!current(token)||id!==serial)return;
   if(!only){
    if(!append){list.replaceChildren();latest=d.items[0]?.id||0;}
    list.append(...d.items.map(item));cursor=d.next;more.hidden=!cursor;
    status.textContent=list.children.length?'':'还没有消息。';
   }
   count(d.unread);
  }catch(err){if(current(token)&&id===serial&&dialog.open)status.textContent=err.message;}
  finally{if(id===serial)more.disabled=false;}
 }
 function reset(){
  const token=CSLogin.token();
  if(owner!==token){
   owner=token;++serial;bulk=false;cursor=null;latest=0;list.replaceChildren();status.textContent='';more.hidden=true;more.disabled=false;
   if(dialog.open)dialog.close();count(0);
  }
  trigger.hidden=!token;
  if(token)refresh(dialog.open?'list':'count');
 }
 trigger.addEventListener('click',()=>{if(!owner)return;dialog.showModal();list.replaceChildren();latest=0;more.hidden=true;markAll.disabled=true;status.textContent='正在读取消息…';refresh('list');});
 find('[data-close]').onclick=()=>dialog.close();
 dialog.addEventListener('close',()=>{++serial;refresh();});
 more.onclick=()=>{if(cursor)refresh('more');};
 markAll.onclick=async()=>{
  const token=owner;if(!current(token)||!latest||bulk)return;
  ++serial;bulk=true;markAll.disabled=true;
  try{const d=await api(token,'',{action:'read_all',id:latest});if(current(token)){for(const row of list.children)row.classList.remove('unread');count(d.unread);}}
  catch(err){if(current(token))status.textContent=err.message;}
  finally{if(current(token)){bulk=false;refresh(dialog.open?'list':'count');}}
 };
 const poll=()=>{if(!document.hidden&&!more.disabled)refresh(dialog.open&&list.children.length<=25?'list':'count');};
 addEventListener('cs-login',reset);addEventListener('pageshow',reset);document.addEventListener('visibilitychange',poll);
 reset();setInterval(poll,20000);
})();
