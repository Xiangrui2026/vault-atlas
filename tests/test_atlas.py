"""Integration tests run against synthetic files only."""

import json
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import pymupdf

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from books import build_toc, calibration, commit, read_page, render
from core import Store, config, dump, sha
from graph import Graph
from inventory import sync
from kb import archive, restore
from library_edges import update
from openalex import fetch, ingest, neighborhood
from search import search
from zotero import records

from references import claim, descriptor, reconcile, similarity


def pdf(path, title="Vector geometry", outline=True):
    with pymupdf.open() as doc:
        for i in range(8):
            doc.new_page(width=200, height=300).insert_text((10, 50), f"NEVER_INDEX_BODY {i} {title}")
        if outline:
            doc.set_toc([[1, title, 3], [2, "Matrices", 4], [1, "End", 6]])
            doc.set_page_labels(
                [
                    dict(startpage=0, style="r", firstpagenum=1),
                    dict(startpage=2, style="D", firstpagenum=1),
                ]
            )
        doc.save(path)


class AtlasTest(unittest.TestCase):
    def setUp(self):
        self.t = tempfile.TemporaryDirectory()
        self.root = Path(self.t.name).resolve()
        self.home, self.main, self.ext, self.books = [
            self.root / s for s in ("skill", "main", "alice", "papers")
        ]
        for folder in [self.home, self.main, self.ext, self.books]:
            folder.mkdir()
        self.cfg = {
            "theta": 2,
            "kappa": 60,
            "low": 0.65,
            "high": 0.9,
            "radius": 1,
            "limit": 250,
            "beta": [0.65, 1, 0.65],
            "sources": [],
        }
        for sid, trust in [("main", "primary"), ("alice", "external"), ("papers", "source")]:
            self.cfg["sources"].append(
                dict(
                    id=sid,
                    name=sid,
                    trust=trust,
                    root="../" + sid,
                    writable=int(sid == "main"),
                    type="vault" if sid != "papers" else "pdf_library",
                    weight=1 if sid != "alice" else 0.8,
                )
            )
        self.put(self.home / "sources.json", dump(self.cfg))
        self.put(
            self.main / "a.md",
            "---\ntags: [math, permanent]\n---\n## 微分中值定理\n[[B#节|C]]\n[[将出现]]\n[[重要的账号密码]]",
        )
        self.put(self.main / "B.md", "---\naliases: [化简]\n---\n[[a]]")
        self.put(self.ext / "a.md", "[[B]]\n微分中值定理")
        self.put(self.ext / "B.md", "external")
        self.put(self.main / "重要的账号密码.md", "excluded-secret-marker")
        pdf(self.books / "x.pdf")
        self.uid = "papers:x.pdf"
        self.k = Store(self.home)
        sync(self.k)
        self.k.flush()

    def tearDown(self):
        self.k.db.close()
        self.t.cleanup()

    def put(self, p, text):
        p.write_text(text, "utf8")

    def count(self, table, where="1"):
        return self.k.one("SELECT count(*) FROM " + table + " WHERE " + where)[0]

    def draft(self):
        r = render(self.k, self.uid, 4)[0]
        self.k.flush()
        data = dict(
            sha=r["sha"],
            md="精确系数 $x=3$",
            items=[{"id": "a", "title": "定义"}, {"id": "b", "title": "推论"}],
            edges=[{"from": "b", "to": "a", "rel": "depends_on"}],
            citations=[dict(doi="10.9999/Test", context="原页引文")],
        )
        result = commit(self.k, self.uid, 4, data)
        reconcile(self.k)
        self.k.flush()
        return result, data

    def test_outline_excludes_exercises_and_preserves_ordinal(self):
        from books import usable_sections
        result, removed, blank = usable_sections([
            (1, "Blank Page", 1), (1, "Matrix", 2), (2, "Exercises 1A", 3),
            (3, "A subproblem", 4), (1, "Boundary value problems", 7)], 8)
        self.assertEqual((list(result), removed, blank), ([1, 4], 2, 1))
        self.assertEqual(result[1]["end"], 6)

    def test_toc_pack_replay_and_page_reset(self):
        from toc_pack import load_entries
        h = self.k.node(self.uid)["content_hash"]
        item = dict(book_uid=self.uid, sha=h, variable_pagination=True,
                    sections=[dict(title="A", level=1, pdf_page=2, printed_page=1),
                              dict(title="B", level=1, pdf_page=6, printed_page=1)])
        self.assertEqual(load_entries(self.k, [item], True)["files"], 1)
        self.k.flush()
        self.assertEqual(load_entries(self.k, [item])["unchanged"], 1)
        self.assertEqual(self.k.node(self.uid + "#s2")["page_offset"], 5)
        self.assertIsNone(self.k.node(self.uid)["page_offset"])
        with self.assertRaises(ValueError):
            load_entries(self.k, [dict(item, sha="stale")], True)
        with self.assertRaises(ValueError):
            load_entries(self.k, [dict(item, toc_pages=[1, 200])])

    def test_federation_and_isolation(self):
        r = search(self.k, "微分中值定理")
        self.assertEqual(r["main"][0]["uid"], "main:a.md")
        self.assertEqual(r["external"][0]["uid"], "alice:a.md")
        self.assertAlmostEqual(r["main"][0]["score"], 1.15 / 61)
        self.assertAlmostEqual(r["external"][0]["score"], 0.8 * 0.9 / 61)
        self.assertFalse(search(self.k, "微分中值定理", ["alice"])["main"])
        self.assertEqual(self.count("edges", "rel='wikilink'"), 3)
        self.assertEqual(
            self.count("edges", "rel='wikilink' AND src_id LIKE 'alice:%' AND dst_id LIKE 'main:%'"), 0
        )
        self.assertFalse(search(self.k, "NEVER_INDEX_BODY")["pdf"])
        self.assertFalse(search(self.k, "excluded-secret-marker")["main"])
        self.assertEqual(self.count("nodes", "title LIKE '%账号密码%'"), 0)
        self.assertEqual(self.count("docs", "body LIKE '%账号密码%'"), 0)
        self.assertFalse(list(self.ext.rglob("*.sqlite")))

    def test_incremental_links_missing_and_offline(self):
        claim(
            self.k,
            "manual",
            "main:a.md",
            dst="alice:B.md",
            rel="equivalent",
            context="checked",
            status="verified",
        )
        self.put(self.main / "将出现.md", "ok")
        a = sync(self.k)
        self.assertEqual(a["changes"]["added"], 1)
        self.assertEqual(self.count("edges", "rel='wikilink'"), 4)
        self.k.flush()
        self.put(self.main / "a.md", "[[化简]]")
        self.ext.rename(self.root / "off")
        a = sync(self.k)
        self.assertIn("alice", a["offline"])
        self.assertEqual(self.count("edges", "rel='equivalent'"), 1)
        self.assertIn(
            "source_offline", [w["warning"] for w in search(self.k, "external")["coverage_warnings"]]
        )
        self.k.flush()
        (self.main / "a.md").unlink()
        sync(self.k)
        self.assertEqual(self.count("claims", "warning='missing_endpoint'"), 1)
        self.k.check()

    def test_limits_offset_and_cache(self):
        self.assertEqual(self.k.node(self.uid)["page_offset"], 2)
        self.assertEqual(self.k.node(self.uid + "#s2")["pdf_end"], 5)
        self.assertIsNone(calibration([[2, 1], [4, 2]]))
        self.assertEqual(calibration([[2, 1], [3, 2], [5, 1]]), 1)
        for a, b, dpi in [(1, 6, 150), (1, 2, 230), (0, 1, 150), (1, 1, 500), (8, 9, 150)]:
            with self.assertRaises(ValueError):
                render(self.k, self.uid, a, b, dpi)
        r, data = self.draft()
        self.assertEqual((r["status"], r["hit_count"], r["printed_page"]), ("warm", 1, 2))
        self.assertTrue(search(self.k, "精确系数")["pdf"])
        r = read_page(self.k, self.uid, 4, True)
        self.assertIn("image", r)
        self.assertNotIn("md", r)
        self.assertTrue(r["promotion_due"])
        self.k.flush()
        self.assertEqual(self.count("edges", "rel='depends_on'"), 1)
        self.assertEqual(self.count("edges", "rel='cites' AND evidence_page=4"), 1)
        self.assertEqual(
            Graph(self.k).payload(focus=[self.uid + "#p4"])["nodes"][0]["gap"], "knowledge_gap"
        )
        with self.assertRaises(ValueError):
            commit(self.k, self.uid, 4, dict(data, status="verified"))
        commit(self.k, self.uid, 4, dict(data, status="verified", review="compared to PNG"))
        reconcile(self.k)
        self.k.flush()
        with patch("books.render", side_effect=AssertionError):
            self.assertIn("md", read_page(self.k, self.uid, 4, True))
        self.assertEqual(self.count("nodes", "node_type='item'"), 3)
        self.assertEqual(self.count("edges", "rel='depends_on'"), 1)

    def test_pdf_replacement(self):
        self.draft()
        pdf(self.books / "x.pdf", "Changed")
        with self.assertRaises(ValueError):
            read_page(self.k, self.uid, 4)
        sync(self.k)
        self.assertEqual(self.count("page_cache", "cache_status='stale'"), 1)
        self.assertEqual(self.count("nodes", "node_type='item'"), 0)
        self.assertFalse(search(self.k, "精确系数")["pdf"])
        self.assertEqual(self.count("edges", "rel='depends_on'"), 0)
        self.assertEqual(self.count("claims", "page=4"), 0)

    def test_pdf_move(self):
        self.draft()
        (self.books / "x.pdf").rename(self.books / "y.pdf")
        self.assertEqual(sync(self.k)["changes"]["moved"], 1)
        self.k.flush()
        self.assertIn("精确系数", read_page(self.k, "papers:y.pdf", 4)["md"])
        self.k.check()

    def test_visual_toc_and_rebuild(self):
        p = self.books / "no.pdf"
        pdf(p, outline=False)
        sync(self.k)
        uid = "papers:no.pdf"
        self.assertIn("need_manual_toc", self.k.node(uid)["extra"])
        toc = dict(samples=[[4, 2], [5, 3]], sections=[dict(title="Chapter", level=1, printed_page=2)])
        build_toc(self.k, self.k.sources["papers"], uid, "no.pdf", p, sha(p), toc)
        self.assertEqual(self.k.node(uid + "#s1")["pdf_start"], 4)
        self.k.flush()
        self.draft()
        claim(self.k, "manual", "main:a.md", dst="alice:B.md", rel="generalizes", context="A")
        archive(self.k)
        self.k.flush()
        self.k.db.close()
        (self.home / "kb.sqlite").rename(self.home / "previous.sqlite")
        self.k = Store(self.home)
        restore(self.k)
        sync(self.k)
        self.assertEqual(self.count("edges", "rel='generalizes'"), 1)
        self.assertEqual(self.k.node(uid + "#s1")["pdf_start"], 4)
        self.assertEqual(self.k.node(self.uid + "#p4")["hit_count"], 1)

    def test_promotion_and_idempotence(self):
        c = claim(
            self.k,
            "manual",
            "main:a.md",
            dict(doi="https://doi.org/10.1234/Key."),
            page=7,
            context="first",
        )
        claim(
            self.k, "manual", "main:B.md", dict(doi="10.1234/key"), context="second", status="verified"
        )
        result = reconcile(self.k, c)
        self.assertTrue(result["is_stub"])
        stub = result["resolved_uid"]
        self.assertEqual(Graph(self.k).payload(focus=[stub])["nodes"][0]["gap"], "reading_gap")
        self.put(self.main / "paper.md", '---\ntags: [paper-reading]\ndoi: "10.1234/key"\n---\nPaper')
        sync(self.k)
        self.assertEqual(self.count("nodes", "avail='stub'"), 0)
        self.assertEqual(self.count("edges", "rel='cites' AND dst_id='main:paper.md'"), 2)
        claim(
            self.k,
            "manual",
            "main:a.md",
            dict(doi="10.1234/key"),
            page=7,
            context="new",
            status="verified",
        )
        reconcile(self.k)
        reconcile(self.k)
        e = self.k.one("SELECT * FROM edges WHERE rel='cites' AND src_id='main:a.md'")
        self.assertEqual(set(e["context"].splitlines()), {"first", "new"})
        self.assertEqual(e["status"], "verified")
        self.assertEqual(e["evidence_page"], 7)
        self.assertEqual(self.count("edges", "rel='cites'"), 2)
        self.k.check()

    def test_metadata_ambiguity(self):
        x = descriptor(dict(title="The FOO of BAR", author="Carl Smith", year=2001))
        self.assertEqual(
            similarity(x, descriptor(dict(title="Foo bar", first_author="Smith", year=2002))), 1
        )
        self.k.put("papers:local", "source", "Foo bar", first_author="smith", year=2000)
        c = claim(self.k, "manual", "main:a.md", dict(title="FOO BAR"))
        self.assertTrue(reconcile(self.k, c)["is_stub"])

        self.assertEqual(self.count("node_aliases", "alias_type='possible_match'"), 1)
        c = claim(self.k, "manual", "main:B.md", x)
        self.assertEqual(reconcile(self.k, c)["resolved_uid"], "papers:local")
        self.k.put("papers:other", "source", "Foo bar", first_author="smith", year=2002)
        self.assertTrue(reconcile(self.k, c)["is_stub"])

    def test_rank_exact_title_without_doi(self):
        self.k.put("papers:wrong", "source", "Another", doi="10.1111/paper")
        self.k.index("papers:wrong", "Another", "Vector geometry")
        self.assertEqual(search(self.k, "Vector geometry")["pdf"][0]["title"], "Vector geometry")

    def test_graph_filters_and_export(self):
        self.put(self.main / "B.md", "[[a]] [[c]]")
        self.put(self.main / "c.md", '---\ntitle: "</script><script>bad()</script>"\n---\n大标题')
        sync(self.k)
        g = Graph(self.k)
        self.assertEqual(len(g.payload(focus=["main:a.md"], radius=1)["nodes"]), 2)
        self.assertEqual(len(g.payload(focus=["main:a.md"], radius=2)["nodes"]), 3)
        self.assertEqual(len(g.payload(focus=["main:a.md"], radius=2, limit=2)["nodes"]), 2)
        self.assertFalse(g.payload(focus=["main:a.md"], rels=["cites"])["edges"])
        g.export()
        self.k.flush()
        html = (self.home / "graph.html").read_text("utf8")
        self.assertNotIn("</script><script>bad()", html)
        self.assertNotIn("excluded-secret-marker", html)
        self.assertNotIn("NEVER_INDEX_BODY", html)

    def test_openalex_directions_and_co_citation(self):
        def w(i, refs):
            return dict(
                id="https://openalex.org/W" + str(i),
                title=f"Article {i}",
                doi=f"10.1234/{i}",
                referenced_works=["https://openalex.org/W" + str(j) for j in refs],
            )

        with patch(
            "openalex.request",
            side_effect=[w(1, [2]), {"results": [w(2, [])]}, {"results": [w(3, [1, 2])]}],
        ):
            snap = fetch("W1", 4)
        result = ingest(self.k, snap)
        ingest(self.k, snap)
        self.assertEqual((result["upstream"], result["downstream"]), (1, 1))
        self.assertEqual(self.count("edges", "rel='cites'"), 3)
        r = neighborhood(self.k, "refs:doi:10.1234/1")
        self.assertEqual(r["cocitation"][0]["uid"], "refs:doi:10.1234/2")
        self.assertEqual(r["coupling"][0]["uid"], "refs:doi:10.1234/3")
        snap["edges"][0]["target"] = "W667"
        with self.assertRaises(ValueError):
            ingest(self.k, snap)

    def test_write_barrier(self):
        self.cfg["sources"][1]["writable"] = 1
        self.put(self.home / "sources.json", dump(self.cfg))
        with self.assertRaises(ValueError):
            config(self.home)
        for target in ["../main/a.md", ".book_cache/../../alice/a.md", "graph.html/../a.md"]:
            with self.assertRaises(ValueError):
                self.k.stage(target, b"wrong")
        self.assertTrue((self.main / "a.md").read_text("utf8").startswith("---"))

    def test_no_change_and_recovery(self):
        with patch("inventory.sha", side_effect=AssertionError):
            changes = sync(self.k)["changes"]
        self.assertFalse(any(changes.values()))
        self.k.stage(".book_cache/file.json", dict(ok=True))
        self.k.db.commit()
        self.k.db.close()
        self.k = Store(self.home)
        self.assertTrue(json.loads((self.home / ".book_cache/file.json").read_text())["ok"])
        self.assertEqual(self.count("pending"), 0)

    def test_concepts_never_become_stubs(self):
        _, data = self.draft()
        data["edges"].append({"from": "a", "concept": "闭区间极值定理", "rel": "depends_on"})
        commit(self.k, self.uid, 4, data)
        reconcile(self.k)
        reconcile(self.k)
        self.assertEqual(self.count("nodes", "title='闭区间极值定理'"), 1)
        self.assertEqual(self.count("edges", "rel='depends_on' AND dst_id LIKE 'refs:concept/%'"), 1)

    def test_repeated_commit_is_not_a_hit(self):
        result = read_page(self.k, self.uid, 4, pin=True)
        self.k.flush()
        data = dict(sha=result["image"]["sha"], md="盘点")
        first = commit(self.k, self.uid, 4, data)
        self.assertTrue(first["promotion_due"])
        self.k.flush()
        self.assertEqual(commit(self.k, self.uid, 4, data)["hit_count"], 1)
        self.k.flush()
        self.assertEqual(read_page(self.k, self.uid, 4)["hit_count"], 2)
        self.k.flush()
        review = dict(sha=data["sha"], status="verified", review="核对")
        self.assertEqual(commit(self.k, self.uid, 4, review)["hit_count"], 2)
        self.k.flush()
        self.assertEqual(commit(self.k, self.uid, 4, review)["hit_count"], 2)
        with self.assertRaises(ValueError):
            commit(self.k, self.uid, 4, dict(sha=data["sha"], md="unreviewed"))

    def test_duplicate_identifier_and_transfer(self):
        a = self.main / "one.md"
        b = self.main / "two.md"
        paper = "---\ntags: [paper-reading]\nDOI: 10.1234/dupe\n---\n"
        self.put(a, paper + "A")
        self.put(b, paper + "B")
        sync(self.k)
        self.assertEqual(self.count("nodes", "doi='10.1234/dupe'"), 1)
        self.assertEqual(self.count("nodes", "uid IN ('main:one.md','main:two.md')"), 2)
        a.unlink()
        sync(self.k)
        self.assertEqual(self.k.node("main:two.md")["doi"], "10.1234/dupe")

    def test_preserve_transitive_manual_endpoint(self):
        c = claim(self.k, "manual", "main:a.md", dict(doi="10.1199/Atlas"), context="citation")
        stub = reconcile(self.k, c)["resolved_uid"]
        claim(self.k, "manual", stub, dst="main:B.md", rel="equivalent", context="note")
        self.put(self.main / "paper.md", '---\ntags: [paper-reading]\ndoi: "10.1199/atlas"\n---\nPaper')
        sync(self.k)
        reconcile(self.k)
        self.assertEqual(self.count("edges", "rel='equivalent' AND src_id='main:paper.md'"), 1)
        self.assertEqual(self.count("claims", "warning IS NOT NULL"), 0)

    def test_zotero_intersection(self):
        for n in (1, 2):
            self.k.put(
                f"papers:{n}",
                "source",
                f"Book {n}",
                doi=f"10.1001/book.{n}",
                extra=dump({"zotero": True}),
            )
        with patch("library_edges.request") as request:
            self.assertEqual(update(self.k)["pending"], 2)
            request.assert_not_called()
            request.return_value = {
                "results": [
                    dict(
                        id="W1",
                        doi="https://doi.org/10.1001/book.1",
                        title="Book 1",
                        referenced_works=["W2", "W3"],
                    ),
                    dict(
                        id="W2",
                        doi="https://doi.org/10.1001/book.2",
                        title="Book 2",
                        referenced_works=[],
                    ),
                ]
            }
            result = update(self.k, True)
            self.assertEqual(result["snapshot"]["edges"], 1)
            self.assertEqual(
                self.count("edges", "rel='cites' AND src_id='papers:1' AND dst_id='papers:2'"), 1
            )
            self.k.flush()
            self.assertEqual(update(self.k, True)["submitted"], 0)
            request.assert_called_once()

    def test_zotero_readonly_wal(self):
        z = self.root / "zotero"
        z.mkdir()
        db = sqlite3.connect(z / "zotero.sqlite")
        try:
            db.executescript("""
            PRAGMA journal_mode=WAL;
            CREATE TABLE libraries(libraryID,type);
            INSERT INTO libraries VALUES(1,'user');
            CREATE TABLE items(itemID,libraryID,key,itemTypeID);
            CREATE TABLE deletedItems(itemID);
            CREATE TABLE itemTypes(itemTypeID,typeName);
            CREATE TABLE itemData(itemID,fieldID,valueID);
            CREATE TABLE fields(fieldID,fieldName);
            CREATE TABLE itemDataValues(valueID,value);
            CREATE TABLE itemCreators(itemID,creatorID,orderIndex);
            CREATE TABLE creators(creatorID,lastName);
            CREATE TABLE itemTags(itemID,tagID);
            CREATE TABLE tags(tagID,name);
            CREATE TABLE itemNotes(itemID,parentItemID,note);
            CREATE TABLE itemAttachments(itemID,parentItemID,path,contentType);
            INSERT INTO itemTypes VALUES(1,'journalArticle'),(2,'attachment');
            INSERT INTO items VALUES(1,1,'P1',1),(2,1,'A2',2),(3,1,'K3',1);
            INSERT INTO deletedItems VALUES(3);
            INSERT INTO fields VALUES(1,'title'),(2,'DOI');
            INSERT INTO itemDataValues VALUES(1,'Geometry'),(2,'10.1245/xyz');
            INSERT INTO itemData VALUES(1,1,1),(1,2,2);
            INSERT INTO itemAttachments VALUES(2,1,'storage:Doc.pdf','application/pdf');
            """)
            before = {p.name: sha(p) for p in z.iterdir()}
            result, attachments = records(self.k, {"path": z, "id": "zotero"})
            self.assertEqual(before, {p.name: sha(p) for p in z.iterdir()})
            self.assertEqual(len(result), 1)
            self.assertEqual(result[1]["ref"]["doi"], "10.1245/xyz")
            self.assertEqual(attachments, [("A2", "storage/A2/Doc.pdf", "zotero:P1")])
        finally:
            db.close()

    def test_missing_and_invalid_pdf(self):
        (self.books / "bad.pdf").write_bytes(b"not a pdf")
        report = sync(self.k)
        self.assertEqual(report["warnings"]["read_error"], 1)
        self.assertEqual(self.k.node(self.uid)["pdf_end"], 8)
        self.assertIsNone(self.k.node("papers:bad.pdf")["pdf_end"])

    def test_paper_xmp_metadata_promotes_stub(self):
        c = claim(self.k, "manual", "main:a.md", dict(doi="10.1255/test"), context="explicit DOI")
        self.assertTrue(reconcile(self.k, c)["is_stub"])
        with pymupdf.open() as doc:
            doc.new_page()
            doc.set_xml_metadata("<metadata><doi>10.1255/test</doi></metadata>")
            doc.save(self.books / "article.pdf")
        sync(self.k)
        self.assertEqual(self.count("edges", "rel='cites' AND dst_id='papers:article.pdf'"), 1)
        self.assertEqual(self.count("nodes", "avail='stub'"), 0)

    def test_equivalence_only_for_identical_bytes(self):
        y = self.books / "y.pdf"
        y.write_bytes((self.books / "x.pdf").read_bytes())
        sync(self.k)
        self.assertEqual(self.count("edges", "rel='equivalent' AND status='verified'"), 1)
        pdf(y, "different bytes")
        sync(self.k)
        self.assertEqual(self.count("edges", "rel='equivalent'"), 0)

    def test_replacement_does_not_inherit_manual_evidence(self):
        claim(
            self.k,
            "manual",
            self.uid + "#s1",
            dst="main:B.md",
            rel="depends_on",
            page=3,
            status="verified",
            context="explicit proof",
        )
        reconcile(self.k)
        self.assertEqual(self.count("edges", "rel='depends_on'"), 1)
        pdf(self.books / "x.pdf", "Revised")
        sync(self.k)
        self.assertEqual(self.count("edges", "rel='depends_on'"), 0)
        self.assertEqual(self.count("claims", "warning='stale_evidence'"), 1)

    def test_tex_symbol_lookup(self):
        self.put(self.main / "formula.md", r"$\partial_x f=\int_a^b g(x,t)\,dt$")
        self.put(self.ext / "formula.md", "∂ and ∫")
        sync(self.k)
        for q in ("∫", "∂", r"\partial", r"\int"):
            result = search(self.k, q)
            self.assertEqual(result["main"][0]["title"], "formula")
            self.assertEqual(result["external"][0]["title"], "formula")

    def test_integrity_audit(self):
        from health import audit

        Graph(self.k).export()
        self.k.flush()
        self.assertTrue(audit(self.k)["ok"])
        self.put(self.home / "graph.html", "<html></html>")
        with self.assertRaisesRegex(ValueError, "snapshot_outdated"):
            audit(self.k)

    def test_paper_compiler_citations(self):
        self.k.put(
            "papers:z1",
            "source",
            "Quantum Mechanics",
            extra=dump({"zotero": True, "key": "QM123456"}),
        )
        self.k.put(
            "papers:z2",
            "source",
            "Statistical Physics",
            extra=dump({"zotero": True, "key": "SP987654"}),
        )
        self.k.put(
            "papers:dup1",
            "source",
            "Ambiguous Study",
            extra=dump({"zotero": True, "key": "DUP00001"}),
        )
        self.k.put(
            "papers:dup2",
            "source",
            "Ambiguous Study",
            extra=dump({"zotero": True, "key": "DUP00002"}),
        )
        self.put(self.main / "Linear Algebra.md", "LA note")
        self.put(
            self.main / "cite.md",
            "\n".join(
                [
                    "By title^{Quantum Mechanics} and key^{Stat Phys|zotero:SP987654}.",
                    "Special footnote^{=} and numbered^{1} and math $x^{2}$ and $$y^{n}$$ and `^{code}`.",
                    "Book^{Vector|atlas:papers:x.pdf} and page^{Vector|atlas:papers:x.pdf#p2}.",
                    "Section^{Matrices|atlas:papers:x.pdf#s2} and space^{LA|atlas:main:Linear Algebra.md}.",
                    "Missing^{No Such Paper} and dup^{Ambiguous Study}.",
                    "BadKey^{Ghost|zotero:ZZZZ9999} and BadAtlas^{Ghost|atlas:papers:nope.pdf}.",
                ]
            ),
        )
        sync(self.k)
        self.k.flush()
        edges = {
            (r["dst_id"], r["evidence_page"], r["status"])
            for r in self.k.db.execute(
                "SELECT dst_id, evidence_page, status FROM edges WHERE src_id='main:cite.md' AND rel='cites'"
            )
        }
        self.assertIn(("papers:z1", None, "verified"), edges)
        self.assertIn(("papers:z2", None, "verified"), edges)
        self.assertIn(("papers:x.pdf", None, "verified"), edges)
        self.assertIn(("papers:x.pdf", 2, "verified"), edges)
        self.assertIn(("papers:x.pdf#s2", None, "verified"), edges)
        self.assertIn(("main:Linear Algebra.md", None, "verified"), edges)
        self.assertEqual(len(edges), 6)
        errs = {
            r[0]
            for r in self.k.db.execute(
                "SELECT warning FROM errors WHERE source_id='main' AND path='cite.md'"
            )
        }
        self.assertEqual(
            errs,
            {
                "link:missing:No Such Paper",
                "link:ambiguous:Ambiguous Study",
                "link:missing:zotero:ZZZZ9999",
                "link:missing:atlas:papers:nope.pdf",
            },
        )

    def test_suggest_index_export(self):
        self.k.put(
            "papers:z1",
            "source",
            "Quantum Mechanics",
            first_author="Dirac",
            year=1930,
            doi="10.1000/qm",
            extra=dump({"zotero": True, "key": "QM123456", "authors": ["P. A. M. Dirac"]}),
        )
        c = claim(self.k, "manual", "main:a.md", dict(doi="10.9999/stub-only"))
        reconcile(self.k, c)
        sync(self.k)
        self.k.flush()
        path = self.home / ".book_cache" / "suggest-index.json"
        self.assertTrue(path.exists())
        raw = path.read_text("utf8")
        self.assertNotIn("重要的账号密码", raw)
        self.assertNotIn("excluded-secret-marker", raw)
        data = json.loads(raw)
        self.assertEqual(data["version"], 1)
        self.assertEqual({s["id"] for s in data["sources"]}, {"main", "alice", "papers"})
        by_uid = {n["uid"]: n for n in data["nodes"]}
        self.assertIn("main:a.md", by_uid)
        self.assertEqual(by_uid["main:a.md"]["rel"], "a.md")
        self.assertIn("papers:x.pdf", by_uid)
        self.assertIn("papers:x.pdf#s2", by_uid)
        self.assertEqual(by_uid["papers:x.pdf#s2"]["book_uid"], "papers:x.pdf")
        self.assertEqual(by_uid["papers:x.pdf#s2"]["page"], 4)
        self.assertIn("papers:z1", by_uid)
        self.assertEqual(by_uid["papers:z1"]["zotero_key"], "QM123456")
        self.assertFalse(any(uid.startswith("refs:") for uid in by_uid))

    def test_chunk_text(self):
        from search import chunk_text

        self.assertEqual(chunk_text(""), [""])
        self.assertEqual(chunk_text("   \n\n  "), [""])
        self.assertEqual(chunk_text("para1\n\npara2", max_chars=50), ["para1\n\npara2"])
        parts = chunk_text("A" * 30 + "\n\n" + "B" * 30, max_chars=40, overlap=5)
        self.assertEqual(parts, ["A" * 30, "B" * 30])
        long_para = "".join(str(i % 10) for i in range(100))
        chunks = chunk_text(long_para, max_chars=40, overlap=10)
        self.assertEqual(len(chunks), 3)
        self.assertEqual(chunks[0], long_para[0:40])
        self.assertEqual(chunks[1], long_para[30:70])
        self.assertEqual(chunks[2], long_para[60:100])
        self.assertEqual(chunks[0][-10:], chunks[1][:10])

    def test_e5_masked_mean_pooling(self):
        from types import SimpleNamespace
        import numpy as np
        from search import E5

        class FakeInput:
            def __init__(self, name):
                self.name = name

        class FakeSession:
            def __init__(self, tensor):
                self.tensor = tensor

            def get_inputs(self):
                return [FakeInput("input_ids"), FakeInput("attention_mask")]

            def run(self, _, feeds):
                return [self.tensor]

        class FakeTokenizer:
            def __init__(self, mask):
                self.mask = mask

            def encode(self, text):
                n = len(self.mask)
                return SimpleNamespace(ids=[1] * n, attention_mask=self.mask, type_ids=[0] * n)

        e5 = E5.__new__(E5)
        e5.np = np
        e5.tokenizer = FakeTokenizer([1, 1, 0, 0])
        # First two tokens average to [3.0, 4.0] -> norm 5.0 -> [0.6, 0.8];
        # padded tokens hold extreme noise that must be completely masked out.
        t1 = np.array([[[2.0, 6.0], [4.0, 2.0], [999.0, -999.0], [-500.0, 800.0]]], dtype=np.float32)
        e5.model = FakeSession(t1)
        v1 = e5.vector("query: test")
        np.testing.assert_allclose(v1, np.array([0.6, 0.8], dtype=np.float32), atol=1e-6)

        # Changing padded token values must not change the output vector at all.
        t2 = np.array([[[2.0, 6.0], [4.0, 2.0], [0.0, 0.0], [1234.0, 5678.0]]], dtype=np.float32)
        e5.model = FakeSession(t2)
        v2 = e5.vector("query: test")
        np.testing.assert_allclose(v1, v2, atol=1e-6)

    def test_doc_chunks_hybrid_search_and_semantic_snippet(self):
        import numpy as np
        from search import embed

        class StubE5:
            def __init__(self, k):
                self.np = np
                self.key = "stub-e5-v1"

            def vector(self, text):
                low = text.casefold()
                if "entanglement" in low or "纠缠" in low:
                    return np.array([1.0, 0.0, 0.0, 0.0], dtype=np.float32)
                return np.array([0.0, 1.0, 0.0, 0.0], dtype=np.float32)

        filler = ("Classical mechanics background paragraph. " * 21).strip()
        deep = "Deep section on quantum entanglement and Bell inequalities."
        self.put(self.main / "long.md", filler + "\n\n" + filler + "\n\n" + deep)
        sync(self.k)
        self.k.cfg["e5"] = {"model": "stub.onnx", "tokenizer": "stub.json"}
        with patch("search.E5", StubE5):
            first = embed(self.k)
            self.assertGreaterEqual(first["embedded"], 3)
            self.assertGreater(first["chunks"], first["embedded"])
            self.assertGreaterEqual(
                self.count("doc_chunks", "model='stub-e5-v1'"), first["chunks"]
            )
            # Incremental re-run embeds nothing new.
            self.assertEqual(embed(self.k), {"embedded": 0, "chunks": 0})
            res = search(self.k, "纠缠")
        self.assertEqual(res["engines"], ["bm25", "e5"])
        self.assertEqual(res["main"][0]["uid"], "main:long.md")
        self.assertIn("quantum entanglement", res["main"][0]["snippet"])

    def test_page_number_outline_ignored(self):
        from books import is_page_number_outline

        self.assertTrue(
            is_page_number_outline([(1, "封面\x00", 1)] + [(1, f"{i}\x00", i + 1) for i in range(1, 21)])
        )
        path = self.books / "scan_pages.pdf"
        toc = [[1, "封面", 1], [1, "目录", 2]] + [[1, str(i), i + 2] for i in range(1, 21)]
        with pymupdf.open() as doc:
            for _ in range(25):
                doc.new_page(width=200, height=300)
            doc.set_toc(toc)
            doc.save(path)
        sync(self.k)
        uid = "papers:scan_pages.pdf"
        row = self.k.node(uid)
        meta = json.loads(row["extra"])
        self.assertEqual(meta["toc_source"], "need_manual_toc")
        self.assertTrue(meta["ignored_page_outline"])
        self.assertEqual(self.count("nodes", f"book_uid='{uid}' AND node_type='section'"), 0)


if __name__ == "__main__":
    unittest.main()
