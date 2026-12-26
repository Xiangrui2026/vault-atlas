# 架构设计与核心不变量

本文档说明 Vault Atlas 的整体分层、冷/温/热分级读图生命周期、混合检索管线、目录职责与设计不变量。

---

## 1. 整体分层架构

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

## 2. 冷 / 温 / 热 / 已核验 分级读图流转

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

## 3. 联邦检索与混合召回管线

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

## 4. 目录结构与模块职责

```text
vault-atlas/
├── SKILL.md                     # AI Agent 技能指令与实战检索经验
├── README.md                    # 项目简介与导航
├── sources.example.json         # 脱敏数据源配置模板（复制为 sources.json 使用）
├── sources.json                 # 本地数据源配置（已加入 .gitignore）
├── requirements.txt             # 核心 Python 依赖（PyMuPDF, PyYAML）
├── 打开知识图谱.cmd               # Windows 双击启动并打开本机星图
├── 清点并打开.cmd                 # Windows 双击执行增量清点并打开星图
├── docs/                        # 专题文档与演示截图
│   ├── demo.jpg                 # README 演示截图（已脱敏）
│   ├── architecture.md          # 本文档
│   ├── cli.md                   # CLI 命令速查
│   ├── web-and-schema.md        # Web 接口与数据库 Schema
│   └── operations.md            # 配置、测试、备份恢复与 FAQ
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

## 5. 核心概念与设计不变量

| 概念 | 说明 |
| --- | --- |
| **写屏障** | Schema 层通过 `CHECK(writable=0 OR (trust='primary' AND type='vault'))` 约束；当前实现永远不会写入笔记、原书或 Zotero，所有衍生物均保存在本技能目录。 |
| **信任域权重** | 默认检索融合权重：`verified = 1.15`、`hot = 1.05`、`warm = 0.95`、`cold = 0.90`，再乘以来源的 `weight`。主库笔记的 `verified` 表示个人来源优先。 |
| **证据与图边分离** | 所有来源关系先写入 `claims` 表（保留上下文、证据页、状态与版本），再由 `reconcile` 归并生成去重后的 `edges` 表。删除源后仍可从 `claims` 追查失效记录。 |
| **强/弱匹配归并** | 规范化 DOI / arXiv / ISBN 后先精确匹配；无冲突强标识时，按标题 Jaccard（0.65）、第一作者姓（0.20）、年份差 ≤ 1（0.15）打分，`≥ 0.90` 唯一命中自动合并，`≥ 0.65` 保留 `possible_match` 待人工 `confirm`。 |
| **学习盲区与引文缺口** | 书页命中次数 `≥ theta`（默认 2）且未与主库笔记直接相连记为**学习盲区**；虚引用（`stub`）入度 `≥ 2` 记为**引文缺口**。 |
| **等价文件（equivalent）** | 仅当多个 PDF 的 SHA-256 完全一致时才建立 `equivalent` 边，保留各自路径与打开入口；同名或相似文件不会自动等价。 |
| **原子落盘与台账** | SQLite 先提交 `pending` 队列，再原子替换清单与缓存；手工关系、人工确认与快照记录会归档到 `.book_cache/ledger.json`，便于重建恢复。 |
