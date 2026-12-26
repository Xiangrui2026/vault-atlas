# 配置、测试、运维与常见问题

---

## 1. 环境要求与依赖

- **Python 3.11+**（内置支持 SQLite FTS5）
- 核心依赖（见 [requirements.txt](../requirements.txt)）：`PyMuPDF>=1.24,<2`、`PyYAML>=6,<7`
- 可选依赖（离线 E5 语义向量检索）：`onnxruntime`、`tokenizers`、`numpy`，以及本地模型置于 `.models/multilingual-e5-small/`
- 可选测试依赖（端到端浏览器回归）：Node.js + Playwright + Chrome

## 2. 配置 `sources.json`

从脱敏模板 [sources.example.json](../sources.example.json) 复制为 `sources.json` 后按本机目录修改（已加入 `.gitignore`，不会被提交）：

```powershell
Copy-Item sources.example.json sources.json
```

关键注意事项：

- `sources[].id` 是永久命名空间；更换根路径请新增 ID，停用来源设置 `"enabled": false` 即可保留历史索引。
- 主库（`trust: "primary"`）必须显式在 `exclude` 中排除 `Skills`。
- `exclude_pdf_pattern` 用于跳过独立习题集、试卷等非参考书资料。
- 如需配置 `OPENALEX_API_KEY`，仅通过进程环境变量注入，不会写入任何清单或快照。

## 3. 测试与校验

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

## 4. 隐私、备份与恢复

- **已被 `.gitignore` 忽略、切勿公开提交**：`sources.json`、`sources.local.json`、`*.local.json`、`kb.sqlite`、`inventory.json`、`graph.html`、`.book_cache/`、`.private/`、`.models/`、`tests/screenshots/`、`.env*`。
- **建议备份**：`sources.json`、`inventory.json`、`.book_cache/`、`kb.sqlite` 与 `.private/reading-list.json`。
- **可重建衍生物**：`.private/title_index/`（`kb embed-titles --rebuild`）、`graph.html`（`kb export`）。
- **损坏恢复**：先保留原 `kb.sqlite`，在独立副本中重建；无数据库时全量 `inventory` 可自动从 `.book_cache/ledger.json` 与 `.book_cache/snapshots/` 恢复手工关系、人工确认、引文快照与仍匹配原书 SHA-256 的页面缓存和目录。

更深入的故障排查与算法参数见 [references/maintenance.md](../references/maintenance.md)。

## 5. 常见问题（FAQ）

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
