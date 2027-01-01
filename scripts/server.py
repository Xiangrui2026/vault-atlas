"""Small read-only SQLite HTTP API. The sole persisted UI action is the user's reading list."""

import gzip
import json
import re
import sqlite3
import sys
import threading
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

from core import HOME, Store, clean_path, dump
from graph import Graph
from search import coverage
from viewer import BASE, HOST, INSTANCE, PORT

ASSETS = {
    "/": "index.html",
    **{
        "/" + f: f
        for f in ("style.css", "atlas.js", "sky.js", "panels.js", "panorama.js", "discovery.js")
    },
}
_WRITE_LOCK = threading.Lock()
CSP = "default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; connect-src 'self'; img-src 'self' data:; base-uri 'none'; frame-ancestors 'none'; form-action 'none'"


def parse(opt):
    if not isinstance(opt, dict):
        raise ValueError()
    for field in ("sources", "temps", "rels", "focus"):
        if field in opt:
            v = opt[field]
            if not isinstance(v, list) or len(v) > 250 or not all(isinstance(i, str) for i in v):
                raise ValueError()
    for field in ("domain", "domain_group", "project", "discipline"):
        if field in opt and opt[field] is not None:
            if not isinstance(opt[field], str) or len(opt[field]) > 300:
                raise ValueError()
    page = opt.setdefault("page", 0)
    if type(page) != int or not 0 <= page <= 1000000:
        raise ValueError()
    if len(opt.get("q", "")) > 500:
        raise ValueError()
    return opt


def _enrich_domains(k, domains_payload):
    """Attach `recent` (up to 3 recent Zotero papers) and `linked_notes` (distinct main notes) per group."""
    groups = domains_payload.get("groups") or []
    if not groups:
        return domains_payload

    recent_by_group = {}
    zot_to_group = {}
    for uid, title, year, extra_raw in k.db.execute(
        """SELECT n.uid, n.title, n.year, n.extra
           FROM nodes n
           JOIN web_rank w USING(uid)
           WHERE n.source_id='zotero' AND w.record=1
           ORDER BY (n.year IS NULL), n.year DESC, w.pri DESC, n.uid"""
    ):
        extra = json.loads(extra_raw or "{}")
        dg = extra.get("domain_group")
        if not dg:
            continue
        zot_to_group[uid] = dg
        bucket = recent_by_group.setdefault(dg, [])
        if len(bucket) < 3:
            bucket.append({"uid": uid, "title": title, "year": year, "domain": extra.get("domain") or dg})

    linked_sets = {}
    if zot_to_group:
        for note_uid, zot_uid in k.db.execute(
            """SELECT m.uid, e.dst_id
               FROM web_rank m
               JOIN edges e ON e.src_id = m.uid
               WHERE m.sid='main' AND m.kind='note' AND e.dst_id LIKE 'zotero:%'
               UNION ALL
               SELECT m.uid, e.src_id
               FROM web_rank m
               JOIN edges e ON e.dst_id = m.uid
               WHERE m.sid='main' AND m.kind='note' AND e.src_id LIKE 'zotero:%'"""
        ):
            dg = zot_to_group.get(zot_uid)
            if dg:
                linked_sets.setdefault(dg, set()).add(note_uid)

    for grp in groups:
        name = grp.get("name")
        grp["recent"] = recent_by_group.get(name, [])
        grp["linked_notes"] = len(linked_sets.get(name, ()))
    return domains_payload


def query(k, route, opt):
    g = Graph(k, web=True)
    if route == "init":
        import zotero_domains

        stored = k.one("SELECT value FROM settings WHERE key='viewer_options'")
        opts = json.loads(stored[0]) if stored else {}
        return dict(
            sources=g.sources(),
            stats=g.stats(),
            domains=_enrich_domains(k, g.domains()),
            taxonomy=zotero_domains.get_taxonomy_options(k.home),
            pending_overrides_count=len(zotero_domains.load_pending_overrides(k.home)),
            options=opts,
            theta=k.cfg["theta"],
            time=datetime.fromtimestamp((k.home / "kb.sqlite").stat().st_mtime).strftime(
                "%Y.%m.%d  %H:%M"
            ),
            snapshots=[
                json.loads(x[0])
                for x in k.db.execute("SELECT data FROM snapshots ORDER BY rowid DESC LIMIT 12")
            ],
            warnings=coverage(k, list(k.sources)),
        )
    if route == "domains":
        import zotero_domains

        d = _enrich_domains(k, g.domains(opt))
        d["taxonomy"] = zotero_domains.get_taxonomy_options(k.home)
        d["pending_overrides_count"] = len(zotero_domains.load_pending_overrides(k.home))
        return d
    if route == "graph":
        opt["limit"] = min(500, int(opt.get("limit", 250)))
        graph = g.project(opt)
        # Details, evidence, and URLs are requested separately. Only transmit
        # display fields for the visible nodes and short, numeric edge endpoints.
        keys = (
            "u",
            "t",
            "s",
            "k",
            "a",
            "c",
            "h",
            "pri",
            "degree",
            "gap",
            "toc",
            "page",
            "pdfs",
            "b",
            "year",
            "oaCount",
            "domain_group",
            "domain",
            "projects",
        )
        graph["nodes"] = [{key: r[key] for key in keys if key in r} for r in graph["nodes"]]
        index = {u: i for i, u in enumerate(graph["ids"])}
        graph["edges"] = [[index[a], index[b], rel] for a, b, rel, *_ in graph["edges"]]
        graph.pop("depth")
        return graph
    if route == "detail":
        return g.detail(opt["uid"], opt.get("category", "all"), opt["page"])
    if route in ("list", "search", "gaps", "tile"):
        return g.listing(opt, route)
    if route == "panorama":
        return g.panorama(opt)
    if route == "study-overview":
        return g.study_overview()
    raise KeyError(route)


def pdf_path(k, uid):
    r = k.one(
        """SELECT n.source_id,n.path,n.content_hash FROM nodes n JOIN web_rank USING(uid)
      WHERE uid=? AND node_type='source' AND pdf_end IS NOT NULL AND avail='local'""",
        uid,
    )
    if not r or not r[1]:
        raise KeyError()
    p = clean_path(k.sources[r[0]]["path"], r[1])
    if p.suffix.lower() != ".pdf" or not p.is_file():
        raise KeyError()
    from books import cloud_only

    if cloud_only(p.stat()):
        raise KeyError()
    return p


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def setup(self):
        super().setup()
        self.connection.settimeout(25)

    def reply(self, content, status=200, mime="application/json; charset=utf-8", headers=None):
        if not isinstance(content, bytes):
            content = dump(content).encode()
        if len(content) > 1500 and "gzip" in self.headers.get("Accept-Encoding", ""):
            content = gzip.compress(content, compresslevel=3)
            headers = {**(headers or {}), "Content-Encoding": "gzip", "Vary": "Accept-Encoding"}
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(content)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        if not headers or "Cross-Origin-Resource-Policy" not in headers:
            self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header("Content-Security-Policy", CSP)
        for key, val in (headers or {}).items():
            self.send_header(key, val)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(content)

    def serve_pdf(self, uid):
        k = Store(readonly=True)
        try:
            p = pdf_path(k, uid)
        finally:
            k.db.close()
        with p.open("rb") as f:
            length = f.seek(0, 2)
            start, end = 0, length - 1
            part = self.headers.get("Range")
            if part:
                m = re.fullmatch(r"bytes=(\d*)-(\d*)", part)
                if m and m[1]:
                    start = int(m[1])
                    if m[2]:
                        end = min(end, int(m[2]))
                elif m and m[2]:
                    start = max(0, length - int(m[2]))
                else:
                    start = length
                if not 0 <= start <= end:
                    return self.reply(b"", 416, headers={"Content-Range": f"bytes */{length}"})
            self.send_response(206 if part else 200)
            if part:
                self.send_header("Content-Range", f"bytes {start}-{end}/{length}")
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Type", "application/pdf")
            self.send_header("Content-Disposition", "inline")
            self.send_header("Cache-Control", "private, no-store")
            self.send_header("Cross-Origin-Resource-Policy", "same-origin")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Content-Length", str(end - start + 1))
            self.end_headers()
            if self.command == "HEAD":
                return
            f.seek(start)
            while f.tell() <= end:
                block = f.read(min(end + 1 - f.tell(), 128 * 1024))
                if not block:
                    break
                self.wfile.write(block)

    def dispatch(self):
        # Consume small request bodies before replying, including rejected
        # requests, so closing an HTTP/1.0 connection doesn't reset it on Windows.
        size = int(self.headers.get("Content-Length", "0"))
        if not 0 <= size <= 65536:
            return self.reply({}, 413)
        body = self.rfile.read(size) if size else b""

        host = f"{HOST}:{self.server.server_port}"
        if (
            self.headers.get("Host") != host
            or self.headers.get("Origin", "http://" + host) != "http://" + host
        ):
            return self.reply({}, 403)
        url = urlsplit(self.path)
        if self.command in ("GET", "HEAD"):
            if url.path in ("/icon.svg", "/favicon.ico"):
                svg = b'<svg xmlns="http://www.w3.org/2000/svg" width="32" height="32"><circle cx="16" cy="16" r="14" fill="#47bba9"/></svg>'
                return self.reply(
                    svg,
                    mime="image/svg+xml",
                    headers={"Cross-Origin-Resource-Policy": "cross-origin"},
                )
            if url.path == "/health":
                return self.reply(INSTANCE.encode(), mime="text/plain")
            if url.path == "/pdf":
                if self.headers.get("Sec-Fetch-Site") not in (None, "same-origin", "none"):
                    return self.reply({}, 403)
                return self.serve_pdf(parse_qs(url.query)["uid"][0])
            if url.path == "/app.js":
                parts = ["atlas.js", "sky.js", "panorama.js", "discovery.js", "panels.js"]
                return self.reply(
                    b"\n".join((HOME / "assets" / p).read_bytes() for p in parts),
                    mime="text/javascript; charset=utf-8",
                )
            if url.path not in ASSETS:
                return self.reply({}, 404)
            file = HOME / "assets" / ASSETS[url.path]
            mime = {".js": "text/javascript", ".css": "text/css", ".html": "text/html"}[file.suffix]
            return self.reply(file.read_bytes(), mime=mime + "; charset=utf-8")
        if self.headers.get("X-Vault-Atlas") != "1":
            return self.reply({}, 403)
        if url.path == "/stop":
            self.reply({})
            threading.Thread(target=self.server.shutdown, daemon=True).start()
            return
        if not url.path.startswith("/api/"):
            return self.reply({}, 404)
        opt = parse(json.loads(body))
        route = url.path[5:]
        if route in ("discover", "queue"):
            from discovery import discover, queue

            result = (discover if route == "discover" else queue)(opt)
        elif route == "citation-context":
            import citation_context

            uid = opt.get("uid")
            force = opt.get("force", False)
            if not isinstance(uid, str) or not uid.strip() or len(uid) > 300:
                raise ValueError("缺少有效的 uid 参数")
            if not isinstance(force, bool):
                raise ValueError("force 必须为布尔值")
            k = Store(readonly=True)
            try:
                k.db.execute("PRAGMA query_only=ON")
                result = citation_context.fetch_citation_context(
                    k, uid, force=force, allow_write=False
                )
            finally:
                k.db.close()
            if result.get("ok") and not result.get("cached"):
                with _WRITE_LOCK:
                    kw = Store(readonly=False)
                    try:
                        citation_context.save_citation_context(
                            kw,
                            result["doi"],
                            result["references"],
                            result["citations"],
                            result["fetched_at"],
                            result["source"],
                        )
                        kw.db.commit()
                    finally:
                        kw.db.close()
        elif route == "similar-papers":
            import citation_context

            uid = opt.get("uid")
            limit = opt.get("limit", 15)
            if not isinstance(uid, str) or not uid.strip() or len(uid) > 300:
                raise ValueError("缺少有效的 uid 参数")
            if type(limit) is not int or not 1 <= limit <= 25:
                raise ValueError("limit 必须为 1–25 的整数")
            k = Store(readonly=True)
            try:
                k.db.execute("PRAGMA query_only=ON")
                result = citation_context.fetch_similar_papers(k, uid, limit=limit)
            finally:
                k.db.close()
        elif route in (
            "zotero-sync",
            "zotero-domain-edit",
            "zotero-domain-batch-edit",
            "zotero-apply-overrides",
        ):
            import zotero_domains

            with _WRITE_LOCK:
                k = Store(readonly=False)
                try:
                    if route == "zotero-sync":
                        import paper_cards

                        sync_res = zotero_domains.sync_zotero_domains_fast(k)
                        cards_res = paper_cards.sync_paper_cards(k)
                        if (
                            sync_res["changed"] > 0
                            or cards_res["added"] > 0
                            or cards_res["updated"] > 0
                            or cards_res["deleted"] > 0
                        ):
                            k.check()
                            k.flush()
                        g = Graph(k, web=True)
                        d = _enrich_domains(k, g.domains())
                        d["taxonomy"] = zotero_domains.get_taxonomy_options(k.home)
                        d["pending_overrides_count"] = len(
                            zotero_domains.load_pending_overrides(k.home)
                        )
                        result = dict(
                            synced=True,
                            changes={
                                "changed": sync_res["changed"],
                                "checked": sync_res["checked"],
                                "cards_total": cards_res["total"],
                                "cards_updated": cards_res["added"] + cards_res["updated"],
                            },
                            domains=d,
                            stats=g.stats(),
                        )
                    elif route == "zotero-domain-edit":
                        uid = opt.get("uid")
                        dg = opt.get("domain_group")
                        sd = opt.get("sub_domain")
                        if not isinstance(uid, str) or not isinstance(dg, str) or not isinstance(sd, str):
                            raise ValueError("缺少必要的 uid / domain_group / sub_domain 参数")
                        edit_res = zotero_domains.edit_item_domain(
                            k, uid, dg, sd, opt.get("projects")
                        )
                        k.check()
                        k.flush()
                        g = Graph(k, web=True)
                        d = _enrich_domains(k, g.domains())
                        d["taxonomy"] = zotero_domains.get_taxonomy_options(k.home)
                        d["pending_overrides_count"] = edit_res["pending_overrides_count"]
                        edit_res["domains"] = d
                        result = edit_res
                    elif route == "zotero-domain-batch-edit":
                        uids = opt.get("uids")
                        dg = opt.get("domain_group")
                        sd = opt.get("sub_domain")
                        add_p = opt.get("add_projects")
                        rem_p = opt.get("remove_projects")
                        if not isinstance(uids, list) or not uids or not all(isinstance(u, str) for u in uids):
                            raise ValueError("缺少有效的 uids 列表")
                        if dg is not None and not isinstance(dg, str):
                            raise ValueError("domain_group 必须为字符串")
                        if sd is not None and not isinstance(sd, str):
                            raise ValueError("sub_domain 必须为字符串")
                        if add_p is not None and not isinstance(add_p, (str, list)):
                            raise ValueError("add_projects 必须为字符串或列表")
                        if rem_p is not None and not isinstance(rem_p, (str, list)):
                            raise ValueError("remove_projects 必须为字符串或列表")
                        batch_res = zotero_domains.batch_edit_items_domain(
                            k,
                            uids,
                            domain_group=dg,
                            sub_domain=sd,
                            add_projects=add_p,
                            remove_projects=rem_p,
                        )
                        k.check()
                        k.flush()
                        g = Graph(k, web=True)
                        d = _enrich_domains(k, g.domains())
                        d["taxonomy"] = zotero_domains.get_taxonomy_options(k.home)
                        d["pending_overrides_count"] = batch_res["pending_overrides_count"]
                        batch_res["domains"] = d
                        result = batch_res
                    else:
                        apply_res = zotero_domains.apply_pending_overrides(k)
                        k.check()
                        k.flush()
                        g = Graph(k, web=True)
                        d = _enrich_domains(k, g.domains())
                        d["taxonomy"] = zotero_domains.get_taxonomy_options(k.home)
                        d["pending_overrides_count"] = apply_res["pending_overrides_count"]
                        apply_res["domains"] = d
                        result = apply_res
                finally:
                    k.db.close()
        else:
            k = Store(readonly=True)
            try:
                k.db.execute("PRAGMA query_only=ON")
                k.db.execute("BEGIN")
                result = query(k, route, opt)
            finally:
                k.db.close()
        return self.reply(result)

    def handle_request(self):
        try:
            self.dispatch()
        except (ConnectionError, TimeoutError):
            pass
        except (KeyError, FileNotFoundError):
            self.reply(dict(error="未找到该条目，请刷新。"), 404)
        except (TypeError, ValueError, IndexError, AttributeError) as e:
            msg = str(e)
            self.reply(
                dict(error=msg if msg and len(msg) < 120 else "查询条件无效或结果已失效，请刷新后重试。"),
                400,
            )
        except RuntimeError as e:
            reason = str(e)
            safe = reason.startswith(("OpenAlex", "Zotero", "请先"))
            self.reply(
                dict(error=reason if safe else "查询繁忙，请稍后重试。"),
                502 if reason.startswith("OpenAlex") else 409 if safe else 502,
            )
        except sqlite3.OperationalError:
            self.reply(dict(error="索引正在更新或尚未初始化，请稍后刷新。"), 503)
        except Exception as e:
            print(type(e).__name__, file=sys.stderr)
            self.reply(dict(error="本地服务暂时无法读取数据。"), 500)

    do_GET = do_HEAD = do_POST = handle_request


if __name__ == "__main__":
    with ThreadingHTTPServer((HOST, PORT), Handler) as http:
        print(BASE, flush=True)
        http.serve_forever()
