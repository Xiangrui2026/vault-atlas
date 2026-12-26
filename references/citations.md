# 引文与 OpenAlex

下列 kb 表示 `python -X utf8 -B scripts/kb.py`。论文本地可用性分为 Zotero 书目、可读 PDF 和未入库虚引用。笔记正文中显式 DOI、arXiv、ISBN 引用是机器抽取的候选关系。paper-reading 的 YAML 中的 DOI 等字段视为笔记自身标识，正文参考文献不作为自身标识。

## 联网与证据

- `kb oa-search "论文题名" --limit 6` 查询候选。题名有歧义时先比较作者与年份。联网查询只用所需的公开题名或标识，不发送私人注释或正文。可选进程环境变量 OPENALEX_API_KEY 不写入清单或快照。
- `kb openalex 10.1021/ja903726m --limit 40` 或 `kb openalex W2001283055`。按当前任务选定论文，默认每方向 20，最多 100。源记录的 referenced_works 是向外引用，cites 筛选返回引用该工作的论文。补齐已取节点间可见的其他直接引文。仅相关或共同出现不能构成引用证据。
- `kb import-oa 快照.json` 兼容 `openalex-citation-snapshot/1`。可直接导入库内 openalex-citation-analysis 或 Zotero 引文插件导出的该格式。旧版先用对应技能转换。原始快照按内容摘要保存在 `.book_cache/snapshots/`，重复导入不重复计边。无效边、重复节点或中心缺失拒绝整个导入。
- `kb citations "zotero:条目键"` 给出引出、引入、共同参考 coupling 和共同被引 cocitation 及实际共享节点。用 `kb show "UID"` 展开证据。引用方向从引用方指向被引方。历史快照合并后的实际入度可大于单次上限，不能用作全局被引数。OpenAlex 快照的 verified 只证明数据库中存在这条边，不能据此推测论文间的支持或反驳关系。报告快照时间、范围、截断与错误。
- 导入结束时刷新本机网页。默认清点不访问网络。
- `kb oa-sync` 在本机统计 Zotero 中有 DOI、已核对和待核对的书目数量。仅在用户明确允许把该批公开 DOI 提交到 OpenAlex 后，执行 `kb oa-sync --apply`。每批 25 条，默认单次最多 500 条，用 --limit 调整。只写回两端均在本地书目集合中的直接引用。默认跳过已核对标识，--refresh 可重新核对。没有元数据的项留待后续，保留快照日期和范围。用户若授权日后清点时增量联网，先清点再执行增量匹配并导出。

## 证据写入与归并

- `kb cite "来源UID" 描述.json --context "引用原句" --page 25`。描述示例为 `{"doi":"10.1021/ja903726m","title":"文章原题","authors":["First Last"],"year":2009}`，可只给强标识。页面 commit 中 citations 数组沿用这些字段，另可加 from 与 context。
- `kb link "源UID" "目标UID" --rel depends_on --context "依据"` 可记录依赖、等价、推广或直接引文。已核实关系显式添加 `--verified`。已知 PDF 页码用 `--page`。不把无证据猜测写成已验证关系。
- 规范化 DOI、arXiv 或 ISBN 后先精确匹配，再比较标题 Jaccard、第一作者姓和年份相差至多 1 年，权重分别为 0.65、0.20、0.15。缺失项不加分。高阈值 0.90 唯一命中才自动合并，低阈值 0.65 以上的歧义保留 possible_match。冲突强标识不通过弱匹配覆盖。
- 核对候选后用 `kb confirm "refs:占位标识" "本地候选UID"`。新增文献时同一事务重放证据，归并入边与出边，保留上下文、证据页和最高状态。删除源后仍可从 claims 查失效记录。

## 在线发现与待入库

在论文详情中点击「相关论文」读取 related_works，点击「我引用的」读取 referenced_works，点击「引用我的」查询 cites:W… 并按结果分页。每页 10 条，引用计数可能与实际返回的列表总数不同，以列表为准。无标识时由用户确认公开题名并选择原论文。相关推荐只供查找，不构成引用。在线查询不改图谱、原始快照或 Zotero。清单中 kind 为 related、refs 或 citing，center 为当时的来源论文。每个 OpenAlex 标识只保存一次。
