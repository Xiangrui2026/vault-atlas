# Vault Atlas · 知识星图

> 本地优先的联邦个人知识库索引、按需读图、引文网络与交互式星图系统。

Vault Atlas 将散落在多个本地目录中的 **Obsidian 笔记**、**共享笔记库**、**iCloud 书籍/讲义/论文 PDF** 与 **Zotero 文献库** 统一编目到同一个只读安全的 SQLite（FTS5）图谱数据库中，在不修改任何原书、笔记或 Zotero 数据库的前提下，提供联邦混合检索、冷/温/热分级按需读图、OpenAlex 双向引文对齐、学习盲区与引文缺口分析，以及只监听本机回环地址的交互式星图 Web 界面。

同时，它也是一个可直接供 AI Agent 调用的 Skill（见 [SKILL.md](SKILL.md)），所有 CLI 命令均返回结构化 JSON。

---

## 目录

- [界面演示](#界面演示)
- [核心特性](#核心特性)
- [架构设计](#架构设计)
- [目录结构与模块职责](#目录结构与模块职责)
- [快速开始](#快速开始)
- [核心概念与设计不变量](#核心概念与设计不变量)
- [CLI 命令速查](#cli-命令速查)
- [Web 交互式知识星图](#web-交互式知识星图)
- [数据库 Schema 概览](#数据库-schema-概览)
- [测试、校验与运维](#测试校验与运维)
- [隐私、备份与恢复](#隐私备份与恢复)
- [延伸文档](#延伸文档)
- [常见问题](#常见问题)

---

## 界面演示

![Vault Atlas 知识星图界面演示](docs/demo.jpg)

> 上图为本机运行截图（左上角个人信息已脱敏）。

- **顶部导航**：在 **关系图谱**、**资料索引** 与 **盲区分析** 之间切换；右侧提供全局搜索（`Ctrl + K`，支持笔记、章节与 DOI）、**待入库** 清单入口与本地服务状态指示。
- **左侧筛选栏**：
  - **来源图层**：按来源独立开关（主知识库、笔记共享库、Zotero 论文、iCloud 书籍/论文、Lectures 讲义、库内 PDF、引文与概念）。
  - **关系类型**：按 `双链`、`包含`、`引用`、`依赖`、`等价`、`推广` 过滤有向边。
  - **阅读状态**：按 `冷层`、`温层`、`热层`、`已核验` 区分知识沉淀程度。
- **画布视图切换**：支持 **主干 / 全景 / 邻域 / 引文** 四种视图模式、`1 跳 / 2 跳` 展开半径及返回栈；左下角提供缩放、适应窗口与标签开关（`T`）。

---

## 核心特性

- **多源联邦索引（严格只读）**：统一接入主知识库（Obsidian Vault）、外部共享库、库内 PDF、iCloud Books / Lectures / Papers 以及 Zotero（通过 SQLite + WAL 临时快照只读查询），绝不改写任何源库文件。
- **冷 / 温 / 热 / 已核验分级读图**：冷层仅抽取目录（TOC）与页码偏移校准，不做整书 OCR；按需渲染指定 PDF 页为 PNG（`read` / `render`），读图后通过 `commit` 沉淀带 LaTeX 的 Markdown、条目、关系与引文，并支持 `mineru` 精转与人工核验升级。
- **双轨混合检索**：
  - 全文检索（`search`）：SQLite FTS5 + 中文二元组 + 数学符号映射（如 `∂` 召回 `\partial`）+ BM25 / 可选离线 E5 语义向量 + RRF 融合排序。
  - 冷层标题与目录语义检索（`search-titles`）：独立于 `kb.sqlite` 存储在 `.private/title_index/`，支持跨语种快速定位冷层书籍、章节与笔记，再按需升温读图。
- **证据驱动的引文与知识图谱**：将“证据声明（`claims`）”与“去重图边（`edges`）”分离，支持 DOI / arXiv / ISBN 强标识与标题-作者-年份弱匹配归并、人工 `confirm`、虚引用（`stub`）追踪、学习盲区与引文缺口计算。
- **OpenAlex 按需对齐与在线发现**：常规清点完全离线；支持授权的批量 DOI 同步（`oa-sync`）、一跳参考文献补查（`oa-bibliography`）、快照导入（`openalex-citation-snapshot/1`），以及网页端按点击分页查询「相关论文 / 我引用的 / 引用我的」并加入本地待入库清单。
- **安全的本机 Web 星图**：`server.py` 仅绑定 `127.0.0.1:17861`，严格 CSP、同源校验、自定义请求头、PDF 白名单与 HTTP Range 按需流式读取。

---

## 架构设计

### 1. 整体分层架构

```mermaid
flowchart TB
    subgraph SRC["数据源层（严格只读）"]
        M["主知识库 Vault<br/>(Markdown / YAML / 双链)"]
        E["外部共享 Vault<br/>(trust: external)"]
        P["PDF 书库<br/>(iCloud Books / Lectures / Papers / 库内 PDF)"]
        Z["Zotero 个人库<br/>(SQLite + WAL 临时私有快照)"]
    end

    subgraph ING["接入与同步层（scripts/）"]
        INV["inventory.py<br/>增量清单与变更检测"]
        VLT["vault.py<br/>双链 / 标识符 / 笔记解析"]
        ZOT["zotero.py<br/>书目与附件分离读取"]
        BKS["books.py & toc_pack.py<br/>SHA-256 / 书签 / 页码校准"]
        REF["references.py & openalex.py<br/>证据归并 / 快照导入"]
        BIB["bibliography.py & library_edges.py<br/>DOI 同步 / 一跳参考文献"]
    end

    subgraph STO["存储与缓存层（均位于本目录）"]
        DB[("kb.sqlite<br/>nodes / edges / claims<br/>page_cache / FTS5 / web_rank")]
        BC[".book_cache/<br/>PNG / MD / TOC / ledger / snapshots"]
        TI[".private/title_index/<br/>vectors.npy + meta.json"]
        MAN["inventory.json<br/>源清单与变更基线"]
        RL[".private/reading-list.json<br/>用户勾选待入库清单"]
    end

    subgraph QRY["检索、图计算与健康检查"]
        SRCH["search.py<br/>BM25 + E5 混合检索 (RRF)"]
        TS["title_search.py<br/>冷层标题/目录语义检索"]
        GRP["graph.py & web_index.py<br/>邻域 BFS / 全景 / 盲区与缺口"]
        HLT["health.py<br/>只读完整性审计"]
    end

    subgraph UI["交互与服务层"]
        CLI["kb.py CLI<br/>统一 JSON 接口 (AI Skill 入口)"]
        SRV["server.py<br/>回环 HTTP API (127.0.0.1:17861)"]
        WEB["assets/ 前端星图<br/>主干 / 全景 / 邻域 / 引文"]
        DSC["discovery.py<br/>OpenAlex 按点击查询 (15min 缓存)"]
    end

    OA[("OpenAlex API<br/>(仅授权/点击时联网)")]

    M --> VLT
    E --> VLT
    P --> BKS
    Z --> ZOT
    VLT --> INV
    ZOT --> INV
    BKS --> INV
    REF --> INV
    BIB --> REF

    INV --> DB
    INV --> MAN
    BKS --> BC
    REF --> BC
    TS --> TI

    DB --> SRCH
    DB --> TS
    DB --> GRP
    DB --> HLT

    SRCH --> CLI
    TS --> CLI
    GRP --> CLI
    HLT --> CLI
    CLI --> DB
    CLI --> BC
    CLI --> TI

    GRP --> SRV
    DB --> SRV
    P -.->|"HTTP Range 白名单直读"| SRV
    SRV --> WEB
    SRV --> DSC
    DSC <--> OA
    DSC --> RL
    BIB -.->|"显式授权"| OA
    REF -.->|"显式查询/导入"| OA
```

### 2. 冷 / 温 / 热 / 已核验 分级读图流转

```mermaid
stateDiagram-v2
    [*] --> cold: 首次清点 PDF（仅抽取书签/校准页偏，不做整书 OCR）
    cold --> cold: read / render（仅生成 PNG 至 .book_cache）
    cold --> warm: commit（status=draft，写入 LaTeX Markdown / 条目 / 边）
    warm --> warm: 重复命中（hit_count += 1）
    warm --> promotion_due: hit_count >= theta 或 pin=true
    promotion_due --> hot: commit（status=mineru，导入精转结果）
    promotion_due --> verified: commit（status=verified，附人工原页复核记录）
    hot --> verified: 人工复核通过
    warm --> stale: 原 PDF SHA-256 变更
    hot --> stale: 原 PDF SHA-256 变更
    verified --> stale: 原 PDF SHA-256 变更
    stale --> warm: 基于新版 SHA-256 重新 read + commit
```

> 说明：`read` / `render` **不会**自动写入 `page_cache`；只有执行 `commit` 后页面状态才会从 `cold` 升至 `warm` / `hot` / `verified`。`stale` 历史转写会被隔离保留，不污染新版图谱。

### 3. 联邦检索与混合召回管线

```mermaid
flowchart LR
    Q["用户查询 Query"] --> LEX["词法路<br/>FTS5 BM25 + 中文二元组<br/>+ 数学符号规范化"]
    Q --> VEC["语义路（可选离线 E5）<br/>doc_chunks 或 .private/title_index/"]
    LEX --> RRF["RRF 融合排序<br/>κ = 60"]
    VEC --> RRF
    RRF --> W["加权调整<br/>source.weight × 状态权重<br/>(verified 1.15 / hot 1.05 / warm 0.95 / cold 0.90)"]
    W --> G["按信任域分组截断<br/>main / external / pdf"]
    G --> OUT["JSON 结果 + coverage_warnings"]
```

---

## 目录结构与模块职责

```text
vault-atlas/
├── SKILL.md                     # AI Agent 技能指令与实战检索经验
├── README.md                    # 本文档
├── sources.example.json         # 脱敏数据源配置模板（复制为 sources.json 使用）
├── sources.json                 # 本地数据源配置（已加入 .gitignore）
├── requirements.txt             # 核心 Python 依赖（PyMuPDF, PyYAML）
├── 打开知识图谱.cmd               # Windows 双击启动并打开本机星图
├── 清点并打开.cmd                 # Windows 双击执行增量清点并打开星图
├── docs/
│   └── demo.jpg                 # README 演示截图（已脱敏）
├── agents/
│   └── openai.yaml              # Agent 元数据与默认提示语
├── references/
│   ├── maintenance.md           # 运维、来源规则、算法参数与恢复手册
│   ├── pages.md                 # BuildTOC 与按需读图/提交协议
│   └── citations.md             # 引文匹配、OpenAlex 同步与在线发现协议
├── scripts/
│   ├── kb.py                    # 统一 CLI 入口（stdout 始终为 JSON）
│   ├── core.py                  # Store 事务封装、写屏障、路径安全、原子写入
│   ├── schema.sql               # SQLite Schema（含 FTS5 与 web_rank）
│   ├── inventory.py             # 全源增量扫描、哈希跳过、移动/缺失/离线判定
│   ├── vault.py                 # Markdown/YAML 解析、双链与标识符提取
│   ├── zotero.py                # Zotero SQLite + WAL 临时快照只读适配器
│   ├── books.py                 # PDF SHA-256、书签校验、页偏校准、渲染与提交
│   ├── toc_pack.py              # 批量人工目录（TOC）校验与导入
│   ├── recall.py                # 按需触发 iCloud 占位 PDF 实体化读取
│   ├── references.py            # claims → edges 证据归并、强弱匹配、虚引用管理
│   ├── openalex.py              # OpenAlex 查询、快照导入与引文邻域统计
│   ├── library_edges.py         # 本地 Zotero DOI 批量同步 OpenAlex 边
│   ├── bibliography.py          # 公开 OpenAlex W 标识一跳参考文献补查
│   ├── discovery.py             # Web 端点击驱动的在线文献发现与待入库队列
│   ├── search.py                # FTS5 BM25 + 可选离线 E5 + RRF 联邦检索
│   ├── title_search.py          # 独立冷层标题/目录语义检索索引引擎
│   ├── graph.py                 # 有界邻域 BFS、全景聚合、盲区与缺口计算
│   ├── web_index.py             # web_rank 派生排序与检索表维护
│   ├── viewer.py                # 本机服务启停、健康检查与兼容入口管理
│   ├── server.py                # 回环 HTTP API、静态白名单与 PDF Range 服务
│   └── health.py                # 只读数据库、清单、快照与索引审计
├── assets/
│   ├── index.html               # 星图前端入口
│   ├── launch.html              # 兼容启动页（生成为根目录 graph.html）
│   ├── style.css                # 界面样式
│   ├── atlas.js                 # 状态管理、API 通信与主控逻辑
│   ├── sky.js                   # 星图画布渲染与交互
│   ├── panorama.js              # 全景分源网格视图
│   ├── discovery.js             # OpenAlex 在线发现与待入库面板
│   └── panels.js                # 详情抽屉、检索列表与筛选面板
├── tests/
│   ├── test_atlas.py            # 核心流程隔离单元测试
│   ├── test_title_search.py     # 标题语义索引单元测试
│   ├── test_viewer.py           # 服务与 API 单元测试
│   └── browser.cjs              # Playwright 端到端界面回归脚本
└── [运行时生成/忽略目录]
    ├── kb.sqlite                # 主图谱与全文索引数据库
    ├── inventory.json           # 文件清单与变更基线
    ├── graph.html               # 小型跳转入口（不含图谱快照）
    ├── .book_cache/             # 渲染 PNG、页转写 MD、TOC、台账与快照
    ├── .private/                # 待入库清单、title_index/、私有临时文件
    └── .models/                 # 可选离线 ONNX 模型权重（如 multilingual-e5-small）
```

---

## 快速开始

### 环境要求

- **Python 3.11+**（内置支持 SQLite FTS5）
- 核心依赖（见 [requirements.txt](requirements.txt)）：
  - `PyMuPDF>=1.24,<2`
  - `PyYAML>=6,<7`
- 可选依赖（仅离线 E5 语义向量检索需要）：
  - `onnxruntime`、`tokenizers`、`numpy`
  - 本机量化模型置于 `.models/multilingual-e5-small/`
- 可选测试依赖（端到端浏览器回归）：
  - Node.js + Playwright + Chrome

### 1. 安装核心依赖

```powershell
python -m pip install -r requirements.txt
```

Windows 下建议始终使用 `python -X utf8 -B scripts/kb.py ...` 以确保 UTF-8 JSON 输出且不产生多余 `.pyc`。

### 2. 配置 `sources.json`

从模板复制并按本机目录修改（`sources.json` 已在 `.gitignore` 中忽略，不会被提交）：

```powershell
Copy-Item sources.example.json sources.json
```

参考以下脱敏模板：

```json
{
  "theta": 2,
  "low": 0.65,
  "high": 0.9,
  "kappa": 60,
  "beta": [0.65, 1.0, 0.65],
  "radius": 1,
  "limit": 250,
  "e5": {
    "model": ".models/multilingual-e5-small/model_quantized.onnx",
    "tokenizer": ".models/multilingual-e5-small/tokenizer.json"
  },
  "exclude_pdf_pattern": "习题|试卷|真题|solution( manual)?[.]pdf$",
  "sources": [
    {
      "id": "main",
      "name": "主知识库",
      "type": "vault",
      "root": "../..",
      "trust": "primary",
      "writable": 1,
      "weight": 1,
      "exclude": ["Skills", "Attachments", "AGENTS.md"]
    },
    {
      "id": "lectures",
      "name": "Lectures 讲义",
      "type": "pdf_library",
      "root": "~/iCloudDrive/iCloudDrive/Lectures",
      "trust": "source",
      "writable": 0,
      "weight": 1
    },
    {
      "id": "zotero",
      "name": "Zotero 论文",
      "type": "pdf_library",
      "adapter": "zotero",
      "root": "~/Zotero",
      "library": 1,
      "trust": "source",
      "writable": 0,
      "weight": 1
    }
  ]
}
```

> 注意：`sources.json` 中 `id` 是永久命名空间；更换根路径请新增 ID，停用来源设置 `"enabled": false` 即可保留历史索引。主库必须显式排除 `Skills`。

### 3. 首次清点与打开星图

```powershell
# 全量增量清点（离线，不联网、不改写任何源库）
python -X utf8 -B scripts/kb.py inventory

# 可选：清点同时刷新冷层标题语义索引（需已安装 E5 可选依赖与本地模型）
python -X utf8 -B scripts/kb.py inventory --embed-titles

# 启动本机只读服务并在浏览器打开星图（http://127.0.0.1:17861/）
python -X utf8 -B scripts/kb.py open

# 停止本机服务
python -X utf8 -B scripts/kb.py stop
```

Windows 用户也可直接双击根目录下的 `清点并打开.cmd` 或 `打开知识图谱.cmd`。

---

## 核心概念与设计不变量

| 概念 | 说明 |
| --- | --- |
| **写屏障** | Schema 层通过 `CHECK(writable=0 OR (trust='primary' AND type='vault'))` 约束；当前实现永远不会写入笔记、原书或 Zotero，所有衍生物均保存在本技能目录。 |
| **信任域权重** | 默认检索融合权重：`verified = 1.15`、`hot = 1.05`、`warm = 0.95`、`cold = 0.90`，再乘以来源的 `weight`。主库笔记的 `verified` 表示个人来源优先。 |
| **证据与图边分离** | 所有来源关系先写入 `claims` 表（保留上下文、证据页、状态与版本），再由 `reconcile` 归并生成去重后的 `edges` 表。删除源后仍可从 `claims` 追查失效记录。 |
| **强/弱匹配归并** | 规范化 DOI / arXiv / ISBN 后先精确匹配；无冲突强标识时，按标题 Jaccard（0.65）、第一作者姓（0.20）、年份差 ≤ 1（0.15）打分，`≥ 0.90` 唯一命中自动合并，`≥ 0.65` 保留 `possible_match` 待人工 `confirm`。 |
| **学习盲区与引文缺口** | 书页命中次数 `≥ theta`（默认 2）且未与主库笔记直接相连记为**学习盲区**；虚引用（`stub`）入度 `≥ 2` 记为**引文缺口**。 |
| **等价文件（equivalent）** | 仅当多个 PDF 的 SHA-256 完全一致时才建立 `equivalent` 边，保留各自路径与打开入口；同名或相似文件不会自动等价。 |
| **原子落盘与台账** | SQLite 先提交 `pending` 队列，再原子替换清单与缓存；手工关系、人工确认与快照记录会归档到 `.book_cache/ledger.json`，便于重建恢复。 |

---

## CLI 命令速查

所有命令均在技能目录运行，前缀为 `python -X utf8 -B scripts/kb.py`（下表简写为 `kb`），输出为 UTF-8 JSON，失败时退出码非零。

### 清点、服务与校验

| 命令 | 说明 |
| --- | --- |
| `kb inventory [--source ID] [--rehash] [--open] [--embed-titles]` | 增量清点全部/指定源，刷新图谱与 `web_rank`（别名：`清点`） |
| `kb sync [--source ID] [--rehash] [--open]` | 仅同步索引，默认不导出启动入口（别名：`sync_source`） |
| `kb status` | 查看各源节点数、关系数、覆盖警告、待复核页面、失效缓存与孤儿声明 |
| `kb verify` | 只读审计外键、FTS5、页码范围、快照摘要及 `web_rank` 一致性 |
| `kb open` / `kb serve` / `kb stop` | 打开浏览器 / 仅启动或复用回环服务 / 停止服务 |
| `kb queue` | 读取网页端勾选的待入库清单 `.private/reading-list.json` |

### 联邦检索与语义索引

| 命令 | 说明 |
| --- | --- |
| `kb search "关键词" [--scopes ...] [-k 6] [--mode bm25\|hybrid]` | 联邦检索笔记正文、数学符号与已读页（别名：`kb_search`） |
| `kb search-titles "主题" [--kind all\|note\|source\|section] [--sources ...] [-k 10] [--flat] [--mode hybrid\|vector\|bm25] [--min-sim 0.72]` | 跨语种快速检索冷层书目、目录章节与笔记 |
| `kb embed` | 为笔记和已读条目生成离线 E5 向量写入 `doc_chunks` |
| `kb embed-titles [--books-only] [--include-refs] [--batch-size 64] [--rebuild]` | 构建或增量更新 `.private/title_index/` |

### 节点详情、按需读图与目录维护

| 命令 | 说明 |
| --- | --- |
| `kb show "UID"` | 查看节点元数据、别名及所有直接关联边 |
| `kb render "book_uid" 页码 [--end 结束页] [--dpi 150]` | 渲染 PDF 页为 PNG 至 `.book_cache`（220–250 dpi 仅限单页；别名：`render_pages`） |
| `kb read "book_uid" 页码 [--precise] [--pin]` | 按冷/温/热策略读取页面，返回图像路径与 `sha`（别名：`expand`） |
| `kb commit "book_uid" 页码 输入.json` | 写入页转写 Markdown、条目、关系与引文，并触发 `reconcile`（别名：`commit_page`） |
| `kb toc "book_uid" [--preview 页码] [--json 输入.json] [--source ID]` | 预览目录页缩略图、校准页偏或录入单本手工目录（别名：`build_toc`） |
| `kb toc-pack 清单.json [--apply]` | 批量校验并导入手工目录（不加 `--apply` 仅做 dry-run 核查） |
| `python -X utf8 -B scripts/recall.py [--apply]` | 列出或触发 iCloud 占位 PDF 本地实体化读取 |

### 引文、人工关系与 OpenAlex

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

### 图谱导出

| 命令 | 说明 |
| --- | --- |
| `kb ego [--focus UID ...] [--radius 1\|2] [--limit 250] [--sources ...] [--rels ...] [--no-cold] [--no-stubs]` | 输出有界邻域 JSON |
| `kb export [同 ego 参数]` | 保存默认启动视图并维护兼容入口 `graph.html`（别名：`export_graph`） |

---

## Web 交互式知识星图

启动后访问 `http://127.0.0.1:17861/`。

- **四种视图模式**：主干（真实关系骨架）、全景（按来源分组聚合）、邻域（以焦点为中心的 BFS）、引文（引用与耦合网络）。
- **安全边界**：
  - 仅绑定回环地址 `127.0.0.1:17861`，校验 `Host` 与 `Origin`。
  - 全部 `POST /api/*` 与 `/stop` 要求自定义请求头 `X-Vault-Atlas: 1`。
  - 严格 `Content-Security-Policy`（`default-src 'none'`、`script-src 'self'`、`frame-ancestors 'none'`）。
  - SQLite 以 `PRAGMA query_only=ON` 只读事务按请求读取；浏览器无法写入图谱。
- **HTTP 路由**：

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| `GET` | `/`、`/style.css`、`/app.js` | 白名单静态资源（`app.js` 按序拼接前端模块） |
| `GET` | `/health` | 返回当前实例摘要，用于进程复用与端口冲突检测 |
| `GET` | `/pdf?uid=...` | 基于索引 UID 白名单的 HTTP Range PDF 按需流式读取 |
| `POST` | `/api/init` | 初始化源列表、统计、快照与覆盖警告 |
| `POST` | `/api/graph` | 查询投影子图（前端上限 500 节点，返回短数字边索引） |
| `POST` | `/api/detail` | 分页获取节点详情与关联证据 |
| `POST` | `/api/list`、`/api/search`、`/api/gaps`、`/api/tile` | 列表、检索（字面优先 + 可用时追加标题语义）、盲区/缺口与全景分块 |
| `POST` | `/api/panorama` | 按来源汇总全景分组 |
| `POST` | `/api/discover` | 点击驱动的 OpenAlex 发现（进程内缓存 15 分钟） |
| `POST` | `/api/queue` | 将显式勾选的公开书目写入 `.private/reading-list.json` |
| `POST` | `/stop` | 优雅关闭本地服务 |

---

## 数据库 Schema 概览

`kb.sqlite` 定义于 [scripts/schema.sql](scripts/schema.sql)（当前 `PRAGMA user_version=1`）：

| 分组 | 核心表 | 职责 |
| --- | --- | --- |
| **来源与节点** | `sources`、`nodes`、`node_aliases`、`files` | 来源元数据、多类型节点（`source` / `section` / `item` / `concept` / `note`）、标识符唯一索引与增量 mtime/size |
| **边与证据** | `edges`、`links`、`claims`、`claim_versions`、`decisions`、`stub_history` | 原始声明、版本、人工确认与去重后的有向关系（`wikilink` / `contains` / `depends_on` / `cites` / `equivalent` / `generalizes`） |
| **读图缓存** | `page_cache` | 按 `(book_uid, pdf_page)` 记录 `draft` / `mineru` / `verified` / `stale` 状态与 `hit_count` |
| **全文与向量** | `search_fts`（FTS5）、`docs`、`doc_chunks` | 标题/正文/标签全文检索及可选 E5 分块向量 |
| **外部快照与运维** | `works`、`snapshots`、`errors`、`pending`、`inventory`、`settings` | OpenAlex 原始元数据、快照记录、异常警告与原子落盘队列 |
| **Web 派生索引** | `web_rank` | 事务提交前刷新的全局排序、度、盲区/缺口标志与检索字段 |

---

## 测试、校验与运维

```powershell
# 1. 只读一致性审计
python -X utf8 -B scripts/kb.py verify

# 2. 运行隔离单元测试
python -B -m unittest discover -s tests -v

# 3. 对已启动的本机服务执行 Playwright 回归（截图输出至 tests/screenshots/）
node tests/browser.cjs

# 4. 可选：显式联网验证公开论文三个 OpenAlex 方向
$env:ATLAS_TEST_OPENALEX="1"
python -B -m unittest discover -s tests -v
```

---

## 隐私、备份与恢复

- **切勿公开提交以下内容**：`kb.sqlite`、`inventory.json`、`.book_cache/`、`.private/`（含 `reading-list.json` 与 `title_index/`）、`.models/`、`tests/screenshots/`，以及包含本机绝对路径或私有排除规则的 `sources.json`。
- **建议备份**：`sources.json`、`inventory.json`、`.book_cache/`、`kb.sqlite` 与 `.private/reading-list.json`。
- **可重建衍生物**：`.private/title_index/`（运行 `kb embed-titles --rebuild`）、`graph.html`（运行 `kb export`）。
- **损坏恢复**：先保留原 `kb.sqlite`，在独立副本中重建；无数据库时重新全量 `inventory` 可自动从 `.book_cache/ledger.json` 与 `.book_cache/snapshots/` 恢复手工关系、人工确认、引文快照与仍匹配原书 SHA-256 的页面缓存和目录。

---

## 延伸文档

- [SKILL.md](SKILL.md)：面向 AI Agent 的调用流程与跨书检索实战经验
- [references/maintenance.md](references/maintenance.md)：来源配置规则、算法参数、Web 服务与恢复细节
- [references/pages.md](references/pages.md)：目录构建（`BuildTOC`）、按需读图（`read` / `render`）与提交（`commit`）JSON 规范
- [references/citations.md](references/citations.md)：引文匹配、OpenAlex 同步、快照格式与在线发现协议

---

## 常见问题

1. **为什么 `inventory` 提示 `title_index_stale: true`？**
   常规 `inventory` 默认不重算离线 E5 标题向量；执行 `kb inventory --embed-titles` 或单独运行 `kb embed-titles` 即可同步。
2. **为什么沙盒环境下 `zotero` 显示 `source_offline` 或读取 iCloud PDF 报 `PermissionError`？**
   默认沙盒无法访问 `~/Zotero/zotero.sqlite` 或 `~/iCloudDrive/...`。这是权限边界问题而非文件丢失，可在受信任终端或提权单条命令中执行 `kb inventory --source zotero` / `kb read ...`。
3. **为什么 `kb read` 之后页面还是 `cold`？**
   `read` / `render` 只将 PNG 渲染到 `.book_cache/`，不会修改 `page_cache`。完成看图整理后必须调用 `kb commit` 才会写入 `warm` 层。
4. **如何更换本机服务端口？**
   默认端口固定为 `17861`（定义于 `scripts/viewer.py`）。若遇端口冲突，先排查占用进程；代码升级后执行 `kb stop` 再 `kb open`。
5. **OpenAlex 同步是否会上传我的笔记正文或私人批注？**
   不会。联网查询仅发送公开的 DOI、OpenAlex W 标识或用户确认的论文题名，可选环境变量 `OPENALEX_API_KEY` 也不会写入任何清单或快照。
