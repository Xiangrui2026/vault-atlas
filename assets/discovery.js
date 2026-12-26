// Results remain outside the graph. Only explicit selections are saved.
const directions = { related: '相关论文', refs: '我引用的', citing: '引用我的' };
const modal = $('discover'),
  bodyBox = $('discoverBody'),
  foot = $('discoverFoot');
let library = new Map(),
  current = null;
function basketLabel() {
  $('basket').textContent = '待入库' + (library.size ? ' · ' + library.size : '');
}
let pendingSaves = Promise.resolve();
function queueChange(action = 'list', item = null) {
  const data = { action, id: item?.openalex, center: current?.center, kind: current?.kind };
  const next = pendingSaves.then(() => applyChange(data));
  pendingSaves = next.catch(() => {});
  return next;
}
async function applyChange(data) {
  const res = await api('queue', data);
  if (!res) return false;
  library = new Map(res.items.map((w) => [w.openalex, w]));
  basketLabel();
  return true;
}
function modalError(e, retry) {
  bodyBox.replaceChildren(
    el(
      'p',
      'statusText',
      e.message.includes('429')
        ? 'OpenAlex 请求过于频繁，请稍后重试。'
        : e.message.includes('404')
          ? 'OpenAlex 未收录该标识。'
          : e.message.includes('network')
            ? '暂时无法连接 OpenAlex，请检查网络。'
            : e.message,
    ),
  );
  if (retry) bodyBox.append(button('action', '重试', retry));
}
function showTabs() {
  const tabs = $('discoverTabs');
  tabs.replaceChildren();
  for (const [kind, title] of Object.entries(directions)) {
    const count = current.counts?.[kind];
    const b = button(
      'choice' + (kind === current.kind ? ' active' : ''),
      title + (count == null ? '' : ' ' + fmt(count)),
      () => {
        current.kind = kind;
        getPapers(0);
      },
    );
    tabs.append(b);
  }
  tabs.append(button('choice saved', '已选 ' + library.size, showSaved));
}
function paperCard(item, choose = false, savedView = false) {
  const box = el('article', 'paperCard');
  const head = el('div', 'paperTop');
  const a = link(item.title, 'https://openalex.org/' + item.openalex);
  a.className = 'paperTitle';
  head.append(a);
  const check = button('action savePaper', '', async () => {
    check.disabled = true;
    try {
      await queueChange(library.has(item.openalex) ? 'remove' : 'add', item);
      if (savedView) showSaved();
      else if (modal.open && check.isConnected && current) {
        toggle();
        showTabs();
      }
    } catch (e) {
      check.textContent = '保存失败 · 重试';
      check.title = e.message;
    } finally {
      check.disabled = false;
    }
  });
  function toggle() {
    const on = library.has(item.openalex);
    check.setAttribute('aria-pressed', String(on));
    check.textContent = savedView ? '移除' : on ? '✓ 已选' : '+ 待入库';
  }
  toggle();
  if (choose)
    head.append(
      button('action primary', '选这篇', () => {
        current.candidate = item.openalex;
        $('discoverTitle').textContent = item.title;
        getPapers(0);
      }),
    );
  else head.append(check);
  box.append(head);
  const info = [item.authors?.join(', '), item.year, item.journal].filter(Boolean);
  if (info.length) box.append(el('p', 'paperMeta', info.join(' · ')));
  const line = el('div', 'line');
  if (item.cited_by != null) line.append(el('span', 'pill', '被引 ' + fmt(item.cited_by)));
  if (item.uid)
    line.append(
      button('action', item.local_status + ' ↗', () => {
        modal.close();
        focusNode(item.uid);
      }),
    );
  else if (!choose && !savedView)
    line.append(el('span', 'pill', item.unresolved ? '仅有标识' : '未匹配本地书目'));
  if (savedView) line.append(el('span', 'pill', directions[item.kind] + ' · ' + item.center));
  if (item.doi) line.append(link('DOI ↗', 'https://doi.org/' + encodeURI(item.doi)));
  line.append(link('OpenAlex ↗', 'https://openalex.org/' + item.openalex));
  box.append(line);
  return box;
}
function openDiscovery(i, title, kind) {
  current = { uid: i, title, kind };
  $('discoverTitle').textContent = title;
  $('sourceLabel').textContent = 'OPENALEX  /  在线查找';
  modal.showModal();
  getPapers(0);
}
async function getPapers(page) {
  const c = current;
  const { uid, kind, candidate, confirm } = c;
  showTabs();
  bodyBox.replaceChildren(el('p', 'statusText', '正在查询 OpenAlex…'));
  foot.replaceChildren(el('span', '', '结果仅供浏览，勾选后保存到本机。'));
  bodyBox.scrollTop = 0;
  try {
    const r = await api('discover', { uid, kind, page, candidate, confirm });
    if (!r || current !== c) return;
    if (r.needs_title) {
      bodyBox.replaceChildren(
        el('p', 'statusText', '未能用标识定位论文。确认以下是公开题名后，可以用它查找候选论文。'),
        el('p', '', r.needs_title),
        button('action primary', '用此题名搜索', () => {
          c.confirm = true;
          getPapers(0);
        }),
      );
      return;
    }
    if (r.choices) {
      bodyBox.replaceChildren(
        el(
          'p',
          'statusText',
          r.choices.length ? '请对照作者和年份选择原论文。' : '未匹配到候选论文。',
        ),
      );
      for (const w of r.choices) bodyBox.append(paperCard(w, true));
      return;
    }
    c.center = r.center;
    c.page = r.page;
    c.counts = { ...r.counts, ...c.counts, [kind]: r.counts[kind] };
    showTabs();
    bodyBox.replaceChildren();
    if (!r.items.length) bodyBox.append(el('p', 'statusText', 'OpenAlex 当前没有返回该类结果。'));
    for (const item of r.items) bodyBox.append(paperCard(item));
    const total = Math.ceil(r.counts[kind] / r.size) || 1;
    const prev = button('action', '上一页', () => getPapers(page - 1));
    const next = button('action', '下一页', () => getPapers(page + 1));
    prev.disabled = page === 0;
    next.disabled = page + 1 >= total || !r.items.length;
    foot.replaceChildren(
      el(
        'span',
        '',
        kind === 'related' ? 'OpenAlex 推荐 · 不计作引用' : 'OpenAlex 在线列表 · 独立于本地图谱',
      ),
      prev,
      el('span', '', page + 1 + ' / ' + total),
      next,
    );
  } catch (e) {
    modalError(e, () => getPapers(page));
  }
}
async function showSaved() {
  cancel('discover');
  const prior = current;
  $('sourceLabel').textContent = 'VAULT ATLAS  /  本地清单';
  $('discoverTitle').textContent = '待下载入库';
  if (!modal.open) modal.showModal();
  $('discoverTabs').replaceChildren();
  if (prior)
    $('discoverTabs').append(
      button('choice', '← 返回查询', () => {
        $('discoverTitle').textContent = prior.title;
        $('sourceLabel').textContent = 'OPENALEX  /  在线查找';
        getPapers(prior.page || 0);
      }),
    );
  try {
    await queueChange();
    bodyBox.replaceChildren();
    if (!library.size)
      bodyBox.append(
        el('p', 'statusText', '打开一篇论文，从相关论文或双向引用列表勾选感兴趣的条目。'),
      );
    for (const w of library.values()) bodyBox.append(paperCard(w, false, true));
    const copy = button('action primary', '复制给 GPT', async () => {
      const prompt =
        '请核对以下论文是否已在我的 Zotero 中，去重后获取可合法访问的全文并入库，刷新 vault-atlas。无法获取的请单列。\n' +
        [...library.values()]
          .map(
            (w, i) =>
              i +
              1 +
              '. ' +
              w.title +
              ' ' +
              (w.doi ? 'https://doi.org/' + w.doi + ' ' : '') +
              'https://openalex.org/' +
              w.openalex,
          )
          .join('\n');
      try {
        await navigator.clipboard.writeText(prompt);
        copy.textContent = '已复制';
      } catch {
        const txt = el('textarea');
        txt.value = prompt;
        bodyBox.prepend(txt);
        txt.select();
      }
    });
    copy.disabled = !library.size;
    foot.replaceChildren(
      el('span', '', library.size + ' 篇 · 可直接告诉 GPT「处理待入库清单」'),
      copy,
    );
  } catch (e) {
    modalError(e, showSaved);
  }
}
$('basket').onclick = () => {
  current = null;
  showSaved();
};
$('closeDiscover').onclick = () => modal.close();
modal.onclose = () => {
  cancel('discover');
  current = null;
};
queueChange().catch((e) => notify(e.message, true));
