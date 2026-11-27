import { $, ask, btn, call, cash, confirmDuplicateDecompose, el, gid, label, lineupKey, manager, nonce, portrait, refreshState, ROLE_ZH, showLogin, store, toast } from './draw.js';

const academy = (() => {
  const toggle = $('teamSwitch'), status = $('academyStatus');
  if (!toggle) return;
  const screens = { lineup: $('academyLineup'), vault: $('academyVault') };
  const nameForm = $('academyNameForm'), nameInput = $('academyName'), nameStatus = $('academyNameStatus');
  const buttons = [...toggle.querySelectorAll('[data-squad]')];
  const settings = 'cs-draw-squad:' + gid;
  const initial = new URLSearchParams(location.search).get('team') || store.get(settings);
  let squad = initial === 'academy' ? 'academy' : 'main';
  let pane, data, draft, selectedRole, pending, vaultSource = 'academy', tier = '';
  let owner = manager;
  let rebuildTimer, rebuildReadyAt = 0;
  const order = 'LSABC';
  const endpoint = '/cs-league/gacha/' + gid + '/';
  const stamp = ts => new Date(ts * 1000).toLocaleString('zh-CN', {
    timeZone: 'Asia/Shanghai', month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit', hour12: false
  });
  const describe = c => c.name + ' #' + c.id;
  const cardLabel = c => label({ tier: c.tier, pos: c.role });
  const image = (c, cls) => portrait(c.pid, cls, 'academy-' + c.id);
  const open = () => squad === 'academy' && Object.hasOwn(screens, pane);

  const stats = el('dialog', 'modal academy-stats');
  stats.setAttribute('aria-labelledby', 'academyStatsName');
  $('drawSurface').append(stats);

  function roleRating(card, role) {
    const value = PlayerTraining.slot(data.rating_plans?.[card.pid], card, role);
    return Number.isFinite(value) ? '★ ' + value.toFixed(2) : '暂无评分';
  }

  function showStats(card, position) {
    const body = el('div', 'modal-card'), title = el('h2', '', card.name);
    title.id = 'academyStatsName';
    body.append(title, el('p', 'muted', cardLabel(card) + ' · #' + card.id + ' · ' + card.training));
    const list = el('dl', 'academy-ratings');
    for (const [role, name] of Object.entries(data.roles)) {
      const row = el('div', role === position ? 'selected' : '');
      row.append(el('dt', '', name + (role === card.role ? ' · 主位置' : '')), el('dd', '', roleRating(card, role)));
      list.append(row);
    }
    const actions = el('div', 'modal-acts');
    actions.append(btn('关闭', 'secondary small', () => stats.close()),
      btn('七维雷达与基础属性', 'primary small', async () => {
        const session = manager;
        if (!radarMeta()) await loadCodex();
        if (session === manager && stats.open && stats.contains(body)) await openCard(card.pid);
      }));
    body.append(list, actions); stats.replaceChildren(body); stats.showModal();
  }

  function statsButton(c, role, compact = false) {
    const button = btn(compact ? '数值' : '选手数值', 'secondary small academy-stats-button', () => showStats(c, role));
    button.setAttribute('aria-label', describe(c) + ' 选手数值');
    return button;
  }

  function message(text) {
    status.textContent = text;
    status.hidden = !open() || !text;
    if (nameStatus && pane === 'club') {
      nameStatus.textContent = text;
      nameStatus.hidden = !text;
    }
  }

  function renderName(previous, saved = false) {
    if (!nameForm) return;
    nameForm.hidden = !data?.created;
    if (saved || data?.created_at !== previous?.created_at || nameInput.value === previous?.name) {
      nameInput.value = data?.name || '';
    }
    nameInput.placeholder = data?.default_name || '';
  }

  function renderBadges() {
    const youth = squad === 'academy', filled = draft ? Object.keys(draft).length : 0;
    $('tbLineup').hidden = youth; $('tbVault').hidden = youth;
    $('tbAcademyLineup').hidden = !youth; $('tbAcademyVault').hidden = !youth;
    $('tbAcademyLineup').textContent = data?.created ? filled + '/5' : '';
    $('tbAcademyLineup').classList.toggle('dot', !!draft && !!data?.created && lineupKey(draft) !== lineupKey(data.lineup));
    $('tbAcademyVault').textContent = data?.created ? String(data.youth.length) : '';
  }

  function panel(title, note, cls = '') {
    const box = el('section', 'panel ' + cls);
    const row = el('div', 'row'), heading = el('div'), summary = el('p', 'muted', note);
    heading.append(el('h2', 'inline', title), summary);
    row.append(heading); box.append(row);
    return { box, row };
  }

  function placeCard(c, cards) {
    const next = { ...draft };
    const oldRole = Object.keys(next).find(role => cards.get(next[role])?.pid === c.pid);
    if (oldRole && oldRole !== selectedRole) {
      if (next[selectedRole]) next[oldRole] = next[selectedRole];
      else delete next[oldRole];
    }
    next[selectedRole] = c.id;
    return next;
  }

  function lineupError(slots, cards) {
    const tiers = Object.values(slots).map(id => cards.get(id)?.tier);
    const rules = data.lineup_rules;
    if (tiers.some(tier => !rules.tiers.includes(tier))) return '青训首发仅限 ' + rules.tiers.join('、') + ' 级选手';
    if (rules.unlimited) return '';
    const sCount = tiers.filter(tier => tier === 'S').length;
    const aCount = tiers.filter(tier => tier === 'A').length;
    if (sCount > rules.max_s || aCount > rules.max_a || (sCount && aCount)) return rules.quota_label;
    return '';
  }

  function renderLineup() {
    renderBadges();
    const s = data, roles = Object.keys(s.roles), cards = new Map(s.youth.map(c => [c.id, c]));
    if (!selectedRole) selectedRole = roles.find(role => !draft[role]) || roles[0];
    const filled = Object.keys(draft).length;
    const dirty = lineupKey(draft) !== lineupKey(s.lineup);
    const problem = lineupError(draft, cards);
    const playing = Boolean(s.active_match);
    const daily = Object.values(draft).reduce((n, id) => n + (s.salaries[cards.get(id)?.tier] || 0), 0);
    const text = (s.name || s.default_name || '青训队') + ' · ' + (dirty ? '编辑中 ' : '已上阵 ') + filled + '/5 · ' + s.lineup_rules.quota_label + ' · 日薪 ' + cash(daily) + '/天'
      + (playing ? ' · 比赛或邀请进行中，阵容暂时冻结' : '');
    const { box } = panel('青训首发', text, 'lineup-panel');
    if (problem) box.append(el('p', 'muted', problem + '，请下阵或更换选手。'));
    const editor = el('div', 'lineup'), slots = el('div', 'ls-slots');
    for (const role of roles) {
      const c = cards.get(draft[role]), chosen = role === selectedRole;
      const changed = draft[role] !== s.lineup[role];
      const slot = el('div', 'ls-slot' + (chosen ? ' picking' : '') + (changed ? ' changed' : '')
        + (c ? ' tier-' + c.tier : ' empty'));
      const face = btn('', 'ls-face', () => { selectedRole = role; renderLineup(); }, playing);
      face.setAttribute('aria-label', role + ' ' + ROLE_ZH[role] + '：' + (c ? c.name : '空位'));
      face.setAttribute('aria-pressed', String(chosen));
      const title = el('span', 'ls-role', role);
      title.append(el('small', '', ROLE_ZH[role]));
      face.append(title);
      if (c) {
        const name = el('span', 'ls-name'), progress = changed ? null : s.training[role];
        name.append(el('b', 'badge', cardLabel(c)), el('strong', '', c.name));
        face.append(image(c, 'ls-photo'), name, el('span', 'academy-rating', roleRating(c, role)),
          el('small', 'ls-note', '#' + c.id + ' · ' + cash(s.salaries[c.tier]) + '/天'));
        face.setAttribute('aria-label', c.name + ' · ' + ROLE_ZH[role] + ' ' + roleRating(c, role));
        if (progress) face.append(el('small', 'training-summary',
          '★'.repeat(progress.stars) + '☆'.repeat(3 - progress.stars)
          + ' · 已结 ' + progress.settled + ' 图 · 待结 ' + progress.pending + ' 图'));
        else if (c.points) face.append(el('small', 'training-summary', c.training));
      } else {
        face.append(el('span', 'ls-plus', '+'), el('small', 'ls-note', chosen ? '在下方选一名选手' : '空位'));
      }
      slot.append(face);
      if (c) {
        const remove = btn('×', 'ls-x', () => { delete draft[role]; selectedRole = role; renderLineup(); }, playing);
        remove.setAttribute('aria-label', '下阵 ' + c.name);
        slot.append(remove, statsButton(c, role));
      }
      slots.append(slot);
    }

    const pool = el('div', 'ls-pool'), head = el('div', 'ls-pool-head'), grid = el('div', 'ls-grid');
    head.append(el('strong', '', '为' + ROLE_ZH[selectedRole] + '选人'), el('small', 'muted', '主位置匹配优先'));
    const available = s.youth.filter(c => !c.listed).sort((a, b) =>
      Number(b.role === selectedRole) - Number(a.role === selectedRole)
        || order.indexOf(a.tier) - order.indexOf(b.tier) || a.name.localeCompare(b.name));
    for (const c of available) {
      const at = roles.find(role => draft[role] === c.id), here = at === selectedRole;
      const next = placeCard(c, cards), reason = lineupError(next, cards);
      const node = btn('', 'ls-card tier-' + c.tier + (here ? ' on' : at ? ' used' : ''), () => {
        draft = next;
        selectedRole = roles.find(role => !draft[role]) || selectedRole;
        renderLineup();
      }, playing || here || !!reason);
      const info = el('span', 'ls-card-txt');
      info.append(el('b', 'badge', cardLabel(c)), el('strong', '', c.name));
      if (at) info.append(el('em', 'ls-at', here ? '当前' : '在 ' + at));
      info.append(el('small', 'academy-rating', ROLE_ZH[selectedRole] + ' ' + roleRating(c, selectedRole)),
        el('small', '', '#' + c.id + ' · ' + (reason || c.training)));
      const choice = el('div', 'academy-choice');
      node.append(image(c, 'ls-thumb'), info); choice.append(node, statsButton(c, selectedRole, true)); grid.append(choice);
    }
    if (!available.length) grid.append(el('p', 'muted', '青训仓库暂无可上阵选手。'),
      btn('去仓库下放选手', 'secondary small', () => { vaultSource = 'main'; tier = ''; window.CSWorkspace.open('vault'); }));
    pool.append(head, grid);
    const actions = el('div', 'ls-acts');
    actions.append(btn('撤销调整', 'secondary small', () => { draft = { ...s.lineup }; renderLineup(); }, !dirty),
      btn('保存青训阵容', 'primary small ls-save' + (dirty ? ' dirty' : ''),
        () => request({ action: 'lineup', picks: { ...draft } }), playing || !dirty || !!problem));
    editor.append(slots, pool, actions); box.append(editor);
    screens.lineup.replaceChildren(box, renderCoach(s.coach, playing), renderEvents(s, playing), renderManagement(s));
  }

  function renderCoach(coach, playing) {
    const current = coach.cards.find(c => c.cid === coach.picked);
    const description = (current ? current.tier + ' 级 · ' + current.name : '未上阵')
      + ' · 首发每项属性 −' + coach.penalty + ' · 最高 A 级';
    const { box, row } = panel('青训教练', description);
    if (current) row.append(btn('下阵教练', 'secondary small', () => request({ action: 'coach', cid: null }), playing));
    const list = el('div', 'co-pick');
    for (const c of coach.cards) {
      const selected = c.cid === coach.picked;
      const choice = btn('', 'co-chip' + (selected ? ' on' : ''), () => request({ action: 'coach', cid: c.cid }), playing || selected);
      choice.setAttribute('aria-pressed', String(selected));
      choice.title = c.tier + ' 级 · 首发每项属性 −' + c.penalty;
      const photo = el('img');
      photo.alt = ''; photo.loading = 'lazy'; photo.src = '/cs-league/coach-photo/' + encodeURIComponent(c.cid);
      photo.onerror = () => { photo.onerror = null; photo.src = '/cs-league/static/silhouette.svg'; };
      choice.append(photo, el('b', 'badge', c.tier), el('span', '', c.name + (selected ? ' · 已上阵' : '')));
      list.append(choice);
    }
    if (!coach.cards.length) list.append(el('p', 'muted', '暂无可用教练。可从主队调入空闲的 A、B、C 级教练卡。'));
    box.append(list);
    return box;
  }

  function renderEvents(s, playing) {
    const { box, row } = panel('青训赛事', '下一届青训杯 ' + stamp(s.next) + ' · 满 5 名且符合等级限制时自动参赛', 'launch-panel');
    const board = el('a', 'secondary small', '完整赛况与奖金');
    board.href = '/cs-league/g/' + gid + '?tab=academy-cup';
    row.append(btn('刷新赛况', 'secondary small academy-event-refresh', () => request()));
    const actions = el('div', 'academy-actions row');
    actions.append(btn('开始托管训练赛', 'primary small', () => request({ action: 'practice' }),
      playing || !Object.keys(s.lineup).length || !!s.lineup_error),
      btn('挑战群友青训队', 'secondary small', () => window.CSAcademyChallenge(),
        playing || !!s.unlimited || Object.keys(s.lineup).length !== 5 || !!s.lineup_error || lineupKey(draft) !== lineupKey(s.lineup)), board);
    if (s.active_match && !s.practice.some(m => m.id === s.active_match)) {
      actions.append(btn('进入青训对局 #' + s.active_match, 'secondary small', () => window.CSMatchOpen(s.active_match)));
    }
    box.append(actions);
    const prizes = (s.prize_bands || []).map(([lo,hi,amount]) => (lo === hi ? '第 ' + lo + ' 名' : '第 ' + lo + '–' + hi + ' 名') + ' ' + cash(amount));
    if (prizes.length) box.append(el('p','muted','青训杯奖金 · '+prizes.join(' · ')));
    for (const m of s.practice) {
      const row = el('div', 'academy-event-row');
      row.append(el('strong', '', '训练赛 #' + m.id),
        el('small', 'muted', (m.status === 'finished' ? '已完赛' : m.status === 'cancelled' ? '已取消' : '进行中')
          + (m.series?.length ? ' · ' + m.series.join(' : ') : '')));
      box.append(row);
    }
    for (const t of s.events) {
      const event = el('details', 'academy-event'), bracket = el('div', 'academy-bracket');
      const label = t.status === 'running' ? t.round || '进行中' : t.place ? '本队第 ' + t.place + ' 名' + (t.prize ? ' · 奖金 ' + cash(t.prize) : '') : '已完赛';
      event.append(el('summary', '', '青训杯 ' + stamp(t.start) + ' · ' + label), bracket);
      event.ontoggle = async () => {
        if (!event.open || bracket.dataset.loaded) return;
        bracket.dataset.loaded = 'loading'; bracket.textContent = '加载对阵中…';
        try {
          const result = await call(endpoint + 'academy-event?id=' + t.id);
          bracket.replaceChildren();
          for (const round of result.rounds) {
            bracket.append(el('strong', '', round.label));
            for (const m of round.matches) {
              const match = el('div', 'academy-bracket-match');
              match.append(el('span', '', m.home), el('b', '', m.score.join(' : ')), el('span', '', m.away));
              bracket.append(match);
            }
          }
          if (!result.rounds.length) bracket.textContent = '赛果将在完赛后公布。';
          bracket.dataset.loaded = 'done';
        } catch (err) { delete bracket.dataset.loaded; bracket.textContent = err.message; }
      };
      box.append(event);
    }
    return box;
  }

  function renderManagement(s) {
    const unlimited = !!s.unlimited, nextAt = s.unlimited_next_change, waiting = !!nextAt && nextAt * 1000 > Date.now();
    const mode = unlimited ? '当前：无限制模式（不参加青训杯和青训友谊赛，可与群友主队打友谊赛）' : '当前：普通模式（首发受 S/A 数量限制，可参加青训杯）';
    const { box, row } = panel('青训队管理', mode + (waiting ? ' · 可于 ' + stamp(nextAt) + ' 后再切换' : '') + ' · 解散后，青训选手和教练卡会回到主队仓库。');
    row.append(btn(unlimited ? '切回普通模式' : '切换为无限制模式', 'secondary small', async () => {
      const owner = manager;
      const confirmed = await ask(unlimited
        ? '切回普通模式后恢复青训首发限制（最多 1 名 S 或 2 名 A，S 与 A 不可同时首发），首发须先符合限制；之后可参加青训杯和青训友谊赛。切换后 24 小时内不能再切换。'
        : '无限制模式下青训首发的 S、A 数量不限（仍只能用 S/A/B/C 级，不能上传奇卡），但不参加青训杯和青训友谊赛，只能和群友的主队打友谊赛。切换后 24 小时内不能再切换。',
        { title: unlimited ? '切回普通模式' : '切换为无限制模式', ok: '确认切换' });
      if (confirmed && owner === manager) request({ action: 'unlimited', enabled: !unlimited });
    }, waiting || Boolean(s.active_match)));
    row.append(btn('解散青训队', 'secondary small', async () => {
      const owner = manager;
      const confirmed = await ask('解散后需等待 24 小时才能重新创建青训队。青训首发和教练席会清空，卡牌及培养进度随卡返回主队仓库。QQ群会收到解散公告。',
        { title: '确认解散青训队', ok: '确认解散', danger: true });
      if (confirmed && owner === manager) request({ action: 'disband', created_at: s.created_at });
    }));
    return box;
  }

  function renderVault() {
    const youth = vaultSource === 'academy';
    const source = youth ? data.youth : data.main.filter(c => !c.fielded && !c.bench && !c.listed);
    const { box, row } = panel(youth ? '青训仓库' : '从主队下放',
      youth ? source.length + ' 张选手卡' : source.length + ' 张可下放卡 · 首发和挂牌卡已预留', 'vault-panel');
    row.classList.add('vault-head');
    const tabs = el('div', 'seg'), types = el('div', 'seg academy-tiers'), grid = el('div', 'vault');
    for (const [key, title] of [['academy', '青训仓库'], ['main', '主队可下放']]) {
      const b = btn(title, 'seg-btn' + (key === vaultSource ? ' on' : ''), () => {
        vaultSource = key; tier = ''; renderVault();
      });
      b.setAttribute('aria-pressed', String(key === vaultSource)); tabs.append(b);
    }
    for (const grade of ['', ...order]) {
      const count = source.filter(c => !grade || c.tier === grade).length;
      if (grade && !count) continue;
      const b = btn((grade || '全部') + ' ' + count,
        'seg-btn' + (grade ? ' tier-' + grade : '') + (tier === grade ? ' on' : ''), () => { tier = grade; renderVault(); });
      b.setAttribute('aria-pressed', String(tier === grade)); types.append(b);
    }
    const list = source.filter(c => !tier || c.tier === tier);
    for (const c of list) {
      const tile = el('article', 'vt academy-card tier-' + c.tier);
      const top = el('div', 'vt-top'), tags = el('div', 'vt-tags'), actions = el('div', 'academy-card-actions');
      top.append(el('b', 'badge', cardLabel(c)), el('span', 'vt-qty', '#' + c.id));
      if (c.fielded) tags.append(el('span', 'vt-tag on', '上阵中'));
      if (c.listed) tags.append(el('span', 'vt-tag list', '已挂牌'));
      if (!data.lineup_rules.tiers.includes(c.tier)) tags.append(el('span', 'vt-tag', '超出青训首发等级'));
      const op = youth ? 'promote' : 'demote', name = youth ? '上提' : '下放', target = youth ? '主队' : '青训队';
      actions.append(btn(name, 'vt-sell', async () => {
        if (await ask('将 ' + describe(c) + ' 调到' + target + '？培养进度随卡保留。', { title: name + '选手', ok: '确认' + name })) {
          await request({ action: op, copy: c.id });
        }
      }, c.fielded || c.listed));
      const fee = data.reset_fees?.[c.tier];
      if (youth && c.points > 0 && fee) actions.append(btn('洗点 · ' + cash(fee), 'vt-sell', async () => {
        const text = '清空 ' + describe(c) + ' 的 ' + c.points + ' 张有效地图（含待结算），恢复个人培养额度。'
          + `已用周额度和今日训练赛额度保留。确认支付 ${cash(fee)}？`;
        if (await ask(text, { title: '重置青训卡', ok: '确认洗点 · ' + cash(fee) })) {
          await request({ team: 'academy', copy: c.id, points: c.points, fee, nonce: nonce(16) }, 'training-reset');
        }
      }, c.listed));
      tile.append(top, image(c, 'vt-photo'), el('strong', '', c.name),
        el('span', 'academy-rating', ROLE_ZH[c.role] + ' ' + roleRating(c, c.role)),
        el('small', 'academy-card-training', c.training), tags, statsButton(c, c.role), actions);
      grid.append(tile);
    }
    row.append(tabs);
    if (youth) {
      row.append(btn('一键分解重复', 'secondary', async () => {
        const preview = data, token = manager;
        if (await confirmDuplicateDecompose(preview) && token === manager) {
          await request({ action: 'decompose', created_at: preview.created_at, spare_key: preview.spare_key });
        }
      }, !data.spare_key));
    }
    box.append(types);
    if (!list.length) box.append(el('p', 'muted', youth ? '青训仓库还没有选手，从主队下放后即可上阵。' : '主队暂无可下放的选手。'));
    if (list.length) box.append(grid);
    screens.vault.replaceChildren(box);
  }

  function render() {
    clearTimeout(rebuildTimer);
    renderBadges();
    if (!open() || !data) return;
    if (!data.created) {
      const remaining = rebuildReadyAt - performance.now();
      const note = remaining > 0 ? '可重新创建时间：北京时间 ' + new Date(Math.ceil(data.recreate_at) * 1000).toLocaleString(
        'zh-CN', { timeZone: 'Asia/Shanghai', month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: false }
      ) : '下放主队替补，安排青训首发和独立赛事。';
      const { box } = panel('创建青训队', note);
      box.append(btn('创建我的青训队', 'primary small', () => request({ action: 'create' }), remaining > 0));
      if (remaining > 0) rebuildTimer = setTimeout(render, Math.ceil(remaining));
      screens[pane].replaceChildren(box);
    } else if (pane === 'lineup') renderLineup();
    else renderVault();
  }

  async function request(write, path = 'academy') {
    if (pending || !manager) return;
    const token = manager, current = {};
    pending = current; message(write ? '正在保存…' : '正在加载…');
    for (const screen of Object.values(screens)) screen.inert = true;
    if (nameForm) nameForm.inert = true;
    try {
      const result = await call(endpoint + path, write);
      if (token !== manager || pending !== current) return;
      if (result.created) {
        if (!draft || write?.action === 'lineup' || lineupKey(data?.lineup || {}) !== lineupKey(result.lineup)) {
          draft = { ...result.lineup };
        } else {
          const available = new Set(result.youth.map(c => c.id));
          for (const role of Object.keys(draft)) if (!available.has(draft[role])) delete draft[role];
        }
        if (!result.youth.some(c => c.tier === tier) && vaultSource === 'academy') tier = '';
      } else {
        draft = null; selectedRole = null; tier = ''; vaultSource = 'academy';
      }
      rebuildReadyAt = result.recreate_at ? performance.now() + (result.recreate_at - result.server_time) * 1000 : 0;
      const previous = data;
      const renamed = write?.action === 'rename';
      data = result; renderName(previous, renamed); render();
      message(renamed ? '青训队名已保存。' : write?.action === 'disband' && !result.created ? '青训队已解散。' : write ? result.message || '已保存。' : '');
      if (write?.action === 'decompose') toast(result.message);
      if (write && !renamed) refreshState();
    } catch (err) {
      if (token === manager && pending === current) {
        if (err.login) showLogin(err.message);
        else {
          message(err.message);
          if (!data && open()) screens[pane].replaceChildren(btn('重新加载青训队', 'secondary small', () => request()));
        }
      }
    } finally {
      if (pending === current) {
        pending = null;
        for (const screen of Object.values(screens)) screen.inert = false;
        if (nameForm) nameForm.inert = false;
      }
    }
  }

  function sync(tab) {
    pane = tab;
    const showing = open();
    toggle.hidden = !Object.hasOwn(screens, pane);
    status.hidden = !showing || !status.textContent;
    for (const b of buttons) {
      const pressed = b.dataset.squad === squad;
      b.classList.toggle('on', pressed); b.setAttribute('aria-pressed', String(pressed));
    }
    for (const name of Object.keys(screens)) {
      const main = name === 'lineup' ? $('mainLineup') : $('mainVault');
      main.hidden = squad === 'academy'; screens[name].hidden = squad !== 'academy';
    }
    render();
    if (showing || nameForm && pane === 'club') request();
  }

  function choose(next, tab = pane) {
    if (next === 'academy' && !CSLogin.require('登录后管理青训队。')) return;
    squad = next; store.set(settings, squad);
    const url = new URL(location.href);
    url.searchParams.set('team', squad);
    history.replaceState(null, '', url);
    if (tab === pane) sync(tab);
    else window.CSWorkspace.open(tab);
  }

  nameForm?.addEventListener('submit', event => {
    event.preventDefault();
    if (data?.created) request({ action: 'rename', created_at: data.created_at, name: nameInput.value.trim() });
  });
  for (const b of buttons) b.onclick = () => choose(b.dataset.squad);
  $('academyOpen').onclick = () => choose('academy', 'lineup');
  addEventListener('cs-login', () => {
    if (owner === manager) return;
    if (stats.open) stats.close();
    owner = manager; data = null; draft = null; selectedRole = null; pending = null; tier = ''; vaultSource = 'academy';
    for (const screen of Object.values(screens)) {
      screen.inert = false; screen.replaceChildren();
    }
    if (nameForm) nameForm.inert = false;
    renderName(null, true); message(''); sync(pane);
  });
  return { sync };
})();

export const { sync } = academy;
