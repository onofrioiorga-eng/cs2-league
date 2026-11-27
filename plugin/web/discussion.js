'use strict';
(() => {
 const form=$('discussionForm'), list=$('discussionPosts'), status=$('discussionStatus'),
       login=$('discussionLogin'), more=$('discussionMore');
 let cursor=null, request=0;

 async function call({body,before}={}){
  const headers={Authorization:'Bearer '+token,'X-Manager-Token':mgrToken()};
  if(body)headers['Content-Type']='application/json';
  const response=await fetch('/cs-league/discussion/'+gid+(before?'?before='+encodeURIComponent(before):''),{
   headers,method:body?'POST':'GET',body:body?JSON.stringify(body):undefined
  });
  if(response.status===401)CSLogin.expired();
  if(!response.ok)throw Error((await response.text())||'讨论区暂不可用。');
  return response.json();
 }

 function card(post,canResolve){
  const node=el('article','panel discussion-post'), actions=el('div','discussion-votes');
  const date=new Date(post.created*1000).toLocaleString('zh-CN',{timeZone:'Asia/Shanghai',hour12:false});
  node.append(el('h3','panel-title',post.title),el('small','panel-sub',post.author+' · '+date));
  if(post.body)node.append(el('p','discussion-body',post.body));
  node.append(actions);
  function render(){
   actions.replaceChildren();
   function feedback(label,pressed,body,loginPrompt,ariaLabel){
    const control=button(label,async()=>{
     const session=mgrToken();
     if(!session){CSLogin.open(loginPrompt);return;}
     for(const b of actions.querySelectorAll('button'))b.disabled=true;
     try{
      const update=await call({body:{...body,post:post.id}});
      if(session===mgrToken()){Object.assign(post,update);render();}
     }catch(err){toast(err.message);}
     finally{for(const b of actions.querySelectorAll('button'))b.disabled=false;}
    },'outline small'+(pressed?' selected':''));
    control.setAttribute('aria-pressed',String(pressed));
    if(ariaLabel)control.setAttribute('aria-label',ariaLabel);
    actions.append(control);
   }
   for(const [vote,label,count] of [[1,'点赞',post.likes],[-1,'点踩',post.dislikes]]){
    const pressed=post.mine===vote;
    feedback(label+' '+count,pressed,{action:'vote',vote:pressed?0:vote},'登录后可以对提议投票。');
   }
   const monkeyCount=post.monkey_count ?? 0, monkeyMine=post.monkey_mine===true;
   feedback('🐵 '+monkeyCount,monkeyMine,{action:'react',enabled:!monkeyMine},'登录后可以添加表情回应。','猴子表情 '+monkeyCount);
   const label=post.resolved_at?'已采纳并解决':post.state==='ignored'?'已忽略':post.state==='pinned'?'已置顶':'';
   if(label){
    const mark=el('span',post.state==='pinned'?'chip gold':'chip',label);
    if(post.resolved_at)mark.title=new Date(post.resolved_at*1000).toLocaleString('zh-CN',{timeZone:'Asia/Shanghai'});
    actions.append(mark);
   }
   if(!canResolve||post.resolved_at)return;
   function admin(action,text,notice){
    actions.append(button(text,async()=>{
     const session=mgrToken();
     for(const b of actions.querySelectorAll('button'))b.disabled=true;
     try{
      await call({body:{action,post:post.id}});
      if(session!==mgrToken())return;
      toast(notice);
      await load();
     }catch(err){toast(err.message);}
     finally{for(const b of actions.querySelectorAll('button'))b.disabled=false;}
    },'outline small'));
   }
   if(post.state==='ignored'){
    admin('restore','恢复为待处理','已恢复为待处理');
   }else{
    admin('resolve','标记为已采纳并解决','已标记为采纳并解决');
    if(post.state==='pinned')admin('unpin','取消置顶','已取消置顶');
    else admin('pin','置顶','已置顶');
    admin('ignore','忽略','已忽略');
   }
  }
  render();return node;
 }

 function show(page,append=false){
  if(!append)list.replaceChildren();
  const shown=new Set([...list.children].map(node=>node.dataset.post));
  for(const post of page.posts){
   if(shown.has(String(post.id)))continue;
   const node=card(post,page.can_resolve===true);node.dataset.post=post.id;list.append(node);
  }
  cursor=page.before;more.hidden=!cursor;
  status.textContent=list.children.length?'':'本群还没有提议。';
 }

 async function load(before=null){
  const current=++request,ready=!!(gid&&token);
  form.hidden=!ready||!mgrToken();login.hidden=!ready||!!mgrToken();
  if(!ready){status.textContent='请通过 QQ 群里的联赛链接进入。';return;}
  status.textContent='加载中…';more.disabled=true;
  try{const page=await call({before});if(current===request)show(page,!!before);}
  catch(err){if(current===request)status.textContent=err.message;}
  finally{if(current===request)more.disabled=false;}
 }

 form.addEventListener('submit',async event=>{
  event.preventDefault();const {title,body}=form.elements;
  const session=mgrToken(),submit=form.querySelector('button[type=submit]');submit.disabled=true;
  try{const page=await call({body:{action:'post',title:title.value,body:body.value}});if(session!==mgrToken())return;++request;show(page);form.reset();toast('提议已发布');}
  catch(err){toast(err.message);}finally{submit.disabled=false;more.disabled=false;}
 });
 login.onclick=()=>CSLogin.open('登录后可以发布提议和投票。');
 more.onclick=()=>load(cursor);
 $('discussionRefresh').onclick=()=>load();
 document.querySelector('[data-tab="discussion"]').addEventListener('click',()=>load());
 addEventListener('cs-login',()=>{++request;list.replaceChildren();cursor=null;more.hidden=true;if(!$('discussionView').hidden)load();});
 $('refresh').addEventListener('click',()=>{if(!$('discussionView').hidden)load();});
})();
