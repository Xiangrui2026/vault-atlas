"""Local-only HTTP and discovery regression tests, with no live OpenAlex calls."""

import sys
import tempfile
import threading
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import discovery
import server
from core import Store, dump
from graph import Graph
from inventory import sync


class TestViewer(TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.home = root / "skill"
        self.vault = root / "main"
        self.home.mkdir()
        self.vault.mkdir()
        source = dict(
            id="main",
            name="主库",
            root="../main",
            type="vault",
            trust="primary",
            writable=1,
            weight=1,
        )
        (self.home / "sources.json").write_text(
            dump(
                dict(
                    theta=2,
                    kappa=60,
                    low=0.65,
                    high=0.9,
                    radius=1,
                    limit=250,
                    beta=[0.65, 1, 0.65],
                    sources=[source],
                )
            ),
            "utf8",
        )
        (self.vault / "a.md").write_text("[[b]]", "utf8")
        (self.vault / "b.md").write_text("SECRET BODY", "utf8")
        k = Store(self.home)
        self.addCleanup(k.db.close)
        self.k = k
        sync(k)
        k.db.execute("UPDATE nodes SET doi='10.1234/abc' WHERE uid='main:a.md'")
        k.db.execute("INSERT INTO node_aliases VALUES('W1','main:a.md','openalex')")
        k.flush()
        for mod in (server, discovery):
            scope = patch.object(
                mod, "Store", lambda readonly=True: Store(self.home, readonly=True)
            )
            scope.start()
            self.addCleanup(scope.stop)
        lst = patch.object(discovery, "LIST", self.home / "queue.json")
        lst.start()
        self.addCleanup(lst.stop)
        discovery._cache.clear()
        discovery._seen.clear()

    def test_project_search_and_changes(self):
        g = Graph(self.k, web=True)
        for j in range(80):
            self.k.put("main:s" + str(j), "note", "分析 " + str(j))
        self.k.flush()
        result = server.query(self.k, "graph", dict(view="trunk", limit=6))
        self.assertLessEqual(len(result["ids"]), 6)
        self.assertNotIn("SECRET BODY", dump(result))
        a = g.listing({"q": "分析"}, "search")
        self.assertEqual((len(a["ids"]), a["total"]), (30, 80))
        b = g.listing({"q": "分析", "page": 1}, "list")
        self.assertEqual(len(b["ids"]), 20)
        self.assertEqual(g.panorama({"sources": []})["total"], 0)
        self.assertEqual(g.stats()["nodes"], 82)
        self.assertEqual(len(g.detail("main:a.md")["edges"]), 1)
        with self.assertRaises(KeyError):
            server.pdf_path(self.k, "main:b.md")

    def test_server_origin_and_limits(self):
        with ThreadingHTTPServer(("127.0.0.1", 0), server.Handler) as http:
            worker = threading.Thread(target=http.serve_forever, daemon=True)
            worker.start()
            try:

                def call(method, path, headers=None, data="{}"):
                    conn = HTTPConnection(*http.server_address, timeout=4)
                    try:
                        conn.request(method, path, body=data if method=="POST" else None, headers=headers or {})
                        r = conn.getresponse()
                        return r.status, r.read()
                    finally:
                        conn.close()

                self.assertEqual(call("GET", "/kb.sqlite")[0], 404)
                self.assertEqual(call("GET", "/../sources.json")[0], 404)
                self.assertEqual(call("GET", "/", {"Host": "wrong.invalid"})[0], 403)
                self.assertEqual(call("POST", "/api/init")[0], 403)
                headers = {"X-Vault-Atlas": "1"}
                self.assertEqual(
                    call("POST", "/api/init", {**headers, "Origin": "http://other.invalid"})[0], 403
                )
                status, content = call("POST", "/api/init", headers)
                self.assertEqual(status, 200)
                self.assertNotIn(b"SECRET BODY", content)
                self.assertNotIn(b"payload", call("GET", "/")[1])
                self.assertEqual(call("POST", "/api/graph", headers, '{"radius":7}')[0], 400)
                self.assertEqual(call("GET", "/pdf?uid=main%3Aa.md")[0], 404)
                self.assertEqual(
                    call("POST", "/api/queue", headers, '{"action":"add","id":"W55"}')[0], 404
                )
                self.assertFalse(discovery.LIST.exists())
            finally:
                http.shutdown()
                worker.join()

    def test_direction_order_pagination_and_saved_list(self):
        def work(i):
            return dict(
                id="https://openalex.org/W" + str(i), title="paper " + str(i), publication_year=2020
            )

        def fixture(path="", **kwargs):
            if path:
                self.assertEqual(path, "/W1")
                return dict(
                    work(1),
                    related_works=["W4", "W3", "W4"],
                    referenced_works=["W" + str(i) for i in range(11, 23)],
                    cited_by_count=20,
                )
            selector = kwargs["filter"]
            if selector == "cites:W1":
                self.assertEqual(kwargs["page"], 2)
                return {"results": [work(8)], "meta": {"count": 11}}
            ids = selector.split(":")[1].split("|")
            return {"results": [work(int(i[1:])) for i in reversed(ids)]}

        def fetch(kind, p=0):
            return discovery.discover(dict(uid="main:a.md", kind=kind, page=p))

        before = Graph(self.k).stats()
        with patch.object(discovery, "request", fixture):
            r = fetch("related")
            self.assertEqual([i["openalex"] for i in r["items"]], ["W4", "W3"])
            a = discovery.queue(dict(action="add", center="W1", kind="related", id="W4"))
            self.assertEqual(a["items"][0]["title"], "paper 4")
            self.assertEqual(fetch("refs", 1)["items"][0]["openalex"], "W21")
            self.assertEqual(fetch("citing", 1)["counts"]["citing"], 11)
            discovery.queue(dict(action="add", center="W1", kind="citing", id="W8"))
            discovery._cache.clear()
            discovery._seen.clear()
            self.assertEqual(len(discovery.saved()), 2)
            self.assertEqual(len(discovery.queue(dict(action="remove", id="W8"))["items"]), 1)
        self.assertEqual(Graph(self.k).stats(), before)

    def test_no_private_title_leak(self):
        with patch.object(discovery, "request") as network:
            with self.assertRaises(ValueError):
                discovery.discover(dict(uid="main:b.md", kind="refs", confirm=True, page=0))
            network.assert_not_called()
