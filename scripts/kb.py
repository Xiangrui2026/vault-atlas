"""Vault Atlas CLI. Run from any directory. stdout is always JSON."""

import argparse
import json
import sys
import webbrowser
from pathlib import Path

import books
import library_edges
import openalex
from core import Store, digest, dump
from graph import Graph
from inventory import sync
from search import coverage, embed, search

from references import claim, reconcile


def options():
    parser = argparse.ArgumentParser(description="知识星图 · Vault Atlas")
    sub = parser.add_subparsers(dest="cmd", required=True)
    for name in ["inventory", "sync"]:
        p = sub.add_parser(name, aliases=["清点"] if name == "inventory" else ["sync_source"])
        p.add_argument("--source")
        p.add_argument("--rehash", action="store_true")
        p.add_argument("--open", action="store_true")
        p.add_argument("--no-align", action="store_true", help="跳过新增 Zotero 论文的自动 OpenAlex 引文对齐")
        if name == "inventory":
            p.add_argument("--embed-titles", action="store_true")
    p = sub.add_parser("search", aliases=["kb_search"])
    p.add_argument("query")
    p.add_argument("--scopes", nargs="+")
    p.add_argument("-k", type=int, default=6)
    p.add_argument("--mode", choices=["bm25", "hybrid"], default="hybrid")
    p = sub.add_parser("search-titles")
    p.add_argument("query")
    p.add_argument("--kind", choices=["all", "note", "source", "section"], default="all")
    p.add_argument("--sources", nargs="+")
    p.add_argument("-k", "--limit", type=int, default=10)
    p.add_argument("--flat", action="store_true")
    p.add_argument("--mode", choices=["hybrid", "vector", "bm25"], default="hybrid")
    p.add_argument("--min-sim", type=float, default=0.72)
    sub.add_parser("embed")
    p = sub.add_parser("embed-titles")
    p.add_argument("--books-only", action="store_true")
    p.add_argument("--include-refs", action="store_true")
    p.add_argument("--batch-size", type=int, default=64)
    p.add_argument("--rebuild", action="store_true")
    sub.add_parser("status")
    sub.add_parser("verify")
    p = sub.add_parser("maintain")
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--no-promote", action="store_true")
    p.add_argument("--no-align", action="store_true")
    p.add_argument("--no-domains", action="store_true")
    p.add_argument("--limit", type=int, default=0)
    p.add_argument("--recent-orphans", type=int, default=20)
    p.add_argument("--embed-titles", action="store_true")
    sub.add_parser("open")
    sub.add_parser("serve")
    sub.add_parser("stop")
    sub.add_parser("queue")
    p = sub.add_parser("toc-pack")
    p.add_argument("json")
    p.add_argument("--apply", action="store_true")
    p = sub.add_parser("mineru", aliases=["mineru_page"])
    p.add_argument("book")
    p.add_argument("page", type=int)
    p.add_argument("--end", type=int)
    p.add_argument("--model", choices=["vlm", "pipeline"], dest="model_version")
    p.add_argument("--lang", dest="language")
    p.add_argument("--pin", action="store_true")
    p.add_argument("--import-zip", help="导入从 mineru.net 下载的结果 ZIP（跳过上传）")
    p.add_argument("--dry-run", action="store_true")
    sub.add_parser("mineru-status")
    sub.add_parser("paper-cards")
    sub.add_parser("taxonomy-proposals")
    p = sub.add_parser("taxonomy-approve")
    p.add_argument("proposal_id")
    p.add_argument("--group")
    p.add_argument("--sub")
    p.add_argument("--keywords", nargs="+")
    p.add_argument("--apply", action="store_true")
    p = sub.add_parser("taxonomy-dismiss")
    p.add_argument("proposal_id")
    p = sub.add_parser("lint")
    p.add_argument("path", nargs="?", help="可选：单篇笔记或目录路径，省略则巡检主库核心笔记")
    p.add_argument("--limit", type=int, default=100)
    p = sub.add_parser("rename-link")
    p.add_argument("old_target")
    p.add_argument("new_target")
    p.add_argument("--apply", action="store_true", help="写入磁盘并同步 main 图谱（默认只读预演）")
    p = sub.add_parser("locate")
    p.add_argument("query", help="要定位的关键概念、定理、方程或方法")
    p.add_argument("--book", help="限定单本 book_uid")
    p.add_argument("--shelf", help="限定书架子目录或书名关键词（如 Math/微积分与数学分析）")
    p.add_argument("--source", choices=["icloud", "lectures", "zotero"])
    p.add_argument("-k", "--limit", type=int, default=8)
    p.add_argument("--max-books", type=int, default=12)
    for cmd in ("show", "citations"):
        p = sub.add_parser(cmd)
        p.add_argument("uid")
    for name, alias in [
        ("render", "render_pages"),
        ("read", "expand"),
        ("commit", "commit_page"),
        ("toc", "build_toc"),
    ]:
        p = sub.add_parser(name, aliases=[alias])
        p.add_argument("book")
        if name != "toc":
            p.add_argument("page", type=int)
        if name == "render":
            p.add_argument("--end", type=int)
            p.add_argument("--dpi", type=int, default=150)
        if name == "read":
            p.add_argument("--precise", action="store_true")
            p.add_argument("--pin", action="store_true")
        if name == "commit":
            p.add_argument("json")
        if name == "toc":
            p.add_argument("--json")
            p.add_argument("--preview", type=int)
            p.add_argument("--source", help="用已注册来源和 PDF 路径定位，必要时先同步该源")
    for cmd in ("cite", "link", "confirm"):
        p = sub.add_parser(cmd, aliases=["add_citation"] if cmd == "cite" else [])
        p.add_argument("uid")
        if cmd == "cite":
            p.add_argument("json")
        else:
            p.add_argument("target")
        if cmd == "link":
            p.add_argument(
                "--rel", choices=["depends_on", "generalizes", "equivalent", "cites"], required=True
            )
        if cmd != "confirm":
            p.add_argument("--context", required=True)
            p.add_argument("--page", type=int)
            p.add_argument("--verified", action="store_true")
    for cmd in ("openalex", "oa-search"):
        p = sub.add_parser(cmd)
        p.add_argument("identifier")
        p.add_argument("--limit", type=int, default=20 if cmd == "openalex" else 6)
    sub.add_parser("import-oa").add_argument("json")
    p = sub.add_parser("oa-sync")
    p.add_argument("--apply", action="store_true", help="提交选定范围的 Zotero DOI 到 OpenAlex")
    p.add_argument("--limit", type=int, default=500)
    p.add_argument("--refresh", action="store_true")
    p = sub.add_parser("oa-bibliography")
    p.add_argument("--fetch", action="store_true", help="按公开 OpenAlex ID 补齐一跳参考文献元数据")
    p.add_argument("--apply", action="store_true", help="将已有参考文献快照中的关系加入图谱")
    p.add_argument("--limit", type=int, default=25000)
    p = sub.add_parser("zotero-domains")
    p.add_argument("--apply", action="store_true", help="执行 Zotero Domain 分类迁移（默认只读计划模式）")
    p.add_argument("--reorganize-all", action="store_true", help="重整全部条目（默认仅处理增量未分类条目）")
    p.add_argument("--overrides", help="可选 JSON 人工覆写文件路径")
    p.add_argument("--sync-atlas", action="store_true", help="与 --apply 联用，迁移后自动同步 Zotero 到 Vault Atlas 图谱")
    for name in ["ego", "export"]:
        p = sub.add_parser(name, aliases=["export_graph"] if name == "export" else [])
        p.add_argument("--focus", nargs="+", default=[])
        p.add_argument("--radius", type=int, choices=[1, 2])
        p.add_argument("--limit", type=int)
        p.add_argument("--sources", nargs="+")
        p.add_argument("--rels", nargs="+")
        p.add_argument("--no-cold", action="store_true")
        p.add_argument("--no-stubs", action="store_true")
    return parser


def load(path):
    return json.load(sys.stdin) if path == "-" else json.loads(Path(path).read_text("utf-8-sig"))


def manual(k, a):
    n = k.node(a.uid)
    if a.cmd == "confirm":
        if n["avail"] != "stub" or not k.one(
            """SELECT 1 FROM node_aliases
            WHERE uid=? AND alias_type='possible_match' AND alias_norm=?""",
            a.uid,
            a.target,
        ):
            raise ValueError("目标必须是当前候选")
        k.db.execute("INSERT OR REPLACE INTO decisions VALUES(?,?)", (a.uid, dump(a.target)))
        reconcile(k)
        return dict(confirmed=a.target)
    if a.cmd == "link":
        k.node(a.target)
    if a.page and n["pdf_end"] and not n["pdf_start"] <= a.page <= n["pdf_end"]:
        raise ValueError("证据页超出来源页码范围")
    cid = claim(
        k,
        "manual",
        a.uid,
        load(a.json) if a.cmd == "cite" else None,
        dst=getattr(a, "target", None),
        rel=getattr(a, "rel", "cites"),
        page=a.page,
        context=a.context,
        status="verified" if a.verified else "draft",
    )
    result = reconcile(k, cid)
    if not result:
        raise ValueError("自引用或无效目标")
    return result


def archive(k):
    k.stage(
        ".book_cache/ledger.json",
        dict(
            claims=[
                dict(r)
                for r in k.db.execute("SELECT * FROM claims WHERE owner='manual' ORDER BY id")
            ],
            decisions=[list(r) for r in k.db.execute("SELECT * FROM decisions ORDER BY id")],
            versions=[list(r) for r in k.db.execute("SELECT * FROM claim_versions ORDER BY id")],
            stubs=[list(r) for r in k.db.execute("SELECT * FROM stub_history ORDER BY uid")],
        ),
    )


def restore(k):
    cache = k.output(".book_cache/ledger.json")
    if cache.exists():
        saved = load(cache)
        for c in saved["claims"]:
            k.db.execute(
                "INSERT OR IGNORE INTO claims VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                [
                    c[key]
                    for key in (
                        "id",
                        "owner",
                        "src",
                        "dst",
                        "ref",
                        "rel",
                        "page",
                        "context",
                        "status",
                        "weight",
                        "warning",
                    )
                ],
            )
        k.db.executemany("INSERT OR IGNORE INTO decisions VALUES(?,?)", saved["decisions"])
        k.db.executemany(
            "INSERT OR IGNORE INTO claim_versions VALUES(?,?,?)", saved.get("versions", [])
        )
        k.db.executemany("INSERT OR IGNORE INTO stub_history VALUES(?,?)", saved.get("stubs", []))
    for f in sorted(
        k.output(".book_cache/snapshots").glob("*.json"), key=lambda p: p.stat().st_mtime_ns
    ):
        if not k.one("SELECT id FROM snapshots WHERE id=?", f.stem):
            snap = load(f)
            if digest(snap) != f.stem:
                raise ValueError("快照摘要不匹配")
            openalex.ingest(k, snap, False)
            k.db.execute("DELETE FROM settings WHERE key='signature'")


def run(k, a):
    cmd = a.cmd
    if cmd == "toc-pack":
        from toc_pack import load_entries

        return load_entries(k, load(a.json), a.apply)
    if cmd == "verify":
        from health import audit

        return audit(k)
    if cmd == "maintain":
        import maintain

        return maintain.run_maintain(
            k,
            dry_run=a.dry_run,
            no_promote=a.no_promote,
            no_align=a.no_align,
            no_domains=a.no_domains,
            limit=a.limit,
            recent_orphans=a.recent_orphans,
            embed_titles=a.embed_titles,
            restore_fn=restore,
            archive_fn=archive,
        )
    if cmd in ("inventory", "sync"):
        restore(k)
        r = sync(k, a.source, a.rehash)
        if not a.no_align and a.source in (None, "zotero"):
            r["oa_sync"] = library_edges.update(k, apply=True, limit=500)
        if k.cfg.get("e5"):
            r["embed"] = embed(k)
        archive(k)
        r["coverage_warnings"] = coverage(k, list(k.sources))
        if cmd == "inventory" or a.open:
            r["graph"] = Graph(k).export(radius=k.cfg["radius"], limit=k.cfg["limit"])
        if cmd == "inventory":
            if a.embed_titles:
                import title_search

                r["title_embed"] = title_search.embed_titles(k)
            else:
                try:
                    import title_search

                    r["title_index_stale"] = title_search.index_stale(k)
                except Exception:
                    r["title_index_stale"] = False
        return r
    if cmd == "status":
        return dict(
            nodes=[
                list(r)
                for r in k.db.execute("SELECT source_id,node_type,count(*) FROM nodes GROUP BY 1,2")
            ],
            edges=dict(k.db.execute("SELECT rel,count(*) FROM edges GROUP BY rel")),
            page_cache=dict(
                k.db.execute("SELECT cache_status,count(*) FROM page_cache GROUP BY cache_status")
            ),
            warnings=coverage(k, list(k.sources)),
            snapshots=[json.loads(r[0]) for r in k.db.execute("SELECT data FROM snapshots")],
            pending_review=[
                list(r)
                for r in k.db.execute(
                    """SELECT book_uid,pdf_page FROM page_cache WHERE
              cache_status='draft' AND (hit_count>=? OR pinned)""",
                    (k.cfg["theta"],),
                )
            ],
            stale=k.one("SELECT count(*) FROM page_cache WHERE cache_status='stale'")[0],
            orphan_claims=k.one("SELECT count(*) FROM claims WHERE warning IS NOT NULL")[0],
        )
    if cmd == "paper-cards":
        import paper_cards

        return paper_cards.sync_paper_cards(k)
    if cmd == "taxonomy-proposals":
        import zotero_domains

        return zotero_domains.load_taxonomy_proposals(k.home)
    if cmd == "taxonomy-approve":
        import zotero_domains

        return zotero_domains.approve_taxonomy_proposal(
            k,
            a.proposal_id,
            group_name=a.group,
            sub_name=a.sub,
            keywords=a.keywords,
            apply=a.apply,
        )
    if cmd == "taxonomy-dismiss":
        import zotero_domains

        return zotero_domains.dismiss_taxonomy_proposal(k.home, a.proposal_id)
    if cmd == "lint":
        import note_tools

        return note_tools.lint_notes(k, a.path, a.limit)
    if cmd == "rename-link":
        import note_tools

        res = note_tools.rename_wikilink(k, a.old_target, a.new_target, apply=a.apply)
        if a.apply and res["affected_files"] > 0:
            res["main_sync"] = sync(k, "main", False)
            archive(k)
        return res
    if cmd == "locate":
        import locate as pdf_locate

        return pdf_locate.locate(
            k,
            a.query,
            book_uid=a.book,
            shelf=a.shelf,
            source=a.source,
            limit=a.limit,
            max_books=a.max_books,
        )
    if cmd == "mineru-status":
        import mineru

        cfg = mineru.load_config(k)
        return {
            "mode": "cloud_only",
            "base_url": cfg["base_url"],
            "model_version": cfg["model_version"],
            "language": cfg["language"],
            "token_configured": cfg["token_configured"],
            "config_path": cfg["config_path"],
            "page_cache": dict(
                k.db.execute("SELECT cache_status,count(*) FROM page_cache GROUP BY cache_status")
            ),
        }
    if cmd == "mineru":
        import mineru

        result = mineru.run_mineru(
            k,
            a.book,
            a.page,
            end_page=a.end,
            model_version=a.model_version,
            language=a.language,
            pin=a.pin,
            import_zip=a.import_zip,
            dry_run=a.dry_run,
        )
        if not a.dry_run:
            reconcile(k)
        return result
    if cmd == "search":
        return search(k, a.query, a.scopes, a.k, a.mode)
    if cmd == "search-titles":
        import title_search

        return title_search.search_titles(
            k,
            a.query,
            scopes=a.sources,
            kind=a.kind,
            limit=a.limit,
            flat=a.flat,
            mode=a.mode,
            min_sim=a.min_sim,
        )
    if cmd == "embed":
        return embed(k)
    if cmd == "embed-titles":
        import title_search

        return title_search.embed_titles(
            k,
            books_only=a.books_only,
            include_refs=a.include_refs,
            batch_size=a.batch_size,
            rebuild=a.rebuild,
        )
    if cmd == "show":
        return dict(
            node=k.node(a.uid),
            aliases=[
                dict(r) for r in k.db.execute("SELECT * FROM node_aliases WHERE uid=?", (a.uid,))
            ],
            edges=[
                dict(r)
                for r in k.db.execute(
                    "SELECT * FROM edges WHERE src_id=? OR dst_id=?", (a.uid, a.uid)
                )
            ],
        )
    if cmd == "citations":
        return openalex.neighborhood(k, a.uid)
    if cmd == "render":
        return books.render(k, a.book, a.page, a.end, a.dpi)
    if cmd == "read":
        return books.read_page(k, a.book, a.page, a.precise, a.pin)
    if cmd == "commit":
        before = k.one("SELECT count(*) FROM edges")[0]
        result = books.commit(k, a.book, a.page, load(a.json))
        reconcile(k)
        return dict(result, net_edges=k.one("SELECT count(*) FROM edges")[0] - before)
    if cmd == "toc":
        uid = a.book
        if a.source:
            source = k.sources.get(a.source)
            if not source or source["type"] != "pdf_library":
                raise ValueError("需要已注册的 PDF 书库")
            path = (source["path"] / Path(a.book).expanduser()).resolve()
            if not path.is_relative_to(source["path"]) or path.suffix.lower() != ".pdf":
                raise ValueError("PDF 不在所选书库中")
            rel = path.relative_to(source["path"]).as_posix()
            row = k.one("SELECT uid FROM nodes WHERE source_id=? AND path=?", a.source, rel)
            if not row:
                sync(k, a.source)
                row = k.one("SELECT uid FROM nodes WHERE source_id=? AND path=?", a.source, rel)
            if not row:
                raise ValueError("PDF 不在清点范围或来源不可用")
            uid = row[0]
        elif not k.one("SELECT uid FROM nodes WHERE uid=?", a.book):
            matches = k.db.execute("SELECT uid FROM nodes WHERE path=?", (a.book,)).fetchall()
            if len(matches) != 1:
                raise ValueError("书籍定位不唯一或未入库，请用 --source 和 PDF 路径")
            uid = matches[0][0]
        n, p = books.book(k, uid)
        if a.preview:
            return books.render(k, uid, a.preview, min(15, n["pdf_end"], a.preview + 4), 85, True)
        meta = load(a.json) if a.json else None
        if meta and meta.get("sha") != n["content_hash"]:
            raise ValueError("需提供原书 sha")
        result = books.build_toc(
            k,
            k.sources[n["source_id"]],
            uid,
            n["path"],
            p,
            n["content_hash"],
            meta,
            json.loads(n["extra"]).get("parent"),
        )
        reconcile(k)
        return result
    if cmd in ("cite", "link", "confirm"):
        result = manual(k, a)
        archive(k)
        return result
    if cmd in ("import-oa", "openalex"):
        return openalex.ingest(k, a.snapshot)
    if cmd == "oa-sync":
        return library_edges.update(k, a.apply, a.limit, a.refresh)
    if cmd == "oa-bibliography":
        from bibliography import expand

        return expand(k, a.fetch, a.apply, a.limit)
    if cmd == "zotero-domains":
        import zotero_domains

        result = zotero_domains.run_zotero_domains(
            k,
            apply=a.apply,
            reorganize_all=a.reorganize_all,
            overrides=a.overrides,
        )
        if a.apply and a.sync_atlas:
            restore(k)
            sync_res = sync(k, "zotero", False)
            sync_res["oa_sync"] = library_edges.update(k, apply=True, limit=500)
            if k.cfg.get("e5"):
                sync_res["embed"] = embed(k)
            archive(k)
            sync_res["graph"] = Graph(k).export(radius=k.cfg["radius"], limit=k.cfg["limit"])
            try:
                import title_search

                sync_res["title_embed"] = title_search.embed_titles(k)
            except Exception as exc:
                sync_res["title_embed_error"] = str(exc)
            if isinstance(result, dict):
                result = dict(result, atlas_sync=sync_res)
            else:
                result = {"result": result, "atlas_sync": sync_res}
        return result
    if cmd in ("export", "ego"):
        g = Graph(k)
        opts = dict(
            focus=a.focus,
            radius=a.radius or k.cfg["radius"],
            limit=a.limit or k.cfg["limit"],
            sources=a.sources,
            rels=a.rels,
            cold=not a.no_cold,
            stubs=not a.no_stubs,
        )
        return g.export(**opts) if cmd == "export" else g.payload(**opts)
    raise ValueError(cmd)


def main():
    a = options().parse_args()
    a.cmd = {
        "清点": "inventory",
        "sync_source": "sync",
        "kb_search": "search",
        "render_pages": "render",
        "expand": "read",
        "commit_page": "commit",
        "build_toc": "toc",
        "mineru_page": "mineru",
        "add_citation": "cite",
        "export_graph": "export",
    }.get(a.cmd, a.cmd)
    if a.cmd in ("serve", "stop", "queue"):
        from viewer import start, stop

        if a.cmd == "serve":
            return dict(url=start())
        if a.cmd == "stop":
            return dict(stopped=stop())
        from discovery import saved

        return list(saved().values())
    if a.cmd == "oa-search":
        return openalex.lookup(a.identifier, a.limit)
    if a.cmd == "openalex":
        a.snapshot = openalex.fetch(a.identifier, a.limit)
    if a.cmd == "import-oa":
        a.snapshot = load(a.json)
    if a.cmd != "open":
        readonly = a.cmd in (
            "status",
            "mineru-status",
            "taxonomy-proposals",
            "lint",
            "locate",
            "show",
            "search",
            "search-titles",
            "citations",
            "ego",
            "verify",
        ) or (
            a.cmd in ("oa-sync", "oa-bibliography", "toc-pack", "zotero-domains", "rename-link") and not a.apply
        ) or (
            a.cmd in ("mineru", "maintain") and a.dry_run
        )
        k = Store(readonly=readonly)
        try:
            result = run(k, a)
            if not readonly:
                k.check()
                k.flush()
        finally:
            k.db.close()
    else:
        result = {}
    if a.cmd == "open" or getattr(a, "open", False):
        from viewer import start

        result["url"] = start()
        result["opened"] = webbrowser.open(result["url"])
    return result


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    try:
        print(json.dumps(main(), ensure_ascii=False, indent=2))
    except Exception as exc:
        print(dump({"error": str(exc), "type": type(exc).__name__}))
        sys.exit(1)
