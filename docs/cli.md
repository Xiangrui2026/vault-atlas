# CLI 命令速查

所有命令均在技能根目录运行，前缀为 `python -X utf8 -B scripts/kb.py`（下表简写为 `kb`）。输出始终为 UTF-8 JSON，失败时退出码非零。

---

## 1. 清点、服务与校验

| 命令 | 说明 |
| --- | --- |
| `kb inventory [--source ID] [--rehash] [--open] [--embed-titles]` | 增量清点全部/指定源，刷新图谱与 `web_rank`（别名：`清点`） |
| `kb sync [--source ID] [--rehash] [--open]` | 仅同步索引，默认不导出启动入口（别名：`sync_source`） |
| `kb status` | 查看各源节点数、关系数、覆盖警告、待复核页面、失效缓存与孤儿声明 |
| `kb verify` | 只读审计外键、FTS5、页码范围、快照摘要及 `web_rank` 一致性 |
| `kb open` / `kb serve` / `kb stop` | 打开浏览器 / 仅启动或复用回环服务 / 停止服务 |
| `kb queue` | 读取网页端勾选的待入库清单 `.private/reading-list.json` |

## 2. 联邦检索与语义索引

| 命令 | 说明 |
| --- | --- |
| `kb search "关键词" [--scopes ...] [-k 6] [--mode bm25\|hybrid]` | 联邦检索笔记正文、数学符号与已读页（别名：`kb_search`） |
| `kb search-titles "主题" [--kind all\|note\|source\|section] [--sources ...] [-k 10] [--flat] [--mode hybrid\|vector\|bm25] [--min-sim 0.72]` | 跨语种快速检索冷层书目、目录章节与笔记 |
| `kb embed` | 为笔记和已读条目生成离线 E5 向量写入 `doc_chunks` |
| `kb embed-titles [--books-only] [--include-refs] [--batch-size 64] [--rebuild]` | 构建或增量更新 `.private/title_index/` |

## 3. 节点详情、按需读图与目录维护

| 命令 | 说明 |
| --- | --- |
| `kb show "UID"` | 查看节点元数据、别名及所有直接关联边 |
| `kb render "book_uid" 页码 [--end 结束页] [--dpi 150]` | 渲染 PDF 页为 PNG 至 `.book_cache`（220–250 dpi 仅限单页；别名：`render_pages`） |
| `kb read "book_uid" 页码 [--precise] [--pin]` | 按冷/温/热策略读取页面，返回图像路径与 `sha`（别名：`expand`） |
| `kb commit "book_uid" 页码 输入.json` | 写入页转写 Markdown、条目、关系与引文，并触发 `reconcile`（别名：`commit_page`） |
| `kb toc "book_uid" [--preview 页码] [--json 输入.json] [--source ID]` | 预览目录页缩略图、校准页偏或录入单本手工目录（别名：`build_toc`） |
| `kb toc-pack 清单.json [--apply]` | 批量校验并导入手工目录（不加 `--apply` 仅做 dry-run 核查） |
| `python -X utf8 -B scripts/recall.py [--apply]` | 列出或触发 iCloud 占位 PDF 本地实体化读取 |

详细 JSON 格式与读图协议见 [references/pages.md](../references/pages.md)。

## 4. 引文、人工关系与 OpenAlex

| 命令 | 说明 |
| --- | --- |
| `kb cite "来源UID" 描述.json --context "原句" [--page 页] [--verified]` | 添加人工引文证据（别名：`add_citation`） |
| `kb link "源UID" "目标UID" --rel depends_on\|generalizes\|equivalent\|cites --context "依据" [--page 页] [--verified]` | 添加人工关系边 |
| `kb confirm "refs:占位UID" "本地候选UID"` | 人工确认弱匹配候选并重放合并证据 |
| `kb citations "UID"` | 查询引出、引入、耦合（coupling）与共引（cocitation） |
| `kb oa-search "论文题名" [--limit 6]` | 按公开题名查询 OpenAlex 候选论文 |
| `kb openalex DOI\|W标识 [--limit 20]` | 拉取单篇论文双向引文并入库（最多 100） |
| `kb import-oa 快照.json` | 导入兼容 `openalex-citation-snapshot/1` 的 JSON 快照 |
| `kb oa-sync [--apply] [--limit 500] [--refresh]` | 统计或按授权批量同步 Zotero DOI 之间的直接引用边 |
| `kb oa-bibliography [--fetch] [--apply] [--limit 25000]` | 分批补查公开 W 标识一跳参考文献并写入图谱 |

引文规则与快照规范见 [references/citations.md](../references/citations.md)。

## 5. 图谱导出

| 命令 | 说明 |
| --- | --- |
| `kb ego [--focus UID ...] [--radius 1\|2] [--limit 250] [--sources ...] [--rels ...] [--no-cold] [--no-stubs]` | 输出有界邻域 JSON |
| `kb export [同 ego 参数]` | 保存默认启动视图并维护兼容入口 `graph.html`（别名：`export_graph`） |
