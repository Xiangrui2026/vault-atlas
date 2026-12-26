let islands = [];
function hilbert(order, index) {
  let x = 0,
    y = 0;
  for (let s = 1, t = index; s < order; s *= 2, t >>= 2) {
    const rx = (t >> 1) & 1,
      ry = (t ^ rx) & 1;
    if (!ry) {
      if (rx) {
        x = s - 1 - x;
        y = s - 1 - y;
      }
      const tmp = x;
      x = y;
      y = tmp;
    }
    x += s * rx;
    y += s * ry;
  }
  return [(x + 0.5) / order, (y + 0.5) / order];
}
function partition(groups, x, y, w, h) {
  if (groups.length === 1) {
    islands.push({ ...groups[0], x, y, w, h });
    return;
  }
  if (!groups.length) return;
  const total = groups.reduce((a, b) => a + b.mass, 0);
  let n = 1,
    left = groups[0].mass;
  while (
    n < groups.length - 1 &&
    Math.abs(total / 2 - left) > Math.abs(total / 2 - left - groups[n].mass)
  )
    left += groups[n++].mass;
  const f = left / total;
  if (w >= h) {
    partition(groups.slice(0, n), x, y, w * f, h);
    partition(groups.slice(n), x + w * f, y, w * (1 - f), h);
  } else {
    partition(groups.slice(0, n), x, y, w, h * f);
    partition(groups.slice(n), x, y + h * f, w, h * (1 - f));
  }
}
// One tile is a stable, ordered page in SQLite. Never hydrate the global graph.
function overview() {
  points = [];
  lines = [];
  islands = [];
  if (!panorama) return;
  const pools = Object.entries(panorama.groups)
    .map(([s, total]) => ({
      s,
      total,
      mass: Math.sqrt(total) + 9,
    }))
    .sort((a, b) => b.mass - a.mass);
  partition(pools, 12, 64, Math.max(1, W - 24), Math.max(1, H - 122));
  for (const { x, y, w, h, s, total } of islands) {
    const n = Math.ceil(total / 100);
    const order = 2 ** Math.ceil(Math.log2(Math.sqrt(n) * 4));
    for (let j = 0; j < n; j++) {
      const [a, b] = hilbert(order, Math.floor(((j + 0.5) * order * order) / n));
      const u = 2 * a - 1,
        v = 2 * b - 1;
      const size = Math.min(100, total - j * 100);
      points.push({
        i: s + '-' + j,
        tile: true,
        s,
        page: j,
        caption: name(s) + ' · ' + fmt(j * 100 + 1) + '–' + fmt(j * 100 + size) + ' · 点击查看',
        x: x + w * 0.5 + Math.max(0, w * 0.46 - 6) * u * Math.sqrt(1 - v * v * 0.5),
        y: y + h * 0.5 + 10 + Math.max(0, (h - 38) * 0.46) * v * Math.sqrt(1 - u * u * 0.5),
        r: clamp(Math.sqrt((w * h) / n) * 0.19, 2.2, 8) * (0.6 + 0.4 * Math.sqrt(size / 100)),
      });
    }
  }
  fitOverview();
}
function fitOverview() {
  tx = ty = 0;
  zoom = scale = 1;
  invalidate();
}
function drawOverview() {
  $('pct').textContent = Math.round(zoom * 100) + '%';
  ctx.save();
  for (const { x, y, w, h, s, total } of islands) {
    const x0 = x * zoom + tx,
      y0 = y * zoom + ty;
    const c = colors[s] || '#81ccff';
    ctx.fillStyle = c + '09';
    ctx.strokeStyle = c + '30';
    ctx.beginPath();
    ctx.roundRect(x0 + 3, y0 + 3, Math.max(0, w * zoom - 6), Math.max(0, h * zoom - 6), 14);
    ctx.fill();
    ctx.stroke();
    if (state.labels && w * zoom > 69 && h * zoom > 28) {
      ctx.fillStyle = c;
      ctx.font = '600 13px "Segoe UI",sans-serif';
      ctx.fillText(name(s) + ' · ' + fmt(total), x0 + 13, y0 + 24, w * zoom - 26);
    }
  }
  for (const p of points) {
    p.sx = p.x * zoom + tx;
    p.sy = p.y * zoom + ty;
    p.sr = clamp(p.r * Math.sqrt(zoom), 2, 23);
    if (p.sx < -25 || p.sy < -25 || p.sx > W + 25 || p.sy > H + 25) continue;
    ctx.fillStyle = p.i === hover ? '#fff' : (colors[p.s] || '#81ccff') + 'd6';
    ctx.beginPath();
    ctx.arc(p.sx, p.sy, p.sr, 0, tau);
    ctx.fill();
  }
  ctx.restore();
}
async function openTile(p) {
  const result = await api('tile', { ...filters(), sid: p.s, page: p.page }, 'detail');
  if (!result || state.view !== 'overview') return;
  merge('detail', result.nodes);
  const box = $('detail');
  box.hidden = false;
  box.scrollTop = 0;
  box.replaceChildren(
    button('close', '×', () => closeDetail()),
    el('h2', '', name(p.s)),
  );
  const pager = el('div', 'pager');
  const prev = button('', '上一页', () => openTile({ ...p, page: p.page - 1 }));
  const next = button('', '下一页', () => openTile({ ...p, page: p.page + 1 }));
  prev.disabled = !p.page;
  next.disabled = (p.page + 1) * 100 >= result.total;
  pager.append(prev, el('span', '', p.page + 1 + ' / ' + Math.ceil(result.total / 100)), next);
  box.append(pager);
  for (const i of result.ids) box.append(row(i));
}
