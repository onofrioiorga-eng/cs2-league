'use strict';
// ---- one login for the whole site (2026-11-19): a header chip (访客 / 经理 + 退出) and one pairing dialog, shared by the
//      league board and the 招募中心.  Guests browse freely (观战, 图鉴, 赛事, 市场); anything that acts as a manager calls
//      CSLogin.require(reason), which opens the dialog.  Session token: localStorage cs-manager:<gid> (as before); every
//      change is broadcast as a 'cs-login' window event, also when another tab logs in or out.
(() => {
  const gid = (location.pathname.match(/\/g\/(\d+)/) || [])[1] || '';
  const ls = {
    get(k) { try { return localStorage.getItem(k) || ''; } catch { return ''; } },
    set(k, v) { try { if (v) localStorage.setItem(k, v); else localStorage.removeItem(k); } catch {} },
  };
  const KEY = 'cs-manager:' + gid;
  if (gid && location.hash.length > 1 && !ls.get('league:' + gid)) ls.set('league:' + gid, location.hash.slice(1));
  const group = () => (gid && (ls.get('league:' + gid) || ls.get('cs-draw-group:' + gid) || (() => { try { return sessionStorage.getItem('league:' + gid) || ''; } catch { return ''; } })())) || '';
  // older keys (draw page / per-tab session) fold into the shared one
  let token = gid ? ls.get(KEY) || ls.get('cs-draw-manager:' + gid) || (() => { try { return sessionStorage.getItem(KEY) || ''; } catch { return ''; } })() : '';
  function clearLegacyToken() {
    ls.set('cs-draw-manager:' + gid, '');
    try { sessionStorage.removeItem(KEY); } catch {}
  }
  if (gid && token) {
    ls.set(KEY, token);
    if (ls.get(KEY) === token) clearLegacyToken();
  }
  let me = null, checking = null, pairing = null, timer = null;

  // styles: web/login.css (the pages set a CSP without inline styles)
  const el = (tag, cls, text) => { const n = document.createElement(tag); if (cls) n.className = cls; if (text !== undefined) n.textContent = text; return n; };
  const btn = (text, cls, fn) => { const b = el('button', cls, text); b.type = 'button'; b.addEventListener('click', fn); return b; };
  function toast(t) { let n = document.querySelector('.csl-toast'); if (!n) { n = el('div', 'csl-toast'); document.body.append(n); } n.textContent = t; n.classList.add('show'); clearTimeout(toast.t); toast.t = setTimeout(() => n.classList.remove('show'), 2800); }
  // 小号反作弊 (2026-11-20): a random id per browser, stored hashed on the server with the manager it logged in as
  const device = (() => { let d = ls.get('cs-device'); if (!/^[0-9a-f]{32}$/.test(d)) { d = Array.from(crypto.getRandomValues(new Uint8Array(16)), b => b.toString(16).padStart(2, '0')).join(''); ls.set('cs-device', d); } return d; })();
  async function call(path, body) {
    const h = { Authorization: 'Bearer ' + group(), 'X-Device': device }; if (token) h['X-Manager-Token'] = token;
    if (body) h['Content-Type'] = 'application/json';
    const r = await fetch(path, { method: body ? 'POST' : 'GET', headers: h, body: body ? JSON.stringify(body) : undefined, cache: 'no-store' });
    let d = {}; try { d = await r.json(); } catch {}
    if (!r.ok) { const e = new Error(d.error || (r.status === 429 ? '请求过于频繁，请稍后再试。' : '网络错误，请稍后重试。')); e.status = r.status; throw e; }
    return d;
  }
  function emit() { renderChip(); window.dispatchEvent(new CustomEvent('cs-login', { detail: { token, uid: me?.uid || null } })); }
  function setToken(t) { token = t || ''; me = null; ls.set(KEY, token); if (!token) clearLegacyToken(); }
  async function check() {
    if (!token || !gid || !group()) { me = null; renderChip(); return null; }
    if (checking) return checking;
    checking = (async () => {
      try { me = await call('/cs-league/me/' + gid); }
      catch (e) { if (e.status === 401) { setToken(''); emit(); } }
      finally { checking = null; renderChip(); }
      return me;
    })();
    return checking;
  }

  // A visible visit or user input counts. Idle tabs and automatic fetches do not.
  let lastReport = 0, reportToken = '';
  function reportActivity() {
    if (!me || !token || document.visibilityState !== 'visible') return;
    const now = Date.now();
    if (reportToken === token && now - lastReport < 60000) return;
    reportToken = token; lastReport = now;
    call('/cs-league/activity/' + gid, {}).catch(() => {
      if (lastReport === now) lastReport = 0;
    });
  }
  for (const event of ['pointerdown','keydown','wheel']) {
    document.addEventListener(event, e => { if (e.isTrusted) reportActivity(); }, {passive:true,capture:true});
  }
  document.addEventListener('visibilitychange', reportActivity);
  addEventListener('cs-login', reportActivity);

  // ---- header chip: every page puts <span id="csLogin"></span> where it wants it
  function renderChip() {
    const box = document.getElementById('csLogin'); if (!box) return;
    box.className = 'csl-chip'; box.replaceChildren();
    if (!gid || !group()) return;
    if (token && me) {
      const who = el('span', 'csl-me'); const av = el('img'); av.alt = ''; av.referrerPolicy = 'no-referrer'; av.src = 'https://q1.qlogo.cn/g?b=qq&nk=' + encodeURIComponent(me.uid) + '&s=100';
      who.title = `经理 ${me.name} · QQ ${me.uid}` + (me.team ? ` · ${me.team}` : ''); who.append(av, el('span', '', me.name));
      box.append(who, btn('退出', 'csl-out', () => api.logout()));
    } else if (token) box.append(el('span', 'csl-tag', '登录中…'));
    else box.append(el('span', 'csl-tag', '访客模式'), btn('登录经理', 'csl-in', () => api.open()));
  }

  // ---- the pairing dialog
  let dlg = null, why, step, code, hint, go;
  function build() {
    dlg = el('dialog', 'csl-dlg'); dlg.setAttribute('aria-label', '登录经理账号');
    const body = el('div', 'csl-body');
    why = el('div', 'csl-why'); step = el('div');
    body.append(el('div', 'csl-kick', 'MANAGER LOGIN · 经理登录'), el('h2', '', '登录经理账号'), why,
      el('p', '', '不登录也能随便看：观战、回放、图鉴、赛事和转会市场都对访客开放。抽卡、调阵容、交易、发起对战和提建议需要登录。'), step);
    code = btn('', 'csl-code', async () => { try { await navigator.clipboard.writeText(code.textContent); toast('已复制，去本群粘贴发送'); } catch { toast('请手动复制这条消息'); } });
    hint = el('p', 'csl-hint');
    go = btn('获取配对码', 'csl-go', startPair);
    const row = el('div', 'csl-row'); row.append(btn('继续以访客浏览', 'csl-guest', () => dlg.close()), go);
    body.append(row); dlg.append(body); document.body.append(dlg);
    dlg.addEventListener('close', () => { clearInterval(timer); pairing = null; });
  }
  function showStep() {
    step.replaceChildren();
    if (pairing) { step.append(el('p', '', '在本 QQ 群发送下面这条消息（点击可复制），网页会自动完成登录：'), code, hint); code.textContent = '#网页登录 ' + pairing.code; go.textContent = '换一个配对码'; }
    else { step.append(hint); go.textContent = '获取配对码'; }
  }
  async function startPair() {
    go.disabled = true; hint.textContent = '';
    try { pairing = await call('/cs-league/match/' + gid + '/pair', {}); hint.textContent = '等待确认…（配对码 5 分钟内有效，登录后会一直保留）'; showStep(); clearInterval(timer); timer = setInterval(poll, 2500); }
    catch (e) { hint.textContent = e.message; showStep(); }
    finally { go.disabled = false; }
  }
  async function poll() {
    if (!pairing) return;
    if (Date.now() / 1000 > pairing.expires) { clearInterval(timer); pairing = null; hint.textContent = '配对码已过期，请重新获取。'; showStep(); return; }
    try {
      const r = await call('/cs-league/match/' + gid + '/poll', { code: pairing.code, secret: pairing.secret });
      if (r.token) { clearInterval(timer); pairing = null; setToken(r.token); await check(); dlg.close(); toast('登录成功' + (me ? '：' + me.name : '')); emit(); }
    } catch (e) { clearInterval(timer); pairing = null; hint.textContent = e.message; showStep(); }
  }

  // ---- phone helper (2026-11-20): on narrow screens a long 人物介绍 story folds to five lines with 展开全文 / 收起.
  //      Watches the page, so it works for the board dialogs and the 招募中心 sheets alike (both load this file).
  const narrow = window.matchMedia ? window.matchMedia('(max-width: 760px)') : { matches: false };
  function foldStories(root) {
    if (!narrow.matches || !root.querySelectorAll) return;
    const list = root.matches && root.matches('.bio-story') ? [root] : root.querySelectorAll('.bio-story');
    for (const story of list) {
      if (story.dataset.fold || story.textContent.length < 120) continue;
      story.dataset.fold = '1'; story.classList.add('folded');
      const more = btn('展开全文', 'bio-more', () => { const open = story.classList.toggle('folded'); more.textContent = open ? '展开全文' : '收起'; });
      story.after(more);
    }
  }
  if (window.MutationObserver) new MutationObserver(ms => { for (const m of ms) for (const n of m.addedNodes) if (n.nodeType === 1) foldStories(n); })
    .observe(document.documentElement, { childList: true, subtree: true });

  const api = {
    gid,
    token: () => token,
    me: () => me,
    ready: () => check(),
    open(reason) {
      if (!gid || !group()) { toast('请先用群里机器人发的 #联赛网页 链接打开'); return; }
      if (!dlg) build();
      why.hidden = !reason; why.textContent = reason || '';
      pairing = null; hint.textContent = ''; showStep();
      if (!dlg.open) dlg.showModal();
    },
    require(reason) { if (token) return true; api.open(reason); return false; },
    async logout() {
      const previous = token;
      try { await call('/cs-league/match/' + gid + '/logout', {}); }
      catch { toast('退出未确认，请重试。'); return; }
      if (token === previous) { setToken(''); emit(); toast('已退出，当前为访客模式'); }
    },
    expired(msg) { if (!token) return; setToken(''); emit(); toast(msg || '经理登录已过期，请重新登录'); },
  };
  window.CSLogin = api;
  addEventListener('storage', e => { if (e.key !== KEY) return; const v = e.newValue || ''; if (v === token) return; token = v; me = null; check().then(emit); });
  const start = () => { renderChip(); check().then(() => { if (token) emit(); }); };
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', start); else start();
})();
