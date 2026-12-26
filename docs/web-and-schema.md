# Web 交互式知识星图与数据库 Schema

---

## 1. Web 交互界面

启动服务后访问 `http://127.0.0.1:17861/`。

![Vault Atlas 知识星图界面演示](demo.jpg)

> 上图为本机运行截图（左上角个人信息已脱敏）。

- **顶部导航**：在 **关系图谱**、**资料索引** 与 **盲区分析** 之间切换；右侧提供全局搜索（`Ctrl + K`，支持笔记、章节与 DOI）、**待入库** 清单入口与本地服务状态指示。
- **左侧筛选栏**：
  - **来源图层**：按来源独立开关（主知识库、外部共享库、Zotero 论文、iCloud 书籍/论文、Lectures 讲义、库内 PDF、引文与概念）。
  - **关系类型**：按 `双链`、`包含`、`引用`、`依赖`、`等价`、`推广` 过滤有向边。
  - **阅读状态**：按 `冷层`、`温层`、`热层`、`已核验` 区分知识沉淀程度。
- **画布视图模式**：支持 **主干 / 全景 / 邻域 / 引文** 四种视图模式、`1 跳 / 2 跳` 展开半径及返回栈；左下角提供缩放、适应窗口与标签开关（`T`）。

## 2. 安全边界

- 仅绑定回环地址 `127.0.0.1:17861`，严格校验 `Host` 与 `Origin`。
- 全部 `POST /api/*` 与 `/stop` 要求自定义请求头 `X-Vault-Atlas: 1`。
- 严格 `Content-Security-Policy`（`default-src 'none'`、`script-src 'self'`、`frame-ancestors 'none'`）。
- SQLite 以 `PRAGMA query_only=ON` 只读事务按请求读取；浏览器无法写入图谱。

## 3. HTTP 路由表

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

## 4. 数据库 Schema 概览

`kb.sqlite` 定义于 [scripts/schema.sql](../scripts/schema.sql)（当前 `PRAGMA user_version=1`）：

| 分组 | 核心表 | 职责 |
| --- | --- | --- |
| **来源与节点** | `sources`、`nodes`、`node_aliases`、`files` | 来源元数据、多类型节点（`source` / `section` / `item` / `concept` / `note`）、标识符唯一索引与增量 mtime/size |
| **边与证据** | `edges`、`links`、`claims`、`claim_versions`、`decisions`、`stub_history` | 原始声明、版本、人工确认与去重后的有向关系（`wikilink` / `contains` / `depends_on` / `cites` / `equivalent` / `generalizes`） |
| **读图缓存** | `page_cache` | 按 `(book_uid, pdf_page)` 记录 `draft` / `mineru` / `verified` / `stale` 状态与 `hit_count` |
| **全文与向量** | `search_fts`（FTS5）、`docs`、`doc_chunks` | 标题/正文/标签全文检索及可选 E5 分块向量 |
| **外部快照与运维** | `works`、`snapshots`、`errors`、`pending`、`inventory`、`settings` | OpenAlex 原始元数据、快照记录、异常警告与原子落盘队列 |
| **Web 派生索引** | `web_rank` | 事务提交前刷新的全局排序、度、盲区/缺口标志与检索字段 |
