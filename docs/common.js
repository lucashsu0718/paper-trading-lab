// Shared by index.html (台股) and crypto.html (虛擬貨幣).
const COLOR = (k) => `var(--s-${k})`;
const nt = (x) => 'NT$' + d3.format(',.0f')(x);
const sgn = (x, d = 2) => (x > 0 ? '+' : x < 0 ? '-' : '') + d3.format(`,.${d}f`)(Math.abs(x));
const md = (iso) => { const [, m, d] = iso.split('-'); return `${+m}/${+d}`; };
const cls = (x) => (x > 0 ? 'up' : x < 0 ? 'down' : '');
const pctw = (x) => d3.format('.1~f')(+x) + '%';
const parse = d3.utcParse('%Y-%m-%d');

function el(tag, attrs = {}, text) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (k === 'class') e.className = v; else if (k === 'style') e.style.cssText = v; else e.setAttribute(k, v);
  }
  if (text != null) e.textContent = text;
  return e;
}

function table(id, cols, rows, empty) {
  const t = document.getElementById(id);
  t.replaceChildren();
  const tr = t.createTHead().insertRow();
  cols.forEach((c) => tr.appendChild(el('th', { class: c.num ? 'num' : '' }, c.label)));
  const tb = t.createTBody();
  if (!rows.length) {
    const td = tb.insertRow().insertCell();
    td.colSpan = cols.length; td.className = 'empty'; td.textContent = empty;
    return;
  }
  rows.forEach((r) => {
    const row = tb.insertRow();
    cols.forEach((c) => {
      const td = row.insertCell();
      const v = c.get(r);
      td.textContent = v == null ? '' : String(v);
      td.className = [c.num ? 'num' : '', c.why ? 'why' : '', c.cls ? c.cls(r) : ''].join(' ').trim();
    });
  });
}

function list(id, items, empty) {
  const box = document.getElementById(id);
  box.replaceChildren();
  if (!items.length) { box.appendChild(el('div', { class: 'empty' }, empty)); return; }
  items.forEach((it) => {
    const d = el('div', { class: 'item', style: `--c:${COLOR(it.k)}` });
    const h = el('div', { class: 'head' });
    h.append(el('span', { class: 'muted' }, it.date + '　'), el('span', { class: 'who' }, LABEL[it.k] || it.k));
    it.parts.forEach(([t, c]) => h.append(el('span', { class: c || '' }, t)));
    d.appendChild(h);
    if (it.body) d.appendChild(el('div', { class: 'body' }, it.body));
    box.appendChild(d);
  });
}

function lineChart(node, o) {
  node.replaceChildren();
  if (!o.rows.length) { node.appendChild(el('div', { class: 'empty' }, '還沒有資料')); return; }
  const W = Math.max(280, node.clientWidth || 600), H = o.height || 220;
  const svg = d3.select(node).append('svg').attr('width', W).attr('height', H).attr('role', 'img').attr('aria-label', o.label);
  let dom = o.yDomain;
  if (!dom) {
    const vals = o.rows.flatMap((r) => o.series.map((s) => r[s.key])).filter((v) => v != null && !Number.isNaN(v));
    let [a, b] = d3.extent(vals);
    if (a === b) { const p = Math.abs(a) * 0.02 || 1; a -= p; b += p; }
    const pad = (b - a) * 0.1; dom = [a - pad, b + pad];
  }
  const y = d3.scaleLinear().domain(dom).nice(5);
  const ticks = y.ticks(5);
  const meas = svg.append('g').attr('class', 'axis');
  const lw = d3.max(ticks, (t) => { const n = meas.append('text').text(o.yFmt(t)); const w = n.node().getComputedTextLength(); n.remove(); return w; }) || 30;
  meas.remove();
  const m = { t: 10, r: 12, b: 24, l: Math.ceil(lw) + 10 };
  const iw = W - m.l - m.r, ih = H - m.t - m.b;
  y.range([ih, 0]);
  let [d0, d1] = d3.extent(o.rows, (r) => r.date);
  if (+d0 === +d1) { d0 = d3.utcDay.offset(d0, -3); d1 = d3.utcDay.offset(d1, 3); }
  const x = d3.scaleUtc().domain([d0, d1]).range([0, iw]);
  const g = svg.append('g').attr('transform', `translate(${m.l},${m.t})`);
  g.append('g').attr('class', 'grid').selectAll('line').data(ticks).join('line').attr('x1', 0).attr('x2', iw).attr('y1', y).attr('y2', y);
  const ya = g.append('g').attr('class', 'axis').call(d3.axisLeft(y).tickValues(ticks).tickFormat(o.yFmt).tickSize(0));
  ya.select('.domain').remove(); ya.selectAll('text').attr('dx', -6);
  g.append('g').attr('class', 'axis').attr('transform', `translate(0,${ih})`)
    .call(d3.axisBottom(x).ticks(((d1 - d0) / 864e5) <= 20
      ? d3.utcDay.every(Math.max(1, Math.ceil(((d1 - d0) / 864e5) / Math.max(2, Math.floor(iw / 70)))))
      : Math.max(2, Math.min(6, Math.floor(iw / 80)))).tickFormat(d3.utcFormat('%-m/%-d')).tickSizeOuter(0));
  (o.refs || []).forEach((v) => g.append('line').attr('x1', 0).attr('x2', iw).attr('y1', y(v)).attr('y2', y(v)).style('stroke', 'var(--axis)').style('stroke-dasharray', '3,3'));
  o.series.forEach((s) => {
    const pts = o.rows.filter((r) => r[s.key] != null && !Number.isNaN(r[s.key]));
    const solid = pts.filter((r) => !r.live), live = pts.filter((r, i) => r.live || (pts[i + 1] && pts[i + 1].live));
    const line = d3.line().x((r) => x(r.date)).y((r) => y(r[s.key]));
    g.append('path').datum(solid).attr('fill', 'none').attr('d', line).style('stroke', s.color).style('stroke-width', 2).style('stroke-dasharray', s.dash || null);
    if (live.length > 1) g.append('path').datum(live).attr('fill', 'none').attr('d', line).style('stroke', s.color).style('stroke-width', 2).style('stroke-dasharray', '2,3');
    g.append('g').selectAll('circle').data(pts.filter((r, i) => pts.length <= 3 || r.live || i === pts.length - 1)).join('circle')
      .attr('cx', (r) => x(r.date)).attr('cy', (r) => y(r[s.key])).attr('r', 3.2).style('fill', s.color);
  });
  const tip = d3.select(node).append('div').attr('class', 'tip').style('display', 'none');
  const v = g.append('line').attr('y1', 0).attr('y2', ih).style('stroke', 'var(--axis)').style('display', 'none');
  const bis = d3.bisector((r) => r.date).center;
  g.append('rect').attr('width', iw).attr('height', ih).style('fill', 'transparent')
    .on('pointermove', (ev) => {
      const r = o.rows[bis(o.rows, x.invert(d3.pointer(ev)[0]))];
      if (!r) return;
      v.attr('x1', x(r.date)).attr('x2', x(r.date)).style('display', null);
      tip.style('display', null).selectAll('*').remove();
      tip.append('div').style('color', 'var(--muted)').text((o.tipDate || d3.utcFormat('%Y-%m-%d'))(r.date) + (r.live ? (o.liveText || '（盤中）') : ''));
      o.series.forEach((s) => {
        if (r[s.key] == null) return;
        const line = tip.append('div');
        line.append('span').attr('class', 'sw').style('background', s.color);
        line.append('span').text(`${s.name} ${(o.tipFmt || o.yFmt)(r[s.key])}`);
      });
      const tw = tip.node().offsetWidth;
      let left = m.l + x(r.date) + 12;
      if (left + tw > W) left = m.l + x(r.date) - tw - 12;
      tip.style('left', Math.max(0, left) + 'px').style('top', '6px');
    })
    .on('pointerleave', () => { tip.style('display', 'none'); v.style('display', 'none'); });
}

async function getJSON(path) {
  const r = await fetch(`${path}?_=${Date.now()}`, { cache: 'no-store' });
  if (!r.ok) throw new Error(`${path}: ${r.status}`);
  return r.json();
}
