# Vault Atlas · 知识星图

> 本地优先的联邦个人知识库索引、按需读图、引文网络与交互式星图系统（含 AI Skill）。

![Vault Atlas 知识星图界面演示](docs/demo.jpg)

> 上图为本机运行截图（左上角个人信息已脱敏）。

---

## 核心特性

- **多源联邦索引（严格只读）**：统一编目 Obsidian Vault、外部共享库、iCloud 书籍/讲义/论文、库内 PDF 与 Zotero 文献库，绝不改写任何原书、笔记或 Zotero 数据库。
- **冷 / 温 / 热分级读图**：冷层仅抽取目录与校准页偏，不做整书 OCR；按需渲染 PDF 页为 PNG，读图后经 `commit` 沉淀 LaTeX Markdown、条目、关系与引文。
- **双轨混合检索**：`search` 结合 SQLite FTS5 + 中文二元组 + 数学符号映射 + 可选离线 E5；`search-titles` 独立索引冷层书名与目录章节，支持跨语种快速定位。
- **证据驱动引文图谱**：分离 `claims` 与 `edges`，支持强/弱匹配归并、学习盲区与引文缺口分析，以及按点击查询 OpenAlex 双向引文。
- **本机安全星图 UI**：仅绑定 `127.0.0.1:17861`，严格 CSP、同源校验、白名单与 HTTP Range 按需读 PDF。

---

## 架构概览

```mermaid
flowchart LR
    SRC["只读数据源<br/>Vault / PDF / iCloud / Zotero"] --> ING["接入与同步层<br/>inventory / vault / books / zotero"]
    ING --> STO[("本地存储与缓存<br/>kb.sqlite · .book_cache<br/>.private/title_index")]
    STO --> QRY["检索与图计算<br/>search / title_search / graph"]
    QRY --> CLI["kb.py CLI<br/>(JSON · AI Skill)"]
    QRY --> WEB["server.py + assets/<br/>(127.0.0.1:17861)"]
    WEB <-->|"仅点击/授权"| OA["OpenAlex API"]
```

完整的分层架构、冷/温/热状态机、检索管线与设计不变量见 [docs/architecture.md](docs/architecture.md)。

---

## 快速开始

需要 **Python 3.11+** 与 SQLite FTS5。

```powershell
# 1. 安装核心依赖（PyMuPDF, PyYAML）
python -m pip install -r requirements.txt

# 2. 复制脱敏模板并按本机目录修改（sources.json 已被 .gitignore 忽略）
Copy-Item sources.example.json sources.json

# 3. 首次离线增量清点并打开本机星图（http://127.0.0.1:17861/）
python -X utf8 -B scripts/kb.py inventory --open
```

Windows 用户也可直接双击 `清点并打开.cmd` 或 `打开知识图谱.cmd`。停止服务执行 `python -X utf8 -B scripts/kb.py stop`。

---

## 文档导航

| 文档 | 内容 |
| --- | --- |
| [docs/architecture.md](docs/architecture.md) | 分层架构图、分级读图流转、检索管线、目录结构与设计不变量 |
| [docs/cli.md](docs/cli.md) | `kb.py` 全部 CLI 子命令、参数与别名速查 |
| [docs/web-and-schema.md](docs/web-and-schema.md) | Web 界面说明、安全边界、HTTP 路由表与数据库 Schema |
| [docs/operations.md](docs/operations.md) | 配置说明、测试与校验、隐私边界、备份恢复与 FAQ |
| [SKILL.md](SKILL.md) | AI Agent 调用规范与跨书检索实战经验 |
| [references/maintenance.md](references/maintenance.md) | 运维手册与算法参数细节 |
| [references/pages.md](references/pages.md) | 目录构建（BuildTOC）与按需读图/提交协议 |
| [references/citations.md](references/citations.md) | 引文匹配、OpenAlex 同步与在线发现协议 |

---

## 隐私与安全

所有本地配置、数据库、缓存与模型权重（`sources.json`、`inventory.json`、`kb.sqlite`、`.book_cache/`、`.private/`、`.models/`、`tests/screenshots/`、`.env*`）均已配置在 [.gitignore](.gitignore) 中。OpenAlex 查询仅发送公开标识或用户确认的题名，不会上传任何笔记正文或私有批注。
