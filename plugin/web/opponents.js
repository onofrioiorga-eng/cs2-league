'use strict';

let worldTeamRequest;
function createWorldTeamPicker(onError, selected = '') {
  const select = document.createElement('select');
  select.setAttribute('aria-label', '挑战真实战队');
  select.append(new Option('正在读取真实战队…', ''));
  let loading = false;
  async function fill() {
    if (loading || select.options.length > 1) return;
    loading = true;
    try {
      if (!worldTeamRequest) {
        worldTeamRequest = fetch('/cs-league/world-teams', { cache: 'no-cache' })
          .then(response => {
            if (!response.ok) throw new Error('真实战队列表暂时无法加载。');
            return response.json();
          }).catch(error => { worldTeamRequest = null; throw error; });
      }
      const rows = await worldTeamRequest;
      const historical = document.createElement('optgroup'), current = document.createElement('optgroup');
      historical.label = '历史阵容';
      current.label = '现役战队（按 ERS 排名）';
      for (const t of rows) {
        const group = t.source === 'historical' ? historical : current;
        const label = ['#' + t.no + ' ' + t.name, '★' + Number(t.stars).toFixed(2), t.country].filter(Boolean);
        group.append(new Option(label.join(' · '), t.id));
      }
      select.replaceChildren(new Option('选择真实战队', ''));
      if (historical.children.length) select.append(historical);
      if (current.children.length) select.append(current);
      select.value = selected;
    } catch (error) {
      select.options[0].text = '读取失败，点此重试';
      if (select.isConnected) onError(error);
    } finally {
      loading = false;
    }
  }
  select.addEventListener('focus', fill);
  select.addEventListener('pointerdown', fill);
  fill();
  return select;
}

function createOpponentPicker(gid, groupToken, academy = false) {
  const opponentUrl = '/cs-league/match/' + gid + '/opponents' + (academy ? '?squad=academy' : '');
  const availabilityUrl = academy ? '/cs-league/match/' + gid + '/academy-availability' : '/cs-league/read/opponent-availability/' + gid;
  const search = document.createElement('input');
  search.type = 'search';
  search.placeholder = '搜索战队名、经理昵称或 QQ 号';
  search.setAttribute('aria-label', '搜索本群约战对手');
  search.autocomplete = 'off';
  const select = document.createElement('select');
  select.setAttribute('aria-label', '挑战对象');
  const normalize = value => String(value || '').normalize('NFKC').trim().toLowerCase();
  let teams = null, expires = 0, loading = false, failed = false;
  let owner, buttons = [], locked = false;
  const labels = {idle: '空闲', invited: '待应战', playing: '比赛中', unavailable: '暂不可约', unknown: '状态未知'};
  const pollMs = 10000;
  let busyTeams = null, checkedAt = 0, checking = false, timer, visible = false;

  function fresh() { return busyTeams !== null && Date.now() - checkedAt <= 2 * pollMs; }

  function status(uid) { return fresh() ? (busyTeams.get(uid) || 'idle') : 'unknown'; }

  function occupied(uid) {
    const value = status(uid);
    return value !== 'idle' && value !== 'unknown';
  }

  function updateButtons() {
    for (const button of buttons) button.disabled = locked || !select.value || occupied(owner) || occupied(select.value);
  }

  function filter() {
    const previous = select.value;
    const query = normalize(search.value);
    const options = (teams || []).filter(team => team.uid !== owner &&
      (!query || [team.team, team.card, team.nickname, team.uid].some(s => normalize(s).includes(query))))
      .sort((a, b) => Number(occupied(a.uid)) - Number(occupied(b.uid)));
    let prompt = '选择本群对手（' + options.length + ' 支）';
    if (failed) prompt = '名单读取失败，点搜索框重试';
    else if (!teams) prompt = '正在读取对手…';
    else if (!options.length) prompt = query ? '没有匹配的对手' : (academy ? '本群暂无其他符合首发要求的青训队' : '本群暂无其他五人首发战队');
    else if (fresh()) prompt = '选择本群对手（' + options.filter(t => !occupied(t.uid)).length + '/' + options.length + ' 支空闲）';
    select.replaceChildren(new Option(prompt, ''));
    for (const team of options) {
      const manager = team.card || team.nickname;
      const name = team.team || manager || 'QQ ' + team.uid;
      const stars = Number.isFinite(team.stars) ? '★' + team.stars.toFixed(2) : '星级暂无';
      const fields = ['【' + labels[status(team.uid)] + '】' + name, stars];
      if (team.auto_accept) fields.push('自动应战');
      if (manager && manager !== name) fields.push(manager);
      if (name !== 'QQ ' + team.uid) fields.push('QQ ' + team.uid);
      const option = new Option(fields.join(' · '), team.uid);
      option.disabled = occupied(team.uid);
      select.add(option);
    }
    select.value = options.some(o => o.uid === previous) ? previous : '';
    select.disabled = !options.length;
    updateButtons();
  }

  async function refreshStatus() {
    clearTimeout(timer);
    if (checking || !visible || document.hidden) return;
    const due = checkedAt + pollMs - Date.now();
    if (due > 0) { timer = setTimeout(refreshStatus, due); return; }
    checking = true;
    if (busyTeams && Date.now() - checkedAt > 2 * pollMs) { busyTeams = null; filter(); }
    try {
      const res = await fetch(availabilityUrl, {
        headers: { Authorization: 'Bearer ' + groupToken }, cache: 'no-store', signal: AbortSignal.timeout(6000)
      });
      if (!res.ok) throw new Error();
      const {busy} = await res.json();
      if (!busy || typeof busy !== 'object' || Array.isArray(busy)) throw new Error();
      const latest = new Map(Object.entries(busy));
      for (const value of latest.values()) if (!['invited', 'playing', 'unavailable'].includes(value)) throw new Error();
      const changed = !busyTeams || busyTeams.size !== latest.size || [...latest].some(([uid, state]) => busyTeams.get(uid) !== state);
      busyTeams = latest;
      checkedAt = Date.now();
      if (changed) filter();
    } catch {
      busyTeams = null;
      checkedAt = Date.now();
      filter();
    } finally {
      checking = false;
      if (visible && !document.hidden) timer = setTimeout(refreshStatus, pollMs);
    }
  }

  async function refresh() {
    if (loading || Date.now() < expires) return;
    loading = true;
    failed = false;
    if (!teams) filter();
    try {
      const res = await fetch(opponentUrl, {
        headers: { Authorization: 'Bearer ' + groupToken }, cache: 'no-store'
      });
      if (!res.ok) throw new Error();
      const rows = await res.json();
      teams = rows.sort((a, b) => (b.stars ?? -1) - (a.stars ?? -1));
      expires = Date.now() + 30000;
    } catch {
      teams = null;
      failed = true;
    } finally {
      loading = false;
      filter();
    }
  }
  search.addEventListener('input', filter);
  search.addEventListener('focus', refresh);
  search.addEventListener('click', refresh);
  select.addEventListener('focus', refresh);
  select.addEventListener('change', updateButtons);
  new IntersectionObserver(entries => {
    visible = entries[entries.length - 1].isIntersecting;
    refreshStatus();
  }).observe(select);
  document.addEventListener('visibilitychange', refreshStatus);
  return {
    get target() { return occupied(select.value) ? '' : select.value; },
    mount(row, uid, actions, disabled = false) {
      if (owner !== uid) { search.value = ''; select.value = ''; }
      owner = uid;
      buttons = actions;
      locked = disabled;
      row.append(search, select, ...buttons);
      filter();
      refresh();
    }
  };
}
