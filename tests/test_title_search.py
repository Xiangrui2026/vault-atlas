"""Offline unit & integration tests for title_search and tiered fusion."""

import contextlib
import gc
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pymupdf

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from core import Store, dump, norm
from graph import Graph
from inventory import sync
import search as search_mod


class StubE5:
    """Deterministic offline E5 stub supporting both vector() and vectors()."""

    calls = 0

    def __init__(self, k):
        self.np = np
        self.key = "stub-e5-title-v1"

    def _encode_one(self, text):
        low = text.casefold()
        # Axis 0: Taylor / 泰勒
        # Axis 1: Cauchy / 柯西 / 中值
        # Axis 2: Fourier / 傅里叶
        # Axis 3: Default / unrelated
        vec = np.array([0.0, 0.0, 0.0, 0.1], dtype=np.float32)
        if any(tok in low for tok in ("taylor", "泰勒", "余项", "remainder")):
            vec[0] += 1.0
        if any(tok in low for tok in ("cauchy", "柯西", "中值", "mean value")):
            vec[1] += 1.0
        if any(tok in low for tok in ("fourier", "傅里叶", "harmonic")):
            vec[2] += 1.0
        if float(np.linalg.norm(vec[:3])) == 0.0:
            vec[3] = 1.0
        return vec / max(float(np.linalg.norm(vec)), 1e-9)

    def vector(self, text):
        type(self).calls += 1
        return self._encode_one(text)

    def vectors(self, texts, batch_size=64, max_length=128):
        type(self).calls += 1
        if not texts:
            return np.zeros((0, 4), dtype=np.float32)
        return np.vstack([self._encode_one(t) for t in texts]).astype(np.float32)


def make_pdf(path, title="Analysis Textbook", toc=None):
    with pymupdf.open() as doc:
        for i in range(12):
            doc.new_page(width=200, height=300).insert_text((10, 50), f"PAGE {i} {title}")
        if toc:
            doc.set_toc(toc)
        doc.save(path)


class TitleSearchTest(unittest.TestCase):
    def setUp(self):
        self.t = tempfile.TemporaryDirectory()
        self.addCleanup(self.t.cleanup)
        self.addCleanup(self._evict_title_cache)
        self.root = Path(self.t.name).resolve()
        self.home = self.root / "skill"
        self.main = self.root / "main"
        self.books = self.root / "books"
        for folder in (self.home, self.main, self.books):
            folder.mkdir()

        self.cfg = {
            "theta": 2,
            "kappa": 60,
            "low": 0.65,
            "high": 0.9,
            "radius": 1,
            "limit": 250,
            "beta": [0.65, 1, 0.65],
            "e5": {"model": "stub.onnx", "tokenizer": "stub.json"},
            "sources": [
                dict(
                    id="main",
                    name="主库",
                    trust="primary",
                    root="../main",
                    writable=1,
                    type="vault",
                    weight=1.0,
                ),
                dict(
                    id="books",
                    name="教材",
                    trust="source",
                    root="../books",
                    writable=0,
                    type="pdf_library",
                    weight=1.0,
                ),
            ],
        }
        (self.home / "sources.json").write_text(dump(self.cfg), "utf8")

        # Notes in main vault
        (self.main / "Taylor Notes.md").write_text(
            "---\ntags: [math, analysis]\n---\nBasic polynomial approximation.\n", "utf8"
        )
        (self.main / "泰勒展开.md").write_text(
            "---\ntags: [math, calculus]\n---\n关于幂级数展开的中文笔记。\n", "utf8"
        )
        (self.main / "Fourier Analysis.md").write_text(
            "---\ntags: [math]\n---\nHarmonic series and orthogonality.\n", "utf8"
        )

        # PDF with both noisy and real math TOC entries
        make_pdf(
            self.books / "Real Analysis.pdf",
            title="Real Analysis",
            toc=[
                [1, "Introduction", 1],
                [1, "§3", 2],
                [1, "Chapter 4", 3],
                [1, "Taylor Formula and Remainder Proof", 4],
                [2, "Lagrange Remainder Estimate", 5],
                [2, "Peano Remainder Form", 6],
                [1, "Cauchy Mean Value Theorem", 7],
                [1, "习题", 8],
                [1, "Appendix", 9],
                [1, "Exercises", 10],
            ],
        )
        self.book_uid = "books:Real Analysis.pdf"

        self.k = Store(self.home)
        self.addCleanup(self.k.db.close)
        sync(self.k)
        # Ensure noisy section rows exist in nodes even if books.usable_sections filtered some out.
        for idx, noisy_title in enumerate(["Exercises", "Introduction", "§3", "习题", "Chapter 4"], 100):
            uid = f"{self.book_uid}#s{idx}"
            if not self.k.one("SELECT 1 FROM nodes WHERE uid=?", uid):
                self.k.db.execute(
                    """INSERT INTO nodes(uid,source_id,node_type,title,norm_title,book_uid,pdf_start,pdf_end,status,avail,extra)
                    VALUES(?,?,?,?,?,?,?,?,'cold','local','{}')""",
                    (uid, "books", "section", noisy_title, norm(noisy_title), self.book_uid, 1, 2),
                )
        self.k.flush()
        StubE5.calls = 0

    def _evict_title_cache(self):
        try:
            import title_search
            with title_search._CACHE_LOCK:
                title_search._INDEX_CACHE.clear()
                title_search._E5_CACHE.clear()
        except Exception:
            pass
        gc.collect()

    def tearDown(self):
        pass

    @contextlib.contextmanager
    def _patch_e5(self):
        import title_search

        with contextlib.ExitStack() as stack:
            stack.enter_context(patch.object(search_mod, "E5", StubE5))
            if hasattr(title_search, "E5"):
                stack.enter_context(patch.object(title_search, "E5", StubE5))
            yield title_search

    def test_section_noise_filtering(self):
        with self._patch_e5() as ts:
            stats = ts.embed_titles(self.k)

        self.assertGreaterEqual(stats["skipped_noise"], 5)
        self.assertGreater(stats["total"], 0)
        self.assertEqual(stats["embedded"], stats["total"])
        self.assertEqual(stats["reused"], 0)

        idx_dir = self.home / ".private" / "title_index"
        self.assertTrue((idx_dir / "vectors.npy").is_file())
        self.assertTrue((idx_dir / "meta.json").is_file())

        meta = json.loads((idx_dir / "meta.json").read_text("utf8"))
        titles = {r["title"] for r in meta["rows"]}
        # Noisy headings must be skipped
        for noisy in ("Exercises", "Introduction", "§3", "习题", "Chapter 4", "Appendix"):
            self.assertNotIn(noisy, titles)
        # Real math titles must be kept
        self.assertIn("Taylor Formula and Remainder Proof", titles)
        self.assertIn("Cauchy Mean Value Theorem", titles)
        self.assertIn("Taylor Notes", titles)
        self.assertIn("泰勒展开", titles)

        vecs = np.load(idx_dir / "vectors.npy")
        self.assertEqual(vecs.shape, (len(meta["rows"]), stats["dim"]))
        self.assertEqual(vecs.dtype, np.float32)
        norms = np.linalg.norm(vecs, axis=1)
        np.testing.assert_allclose(norms, np.ones(len(meta["rows"])), atol=1e-5)

    def test_incremental_embed_titles_reuse_and_rebuild(self):
        with self._patch_e5() as ts:
            first = ts.embed_titles(self.k)
            self.assertEqual(first["embedded"], first["total"])
            self.assertEqual(first["reused"], 0)

            # Second run with no changes reuses 100%
            StubE5.calls = 0
            second = ts.embed_titles(self.k)
            self.assertEqual(second["total"], first["total"])
            self.assertEqual(second["embedded"], 0)
            self.assertEqual(second["reused"], first["total"])
            self.assertEqual(StubE5.calls, 0)

            # Modify one title -> only that row is re-embedded
            self.k.db.execute(
                "UPDATE nodes SET title=? WHERE uid=?",
                ("Fourier Transform Updated", "main:Fourier Analysis.md"),
            )
            self.k.flush()
            third = ts.embed_titles(self.k)
            self.assertEqual(third["embedded"], 1)
            self.assertEqual(third["reused"], first["total"] - 1)

            # Explicit rebuild=True re-embeds everything
            fourth = ts.embed_titles(self.k, rebuild=True)
            self.assertEqual(fourth["embedded"], fourth["total"])
            self.assertEqual(fourth["reused"], 0)

            # books_only=True excludes section nodes
            books_only = ts.embed_titles(self.k, books_only=True, rebuild=True)
            meta = json.loads((self.home / ".private" / "title_index" / "meta.json").read_text("utf8"))
            self.assertTrue(all(r["node_type"] != "section" for r in meta["rows"]))
            self.assertLess(books_only["total"], first["total"])

    def test_fail_open_without_title_index(self):
        with self._patch_e5() as ts:
            self.assertFalse(ts.index_available(self.k))
            self.assertEqual(ts.vector_hits(self.k, "泰勒余项"), [])

            # search() still works without title_index and does not report title_e5
            res = search_mod.search(self.k, "Taylor")
            self.assertNotIn("title_e5", res["engines"])
            self.assertTrue(any(r["uid"] == "main:Taylor Notes.md" for r in res["main"]))

            # search_titles() does not crash without title_index
            tres = ts.search_titles(self.k, "Taylor")
            self.assertIn("results", tres)

            # Web UI graph.listing("search") still works cleanly
            g = Graph(self.k, web=True)
            wres = g.listing({"q": "Taylor"}, "search")
            self.assertIn("main:Taylor Notes.md", wres["ids"])

    def test_tiered_fusion_cold_recall_and_no_double_counting(self):
        with self._patch_e5() as ts:
            # Embed both doc_chunks (warm/notes) and title_index
            search_mod.embed(self.k)
            ts.embed_titles(self.k)
            self.assertTrue(ts.index_available(self.k))

            # Query "泰勒余项证明" has NO BM25 hit on English PDF sections,
            # so cold PDF section must be recalled via title_e5.
            res = search_mod.search(self.k, "泰勒余项证明", limit=10)
            self.assertIn("title_e5", res["engines"])
            pdf_uids = [r["uid"] for r in res["pdf"]]
            self.assertTrue(
                any("Taylor Formula and Remainder Proof" in r["title"] for r in res["pdf"]),
                f"Expected cold Taylor section recalled via title_e5, got: {res['pdf']}",
            )
            self.assertTrue(len(pdf_uids) > 0)

            # Verify no double-counting for a note that matches BOTH doc_chunks and title_e5
            # without matching BM25. Create a fresh note whose title & body are English-only
            # ("Taylor Series Notes") and query in Chinese ("泰勒余项").
            # In main, both "Taylor Notes.md" and "泰勒展开.md" exist; "Taylor Notes.md"
            # has NO BM25 match for "余项证明", so its only engines are content e5 + title_e5.
            res2 = search_mod.search(self.k, "余项证明", scopes=["main"], limit=10)
            self.assertIn("title_e5", res2["engines"])
            by_uid = {r["uid"]: r for r in res2["main"]}
            self.assertIn("main:Taylor Notes.md", by_uid)
            note_score = by_uid["main:Taylor Notes.md"]["score"]
            # Max single-engine RRF at rank 1 with weight=1.0, status='verified' (GAMMA=1.15)
            # is 1.15 / (kappa + 1). Double-counting both content e5 and title_e5 would give ~2x.
            kappa = self.k.cfg["kappa"]
            max_single_rrf = 1.0 * search_mod.GAMMA[by_uid["main:Taylor Notes.md"]["status"]] / (kappa + 1)
            self.assertLessEqual(
                note_score,
                max_single_rrf + 1e-6,
                f"Expected tiered max(content, 0.85*title) without double-counting: got {note_score} > {max_single_rrf}",
            )

    def test_search_titles_aggregation_and_flat(self):
        with self._patch_e5() as ts:
            ts.embed_titles(self.k)

            # flat=False groups section hits under their book_uid
            grouped = ts.search_titles(self.k, "泰勒余项", kind="section", limit=10, flat=False)
            self.assertIn("results", grouped)
            book_entries = [
                r for r in grouped["results"]
                if r.get("book_uid") == self.book_uid or r.get("uid") == self.book_uid
            ]
            self.assertEqual(
                len(book_entries),
                1,
                f"Expected sections of the same book grouped into 1 entry, got: {grouped['results']}",
            )
            # If matched_sections / sections list is present, verify <= 2 sections shown
            entry = book_entries[0]
            secs = entry.get("sections") or entry.get("matched_sections") or entry.get("hits")
            if secs is not None:
                self.assertLessEqual(len(secs), 2)
                self.assertGreaterEqual(len(secs), 1)

            # flat=True returns individual section hits without grouping
            flat = ts.search_titles(self.k, "泰勒余项", kind="section", limit=10, flat=True)
            sec_hits = [r for r in flat["results"] if r.get("book_uid") == self.book_uid]
            self.assertGreaterEqual(
                len(sec_hits),
                2,
                f"Expected multiple flat section hits for Taylor/Remainder, got: {flat['results']}",
            )

    def test_web_listing_search_literal_first_and_semantic_dedup(self):
        with self._patch_e5() as ts:
            ts.embed_titles(self.k)
            g = Graph(self.k, web=True)

            # Query "Taylor" matches "main:Taylor Notes.md" literally AND semantically,
            # and matches "main:泰勒展开.md" ONLY semantically (no literal "Taylor").
            res = g.listing({"q": "Taylor"}, "search")
            ids = res["ids"]
            self.assertIn("main:Taylor Notes.md", ids)
            self.assertIn("main:泰勒展开.md", ids)
            # Literal hit must come before semantic-only hit
            self.assertLess(ids.index("main:Taylor Notes.md"), ids.index("main:泰勒展开.md"))
            # No duplicates
            self.assertEqual(len(ids), len(set(ids)))

            # Raw UID query should bypass semantic search and return literal hit cleanly
            StubE5.calls = 0
            uid_res = g.listing({"q": "main:泰勒展开.md"}, "search")
            self.assertEqual(uid_res["ids"], ["main:泰勒展开.md"])
            self.assertEqual(StubE5.calls, 0)


if __name__ == "__main__":
    unittest.main()
