'use strict';

const EventPlayers = (() => {
  const perPage = 25;
  const state = {id: null, phase: 'all', tier: '', order: 'high', page: 0};
  const cache = new Map();
  let catalog = null, until = 0;

  async function get(path) {
    const response = await fetch('/cs-league/read/event-players/' + gid + path, {
      headers: {Authorization: 'Bearer ' + token}, cache: 'no-store'
    });
    if (!response.ok) throw new Error(response.status === 403 ? '群链接已失效，请从群联赛链接重新进入。' : '选手数据加载失败。');
    return response.json();
  }

  function eventList() {
    if (!catalog || Date.now() >= until) {
      until = Date.now() + 15000;
      catalog = get('').catch(error => { catalog = null; throw error; });
    }
    return catalog;
  }

  function boardFor(event) {
    const key = [event.id, event.rounds, state.phase].join('/');
    if (!cache.has(key)) {
      if (cache.size >= 8) cache.delete(cache.keys().next().value);
      cache.set(key, get('/' + event.id + '?phase=' + state.phase).then(board => {
        if (board.covered < board.series || event.status === 'running') cache.delete(key);
        return board;
      }).catch(error => { cache.delete(key); throw error; }));
    }
    return cache.get(key);
  }

  function select(label, items, selected, onChange) {
    const wrap = el('label', 'ep-filter'), field = el('select');
    field.setAttribute('aria-label', label);
    for (const [value, text] of items) field.add(new Option(text, value));
    field.value = String(selected);
    field.addEventListener('change', () => { state.page = 0; onChange(field.value); });
    wrap.append(el('span', '', label), field);
    return wrap;
  }

  function numberCell(row, label, value, cls) {
    const td = el('td', cls);
    td.append(el('small', 'ep-mobile-label', label), el('b', '', value));
    row.append(td);
    return td;
  }

  function renderRows(target, board) {
    const rows = board.rows.filter(p => !state.tier || p.tier === state.tier);
    rows.sort((a, b) => {
      if (a.rating == null || b.rating == null) {
        if (a.rating !== b.rating) return a.rating == null ? 1 : -1;
      } else if (a.rating !== b.rating) {
        return state.order === 'high' ? b.rating - a.rating : a.rating - b.rating;
      }
      return b.maps - a.maps || a.name.localeCompare(b.name) || String(a.uid).localeCompare(String(b.uid));
    });
    state.page = Math.min(state.page, Math.max(0, Math.ceil(rows.length / perPage) - 1));
    const summary = el('div', 'ep-summary');
    summary.append(el('strong', '', rows.length + ' 名选手'), el('span', '', board.series + ' 场已公布系列赛'));
    target.replaceChildren(summary);
    if (board.covered < board.series) target.append(el('p', 'ep-note', '其中 ' + (board.series - board.covered) + ' 场缺少选手数据。'));
    if (!rows.length) {
      const why = !board.series ? '这个阶段还没有公布赛果。' : (state.tier ? '当前阶段没有这个等级的选手数据。' : '没有可统计的经理选手出场记录。');
      target.append(el('p', 'empty', why));
      return;
    }
    const members = new Map((data?.members || []).map(m => [String(m.uid), m.card || m.nickname]));
    const table = el('table', 'ep-table'), header = table.createTHead().insertRow(), body = table.createTBody();
    table.setAttribute('aria-label', '赛事选手表现');
    for (const text of ['选手 / 战队', 'Rating', 'ADR', '击杀–死亡', '系列赛 / 地图']) {
      const th = el('th', '', text);
      th.scope = 'col'; header.append(th);
    }
    const offset = state.page * perPage;
    rows.slice(offset, offset + perPage).forEach((p, i) => {
      const tr = body.insertRow(), who = el('td', 'ep-who'), line = el('div', 'ep-player');
      const tier = el('span', 'ep-tier', p.tier === 'L' ? '传奇' : (p.tier || '—'));
      tier.dataset.tier = p.tier || '';
      tier.title = p.historic_tier ? '参赛时等级' : '当前图鉴等级';
      const manager = members.get(String(p.uid));
      line.append(tier, el('strong', '', p.name));
      const owner = el('small', 'ep-team', manager && manager !== p.team ? p.team + ' · ' + manager : p.team);
      who.append(el('span', 'ep-no', String(offset + i + 1)), line, owner);
      tr.append(who);
      numberCell(tr, 'Rating', p.rating == null ? '—' : p.rating.toFixed(2), 'ep-rating');
      numberCell(tr, 'ADR', p.adr.toFixed(1), 'ep-adr');
      numberCell(tr, '击杀–死亡', p.kills + '–' + p.deaths, 'ep-kd');
      const sample = numberCell(tr, '出场', p.series + ' 场 / ' + p.maps + ' 图', 'ep-sample');
      if (p.small) {
        const badge = el('span', 'ep-small', 'ⓘ 小样本');
        badge.title = '当前阶段不足 2 个系列赛或不足 5 张地图';
        sample.append(badge);
      }
    });
    target.append(table);
    if (rows.length > perPage) {
      const nav = el('div', 'ep-pages');
      function turn(label, delta, disabled) {
        const b = button(label, () => { state.page += delta; renderRows(target, board); target.scrollIntoView({block:'start'}); });
        b.disabled = disabled;
        return b;
      }
      nav.append(turn('上一页', -1, !state.page), el('span', '', (state.page + 1) + ' / ' + Math.ceil(rows.length / perPage)),
        turn('下一页', 1, offset + perPage >= rows.length));
      target.append(nav);
    }
    const notes = ['Rating 沿用比赛详情的逐图评分，按回合数加权。ADR 为每回合平均伤害。', 'ⓘ 小样本表示当前阶段不足 2 个系列赛，或不足 5 张地图。'];
    if (rows.some(r => !r.historic_tier)) notes.push('未留存参赛等级的历史卡牌使用当前图鉴等级。');
    if (rows.some(r => r.rating == null)) notes.push('回合明细不全的选手显示为「—」，列在末尾。');
    target.append(el('p', 'ep-note', notes.join(' ')));
  }

  async function open(box) {
    const panel = el('section', 'ep-panel');
    box.replaceChildren(panel);
    panel.append(el('p', 'ep-note', '正在读取赛事选手数据…'));
    try {
      const events = await eventList();
      if (!panel.isConnected) return;
      if (!events.length) { panel.replaceChildren(el('p', 'empty', '本群还没有已开赛的赛事。')); return; }
      const event = events.find(e => e.id === state.id) || events.find(e => e.rounds) || events[0];
      const filters = el('div', 'ep-filters'), target = el('div', 'ep-results');
      filters.append(select('赛事', events.map(e => [e.id, e.name + (e.status === 'running' ? ' · 进行中' : '')]), event.id,
        id => { state.id = Number(id); state.phase = 'all'; open(box); }));
      filters.append(select('阶段', [['all','全赛事'], ['early','前期轮次'], ['playoff','淘汰赛 · 16 强起']], state.phase,
        value => { state.phase = value; open(box); }));
      let current = null;
      filters.append(select('卡牌等级', [['','全部等级'], ['L','传奇'], ['S','S'], ['A','A'], ['B','B'], ['C','C']], state.tier,
        value => { state.tier = value; if (current) renderRows(target, current); }));
      filters.append(select('Rating 排序', [['high','最高优先'], ['low','最低优先']], state.order,
        value => { state.order = value; if (current) renderRows(target, current); }));
      target.append(el('p', 'ep-note', '正在读取表现数据…'));
      panel.replaceChildren(filters, target);
      current = await boardFor(event);
      if (panel.isConnected) renderRows(target, current);
    } catch (error) {
      if (panel.isConnected) panel.replaceChildren(el('p', 'ep-note', error.message), button('重新加载', () => open(box)));
    }
  }
  return {open};
})();
