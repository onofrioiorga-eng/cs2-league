'use strict';
(() => {
  const rail = document.getElementById('workspaceRail');
  const tabs = document.getElementById('workspaceTabs');
  const board = document.getElementById('boardSurface');
  const draw = document.getElementById('drawSurface');
  const routes = new Map([...tabs.querySelectorAll('[data-route]')].map(button => [button.dataset.route, button]));
  const remembered = new Map();
  const drawPages = new Set(['lineup', 'vault', 'club', 'recruit', 'log', 'market', 'wants']);
  const needsGroup = new Set([...drawPages, 'members', 'matches', 'tourneys', 'academy-cup', 'betting', 'major', 'profile', 'ledger', 'discussion']);
  const base = gid ? '/cs-league/g/' + gid : '/cs-league/';
  let section, replaying = false, drawModule, revision = 0;

  function resolve(url) {
    const query = url.searchParams;
    const old = query.get('tab');
    if (query.has('match')) return 'matches';
    if (old === 'market' && query.get('view') === 'wants' && !query.has('listing') && !query.has('swap')) return 'wants';
    if (old === 'profile' && query.get('section') === 'ledger') return 'ledger';
    if (routes.has(old)) return old;
    if (url.pathname.endsWith('/draw') || url.pathname.endsWith('/draw/')) return 'recruit';
    return gid && token ? 'members' : 'players';
  }

  function address(route, source) {
    const url = new URL(base, location.href);
    if (route === 'wants') {
      url.searchParams.set('tab', 'market');
      url.searchParams.set('view', 'wants');
    } else if (route === 'ledger') {
      url.searchParams.set('tab', 'profile');
      url.searchParams.set('section', 'ledger');
    } else url.searchParams.set('tab', route);
    const keys = route === 'market' ? ['listing','swap','mine'] : route === 'matches' ? ['match'] :
      route === 'profile' ? ['section'] : ['lineup','vault','club'].includes(route) ? ['team'] : [];
    for (const key of [...keys, 'card']) {
      if (source?.searchParams.has(key)) url.searchParams.set(key, source.searchParams.get(key));
    }
    return url;
  }

  function apply(route, url, trigger = null) {
    const turn = ++revision;
    const item = routes.get(route);
    const area = item.closest('[data-pages]').dataset.pages;
    const samePage = section === route;
    section = route;
    remembered.set(area, route);
    for (const button of rail.querySelectorAll('[data-area]')) {
      const active = button.dataset.area === area;
      button.classList.toggle('selected', active);
      if (active) button.setAttribute('aria-current', 'true');
      else button.removeAttribute('aria-current');
    }
    for (const group of tabs.querySelectorAll('[data-pages]')) group.hidden = group.dataset.pages !== area;
    for (const button of routes.values()) {
      if (button === item) button.setAttribute('aria-current', 'page');
      else button.removeAttribute('aria-current');
    }
    const title = rail.querySelector('[data-area="' + area + '"] span').textContent;
    document.getElementById('workspaceTitle').textContent = title;
    document.title = title + ' · CS2 群内联赛';

    const drawing = drawPages.has(route);
    board.hidden = drawing;
    draw.hidden = !drawing;
    board.classList.toggle('workspace-overview', route === 'members');
    if (drawing) {
      tab = '';
      const showDrawPage = module => {
        if (revision !== turn) return;
        drawModule = module;
        module.showPage(route === 'wants' ? 'market' : route);
      };
      const showDrawError = error => {
        console.error(error);
        if (revision !== turn) return;
        const notice = document.getElementById('drawNotice');
        const retry = button('重新加载', () => location.reload(), 'outline small');
        notice.replaceChildren(document.createTextNode('页面加载失败。 '), retry);
        notice.hidden = false;
      };
      if (drawModule) {
        try { showDrawPage(drawModule); } catch (error) { showDrawError(error); }
      } else import('/cs-league/gacha/static/draw.js').then(showDrawPage).catch(showDrawError);
    } else {
      drawModule?.hidePage();
      replaying = true;
      try {
        if (route === 'ledger') {
          routes.get('profile').click();
          showPersonalPage('ledger');
        } else if (route === 'matches' && url.searchParams.has('match') && window.CSMatchOpen) {
          const id = Number(url.searchParams.get('match'));
          if (Number.isSafeInteger(id) && id > 0) CSMatchOpen(id);
          else if (trigger !== item) item.click();
        } else if (trigger !== item) item.click();
        if (route === 'profile') {
          const page = url.searchParams.get('section');
          if (['trades', 'swaps', 'tourneys', 'matches'].includes(page)) profileSection(page);
        }
      } finally { replaying = false; }
    }
    const card = url.searchParams.get('card');
    if (card) refresh().then(() => {
      if (revision !== turn) return;
      if (card.startsWith('coach-')) openAnyCard({ kind: 'coach', pid: card });
      else openCard(card);
    });
    else if (document.getElementById('detail').open) document.getElementById('detail').close();
    if (!samePage && !card) window.scrollTo(0, 0);
  }

  function open(route, { source, replace = false, trigger = null } = {}) {
    if (!routes.has(route) || ((!gid || !token) && needsGroup.has(route))) route = 'players';
    const url = address(route, source);
    if (location.href !== url.href) history[replace ? 'replaceState' : 'pushState'](null, '', url);
    apply(route, url, trigger);
  }

  function follow(href) {
    const next = new URL(href, location.href);
    if (next.origin !== location.origin || ![base, base + '/', base + '/draw', base + '/draw/'].includes(next.pathname)) return false;
    if (!next.search || (next.hash && next.hash.slice(1) !== token)) return false;
    open(next.searchParams.has('card') && !next.searchParams.has('tab') ? section : resolve(next), { source: next });
    return true;
  }

  window.CSWorkspace = { open, follow };
  tabs.addEventListener('click', event => {
    if (replaying) return;
    const button = event.target.closest('[data-route]');
    if (button) open(button.dataset.route, { trigger: button });
  }, true);
  rail.addEventListener('click', event => {
    const button = event.target.closest('[data-area]');
    if (!button) return;
    const area = button.dataset.area;
    const first = tabs.querySelector('[data-pages="' + area + '"] [data-route]:not([hidden])');
    if (first) open(remembered.get(area) || first.dataset.route);
  });
  document.addEventListener('click', event => {
    const anchor = event.target.closest('a[href]');
    if (!anchor || event.defaultPrevented || event.button !== 0 || event.metaKey || event.ctrlKey ||
        event.shiftKey || event.altKey || anchor.target || anchor.download) return;
    if (!follow(anchor.href)) return;
    event.preventDefault();
    anchor.closest('dialog[open]')?.close();
  });
  addEventListener('popstate', () => {
    const url = new URL(location.href);
    open(resolve(url), { source: url, replace: true });
  });
  document.getElementById('refresh').addEventListener('click', () => drawModule?.refreshPage());

  const entry = new URL(location.href);
  if (!gid || !token) {
    for (const button of rail.querySelectorAll('[data-area]')) button.hidden = !['library','community'].includes(button.dataset.area);
    for (const route of needsGroup) routes.get(route).hidden = true;
  }
  open(resolve(entry), { source: entry, replace: true });
})();
