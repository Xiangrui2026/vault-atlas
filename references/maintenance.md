# 运维与不变量

从当前技能目录运行命令。核心依赖已列在 requirements.txt，需要时运行 `python -m pip install -r requirements.txt`。Python 3.11 以上，Windows 使用 `python -X utf8 -B scripts/kb.py`。所有脚本依据自身位置查找配置，命令行查询无需启动服务。

## 来源

sources.json 中 ID 是永久命名空间，根路径相对于技能目录，也支持绝对路径和用户主目录。目录大小写遵守所在操作系统。添加外部只读库时在 sources 数组中加入类似下面的条目。更换根路径使用新 ID。关闭源设 enabled 为 false，不抹除历史索引。不要让扫描根包含技能或缓存，主库须显式排除 Skills。

```json
{"id":"alice","name":"共享笔记","type":"vault","trust":"external","writable":0,"weight":0.9,"root":"D:/Reference/Alice","enabled":true}
```

- 主库的可写声明只描述权限。此实现永远不会将生成结果写入笔记、Zotero 或原书。隐藏目录、符号链接、题库和账号文件不扫描，独立习题资料使用 exclude 和 exclude_pdf_pattern 过滤。主库相同路径下的 PDF 用显式附件链接与笔记连接。
- Zotero 使用当前个人库的 SQLite 数据库及 WAL 的临时私有副本，完成一致性检查后只读查询。按条目键和附件键分离书目与全文。未知外链附件、离线文件和独立题库不自动导入全文。数据库在同步中出现不一致会重试，仍失败时保留旧索引。可用 Zotero 连接器交叉核对书目。
- iCloud 只扫描挂载的 Books、Lectures。按需下载占位符先索引名称，下次读到本地实体时追补内容。缺目录用 `toc --preview` 按需处理。目录为冷层，不整书 OCR。
- 相同 SHA-256 的多个 PDF 保留各自的来源、路径与打开入口，以摘要为证据连接 equivalent。只同名或相似的文件不会自动生成等价边。图谱“全景”按来源汇总当前筛选内的全部节点，支持缩放和点击进入分组。
- 默认 `inventory` 增量扫描全部并刷新图谱。用 `sync --source lectures` 限定源、仅更新索引。文件时间与大小相同跳过哈希，必要时 `inventory --rehash` 强制核对。只有在扫描完整时才移除已消失的文件，整源不可达或异常变空按离线处理。同源唯一相同摘要的改名显示为 moved。读错误、离线与缺书签分别报告。

## 算法与维护

- core.py、schema.sql 负责写屏障、外键、FTS5 与事务。inventory.py、vault.py、zotero.py 负责清单、同源链接和只读快照。books.py 负责分级目录和缓存，references.py、openalex.py 负责引文。search.py 实现中文二元组、BM25 与 RRF，graph.py 和 assets 实现图谱。
- `search "查询" --scopes main lectures zotero -k 6` 可限定源。默认每个信任域召回 3K，按源权重和状态权重融合再截断。kappa 默认 60，verified、hot、warm、cold 权重依次为 1.15、1.05、0.95、0.90。主库笔记的 verified 表示个人来源优先。冷目录和未经复核的草稿不能作为精确公式的唯一依据。
- 可选离线 E5 需本机 onnxruntime、tokenizers、numpy 和兼容的本地文件。在 sources.json 将 e5 设为含 model 与 tokenizer 路径的对象，运行 `embed`。只处理笔记和已读条目，更新内容或模型后重跑。未配置时仅使用词法路，不下载模型。可用 `--mode bm25` 强制词法。
- 独立标题/目录语义索引存放在 `.private/title_index/`（与 `kb.sqlite` 分离），用于冷层到温层的分级检索：冷层原书与目录章节仅以标题和目录向量化（不做整书 OCR），通过 `embed-titles [--books-only] [--include-refs] [--batch-size 64] [--rebuild]` 构建或增量更新（也可由 `inventory --embed-titles` 联动刷新；常规 `inventory` 会返回 `title_index_stale`）。命令行 `search-titles "查询" [--kind all|note|source|section] [--sources ...] [-k/--limit 10] [--flat] [--mode hybrid|vector|bm25] [--min-sim 0.72]` 支持跨语种定位书名、章节与笔记，再按需 `read` + `commit` 将具体页升至温/热层。网页 `/api/search` 保持字面匹配优先，并在索引可用时 fail-open 追加语义命中。
- `ego --focus "UID" --radius 1 --limit 250 --no-stubs` 输出邻域。支持 --sources、--rels、--no-cold。按允许边双向分层 BFS，返回原方向。优先分为 log(1+h) 加权叠加入度、主库、热层或核验标记，beta 依次为 0.65、1、0.65。默认锚点是主库笔记和高频缓存。网页的主干仅查询真实关系样本，邻域最多显示 500 个节点。命令行上限为 2000。全景按来源和每 100 个节点一组加载，点击分区查看该组条目。
- 缺口根据全图计算。书页达到 theta 且没有主库笔记直接相连是学习盲区，虚引用入度至少 2 是引文缺口。展示时额外区分本地引用数和快照引用数。用 `status` 检查失效证据、待核验和来源覆盖情况。

## 网页服务

- `kb.py open` 打开 [本机图谱](http://127.0.0.1:17861/)，`serve` 仅启动或复用，`stop` 停止。双击打开知识图谱.cmd 即可，无需常驻开机任务。代码升级后先 stop 再 open。若端口被其他程序占用，先排查占用，不要终止未知进程。
- viewer.py 管理启动和兼容入口。server.py 仅绑定回环地址，用只读 SQLite 连接按请求读取当前提交的数据，静态资源来自 assets 白名单，同源 API 禁止跨站读取。PDF 通过索引 UID 定位，用 HTTP Range 按需读取。浏览器只能访问已注册来源中有索引的 PDF。不要向公网转发端口。
- web_index.py 在图数据变更时、事务提交前刷新 web_rank 表，包含全局排序、盲区统计和检索字段。不要直接用外部写连接绕过 Store。清点不再打包网页。export 只设置启动视图并维护小型兼容入口。单独更新后刷新浏览器即可。
- discovery.py 按点击查询在线文献，响应在进程内缓存 15 分钟。只保存显式选择的书目到 .private/reading-list.json。备份该清单，用户未勾选时文件可以不存在。

## 恢复和验证

清点或导出后运行 `python -X utf8 -B scripts/kb.py verify`，只读核验外键、全文索引、页码范围、命中页版本、清单、OpenAlex 快照摘要，以及查询索引的节点与关系计数是否与原表一致。若仅提示 snapshot_outdated，先导出再复核。失效证据和未解析双链单列计数，不推测原意。

优先备份 sources.json、inventory.json、.book_cache 及 kb.sqlite。`.private/title_index/` 属于可重建衍生物，必要时运行 `embed-titles --rebuild` 即可恢复。清单和数据库含私人书目与本地路径，阅读清单含私人选择，不对外发布。SQLite 先提交待写文件队列，再原子替换清单与缓存，进程中断后重新清点会补写。索引损坏时先保留原件，在独立副本中重建。无库文件时全量清点可恢复仍能匹配原书摘要的页、手工目录、引文快照和人工关系。已离线的源在恢复前不能从清单独自还原全文。

运行 `python -B -m unittest discover -s tests -v` 验证隔离测试。使用已安装的 Playwright 和 Chrome 执行 `node tests/browser.cjs` 可对已启动的服务回归，截图仅存 tests/screenshots。显式设置 ATLAS_TEST_OPENALEX=1 才联网测试公开论文的三个方向。
