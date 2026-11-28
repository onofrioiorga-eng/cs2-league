'use strict';
const $ = id => document.getElementById(id);
const gid = (location.pathname.match(/\/g\/(\d+)/) || [])[1] || '';
const store = {
  get(k) { try { return localStorage.getItem(k) || ''; } catch { return ''; } },
  set(k, v) { try { localStorage.setItem(k, v); } catch {} },
  del(k) { try { localStorage.removeItem(k); } catch {} },
};
// one login for the whole site (shared with the league board / match page): league:<gid> = group link, cs-manager:<gid> = manager session
if (location.hash.length > 1 && gid) store.set('league:' + gid, location.hash.slice(1));
const groupToken = gid ? store.get('league:' + gid) || store.get('cs-draw-group:' + gid) || sessionStorage.getItem('league:' + gid) || '' : '';
if (gid && groupToken) store.set('league:' + gid, groupToken);
let manager = window.CSLogin ? CSLogin.token() : gid ? store.get('cs-manager:' + gid) : '';   // shared login: web/login.js
if (gid && manager) store.set('cs-manager:' + gid, manager);
let state = null, busy = false, pairing = null, pollTimer = null;
let viewRevision = 0;
const revealKey = uid => 'cs-draw-reveal:' + gid + ':' + uid;
function saveReveal(uid, value) {
  try {
    if (value === null) sessionStorage.removeItem(revealKey(uid));
    else sessionStorage.setItem(revealKey(uid), JSON.stringify(value));
  } catch {}
}
function pendingReveal(uid) {
  try { return JSON.parse(sessionStorage.getItem(revealKey(uid))); } catch { return null; }
}

const interruptedDraw = el('section', 'panel');
interruptedDraw.hidden = true; interruptedDraw.id='drawInterrupted';
const viewDrawLog = el('button', 'primary', '查看抽卡记录');
viewDrawLog.type = 'button';
viewDrawLog.addEventListener('click', () => window.CSWorkspace.open('log'));
interruptedDraw.append(el('p', '', '上次抽卡时刷新了页面，可以查看已到账的抽卡记录。'), viewDrawLog);
$('drawView').before(interruptedDraw);

const fmt = n => Number(n).toLocaleString('zh-CN', { maximumFractionDigits: 2 });
const cash = n => (n < 0 ? '-' : '') + (Math.abs(n) >= 10000 ? fmt(Math.abs(n) / 10000) + '万' : fmt(Math.abs(n)));
function el(tag, cls, text) { const n = document.createElement(tag); if (cls) n.className = cls; if (text !== undefined) n.textContent = String(text); return n; }
function toast(text) {
  const node = $('drawToast');
  // A native modal is above the page. Keep its notification outside the scrolling card.
  const host = document.activeElement?.closest('dialog[open]') || $('drawSurface').querySelector('dialog[open]') || $('drawSurface');
  if (node.parentElement !== host) host.append(node);
  node.textContent = text;
  node.classList.add('show');
  clearTimeout(toast.t);
  toast.t = setTimeout(() => node.classList.remove('show'), 3200);
}
document.addEventListener('close', event => {
  const node = $('drawToast');
  if (node.parentElement === event.target && !event.target.open) node.classList.remove('show');
}, true);
function notice(t) { $('drawNotice').hidden = !t; $('drawNotice').textContent = t || ''; }
function nonce(bytes = 12) { const a = new Uint8Array(bytes); crypto.getRandomValues(a); return Array.from(a, b => b.toString(16).padStart(2, '0')).join(''); }

async function call(path, body) {
  const headers = { Authorization: 'Bearer ' + groupToken };
  if (manager) headers['X-Manager-Token'] = manager;
  const opt = { method: body ? 'POST' : 'GET', headers, cache: 'no-store' };
  if (body) { headers['Content-Type'] = 'application/json'; opt.body = JSON.stringify(body); }
  const r = await fetch(path, opt);
  let data = {}; try { data = await r.json(); } catch {}
  if (r.status === 401) { const e = new Error(data.error || '登录已失效'); e.login = true; throw e; }
  if (!r.ok) {
    let message = data.error;
    if (!message && r.status >= 500) message = `服务器暂时无法处理请求（${r.status}），请稍后刷新查看。`;
    if (!message && r.status === 429) message = '请求过于频繁，请稍后再试。';
    const e = new Error(message || `请求失败（${r.status}），请刷新后再试。`);
    e.status = r.status;
    throw e;
  }
  return data;
}

function showLogin(msg) {
  if (manager && window.CSLogin) CSLogin.expired(msg && !msg.includes('群访问链接') ? msg : undefined);   // 401: the session is gone (no auto-retry of a draw)
  manager = '';
  interruptedDraw.hidden = true;
  $('drawView').hidden = true; $('loginView').hidden = false;
  if (msg) notice(msg);
}

function nextPrice() {
  if (!state) return null;
  if (state.vouchers > 0) return 0;
  return state.upcoming.length ? state.upcoming[0] : null;
}
function plan(n) {
  // cost of the next n draws: vouchers first, then the day's price ladder
  let v = state.vouchers, cost = 0, count = 0, paid = 0;
  for (let i = 0; i < n; i++) {
    if (v > 0) { v--; count++; continue; }
    const p = state.upcoming[count - (state.vouchers - v)];
    if (p === undefined || p === null) break;
    cost += p; count++; if (p > 0) paid++;
  }
  return { count, cost, paid };
}

let trainingTimer;
function scheduleTrainingRefresh(s) {
  clearTimeout(trainingTimer);
  if (!s.training_settles_at) return;
  const due = s.training_settles_at * 1000 - Date.now();
  trainingTimer = setTimeout(() => {
    if (state !== s || document.hidden || !manager) return;
    if (busy) scheduleTrainingRefresh(s);
    else load();
  }, Math.max(1500, due + 500));
}
function render() {
  const s = state;
  scheduleTrainingRefresh(s);
  $('sFunds').textContent = cash(s.available);
  $('sToday').textContent = `${s.free}/${s.free_cap} 张`;
  const at = new Date(s.next_free_at * 1000).toLocaleTimeString('zh-CN', { timeZone: 'Asia/Shanghai', hour: '2-digit', minute: '2-digit' });
  $('sRefill').textContent = s.free >= s.free_cap ? '已存满' : at;
  const np = nextPrice();
  $('sNext').textContent = s.guaranteed ? 'S 保底补偿券' : np === null ? '付费已满' : np === 0 ? (s.vouchers ? '用抽卡券' : '免费') : cash(np);
  $('sVoucher').textContent = s.vouchers + ' 张';
  $('mA').style.width = Math.min(100, s.since_a / s.a_pity * 100) + '%';
  $('mS').style.width = Math.min(100, s.since_s / s.s_pity * 100) + '%';
  $('tA').textContent = `还差 ${s.a_pity - s.since_a} 抽`;
  const remaining = s.s_remaining ?? Math.max(1, s.s_pity - s.since_s);
  $('tS').textContent = s.guaranteed ? `补偿保底 ${s.guaranteed} 次 · 常规保底还差 ${remaining} 抽` : `还差 ${remaining} 抽`;
  const freeLeft = s.upcoming.filter(p => p === 0).length + s.vouchers;
  const maxLeft = s.upcoming.length + s.vouchers;
  $('draw1').disabled = busy || np === null;
  $('drawFree').disabled = busy || freeLeft === 0;
  $('drawFree').textContent = freeLeft ? `抽完免费次数（${freeLeft}）` : '免费次数已用完';
  $('drawMax').disabled = busy || maxLeft === 0;
  const all = plan(maxLeft);
  $('drawMax').textContent = maxLeft ? `免费+付费全抽（${maxLeft}）` : '暂时没有可抽次数';
  const paidList = s.upcoming.filter(p => p > 0).map(cash).join(' / ');
  const refill = s.free >= s.free_cap ? `免费抽已存满 ${s.free_cap} 张，抽掉后才继续累计` : `下一批 ${s.free_per_slot || 1} 张免费抽 ${at} 发放`;
  $('costLine').textContent = maxLeft ? `${refill}。今日剩余付费价格：${paidList || '无'}；现在全部抽完共需 ${cash(all.cost)}。` : `${refill}；今日付费次数已用完（北京时间 0 点重置）。`;
  $('spareLine').textContent = s.spare ? `${s.spare} 份重复选手卡，可换 ${cash(s.spare_value)}` : '没有可分解的重复选手卡';
  $('decomposeBtn').disabled = busy || !s.spare_key;
  renderDecompose();
  renderTradeup();
  const rules = $('rules'); rules.replaceChildren();
  for (const t of ['L', 'S', 'A', 'B', 'C']) if (s.rates[t] !== undefined) rules.append(el('li', '', `${t === 'L' ? '传说' : t} 档 · 爆率 ${+(s.rates[t] * 100).toFixed(1)}% · 日薪 ${cash(s.salary[t])} · 分解 ${cash(s.decompose[t])}`));
  rules.append(el('li', '', `保底：${s.a_pity} 抽内必出 A 以上。本轮从第 ${s.s_soft_start + 1} 抽起，每抽 S 基础概率增加 ${s.s_soft_step * 100} 个百分点，第 ${s.s_pity} 抽必出 S。每触发一次 S 硬保底，下一轮加 ${s.s_pity_step} 抽，最多 ${s.s_pity_max} 抽。提前抽到 S 重置本轮进度，传奇不重置 S 进度。`));
  rules.append(el('li', '', `免费抽：北京时间每 2 小时（0、2、4…22 点）发 ${s.free_per_slot || 1} 张，没抽的累计，最多存 ${s.free_cap} 张，一天最多免费 ${s.free_per_day} 抽。没有免费抽时可付费，逐次加价，每天 ${s.paid_max} 次；抽卡券优先使用且不占次数。`));
  rules.append(el('li', '', `评级按主位置：指挥、狙击、突破、自由人、辅助各自评 S/A/B/C，卡面写作【S·狙击】。放到别的位置时，按那个位置的标准显示等级；日薪和分解按卡面等级算。`));
  rules.append(el('li', '', `所有 ${s.pool} 名选手都在卡池里，别人上阵的选手也能抽到。你已收集 ${s.collection} 位。`));
  if (s.coach) { const p = s.coach.penalties || {}; rules.append(el('li', '', `教练卡：抽到 S/A/B/C 档时有 ${+((s.coach.rate || 0) * 100).toFixed(1)}% 出教练（卡池 ${s.coach.pool || 0} 位）。上阵教练的档位决定五名首发每项属性的扣分：S ${penTxt(p.S)}、A ${penTxt(p.A)}、B ${penTxt(p.B)}、C ${penTxt(p.C)}，不上教练 ${penTxt(p.none)}。闲置教练可挂牌转会，不领日薪。`)); }
  if (s.tradeup) rules.append(el('li', '', '汰换合同：' + ((Object.values(s.tradeup)[0] || {}).need || 10) + ' 张同档卡换 1 张高一档随机卡（C→B、B→A）。选手和教练可混用，产出同档每张卡等概率。自动签约只用重复卡，手选可以用最后一份。上阵和挂牌的份数保留。'));
  renderLineup();
  renderVault();
  renderCoach();
  $('tbRecruit').textContent = freeLeft ? String(freeLeft) : '';
  $('tbVault').textContent = String(s.collection || '');
  $('tbVault').classList.toggle('dot', !!s.spare);
  $('tbLog').textContent = '';
  const h = $('history'); h.replaceChildren();
  if (!s.history.length) h.append(el('p', 'muted', '还没有网页抽卡记录。'));
  for (const r of s.history) {
    const row = el('div', 'hrow tier-' + r.tier);
    row.append(el('b', 'badge', label(r)), el('span', '', r.name),
      el('small', '', (r.voucher ? '抽卡券' : r.price ? cash(r.price) : '免费') + ' · ' + new Date(r.at * 1000).toLocaleString('zh-CN', { month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit' })));
    h.append(row);
  }
}

const ROLE_ZH = { IGL: '指挥', AWPer: '狙击手', Entry: '突破手', Lurker: '自由人', Support: '辅助' };
const POS_ZH = { IGL: '指挥', AWPer: '狙击', Entry: '突破', Lurker: '自由人', Support: '辅助' };
// 'S·狙击': card tier within his main position
function label(c) { return c.coach ? `${c.tier}·教练` : c.pos ? `${c.tier}·${POS_ZH[c.pos] || c.pos}` : c.tier; }   // 教练卡: no position
// grade at a lineup slot (own tier at the main position)
function slotNote(c, role) {
  if (!c || !c.grades) return '';
  const value = PlayerTraining.slot(c.training_plan, c.training, role) ?? c.fit?.[role];
  const stars = typeof value === 'number' ? ` ★${value.toFixed(2)}` : '';
  return c.pos === role ? stars : ` · 此位置${c.grades[role]}级${stars}`;
}
// ---- lineup editor: the whole five is built in a lineDraft (pick a slot, click cards) and saved with one request
let lineDraft = null, draftBase = '', pick = null;
const lineupKey = l => JSON.stringify(Object.keys(l).filter(r => l[r]).sort().map(r => [r, l[r]]));
// versioned URL from the server when the card is in the inventory (a replaced photo shows at once), else the plain one
const photoOf = pid => ((state && state.cards || []).find(c => c.pid === pid) || {}).photo || '/cs-league/photo/' + encodeURIComponent(pid);
const portraits = new Map();   // reuse <img> nodes across re-renders (no flicker / refetch on every click)
function portrait(pid, cls, scope = '') {
  const key = scope + ':' + cls + ':' + pid; if (portraits.has(key)) return portraits.get(key);
  const img = el('img', cls); portraits.set(key, img); img.alt = ''; img.loading = 'lazy'; img.referrerPolicy = 'no-referrer'; img.src = photoOf(pid);
  img.addEventListener('error', () => { img.src = '/cs-league/static/silhouette.svg'; }, { once: true });
  // 384x400 photos (vs 354x455): flag them so the CSS zooms them to the same head size in the square crops
  img.addEventListener('load', () => img.classList.toggle('wide', !img.src.endsWith('.svg') && img.naturalWidth > img.naturalHeight * 0.85));
  return img;
}
// how well a card suits a slot: mod role stars first, then main position, then card tier
const suit = (c, role) => ((role === 'IGL' ? c.auto_igl : null) ?? c.fit?.[role] ?? 0) + (c.pos === role ? 0.6 : 0) + (4 - 'LSABC'.indexOf(c.tier)) * 0.25;
function btn(text, cls, fn, off) { const b = el('button', cls, text); b.type = 'button'; b.disabled = !!off; b.addEventListener('click', fn); return b; }
function renderLineup() {
  const s = state, box = $('lineup'); box.replaceChildren();
  const saved = lineupKey(s.lineup);
  if (!lineDraft || draftBase !== saved) { lineDraft = { ...s.lineup }; draftBase = saved; }   // server changed: start from it
  const byId = Object.fromEntries(s.cards.map(c => [c.pid, c]));
  const lock = busy || s.in_match, dirty = lineupKey(lineDraft) !== saved;
  if (!s.roles.includes(pick)) pick = s.roles.find(r => !lineDraft[r]) || s.roles[0];
  const pay = p => (byId[p] ? s.salary[byId[p].tier] : 0);
  const now = Object.values(s.lineup), fresh = Object.values(lineDraft).filter(p => p && !now.includes(p));
  const filled = Object.values(lineDraft).filter(Boolean).length, total = Object.values(lineDraft).reduce((t, p) => t + pay(p), 0);
  $('lineupLine').textContent = `${dirty ? '编辑中' : '已上阵'} ${filled}/5 · 日薪合计 ${cash(total + (s.reserve?.salary || 0))}/天`
    + (dirty && fresh.length ? ` · 新签 ${fresh.length} 人，保存时先付今日日薪 ${cash(fresh.reduce((t, p) => t + pay(p), 0))}` : '')
    + (s.in_match ? ' · 比赛进行中，阵容暂时冻结' : '');
  $('tbLineup').textContent = filled + '/5'; $('tbLineup').classList.toggle('dot', dirty);
  const where = pid => Object.keys(lineDraft).find(r => lineDraft[r] === pid);

  // five slots
  const strip = el('div', 'ls-slots');
  for (const role of s.roles) {
    const pid = lineDraft[role], c = byId[pid];
    const slot = el('div', 'ls-slot' + (role === pick ? ' picking' : '') + (pid ? ' tier-' + (c ? c.tier : 'C') : ' empty') + (pid !== s.lineup[role] ? ' changed' : ''));
    const face = btn('', 'ls-face', () => { pick = role; renderLineup(); }, s.in_match);
    face.setAttribute('aria-label', `${role} ${ROLE_ZH[role] || ''}：${c ? c.name : '空位'}，点此为这个位置选人`);
    const head = el('span', 'ls-role', role); head.append(el('small', '', ROLE_ZH[role] || ''));
    face.append(head);
    if (pid) {
      face.append(portrait(pid, 'ls-photo'));
      const n = el('span', 'ls-name'); n.append(el('b', 'badge', c ? label(c) : '?'), el('strong', '', c ? c.name : pid)); face.append(n);
      face.append(el('small', 'ls-note', (slotNote(c, role).replace(/^ · /, '') || '主位置') + ' · ' + cash(pay(pid)) + '/天'));
      if (c?.training_plan) face.append(el('small', 'training-summary', PlayerTraining.summary(c.training_plan, c.training, role)));
    } else face.append(el('span', 'ls-plus', '+'), el('small', 'ls-note', role === pick ? '在下方选一名选手' : '空位'));
    slot.append(face);
    if (pid) { const x = btn('×', 'ls-x', () => { delete lineDraft[role]; pick = role; renderLineup(); }, lock); x.title = '下阵 ' + (c ? c.name : ''); slot.append(x); }
    strip.append(slot);
  }

  // card pool for the picked slot
  const pool = el('div', 'ls-pool');
  const ph = el('div', 'ls-pool-head');
  ph.append(el('span', 'kicker', 'SELECT · ' + pick), el('strong', '', `为 ${ROLE_ZH[pick] || pick} 选人`), el('small', 'muted', '按此位置适配度排序 · 点卡片放入，已在别的位置会互换'));
  const grid = el('div', 'ls-grid');
  const cards = s.cards.filter(x => x.free > 0 && x.pid !== s.reserve?.pid).sort((a, b) => suit(b, pick) - suit(a, pick));
  if (!cards.length) grid.append(el('p', 'muted', s.cards.length ? '没有可上阵的卡（挂牌份数已预留）。' : '还没有卡，先抽卡。'));
  for (const x of cards) {
    const at = where(x.pid), here = at === pick;
    const card = btn('', 'ls-card tier-' + x.tier + (here ? ' on' : at ? ' used' : ''), () => {
      if (here) return;
      const prev = lineDraft[pick];
      if (at) { if (prev) lineDraft[at] = prev; else delete lineDraft[at]; }   // swap with the slot he comes from
      lineDraft[pick] = x.pid;
      pick = s.roles.find(r => !lineDraft[r]) || pick;
      renderLineup();
    }, lock);
    card.append(portrait(x.pid, 'ls-thumb'));
    const t = el('span', 'ls-card-txt'); t.append(el('b', 'badge', label(x)), el('strong', '', x.name));
    if (at) t.append(el('em', 'ls-at', here ? '当前' : '在 ' + at));
    t.append(el('small', '', (slotNote(x, pick).replace(/^ · /, '') || '主位置') + ' · ' + cash(s.salary[x.tier]) + '/天'));
    card.append(t);
    grid.append(card);
  }
  pool.append(ph, grid);

  // actions
  const acts = el('div', 'ls-acts');
  acts.append(
    btn('自动补位', 'secondary small', () => {
      const used = new Set(Object.values(lineDraft)), empty = s.roles.filter(r => !lineDraft[r]);
      const opts = [];
      for (const r of empty) for (const c of cards) if (!used.has(c.pid)) opts.push([suit(c, r), r, c.pid]);
      opts.sort((a, b) => b[0] - a[0]);
      for (const [, r, p] of opts) if (!lineDraft[r] && !used.has(p)) { lineDraft[r] = p; used.add(p); }
      if (!empty.length) toast('五个位置都已有人');
      pick = s.roles.find(r => !lineDraft[r]) || pick; renderLineup();
    }, lock || !s.cards.length),
    btn('清空', 'secondary small', () => { lineDraft = {}; pick = s.roles[0]; renderLineup(); }, lock || !filled),
    btn('撤销修改', 'secondary small', () => { lineDraft = { ...s.lineup }; renderLineup(); }, lock || !dirty),
    btn(busy ? '保存中…' : '保存阵容', 'primary ls-save' + (dirty ? ' dirty' : ''), saveLineup, lock || !dirty));
  box.append(strip);
  box.append(reservePanel(s, lock || dirty));
  const selected = byId[lineDraft[pick]];
  if (selected?.training_plan) {
    const details = el('details', 'training-disclosure');
    details.append(el('summary', '', selected.name + ' · 查看训练进度'),
      PlayerTraining.panel(selected.training_plan, selected.training, pick, selected.name, {gid,uid:s.uid,pid:selected.pid,token:groupToken}));
    box.append(details);
  }
  box.append(pool, acts);
  renderLaunch();   // the 发起对战 panel follows the draft (unsaved changes lock it)
  // phones: the slot strip scrolls sideways; keep the slot being filled in view
  const on = strip.querySelector('.picking');
  if (on && strip.scrollWidth > strip.clientWidth) {
    const x = on.getBoundingClientRect().left - strip.getBoundingClientRect().left;
    if (x < 0 || x + on.offsetWidth > strip.clientWidth) strip.scrollLeft += x - 8;
  }
}
function reservePanel(s, lock) {
  const section = el('section','panel launch-panel'), head = el('div','row');
  const reserve = s.reserve, starters = new Set(Object.values(s.lineup));
  const player = el('select'), role = el('select');
  player.setAttribute('aria-label','选择替补选手');
  role.setAttribute('aria-label','替补出战位置');
  player.append(new Option('空替补席',''));
  for (const card of s.cards) {
    if (card.free > 0 && !starters.has(card.pid)) player.append(new Option(`${card.name} · ${cash(s.salary[card.tier]/2)}/天`,card.pid));
  }
  player.value = reserve?.pid || '';
  role.append(new Option('待命',''));
  for (const r of s.roles) {
    if (s.lineup[r]) role.append(new Option(`替换 ${ROLE_ZH[r] || r}`,r));
  }
  role.value = reserve?.role && s.lineup[reserve.role] ? reserve.role : '';
  const save = btn('保存替补','secondary small', async () => {
    const pid = player.value || null, selected = pid ? role.value || null : null;
    if (pid && pid !== reserve?.pid && !(await ask('签约替补按半薪结算，设置出战位置后可在开赛时替换首发。', {title:'签约替补',ok:'签约'}))) return;
    busy = true; render();
    try {
      const result = await call('/cs-league/gacha/' + gid + '/reserve',{pid,role:selected});
      state = result.state; toast(result.message);
    } catch (error) {
      if (error.login) showLogin(error.message); else toast(error.message);
    } finally {
      busy = false; if (state) render();
    }
  },true);
  const update = () => {
    role.disabled = lock || !player.value;
    save.disabled = lock || (player.value === (reserve?.pid || '') && role.value === (reserve?.role || ''));
  };
  player.disabled = lock;
  player.onchange = () => { if (player.value !== reserve?.pid) role.value=''; update(); };
  role.onchange = update;
  update();
  head.append(el('h2','inline','替补席'),el('small','muted',reserve?`今日出战 ${reserve.used}/${reserve.limit} · 日薪 ${cash(reserve.salary)}`:'1 个名额 · 半薪'));
  const controls = el('div','launch-row'); controls.append(player,role,save);
  section.append(head,controls,el('p','muted','开赛前可指定替换一个首发位置。出战每项属性 −0.1，不补日薪。每日 9 场上限后自动恢复首发。'));
  return section;
}
async function saveLineup() {
  if (busy || !lineDraft) return;
  const now = Object.values(state.lineup), byId = Object.fromEntries(state.cards.map(c => [c.pid, c]));
  const fresh = Object.values(lineDraft).filter(p => p && !now.includes(p));
  const cost = fresh.reduce((t, p) => t + (byId[p] ? state.salary[byId[p].tier] : 0), 0);
  const gone = now.filter(p => !Object.values(lineDraft).includes(p));
  const lines = [];
  if (fresh.length) lines.push(`新签 ${fresh.map(p => byId[p] ? byId[p].name : p).join('、')}，今天需先付日薪 ${cash(cost)}（可用 ${cash(state.available)}）。之后每天自动扣，资金不足会自动下阵。`);
  if (gone.length) lines.push(`下阵 ${gone.map(p => byId[p] ? byId[p].name : p).join('、')}，卡保留在库存，今天已付日薪不退。`);
  if (lines.length && !(await ask(lines.join(' '), { title: '保存阵容', kicker: 'STARTING FIVE', ok: '保存阵容' }))) return;
  const body = { lineup: Object.fromEntries(state.roles.map(r => [r, lineDraft[r] || null])) };
  busy = true; render();
  try { const r = await call('/cs-league/gacha/' + gid + '/lineup', body); state = r.state; lineDraft = null; toast(r.message); }
  catch (e) { if (e.login) showLogin(e.message); else toast(e.message); }
  finally { busy = false; if (state) render(); }
}

function showCards(cards) {
  const box = $('results'); box.replaceChildren(); $('resultTitle').hidden = !cards.length;
  cards.forEach((c, i) => {
    const card = el('article', 'card tier-' + c.tier);
    card.style.animationDelay = (i * 0.12) + 's';
    const img = el('img'); img.src = c.photo; img.alt = c.name; img.loading = 'lazy'; img.referrerPolicy = 'no-referrer';
    img.addEventListener('error', () => { img.src = '/cs-league/static/silhouette.svg'; }, { once: true });
    const top = el('div', 'card-top'); top.append(el('b', 'badge', label(c)), c.new ? el('span', 'new', 'NEW') : el('span', 'qty', '×' + c.qty));
    card.append(top, img, el('strong', '', c.name), el('small', '', c.team || '—'));
    if (c.coach) { card.classList.add('coach'); card.title = '查看教练'; card.addEventListener('click', () => openCoach(c.cid || c.pid)); }
    else { card.title = '查看人物介绍'; card.addEventListener('click', () => { if (state && state.cards.some(x => x.pid === c.pid)) openSell(c); }); }
    box.append(card);
  });
  const best = cards.reduce((b, c) => 'LSABC'.indexOf(c.tier) < 'LSABC'.indexOf(b) ? c.tier : b, 'C');
  if (best === 'A') toast('出了 A 级选手！');   // L / S: pullFx banner
}

async function load() {
  const revision = ++viewRevision, owner = manager;
  if (!gid || !groupToken) { $('loginView').hidden = true; notice('请在 QQ 群发送 #cs今日选手 或 #联赛网页，用机器人给出的完整链接打开本页。'); return; }
  if (!manager) { showLogin(); return; }
  try {
    const latest = await call('/cs-league/gacha/' + gid + '/state');
    pfxPool();   // the strip fillers: fetch the card pool now, not when the reel already waits for it
    if (revision !== viewRevision || manager !== owner) return;
    const pending = (currentPage==='recruit' || currentPage==='log') && pendingReveal(latest.uid);
    if (pending === true && currentPage!=='log') {
      $('drawView').hidden = true; interruptedDraw.hidden = false;
      return;
    }
    interruptedDraw.hidden = true;
    if (Array.isArray(pending) && pending.length) {
      busy = true;
      try { await revealCards(pending, {resume:true}); } finally { busy = false; }
      if (manager !== owner || revision !== viewRevision) return;
      showCards(pending);
    }
    if (pending) saveReveal(latest.uid, null);
    state = latest;
    notice(''); $('loginView').hidden = true; $('drawView').hidden = false; render(); loadTeam(); loadLobby(true);
  } catch (e) { if (revision !== viewRevision || manager !== owner) return; if (e.login) showLogin(e.message.includes('群访问链接') ? e.message : ''); else notice(e.message); }
}

// confirmations: a centred modal over the page, wherever the button that asked is
function ask(text, opt = {}) {
  const dlg = $('confirmBox');
  return new Promise(resolve => {
    $('confirmKicker').textContent = opt.kicker || 'CONFIRM';
    $('confirmTitle').textContent = opt.title || '确认操作';
    $('confirmText').textContent = text;
    $('confirmYes').textContent = opt.ok || '确认';
    dlg.classList.toggle('danger', !!opt.danger);
    dlg.classList.toggle('salvage', opt.kicker === 'SALVAGE');
    let settled = false;
    const done = v => {
      if (settled) return; settled = true;
      $('confirmYes').onclick = $('confirmNo').onclick = dlg.oncancel = dlg.onclick = null;
      if (dlg.open) { if (dlg.close) dlg.close(); else dlg.removeAttribute('open'); }
      resolve(v);
    };
    $('confirmYes').onclick = () => done(true);
    $('confirmNo').onclick = () => done(false);
    dlg.oncancel = e => { e.preventDefault(); done(false); };            // Esc
    dlg.onclick = e => { if (e.target === dlg) done(false); };          // click on the backdrop
    if (dlg.showModal) dlg.showModal(); else dlg.setAttribute('open', '');
    (opt.danger ? $('confirmNo') : $('confirmYes')).focus();
  });
}

async function revealCards(cards, options) {
  try { await pullFx(cards, options); }
  catch (e) { pfx.closeDraw?.(); console.warn('抽卡动画未能播放', e); }
}

async function draw(n) {
  if (busy || pfx.on || !state) return;
  const p = plan(n);
  if (!p.count) return;
  if (p.cost > 0 && !(await ask(`这 ${p.count} 抽里有 ${p.paid} 次付费，共 ${cash(p.cost)}（可用 ${cash(state.available)}）。`, { title: `付费抽卡 ×${p.count}`, kicker: 'SCOUTING PACK', ok: '确认抽卡 · ' + cash(p.cost) }))) return;
  if (busy || pfx.on) return;
  const owner = manager, uid = state.uid;
  ++viewRevision;
  busy = true; $('drawView').inert = true;
  showCards([]); render();
  saveReveal(uid, true);
  try {
    pfxPool();
    const r = await call('/cs-league/gacha/' + gid + '/draw', { count: p.count, nonce: nonce() });
    const cards = r.cards || [];
    saveReveal(uid, cards.length ? cards : null);
    if (owner !== manager) return;
    await revealCards(cards);
    if (owner !== manager) return;
    state = r.state;
    showCards(cards);
    saveReveal(uid, null);
    if (r.error) toast(r.error);
  } catch (e) {
    if (e.login || (e.status >= 400 && e.status < 500)) saveReveal(uid, null);
    if (owner === manager) { if (e.login) showLogin(e.message); else toast(e.message); }
  }
  finally { busy = false; $('drawView').inert = false; if (state && manager === owner) render(); }
}

let currentPage = '';
let marketModule, academyModule;
async function openTransferMarket() {
  try {
    marketModule = await import('./market.js');
    if (!$('drawSurface').hidden && currentPage === 'market') marketModule.openMarket();
  } catch {
    $('marketStatus').replaceChildren(document.createTextNode('市场未能加载。'), btn('重试', 'secondary small', openTransferMarket));
  }
}
export function showPage(page) {
  const changed = currentPage !== page;
  if (changed) ++viewRevision;
  currentPage = page;
  if (changed) notice('');
  for (const pane of $('drawSurface').querySelectorAll('[data-pane]')) pane.hidden = pane.dataset.pane !== page;
  $('drawView').querySelector('.stats').hidden = page !== 'recruit';
  $('drawSurface').classList.toggle('market-open', page === 'market');
  if (page === 'market') {
    pfx.closeDraw?.();
    $('loginView').hidden = true;
    openTransferMarket();
  } else {
    if (page === 'lineup' || page === 'vault' || page === 'club') {
      if (academyModule) academyModule.sync(page);
      else import('./academy.js').then(module => { academyModule=module; module.sync(currentPage); })
        .catch(() => notice('青训队页面读取失败，请刷新重试。'));
    } else academyModule?.sync(page);
    if (!manager || !state || changed && !busy) load();
  }
}
export function hidePage() {
  ++viewRevision;
  currentPage = '';
  $('marketView').hidden = true;
  pfx.closeDraw?.();
}
export function refreshPage() {
  if (currentPage === 'market') openTransferMarket();
  else if (currentPage && !busy) {
    load();
    academyModule?.sync(currentPage);
  }
}

// ---- 仓库: every owned card with its state (fielded / listed / spare)
let vaultTier = '';
function renderVault() {
  const s = state, box = $('vault'); box.replaceChildren();
  const roleOf = Object.fromEntries(Object.entries(s.lineup).map(([r, p]) => [p, r]));
  const seg = $('vaultFilter'); seg.replaceChildren();
  for (const t of ['', 'L', 'S', 'A', 'B', 'C']) {
    if (t === 'L' && !s.cards.some(c => c.tier === 'L')) continue;
    const n = s.cards.filter(c => !t || c.tier === t).length;
    const b = btn(`${t || '全部'} ${n}`, 'seg-btn' + (t ? ' tier-' + t : '') + (vaultTier === t ? ' on' : ''), () => { vaultTier = t; renderVault(); });
    b.setAttribute('aria-pressed', String(vaultTier === t)); seg.append(b);
  }
  const copies = s.cards.reduce((n, c) => n + c.qty, 0);
  $('vaultLine').textContent = `已收集 ${s.collection} 位 · 共 ${copies} 份 · 卡池 ${s.pool} 位`;
  const list = s.cards.filter(c => !vaultTier || c.tier === vaultTier);
  if (!list.length) box.append(el('p', 'muted', s.cards.length ? '这个档位还没有卡。' : '还没有卡，先去招募。'));
  for (const c of list) {
    const tile = el('div', 'vt tier-' + c.tier + (roleOf[c.pid] ? ' fielded' : ''));
    const top = el('div', 'vt-top'); top.append(el('b', 'badge', label(c)), el('span', 'vt-qty', '×' + c.qty));
    const tags = el('div', 'vt-tags');
    if (roleOf[c.pid]) tags.append(el('span', 'vt-tag on', '上阵 ' + roleOf[c.pid]));
    if (c.qty - c.free > 0) tags.append(el('span', 'vt-tag list', '挂牌 ' + (c.qty - c.free)));
    if (c.spare > 0) tags.append(el('span', 'vt-tag spare', '可分解 ' + c.spare));
    const want = wantFor(c.pid), listed = c.qty - c.free;
    if (want) tags.append(el('span', 'vt-tag want', '求购 ' + cash(want.price)));
    tile.append(top, portrait(c.pid, 'vt-photo'), el('strong', '', c.name), el('small', '', c.team || '自由选手'), tags);
    if (c.training_plan) tile.append(el('small', 'training-summary', PlayerTraining.summary(c.training_plan, c.training)));
    tile.title = '查看人物介绍' + (c.spare > 0 ? '、出售' : ''); tile.addEventListener('click', e => { if (!e.target.closest('.vt-sell')) openSell(c); });
    if (c.spare > 0 || listed > 0) tile.append(btn(c.spare > 0 ? (want ? '出售 · 有求购' : '出售 / 挂牌') : '管理挂牌', 'vt-sell', () => openSell(c), busy));
    box.append(tile);
  }
}

// ---- 转会 / 对战 from the 招募中心 (2026-11-20): the league board's market API (/cs-league/market, league_web.py) and
//      match API (/cs-league/match, matches.py): sell from the 仓库 and start a match under the 阵容, no page switching
const moneyOk = v => /^\d+(?:\.\d{1,4})?(?:万|w|W)?$/.test(v);
async function mcall(path, body, signal) {
  const headers = { Authorization: 'Bearer ' + groupToken, 'X-Manager-Token': manager };
  if (body) headers['Content-Type'] = 'application/json';
  const r = await fetch(path, { method: body ? 'POST' : 'GET', headers, body: body ? JSON.stringify(body) : undefined, cache: 'no-store', signal });
  const t = await r.text(); let d = null; try { d = JSON.parse(t); } catch {}
  if (r.status === 401) { const e = new Error((d && d.error) || '登录已失效'); e.login = true; throw e; }
  if (!r.ok) throw new Error((d && d.error) || (t && t.length < 200 ? t : '') || (r.status === 429 ? '请求过于频繁，请稍后再试。' : '网络错误，请稍后重试。'));
  return d || {};
}
let acceptEnabled, acceptSaving=false, acceptVersion=0, academyAcceptEnabled;
function paintAcceptPref(){
  $('acceptPrefRow').hidden=typeof acceptEnabled!=='boolean';
  $('acceptPref').checked=acceptEnabled===true;
  $('acceptPref').disabled=acceptSaving;
  const youth=document.getElementById('academyAcceptPref'), label=document.getElementById('academyAcceptLabel');
  if(youth&&label){label.hidden=typeof academyAcceptEnabled!=='boolean';youth.checked=academyAcceptEnabled===true;youth.disabled=acceptSaving;}
}
document.getElementById('academyAcceptPref')?.addEventListener('change',async()=>{
  const box=document.getElementById('academyAcceptPref');
  if(acceptSaving||!manager)return;
  const enabled=box.checked, owner=manager;
  ++acceptVersion; acceptSaving=true; box.disabled=true;
  try{
    const result=await mcall('/cs-league/match/'+gid+'/action',{nonce:nonce(),payload:{action:'auto_accept',enabled,academy:true}});
    if(owner!==manager)return;
    academyAcceptEnabled=result.auto_accept; toast(result.message);
  }catch(e){if(owner===manager)toast(e.message);}
  finally{if(owner===manager){++acceptVersion; acceptSaving=false; paintAcceptPref();}}
});
$('acceptPref').addEventListener('change',async()=>{
  if(acceptSaving||!manager)return;
  const enabled=$('acceptPref').checked, owner=manager;
  ++acceptVersion; acceptSaving=true;
  $('acceptPref').disabled=true;
  try{
    const result=await mcall('/cs-league/match/'+gid+'/action',{nonce:nonce(),payload:{action:'auto_accept',enabled}});
    if(owner!==manager)return;
    acceptEnabled=result.auto_accept; toast(result.message);
  }catch(e){if(owner===manager)toast(e.message);}
  finally{if(owner===manager){++acceptVersion; acceptSaving=false; paintAcceptPref();}}
});
let lobby = null, lobbyBusy = null;   // {uid, members, wants, listings, view}: GET /cs-league/market + /cs-league/match/view
function loadLobby() {
  if (!manager || !gid) return Promise.resolve(null);
  if (lobbyBusy) return lobbyBusy;
  const owner=manager, prefVersion=acceptVersion;
  lobbyBusy = (async () => {
    try {
      const [m,v]=await Promise.all([mcall('/cs-league/market/'+gid).catch(()=>null),mcall('/cs-league/match/'+gid+'/view').catch(()=>null)]);
      if(owner===manager){
        lobby={...(m||lobby),view:v};
        if(prefVersion===acceptVersion && !acceptSaving && v){acceptEnabled=v.auto_accept;academyAcceptEnabled=v.academy_auto_accept;paintAcceptPref();}
      }
    }
    catch (e) { /* the 仓库 and 阵容 still work without it */ }
    finally { if(owner===manager)lobbyBusy = null; }
    if (owner===manager && state) { renderVault(); renderLaunch(); if ($('sellBox').open) { if (sellPid) renderSell(); else if (coachCid) renderCoachCard(); } }
    return lobby;
  })();
  return lobbyBusy;
}
const wantFor = pid => lobby ? (lobby.wants || []).filter(w => w.pid === pid && w.buyer !== lobby.uid).sort((a, b) => b.price - a.price || a.id - b.id)[0] : null;
async function refreshState() {
  const revision = viewRevision, owner = manager;
  try {
    const latest = await call('/cs-league/gacha/' + gid + '/state');
    if (revision !== viewRevision || manager !== owner || busy) return;
    state = latest;
  } catch (e) { if (revision !== viewRevision || manager !== owner) return; if (e.login) showLogin(e.message); return; }
  render(); await loadLobby();
}
async function mact(body) {
  if (busy) return;
  busy = true; render();
  try { const r = await mcall('/cs-league/market/' + gid, body); if(body.action==='list')listingDraft=null; toast(r.msg || '已完成'); }
  catch (e) { if (e.login) { busy = false; showLogin(e.message); return; } toast(e.message); }
  busy = false;
  if (state) await refreshState();
}

// 出售 dialog (仓库 tile → 出售): sell to the best 求购, list one copy, or accept / cancel own listings of this card
let sellPid = null, sellCopyId = null, listingDraft = null;
function openSell(c) { coachCid = null; sellPid = c.pid; sellCopyId=null; renderSell(); const d = $('sellBox'); if (!d.open) d.showModal(); if (!lobby) loadLobby(); }
function purchaseHistory(pid) {
  const details = el('details', 'card-purchases'), summary = el('summary', '', '我买入这名选手的记录');
  const rows = el('div'), more = btn('加载更多', 'secondary small', read);
  let loaded = false, pending = false, cursor = null;
  async function read() {
    if (pending || (loaded && !cursor)) return;
    pending = true;
    more.disabled = true;
    more.textContent = '正在读取…';
    try {
      const url = '/cs-league/gacha/' + gid + '/purchases?pid=' + encodeURIComponent(pid);
      const page = await call(url + (cursor ? '&before=' + cursor : ''));
      if (!details.isConnected) return;
      for (const item of page.items) {
        const when = new Date(item.at * 1000).toLocaleString('zh-CN', {timeZone:'Asia/Shanghai', hour12:false});
        rows.append(el('p', 'detail-note', when + ' · 从 ' + item.seller + ' 买入 · ' + fmt(item.amount) + ' 游戏币'));
      }
      if (!loaded && !page.items.length) rows.append(el('p', 'detail-note', '你在本群还没有买入过这名选手。'));
      loaded = true; cursor = page.before; more.hidden = !cursor;
      more.textContent = '加载更多';
    } catch (e) {
      more.textContent = '读取失败，点此重试';
    } finally { pending = false; more.disabled = false; }
  }
  details.append(summary, rows, more);
  details.addEventListener('toggle', () => { if (details.open && !loaded) read(); });
  return details;
}
function renderSell() {
  const box = $('sellBody'), c = state && state.cards.find(x => x.pid === sellPid);
  if (!c) { if ($('sellBox').open) $('sellBox').close(); return; }
  box.replaceChildren();
  const listed = c.qty - c.free;
  box.append(el('span', 'kicker', c.spare > 0 || listed > 0 ? 'PLAYER CARD · 出售' : 'PLAYER CARD · 选手卡'), el('h2', '', c.name),
    el('p', 'muted', `${label(c)} · ${c.team || '自由选手'} · 持有 ${c.qty} 份 · 可卖 ${c.spare} 份` + (listed ? ` · 挂牌中 ${listed} 份` : '') + '。上阵的那一份和已挂牌的份数不能再卖。'));
  const b = c.bio || {};   // 人物介绍 (bios.py): story first, Liquipedia attribution under it, then the data text
  const copies = c.copies || [];
  const picker = el('select');
  picker.setAttribute('aria-label', '选择选手卡版本');
  for (const v of copies) {
    const note = v.fielded ? ' · 上阵中' : v.bench ? ' · 替补席' : v.listing ? ' · 已挂牌' : v.active ? ' · 当前使用' : '';
    picker.add(new Option('#' + v.id + ' ' + v.label + note, v.id));
  }
  if(copies.some(v=>v.id===sellCopyId))picker.value=String(sellCopyId);
  const selected = () => copies.find(v => v.id === Number(picker.value));
  const versionPanel = el('div');
  const switchButton = btn('使用此版本', 'secondary small', async () => {
    if (!selected() || busy) return;
    busy=true;
    try {
      const r=await call('/cs-league/gacha/'+gid+'/lineup',{pid:c.pid,copy_id:selected().id});
      state=r.state; render(); renderSell(); toast(r.message);
    } catch(e){toast(e.message);} finally {busy=false;render();if(sellPid)renderSell();}
  });
  const redraw = () => {
    const v=selected();
    versionPanel.replaceChildren();
    if (!v || !c.training_plan) return;
    const role = Object.keys(state.lineup).find(r => state.lineup[r] === c.pid);
    const stats = v.active ? c.training : {...v, week:Math.max(v.week,c.training?.week||0),practice:Math.max(v.practice,c.training?.practice||0)};
    versionPanel.append(PlayerTraining.panel(c.training_plan, stats, v.active ? role : null, c.name,
      v.active ? {gid,uid:state.uid,pid:c.pid,token:groupToken} : null));
    const points = Object.values(v.roles||{}).concat(Object.values(v.pending||{})).reduce((a,b)=>a+b,0);
    const fee = state.reset_fees?.[c.tier];
    if (points && fee) versionPanel.append(btn('洗点 · ' + cash(fee), 'secondary small', async () => {
      const owner=manager;
      if (busy || !(await ask(`将清空 ${c.name} #${v.id} 的 ${points} 张有效地图（含待结算），恢复个人培养额度。已用周额度和今日训练赛额度保留。确认支付 ${cash(fee)}？`, {title:'重置位置训练',ok:'确认洗点 · ' + cash(fee)}))) return;
      if (busy || owner!==manager) return;
      busy=true;
      try {
        const fresh=await call('/cs-league/gacha/'+gid+'/training-reset',{team:'main',copy:v.id,points,fee,nonce:nonce(16)});
        if(owner===manager){state=fresh;toast('洗点完成，可以重新训练。');}
      }catch(e){toast(e.message);}
      finally{busy=false;if(owner===manager){render();if(sellPid)renderSell();}}
    },busy||!!v.listing||(v.fielded&&state.in_match)));
    switchButton.disabled=busy||state.in_match||v.active||!!v.listing;
  };
  if(copies.length>1)box.append(picker);
  else if(copies.length)box.append(el('p','detail-note','#'+copies[0].id+' '+copies[0].label));
  if (selected()) box.append(el('p', 'detail-note', '获得方式 · ' + (selected().origin || '早期记录无法对应到这张卡')));
  box.append(purchaseHistory(c.pid));
  if (c.training_plan) {
    if(copies.length>1)box.append(switchButton);
    box.append(versionPanel);redraw();
  }
  if (b.story || b.text) {
    const bio = el('div', 'bio-block');
    if (b.story) { bio.append(el('p', 'bio-story', b.story)); if (b.source) bio.append(el('small', 'bio-source', b.source)); }
    if (b.text) bio.append(el('p', 'bio-text', b.text));
    box.append(bio);
  }
  box.append(priceSlot(c.pid));
  const w = wantFor(c.pid);
  const blocked = () => {const v=selected();return v?.fielded||v?.listing;};
  if (w) {
    const row = el('div', 'sell-want');
    row.append(el('span', '', `求购#${w.id}：${w.buyer_name} 出价 ${cash(w.price)}，卖出立即成交。`),
      btn('直接卖出 · +' + cash(w.price), 'primary small', async () => {
        const v=selected();if(blocked())return toast('请选择未上阵、未挂牌的版本。');
        if (!(await ask(`以 ${cash(w.price)} 把 ${c.name} ${v?'#'+v.id+' '+v.label:'×1'} 卖给 ${w.buyer_name}（求购#${w.id}）？选中卡牌的全部培养进度随卡转移。`, { title: '卖给求购', kicker: 'TRANSFER', ok: '卖出 · +' + cash(w.price) }))) return;
        mact({ action: 'sell', id: w.id, copy_id:v?.id });
      }, busy || c.spare < 1));
    box.append(row);
  } else if (c.spare > 0) box.append(el('p', 'muted sell-none', lobby ? '本群暂时没有这张卡的求购。' : '正在读取本群求购…'));
  picker.addEventListener('change',()=>{sellCopyId=selected()?.id;listingDraft=null;renderSell();});redraw();
  listingControls(box, c.pid, c.name, c.spare, selected);
}
function listingControls(box, pid, name, spare, selected=()=>null) {
  if (spare > 0) {
    const row = el('div', 'sell-list'), input = el('input');
    input.placeholder = '底价，例如 100万'; input.maxLength = 24; input.setAttribute('aria-label', '挂牌底价');
    const noteLabel=el('label','listing-note-field','卖家留言（选填）'), note=el('input');
    note.placeholder='买家可见，最多 80 个字符';noteLabel.append(note);
    const copy=selected()?.id;
    if(listingDraft?.owner===manager && listingDraft.pid===pid && listingDraft.copy===copy){
      input.value=listingDraft.price;note.value=listingDraft.note;
    }
    const save=()=>{listingDraft={owner:manager,pid,copy,price:input.value,note:note.value};};
    input.addEventListener('input',save);note.addEventListener('input',save);
    const go = async () => { const v = input.value.trim(), card=selected(); if (!moneyOk(v)) { toast('请输入底价，例如 100万'); input.focus(); return; }
      const sellerNote=note.value.trim().replace(/\s+/gu,' ');
      if(Array.from(sellerNote).length>80){toast('卖家留言最多 80 个字符');note.focus();return;}
      if(card?.fielded||card?.listing)return toast('请选择未上阵、未挂牌的版本。');
      if(card && (Object.keys(card.roles).length||Object.keys(card.pending).length) && !(await ask(`挂牌 ${name} #${card.id} · ${card.label}，底价 ${v}？成交后培养进度随卡转移。`)))return;
      mact({ action: 'list', pid: pid, price: v, copy_id:card?.id, seller_note:sellerNote }); };
    input.addEventListener('keydown', e => { if (e.key === 'Enter' && !e.isComposing) go(); });
    row.append(el('span', 'sell-label', '挂牌 1 份'), input, noteLabel, btn('挂牌', 'secondary small', go, busy));
    box.append(row);
  }
  const mine = lobby ? (lobby.listings || []).filter(l => l.pid === pid) : [];
  for (const l of mine) {
    const row = el('div', 'sell-mine'), acts = el('div', 'sell-acts');
    const version=l.copy_id?'#'+l.copy_id+' '+l.copy_label:'';
    row.append(el('span', '', `挂牌 #${l.id} · ${version} 底价 ${cash(l.price)} · ` + (l.top ? `${l.offers} 份报价，最高 ${cash(l.top.amount)}（${l.top.buyer_name}）` : '暂无报价')));
    if(l.seller_note)row.append(el('small','seller-note','卖家留言：'+l.seller_note));
    if (l.top) acts.append(btn('接受 · +' + cash(l.top.amount), 'primary small', async () => {
      if (!(await ask(`以 ${cash(l.top.amount)} 把 ${name} ${version} 卖给 ${l.top.buyer_name}？成交后资金和卡牌立即转移，不能撤销。`, { title: '接受报价', kicker: 'TRANSFER', ok: '接受 · +' + cash(l.top.amount) }))) return;
      mact({ action: 'accept', id: l.top.id });
    }, busy));
    acts.append(btn('改价','secondary small',()=>{
      const price=prompt('挂牌 #'+l.id+' 的新底价（支持“万”）。低于新底价的报价会释放。',String(l.price));
      if(price?.trim())mact({action:'reprice',request_id:crypto.randomUUID(),items:[{id:l.id,previous:l.price,price:price.trim()}]});
    },busy));
    acts.append(btn('取消挂牌', 'secondary small', async () => {
      if (l.offers && !(await ask(`取消挂牌 #${l.id}？${l.offers} 份冻结报价会退回买方。`, { title: '取消挂牌', kicker: 'TRANSFER', ok: '取消挂牌' }))) return;
      mact({ action: 'cancel', id: l.id });
    }, busy));
    row.append(acts); box.append(row);
  }
  if (!spare && !mine.length) box.append(el('p', 'muted', '这张卡没有可卖的份数：只剩上阵的那一份时，先在“阵容”里下阵。'));
  if (spare > 0 || mine.length) box.append(btn('查看转会市场','secondary small',()=>{
    $('sellBox').close();window.CSWorkspace.open('market');
  }));
}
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
const priceCache = {};
function priceSlot(pid) {
  const slot = el('div', 'price-slot'), hit = priceCache[pid];
  if (!gid || !groupToken) return slot;
  if (hit && Date.now() - hit.at < 20000) { slot.append(priceChart(hit.d, cash)); return slot; }
  slot.append(el('p', 'muted', '正在读取转会成交记录…'));
  fetch('/cs-league/price/' + gid + '/' + encodeURIComponent(pid), { headers: { Authorization: 'Bearer ' + groupToken }, cache: 'no-store' })
    .then(r => r.ok ? r.json() : null)
    .then(d => { if (d) priceCache[pid] = { d, at: Date.now() }; slot.replaceChildren(d ? priceChart(d, cash) : el('p', 'muted', '转会成交记录暂时无法读取。')); })
    .catch(() => slot.replaceChildren());
  return slot;
}
$('sellClose').addEventListener('click', () => $('sellBox').close());
$('sellBox').addEventListener('click', e => { if (e.target === $('sellBox')) $('sellBox').close(); });
$('sellBox').addEventListener('close', () => { sellPid = null; listingDraft = null; });

// 发起对战 panel (阵容 page): same payloads as the 对战 tab (match.js act → /cs-league/match/<gid>/action create)
const ssGet = k => { try { return sessionStorage.getItem(k); } catch { return null; } };
const ssSet = (k, v) => { try { sessionStorage.setItem(k, v); } catch {} };
const MODE_ZH = { academy_friendly: '青训友谊赛', training: '训练赛', ranked: '排位赛', friendly: '友谊赛', world: '真实战队', exhibition: '战队模拟' };
let launchMode = ['training', 'group', 'world'].includes(store.get('cs-draw-launch:' + gid)) ? store.get('cs-draw-launch:' + gid) : 'training';
const launchPick = { world: '' };
const opponents = createOpponentPicker(gid, groupToken);
const matchUrl = id => '/cs-league/g/' + gid + '?match=' + id + '#' + groupToken;
function renderLaunch() {
  const box = $('launch'); if (!box || !state) return;
  box.replaceChildren();
  const s = state, v = lobby && lobby.view;
  const filled = Object.values(s.lineup).filter(Boolean).length;
  const dirty = !!lineDraft && lineupKey(lineDraft) !== lineupKey(s.lineup);
  const live = v && v.uid ? (v.matches || []).find(m => (m.uids || []).includes(v.uid) && !['finished', 'cancelled'].includes(m.status)) : null;
  $('launchLine').textContent = `当前阵容 ${filled}/5` + (filled < 5 ? ' · 训练赛会用临时选手补齐空位' : '') + ' · 发起后自动打开比赛页';
  if (live) {
    const r = el('div', 'launch-live'), a = el('a', 'secondary small', '进入比赛'); a.href = matchUrl(live.id);
    r.append(el('span', '', `你有一场进行中的比赛 #${live.id}（${MODE_ZH[live.mode] || live.mode}）`), a); box.append(r);
  }
  const tabs = el('div', 'seg launch-tabs');
  for (const [k, t] of [['training', '训练赛'], ['group', '挑战群友'], ['world', '真实战队']]) {
    const b = btn(t, 'seg-btn' + (launchMode === k ? ' on' : ''), () => { launchMode = k; store.set('cs-draw-launch:' + gid, k); renderLaunch(); });
    b.setAttribute('aria-pressed', String(launchMode === k)); tabs.append(b);
  }
  box.append(tabs);
  const opts = el('div', 'launch-opts');
  let ai = null;
  if (v && typeof v.auto_pref === 'boolean') {   // same per-tab choice as the 对战 tab's 开局 托管/手操 switch
    const auto = el('label', 'launch-check'), sv = ssGet('cs-start-auto:' + gid); ai = el('input'); ai.type = 'checkbox';
    ai.checked = sv === '1' ? true : sv === '0' ? false : v.auto_pref;
    ai.addEventListener('change', () => ssSet('cs-start-auto:' + gid, ai.checked ? '1' : '0'));
    auto.append(ai, el('span', '', '开局托管（禁图、选边和每回合指令自动完成）')); opts.append(auto);
  }
  const extra = () => (ai ? { auto: ai.checked } : {});
  const lock = busy || s.in_match || dirty, row = el('div', 'launch-row');
  if (launchMode === 'training') {
    box.append(el('p', 'muted launch-hint', '训练赛用临时真实选手补齐空位，不消耗卡片，也不影响游戏资金。'));
    row.append(btn('开始 BO3 训练赛', 'primary', () => launch({ mode: 'training', ...extra() }), lock));
  } else if (launchMode === 'group') {
    box.append(el('p', 'muted launch-hint', '排位赛计 Elo 与奖金，友谊赛不计分。对方开启自动应战时可直接开赛。若你在本群已累计赢过对方两场，则需等待对方确认。手动邀请 5 分钟内有效。'));
    // 2026-11-27: friendlies between a main team and an unlimited academy team
    const ownYouth = el('input'), targetYouth = el('input'); ownYouth.type = 'checkbox'; targetYouth.type = 'checkbox';
    const youthRow = el('div', 'launch-opts'), l1 = el('label', 'launch-check'), l2 = el('label', 'launch-check');
    l1.append(ownYouth, el('span', '', '用我的青训队出战（需开启无限制模式；排位为青训队独立 Elo）'));
    l2.append(targetYouth, el('span', '', '挑战对方的青训队（对方需开启无限制模式）'));
    youthRow.append(l1, l2); box.append(youthRow);
    const go = mode => { if (opponents.target) launch({ mode, target: opponents.target, ...extra(),
      own_academy: ownYouth.checked, target_academy: targetYouth.checked }); };
    opponents.mount(row, s.uid, [btn('发起排位', 'primary', () => go('ranked')), btn('友谊赛', 'secondary', () => go('friendly'))], lock);
  } else {
    box.append(el('p', 'muted launch-hint', '用梦之队挑战现役战队或历史阵容。结果计入 #战绩，不计 Elo 与奖金。'));
    const sel = createWorldTeamPicker(e => toast(e.message), launchPick.world);
    sel.addEventListener('change', () => { launchPick.world = sel.value; });
    row.append(sel, btn('挑战真实战队', 'primary', () => { if (!sel.value) { toast('先选择一支真实战队'); return; } launch({ mode: 'world', team: sel.value, ...extra() }); }, lock));
  }
  box.append(opts, row);
  if (dirty) box.append(el('p', 'launch-warn', '阵容有未保存的修改：先点上面的“保存阵容”，再发起对战。'));
  else if (s.in_match) box.append(el('p', 'launch-warn', '比赛进行中，阵容暂时冻结。'));
}
async function launch(payload) {
  if (busy) return;
  busy = true; render();
  try {
    const r = await mcall('/cs-league/match/' + gid + '/action', { nonce: nonce(), payload: { action: 'create', ...payload } });
    toast('比赛已创建，正在打开比赛页…');
    window.CSMatchOpen?.(r.id);
    return;
  } catch (e) { if (e.login) { busy = false; showLogin(e.message); return; } toast(e.message); }
  busy = false; if (state) render();
}

// ---- 教练 (2026-11-20, gacha_web.py /coach): one coach seat; his tier sets how much every attribute of the five starters
//      drops (state.coach.penalties).  Own section in the 仓库, no market, no salary.  state.coach is absent on an older backend.
const penTxt = p => { const v = Math.abs(Number(p) || 0); return v ? '−' + v : '不扣'; };
const coachPhoto = (c, cls) => {
  const img = el('img', cls); img.alt = ''; img.loading = 'lazy'; img.referrerPolicy = 'no-referrer';
  img.src = c.photo || '/cs-league/coach-photo/' + encodeURIComponent(c.cid || c.pid);
  img.addEventListener('error', () => { img.src = '/cs-league/static/silhouette.svg'; }, { once: true });
  return img;
};
const coachLabel = c => c.tier + '·教练';
let coachCid = null;
async function coachPost(body) {
  if (busy) return;
  busy = true; render();
  try { const r = await call('/cs-league/gacha/' + gid + '/coach', body); state = r.state; toast(r.message || '已完成'); }
  catch (e) { if (e.login) showLogin(e.message); else toast(e.message); }
  finally { busy = false; if (state) render(); if (coachCid && $('sellBox').open) renderCoachCard(); }
}
function renderCoach() {
  const co = state && state.coach || null;
  $('coachPanel').hidden = !co; $('coachVaultPanel').hidden = !co;
  if (!co) return;
  const cards = co.cards || [], cur = cards.find(c => c.cid === co.picked) || null, p = co.penalties || {}, lock = busy || state.in_match;
  $('coachLine').textContent = `教练档位决定五名首发每项属性的扣分：S ${penTxt(p.S)} · A ${penTxt(p.A)} · B ${penTxt(p.B)} · C ${penTxt(p.C)} · 不上教练 ${penTxt(p.none)}` + (state.in_match ? ' · 比赛进行中，暂时不能更换' : '');
  // the seat
  const seat = $('coachSeat'); seat.replaceChildren();
  const now = el('div', 'coach-now' + (cur ? ' tier-' + cur.tier : ' empty')), info = el('div', 'co-info');
  if (cur) {
    info.append(el('b', 'badge', coachLabel(cur)), el('strong', '', cur.name), el('span', 'co-pen', `首发每项属性 ${penTxt(co.penalty)}`));
    now.append(coachPhoto(cur, 'co-photo'), info, btn('详情', 'secondary small', () => openCoach(cur.cid)), btn('下阵', 'secondary small', () => coachPost({ cid: null }), lock));
  } else {
    info.append(el('strong', '', '未上教练'), el('span', 'co-pen', `首发每项属性 ${penTxt(co.penalty === undefined ? p.none : co.penalty)}`));
    now.append(coachPhoto({ cid: '' }, 'co-photo'), info);
  }
  seat.append(now);
  const pick = el('div', 'co-pick');
  for (const c of [...cards].sort((a, b) => 'SABC'.indexOf(a.tier) - 'SABC'.indexOf(b.tier) || a.name.localeCompare(b.name))) {
    const on = c.cid === co.picked, b = btn('', 'co-chip' + (on ? ' on' : ''), () => { if (!on) coachPost({ cid: c.cid }); }, !on && (lock || !c.spare));
    b.title = on ? '当前教练' : !c.spare ? '已挂牌，先取消挂牌才能上阵' : `上阵 ${c.name}（首发每项属性 ${penTxt(c.penalty)}）`;
    b.append(coachPhoto(c), el('b', 'badge', c.tier), el('span', '', c.name + (on ? ' · 当前' : '')));
    pick.append(b);
  }
  if (!cards.length) pick.append(el('p', 'muted', `还没有教练卡：抽到 S/A/B/C 档时有 ${+((co.rate || 0) * 100).toFixed(1)}% 出教练。`));
  seat.append(pick);
  // the 仓库 section
  const box = $('coachVault'); box.replaceChildren();
  $('coachVaultLine').textContent = cards.length ? `${cards.length} 位教练 · 共 ${cards.reduce((n, c) => n + c.qty, 0)} 份 · 教练卡池 ${co.pool || 0} 位 · 点卡片可上阵、挂牌或分解` : '还没有教练卡。';
  for (const c of cards) {
    const tile = el('div', 'vt coach-vt tier-' + c.tier + (c.fielded ? ' fielded' : ''));
    const top = el('div', 'vt-top'); top.append(el('b', 'badge', coachLabel(c)), el('span', 'vt-qty', '×' + c.qty));
    const tags = el('div', 'vt-tags');
    if (c.fielded) tags.append(el('span', 'vt-tag on', '上阵中'));
    if (c.reserved) tags.append(el('span', 'vt-tag list', '挂牌 ' + c.reserved));
    if (c.spare > 0) tags.append(el('span', 'vt-tag spare', '可分解 ' + c.spare));
    tile.append(top, coachPhoto(c, 'vt-photo'), el('strong', '', c.name), el('small', '', c.team || '自由教练'), tags);
    tile.title = '查看教练'; tile.addEventListener('click', () => openCoach(c.cid));
    box.append(tile);
  }
}
// 荣誉 (coaches.json honors, integer counts; zero ones hidden), biggest titles first
const HONORS = [['major_win', 'Major 冠军'], ['major_final', 'Major 亚军'], ['major_top4', 'Major 四强'], ['coty', 'HLTV 年度最佳教练'], ['esports_awards', 'Esports Awards 年度最佳教练'], ['s_win', 'S 级冠军'], ['s_top4', 'S 级前四'], ['a_win', 'A 级冠军'], ['b_win', 'B 级冠军'], ['c_win', 'C 级冠军']];
const honorsTxt = c => { const h = c.honors || {}; return HONORS.filter(([k]) => (+h[k] || 0) > 0).map(([k, t]) => `${t} ×${+h[k]}`).join(' · '); };
function openCoach(cid) { sellPid = null; coachCid = cid; renderCoachCard(); const d = $('sellBox'); if (coachCid && !d.open) d.showModal(); if (!lobby) loadLobby(); }
function renderCoachCard() {
  const co = state && state.coach || null, c = co && (co.cards || []).find(x => x.cid === coachCid), box = $('sellBody');
  if (!c) { coachCid = null; if ($('sellBox').open) $('sellBox').close(); return; }
  box.replaceChildren();
  box.append(el('span', 'kicker', 'COACH CARD · 教练卡'), el('h2', '', c.name),
    el('p', 'muted', `${coachLabel(c)} · ${c.team || '自由教练'} · 持有 ${c.qty} 份 · 上阵后首发每项属性 ${penTxt(c.penalty)}`));
  { const h = honorsTxt(c); if (h || c.score != null) { const row = el('div', 'co-honors'); if (c.score != null) row.append(el('span', 'co-score', '执教评分 ' + (+c.score).toFixed(1))); if (h) row.append(el('span', '', h)); box.append(row); } }
  if (c.story) { const bio = el('div', 'bio-block'); bio.append(el('p', 'bio-story', c.story)); if (c.source) bio.append(el('small', 'bio-source', c.source)); box.append(bio); }
  const row = el('div', 'sell-acts coach-acts'), lock = busy || state.in_match;
  if (c.fielded) row.append(btn('下阵', 'secondary small', () => coachPost({ cid: null }), lock));
  else row.append(btn('上阵这名教练', 'primary small', () => coachPost({ cid: c.cid }), lock || !c.spare));
  if (c.spare > 0) row.append(btn('分解 1 份 · +' + cash(c.value), 'secondary small', async () => {
    if (!(await ask(`分解 ${c.name} ×1，获得 ${cash(c.value)}？上阵的那一份不会被分解。`, { title: '分解教练卡', kicker: 'SALVAGE', ok: '分解 · +' + cash(c.value) }))) return;
    coachPost({ decompose: c.cid, n: 1 });
  }, busy));
  box.append(row);
  box.append(priceSlot(c.cid));
  if (c.spare || c.reserved) listingControls(box, c.cid, c.name, c.spare);
  if (state.in_match) box.append(el('p', 'muted sell-foot', '比赛进行中，暂时不能更换教练。'));
  else box.append(el('p', 'muted sell-foot', '闲置教练可挂牌转会，每人同时只能上阵一名教练。'));
}
$('sellBox').addEventListener('close', () => { coachCid = null; });

const teamStyleBtn = $('teamStyleBtn');
if (teamStyleBtn) {
  const syncStyleEntry = () => { teamStyleBtn.hidden = !(gid && groupToken && CSLogin.token()); };
  syncStyleEntry();
  addEventListener('cs-login', syncStyleEntry);
  teamStyleBtn.addEventListener('click', () => {
    if (CSLogin.require('登录后即可设置队伍的战术风格。')) CSTeamStyle.open(gid, groupToken, CSLogin.token);
  });
}
$('loginBtn').addEventListener('click', () => CSLogin.open('抽卡、调阵容和查看仓库需要登录经理账号。'));
$('draw1').addEventListener('click', () => draw(1));
$('drawFree').addEventListener('click', () => draw(state.upcoming.filter(p => p === 0).length + state.vouchers));
$('drawMax').addEventListener('click', () => draw(state.upcoming.length + state.vouchers));
// ---- per-card decompose: pick a card and how many copies (spare = owned - listed - fielded; may be the last copy)
const decN = new Map();
function renderDecompose() {
  const s = state, list = $('decList'), cards = s.cards.filter(c => c.spare > 0);
  $('decCount').textContent = cards.length ? `· ${cards.length} 位可选` : '· 暂无可分解的卡';
  list.replaceChildren();
  if (!cards.length) { list.append(el('p', 'muted', '没有可分解的卡：上阵和挂牌的份数会保留。')); return; }
  for (const c of cards) {
    const n = Math.min(Math.max(decN.get(c.pid) || 1, 1), c.spare); decN.set(c.pid, n);
    const row = el('div', 'dec-row tier-' + c.tier), who = el('div', 'dec-who');
    const last = c.qty - n === 0;
    who.append(el('b', '', c.name), el('small', '', `${c.team || '自由选手'} · 持有 ${c.qty} · 可分解 ${c.spare} · 每份 ${cash(c.value)}`));
    const step = el('div', 'dec-step');
    const set = v => { decN.set(c.pid, v); renderDecompose(); };
    step.append(btn('−', 'dec-btn', () => set(n - 1), busy || n <= 1), el('span', 'dec-n', n), btn('+', 'dec-btn', () => set(n + 1), busy || n >= c.spare));
    const go = btn(`分解 ${cash(c.value * n)}`, 'secondary dec-go' + (last ? ' last' : ''), () => decomposeCard(c, n), busy);
    row.append(el('span', 'badge', c.tier), who, step, go);
    list.append(row);
  }
}
function trainingLoss(c,n){
  const eligible=(c.copies||[]).filter(v=>!v.fielded&&!v.bench&&!v.listing);
  const ordinary=eligible.filter(v=>!Object.keys(v.roles).length&&!Object.keys(v.pending).length).length;
  return n>ordinary?` 将消耗 ${n-ordinary} 份 ${c.name} 培养版，其培养进度会被清除。`:'';
}
async function decomposeCard(c, n) {
  if (busy) return;
  const last = c.qty - n === 0;
  if (!(await ask(`分解 ${c.name} ×${n}，获得 ${cash(c.value * n)}？` + trainingLoss(c,n) + (last ? '这是你最后的份数，分解后就没有这名选手了。' : ''),
    { title: last ? '分解最后一份' : '分解选手卡', kicker: 'SALVAGE', ok: '分解 · +' + cash(c.value * n), danger: last }))) return;
  busy = true; render();
  try { const r = await call('/cs-league/gacha/' + gid + '/decompose', { pid: c.pid, n }); state = r.state; decN.delete(c.pid); toast(r.message); }
  catch (e) { if (e.login) showLogin(e.message); else toast(e.message); } finally { busy = false; render(); }
}
export function confirmDuplicateDecompose(s) {
  return ask(`分解当前仓库 ${s.spare} 张重复选手卡，获得 ${cash(s.spare_value)}？每位选手至少保留一张。首发、替补、挂牌、有培养进度及赛事占用的卡均保留。`,
    { title: '一键分解重复选手卡', kicker: 'SALVAGE', ok: '确认分解 · +' + cash(s.spare_value), danger: true });
}
$('decomposeBtn').addEventListener('click', async () => {
  if (busy || !state?.spare_key) return;
  const preview = state, owner = manager;
  if (!(await confirmDuplicateDecompose(preview)) || owner !== manager || busy) return;
  busy = true; render();
  try {
    const r = await call('/cs-league/gacha/' + gid + '/decompose', { spare_key: preview.spare_key });
    if (owner === manager) { state = r.state; toast(r.message); }
  } catch (e) {
    if (owner === manager) { if (e.login) showLogin(e.message); else toast(e.message); }
  } finally {
    busy = false; if (state) render();
  }
});
// ---- 汰换合同: players and coaches share each tier's contract.
const TU_MAX = 20;
let tuTier = '', tuResult = '';
const tuPick = new Map();   // pid -> copies picked (hand pick)
const tuCards = s => [...s.cards, ...(s.coach?.cards || []).map(c => ({ ...c, pid: c.cid, coach: true }))];
function renderTradeup() {
  const s = state, tu = s.tradeup, panel = $('tradeupPanel');
  panel.hidden = !tu;
  if (!tu) return;
  const acts = $('tuActs'); acts.replaceChildren();
  const need0 = (Object.values(tu)[0] || {}).need; if (need0) for (const n of document.querySelectorAll('.tu-need')) n.textContent = need0;
  for (const [t, o] of Object.entries(tu)) {
    const card = el('div', 'tu-card tier-' + o.next);
    card.append(el('h3', '', `${t} → ${o.next}`),
      el('p', '', o.contracts ? `${o.spare} 份 ${t} 档重复卡 · 可签 ${o.contracts} 份` : `${o.spare} 份 ${t} 档重复卡 · 还差 ${o.need - o.spare % o.need} 份才能签`));
    const row = el('div', 'tu-btns');
    row.append(btn(`签 1 份 · ${o.need} 张 ${t} → 1 张 ${o.next}`, 'secondary', () => tradeupAuto(t, 1), busy || o.contracts < 1));
    if (o.contracts > 1) { const n = Math.min(o.contracts, TU_MAX); row.append(btn(`连签 ${n} 份`, 'secondary', () => tradeupAuto(t, n), busy)); }
    card.append(row);
    acts.append(card);
  }
  $('tuResult').hidden = !tuResult; $('tuResult').textContent = tuResult;
  // hand pick
  const tiers = Object.keys(tu), inventory = tuCards(s), pickable = t => inventory.filter(c => c.tier === t && c.spare > 0);
  if (!tiers.includes(tuTier)) tuTier = tiers.find(t => pickable(t).length) || tiers[0];
  const seg = $('tuTier'); seg.replaceChildren();
  for (const t of tiers) {
    const n = pickable(t).reduce((a, c) => a + c.spare, 0);
    const b = btn(`${t} → ${tu[t].next} · ${n} 份`, 'seg-btn tier-' + t + (tuTier === t ? ' on' : ''), () => { if (tuTier !== t) { tuTier = t; tuPick.clear(); renderTradeup(); } });
    b.setAttribute('aria-pressed', String(tuTier === t)); seg.append(b);
  }
  const cards = pickable(tuTier), list = $('tuList'); list.replaceChildren();
  for (const pid of [...tuPick.keys()]) { const c = cards.find(x => x.pid === pid); if (!c) tuPick.delete(pid); else if (tuPick.get(pid) > c.spare) tuPick.set(pid, c.spare); }
  const need = tu[tuTier].need, total = [...tuPick.values()].reduce((a, n) => a + n, 0);
  $('tuCount').textContent = cards.length ? `· ${tuTier} 档 ${cards.length} 位可选` : `· 没有可用的 ${tuTier} 档卡`;
  if (!cards.length) list.append(el('p', 'muted', `没有可用的 ${tuTier} 档卡：上阵和挂牌的份数不能用。`));
  for (const c of cards) {
    const n = tuPick.get(c.pid) || 0, row = el('div', 'dec-row tu-row tier-' + c.tier + (n ? ' picked' : '')), who = el('div', 'dec-who');
    who.append(el('b', '', c.name), el('small', '', `${c.team || (c.coach ? '自由教练' : '自由选手')} · 持有 ${c.qty} · 可用 ${c.spare}` + (n && n === c.qty ? ' · 最后一份' : '')));
    const set = v => { if (v > 0) tuPick.set(c.pid, v); else tuPick.delete(c.pid); renderTradeup(); };
    const step = el('div', 'dec-step');
    step.append(btn('−', 'dec-btn', () => set(n - 1), busy || n <= 0), el('span', 'dec-n', n), btn('+', 'dec-btn', () => set(n + 1), busy || n >= c.spare || total >= need));
    row.append(el('span', 'badge', label(c)), who, step);
    list.append(row);
  }
  $('tuSel').textContent = `已选 ${total} / ${need}` + (total && total < need ? `，还差 ${need - total} 张` : '');
  const go = $('tuGo'); go.disabled = busy || total !== need; go.textContent = `签约 · ${need} 张 ${tuTier} → 1 张 ${tu[tuTier].next}`;
}
async function tradeupPost(body) {
  const from = body.tier || tuTier, { next: to, need } = state.tradeup[from];
  const before = new Map(tuCards(state).map(c => [c.pid, c]));
  let show = null;
  busy = true; render();
  try {
    const r = await call('/cs-league/gacha/' + gid + '/tradeup', body); state = r.state;
    tuResult = r.message || ''; tuPick.clear();
    const d = tuDiff(before, tuCards(state), from, to);
    if (d.gains.length && !pfx.on) show = { from, to, need, ...d }; else toast((r.message || '汰换合同完成').split('\n')[0]);
  } catch (e) { if (e.login) showLogin(e.message); else toast(e.message); } finally { busy = false; render(); }
  if (show) tradeFx(show);
}
// what a contract used (copies gone from the source tier) and gave (copies added in the next tier), from the card lists
function tuDiff(before, after, from, to) {
  const now = new Map(after.map(c => [c.pid, c])), inputs = [], gains = [];
  for (const [pid, b] of before) if (b.tier === from) { const a = now.get(pid); for (let k = b.qty - (a ? a.qty : 0); k > 0; k--) inputs.push(b); }
  for (const [pid, a] of now) if (a.tier === to) { const b = before.get(pid); for (let k = a.qty - (b ? b.qty : 0); k > 0; k--) gains.push({ ...a, new: !b }); }
  return { inputs, gains };
}
async function tradeupAuto(t, n) {
  const o = state?.tradeup?.[t];
  if (busy || !o || n < 1 || n > o.contracts) return;
  if (!(await ask(`用 ${o.need * n} 张 ${t} 档重复卡，随机获得 ${n} 张 ${o.next} 档卡？材料和奖池都包含选手与教练。自动优先使用份数最多的重复卡，每种卡至少保留 1 份。上阵和挂牌的份数保留。`,
    { title: `汰换合同 ${t} → ${o.next}`, kicker: 'TRADE-UP', ok: n > 1 ? `签 ${n} 份` : '签约' }))) return;
  await tradeupPost({ tier: t, times: n });
}
$('tuGo').addEventListener('click', async () => {
  const tu = state?.tradeup?.[tuTier];
  if (busy || !tu) return;
  const picks = [...tuPick.entries()], pids = picks.flatMap(([p, n]) => Array(n).fill(p));
  if (pids.length !== tu.need) return;
  const by = Object.fromEntries(tuCards(state).map(c => [c.pid, c]));
  const lastOnes = picks.filter(([p, n]) => by[p] && by[p].qty === n).map(([p]) => by[p].name);
  const names = picks.map(([p, n]) => (by[p].coach ? '教练 ' : '') + by[p].name + (n > 1 ? '×' + n : '')).join('、');
  const loss = picks.filter(([p])=>!by[p].coach).map(([p,n])=>trainingLoss(by[p],n)).join('');
  if (!(await ask(`用 ${names} 签 1 份汰换合同，从选手和教练中随机获得 1 张 ${tu.next} 档卡？` + loss + (lastOnes.length ? `${lastOnes.join('、')} 是你最后的份数，签约后就没有了。` : ''),
    { title: `汰换合同 ${tuTier} → ${tu.next}`, kicker: 'TRADE-UP', ok: '签约', danger: !!lastOnes.length }))) return;
  await tradeupPost({ pids });
});
document.addEventListener('visibilitychange', () => { if (!document.hidden && manager && !busy && currentPage && currentPage!=='market') load(); });
// logged in / out on the league board or in another tab: follow it
addEventListener('cs-login', e => {
  const v = e.detail?.token || '';
  if (v === manager) return;
  pfx.closeDraw?.();
  state = null; showCards([]); $('drawView').hidden = true; interruptedDraw.hidden = true;
  manager=v; lobby=null; lobbyBusy=null; listingDraft=null;
  ++acceptVersion; acceptSaving=false; acceptEnabled=undefined; paintAcceptPref();
  if($('sellBox').open)$('sellBox').close();
  if($('confirmBox').open)$('confirmNo').click();
  marketModule?.resetAccount();
  if(!$('marketView').hidden)openTransferMarket();
  if (currentPage === 'market') $('loginView').hidden = true;
  else if (manager && currentPage) load(); else showLogin();
});
// ---- 战队设置: custom team name + emblem (preset builder or uploaded image), saved via /cs-league/gacha/{gid}/team
let team = null, draft = null, newLogo;   // newLogo: undefined = unchanged, '' = remove, data URL = upload
let teamOwner, teamDirty = false, teamRead = 0, logoJob = 0, processingLogo = false;
async function loadTeam() {
  if (!window.CSEmblem || !state) return;
  const owner = manager;
  if (teamOwner !== owner) {
    teamOwner = owner; team = draft = null; newLogo = undefined; teamDirty = false; setProcessing(false); logoJob++;
    $('teamPanel').hidden = true; $('teamWait').hidden = false; $('teamWait').textContent = '战队资料加载中…';
    $('teFields').disabled = $('teSave').disabled = false; teamNote('');
  }
  if (teamDirty || processingLogo || $('teFields').disabled) return;
  const read = ++teamRead;
  let result;
  try { result = await call('/cs-league/gacha/' + gid + '/team'); }
  catch (e) {
    if (read === teamRead && owner === manager && !draft) $('teamWait').textContent = '战队资料加载失败，请刷新重试。';
    return;
  }
  if (read !== teamRead || owner !== manager || teamDirty || processingLogo || $('teFields').disabled) return;
  team = result.team;
  draft = { name: team?.name || '', emblem: { ...(team?.emblem || CSEmblem.auto(state.uid, state.name)) } };
  newLogo = undefined; $('teamPanel').hidden = false; $('teamWait').hidden = true; buildTeam(); whoBadge();
}
// header: the saved team emblem next to the manager name
function whoBadge() {
  $('tbClub').textContent = team?.name ? '' : '未设置';
}
function optButton(content, selected, fn, cls) {
  const b = el('button', cls + (selected ? ' selected' : '')); b.type = 'button'; b.append(content); b.addEventListener('click', fn); return b;
}
function buildTeam() {
  const e = draft.emblem;
  $('teName').value = draft.name; $('teText').value = e.text || '';
  const shapes = $('teShapes'); shapes.replaceChildren();
  CSEmblem.SHAPES.forEach(([label], i) => { const b = optButton(CSEmblem.svg({ ...e, shape: i, text: '' }, 34), e.shape === i, () => { teamDirty = true; e.shape = i; buildTeam(); }, 'opt'); b.title = label; shapes.append(b); });
  const icons = $('teIcons'); icons.replaceChildren();
  CSEmblem.ICONS.forEach(([label], i) => { const b = optButton(CSEmblem.svg({ ...e, icon: i, text: '' }, 34), e.icon === i, () => { teamDirty = true; e.icon = i; buildTeam(); }, 'opt'); b.title = label; icons.append(b); });
  for (const [id, key] of [['teC1', 'c1'], ['teC2', 'c2']]) {
    const box = $(id); box.replaceChildren();
    for (const c of CSEmblem.COLORS) { const b = optButton('', e[key] === c, () => { teamDirty = true; e[key] = c; buildTeam(); }, 'swatch'); b.style.background = c; b.title = c; box.append(b); }
  }
  preview();
}
function currentLogo() { return newLogo === undefined ? team?.logo || null : newLogo || null; }
function preview() {
  const host = $('tePreview'); host.replaceChildren();
  const logo = currentLogo();
  host.append(CSEmblem.render(logo ? { logo, emblem: draft.emblem } : { emblem: draft.emblem }, state.uid, state.name, 128));
  $('teNameShow').textContent = draft.name || state.name;
  $('teHint').textContent = logo ? '当前使用上传的图片' : '当前使用预设图案';
  $('teClearLogo').hidden = !logo;
}
function readPhoto(blob, method) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(reader.result);
    reader.onerror = () => reject(new Error('读取照片失败，请重新选择。'));
    reader[method](blob);
  });
}
function decodeHeif(file) {
  return new Promise((resolve, reject) => {
    const worker = new Worker('/cs-league/map3d/vendor/libheif-1.23.5/logo-worker.js?v=1');
    function finish(error, pixels) {
      clearTimeout(timer); worker.terminate();
      if (error) reject(new Error(error)); else resolve(pixels);
    }
    const timer = setTimeout(() => finish('这张照片处理超时，请换一张较小的照片。'), 60000);
    worker.onerror = () => finish('照片解码器加载失败，请刷新后重试。');
    worker.onmessage = ({ data }) => finish(data.error, data.pixels);
    worker.postMessage(file);
  });
}
async function shrink(file) {
  if (!file.size) throw new Error('选中的文件是空的。');
  if (file.size > 60 * 1024 * 1024) throw new Error('原图超过 60 MB，请换一张较小的照片。');
  const header = new Uint8Array(await readPhoto(file.slice(0, 128), 'readAsArrayBuffer'));
  const signature = String.fromCharCode(...header);
  const heif = signature.slice(4, 8) === 'ftyp' && /heic|heix|hevc|hevx|heim|heis|mif1|msf1|avif|avis/.test(signature.slice(8));
  const cv = document.createElement('canvas'); cv.width = cv.height = 128;
  const ctx = cv.getContext('2d');
  if (!ctx) throw new Error('当前浏览器无法处理图片，请在系统浏览器中打开。');
  function draw(image, width, height) {
    if (!width || !height) throw new Error('图片尺寸无效。');
    const side = Math.min(width, height);
    ctx.imageSmoothingEnabled = true; ctx.imageSmoothingQuality = 'high';
    ctx.drawImage(image, (width - side) / 2, (height - side) / 2, side, side, 0, 0, 128, 128);
  }
  let drawn = false;
  if (window.createImageBitmap) {
    let bitmap;
    try { bitmap = await createImageBitmap(file, { imageOrientation: 'from-image' }); draw(bitmap, bitmap.width, bitmap.height); drawn = true; }
    catch { /* Use the image element on phones without bitmap decoding for this format. */ }
    finally { if (bitmap && bitmap.close) bitmap.close(); }
  }
  if (!drawn) {
    try {
      const image = new Image();
      const url = await readPhoto(file, 'readAsDataURL');
      await new Promise((resolve, reject) => { image.onload = resolve; image.onerror = reject; image.src = url; });
      draw(image, image.naturalWidth, image.naturalHeight);
    } catch {
      if (!heif) throw new Error('无法读取这张图片，请选择有效的照片或截图。');
      const pixels = await decodeHeif(file);
      const frame = ctx.createImageData(128, 128);
      frame.data.set(pixels); ctx.putImageData(frame, 0, 0);
    }
  }
  let out = cv.toDataURL('image/png');
  if (out.length > 87000) out = cv.toDataURL('image/webp', 0.88);
  if (out.length > 87000) out = cv.toDataURL('image/jpeg', 0.86);
  if (!/^data:image\/(png|jpeg|webp);base64,/.test(out) || out.length > 87000) throw new Error('生成队徽失败，请重新选择照片。');
  return out;
}
function teamNote(text, pending) { const m = $('teMsg'); m.textContent = text; m.classList.toggle('pending', !!pending); }
$('teName').addEventListener('input', () => { teamDirty = true; draft.name = $('teName').value; preview(); });
$('teText').addEventListener('input', () => { teamDirty = true; draft.emblem.text = $('teText').value.replace(/[^0-9A-Za-z]/g, '').slice(0, 3).toUpperCase(); $('teText').value = draft.emblem.text; preview(); });
function setProcessing(value) {
  processingLogo = value;
  $('teSave').disabled = $('teBrowse').disabled = $('teFile').disabled = value;
}
async function selectLogo(event) {
  const input = event.currentTarget, file = input.files[0]; input.value = '';
  if (!file || !draft) return;
  const job = ++logoJob, owner = manager;
  ++teamRead; setProcessing(true); teamNote('正在处理图片…');
  try {
    const logo = await shrink(file);
    if (job !== logoJob || owner !== manager) return;
    teamDirty = true; newLogo = logo; preview(); teamNote('队徽已就绪，点“保存战队资料”生效。', true);
  } catch (e) { if (job === logoJob && owner === manager) { toast(e.message); teamNote(e.message); } }
  finally { if (job === logoJob && owner === manager) setProcessing(false); }
}
$('teFile').addEventListener('change', selectLogo);
$('teBrowse').addEventListener('change', selectLogo);
$('teClearLogo').addEventListener('click', () => {
  ++logoJob; ++teamRead; setProcessing(false); teamDirty = true; newLogo = ''; preview(); teamNote('队徽已移除，点“保存战队资料”生效。', true);
});
$('teSave').addEventListener('click', async () => {
  if (busy || !draft || processingLogo || teamOwner !== manager) return;
  const owner = manager, body = { name: draft.name.trim(), emblem: draft.emblem };
  if (newLogo !== undefined) body.logo = newLogo;
  ++teamRead; busy = true; $('teFields').disabled = true; teamNote('正在保存…');
  try {
    const r = await call('/cs-league/gacha/' + gid + '/team', body);
    if (owner !== manager) return;
    team = r.team; teamDirty = false; newLogo = undefined; preview(); whoBadge(); toast(r.message || '已保存'); teamNote('已保存。');
    if (currentPage === 'club') academyModule?.sync('club');
  } catch (e) {
    if (owner !== manager) return;
    if (e.login) showLogin(e.message); else { toast(e.message); teamNote(e.message, teamDirty); }
  } finally { busy = false; if (owner === manager) $('teFields').disabled = false; }
});

// ===== 开包特效 pullFx: weapon-case style opening =====

// case drops in and rattles with neutral lighting -> latches pop, lid opens, light beam ->

// one roulette strip per card (up to 10) spins and decelerates onto the drawn card under the centre marker, with

// rarity-coloured tiles and ticking -> S / L landings flash, shake, play a sting and get a banner -> result cards.

// 跳过 / Esc / tap on the backdrop: everything lands at once.  prefers-reduced-motion: no rolling, results at once.

// The draw itself is already done (draw() got r.state); this only shows it.

const PFX_RANK = 'LSABC';
const PFX_RARE_PASS_CHANCE = 0.05;
const PFX_NEAR_MISS_CHANCE = 0.05;
const PFX_UNKNOWN_FILLER = { tier: 'C', name: '', photo: '/cs-league/static/silhouette.svg' };

const PFX_RAR = { L: '#e4ae39', S: '#ff5a2b', A: '#8847ff', B: '#4b69ff', C: '#b0c3d9' };

const PFX_COL = {

  L: ['#fff3c4', '#f7e7a1', '#e9c46a', '#e4ae39', '#b8862b'],

  S: ['#fff1d6', '#ffb020', '#ff7b1c', '#ff5a2b'],

  A: ['#efe2ff', '#b26cff', '#8847ff'],

  B: ['#d9ecff', '#7fa2ff', '#4b69ff'],

  C: ['#e1e6ee', '#b0c3d9'],

};

const pfx = { on: false, pool: null };

const pfxRank = c => { const i = PFX_RANK.indexOf(c.tier); return i < 0 ? 9 : i; };

function pfxBest(cards) { return cards.reduce((b, c) => pfxRank(c) < PFX_RANK.indexOf(b) ? c.tier : b, 'C'); }

function pfxFace(c) {   // same markup as showCards

  const card = el('article', 'card tier-' + c.tier);

  const img = el('img'); img.src = c.photo; img.alt = c.name; img.referrerPolicy = 'no-referrer';

  img.addEventListener('error', () => { img.src = '/cs-league/static/silhouette.svg'; }, { once: true });

  const top = el('div', 'card-top'); top.append(el('b', 'badge', label(c)), c.new ? el('span', 'new', 'NEW') : el('span', 'qty', '×' + c.qty));

  card.append(top, img, el('strong', '', c.name), el('small', '', c.team || '—'));

  return card;

}

// card pool for the strip fillers (public /cs-league/cards, browser-cached); falls back to the drawn cards

function pfxPool() {

  if (!pfx.pool) pfx.pool = fetch('/cs-league/cards?pool=1').then(r => r.ok ? r.json() : { cards: [] })

    .then(j => (j.cards || []).filter(c => c.draw).map(c => ({ id: c.id, name: c.name, photo: c.photo, tier: c.tier, country: c.country, pos: c.pos, team: c.team })))

    .catch(() => []);

  return pfx.pool;

}



// ---- sound: tiny WebAudio blips (no files); toggle remembered per browser

const pfxSnd = { ctx: null, on: (() => { try { return localStorage.getItem('cs-draw-sound') !== '0'; } catch (e) { return true; } })(), last: 0 };

function pfxAc() {

  if (!pfxSnd.on) return null;

  try { pfxSnd.ctx = pfxSnd.ctx || new (window.AudioContext || window.webkitAudioContext)(); if (pfxSnd.ctx.state === 'suspended') pfxSnd.ctx.resume(); return pfxSnd.ctx; }

  catch (e) { return null; }

}

function pfxTone(freq, at, len, type, vol) {

  const a = pfxAc(); if (!a) return;

  const t = a.currentTime + at, o = a.createOscillator(), g = a.createGain();

  o.type = type; o.frequency.setValueAtTime(freq, t);

  g.gain.setValueAtTime(0.0001, t); g.gain.exponentialRampToValueAtTime(vol, t + 0.008); g.gain.exponentialRampToValueAtTime(0.0001, t + len);

  o.connect(g); g.connect(a.destination); o.start(t); o.stop(t + len + 0.02);

}

function pfxTick() { const now = performance.now(); if (now - pfxSnd.last < 28) return; pfxSnd.last = now; pfxTone(2300 + Math.random() * 300, 0, 0.035, 'square', 0.02); }

function pfxThud() { pfxTone(110, 0, 0.25, 'sine', 0.22); pfxTone(70, 0.02, 0.35, 'sine', 0.18); pfxTone(900, 0, 0.06, 'square', 0.03); }

function pfxSting(t) {

  const seq = { L: [523, 659, 784, 1047, 1319, 1568], S: [587, 740, 880, 1175], A: [523, 659, 784], B: [494, 659], C: [440] }[t] || [440];

  seq.forEach((f, i) => { pfxTone(f, i * 0.075, 0.5, 'triangle', t === 'L' || t === 'S' ? 0.09 : 0.05); if (t === 'L') pfxTone(f * 2, i * 0.075 + 0.03, 0.35, 'sine', 0.03); });

}



function pfxParticles(canvas) {

  const ctx = canvas.getContext('2d'), dpr = Math.min(2, window.devicePixelRatio || 1), MAX = innerWidth < 700 ? 600 : 1400;

  let parts = [], raf = 0;

  const size = () => { canvas.width = innerWidth * dpr; canvas.height = innerHeight * dpr; };

  size(); addEventListener('resize', size);

  const go = () => { if (!raf) raf = requestAnimationFrame(tick); };

  const add = p => { if (parts.length < MAX) parts.push(p); };

  function burst(x, y, cols, n, speed, up = 0.25) {

    for (let i = 0; i < n; i++) {

      const a = Math.random() * Math.PI * 2, s = (0.25 + Math.random()) * speed;

      add({ x, y, vx: Math.cos(a) * s, vy: Math.sin(a) * s - speed * up, g: 0.13, life: 1, decay: 0.009 + Math.random() * 0.02,

            r: 1 + Math.random() * 2.6, c: cols[i % cols.length], spark: Math.random() < 0.6 });

    }

    go();

  }

  function fountain(x, y, cols, n) {   // straight up out of the case

    for (let i = 0; i < n; i++) add({ x: x + (Math.random() - 0.5) * 60, y, vx: (Math.random() - 0.5) * 4, vy: -6 - Math.random() * 9, g: 0.16, life: 1,

                                      decay: 0.008 + Math.random() * 0.012, r: 1 + Math.random() * 2.4, c: cols[i % cols.length], spark: true });

    go();

  }

  function ring(x, y, color, max) { add({ ring: true, x, y, r: 10, max, life: 1, decay: 0.03, c: color }); go(); }

  function rain(cols, n) {

    for (let i = 0; i < n; i++) add({ x: Math.random() * innerWidth, y: -10 - Math.random() * innerHeight * 0.6, vx: (Math.random() - 0.5) * 1.4,

                                      vy: 1.5 + Math.random() * 3, g: 0.025, life: 1, decay: 0.0035 + Math.random() * 0.005, r: 1.2 + Math.random() * 2.8,

                                      c: cols[i % cols.length], spark: true });

    go();

  }

  function tick() {

    ctx.setTransform(dpr, 0, 0, dpr, 0, 0); ctx.clearRect(0, 0, innerWidth, innerHeight); ctx.globalCompositeOperation = 'lighter';

    parts = parts.filter(p => p.life > 0);

    for (const p of parts) {

      p.life -= p.decay; ctx.globalAlpha = Math.max(0, p.life);

      if (p.ring) { p.r += (p.max - p.r) * 0.12; ctx.strokeStyle = p.c; ctx.lineWidth = 3 * p.life + 0.5; ctx.beginPath(); ctx.arc(p.x, p.y, p.r, 0, Math.PI * 2); ctx.stroke(); continue; }

      p.vx *= 0.985; p.vy = p.vy * 0.985 + p.g; p.x += p.vx; p.y += p.vy;

      if (p.spark) { ctx.strokeStyle = p.c; ctx.lineWidth = p.r * 0.7; ctx.lineCap = 'round'; ctx.beginPath(); ctx.moveTo(p.x, p.y); ctx.lineTo(p.x - p.vx * 2.6, p.y - p.vy * 2.6); ctx.stroke(); }

      else { ctx.fillStyle = p.c; ctx.beginPath(); ctx.arc(p.x, p.y, p.r, 0, Math.PI * 2); ctx.fill(); }

    }

    ctx.globalAlpha = 1; raf = parts.length ? requestAnimationFrame(tick) : 0;

    if (!raf) ctx.clearRect(0, 0, innerWidth, innerHeight);

  }

  return { burst, fountain, ring, rain, stop() { parts = []; cancelAnimationFrame(raf); raf = 0; removeEventListener('resize', size); } };

}



function pfxTile(c, won) {   // a roulette tile: photo over a rarity glow, rarity bar, name

  const t = el('div', 'rl-item r-' + c.tier + (won ? ' win' : ''));
  if (c.tier === 'L') {
    t.append(el('b', 'rl-mystery', '?'), el('i', 'rl-bar'));
    return t;
  }

  const img = el('img'); img.src = c.photo; img.alt = ''; img.loading = 'eager'; img.decoding = 'async'; img.referrerPolicy = 'no-referrer';

  img.addEventListener('error', () => { img.src = '/cs-league/static/silhouette.svg'; }, { once: true });

  t.append(img, el('b', 'rl-name', c.name), el('i', 'rl-bar'));

  return t;

}

// filler deck: a few pool cards per tier plus the player's own cards (photos the browser already holds), so a

// pull loads at most ~12 new portraits

function pfxDeck(pool, drawn) {

  const pick = (arr, k) => arr.slice().sort(() => Math.random() - 0.5).slice(0, k);

  const own = (typeof state !== 'undefined' && state && state.cards ? state.cards : []).map(c => ({ name: c.name, photo: c.photo, tier: c.tier }));

  const deck = {};

  for (const [t, k] of [['L', 2], ['S', 3], ['A', 4], ['B', 5], ['C', 5]]) deck[t] = pick(pool.filter(c => c.tier === t), k).concat(pick(own.filter(c => c.tier === t), 4));

  for (const c of drawn) (deck[c.tier] = deck[c.tier] || []).push(c);

  return deck;

}

function pfxFiller(deck, avoid) {
  // Preserve the original relative weights of the three ordinary tiers.  Never the strip's own winner: without the
  // pool (slow network) the deck may hold little more than the drawn cards, and the strip showed only the winner.
  const roll = Math.random() * 96;
  const want = roll < 12 ? 'A' : roll < 44 ? 'B' : 'C';
  const usable = t => (deck[t] || []).filter(c => !avoid || c.name !== avoid.name);
  const tier = usable(want).length ? want : ['C', 'B', 'A'].find(t => usable(t).length);
  if (!tier) return PFX_UNKNOWN_FILLER;
  const list = usable(tier);
  return list[Math.floor(Math.random() * list.length)];
}

function pfxStrip(deck, winner, at, length) {
  const items = [];
  // Only tiles before the winner cross the marker. Decide once for this strip.
  const passAt = Math.random() < PFX_RARE_PASS_CHANCE ? at - 1 - Math.floor(Math.random() * 3) : -1;
  const insertNext = passAt < 0 && pfxRank(winner) > 1 && Math.random() < PFX_NEAR_MISS_CHANCE;
  for (let k = 0; k < length; k++) {
    if (k === at) {
      items.push(winner);
    } else if (k === passAt || (insertNext && k === at + 1)) {
      const rare = (deck.S || []).concat(deck.L || []).filter(c => c.name !== winner.name);
      // Legend tiles already render anonymously as '?' while the catalog loads.
      items.push(rare.length ? rare[Math.floor(Math.random() * rare.length)] : { tier: 'L' });
    } else {
      let card = pfxFiller(deck, winner);
      for (let tries = 0; tries < 4 && items.length && card.name === items[k - 1].name; tries++) card = pfxFiller(deck, winner);
      items.push(card);
    }
  }
  return items;
}



async function pullFx(cards, {resume=false} = {}) {

  if (!cards || !cards.length || pfx.on) return;

  const best = pfxBest(cards), reduced = window.matchMedia && matchMedia('(prefers-reduced-motion: reduce)').matches;

  pfx.on = true;

  const poolP = pfxPool();

  const root = el('div', 'pfx');   // neutral until a strip lands: the case and its light give nothing away

  root.setAttribute('role', 'dialog'); root.setAttribute('aria-modal', 'true'); root.setAttribute('aria-label', '抽卡结果');

  const canvas = el('canvas', 'pfx-canvas'), flash = el('div', 'pfx-flash'), stage = el('div', 'pfx-stage'), banner = el('div', 'pfx-banner');

  const bar = el('div', 'pfx-bar'), skip = el('button', 'pfx-btn', '跳过'), done = el('button', 'pfx-btn primary', '收下 ×' + cards.length);

  const snd = el('button', 'pfx-snd'); snd.type = skip.type = done.type = 'button';

  const sndLabel = () => { snd.textContent = pfxSnd.on ? '音效 开' : '音效 关'; snd.setAttribute('aria-pressed', String(pfxSnd.on)); };

  sndLabel(); snd.onclick = e => { e.stopPropagation(); pfxSnd.on = !pfxSnd.on; try { localStorage.setItem('cs-draw-sound', pfxSnd.on ? '1' : '0'); } catch (x) {} sndLabel(); };

  done.hidden = true; bar.append(skip, done);

  root.append(canvas, flash, stage, banner, bar, snd); $('drawSurface').append(root); document.body.classList.add('pfx-lock');

  let fx;

  let fast = reduced, closed = false;

  const skipNow = [];

  let finishWait, openMystery;
  const wait = ms => new Promise(resolve => {
    const done = () => { clearTimeout(timer); finishWait = null; resolve(); };
    const timer = setTimeout(done, fast ? Math.min(ms, 30) : ms);
    finishWait = done;
  });
  const speed = () => { if (fast) return; fast = true; finishWait?.(); skipNow.splice(0).forEach(f => f()); };

  function close() {

    if (closed) return; closed = true; speed(); finishWait?.(); openMystery?.(); fx?.stop(); pfx.closeDraw = null; document.removeEventListener('keydown', key);

    root.classList.add('out'); setTimeout(() => root.remove(), 240);

    document.body.classList.remove('pfx-lock'); pfx.on = false;

    const t = $('resultTitle'); if (t) requestAnimationFrame(() => t.scrollIntoView({ behavior: 'smooth', block: 'start' }));

  }

  function key(e) {

    if (e.key === 'Escape') { e.preventDefault(); if (!done.hidden) close(); else if (!skip.hidden) speed(); }

    else if ((e.key === 'Enter' || e.key === ' ') && !done.hidden && document.activeElement === done) { e.preventDefault(); close(); }

  }

  document.addEventListener('keydown', key);

  pfx.closeDraw = close;

  fx = reduced ? { burst() {}, fountain() {}, ring() {}, rain() {}, stop() {} } : pfxParticles(canvas);

  skip.onclick = speed; done.onclick = close;

  root.addEventListener('click', e => { if (skip.hidden || !done.hidden) return; if (!e.target.closest('.pfx-bar,.pfx-snd')) speed(); });

  function flashOn(t, ms = 150) { flash.className = 'pfx-flash on f-' + t; setTimeout(() => { flash.className = 'pfx-flash'; }, ms); }

  function quake() { root.classList.remove('quake'); void root.offsetWidth; root.classList.add('quake'); }

  let bannerT = 0;

  function showBanner(c) {

    const t = c.tier;

    banner.replaceChildren(el('i', 'pfx-banner-band'), el('b', '', 'S 级出货'), el('span', '', c.name + (c.team ? ' · ' + c.team : '')));

    banner.className = 'pfx-banner b-' + t; void banner.offsetWidth; banner.classList.add('on');

    clearTimeout(bannerT); bannerT = setTimeout(() => banner.classList.remove('on'), 1900);

  }



  // 1. the case

  if (!reduced && !resume) {
    const kase = el('div', 'pfx-case dropping');

    const emb = el('div', 'pfx-emb');
    emb.append(el('i', 'pfx-hex'), el('b', '', 'SCOUTING CASE'), el('small', '', 'CS2 FANTASY CLUB · ×' + cards.length));
    kase.append(el('i', 'pfx-beam'), el('div', 'pfx-lid'), el('div', 'pfx-body'), el('i', 'pfx-seam'),
                el('i', 'pfx-latch l'), el('i', 'pfx-latch r'), emb, el('i', 'pfx-haz l'), el('i', 'pfx-haz r'));

    stage.append(kase);
    await wait(550);
    if (closed) return;
    kase.classList.replace('dropping','shake');

    await wait(1100);

    if (closed) return;
    kase.classList.replace('shake','unlatch'); pfxThud();

    await wait(260);

    if (closed) return;
    kase.classList.add('open'); flashOn('C', 120);

    const kr = kase.getBoundingClientRect();

    fx.fountain(kr.left + kr.width / 2, kr.top + kr.height * 0.3, ['#ffffff', '#d9ecff', '#ffd34d', '#b0c3d9'], 120);

    await wait(650);
    kase.remove();
  }
  if (closed) return;



  // 2. roulette strips: one per card for the 10 best (best last), the rest summed up below

  const pool = await Promise.race([poolP, new Promise(r => setTimeout(() => r([]), 1500))]);
  if (closed) return;

  const shown = cards.length > 10 ? cards.slice().sort((a, b) => pfxRank(a) - pfxRank(b)).slice(0, 10).reverse() : cards;

  const n = shown.length, single = n === 1;

  const wrap = el('div', 'pfx-rolls' + (single ? ' single' : ''));

  const avail = stage.clientHeight - 30;

  // tile height: a single strip shows ~4 tiles on a phone and ~6 on a desktop; stacked strips share the height

  wrap.style.setProperty('--rh', (single ? Math.max(130, Math.min(215, avail * 0.5, innerWidth * 0.34)) : Math.max(46, Math.min(104, avail / n - 6))) + 'px');

  stage.append(wrap);

  let sum = null;

  if (cards.length > n) {

    sum = el('p', 'pfx-sum'); const cnt = {};

    for (const c of cards) cnt[c.tier] = (cnt[c.tier] || 0) + 1;

    sum.append(el('span', '', `共 ${cards.length} 张，展示最好的 ${n} 张：`));

    for (const t of PFX_RANK) if (cnt[t]) sum.append(el('b', 'pfx-chip t-' + t, (t === 'L' ? '传说' : t) + ' ×' + cnt[t]));

  }

  const deck = pfxDeck(pool, cards);

  // Fill the right side even if a narrow viewport expands while the strip is rolling.
  const stageWidth = parseFloat(getComputedStyle(stage).maxWidth) || wrap.clientWidth;
  const tileW = parseFloat(getComputedStyle(wrap).getPropertyValue('--rh')) * (single ? 0.8 : 1) + 4;
  const tailCount = Math.ceil(stageWidth / 2 / tileW) + 3;
  const rows = shown.map((c, i) => {

    const row = el('div', 'rl-row'), track = el('div', 'rl-track centered');

    track.setAttribute('aria-hidden', 'true');

    const at = (single ? 48 : 38) + Math.floor(Math.random() * 3);
    const items = pfxStrip(deck, c, at, at + 1 + tailCount);

    // Equal-width wings keep the actual winner under the marker at rest, even after a resize.
    const before = el('div', 'rl-before'), after = el('div', 'rl-after');
    const win = pfxTile(items[at], true);
    items.slice(0, at).forEach(it => before.append(pfxTile(it, false)));
    items.slice(at + 1).forEach(it => after.append(pfxTile(it, false)));
    track.append(before, win, after);

    row.append(track, el('i', 'rl-marker'));

    wrap.append(row);

    return { row, track, before, win, c, i };

  });

  // Start with filler cards in view before the first paint, including during the row entrance.
  for (const o of rows) o.track.style.transform = `translate3d(${-o.before.firstElementChild.offsetLeft}px,0,0)`;

  await wait(reduced ? 0 : 120);
  if (closed) return;



  let shownBest = 9;

  function land(o) {

    const t = o.c.tier, win = o.win;

    if (pfxRank(o.c) < shownBest) { shownBest = pfxRank(o.c); root.classList.remove('pfx-L', 'pfx-S', 'pfx-A', 'pfx-B'); root.classList.add('pfx-' + t); }   // the room takes the colour of the best card so far

    o.row.classList.add('done', 'r-' + t); win.classList.add('landed');

    if (t === 'L') return;   // the manager opens the gold question mark after the reel stops
    pfxSting(t);

    const r = win.getBoundingClientRect(), x = r.left + r.width / 2, y = r.top + r.height / 2;

    fx.burst(x, y, PFX_COL[t] || PFX_COL.C, { L: 140, S: 110, A: 45, B: 16, C: 8 }[t] || 8, t === 'S' ? 9 : 5);

    if (t === 'S') {

      fx.ring(x, y, PFX_COL[t][1], Math.max(innerWidth, innerHeight) * 0.5); flashOn(t); quake(); showBanner(o.c);

    }

  }

  function roll(o, dur) {

    const first = o.before.firstElementChild;
    const travel = -first.offsetLeft;
    const step = first.nextElementSibling.offsetLeft - first.offsetLeft;
    const tr = 'translate3d(0,0,0)';

    return new Promise(resolve => {

      let ended = false;

      const end = () => { if (ended) return; ended = true; o.track.style.transition = 'none'; o.track.style.transform = tr; resolve(); };

      if (reduced) { end(); return; }

      o.track.style.transition = `transform ${dur}ms cubic-bezier(.1,.75,.12,1)`;

      requestAnimationFrame(() => { o.track.style.transform = tr; });

      o.track.addEventListener('transitionend', end, { once: true });

      setTimeout(end, dur + 200);

      skipNow.push(() => {   // land within a quarter second from wherever the strip is

        const now = getComputedStyle(o.track).transform;

        o.track.style.transition = 'none'; o.track.style.transform = now; void o.track.offsetWidth;

        o.track.style.transition = 'transform .28s cubic-bezier(.2,.8,.2,1)'; o.track.style.transform = tr;

      });

      let lastIdx = -1;

      const tickLoop = () => {   // tick when a tile edge passes the marker (lead strip only)

        if (ended || closed) return;

        const m = new DOMMatrixReadOnly(getComputedStyle(o.track).transform), idx = Math.floor((travel - m.m41 + o.row.clientWidth / 2) / step);

        if (idx !== lastIdx) { lastIdx = idx; pfxTick(); }

        requestAnimationFrame(tickLoop);

      };

      if (o.i === n - 1) requestAnimationFrame(tickLoop);

    });

  }

  const base = single ? 7200 : 5200, gapMs = single ? 0 : Math.min(380, 3000 / n);   // CS-like: a long, slow run-out

  let bigSeen = 0;

  await Promise.all(rows.map(async o => {

    await roll(o, fast ? 300 : base + o.i * gapMs);

    if (closed) return;

    const big = o.c.tier === 'S';

    if (big) { await new Promise(r => setTimeout(r, bigSeen++ * (fast ? 60 : 700))); }
    if (closed) return;   // stagger the fanfares

    land(o);

  }));

  if (closed) return;

  await wait(best === 'L' ? 250 : best === 'S' ? 1300 : 600);

  if (closed) return;



  // 3. results: strips make way for the cards

  wrap.classList.add('away');

  await wait(reduced ? 0 : 260);
  if (closed) return;

  wrap.remove();

  // Include any legends beyond the ten visible roulette rows.
  const legends = cards.filter(c => c.tier === 'L');
  async function revealLegend(c, index) {
    clearTimeout(bannerT);
    banner.classList.remove('on');
    const scene = el('div', 'pfx-legend-scene');
    const seal = el('button', 'pfx-legend-open', '?');
    seal.type = 'button';
    seal.setAttribute('aria-label', '揭晓传说选手');
    const hint = legends.length > 1 ? `点击揭晓 · ${index + 1}/${legends.length}` : '点击揭晓';
    scene.append(seal, el('span', 'pfx-legend-hint', hint));
    stage.replaceChildren(scene);
    skip.hidden = true;
    seal.focus({ preventScroll: true });
    await new Promise(resolve => {
      openMystery = resolve;
      seal.onclick = event => { event.stopPropagation(); resolve(); };
    });
    openMystery = null;
    if (closed) return;

    fast = false;   // skipping the reel should still leave time to read each clue
    skip.hidden = false;
    skip.focus({ preventScroll: true });
    const clue = el('div', 'pfx-legend-clue');
    clue.setAttribute('role', 'status');
    scene.replaceChildren(clue);
    const catalog = pool.find(p => p.id === c.pid);
    const pos = c.pos || catalog?.pos;
    for (const [heading, value] of [
      ['国籍', c.country || catalog?.country || '未知'],
      ['战队', c.team || catalog?.team || '自由选手'],
      ['位置', POS_ZH[pos] || pos || '未知'],
    ]) {
      clue.replaceChildren(el('small', '', heading), el('strong', '', value));
      await wait(1150);
      if (closed) return;
    }

    const face = el('div', 'pfx-card r-L pfx-legend-portrait');
    face.append(pfxFace(c));
    scene.replaceChildren(face);
    if (!reduced) {
      flashOn('L', 210);
      fx.ring(innerWidth / 2, innerHeight * .45, PFX_COL.L[1], Math.max(innerWidth, innerHeight) * .54);
      fx.rain(PFX_COL.L, 90);
    }
    pfxSting('L');
    await wait(1900);
    scene.remove();
  }
  for (const [index, card] of legends.entries()) {
    await revealLegend(card, index);
    if (closed) return;
  }

  const grid = el('div', 'pfx-grid n' + n), col = el('div', 'pfx-col');

  shown.forEach((c, i) => { const s = el('div', 'pfx-card r-' + c.tier); s.style.animationDelay = (i * 0.05) + 's'; s.append(pfxFace(c)); grid.append(s); });

  col.append(grid); if (sum) col.append(sum);

  stage.append(col);

  skip.hidden = true; done.hidden = false; done.focus({ preventScroll: true });

}


// ===== 汰换合同特效 tradeFx (2026-11-20) =====
// contract sheet drops in -> input cards dealt into its slots -> signature writes itself, the seal slams down ->
// the cards are drawn into a core glowing in the input tier's colour, which turns to the next tier's -> flash, burst,
// the new card(s) flip in.  Reuses the 开包特效 overlay, particles and sounds.  跳过 / Esc / tap: straight to the end.
function tfxHum(dur) {   // rising hum while the cards fuse
  const a = pfxAc(); if (!a) return;
  const t = a.currentTime, o = a.createOscillator(), g = a.createGain();
  o.type = 'triangle'; o.frequency.setValueAtTime(110, t); o.frequency.exponentialRampToValueAtTime(520, t + dur);
  g.gain.setValueAtTime(0.0001, t); g.gain.exponentialRampToValueAtTime(0.06, t + dur * 0.85); g.gain.exponentialRampToValueAtTime(0.0001, t + dur + 0.12);
  o.connect(g); g.connect(a.destination); o.start(t); o.stop(t + dur + 0.2);
}
function tfxChip(c) {
  const chip = el('div', 'tfx-chip');
  const img = el('img'); img.src = c.photo; img.alt = ''; img.decoding = 'async'; img.referrerPolicy = 'no-referrer';
  img.addEventListener('error', () => { img.src = '/cs-league/static/silhouette.svg'; }, { once: true });
  chip.append(img, el('b', '', c.name), el('i'));
  return chip;
}
function tfxSign() {   // a scribbled signature, drawn with stroke-dashoffset (pathLength 1)
  const NS = 'http://www.w3.org/2000/svg', svg = document.createElementNS(NS, 'svg'), p = document.createElementNS(NS, 'path');
  svg.setAttribute('viewBox', '0 0 240 46'); svg.setAttribute('aria-hidden', 'true');
  p.setAttribute('pathLength', '1');
  p.setAttribute('d', 'M6 32 C14 8 30 4 30 22 S22 42 36 30 S52 6 58 20 S60 38 72 28 C80 20 84 14 90 22 S96 38 106 26 S122 8 128 22 ' +
                      'C132 32 140 34 150 22 S168 10 172 24 C176 34 186 30 196 20 M120 38 C150 34 196 31 234 28');
  svg.append(p); return svg;
}
async function tradeFx({ from, to, need, inputs, gains }) {
  if (pfx.on || !gains.length) return;
  pfx.on = true;
  const reduced = window.matchMedia && matchMedia('(prefers-reduced-motion: reduce)').matches, n = gains.length;
  const root = el('div', 'pfx tfx');
  root.setAttribute('role', 'dialog'); root.setAttribute('aria-modal', 'true'); root.setAttribute('aria-label', '汰换合同结果');
  root.style.setProperty('--f', PFX_RAR[from] || PFX_RAR.C); root.style.setProperty('--to', PFX_RAR[to] || PFX_RAR.B);
  const canvas = el('canvas', 'pfx-canvas'), flash = el('div', 'pfx-flash'), stage = el('div', 'pfx-stage tfx-stage');
  const bar = el('div', 'pfx-bar'), skip = el('button', 'pfx-btn', '跳过'), done = el('button', 'pfx-btn primary', '收下 ×' + n);
  const snd = el('button', 'pfx-snd'); snd.type = skip.type = done.type = 'button';
  const sndLabel = () => { snd.textContent = pfxSnd.on ? '音效 开' : '音效 关'; snd.setAttribute('aria-pressed', String(pfxSnd.on)); };
  sndLabel(); snd.onclick = e => { e.stopPropagation(); pfxSnd.on = !pfxSnd.on; try { localStorage.setItem('cs-draw-sound', pfxSnd.on ? '1' : '0'); } catch (x) {} sndLabel(); };
  done.hidden = true; bar.append(skip, done);
  root.append(canvas, flash, stage, bar, snd); $('drawSurface').append(root); document.body.classList.add('pfx-lock');
  const fx = reduced ? { burst() {}, fountain() {}, ring() {}, rain() {}, stop() {} } : pfxParticles(canvas);
  let fast = reduced, closed = false;
  if (fast) root.classList.add('fast');
  const wait = ms => new Promise(r => setTimeout(r, fast ? Math.min(ms, 20) : ms));
  const speed = () => { if (fast) return; fast = true; root.classList.add('fast'); };
  function close() {
    if (closed) return; closed = true; fx.stop(); document.removeEventListener('keydown', key);
    root.classList.add('out'); setTimeout(() => root.remove(), 240);
    document.body.classList.remove('pfx-lock'); pfx.on = false;
  }
  function key(e) {
    if (e.key === 'Escape') { e.preventDefault(); done.hidden ? speed() : close(); }
    else if ((e.key === 'Enter' || e.key === ' ') && !done.hidden && document.activeElement === done) { e.preventDefault(); close(); }
  }
  document.addEventListener('keydown', key);
  skip.onclick = speed; done.onclick = close;
  root.addEventListener('click', e => { if (!done.hidden) return; if (!e.target.closest('.pfx-bar,.pfx-snd')) speed(); });
  const centre = node => { const r = node.getBoundingClientRect(); return [r.left + r.width / 2, r.top + r.height / 2]; };

  // 1. the contract sheet and its slots
  const contracts = Math.max(1, Math.round(inputs.length / need) || n);
  const doc = el('div', 'tfx-doc'), head = el('div', 'tfx-head'), ttl = el('div');
  const h = el('h3'); h.append(document.createTextNode(`汰换合同 ${from} → `), el('em', '', to));
  ttl.append(el('small', '', 'TRADE-UP CONTRACT'), h);
  head.append(ttl, el('div', 'tfx-no', `No. ${Date.now().toString(36).toUpperCase().slice(-6)}\n${contracts > 1 ? contracts + ' 份 · ' : ''}${inputs.length} 张 ${from} 档`));
  const slots = el('div', 'tfx-slots'), slotEls = [];
  for (let i = 0; i < Math.min(10, Math.max(need, 1)); i++) { const s = el('div', 'tfx-slot'); slotEls.push(s); slots.append(s); }
  const sign = el('div', 'tfx-sign'), stamp = el('div', 'tfx-stamp');
  sign.append(tfxSign(), el('small', '', '经理签字 · ' + (state.name || '')));
  stamp.append(el('b', '', '已签约'), el('small', '', 'TRADE-UP'));
  const foot = el('div', 'tfx-foot'); foot.append(sign, stamp);
  doc.append(head, slots, foot);
  const core = el('div', 'tfx-core'); core.append(el('i', 'tfx-rays'), el('i', 'tfx-ring'), el('i', 'tfx-ring r2'), el('i', 'tfx-orb'));
  stage.append(doc, core);
  await wait(420);

  // 2. deal the cards into the slots (more than 10 inputs: the last slot says how many more)
  const chips = [];
  for (let i = 0; i < slotEls.length && i < inputs.length && !closed; i++) {
    const chip = tfxChip(inputs[i]);
    if (i === slotEls.length - 1 && inputs.length > slotEls.length) chip.append(el('span', 'tfx-more', '+' + (inputs.length - slotEls.length + 1)));
    slotEls[i].append(chip); chips.push(chip);
    if (!fast) pfxTone(520 + i * 60, 0, 0.07, 'triangle', 0.045);
    await wait(105);
  }
  await wait(260);

  // 3. sign and seal
  if (closed) return;
  sign.classList.add('go');
  if (!fast) for (let i = 0; i < 12; i++) pfxTone(160 + Math.random() * 90, i * 0.065, 0.045, 'sawtooth', 0.012);
  await wait(860);
  stamp.classList.add('on');
  await wait(230);
  if (!fast) { pfxThud(); root.classList.remove('quake'); void root.offsetWidth; root.classList.add('quake'); const [x, y] = centre(stamp); fx.burst(x, y, ['#ffffff', PFX_RAR[to] || '#fff', '#c9d3e0'], 22, 4, 0.1); }
  await wait(520);

  // 4. fusion: cards drawn into the core, which turns from the input tier's colour to the next tier's
  if (closed) return;
  core.classList.add('on');
  const [cx, cy] = centre(core);
  if (!fast) tfxHum(1.9);
  chips.forEach((chip, i) => {
    const [x, y] = centre(chip);
    chip.style.setProperty('--dx', (cx - x) + 'px'); chip.style.setProperty('--dy', (cy - y) + 'px');
    chip.style.setProperty('--rot', ((Math.random() - 0.5) * 120) + 'deg'); chip.style.transitionDelay = (fast ? 0 : i * 0.05) + 's';
    chip.classList.add('suck');
    if (!fast) setTimeout(() => fx.burst(x, y, PFX_COL[from] || PFX_COL.C, 6, 2.4, 0), i * 50);
  });
  await wait(1000);   // the cards reach the core, then the empty sheet folds away
  doc.classList.add('fold');
  await wait(380);
  core.classList.add('shift');
  if (!fast) fx.ring(cx, cy, PFX_RAR[to] || '#fff', Math.min(innerWidth, innerHeight) * 0.45);
  await wait(1050);

  // 5. reveal
  if (closed) return;
  root.classList.add('pfx-' + to);
  flash.className = 'pfx-flash on f-' + to; setTimeout(() => { flash.className = 'pfx-flash'; }, 160);
  if (!fast) { pfxSting(to); fx.burst(cx, cy, PFX_COL[to] || PFX_COL.B, to === 'A' ? 90 : 50, 7); fx.ring(cx, cy, (PFX_COL[to] || PFX_COL.B)[1], Math.max(innerWidth, innerHeight) * 0.55); }
  core.classList.add('out'); doc.remove();
  const col = el('div', 'pfx-col tfx-res'), shown = gains.slice(0, 10);
  const title = el('div', 'tfx-title'); title.append(el('small', '', 'CONTRACT FULFILLED · 汰换获得'), el('b', '', n > 1 ? `${n} 张 ${to} 档卡` : `${label(gains[0])} ${gains[0].name}`));
  const grid = el('div', 'pfx-grid n' + Math.min(5, shown.length));
  shown.forEach((c, i) => { const s = el('div', 'pfx-card r-' + c.tier); s.style.animationDelay = (fast ? 0 : i * 0.09) + 's'; s.append(pfxFace(c)); grid.append(s); });
  col.append(title, grid);
  if (n > shown.length) col.append(el('p', 'pfx-sum', `共 ${n} 张，展示前 ${shown.length} 张。`));
  stage.append(col);
  await wait(reduced ? 0 : 450);
  core.remove();
  skip.hidden = true; done.hidden = false; done.focus({ preventScroll: true });
}

export { $, ask, btn, call, cash, el, fmt, gid, groupToken, label, lineupKey, manager, mcall, moneyOk, nonce, portrait, refreshState, ROLE_ZH, showLogin, store, toast };
