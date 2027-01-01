const canvas = $('sky'),
  ctx = canvas.getContext('2d');
let W = 0,
  H = 0,
  dpr = 1,
  zoom = 1,
  tx = 0,
  ty = 0,
  points = [],
  lines = [],
  timelineCols = [],
  scale = 1,
  frame = 0,
  drag = null;
const tau = Math.PI * 2;
const clamp = (x, a, b) => Math.min(b, Math.max(a, x));
function resize() {
  W = canvas.clientWidth;
  H = canvas.clientHeight;
  dpr = Math.min(2, window.devicePixelRatio || 1);
  canvas.width = W * dpr;
  canvas.height = H * dpr;
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
}
function usable() {
  return W - (!$('detail').hidden && window.innerWidth > 640 ? 360 : 0);
}
function parseNodeYear(raw) {
  if (raw == null || raw === '') return null;
  if (typeof raw === 'number' && Number.isInteger(raw) && raw >= 1900 && raw <= 2100) return raw;
  const m = String(raw).match(/(?:^|\D)((?:19|20)\d{2})(?:\D|$)/);
  if (m) {
    const y = parseInt(m[1], 10);
    if (y >= 1900 && y <= 2100) return y;
  }
  const n = Number(raw);
  if (Number.isInteger(n) && n >= 1900 && n <= 2100) return n;
  return null;
}
function layoutTimeline() {
  timelineCols = [];
  if (!points.length) return;
  const buckets = new Map();
  for (const p of points) {
    const y = parseNodeYear(N[p.i]?.year);
    const key = y !== null ? y : 'unknown';
    if (!buckets.has(key)) buckets.set(key, []);
    buckets.get(key).push(p);
  }
  const keys = [...buckets.keys()].sort((a, b) => {
    if (a === 'unknown') return 1;
    if (b === 'unknown') return -1;
    return a - b;
  });
  const colW = 195;
  const rowH = 62;
  const midCol = (keys.length - 1) / 2;
  keys.forEach((key, ci) => {
    const colX = (ci - midCol) * colW;
    const colNodes = buckets.get(key);
    colNodes.sort(
      (a, b) =>
        b.rank - a.rank ||
        (N[b.i]?.oaCount || 0) - (N[a.i]?.oaCount || 0) ||
        String(N[a.i]?.t || '').localeCompare(String(N[b.i]?.t || ''), 'zh-CN'),
    );
    const midRow = (colNodes.length - 1) / 2;
    const staggerAmt = colNodes.length > 4 ? 14 : 0;
    colNodes.forEach((p, ri) => {
      p.x = colX + (staggerAmt ? (ri % 2 === 0 ? -staggerAmt : staggerAmt) : 0);
      p.y = (ri - midRow) * rowH;
    });
    timelineCols.push({
      label: key === 'unknown' ? '未知年份' : String(key),
      x: colX,
      unknown: key === 'unknown',
    });
  });
}
function layout() {
  resize();
  hover = null;
  $('hint').hidden = true;
  timelineCols = [];
  if (state.view === 'overview') {
    overview();
    return;
  }
  const index = new Map();
  points = shown.map((i, j) => {
    const p = { i, x: 0, y: 0, dx: 0, dy: 0, links: [], rank: 0, id: j };
    index.set(i, p);
    return p;
  });
  lines = edges.map((e) => {
    const a = index.get(e[0]),
      b = index.get(e[1]);
    a.links.push(b);
    b.links.push(a);
    return { a, b, e };
  });
  const components = [];
  for (const p of points) {
    if (p.group) continue;
    const group = [p];
    p.group = group;
    components.push(group);
    for (const q of group)
      for (const near of q.links)
        if (!near.group) {
          near.group = group;
          group.push(near);
        }
  }
  components.sort((a, b) => b.length - a.length);
  const aspect = clamp(usable() / Math.max(1, H), 0.65, 2.3);
  const size = Math.sqrt(points.length) * 43;
  const centers = [
    [0, 0],
    [-0.66, -0.56],
    [0.69, 0.52],
    [0.68, -0.61],
    [-0.67, 0.58],
    [-0.94, 0.04],
    [0.1, -0.86],
    [0.08, 0.87],
    [0.96, 0.04],
  ];
  components.forEach((group, g) => {
    const c = centers[g] || [Math.cos(g * 2.4), Math.sin(g * 2.4)];
    const cx = c[0] * size * aspect * 0.84,
      cy = c[1] * size * 0.78;
    group.sort((a, b) => b.links.length - a.links.length || a.i - b.i);
    group.forEach((p, j) => {
      p.rank = p.links.length;
      p.r = 3.1 + Math.min(10, 1.55 * Math.sqrt(p.rank)) + (N[p.i].h ? 1 : 0);
      if (N[p.i].a === 'stub') p.r *= 0.85;
      p.cx = cx;
      p.cy = cy;
      const r = 36 * Math.sqrt(j),
        angle = j * 2.39996 + g;
      p.x = cx + Math.cos(angle) * r;
      p.y = cy + Math.sin(angle) * r;
    });
  });
  if (state.layout === 'timeline') {
    layoutTimeline();
    fit();
    return;
  }
  // A settled layout at first paint. No continuous simulation when the chart is idle.
  const rounds = points.length > 300 ? 45 : 175;
  for (let step = 0; step < rounds; step++) {
    const cooling = 0.96 * (1 - step / rounds) + 0.04;
    for (let j = 0; j < points.length; j++) {
      const p = points[j];
      p.dx += ((p.cx - p.x) * 0.012) / aspect;
      p.dy += (p.cy - p.y) * 0.015;
      for (let k = 0; k < j; k++) {
        const q = points[k],
          dx = p.x - q.x,
          dy = p.y - q.y;
        const d2 = Math.max(0.1, dx * dx + dy * dy);
        const d = Math.sqrt(d2);
        const min = 40 + p.r + q.r;
        const f = (760 / (d2 + 80) + (d < min ? (min - d) * 0.24 : 0)) / d;
        p.dx += dx * f;
        p.dy += dy * f;
        q.dx -= dx * f;
        q.dy -= dy * f;
      }
    }
    for (const { a, b } of lines) {
      const dx = b.x - a.x,
        dy = b.y - a.y,
        d = Math.hypot(dx, dy) || 1;
      const f = ((d - (62 + a.r + b.r)) * 0.063) / d;
      a.dx += dx * f;
      a.dy += dy * f;
      b.dx -= dx * f;
      b.dy -= dy * f;
    }
    for (const p of points) {
      p.x += clamp(p.dx, -12, 12) * cooling;
      p.y += clamp(p.dy, -12, 12) * cooling;
      p.dx *= 0.52;
      p.dy *= 0.52;
    }
  }
  fit();
}
function fit() {
  if (state.view === 'overview') {
    fitOverview();
    return;
  }
  const x = points.map((p) => p.x),
    y = points.map((p) => p.y);
  const lo = Math.min(...x, 0),
    hi = Math.max(...x, 0),
    bot = Math.min(...y, 0),
    top = Math.max(...y, 0);
  const topPad = state.layout === 'timeline' && timelineCols.length ? 22 : 0;
  const w = Math.max(210, usable()),
    h = Math.max(120, H - 128 - topPad);
  scale = Math.max(
    0.08,
    Math.min(1.55, (w - Math.min(145, w * 0.2)) / (hi - lo + 35), h / (top - bot + 35)),
  );
  zoom = 1;
  tx = w / 2 - ((hi + lo) * scale) / 2;
  ty = (H + topPad) / 2 - ((bot + top) * scale) / 2;
  invalidate();
}
function invalidate() {
  if (!frame) frame = requestAnimationFrame(draw);
}
function glow(x, y, r, col, opacity) {
  const grad = ctx.createRadialGradient(x, y, 0, x, y, r);
  grad.addColorStop(0, col + opacity);
  grad.addColorStop(1, col + '00');
  ctx.fillStyle = grad;
  ctx.fillRect(x - r, y - r, 2 * r, 2 * r);
}
function starfield() {
  ctx.clearRect(0, 0, W, H);
  ctx.fillStyle = '#6c9ccb19';
  const unit = 28;
  for (let x = tx % unit; x < W; x += unit)
    for (let y = ty % unit; y < H; y += unit) ctx.fillRect(x, y, 1.2, 1.2);
  for (let j = 0; j < 280; j++) {
    const x = (((j * 4729.63 + tx * 0.07) % W) + W) % W,
      y = (((j * j * 763.37 + ty * 0.07) % H) + H) % H;
    ctx.fillStyle = j % 9 ? '#a1bce829' : '#add9fe55';
    ctx.fillRect(x, y, j % 9 ? 1 : 1.6, j % 9 ? 1 : 1.6);
  }
}
function draw() {
  frame = 0;
  if (state.tab !== 'map' || !W || !H) return;
  starfield();
  if (state.view === 'overview') {
    drawOverview();
    return;
  }
  $('pct').textContent = Math.round(zoom * 100) + '%';
  const active = hover ?? state.selected;
  const neighbors = active === null ? null : new Set((adj[active] || []).map(([i]) => i));
  const factor = zoom * scale;
  if (state.layout === 'timeline' && timelineCols.length) {
    ctx.save();
    ctx.font = '600 12px "Segoe UI","Microsoft YaHei UI",sans-serif';
    ctx.textAlign = 'center';
    ctx.textBaseline = 'middle';
    const pillY = 74;
    const pillH = 22;
    let lastPillRight = -Infinity;
    for (const col of timelineCols) {
      const sx = tx + col.x * factor;
      if (sx < -60 || sx > W + 60) continue;
      ctx.strokeStyle = col.unknown ? 'rgba(147, 165, 190, 0.14)' : 'rgba(119, 228, 209, 0.18)';
      ctx.lineWidth = 1;
      ctx.setLineDash([4, 6]);
      ctx.beginPath();
      ctx.moveTo(sx, pillY + pillH / 2 + 4);
      ctx.lineTo(sx, H - 20);
      ctx.stroke();
      ctx.setLineDash([]);
      const tw = ctx.measureText(col.label).width;
      const pw = Math.max(46, tw + 18);
      const pillLeft = sx - pw / 2;
      if (pillLeft < lastPillRight + 6) continue;
      lastPillRight = pillLeft + pw;
      ctx.fillStyle = 'rgba(16, 27, 45, 0.92)';
      ctx.beginPath();
      ctx.roundRect(pillLeft, pillY - pillH / 2, pw, pillH, 11);
      ctx.fill();
      ctx.strokeStyle = col.unknown ? 'rgba(147, 165, 190, 0.45)' : 'rgba(119, 228, 209, 0.48)';
      ctx.lineWidth = 1;
      ctx.stroke();
      ctx.fillStyle = col.unknown ? '#9fb3ce' : '#b6fff1';
      ctx.fillText(col.label, sx, pillY + 0.5);
    }
    ctx.restore();
  }
  for (const p of points) {
    p.sx = tx + p.x * factor;
    p.sy = ty + p.y * factor;
    p.sr = p.r * clamp(Math.sqrt(factor), 0.64, 1.6);
    if (p.rank >= 4) glow(p.sx, p.sy, Math.min(190, p.sr * 13), color(p.i), '12');
  }
  for (const { a, b, e } of lines) {
    const near = a.i === active || b.i === active;
    const c = e[2] === 'wikilink' ? color(a.i) : strokes[e[2]];
    const dx = b.sx - a.sx,
      dy = b.sy - a.sy,
      d = Math.hypot(dx, dy) || 1;
    const ux = dx / d,
      uy = dy / d,
      bend = Math.min(13, d * 0.07);
    const mx = (a.sx + b.sx) / 2 - uy * bend,
      my = (a.sy + b.sy) / 2 + ux * bend;
    ctx.lineWidth = near ? 1.8 : 1.05;
    ctx.strokeStyle = c + (near ? 'ee' : neighbors ? '19' : e[2] === 'cites' ? '60' : '76');
    ctx.beginPath();
    ctx.moveTo(a.sx, a.sy);
    ctx.quadraticCurveTo(mx, my, b.sx, b.sy);
    ctx.stroke();
    if ((near || shown.length < 30 || zoom > 1.8) && d > 23) {
      const ang = Math.atan2(b.sy - my, b.sx - mx),
        x = b.sx - Math.cos(ang) * (b.sr + 2),
        y = b.sy - Math.sin(ang) * (b.sr + 2);
      ctx.beginPath();
      ctx.moveTo(x - 6 * Math.cos(ang - 0.43), y - 6 * Math.sin(ang - 0.43));
      ctx.lineTo(x, y);
      ctx.lineTo(x - 6 * Math.cos(ang + 0.43), y - 6 * Math.sin(ang + 0.43));
      ctx.stroke();
    }
  }
  const labelList = [];
  for (const p of points) {
    const i = p.i,
      n = N[i],
      x = p.sx,
      y = p.sy,
      r = p.sr,
      c = color(i);
    if (x < -30 || y < -30 || x > W + 30 || y > H + 30) continue;
    const chosen = active === i || state.selected === i;
    const dim = neighbors && !chosen && !neighbors.has(i);
    ctx.globalAlpha = dim ? 0.23 : 1;
    if (!dim) glow(x, y, r * 3.3, c, chosen ? 'ae' : p.rank > 3 ? '70' : '36');
    ctx.strokeStyle = c;
    ctx.lineWidth = chosen ? 2 : 1.45;
    if (chosen || p.rank >= 7 || n.gap) {
      ctx.beginPath();
      ctx.arc(x, y, r + (chosen ? 5 : 3.1), 0, tau);
      ctx.strokeStyle = c + (chosen ? 'ee' : '77');
      ctx.lineWidth = 1;
      ctx.stroke();
    }
    if (n.a === 'stub') ctx.setLineDash([2.7, 2.1]);
    ctx.strokeStyle = c;
    ctx.lineWidth = 1.5;
    ctx.beginPath();
    ctx.arc(x, y, r, 0, tau);
    ctx.fillStyle = n.c === 'cold' || n.a === 'stub' || n.c === 'warm' ? '#101e31' : c;
    ctx.fill();
    ctx.stroke();
    ctx.setLineDash([]);
    if (n.c === 'warm') {
      ctx.fillStyle = c;
      ctx.beginPath();
      ctx.arc(x, y, r, Math.PI / 2, 1.5 * Math.PI);
      ctx.fill();
    }
    if (n.c === 'cold' && n.a !== 'stub') {
      ctx.fillStyle = c + '36';
      ctx.beginPath();
      ctx.arc(x, y, r * 0.68, 0, tau);
      ctx.fill();
    }
    if (!dim && state.labels) labelList.push(p);
    ctx.globalAlpha = 1;
  }
  labelList.sort(
    (a, b) => Number(b.i === active) - Number(a.i === active) || b.rank - a.rank || a.i - b.i,
  );
  const boxes = points.map((p) => [
    p.sx - p.sr - 2,
    p.sy - p.sr - 2,
    p.sx + p.sr + 2,
    p.sy + p.sr + 2,
  ]);
  const labels = [];
  boxes.push([0, 0, Math.min(418, W), 68], [0, H - 68, 242, H], [W - 225, H - 55, W, H]);
  if (state.layout === 'timeline' && timelineCols.length) boxes.push([0, 60, W, 90]);
  let used = 0;
  for (const p of labelList) {
    const selected = p.i === active,
      major = p.rank >= 4;
    if (!selected && used > Math.max(12, Math.min(54, Math.floor((W * H) / 30000))) * zoom) break;
    const size = selected ? 15 : major ? 14 : 12;
    ctx.font = (major ? '600 ' : '400 ') + size + 'px "Segoe UI","Microsoft YaHei UI",sans-serif';
    const raw = N[p.i].t.replace(/\s+/g, ' ');
    let text = raw;
    const max = selected ? 260 : major ? 160 : 122;
    if (ctx.measureText(text).width > max) {
      text = text.slice(0, 34);
      while (text.length > 2 && ctx.measureText(text + '…').width > max) text = text.slice(0, -1);
      text += '…';
    }
    const w = ctx.measureText(text).width,
      h = size + 6,
      r = p.sr + 6;
    for (const [x, y] of [
      [p.sx - w / 2, p.sy + r],
      [p.sx - w / 2, p.sy - r - h],
      [p.sx + r, p.sy - h / 2],
      [p.sx - r - w, p.sy - h / 2],
    ]) {
      if (x < 5 || x + w > W - 5 || y < 4 || y + h > H - 6) continue;
      const overlaps = ([l, t, right, b]) => x < right && x + w > l && y < b && y + h > t;
      if (labels.some(overlaps)) continue;
      if (!selected && boxes.some(overlaps) && !(p === p.group[0] && p.rank >= 4 && W > 700))
        continue;
      labels.push([x - 6, y - 3, x + w + 6, y + h + 3]);
      if (!selected && p === p.group[0] && p.rank >= 4 && W > 700) {
        ctx.fillStyle = '#0d1a2df0';
        ctx.beginPath();
        ctx.roundRect(x - 6, y - 3, w + 12, h + 5, 6);
        ctx.fill();
        ctx.strokeStyle = color(p.i) + '77';
        ctx.lineWidth = 1;
        ctx.stroke();
      }
      ctx.lineWidth = 4;
      ctx.strokeStyle = '#091323e8';
      ctx.lineJoin = 'round';
      ctx.strokeText(text, x, y + size);
      ctx.fillStyle = selected ? '#fff' : major ? '#e7f3ff' : '#b8cce2';
      ctx.fillText(text, x, y + size);
      used++;
      break;
    }
  }
}
function hit(x, y) {
  let best = null,
    d = Infinity;
  for (const p of points) {
    const dist = Math.hypot(x - p.sx, y - p.sy);
    if (dist < Math.max(12, p.sr + 4) && dist < d) {
      best = p;
      d = dist;
    }
  }
  return best;
}
function magnify(x, y, z) {
  z = clamp(z, 0.22, state.view === 'overview' ? 64 : 8);
  tx = x - ((x - tx) * z) / zoom;
  ty = y - ((y - ty) * z) / zoom;
  zoom = z;
  invalidate();
}
$('plus').onclick = () => magnify(usable() / 2, H / 2, zoom * 1.25);
$('minus').onclick = () => magnify(usable() / 2, H / 2, zoom / 1.25);
$('pct').onclick = $('fit').onclick = fit;
$('labels').onclick = () => {
  state.labels = !state.labels;
  $('labels').classList.toggle('off', !state.labels);
  invalidate();
};
canvas.onwheel = (e) => {
  e.preventDefault();
  magnify(e.offsetX, e.offsetY, zoom * Math.exp(-e.deltaY * 0.0014));
};
canvas.onpointerdown = (e) => {
  $('hint').hidden = true;
  canvas.setPointerCapture(e.pointerId);
  drag = { p: hit(e.offsetX, e.offsetY), x: e.offsetX, y: e.offsetY, moved: false };
  canvas.style.cursor = 'grabbing';
};
canvas.onpointermove = (e) => {
  const x = e.offsetX,
    y = e.offsetY;
  if (drag) {
    const dx = x - drag.x,
      dy = y - drag.y;
    if (!drag.moved && Math.hypot(dx, dy) < 4) return;
    drag.moved = true;
    drag.x = x;
    drag.y = y;
    if (drag.p) {
      drag.p.x += dx / (scale * zoom);
      drag.p.y += dy / (scale * zoom);
    } else {
      tx += dx;
      ty += dy;
    }
    invalidate();
    return;
  }
  const p = hit(x, y),
    i = p?.i ?? null;
  if (hover !== i) {
    hover = i;
    invalidate();
  }
  canvas.style.cursor = p ? 'pointer' : 'grab';
  $('hint').hidden = !p;
  if (p) {
    const h = $('hint');
    h.textContent = p.tile
      ? p.caption
      : N[i].t +
        '  ·  ' +
        src(i) +
        '  /  ' +
        label(i) +
        (N[i].domain ? '  ·  ' + N[i].domain : '') +
        '  ·  ' +
        N[i].degree +
        ' 条关系';
    h.style.left = Math.max(4, Math.min(x + 16, W - h.offsetWidth - 8)) + 'px';
    h.style.top = Math.max(4, Math.min(y + 18, H - h.offsetHeight - 8)) + 'px';
  }
};
canvas.onpointerleave = () => {
  hover = null;
  $('hint').hidden = true;
  invalidate();
};
canvas.onpointercancel = () => {
  drag = null;
};
canvas.onpointerup = (e) => {
  const p = drag?.p,
    clicked = drag && !drag.moved;
  drag = null;
  canvas.style.cursor = 'grab';
  hover = null;
  if (clicked && p) {
    if (p.tile) {
      openTile(p);
      return;
    }
    if (lastFocus?.i === p.i && performance.now() - lastFocus.t < 360) focusNode(p.i);
    else detail(p.i);
    lastFocus = { i: p.i, t: performance.now() };
  } else if (clicked) closeDetail();
};
window.addEventListener('resize', () => {
  if (state.tab === 'map') {
    resize();
    if (state.view === 'overview') overview();
    else fit();
  }
});
