'use strict';
const PlayerTraining = (() => {
  const labels = { IGL: '指挥', AWPer: '狙击', Entry: '突破', Lurker: '自由人', Support: '辅助' };
  const sum = values => Object.values(values || {}).reduce((a, b) => a + b, 0);
  const scaleOf = plan => plan.scale || 400;
  const star = (points, scale = 400) => (points / scale).toFixed(5).replace(/(\.\d{2}\d*?)0+$/, '$1');
  const room = (plan, role) => Math.max(0, Math.round((plan.caps[role] - plan.base[role]) * scaleOf(plan)));
  const effective = (plan, p, role) => Math.min(room(plan, role), p?.roles?.[role] || 0);
  const slot = (plan, p, role) => plan ? plan.base[role] + effective(plan, p, role) / scaleOf(plan) : null;
  function meter(label, value, max) {
    const bar = document.createElement('progress');
    bar.max = Math.max(1, max);
    bar.value = value;
    bar.setAttribute('aria-label', label);
    return bar;
  }
  function summary(plan, p, role) {
    if (!plan) return '';
    const earned = sum(p?.roles), pending = sum(p?.pending);
    if (role) {
      const waiting = p?.pending?.[role] || 0, settled = effective(plan, p, role);
      if (waiting) return '待结算 +' + star(waiting, scaleOf(plan)) + '★';
      if (settled >= room(plan, role)) return '本位已达培养上限';
      if (earned + pending >= plan.budget) return '个人培养额度已满';
      return settled ? '本位已培养 +' + star(settled, scaleOf(plan)) + '★' : '本位尚未训练';
    }
    if (pending) return '待结算 +' + star(pending, scaleOf(plan)) + '★';
    if (earned >= plan.budget) return '培养已满';
    return earned ? '已培养 +' + star(earned, scaleOf(plan)) + '★' : '尚未训练';
  }
  function attributes(position, context) {
    const details = el('details', 'training-attrs');
    const select = el('select');
    select.setAttribute('aria-label', '训练属性位置');
    for (const [role, label] of Object.entries(labels)) select.add(new Option(label, role));
    select.value = position || 'IGL';
    const rows = el('div');
    let data, loading = false;
    function render() {
      rows.replaceChildren();
      for (const [label, base, current, after] of data[select.value]) {
        const row = el('div');
        row.append(el('span', '', label), el('span', '', base.toFixed(2)), el('b', '', current.toFixed(2)),
          el('span', '', after.toFixed(2)));
        rows.append(row);
      }
    }
    select.addEventListener('change', () => { if (data) render(); });
    details.addEventListener('toggle', async () => {
      if (!details.open || data || loading) return;
      loading = true;
      rows.textContent = '读取中…';
      try {
        const path = [context.gid, context.uid, context.pid].map(encodeURIComponent).join('/');
        const res = await fetch('/cs-league/training/' + path, {headers:{Authorization:'Bearer ' + context.token},cache:'no-store'});
        if (!res.ok) throw Error();
        data = await res.json();
        render();
      } catch { rows.textContent = '读取失败，可收起后重试。'; }
      finally { loading = false; }
    });
    const header = el('div', 'training-attr-head');
    for (const label of ['属性', '基础', '已生效', '结算后']) header.append(el('span', '', label));
    details.append(el('summary', '', '查看各位置训练属性'), select, header, rows);
    return details;
  }
  function panel(plan, progress, position, playerName, context) {
    const section = el('section', 'training-panel');
    const p = progress || {}, earned = sum(p.roles), pending = sum(p.pending);
    const remaining = Math.max(0, plan.budget - earned - pending);
    const scale = scaleOf(plan), stars = points => star(points, scale);
    const legend = plan.max_attribute_gain != null;
    const header = el('div', 'training-title');
    header.append(el('h3', '', '位置训练'), el('small', '', playerName || ''));
    section.append(header);
    const metrics = el('div', 'training-metrics');
    for (const [label, value, suffix] of [
      ['已生效', '+' + stars(earned), '★'], ['今日待结算', '+' + stars(pending), '★'], ['剩余可练', stars(remaining), '★']
    ]) {
      const cell = el('div');
      cell.append(el('small', '', label), el('strong', '', value + suffix));
      metrics.append(cell);
    }
    section.append(metrics);
    const week = p.week || 0;
    const line = el('div', 'training-week');
    line.append(el('b', '', week >= 40 ? '本周已满' : '本周有效地图'), el('span', '', week + ' / 40 张'));
    section.append(line, meter('本周有效地图', week, 40));
    const list = el('div', 'training-roles');
    for (const [role, label] of Object.entries(labels)) {
      const now = effective(plan, p, role), waiting = p.pending?.[role] || 0;
      const free = Math.max(0, room(plan, role) - now - waiting);
      const current = Math.round(plan.base[role] * scale) + now;
      const target = current + Math.min(room(plan, role) - now, waiting + remaining);
      const row = el('div', 'training-role' + (role === position ? ' current' : ''));
      const title = el('div', 'training-role-name');
      title.append(el('b', '', label));
      if (role === position) title.append(el('small', '', '所选位置'));
      const stats = el('div', 'training-role-values');
      const ceiling = plan.base[role] >= plan.caps[role] ? '培养上限 ' + plan.caps[role].toFixed(2) : '可至 ' + stars(target);
      stats.append(el('strong', '', stars(current) + '★'), el('small', '', '基础 ' + plan.base[role].toFixed(2) + ' · ' + ceiling));
      const fullTraining = Math.min(plan.budget, room(plan, role));
      if (fullTraining) {
        const level = Math.min(3, Math.floor(3 * now / fullTraining));
        const badge = el('small', 'training-level', '培养 ' + '★'.repeat(level) + '☆'.repeat(3 - level));
        badge.title = '本位已结算 ' + now + ' / ' + fullTraining + ' 张有效地图';
        badge.setAttribute('aria-label', '培养 ' + level + ' 星，共 3 星');
        stats.append(badge);
      }
      const status = waiting ? '待结算 +' + stars(waiting) + '★' :
        !fullTraining && legend ? '本位已达巅峰' :
        free === 0 ? '已到位置上限' : remaining === 0 ? '个人额度已满' : now ? '已生效 +' + stars(now) + '★' : '可训练';
      row.append(title, stats, el('span', waiting ? 'training-pending' : 'training-status', status));
      list.append(row);
    }
    section.append(list, el('p', 'training-foot', '每张有效地图 +' + stars(1) + '★，北京时间每天 00:00 结算。训练赛与挑战战队今日共 ' +
      (p.practice || 0) + '/6 张。五个位置共用个人 ' + stars(plan.budget) + '★ 额度，每周一重置周额度。' +
      (legend ? '传奇单项属性最多增加 ' + plan.max_attribute_gain + ' 点，最高 20。' : '')));
    if (context) section.append(attributes(position, context));
    return section;
  }
  return { panel, slot, summary, star };
})();
