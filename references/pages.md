# 目录、读图与沉淀

以下将 `python -X utf8 -B scripts/kb.py` 简写为 `kb`。书目、附件和章节的 UID 不同。先从 `kb search "微分中值定理"` 得到 `book_uid`、`pdf_page`。Zotero 书目用 `kb show "zotero:条目键"` 找出 `contains` 下的 PDF 附件，书目没有附件时明确告知用户。

## BuildTOC

用 UID 定位书，或用 `kb build_toc --source lectures "PDF 的绝对路径或库内相对路径"`。路径只能指向该源的清点范围。书目刚新增时先同步该源。

- 首次清点计算 SHA-256 并抽取内置书签，按下一同级或上级起始页截断区间。只有正文的十进制页标签或核对过的实际页可用来校准。抽取 2–3 个不同物理页，严格多数一致才采用偏移。没有证据的偏移保留为空，不能当成零。
- 对标有 `need_manual_toc` 的书，查阅目录或提问命中书名时运行 `kb toc "book_uid" --preview 2`，实际查看缩略图。必要时从 7、12 继续，每次最多五页，最晚到第 15 页。扫描到可信目录后一次性提取层级。用 `kb render "book_uid" 物理页码` 抽查 2–3 个标题及页脚。无可辨目录、短论文或未读完时保留根节点和覆盖警告，不编造目录。
- 通过 `kb toc "book_uid" --json 输入.json` 录入完整目录。命令读取的 JSON 路径可用 `-` 改从 stdin 读取。sha 必须来自该书的实际渲染结果。samples 中每组依次为 PDF 页和印刷页。含罗马数字或无法换算时显式填 pdf_page。back_index_pages 是 PDF 物理页，未见索引则省略。仅校准书签时不填 sections。保留原有手工目录时一并提交。metadata 只填可复核的书目信息，可含 title、author、year、doi、isbn 或 arxiv_id。

```json
{
  "sha": "渲染返回的完整摘要",
  "samples": [[15, 1], [97, 83], [209, 195]],
  "back_index_pages": [209, 244],
  "sections": [
    {"level": 1, "title": "Preface", "pdf_page": 9},
    {"level": 1, "title": "Physical quantities and units", "printed_page": 1},
    {"level": 2, "title": "Physical quantities and quantity calculus", "printed_page": 3}
  ]
}
```

## QueryAndExpand

1. 用 `kb read "book_uid" 241`。cold 会返回图像路径和 sha。用本地图像查看工具实际读图。warm 及以上优先读缓存。精确数值、充要条件、矩阵、化学结构与复杂下标加 `--precise`，草稿必须回到 PNG。跨页按需追加下一页，不能推断尚未读到的部分。
2. 正常读图用 150 dpi，如 `kb render "book_uid" 241 --end 243`。密集页用 `kb render "book_uid" 241 --dpi 230`，220–250 dpi 仅允许单页。渲染和搜索不会人为累积命中。原 PDF 哈希不一致时立即清点，不复用旧缓存。
3. 当次整理带 LaTeX 的 Markdown、条目与引文，运行 `kb commit "book_uid" 241 输入.json`。只读了一段时标清范围。条目 id 在页内唯一。from、to 可用本页条目代号，to 也可用已存在的全局 UID，跨库规范概念用 concept。默认候选边为 draft。**语义边自动维护**：每次把冷页升温为 `warm` 前，先用 `kb search` / `search-titles` 查一遍本页核心概念、定理与方法是否已有对应的 `main:note`、`item`、`section` 或 `concept`；若有真实可核实的逻辑关系，必须在本次 `commit` 的 `edges` 中一并写入 1–3 条横向语义边（`depends_on` / `generalizes` / `equivalent` / `cites`）并写清 `context` 依据，避免只留下孤立的 `contains` 节点。没有真实关联时不要凑边。示例展示字段结构，内容须以实际页为准。

```json
{
  "sha": "渲染返回的完整摘要",
  "dpi": 150,
  "md": "按原图记录定理的条件和公式。",
  "status": "draft",
  "items": [
    {"id": "r", "kind": "theorem", "title": "罗尔中值定理"},
    {"id": "l", "kind": "theorem", "title": "拉格朗日中值定理"}
  ],
  "edges": [
    {"from": "l", "to": "r", "rel": "generalizes", "context": "两端函数值相同的特例"},
    {"from": "r", "concept": "闭区间极值定理", "rel": "depends_on", "context": "非恒定函数在内部取极值"}
  ],
  "citations": []
}
```

4. 命中达到 theta、`--pin`，或用户直接要求热层精转时，优先使用纯云端 **MinerU 热层流程**（不装本地模型）：
   - 运行 `kb mineru-status` 检查 `MINERU_API_TOKEN`（环境变量或 `.private/mineru.json`）。
   - 运行 `kb mineru "book_uid" 起始页 [--end 结束页] [--model vlm|pipeline] [--lang ch] [--pin]`（单次最多 5 页；也支持 `--import-zip 文件.zip` 导入从 `mineru.net` 手动下载的结果包）。
   - 脚本会自动裁剪最小临时 PDF 上传至 `mineru.net/api/v4`，原始 `full.md` 与 `content_list.json` 备份到 `.book_cache/.../mineru_raw/`，切图归档到 `assets/`，经过确定性 Markdown/LaTeX 清洗（去页眉/页脚/孤立页码、统一 `$$...$$` / `$...$`、重写图片相对路径）后以 `"status": "mineru"` 写入 `hot` 层，并确保对应 150 dpi 原页 PNG 存在。
   - **必须由读图 LLM 对照返回的原页 PNG 检查公式、符号、条件与切图**；核验通过后在 `kb commit` 中传 `"status": "verified"` 与具体 `review`（同时按需补 `items` / `edges`）。无实际复核记录时保持 `mineru`（`hot`），禁止盲升 `verified`。
   - 已有 `verified` 页禁止被 MinerU 降级覆盖。提交同页省略 items、edges、citations 时保留上版，显式空数组清除该组。缓存状态与关系状态分别维护。
5. 缓存在 `.book_cache/源/书籍标识摘要/内容摘要/`。相同相对路径替换 PDF 时旧页失效并隔离，保留历史转写。提交后刷新本机网页。
