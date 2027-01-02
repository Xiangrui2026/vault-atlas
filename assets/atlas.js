'use strict';
const $ = (id) => document.getElementById(id);
const requests = new Map(),
  pools = new Map();
const N = Object.create(null);
function merge(scope, rows = []) {
  pools.set(scope, rows);
  const alive = new Set();
  for (const group of pools.values()) for (const n of group) alive.add(n.u);
  for (const key of Object.keys(N)) if (!alive.has(key)) delete N[key];
  for (const n of rows) N[n.u] = n;
}
function notify(text, failure = false) {
  const box = $('notice');
  box.hidden = false;
  box.textContent = text;
  box.classList.toggle('error', failure);
  clearTimeout(notify.timer);
  notify.timer = setTimeout(() => (box.hidden = true), failure ? 6500 : 2600);
}
const notice = notify;
function cancel(slot) {
  requests.get(slot)?.abort();
  requests.delete(slot);
}
async function api(route, body = {}, slot = route) {
  cancel(slot);
  const control = new AbortController();
  requests.set(slot, control);
  try {
    const res = await fetch('/api/' + route, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-Vault-Atlas': '1' },
      body: JSON.stringify(body),
      signal: control.signal,
    });
    const result = await res.json();
    if (!res.ok) throw new Error(result.error || '查询失败');
    return control.signal.aborted ? null : result;
  } catch (e) {
    if (!control.signal.aborted) {
      const message =
        e.name === 'TypeError' ? '本地服务未连接，请双击「打开知识图谱.cmd」。' : e.message;
      if (route === 'discover' || route === 'queue') throw new Error(message);
      notify(message, true);
    }
    return null;
  } finally {
    if (requests.get(slot) === control) requests.delete(slot);
  }
}
const data = await api('init');
if (!data) throw new Error('无法连接知识库');
const S = data.sources;
const STUDY_SOURCE_KEYS = ['main', 'icloud', 'lectures', 'books', 'shared_vault'];
function getStudySources() {
  const matched = STUDY_SOURCE_KEYS.filter((k) => k in S);
  return new Set(matched.length ? matched : Object.keys(S));
}
function getResearchSources() {
  const out = new Set();
  if ('zotero' in S) out.add('zotero');
  if ('main' in S) out.add('main');
  return out.size ? out : new Set(Object.keys(S));
}
let D = data.domains || { total: 0, groups: [], projects: [] };
let TAXONOMY = data.taxonomy || [];
let pendingOverrides = data.pending_overrides_count || 0;
function applyDomainPayload(payload) {
  if (!payload) return;
  D = payload;
  if (Array.isArray(payload.taxonomy)) TAXONOMY = payload.taxonomy;
  if (typeof payload.pending_overrides_count === 'number')
    pendingOverrides = payload.pending_overrides_count;
  (D.groups || []).forEach((g, idx) => {
    if (!domainColors[g.name]) domainColors[g.name] = domainPalette[idx % domainPalette.length];
  });
  renderDomains();
  if (state.tab === 'board' && typeof renderDomainBoard === 'function') renderDomainBoard();
}
data.focus = data.options.focus || [];
const count = Object.fromEntries(Object.entries(S).map(([k, v]) => [k, v.count]));
let adj = Object.create(null);
const uid = (i) => i;
const STUDY_DISCIPLINES = [
  { key: 'chemistry', label: '化学', color: '#55dfcc' },
  { key: 'math', label: '数学', color: '#65a9ff' },
  { key: 'physics', label: '物理', color: '#ff92ad' },
  { key: 'cs_ai', label: 'AI & CS', color: '#af98ff' },
  { key: 'other', label: '通识与思考', color: '#e7c579' },
];
const DISCIPLINE_LABEL = Object.fromEntries(STUDY_DISCIPLINES.map((d) => [d.key, d.label]));
const filters = () => {
  const srcs = [...state.sources];
  if (state.stubs && 'refs' in S && !srcs.includes('refs')) srcs.push('refs');
  const f = {
    sources: srcs,
    temps: [...state.temps],
    rels: [...state.rels],
    stubs: state.stubs,
  };
  if (state.domain) f.domain = state.domain;
  else if (state.domainGroup) f.domain_group = state.domainGroup;
  if (state.project) f.project = state.project;
  if (state.discipline) f.discipline = state.discipline;
  return f;
};
const fmt = (n) => Number(n).toLocaleString('en-US');
const colors = {
  main: '#55dfcc',
  zotero: '#af98ff',
  icloud: '#65a9ff',
  papers: '#65cedf',
  lectures: '#ff92ad',
  books: '#e7c579',
  refs: '#ffae68',
  shared_vault: '#82e6a8',
};
const rels = {
  wikilink: '双链',
  contains: '包含',
  cites: '引用',
  depends_on: '依赖',
  equivalent: '等价',
  generalizes: '推广',
};
const strokes = {
  wikilink: '#54ccc3',
  contains: '#72aaff',
  cites: '#c19dfb',
  depends_on: '#f38b9f',
  equivalent: '#6adb98',
  generalizes: '#f5c169',
};
const domainPalette = [
  '#af98ff',
  '#65c8ff',
  '#ff92ad',
  '#f5c169',
  '#6adb98',
  '#ffae68',
  '#65cedf',
  '#d98cff',
  '#a8e063',
  '#ff8a80',
];
const domainColors = Object.create(null);
(D.groups || []).forEach((g, idx) => {
  domainColors[g.name] = domainPalette[idx % domainPalette.length];
});
const domainColor = (g) => {
  if (!g) return colors.zotero;
  if (domainColors[g]) return domainColors[g];
  let h = 0;
  for (let i = 0; i < g.length; i++) h = (h * 31 + g.charCodeAt(i)) >>> 0;
  return domainPalette[h % domainPalette.length];
};
const temperatures = { cold: '冷层', warm: '温层', hot: '热层', verified: '已核验' };
const kinds = { note: '笔记', source: '文献', section: '章节', item: '条目', concept: '概念' };
const color = (i) => {
  const n = N[i];
  if (!n) return '#87d8f4';
  if (state.mode !== 'study' && state.colorByDomain && n.domain_group)
    return domainColor(n.domain_group);
  return colors[n.s] || '#87d8f4';
};
const name = (s) => S[s].name;
const src = (i) => name(N[i].s);
const label = (i) =>
  N[i].a === 'stub'
    ? '虚引用'
    : N[i].pdfs !== undefined
      ? '书目'
      : N[i].toc
        ? 'PDF'
        : N[i].page
          ? '缓存页'
          : kinds[N[i].k];
const root = (i) => N[i].b ?? i;
function el(tag, cls = '', text = '') {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  e.textContent = text;
  return e;
}
function button(cls, text, fn) {
  const e = el('button', cls, text);
  e.onclick = fn;
  return e;
}
function icon(id, d) {
  $(id).innerHTML =
    '<svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><path d="' +
    d +
    '"/></svg>';
}
icon('glass', 'M20 20l-5-5 M17 10A7 7 0 1 1 3 10A7 7 0 0 1 17 10');
icon('menu', 'M3 6h18 M3 12h18 M3 18h18');
icon('minus', 'M5 12h14');
icon('plus', 'M5 12h14 M12 5v14');
icon('fit', 'M4 9V4h5 M15 4h5v5 M20 15v5h-5 M9 20H4v-5 M9 12h6 M12 9v6');
icon('labels', 'M4 7V4h16v3 M12 4v16 M8 20h8');
const opts = data.options;
const initialSources = data.focus.length
  ? new Set(opts.sources || Object.keys(S))
  : opts.sources
    ? new Set(opts.sources)
    : getStudySources();
let studySourcesBackup = new Set(initialSources);
const state = {
  mode: 'study',
  tab: 'map',
  view: data.focus.length ? 'focus' : 'trunk',
  layout: 'force',
  anchors: data.focus,
  radius: opts.radius || 1,
  limit: Math.min(500, opts.limit || 250),
  sources: new Set(initialSources),
  rels: new Set(opts.rels || Object.keys(rels)),
  temps: new Set(Object.keys(temperatures)),
  stubs: opts.stubs === true,
  selected: null,
  labels: true,
  page: 0,
  filter: 'all',
  gap: 'reading_gap',
  domainGroup: null,
  domain: null,
  project: null,
  discipline: null,
  colorByDomain: (D.groups || []).length > 0,
  batchMode: false,
  selectedUids: new Set(),
};
if (opts.cold === false) state.temps.delete('cold');
const historyStack = [];
let shown = [],
  edges = [],
  hover = null,
  lastFocus = null;
let panorama = null;
async function project() {
  if (
    (state.mode === 'study' && state.view === 'papers') ||
    (state.mode === 'research' && state.view === 'overview')
  )
    state.view = 'trunk';
  const view = state.view;
  hover = null;
  $('counter').textContent = '读取中…';
  $('backToBoard').hidden = !(state.tab === 'map' && state.mode === 'research');
  const pano = view === 'overview';
  const result = await api(
    pano ? 'panorama' : 'graph',
    { ...filters(), view, focus: state.anchors, radius: state.radius, limit: state.limit },
    'view',
  );
  if (!result || state.tab !== 'map') return;
  cancel('tile');
  merge('tile');
  merge('map', result.nodes);
  panorama = pano ? result : null;
  shown = result.ids || [];
  edges = (result.edges || []).map(([a, b, r]) => [shown[a], shown[b], r]);
  adj = Object.create(null);
  for (const i of shown) adj[i] = [];
  for (const [a, b] of edges) {
    adj[a].push([b]);
    adj[b].push([a]);
  }
  const ids = new Set(shown);
  $('empty').hidden = !!(pano ? result.total : shown.length);
  const viewPrefix =
    state.view === 'papers'
      ? '引用网络 · 仅显示存在互引关系的 ' +
        fmt(shown.length) +
        ' 篇论文 · ' +
        fmt(edges.length) +
        ' 条引用（查看全部请切回核心脉络或资料索引）'
      : state.view === 'ego' || state.view === 'focus'
        ? '关联展开（' +
          state.radius +
          ' 跳）· ' +
          fmt(shown.length) +
          ' 个节点 · ' +
          fmt(edges.length) +
          ' 条关系'
        : '核心脉络 · ' + fmt(shown.length) + ' 个节点 · ' + fmt(edges.length) + ' 条关系';
  $('counter').textContent = pano
    ? '全库分布 · ' + fmt(result.total) + ' 个节点  ·  点击分区展开'
    : viewPrefix + (shown.length >= state.limit ? '  ·  已达上限' : '');
  $('hops').hidden = !['ego', 'focus'].includes(state.view);
  for (const b of $('views').children) {
    const v = b.dataset.view;
    b.hidden =
      (state.mode === 'study' && v === 'papers') ||
      (state.mode === 'research' && v === 'overview');
    b.classList.toggle(
      'active',
      v === state.view || (state.view === 'focus' && v === 'ego'),
    );
  }
  for (const b of $('hops').children)
    b.classList.toggle('active', +b.dataset.radius === state.radius);
  $('back').hidden = !historyStack.length;
  syncLayoutToggle();
  if (state.selected !== null && !ids.has(state.selected) && !pano) closeDetail(false);
  layout();
}
function refresh() {
  cancel('view');
  layers();
  if (state.tab === 'map') project();
  else if (state.tab === 'studyBoard') renderStudyBoard();
  else if (state.tab === 'board') renderDomainBoard();
  else if (state.tab === 'list') catalog();
  else analysis();
}
function updateNavActive() {
  $('studyTab').classList.toggle(
    'active',
    (state.tab === 'map' || state.tab === 'studyBoard') && state.mode === 'study',
  );
  $('researchTab').classList.toggle(
    'active',
    state.tab === 'board' || (state.tab === 'map' && state.mode === 'research'),
  );
  $('listTab').classList.toggle('active', state.tab === 'list');
  $('gapTab').classList.toggle('active', state.tab === 'gap');
}
function tab(id) {
  cancel('view');
  state.tab = id;
  if (id !== 'list' && id !== 'gap') merge('list');
  if (id !== 'list') {
    state.batchMode = false;
    state.selectedUids.clear();
  }
  state.page = 0;
  for (const [key, body] of [
    ['map', 'map'],
    ['studyBoard', 'studyBoard'],
    ['board', 'domainBoard'],
    ['list', 'catalog'],
    ['gap', 'analysis'],
  ]) {
    $(body).hidden = key !== id;
  }
  $('backToBoard').hidden = !(id === 'map' && state.mode === 'research');
  syncLayoutToggle();
  updateNavActive();
  $('side').classList.remove('visible');
  closeDetail(false);
  refresh();
}
let studyOverviewCache = null;
function openStudyDrawerList(title, subtitle, items, accentColor) {
  const box = $('detail');
  box.hidden = false;
  box.replaceChildren();
  box.scrollTop = 0;
  const close = button('close', '×', () => closeDetail(false));
  close.setAttribute('aria-label', '关闭列表');
  const top = el('div', 'eyebrow');
  top.style.setProperty('--color', accentColor || '#65a9ff');
  top.append(el('i', 'swatch'), subtitle);
  box.append(close, top, el('h2', '', title));
  if (!items.length) {
    box.append(el('p', '', '当前分组暂无条目。'));
    return;
  }
  const list = el('div', 'shelfDrawerList');
  for (const it of items) {
    const btn = button('shelfRow', '', () => {
      state.mode = 'study';
      state.sources.add(it.source_id || 'main');
      state.view = 'ego';
      state.anchors = [it.uid];
      tab('map');
      setTimeout(() => detail(it.uid), 120);
    });
    const metaParts = [];
    if (it.hot_pages) metaParts.push('热层 ' + it.hot_pages + ' 页');
    else if (it.read_pages) metaParts.push('已读 ' + it.read_pages + ' 页');
    btn.append(
      el('strong', '', it.title),
      metaParts.length ? el('span', 'shelfReadBadge', metaParts.join(' · ')) : '',
    );
    list.append(btn);
  }
  box.append(list);
}
async function renderStudyBoard() {
  const host = $('studyBoard');
  if (!studyOverviewCache) {
    host.replaceChildren(el('div', 'studyLoading', '正在整理学科与书架总览…'));
    studyOverviewCache = await api('study-overview', {}, 'study-overview');
    if (!studyOverviewCache || state.tab !== 'studyBoard') return;
  }
  const ov = studyOverviewCache;
  host.replaceChildren();
  const head = el('div', 'boardHead');
  const titleWrap = el('div', 'boardTitleWrap');
  titleWrap.append(el('h2', '', '学科与书架总览'));
  const statusPill = el('span', 'syncStatus');
  statusPill.append(
    el('i', 'statusDot'),
    '主库笔记 ' +
      fmt(ov.total_notes) +
      ' 篇 · 教材与讲义 ' +
      fmt(ov.total_books) +
      ' 份 · 已精读 ' +
      fmt(ov.total_read_pages) +
      ' 页',
  );
  titleWrap.append(statusPill);
  const actions = el('div', 'boardActions');
  actions.append(
    button('action primary', '← 返回学习星图', () => {
      state.view = 'trunk';
      tab('map');
    }),
    button('action', '刷新统计', async () => {
      studyOverviewCache = null;
      renderStudyBoard();
    }),
  );
  head.append(titleWrap, actions);
  host.append(head);

  const grid = el('div', 'domainGrid');
  for (const d of ov.disciplines || []) {
    const card = el('article', 'domainCard' + (d.key === 'other' ? ' subdued' : ''));
    card.style.setProperty('--accent', d.color);
    card.style.setProperty('--color', d.color);

    const cHead = el('div', 'cardHead');
    const cTitle = el('div', 'cardTitle');
    cTitle.append(el('i', 'dot'), el('h3', '', d.label));
    const cStats = el('div', 'cardStats');
    cStats.append(
      el('span', 'statCount', fmt(d.notes_count) + ' 笔记 · ' + fmt(d.books_count) + ' 书'),
    );
    if (d.read_pages > 0) {
      cStats.append(
        el(
          'span',
          'statNotes',
          '已读 ' + fmt(d.read_pages) + ' 页' + (d.hot_pages ? ' · 热 ' + d.hot_pages : ''),
        ),
      );
    }
    cHead.append(cTitle, cStats);
    card.append(cHead);

    if (d.shelves && d.shelves.length) {
      const shWrap = el('div', 'subPills');
      for (const sh of d.shelves.slice(0, 10)) {
        const sb = button('subPill' + (sh.read_pages ? ' hasRead' : ''), '', () => {
          openStudyDrawerList(
            sh.label,
            d.label + ' · ' + sh.source_tag + '（' + fmt(sh.count) + ' 份）',
            sh.items,
            d.color,
          );
        });
        sb.title =
          sh.source_tag +
          ' · ' +
          sh.label +
          (sh.read_pages ? '（已读 ' + sh.read_pages + ' 页）' : '');
        sb.append(
          el('span', '', sh.source_tag + ' · ' + sh.label),
          el('small', '', fmt(sh.count)),
        );
        shWrap.append(sb);
      }
      card.append(shWrap);
    }

    if (d.recent_notes && d.recent_notes.length) {
      const rList = el('div', 'recentList');
      rList.append(el('div', 'recentLabel', '近期学习笔记'));
      for (const rn of d.recent_notes.slice(0, 3)) {
        const rb = button('recentItem', '', () => {
          state.mode = 'study';
          state.sources.add('main');
          state.view = 'ego';
          state.anchors = [rn.uid];
          tab('map');
          setTimeout(() => detail(rn.uid), 120);
        });
        rb.title = '打开笔记关联图谱：' + rn.title;
        rb.append(el('span', 'recentTitle', rn.title));
        rList.append(rb);
      }
      card.append(rList);
    }

    const foot = el('div', 'cardActions');
    foot.append(
      button('action primary', '进入本学科星图', () => {
        state.mode = 'study';
        state.discipline = d.key;
        state.domainGroup = null;
        state.domain = null;
        state.project = null;
        state.sources = getStudySources();
        state.view = 'trunk';
        tab('map');
      }),
    );
    if (d.notes_count > 0) {
      foot.append(
        button('action', '全部笔记 (' + fmt(d.notes_count) + ')', () => {
          openStudyDrawerList(
            d.label + ' · 主库笔记',
            '共 ' + fmt(d.notes_count) + ' 篇（点击任意笔记进入关联展开图谱）',
            d.all_notes.map((x) => ({ ...x, source_id: 'main' })),
            d.color,
          );
        }),
      );
    }
    if (d.books_count > 0) {
      foot.append(
        button('action', '全部书单 (' + fmt(d.books_count) + ')', () => {
          const allBooks = d.shelves.flatMap((sh) => sh.items);
          openStudyDrawerList(
            d.label + ' · 教材与讲义',
            '共 ' + fmt(allBooks.length) + ' 份（已精读置顶）',
            allBooks,
            d.color,
          );
        }),
      );
    }
    card.append(foot);
    grid.append(card);
  }
  host.append(grid);
}
function snapshotState() {
  return {
    mode: state.mode,
    tab: state.tab,
    view: state.view,
    anchors: [...state.anchors],
    radius: state.radius,
    layout: state.layout,
    sources: [...state.sources],
    domainGroup: state.domainGroup,
    domain: state.domain,
    project: state.project,
    discipline: state.discipline,
    colorByDomain: state.colorByDomain,
  };
}
function sameSnapshot(a, b) {
  if (!a || !b) return false;
  return (
    a.mode === b.mode &&
    a.tab === b.tab &&
    a.view === b.view &&
    a.radius === b.radius &&
    a.domainGroup === b.domainGroup &&
    a.domain === b.domain &&
    a.project === b.project &&
    a.discipline === b.discipline &&
    a.anchors.length === b.anchors.length &&
    a.anchors.every((v, idx) => v === b.anchors[idx])
  );
}
function pushHistory(snap) {
  if (!snap) return;
  const last = historyStack[historyStack.length - 1];
  if (sameSnapshot(last, snap)) return;
  historyStack.push(snap);
  if (historyStack.length > 40) historyStack.shift();
}
function switchToStudy() {
  historyStack.length = 0;
  state.mode = 'study';
  state.layout = 'force';
  state.domainGroup = null;
  state.domain = null;
  state.project = null;
  state.sources = new Set(studySourcesBackup.size ? studySourcesBackup : getStudySources());
  tab('map');
}
function switchToResearchBoard() {
  if (state.mode === 'study' && state.tab === 'map') studySourcesBackup = new Set(state.sources);
  historyStack.length = 0;
  state.mode = 'research';
  state.discipline = null;
  tab('board');
}
function enterResearchGraph({
  domainGroup = null,
  domain = null,
  project = null,
  focusUid = null,
  keepDomain = false,
} = {}) {
  const fromBoard = state.tab === 'board';
  const prev = fromBoard ? null : snapshotState();
  if (state.mode === 'study' && state.tab === 'map') studySourcesBackup = new Set(state.sources);
  if (fromBoard) historyStack.length = 0;
  state.mode = 'research';
  state.sources = getResearchSources();
  state.colorByDomain = true;
  if (!keepDomain) {
    state.domainGroup = domainGroup;
    state.domain = domain;
    state.project = project;
  }
  if (focusUid) {
    navigate('focus', [focusUid], prev, !fromBoard);
    detail(focusUid);
  } else {
    navigate('trunk', [], prev, !fromBoard);
  }
}
function jumpToStudyNote(noteUid) {
  const prev = snapshotState();
  state.mode = 'study';
  state.layout = 'force';
  state.sources = getStudySources();
  state.sources.add('main');
  studySourcesBackup = new Set(state.sources);
  state.domainGroup = null;
  state.domain = null;
  state.project = null;
  state.radius = 2;
  focusNode(noteUid, prev);
}
function jumpToResearchForNote(noteUid) {
  const prev = snapshotState();
  if (state.mode === 'study' && state.tab === 'map') studySourcesBackup = new Set(state.sources);
  state.mode = 'research';
  state.sources = getResearchSources();
  state.domainGroup = null;
  state.domain = null;
  state.project = null;
  state.colorByDomain = true;
  state.radius = 2;
  focusNode(noteUid, prev);
}
function navigate(view, anchors = [], preSnap = null, recordHistory = true) {
  if (recordHistory) {
    const snap = preSnap || snapshotState();
    const sameTarget =
      !preSnap &&
      state.tab === 'map' &&
      state.view === view &&
      view !== 'focus' &&
      state.anchors.length === anchors.length &&
      state.anchors.every((v, idx) => v === anchors[idx]);
    if (!sameTarget) pushHistory(snap);
  }
  points = [];
  lines = [];
  hover = null;
  panorama = null;
  state.view = view;
  state.anchors = [...anchors];
  tab('map');
}
function expandWithStubs(i) {
  const prev = snapshotState();
  state.stubs = true;
  if (state.radius < 1) state.radius = 1;
  syncLayoutToggle();
  focusNode(i, prev);
}
function focusNode(i, preSnap = null) {
  const snap = preSnap || snapshotState();
  const n = N[i];
  if (!n) {
    state.sources.add(i.split(':')[0]);
    state.temps = new Set(Object.keys(temperatures));
    state.stubs = true;
  } else {
    state.sources.add(n.s);
    state.temps.add(n.c);
    if (n.a === 'stub') state.stubs = true;
  }
  if (
    (state.domain && n?.domain !== state.domain) ||
    (state.domainGroup && n?.domain_group !== state.domainGroup) ||
    (state.project && !(n?.projects || []).includes(state.project))
  ) {
    state.domain = null;
    state.domainGroup = null;
    state.project = null;
  }
  navigate('focus', [i], snap, true);
  detail(i);
}
$('back').onclick = () => {
  const h = historyStack.pop();
  if (h) {
    points = [];
    lines = [];
    hover = null;
    panorama = null;
    state.mode = h.mode;
    state.view = h.view;
    state.anchors = [...(h.anchors || [])];
    state.radius = h.radius;
    state.layout = h.mode === 'research' ? h.layout || 'force' : 'force';
    if (Array.isArray(h.sources)) state.sources = new Set(h.sources);
    state.domainGroup = h.domainGroup ?? null;
    state.domain = h.domain ?? null;
    state.project = h.project ?? null;
    state.discipline = h.discipline ?? null;
    if (typeof h.colorByDomain === 'boolean') state.colorByDomain = h.colorByDomain;
    tab(h.tab);
  }
};
$('backToBoard').onclick = switchToResearchBoard;
function syncLayoutToggle() {
  const bar = $('layoutBar');
  const btn = $('layoutToggle');
  const stubBtn = $('stubToggle');
  if (!btn) return;
  if (state.mode !== 'research' && state.layout !== 'force') state.layout = 'force';
  const visible = state.tab === 'map' && state.mode === 'research' && state.view !== 'overview';
  if (bar) bar.hidden = !visible;
  btn.hidden = !visible;
  const on = state.layout === 'timeline';
  btn.classList.toggle('active', on);
  btn.setAttribute('aria-pressed', String(on));
  btn.textContent = on ? '时间轴 ✓' : '时间轴';
  btn.title = on ? '切换回力导向布局' : '按发表年份排列论文（时间轴视图）';
  if (stubBtn) {
    stubBtn.hidden = !visible;
    stubBtn.classList.toggle('active', state.stubs);
    stubBtn.setAttribute('aria-pressed', String(state.stubs));
    stubBtn.textContent = state.stubs ? '虚引用 ✓' : '虚引用';
    stubBtn.title = state.stubs
      ? '已开启库外虚引用（点击关闭）'
      : '开启后，展开邻域将同时显示库外虚引用节点';
  }
}
$('layoutToggle').onclick = () => {
  state.layout = state.layout === 'timeline' ? 'force' : 'timeline';
  syncLayoutToggle();
  if (state.tab === 'map' && state.view !== 'overview') layout();
};
if ($('stubToggle')) {
  $('stubToggle').onclick = () => {
    state.stubs = !state.stubs;
    syncLayoutToggle();
    state.page = 0;
    refresh();
  };
}
syncLayoutToggle();
for (const b of $('views').children)
  b.onclick = () => {
    if (b.dataset.view === 'overview' && state.mode === 'study') tab('studyBoard');
    else navigate(b.dataset.view);
  };
for (const b of $('hops').children)
  b.onclick = () => {
    state.radius = +b.dataset.radius;
    if (state.selected !== null) focusNode(state.selected);
    else if (state.view !== 'focus') navigate('ego');
    else refresh();
  };
$('studyTab').onclick = switchToStudy;
$('researchTab').onclick = switchToResearchBoard;
$('listTab').onclick = () => tab('list');
$('gapTab').onclick = () => tab('gap');
$('menu').onclick = () => {
  if (window.innerWidth <= 900) {
    $('side').classList.toggle('visible');
  } else {
    document.body.classList.toggle('side-collapsed');
    if (state.tab === 'map') {
      resize();
      fit();
    }
  }
};
function syncSidebarLayout() {
  const isResearch = state.tab === 'board' || (state.tab === 'map' && state.mode === 'research');
  const srcSec = $('sourceSection');
  const domSec = $('domainSection');
  const advSlot = $('advSourceSlot');
  if (isResearch) {
    if (srcSec.parentElement !== advSlot) {
      srcSec.classList.add('subSec');
      advSlot.append(srcSec);
    }
  } else {
    if (srcSec.parentElement !== $('side')) {
      srcSec.classList.remove('subSec');
      $('side').insertBefore(srcSec, domSec);
    }
  }
  const nonDefault =
    state.rels.size < Object.keys(rels).length ||
    state.temps.size < Object.keys(temperatures).length ||
    !state.stubs;
  $('advFilterDot').hidden = !nonDefault;
}
function layers() {
  syncSidebarLayout();
  const isStudy = (state.tab === 'map' || state.tab === 'studyBoard') && state.mode === 'study';
  const srcBox = $('sources');
  srcBox.replaceChildren();
  $('stubs').style.setProperty('--color', colors.refs);
  $('stubs').setAttribute('aria-pressed', state.stubs);
  $('stubs').classList.toggle('off', !state.stubs);
  $('stubs').querySelector('small').textContent = fmt(data.stats.stubs);

  const sourceGroups = [
    {
      key: 'notes',
      label: '我的笔记',
      color: colors.main,
      ids: ['main'].filter((id) => id in S),
      studyVisible: true,
    },
    {
      key: 'textbooks',
      label: '教材与讲义',
      color: colors.icloud,
      ids: ['icloud', 'lectures', 'books'].filter((id) => id in S),
      studyVisible: true,
    },
    {
      key: 'shared',
      label: '笔记共享库',
      color: colors.shared_vault,
      ids: ['shared_vault'].filter((id) => id in S),
      studyVisible: true,
    },
    {
      key: 'research',
      label: '科研论文',
      color: colors.zotero,
      ids: ['zotero', 'papers'].filter((id) => id in S),
      studyVisible: false,
    },
  ].filter((g) => g.ids.length > 0 && (!isStudy || g.studyVisible));

  for (const g of sourceGroups) {
    const on = g.ids.some((id) => state.sources.has(id));
    const totalAmount = g.ids.reduce((acc, sid) => {
      const f = S[sid].files;
      return acc + (f.note || f.record || f.pdf || count[sid] || 0);
    }, 0);
    const b = button('layer' + (on ? '' : ' off'), '', () => {
      if (on) g.ids.forEach((id) => state.sources.delete(id));
      else g.ids.forEach((id) => state.sources.add(id));
      if (isStudy) studySourcesBackup = new Set(state.sources);
      state.page = 0;
      refresh();
    });
    b.setAttribute('aria-pressed', on);
    b.style.setProperty('--color', g.color || '#91dcf7');
    b.title = g.ids.map((sid) => name(sid)).join(' + ');
    b.append(
      el('i', 'dot'),
      el('span', '', g.label),
      el('small', '', fmt(totalAmount)),
      el('i', 'switch'),
    );
    srcBox.append(b);
  }
  function chips(id, set, items) {
    $(id).replaceChildren();
    for (const [key, title] of Object.entries(items)) {
      const on = set.has(key);
      const b = button('chip' + (on ? '' : ' off'), '', () => {
        if (on) set.delete(key);
        else set.add(key);
        state.page = 0;
        refresh();
      });
      b.setAttribute('aria-pressed', on);
      const i = el('i');
      i.style.setProperty('--color', strokes[key]);
      if (id === 'states') {
        i.className = 'round';
        i.style.background =
          key === 'cold'
            ? 'none'
            : key === 'warm'
              ? 'linear-gradient(90deg,#a6c7e0 50%,transparent 50%)'
              : key === 'hot'
                ? '#a6c7e0'
                : '#77e4d1';
      }
      b.append(i, title);
      $(id).append(b);
    }
  }
  chips('relations', state.rels, rels);
  chips('states', state.temps, temperatures);
  renderDisciplines();
  renderDomains();
}
function renderDisciplines() {
  const sec = $('disciplineSection');
  const isStudy = (state.tab === 'map' || state.tab === 'studyBoard') && state.mode === 'study';
  sec.hidden = !isStudy;
  if (sec.hidden) return;
  const box = $('disciplines');
  box.replaceChildren();
  for (const d of STUDY_DISCIPLINES) {
    const on = state.discipline === d.key;
    const b = button('discChip' + (on ? ' active' : ''), '', () => {
      state.discipline = on ? null : d.key;
      state.page = 0;
      if (state.tab === 'studyBoard') {
        state.view = 'trunk';
        tab('map');
      } else {
        refresh();
      }
    });
    b.style.setProperty('--color', d.color);
    b.append(el('i', 'dot'), el('span', '', d.label));
    box.append(b);
  }
}
function renderDomains() {
  const sec = $('domainSection');
  const isStudy = (state.tab === 'map' || state.tab === 'studyBoard') && state.mode === 'study';
  const hasGroups = (D.groups || []).length > 0;
  const hasProjects = (D.projects || []).length > 0;
  sec.hidden = isStudy || (!hasGroups && !hasProjects);
  const chip = $('domainChip');
  const activeLabel = [
    state.discipline ? '学科：' + (DISCIPLINE_LABEL[state.discipline] || state.discipline) : '',
    state.domain || state.domainGroup,
    state.project,
  ]
    .filter(Boolean)
    .join(' · ');
  chip.hidden = !activeLabel || state.tab !== 'map';
  if (activeLabel) chip.textContent = activeLabel + ' ×';
  if (sec.hidden) return;
  $('colorByDomain').classList.toggle('active', state.colorByDomain);
  const box = $('domains');
  box.replaceChildren();
  for (const g of D.groups || []) {
    const activeGroup = state.domainGroup === g.name;
    const exactGroup = activeGroup && !state.domain;
    const b = button('domainItem' + (exactGroup ? ' active' : ''), '', () => {
      if (state.tab === 'board') {
        enterResearchGraph({ domainGroup: g.name });
        return;
      }
      if (exactGroup) {
        state.domainGroup = null;
        state.domain = null;
      } else {
        state.domainGroup = g.name;
        state.domain = null;
        state.sources.add('zotero');
      }
      state.page = 0;
      refresh();
    });
    b.style.setProperty('--color', domainColor(g.name));
    b.title = g.name + ' (' + g.count + ')';
    b.append(el('i', 'dot'), el('span', '', g.name), el('small', '', fmt(g.count)));
    box.append(b);
    if (activeGroup && g.subs?.length) {
      const subWrap = el('div', 'domainSubs');
      for (const sub of g.subs) {
        const activeSub = state.domain === sub.name;
        const sb = button('domainSub' + (activeSub ? ' active' : ''), '', () => {
          if (state.tab === 'board') {
            enterResearchGraph({ domainGroup: g.name, domain: sub.name });
            return;
          }
          state.domainGroup = g.name;
          state.domain = activeSub ? null : sub.name;
          state.sources.add('zotero');
          state.page = 0;
          refresh();
        });
        sb.style.setProperty('--color', domainColor(g.name));
        sb.title = sub.name + ' (' + sub.count + ')';
        sb.append(el('span', '', sub.label), el('small', '', fmt(sub.count)));
        subWrap.append(sb);
      }
      box.append(subWrap);
    }
  }
  const pWrap = $('projectsWrap');
  const pBox = $('projects');
  pWrap.hidden = !hasProjects;
  pBox.replaceChildren();
  for (const p of D.projects || []) {
    const on = state.project === p.name;
    const pb = button('projectChip' + (on ? ' active' : ''), p.name + ' · ' + fmt(p.count), () => {
      if (state.tab === 'board') {
        enterResearchGraph({ project: p.name });
        return;
      }
      state.project = on ? null : p.name;
      if (state.project) state.sources.add('zotero');
      state.page = 0;
      refresh();
    });
    pBox.append(pb);
  }
  const applyBtn = $('applyOverrides');
  if (applyBtn) {
    applyBtn.hidden = !(pendingOverrides > 0);
    if (pendingOverrides > 0) applyBtn.textContent = '应用暂存微调 (' + pendingOverrides + ')';
  }
}
async function syncZoteroAction(btn) {
  if (btn && btn.disabled) return;
  const orig = btn ? btn.textContent : '';
  if (btn) {
    btn.disabled = true;
    btn.textContent = '同步中…';
  }
  try {
    const res = await api('zotero-sync', {}, 'zotero-sync');
    if (res) {
      applyDomainPayload(res.domains);
      if (res.stats) {
        if ($('numN')) $('numN').textContent = fmt(res.stats.nodes);
        if ($('numE')) $('numE').textContent = fmt(res.stats.edges);
      }
      const ch = res.changes || {};
      const delta = (ch.added || 0) + (ch.changed || 0) + (ch.moved || 0) + (ch.missing || 0);
      notify(delta ? 'Zotero 领域已同步（变更 ' + delta + ' 项）' : 'Zotero 领域已是最新');
      refresh();
      if (state.selected) detail(state.selected);
    }
  } finally {
    if (btn) {
      btn.disabled = false;
      btn.textContent = orig;
    }
  }
}
async function applyOverridesAction(btn) {
  if (btn && btn.disabled) return;
  if (btn) {
    btn.disabled = true;
    btn.textContent = '应用中…';
  }
  try {
    const res = await api('zotero-apply-overrides', {}, 'zotero-apply');
    if (res) {
      applyDomainPayload(res.domains);
      notify(res.message || '已应用暂存微调');
      refresh();
      if (state.selected) detail(state.selected);
    }
  } finally {
    if (btn) btn.disabled = false;
    renderDomains();
  }
}
$('syncZotero').onclick = () => syncZoteroAction($('syncZotero'));
$('applyOverrides').onclick = () => applyOverridesAction($('applyOverrides'));
$('allDisciplines').onclick = () => {
  state.discipline = null;
  state.page = 0;
  refresh();
};
$('allDomains').onclick = $('domainChip').onclick = () => {
  state.domainGroup = null;
  state.domain = null;
  state.project = null;
  state.discipline = null;
  state.page = 0;
  refresh();
};
$('colorByDomain').onclick = () => {
  state.colorByDomain = !state.colorByDomain;
  layers();
  if (state.tab === 'map') invalidate();
  else refresh();
};
$('all').onclick = () => {
  state.sources = new Set(Object.keys(S));
  state.stubs = true;
  if (state.tab === 'map' && state.mode === 'study') studySourcesBackup = new Set(state.sources);
  refresh();
};
$('stubs').onclick = () => {
  state.stubs = !state.stubs;
  state.page = 0;
  refresh();
};
$('resetLinks').onclick = () => {
  state.rels = new Set(Object.keys(rels));
  refresh();
};
$('clear').onclick = () => {
  state.temps = new Set(Object.keys(temperatures));
  state.rels = new Set(Object.keys(rels));
  state.sources = state.mode === 'study' ? getStudySources() : getResearchSources();
  state.stubs = true;
  state.domainGroup = null;
  state.domain = null;
  state.project = null;
  state.discipline = null;
  navigate('trunk');
};
if ($('numN')) $('numN').textContent = fmt(data.stats.nodes);
if ($('numE')) $('numE').textContent = fmt(data.stats.edges);
$('time').textContent = '更新于 ' + data.time;
