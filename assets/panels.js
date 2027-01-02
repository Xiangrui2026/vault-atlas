function isZoteroRecordUid(i) {
  const n = N[i];
  return !!(n && n.s === 'zotero' && typeof i === 'string' && i.startsWith('zotero:') && n.b === undefined);
}
function row(i, subtitle, fn = () => focusNode(i), tag = true) {
  const n = N[i],
    r = button('row', '', fn);
  r.style.setProperty('--color', color(i));
  const desc = el('div');
  desc.append(
    el('strong', '', n.t),
    el(
      'small',
      '',
      subtitle ||
        [
          src(i),
          label(i),
          n.domain ? n.domain.split(' / ').slice(-1)[0] : n.domain_group || '',
          n.b !== undefined ? N[n.b].t : '',
          n.p ? 'PDF ' + n.p : '',
          n.year,
          n.doi,
        ]
          .filter(Boolean)
          .join(' · '),
    ),
  );
  r.append(el('i', 'swatch'), desc);
  if (tag)
    r.append(
      el('span', 'tag', n.gap === 'reading_gap' ? '引文缺口' : n.gap ? '学习盲区' : label(i)),
    );
  r.title = n.t;
  return r;
}
function safeHttpUrl(u) {
  return typeof u === 'string' && /^https?:\/\//i.test(u.trim()) ? u.trim() : '';
}
function closeDetail(refit = true) {
  cancel('detail');
  cancel('citctx');
  cancel('similar');
  merge('detail');
  if ($('detail').hidden) return;
  $('detail').hidden = true;
  $('detail').replaceChildren();
  state.selected = null;
  if (refit && state.tab === 'map') fit();
}
function link(title, url, primary = false) {
  const a = el('a', 'action' + (primary ? ' primary' : ''), title);
  a.href = url;
  a.rel = 'noopener noreferrer';
  a.target = '_blank';
  return a;
}
// Only explicitly recorded language pairs qualify. Identical PDF copies also use equivalent.
function editionLabel(i, edge) {
  const [from, , rel, , evidence, status] = edge;
  if (rel !== 'equivalent' || status !== 'verified' || !evidence?.startsWith('中英对照 · '))
    return '';
  return from === i ? '英文原版' : '中译本';
}
function renderDomainBoard() {
  const box = $('domainBoard');
  box.replaceChildren();
  const head = el('div', 'boardHead');
  const titleWrap = el('div', 'boardTitleWrap');
  titleWrap.append(el('h2', '', '科研领域总览'));
  const statusPill = el('span', 'syncStatus' + (pendingOverrides > 0 ? ' pending' : ''));
  statusPill.append(
    el('i', 'statusDot'),
    pendingOverrides > 0
      ? '有 ' + fmt(pendingOverrides) + ' 条微调待应用'
      : '已与 Zotero 同步 · ' + fmt(D.total || 0) + ' 篇',
  );
  titleWrap.append(statusPill);
  const headBtns = el('div', 'boardActions');
  const syncBtn = button('action', '同步 Zotero', () => syncZoteroAction(syncBtn));
  headBtns.append(syncBtn);
  if (pendingOverrides > 0) {
    const applyBtn = button('action warnBtn', '应用暂存微调 (' + pendingOverrides + ')', () =>
      applyOverridesAction(applyBtn),
    );
    headBtns.append(applyBtn);
  }
  headBtns.append(
    button('action primary', '全部文献图谱', () => enterResearchGraph()),
    button('action', '全部资料索引', () => {
      state.domainGroup = null;
      state.domain = null;
      state.project = null;
      state.sources = new Set(['zotero']);
      state.filter = 'record';
      tab('list');
    }),
  );
  head.append(titleWrap, headBtns);
  box.append(head);

  if (D.projects?.length) {
    const strip = el('div', 'projectStrip');
    strip.append(el('span', 'stripLabel', '项目标签'));
    const chips = el('div', 'stripChips');
    for (const p of D.projects) {
      const btn = button('projectChip', p.name + ' · ' + fmt(p.count), () =>
        enterResearchGraph({ project: p.name }),
      );
      btn.title = '进入 ' + p.name + ' 项目图谱';
      chips.append(btn);
      const ideaBtn = button('projectChip ideaCopyChip', '复制 Idea 指令', async () => {
        const prompt =
          '请使用 $good-question 为我的项目 `' +
          p.name +
          '` 生成一张 InsightPro 风格的 Idea Card（先运行 `python -X utf8 -B scripts/vault_brief.py --project ' +
          p.name +
          ' --mode idea-card` 抽取本地文献锚点）。';
        try {
          await navigator.clipboard.writeText(prompt);
          notify('已复制 ' + p.name + ' 的 Idea Card 指令');
        } catch {
          notify('复制失败，请手动触发 $good-question', true);
        }
      });
      ideaBtn.title = '复制针对 ' + p.name + ' 的 Idea Card 生成指令';
      chips.append(ideaBtn);
    }
    strip.append(chips);
    box.append(strip);
  }

  const groups = [...(D.groups || [])];
  if (!groups.length) {
    const empty = el('div', 'boardEmpty');
    empty.append(
      el('p', '', '暂未索引到 Zotero 研究领域分类。'),
      button('action primary', '同步 Zotero 领域', (e) => syncZoteroAction(e.currentTarget)),
    );
    box.append(empty);
    return;
  }

  // Place "99 · 通识与课程资料" visually subdued at the end so scientific Domains stand out.
  const isGeneralGroup = (name) => /^99\b/.test(name) || name.includes('通识与课程');
  groups.sort((a, b) => Number(isGeneralGroup(a.name)) - Number(isGeneralGroup(b.name)));

  const grid = el('div', 'domainGrid');
  for (const g of groups) {
    const subdued = isGeneralGroup(g.name);
    const card = el('article', 'domainCard' + (subdued ? ' subdued' : ''));
    card.style.setProperty('--accent', domainColor(g.name));

    const cHead = el('div', 'cardHead');
    const cTitle = el('div', 'cardTitle');
    cTitle.append(el('i', 'dot'), el('h3', '', g.name));
    const cStats = el('div', 'cardStats');
    cStats.append(el('span', 'statCount', fmt(g.count) + ' 篇'));
    if (g.linked_notes > 0) {
      cStats.append(el('span', 'statNotes', '关联笔记 ' + fmt(g.linked_notes)));
    }
    cHead.append(cTitle, cStats);
    card.append(cHead);

    if (g.subs?.length) {
      const subPills = el('div', 'subPills');
      for (const sub of g.subs) {
        const sp = button('subPill', '', () =>
          enterResearchGraph({ domainGroup: g.name, domain: sub.name }),
        );
        sp.title = '进入「' + sub.name + '」图谱';
        sp.append(el('span', '', sub.label), el('small', '', fmt(sub.count)));
        subPills.append(sp);
      }
      card.append(subPills);
    }

    if (Array.isArray(g.recent) && g.recent.length) {
      const recWrap = el('div', 'recentList');
      recWrap.append(el('div', 'recentLabel', '近期文献'));
      for (const r of g.recent.slice(0, 3)) {
        const item = button('recentItem', '', () =>
          enterResearchGraph({ focusUid: r.uid, domainGroup: g.name }),
        );
        item.title = r.title;
        item.append(el('span', 'recentTitle', r.title));
        if (r.year) item.append(el('small', '', String(r.year)));
        recWrap.append(item);
      }
      card.append(recWrap);
    }

    const foot = el('div', 'cardActions');
    foot.append(
      button('action primary', '进入图谱', () => enterResearchGraph({ domainGroup: g.name })),
      button('action', '批量整理', () => {
        state.domainGroup = g.name;
        state.domain = null;
        state.project = null;
        state.sources = new Set(['zotero']);
        state.filter = 'record';
        state.batchMode = true;
        state.selectedUids.clear();
        tab('list');
      }),
    );
    if (!subdued) {
      foot.append(
        button('action', '复制 Idea 指令', async () => {
          const prompt =
            '请使用 $good-question 为我的研究领域「' +
            g.name +
            '」生成一张 InsightPro 风格的 Idea Card（先运行 `python -X utf8 -B scripts/vault_brief.py --domain-group "' +
            g.name +
            '" --mode idea-card` 抽取本地文献锚点）。';
          try {
            await navigator.clipboard.writeText(prompt);
            notify('已复制「' + g.name + '」的 Idea Card 指令');
          } catch {
            notify('复制失败，请手动触发 $good-question', true);
          }
        }),
      );
    }
    card.append(foot);
    grid.append(card);
  }
  box.append(grid);
}
async function detail(i) {
  cancel('citctx');
  cancel('similar');
  const result = await api('detail', { uid: i }, 'detail');
  if (!result) return;
  merge('detail', result.nodes);
  const box = $('detail'),
    wasClosed = box.hidden;
  box.hidden = false;
  box.replaceChildren();
  box.scrollTop = 0;
  state.selected = i;
  const n = N[i],
    book = N[root(i)];
  const close = button('close', '×', () => closeDetail());
  close.setAttribute('aria-label', '关闭详情');
  const top = el('div', 'eyebrow');
  top.style.setProperty('--color', color(i));
  top.append(el('i', 'swatch'), src(i) + '  /  ' + label(i));
  box.append(close, top, el('h2', '', n.t));
  if (n.b !== undefined) box.append(button('action', '↗ ' + book.t, () => focusNode(n.b)));

  // Seamless Cross-Mode Bridge (Paper <-> Foundational Study Notes)
  const linkedMainNotes = [];
  const linkedZoteroPapers = [];
  const seenBridge = new Set();
  for (const edge of result.edges || []) {
    const other = edge[0] === i ? edge[1] : edge[0];
    if (seenBridge.has(other) || !N[other]) continue;
    seenBridge.add(other);
    if (n.s === 'zotero' && N[other].s === 'main') linkedMainNotes.push(other);
    else if (n.s === 'main' && N[other].s === 'zotero') linkedZoteroPapers.push(other);
  }
  if (n.s === 'zotero' && linkedMainNotes.length) {
    const bridge = el('div', 'bridgeBox toStudy');
    const bHead = el('div', 'bridgeHead');
    bHead.append(
      el('strong', '', '关联基础笔记'),
      el('small', '', linkedMainNotes.length + ' 篇'),
    );
    const bList = el('div', 'bridgeList');
    for (const noteUid of linkedMainNotes.slice(0, 4)) {
      bList.append(
        button('bridgeChip', N[noteUid].t, () => jumpToStudyNote(noteUid)),
      );
    }
    const goBtn = button('action primary bridgeBtn', '→ 进入基础学习网络', () =>
      jumpToStudyNote(linkedMainNotes[0]),
    );
    bridge.append(bHead, bList, goBtn);
    box.append(bridge);
  } else if (n.s === 'main' && linkedZoteroPapers.length) {
    const bridge = el('div', 'bridgeBox toResearch');
    const bHead = el('div', 'bridgeHead');
    bHead.append(
      el('strong', '', '关联科研论文'),
      el('small', '', linkedZoteroPapers.length + ' 篇'),
    );
    const bList = el('div', 'bridgeList');
    for (const pUid of linkedZoteroPapers.slice(0, 4)) {
      bList.append(
        button('bridgeChip', N[pUid].t, () =>
          enterResearchGraph({ focusUid: pUid }),
        ),
      );
    }
    const goBtn = button('action primary bridgeBtn', '→ 查看关联科研论文', () =>
      jumpToResearchForNote(i),
    );
    bridge.append(bHead, bList, goBtn);
    box.append(bridge);
  }

  const domPaths = n.domains?.length
    ? n.domains
    : n.domain
      ? [n.domain]
      : n.domain_group
        ? [n.domain_group]
        : [];
  const projTags = n.projects || [];
  const isZoteroRecord = isZoteroRecordUid(i);
  let editForm = null;
  if (domPaths.length || projTags.length || isZoteroRecord) {
    const badges = el('div', 'domainBadges');
    for (const dp of domPaths) {
      const grp = dp.split(' / ')[0];
      const b = button('domainBadge', '', () => {
        state.domainGroup = grp;
        state.domain = dp.includes(' / ') ? dp : null;
        state.sources.add('zotero');
        state.page = 0;
        refresh();
      });
      b.style.setProperty('--color', domainColor(grp));
      b.title = '按此研究领域筛选';
      b.append(el('i', 'dot'), el('span', '', dp));
      badges.append(b);
    }
    for (const pt of projTags) {
      const pb = button('projectBadge', pt, () => {
        state.project = pt;
        state.sources.add('zotero');
        state.page = 0;
        refresh();
      });
      pb.title = '按此项目标签筛选';
      badges.append(pb);
    }
    if (isZoteroRecord && TAXONOMY.length) {
      const toggle = button('domainEditToggle', '✎ 微调', () => {
        if (!editForm) return;
        editForm.hidden = !editForm.hidden;
        toggle.classList.toggle('active', !editForm.hidden);
      });
      toggle.title = '微调此文献的研究领域与项目标签';
      badges.append(toggle);
    }
    box.append(badges);
  }
  if (isZoteroRecord && TAXONOMY.length) {
    editForm = el('div', 'domainEditForm');
    editForm.hidden = true;
    const sel = el('select', 'domainSelect');
    sel.setAttribute('aria-label', '选择研究领域');
    const curDom = n.domain || '';
    for (const g of TAXONOMY) {
      const og = el('optgroup');
      og.label = g.name;
      for (const sd of g.subdomains || []) {
        const val = g.name + ' / ' + sd;
        const opt = el('option', '', sd);
        opt.value = val;
        if (val === curDom) opt.selected = true;
        og.append(opt);
      }
      sel.append(og);
    }
    const projInput = el('input', 'projInput');
    projInput.type = 'text';
    projInput.placeholder = '项目标签（逗号分隔，如 proj/chempilot，可留空）';
    projInput.value = projTags.join(', ');
    const actions = el('div', 'domainEditActions');
    const saveBtn = button('action primary', '保存微调', async () => {
      const chosen = sel.value || '';
      const sep = chosen.indexOf(' / ');
      if (sep < 0) return;
      const dg = chosen.slice(0, sep);
      const sd = chosen.slice(sep + 3);
      saveBtn.disabled = true;
      saveBtn.textContent = '保存中…';
      try {
        const res = await api(
          'zotero-domain-edit',
          { uid: i, domain_group: dg, sub_domain: sd, projects: projInput.value },
          'domain-edit',
        );
        if (res) {
          applyDomainPayload(res.domains);
          notify(res.message || '微调已保存');
          refresh();
          detail(i);
        }
      } finally {
        saveBtn.disabled = false;
        saveBtn.textContent = '保存微调';
      }
    });
    const cancelBtn = button('action', '取消', () => {
      editForm.hidden = true;
    });
    actions.append(saveBtn, cancelBtn);
    editForm.append(
      el('label', 'editLbl', '主研究领域（Domain）'),
      sel,
      el('label', 'editLbl', '项目标签（Projects）'),
      projInput,
      actions,
    );
    box.append(editForm);
  }
  const hiddenTags = new Set([
    ...domPaths,
    n.domain_group || '',
    n.domain || '',
    ...projTags,
    ...projTags.map((p) => '#' + p),
  ]);
  const tags = el('div', 'line');
  for (const x of [
    temperatures[n.c],
    n.h ? n.h + ' 次阅读' : '',
    n.pin ? '已置顶' : '',
    ...(n.tags || []).filter((t) => !hiddenTags.has(t)),
  ].filter(Boolean))
    tags.append(el('span', 'pill', x));
  if (n.gap)
    tags.append(el('span', 'pill warn', n.gap === 'reading_gap' ? '引文缺口' : '学习盲区'));
  box.append(tags);
  function para(text) {
    box.append(el('p', '', text));
  }
  const meta = [n.authors?.join(', ') || n.first_author, n.year, n.journal]
    .filter(Boolean)
    .join(' · ');
  if (meta) para(meta);
  if (n.doi) para('DOI  ' + n.doi);
  if (n.isbn) para('ISBN  ' + n.isbn);
  if (n.arxiv_id) para('arXiv  ' + n.arxiv_id);
  if (n.p) {
    const range = n.p === n.end ? n.p : n.p + '–' + n.end;
    para(
      'PDF ' +
        range +
        ' 页' +
        (n.delta != null && n.p - n.delta > 0
          ? ' · 起始印刷页 ' + (n.p - n.delta)
          : n.delta == null
            ? ' · 页码偏移未核定'
            : ''),
    );
  }
  if (n.scope) {
    const method =
      {
        page_headings: '原文标题',
        map_headings: '导图标题',
        figure_captions: '原文图注',
        companion_contents: '同套书总目录',
      }[n.method] || '印刷目录';
    const scope = {
      chapter: '章级索引',
      section: '章节索引',
      heading: '标题索引',
      part: '分册索引',
      figure: '插图索引',
    };
    const ranges = n.tocRanges || (n.tocPages?.length ? [n.tocPages] : []);
    const pages = ranges.length
      ? ' · PDF ' + ranges.map(([a, b]) => (a === b ? a : a + '–' + b)).join('、') + ' 页'
      : '';
    para(method + ' · ' + (scope[n.scope] || '目录索引') + pages + ' · 可对照原页复核');
  }
  if (n.variable) para('分段编页，各章按实际 PDF 起始页定位。');
  if (n.idOnly) para('OpenAlex 仅提供了标识，题名待补。');
  if (n.toc === 'single_page') para('单页资料，直接打开原页。');
  if (n.toc && !['outline', 'visual', 'single_page'].includes(n.toc))
    para(
      n.toc === 'online_only'
        ? 'iCloud 按需下载，当前仅索引文件名'
        : n.toc === 'need_manual_toc'
          ? '没有可用书签，待读目录页'
          : '全文暂不可用',
    );
  if (n.pdfs !== undefined)
    para(n.pdfs ? 'Zotero · ' + n.pdfs + ' 个 PDF 附件' : '仅有 Zotero 书目 · 暂无 PDF');
  if (n.inc) para('图内被引 ' + n.inc + ' 次，其中本地实体引用 ' + n.local + ' 次');
  if (n.oaCount != null) para('OpenAlex 快照被引 ' + fmt(n.oaCount) + ' 次');
  if (result.paper_card) {
    const pc = result.paper_card;
    const cardBox = el('section', 'paperCardBox');
    const cHead = el('div', 'paperCardHead');
    const badge = el(
      'span',
      'cardStatusBadge ' + (pc.card_status === 'verified' ? 'verified' : 'draft'),
      pc.card_status === 'verified' ? '已核验浓缩卡' : 'AI 蒸馏浓缩卡',
    );
    cHead.append(el('strong', '', '论文浓缩卡（5 槽位）'), badge);
    if (pc.obsidian_url) {
      const openMd = link('在 Obsidian 编辑 ↗', pc.obsidian_url);
      openMd.className = 'cardOpenLink';
      cHead.append(openMd);
    }
    cardBox.append(cHead);
    const slots = [
      ['核心问题与假设', pc.problem],
      ['有效机制', pc.mechanisms],
      ['失效边界与局限', pc.limitations],
      ['遗留未解问题', pc.open_problems],
    ];
    for (const [labelText, val] of slots) {
      if (!val) continue;
      const slot = el('div', 'cardSlot');
      slot.append(el('div', 'cardSlotTitle', labelText), el('div', 'cardSlotBody', val));
      cardBox.append(slot);
    }
    if (pc.links?.length) {
      const lSlot = el('div', 'cardSlot');
      lSlot.append(el('div', 'cardSlotTitle', '强类型关联'));
      const lList = el('div', 'cardLinks');
      for (const lk of pc.links) {
        const item = el('div', 'cardLinkItem');
        item.append(
          el('span', 'cardLinkRel', lk.rel),
          el('strong', '', lk.target),
          lk.reason ? el('span', 'cardLinkReason', ' — ' + lk.reason) : '',
        );
        lList.append(item);
      }
      lSlot.append(lList);
      cardBox.append(lSlot);
    }
    box.append(cardBox);
  }
  if (result.preview && (result.preview.text || result.preview.headings?.length)) {
    const pv = result.preview;
    const det = el('details', 'previewBox');
    det.open = true;
    const sum = el('summary', '', pv.label || '内容预览');
    det.append(sum);
    if (pv.headings?.length) {
      const hWrap = el('div', 'previewHeadings');
      for (const h of pv.headings) hWrap.append(el('span', 'previewHeadingPill', h));
      det.append(hWrap);
    }
    if (pv.text) {
      det.append(el('div', 'previewText', pv.text));
    }
    box.append(det);
  }
  const isPaperNode =
    n.s === 'zotero' || Boolean(n.doi) || Boolean(n.oa) || (n.k === 'source' && n.s === 'refs');
  const actions = el('div', 'actions');
  actions.append(button('action primary', '展开邻域', () => focusNode(i)));
  if (isPaperNode) {
    const stubExp = button('action', '展开含虚引用', () => expandWithStubs(i));
    stubExp.title = '同时展开库内引用与库外虚引用节点';
    actions.append(stubExp);
  }
  for (const edge of result.editions) {
    const j = edge[0] === i ? edge[1] : edge[0];
    const edition = editionLabel(i, edge);
    if (!edition) continue;
    const target = N[j];
    const jump = button('action', '切换到' + edition, () => focusNode(j));
    jump.title = target.t;
    actions.append(jump);
    if (target.b !== undefined && N[target.b].url && target.p)
      actions.append(
        link(edition + '第 ' + target.p + ' 页', N[target.b].url + '#page=' + target.p),
      );
  }
  const tocUrl = n.method === 'companion_contents' ? n.companionUrl : n.url;
  if (tocUrl && n.tocPages?.length)
    actions.append(link('查看原目录', tocUrl + '#page=' + n.tocPages[0]));
  if (book.url)
    actions.append(
      link(
        n.k === 'note'
          ? '在 Obsidian 打开'
          : book.pdfs !== undefined
            ? '在 Zotero 打开'
            : '打开 PDF',
        book.url + (n.p ? '#page=' + n.p : ''),
      ),
    );
  box.append(actions);

  const extRow = el('div', 'extLinksRow');
  if (n.doi) extRow.append(link('DOI ↗', 'https://doi.org/' + encodeURI(n.doi)));
  if (n.arxiv_id)
    extRow.append(link('arXiv ↗', 'https://arxiv.org/abs/' + encodeURIComponent(n.arxiv_id)));
  if (n.oa) extRow.append(link('OpenAlex ↗', 'https://openalex.org/' + n.oa));
  extRow.append(
    button('action subtleBtn', '复制标识', async (e) => {
      const button = e.currentTarget;
      try {
        await navigator.clipboard.writeText(uid(i));
        button.textContent = '已复制';
      } catch {
        para(uid(i));
      }
    }),
  );
  if (extRow.childElementCount) box.append(extRow);

  // On-demand scholarly enrichment panels (Citation Context & Similar Papers)
  if (isPaperNode) {
    const enrichRow = el('div', 'paper-enrich-actions');
    const enrichPanel = el('section', 'enrich-panel');
    enrichPanel.hidden = true;

    let activeEnrich = null;
    let cachedCitRes = null;
    let cachedSimRes = null;
    let citFilter = 'all';

    const INTENT_LABELS = {
      methodology: '方法',
      background: '背景',
      result: '结果',
    };

    const citBtn = button('action enrich-trigger', '查引用上下文', () => {
      if (activeEnrich === 'citctx' && !enrichPanel.hidden) {
        enrichPanel.hidden = true;
        activeEnrich = null;
        citBtn.classList.remove('active');
        return;
      }
      activeEnrich = 'citctx';
      citBtn.classList.add('active');
      simBtn.classList.remove('active');
      enrichPanel.hidden = false;
      if (cachedCitRes) renderCitationContext(cachedCitRes);
      else loadCitationContext(false);
    });

    const simBtn = button('action enrich-trigger', '找相似论文', () => {
      if (activeEnrich === 'similar' && !enrichPanel.hidden) {
        enrichPanel.hidden = true;
        activeEnrich = null;
        simBtn.classList.remove('active');
        return;
      }
      activeEnrich = 'similar';
      simBtn.classList.add('active');
      citBtn.classList.remove('active');
      enrichPanel.hidden = false;
      if (cachedSimRes) renderSimilarPapers(cachedSimRes);
      else loadSimilarPapers();
    });

    enrichRow.append(citBtn, simBtn);
    box.append(enrichRow, enrichPanel);

    function showEnrichBanner(kind, message, retryFn = null) {
      enrichPanel.replaceChildren();
      const banner = el('div', 'enrich-banner ' + kind);
      banner.append(el('span', '', message));
      if (retryFn) {
        banner.append(button('action enrich-retry', '重试', retryFn));
      }
      enrichPanel.append(banner);
    }

    async function loadCitationContext(force = false) {
      enrichPanel.replaceChildren(
        el('div', 'enrich-loading', force ? '正在强制刷新引用上下文…' : '正在查询 Semantic Scholar 引用上下文…'),
      );
      const payload = force ? { uid: n.u, force: true } : { uid: n.u };
      const res = await api('citation-context', payload, 'citctx');
      if (state.selected !== i || activeEnrich !== 'citctx') return;
      if (!res) {
        showEnrichBanner('warn', '无法获取引用上下文，请检查本地服务或网络连接。', () =>
          loadCitationContext(force),
        );
        return;
      }
      if (!res.ok) {
        if (res.no_doi) {
          showEnrichBanner('muted', res.error || '该文献暂无 DOI，无法查询 Semantic Scholar 引用上下文。');
        } else if (res.rate_limited) {
          showEnrichBanner(
            'warn',
            res.error || 'Semantic Scholar 请求触发限流 (429)，请稍后再试。',
            () => loadCitationContext(force),
          );
        } else if (res.not_found) {
          showEnrichBanner('muted', res.error || 'Semantic Scholar 暂未收录该文献。');
        } else {
          showEnrichBanner('warn', res.error || '查询引用上下文失败，请稍后重试。', () =>
            loadCitationContext(force),
          );
        }
        return;
      }
      cachedCitRes = res;
      renderCitationContext(res);
    }

    function renderCitationContext(res) {
      enrichPanel.replaceChildren();
      const head = el('div', 'enrich-head');
      const titleGroup = el('div', 'enrich-head-left');
      titleGroup.append(
        el('strong', '', '引用上下文'),
        el(
          'span',
          'enrich-badge ' + (res.cached ? 'cached' : 'live'),
          res.cached ? '本地缓存' : 'Semantic Scholar 实时',
        ),
      );
      const refreshBtn = button('action enrich-refresh', '刷新', () => {
        cachedCitRes = null;
        loadCitationContext(true);
      });
      refreshBtn.title = '绕过缓存重新从 Semantic Scholar 拉取';
      head.append(titleGroup, refreshBtn);
      enrichPanel.append(head);

      const citations = (res.citations || []).map((item) => ({ ...item, _dir: 'citations' }));
      const references = (res.references || []).map((item) => ({ ...item, _dir: 'references' }));
      const allItems = [...citations, ...references];
      const influentialCount = allItems.filter((item) => item.is_influential).length;

      const filterDefs = [
        ['all', '全部', allItems.length],
        ['citations', '被引 (Citations)', citations.length],
        ['references', '参考 (References)', references.length],
        ['influential', '仅实质影响', influentialCount],
      ];
      const filterBar = el('div', 'enrich-filters');
      for (const [key, lbl, cnt] of filterDefs) {
        const pill = button(
          'choice enrich-pill' + (citFilter === key ? ' active' : ''),
          lbl + ' ' + fmt(cnt),
          () => {
            citFilter = key;
            renderCitationContext(res);
          },
        );
        filterBar.append(pill);
      }
      enrichPanel.append(filterBar);

      const filtered = allItems.filter((item) => {
        if (citFilter === 'citations') return item._dir === 'citations';
        if (citFilter === 'references') return item._dir === 'references';
        if (citFilter === 'influential') return Boolean(item.is_influential);
        return true;
      });

      const listEl = el('div', 'enrich-list');
      if (!filtered.length) {
        listEl.append(el('div', 'enrich-empty', '当前筛选条件下暂无引用上下文记录。'));
        enrichPanel.append(listEl);
        return;
      }

      for (const item of filtered) {
        const card = el('article', 'ctx-item' + (item.is_influential ? ' influential' : ''));
        const itemHead = el('div', 'ctx-head');
        const titleText = item.title || '(无题名)';
        if (item.in_library && item.local_uid) {
          const titleBtn = button('ctx-title local', titleText, () => focusNode(item.local_uid));
          titleBtn.title = '跳转到库内文献节点';
          itemHead.append(titleBtn);
        } else {
          const safeUrl = safeHttpUrl(item.url);
          if (safeUrl) {
            const a = el('a', 'ctx-title', titleText);
            a.href = safeUrl;
            a.target = '_blank';
            a.rel = 'noopener noreferrer';
            itemHead.append(a);
          } else {
            itemHead.append(el('span', 'ctx-title', titleText));
          }
        }
        card.append(itemHead);

        const metaRow = el('div', 'ctx-meta');
        metaRow.append(
          el('span', 'ctx-dir ' + item._dir, item._dir === 'citations' ? '被引' : '参考'),
        );
        const metaParts = [
          item.year ? String(item.year) : '',
          Array.isArray(item.authors) && item.authors.length ? item.authors.join(', ') : '',
          item.venue || '',
          item.cited_by > 0 ? '被引 ' + fmt(item.cited_by) : '',
        ].filter(Boolean);
        if (metaParts.length) {
          metaRow.append(el('span', 'ctx-meta-text', metaParts.join(' · ')));
        }
        card.append(metaRow);

        const badgeRow = el('div', 'ctx-badges');
        if (item.in_library) {
          badgeRow.append(el('span', 'enrich-badge local-badge', '库内'));
        }
        if (item.is_influential) {
          badgeRow.append(el('span', 'influential-badge', '★ 实质影响'));
        }
        for (const rawIntent of item.intents || []) {
          const key = String(rawIntent || '').toLowerCase();
          if (!key) continue;
          const safeKey = key.replace(/[^a-z0-9_-]/g, '');
          badgeRow.append(
            el('span', 'intent-badge intent-' + safeKey, INTENT_LABELS[key] || rawIntent),
          );
        }
        if (badgeRow.childElementCount) card.append(badgeRow);

        const snippets = (item.contexts || []).filter(Boolean).slice(0, 3);
        for (const quote of snippets) {
          card.append(el('blockquote', 'ctx-quote', quote));
        }
        listEl.append(card);
      }
      enrichPanel.append(listEl);
    }

    async function loadSimilarPapers() {
      enrichPanel.replaceChildren(el('div', 'enrich-loading', '正在从 OpenAlex 查找相似论文…'));
      const res = await api('similar-papers', { uid: n.u, limit: 15 }, 'similar');
      if (state.selected !== i || activeEnrich !== 'similar') return;
      if (!res) {
        showEnrichBanner('warn', '无法获取相似论文，请检查本地服务或网络连接。', loadSimilarPapers);
        return;
      }
      if (!res.ok) {
        showEnrichBanner('warn', res.error || '查询相似论文失败，请稍后重试。', loadSimilarPapers);
        return;
      }
      cachedSimRes = res;
      renderSimilarPapers(res);
    }

    function renderSimilarPapers(res) {
      enrichPanel.replaceChildren();
      const items = res.items || [];
      const head = el('div', 'enrich-head');
      const titleGroup = el('div', 'enrich-head-left');
      titleGroup.append(
        el(
          'strong',
          '',
          res.source === 'openalex_related' ? 'OpenAlex 相关推荐' : 'OpenAlex 语义检索',
        ),
        el('span', 'enrich-badge count-badge', fmt(items.length) + ' 篇'),
      );
      head.append(titleGroup);
      enrichPanel.append(head);

      const listEl = el('div', 'enrich-list');
      if (!items.length) {
        listEl.append(el('div', 'enrich-empty', '未找到相似论文。'));
        enrichPanel.append(listEl);
        return;
      }

      for (const item of items) {
        const card = el('article', 'similar-item');
        const titleText = item.title || '(无题名)';
        const extUrl =
          safeHttpUrl(item.url) ||
          safeHttpUrl(item.oa_url) ||
          (item.openalex_id ? 'https://openalex.org/' + encodeURIComponent(item.openalex_id) : '');

        if (item.in_library && item.local_uid) {
          const titleBtn = button('similar-title local', titleText, () => focusNode(item.local_uid));
          titleBtn.title = '跳转到库内文献节点';
          card.append(titleBtn);
        } else if (extUrl) {
          const a = el('a', 'similar-title', titleText);
          a.href = extUrl;
          a.target = '_blank';
          a.rel = 'noopener noreferrer';
          card.append(a);
        } else {
          card.append(el('span', 'similar-title', titleText));
        }

        const metaParts = [
          item.year ? String(item.year) : '',
          Array.isArray(item.authors) && item.authors.length ? item.authors.join(', ') : '',
          item.venue || '',
          item.cited_by != null ? '被引 ' + fmt(item.cited_by) : '',
        ].filter(Boolean);
        if (metaParts.length) {
          card.append(el('div', 'similar-meta', metaParts.join(' · ')));
        }

        const actRow = el('div', 'similar-actions');
        if (item.in_library && item.local_uid) {
          actRow.append(
            button('action similar-local-btn', '已在库内 ↗', () => focusNode(item.local_uid)),
          );
        } else {
          if (extUrl) {
            actRow.append(link('打开 ↗', extUrl));
          }
          if (item.openalex_id) {
            const syncQueuedBtn = (btn) => {
              const queued = library.has(item.openalex_id);
              btn.classList.toggle('queued', queued);
              btn.setAttribute('aria-pressed', String(queued));
              btn.textContent = queued ? '已加入待读' : '加入待读';
            };
            const qBtn = button('action similar-queue-btn', '', async () => {
              qBtn.disabled = true;
              const removing = library.has(item.openalex_id);
              try {
                const qRes = await api(
                  'queue',
                  removing
                    ? { action: 'remove', id: item.openalex_id }
                    : {
                        action: 'add',
                        id: item.openalex_id,
                        center: res.center,
                        kind: res.queue_kind || 'related',
                      },
                  'queue-sim-' + item.openalex_id,
                );
                if (qRes && Array.isArray(qRes.items)) {
                  library = new Map(qRes.items.map((w) => [w.openalex, w]));
                  basketLabel();
                  syncQueuedBtn(qBtn);
                  notify(removing ? '已从待读移除' : '已加入待读清单');
                }
              } catch (e) {
                notify(e.message || '待读操作失败', true);
              } finally {
                qBtn.disabled = false;
              }
            });
            syncQueuedBtn(qBtn);
            actRow.append(qBtn);
          }
        }
        if (actRow.childElementCount) card.append(actRow);
        listEl.append(card);
      }
      enrichPanel.append(listEl);
    }
  }
  if (
    n.oa ||
    n.doi ||
    (n.k === 'source' && (n.s === 'zotero' || n.s === 'papers' || n.a === 'stub'))
  ) {
    const fold = el('details', 'drawerFold');
    fold.append(el('summary', '', 'OpenAlex 在线查上下游（参考文献 / 施引）'));
    const group = el('div', 'paperActions');
    for (const [kind, label] of Object.entries(directions))
      group.append(button('action', label, () => openDiscovery(i, n.t, kind)));
    fold.append(group);
    box.append(fold);
  }
  if (n.possible) {
    box.append(el('h3', 'divider', '待确认匹配'));
    for (const u of n.possible) if (N[u]) box.append(row(u));
  }
  const filtersByRel = { all: '全部', refs: '参考文献', citing: '被引', children: '下级' };
  const part = el('div', 'line'),
    related = el('div');
  let category = 'all',
    cursor = 0;
  function mark() {
    part.replaceChildren();
    for (const [key, title] of Object.entries(filtersByRel)) {
      if (!result.counts[key]) continue;
      part.append(
        button(
          'choice' + (key === category ? ' active' : ''),
          title + ' ' + result.counts[key],
          async () => {
            category = key;
            cursor = 0;
            mark();
            await more(true);
          },
        ),
      );
    }
  }
  async function more(reset) {
    const res = await api('detail', { uid: i, category, page: cursor }, 'detail');
    if (!res || state.selected !== i) return;
    if (reset) related.replaceChildren();
    // Keep pages belonging only to the active detail. Release them on close.
    merge('detail', [...(reset ? result.nodes : pools.get('detail') || []), ...res.nodes]);
    show(res);
  }
  function show(res) {
    related.querySelector('.next')?.remove();
    for (const edge of res.edges) {
      const [a, b, r, p, context, status] = edge;
      const j = a === i ? b : a;
      const info =
        (a === i ? '→ ' : '← ') +
        (editionLabel(i, edge) || rels[r]) +
        (p ? ' · p.' + p : '') +
        (status === 'draft' ? ' · 草稿' : '') +
        (context ? ' · ' + context : '');
      related.append(row(j, info, () => focusNode(j), false));
    }
    if ((cursor + 1) * 30 < res.counts[category]) {
      related.append(
        button(
          'action next',
          '继续展开 · 剩余 ' + (res.counts[category] - (cursor + 1) * 30),
          (e) => {
            e.currentTarget.disabled = true;
            cursor++;
            more(false);
          },
        ),
      );
    }
  }
  mark();
  box.append(el('h3', 'divider', '直接关系 · 全部图层'), part, related);
  if (!result.counts.all) para('暂未发现直接关系。');
  show(result);
  if (wasClosed && state.tab === 'map' && state.view !== 'overview' && points.length) fit();
  else if (state.tab === 'map') invalidate();
}
function paged(box, result, subtitle, batchOpts = null) {
  const list = result.ids;
  const size = 60;
  state.page = clamp(state.page, 0, Math.max(0, Math.ceil(result.total / size) - 1));
  const pager = el('div', 'pager');
  const change = (step) => {
    state.page += step;
    refresh();
  };
  const prev = button('', '上一页', () => change(-1)),
    next = button('', '下一页', () => change(1));
  prev.disabled = !state.page;
  next.disabled = (state.page + 1) * size >= result.total;
  pager.append(
    prev,
    el(
      'small',
      '',
      fmt(result.total) +
        ' 项  ·  ' +
        (state.page + 1) +
        ' / ' +
        Math.max(1, Math.ceil(result.total / size)),
    ),
    next,
  );
  box.append(pager);
  for (const i of list) {
    if (batchOpts?.active && isZoteroRecordUid(i)) {
      const wrap = el('div', 'rowWrap' + (state.selectedUids.has(i) ? ' selected' : ''));
      const lbl = el('label', 'checkCell');
      const cb = el('input', 'rowCheck');
      cb.type = 'checkbox';
      cb.checked = state.selectedUids.has(i);
      cb.dataset.uid = i;
      cb.setAttribute('aria-label', '选择 ' + (N[i]?.t || i));
      cb.onchange = () => {
        if (cb.checked) state.selectedUids.add(i);
        else state.selectedUids.delete(i);
        wrap.classList.toggle('selected', cb.checked);
        batchOpts.onSelectionChange?.();
      };
      lbl.append(cb);
      wrap.append(lbl, row(i, subtitle?.(i)));
      box.append(wrap);
    } else {
      box.append(row(i, subtitle?.(i)));
    }
  }
  if (!result.total) box.append(el('p', '', '当前筛选下没有条目。'));
  if (result.total > size) {
    const last = pager.cloneNode(true);
    last.firstChild.onclick = () => change(-1);
    last.lastChild.onclick = () => change(1);
    box.append(last);
  }
  box.scrollTop = 0;
}
async function catalog(keepFocus = false) {
  if (keepFocus) catalog.refocusSearch = true;
  const result = await api(
    'list',
    { ...filters(), filter: state.filter, q: state.catalogQuery, page: state.page },
    'view',
  );
  if (!result || state.tab !== 'list') return;
  merge('list', result.nodes);
  const box = $('catalog');
  box.replaceChildren();
  const pageZoteroUids = result.ids.filter(isZoteroRecordUid);
  const canBatch =
    TAXONOMY.length > 0 &&
    (pageZoteroUids.length > 0 || (state.sources.has('zotero') && ['all', 'record'].includes(state.filter)));
  if (!canBatch && state.batchMode) {
    state.batchMode = false;
    state.selectedUids.clear();
  }

  const top = el('div', 'catalogHead'),
    controls = el('div', 'catalogControls'),
    searchInput = el('input', 'catalogSearch'),
    filter = el('select');
  searchInput.type = 'search';
  searchInput.placeholder = '筛选当前列表（标题 / DOI / 标签）…';
  searchInput.value = state.catalogQuery || '';
  searchInput.setAttribute('aria-label', '筛选资料索引');
  searchInput.oninput = () => {
    clearTimeout(catalog.searchTimer);
    catalog.searchTimer = setTimeout(() => {
      state.catalogQuery = searchInput.value.trim();
      state.page = 0;
      catalog(true);
    }, 220);
  };
  filter.setAttribute('aria-label', '资料类型');
  for (const [key, title] of Object.entries({
    all: '全部资料',
    note: '笔记',
    pdf: 'PDF 文件',
    record: 'Zotero 书目',
    section: '目录章节',
    item: '阅读条目',
    concept: '概念',
    stub: '虚引用',
    idOnly: '仅有 OpenAlex 标识',
    single: '单页资料',
    manual: '待补目录',
    online: '仅在线',
  })) {
    const option = el('option', '', title);
    option.value = key;
    filter.append(option);
  }
  filter.value = state.filter;
  filter.onchange = () => {
    state.filter = filter.value;
    state.page = 0;
    catalog();
  };
  if (canBatch) {
    const batchToggle = button(
      'action batchToggle' + (state.batchMode ? ' active' : ''),
      state.batchMode ? '退出批量微调' : '批量微调领域',
      () => {
        state.batchMode = !state.batchMode;
        if (!state.batchMode) state.selectedUids.clear();
        catalog();
      },
    );
    controls.append(batchToggle);
  }
  controls.append(searchInput, filter);
  top.append(el('h2', '', '资料索引'), controls);
  box.append(top);

  const activeChips = el('div', 'line');
  if (state.catalogQuery) {
    const q = state.catalogQuery;
    activeChips.append(
      button('action', '搜索 “' + q + '” ×', () => {
        state.catalogQuery = '';
        state.page = 0;
        catalog();
      }),
    );
  }
  if (state.domain || state.domainGroup || state.project) {
    const labelText = [state.domain || state.domainGroup, state.project].filter(Boolean).join(' · ');
    activeChips.append(
      button('action', '领域：' + labelText + ' ×', () => {
        state.domain = null;
        state.domainGroup = null;
        state.project = null;
        state.page = 0;
        refresh();
      }),
    );
  }
  if (activeChips.childElementCount) box.append(activeChips);

  let updateBatchState = null;
  if (state.batchMode && canBatch) {
    const bar = el('div', 'batchBar');
    const infoRow = el('div', 'batchMeta');
    const countSpan = el('strong', 'batchCount', '');
    const selectAllBtn = button('action', '全选本页', () => {
      const allSelected =
        pageZoteroUids.length > 0 && pageZoteroUids.every((u) => state.selectedUids.has(u));
      if (allSelected) {
        for (const u of pageZoteroUids) state.selectedUids.delete(u);
      } else {
        for (const u of pageZoteroUids) state.selectedUids.add(u);
      }
      for (const cb of box.querySelectorAll('.rowCheck')) {
        const checked = state.selectedUids.has(cb.dataset.uid);
        cb.checked = checked;
        cb.closest('.rowWrap')?.classList.toggle('selected', checked);
      }
      updateBatchState();
    });
    const clearSelBtn = button('action', '清空', () => {
      state.selectedUids.clear();
      for (const cb of box.querySelectorAll('.rowCheck')) {
        cb.checked = false;
        cb.closest('.rowWrap')?.classList.remove('selected');
      }
      updateBatchState();
    });
    infoRow.append(countSpan, selectAllBtn, clearSelBtn);

    const formRow = el('div', 'batchFields');
    const domSel = el('select', 'domainSelect');
    domSel.id = 'batchDomainSelect';
    domSel.setAttribute('aria-label', '目标研究领域');
    const keepOpt = el('option', '', '不更改领域');
    keepOpt.value = '';
    domSel.append(keepOpt);
    for (const g of TAXONOMY) {
      const og = el('optgroup');
      og.label = g.name;
      for (const sd of g.subdomains || []) {
        const opt = el('option', '', sd);
        opt.value = g.name + ' / ' + sd;
        og.append(opt);
      }
      domSel.append(og);
    }

    const addInput = el('input', 'projInput');
    addInput.id = 'batchAddProj';
    addInput.type = 'text';
    addInput.placeholder = '添加项目标签 (如 proj/chempilot)';

    const remInput = el('input', 'projInput');
    remInput.id = 'batchRemProj';
    remInput.type = 'text';
    remInput.placeholder = '移除项目标签';

    const applyBtn = button('action primary', '应用批量微调', async () => {
      const uids = [...state.selectedUids];
      if (!uids.length) {
        notify('请先勾选需要微调的文献', true);
        return;
      }
      if (uids.length > 200) {
        notify('单次最多批量微调 200 篇文献', true);
        return;
      }
      const chosen = domSel.value || '';
      const sep = chosen.indexOf(' / ');
      const domain_group = sep >= 0 ? chosen.slice(0, sep) : null;
      const sub_domain = sep >= 0 ? chosen.slice(sep + 3) : null;
      const add_projects = addInput.value
        .split(/[,，\s]+/)
        .map((s) => s.trim())
        .filter(Boolean);
      const remove_projects = remInput.value
        .split(/[,，\s]+/)
        .map((s) => s.trim())
        .filter(Boolean);
      if (!domain_group && !add_projects.length && !remove_projects.length) {
        notify('请选择目标领域或填写添加/移除的项目标签', true);
        return;
      }
      applyBtn.disabled = true;
      applyBtn.textContent = '应用中…';
      try {
        const res = await api(
          'zotero-domain-batch-edit',
          { uids, domain_group, sub_domain, add_projects, remove_projects },
          'domain-batch-edit',
        );
        if (res) {
          applyDomainPayload(res.domains);
          notify(res.message || '批量微调已应用');
          state.selectedUids.clear();
          catalog();
        }
      } finally {
        applyBtn.disabled = false;
        applyBtn.textContent = '应用批量微调';
      }
    });

    formRow.append(domSel, addInput, remInput, applyBtn);
    bar.append(infoRow, formRow);
    box.append(bar);

    updateBatchState = () => {
      const n = state.selectedUids.size;
      countSpan.textContent = '已选 ' + fmt(n) + ' 篇';
      clearSelBtn.hidden = n === 0;
      const allPage =
        pageZoteroUids.length > 0 && pageZoteroUids.every((u) => state.selectedUids.has(u));
      selectAllBtn.textContent = allPage ? '取消全选本页' : '全选本页';
      applyBtn.disabled = n === 0;
    };
    updateBatchState();
  }

  paged(box, result, null, { active: state.batchMode && canBatch, onSelectionChange: updateBatchState });
  if (catalog.refocusSearch) {
    catalog.refocusSearch = false;
    searchInput.focus();
    const len = searchInput.value.length;
    searchInput.setSelectionRange(len, len);
  }
}
async function analysis() {
  const result = await api('gaps', { ...filters(), gap: state.gap, page: state.page }, 'view');
  if (!result || state.tab !== 'gap') return;
  merge('list', result.nodes);
  const box = $('analysis');
  box.replaceChildren(el('h2', '', '盲区分析 · 行动清单'));
  const types = {
    reading_gap: '高频被引待补',
    knowledge_gap: '常看未写笔记',
    review: '待复核热层页',
    match: '待确认同名匹配',
  };
  const desc = {
    reading_gap:
      '本地多篇论文共同引用、但尚未入库 Zotero 的文献（按本地引用次数排序）。可直接点「+ 待入库」加入下载清单。',
    knowledge_gap: '已翻阅至少 ' + data.theta + ' 次，但还没有整理成主库笔记的教材或讲义节点。',
    review: '已达到阅读阈值或置顶、需要对照原页复核公式与条件的草稿页。',
    match: '存在同名或疑似重复的本地候选条目，点开详情确认后再合并。',
  };
  const total = el('div', 'total');
  box.append(total);
  for (const [id, title] of Object.entries(types)) {
    const b = button(state.gap === id ? 'active' : '', title, () => {
      state.gap = id;
      state.page = 0;
      analysis();
    });
    b.append(el('b', '', fmt(result.counts[id])));
    total.append(b);
  }
  box.append(el('p', '', desc[state.gap]));
  if (state.gap === 'reading_gap') {
    const list = result.ids;
    const size = 60;
    state.page = clamp(state.page, 0, Math.max(0, Math.ceil(result.total / size) - 1));
    const pager = el('div', 'pager');
    const change = (step) => {
      state.page += step;
      refresh();
    };
    const prev = button('', '上一页', () => change(-1)),
      next = button('', '下一页', () => change(1));
    prev.disabled = !state.page;
    next.disabled = (state.page + 1) * size >= result.total;
    pager.append(
      prev,
      el(
        'small',
        '',
        fmt(result.total) +
          ' 项  ·  ' +
          (state.page + 1) +
          ' / ' +
          Math.max(1, Math.ceil(result.total / size)),
      ),
      next,
    );
    box.append(pager);
    for (const i of list) {
      const n = N[i];
      const sub =
        '图内被引 ' +
        (n.inc || 0) +
        ' · 本地来源 ' +
        (n.local || 0) +
        ' · ' +
        (n.doi || n.oa || n.year || '');
      const wrap = el('div', 'gapRowWrap');
      wrap.append(row(i, sub));
      if (n.oa) {
        const inLib = library.has(n.oa);
        const addBtn = button(
          'action gapActionBtn' + (inLib ? ' active' : ''),
          inLib ? '✓ 已在待入库' : '+ 待入库',
          async () => {
            addBtn.disabled = true;
            try {
              const cur = library.has(n.oa);
              await queueChange(cur ? 'remove' : 'add', { openalex: n.oa });
              const nowIn = library.has(n.oa);
              addBtn.classList.toggle('active', nowIn);
              addBtn.textContent = nowIn ? '✓ 已在待入库' : '+ 待入库';
              notify(nowIn ? '已加入待入库清单' : '已从待入库移除');
            } catch (e) {
              notify(e.message || '操作失败', true);
            } finally {
              addBtn.disabled = false;
            }
          },
        );
        wrap.append(addBtn);
      }
      box.append(wrap);
    }
    if (!result.total) box.append(el('p', '', '当前筛选下没有高频被引缺口。'));
    box.scrollTop = 0;
  } else {
    paged(box, result, (i) => {
      const n = N[i];
      return n.a === 'stub'
        ? '图内被引 ' +
            (n.inc || 0) +
            ' · 本地来源 ' +
            (n.local || 0) +
            ' · ' +
            (n.doi || n.oa || n.year || '')
        : src(i) + ' · 阅读 ' + n.h + ' 次';
    });
  }
}
let selectedRow = 0,
  found = [],
  timer;
function dismiss() {
  cancel('search');
  clearTimeout(timer);
  $('results').hidden = true;
  found = [];
}
async function lookup() {
  const q = $('query').value.trim(),
    box = $('results');
  if (!q) {
    dismiss();
    return;
  }
  const queryResult = await api('search', { q });
  if (!queryResult || $('query').value.trim() !== q) return;
  merge('search', queryResult.nodes);
  selectedRow = 0;
  box.hidden = false;
  box.replaceChildren();
  // Group search results so core assets (Notes, Zotero papers, whole Books) always appear above subsections
  const buckets = [
    { key: 'note', title: '我的笔记', items: [] },
    { key: 'paper', title: 'Zotero 科研论文', items: [] },
    { key: 'book', title: '教材与讲义整书', items: [] },
    { key: 'other', title: '章节、条目与其他', items: [] },
  ];
  for (const i of queryResult.ids) {
    const n = N[i];
    if (!n) continue;
    if (n.k === 'note') buckets[0].items.push(i);
    else if (n.s === 'zotero' && n.k === 'source' && n.b === undefined) buckets[1].items.push(i);
    else if (n.k === 'source' && n.a !== 'stub') buckets[2].items.push(i);
    else buckets[3].items.push(i);
  }
  found = [];
  let idx = 0;
  for (const bk of buckets) {
    if (!bk.items.length) continue;
    box.append(el('div', 'searchGroupHead', bk.title + ' · ' + bk.items.length));
    for (const i of bk.items) {
      found.push(i);
      const b = row(i, null, () => choose(i));
      if (!idx++) b.classList.add('focus');
      box.append(b);
    }
  }
  if (queryResult.total)
    box.prepend(
      button('action', '查看全部 ' + fmt(queryResult.total) + ' 项 →', () => {
        state.catalogQuery = q;
        state.filter = 'all';
        state.sources = new Set(Object.keys(S));
        state.temps = new Set(Object.keys(temperatures));
        state.stubs = true;
        dismiss();
        $('query').value = '';
        tab('list');
      }),
    );
  else box.append(el('p', '', '没有匹配。可尝试缩短标题或输入 DOI。'));
  box.scrollTop = 0;
}
function choose(i) {
  dismiss();
  $('query').value = '';
  $('query').blur();
  focusNode(i);
}
$('query').oninput = () => {
  dismiss();
  clearTimeout(timer);
  timer = setTimeout(lookup, 90);
};
$('query').onfocus = lookup;
$('query').onkeydown = async (e) => {
  if (e.isComposing) return;
  if (e.key === 'Enter') {
    clearTimeout(timer);
    if (!found.length) await lookup();
    if (found.length) choose(found[selectedRow]);
  }
  if (['ArrowUp', 'ArrowDown'].includes(e.key) && found.length) {
    e.preventDefault();
    const rows = $('results').querySelectorAll('.row');
    rows[selectedRow].classList.remove('focus');
    selectedRow = (selectedRow + (e.key === 'ArrowDown' ? 1 : -1) + found.length) % found.length;
    rows[selectedRow].classList.add('focus');
    rows[selectedRow].scrollIntoView({ block: 'nearest' });
  }
};
document.addEventListener('pointerdown', (e) => {
  if (!$('searchBox').contains(e.target)) dismiss();
});
document.addEventListener('keydown', (e) => {
  if ($('discover').open) return;
  if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'k') {
    e.preventDefault();
    $('query').focus();
  }
  if (e.key === 'Escape') {
    if (!$('results').hidden) {
      dismiss();
      $('query').blur();
    } else if (!$('help').open) {
      closeDetail();
      $('side').classList.remove('visible');
    }
  }
});
function help() {
  const box = $('helpText');
  box.replaceChildren(el('h2', '', '本地知识星图'));
  const part = (title, body) => box.append(el('h3', '', title), el('p', '', body));
  part(
    '双模式工作台',
    '「学习星图」聚焦主库笔记、书库与讲义；「科研领域」提供 Zotero 研究领域总览与项目视图，并支持在详情面板中一键跨模式跳转关联基础笔记或科研论文。',
  );
  part(
    '操作',
    '滚轮缩放，拖动画布或节点。单击查看证据，双击展开邻域。Ctrl K 在全部图层搜索标题、别名、作者与标识。点击结果会开启目标图层。',
  );
  part(
    '显示范围',
    '主干展示连接样本。全景按来源分区，每个点代表最多 100 条记录，点击可逐页浏览。邻域按跳数与优先级展开，最多显示 ' +
      state.limit +
      ' 个节点。资料索引支持分页浏览与批量微调 Zotero 领域/项目标签。',
  );
  for (const s of Object.values(S)) {
    const f = s.files;
    if (f.record)
      box.append(el('p', '', s.name + ' · ' + f.record + ' 条书目，' + f.pdf + ' 个 PDF 附件'));
  }
  part(
    '图例',
    '颜色代表来源（科研模式下可按研究领域分色），大小代表当前连接数。空心、半实心、实心分别表示冷、温、热或已核验。虚线空心圆代表未入库文献。箭头从引用方指向被引方。',
  );
  part(
    '最近清点',
    data.time +
      ' · 本地 SQLite 只读查询。清点后刷新页面即可。主库笔记按个人来源加权，状态不代表所有内容都经过事实核查。',
  );
  const text = {
    need_manual_toc: '份待补目录',
    online_only: '本仅在线',
    source_offline: '源离线',
    attachment_unavailable: '附件不可用',
  };
  for (const w of data.warnings)
    box.append(
      el('p', '', name(w.source) + '  ·  ' + (w.count || '') + (text[w.warning] || w.warning)),
    );
  for (const s of data.snapshots)
    part(
      'OpenAlex · ' + s.center,
      s.created_at +
        ' · ' +
        s.nodes +
        ' 个节点，' +
        s.edges +
        ' 条引文。每方向上限 ' +
        (s.scope.limit_per_direction || '未知') +
        '，非完整网络。' +
        (s.scope.errors || []).join(' '),
    );
  $('help').showModal();
}
$('info').onclick = $('guide').onclick = help;
$('closeHelp').onclick = () => $('help').close();
tab('map');
if (data.focus.length) detail(data.focus[0]);

for (const area of document.querySelectorAll('[inert]')) area.inert = false;
if ($('query').value) lookup();
