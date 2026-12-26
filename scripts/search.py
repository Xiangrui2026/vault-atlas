"""Federated BM25 + optional offline E5. Ranking is isolated per trust domain."""

import contextlib
import json
import re
import threading
from collections import defaultdict
from pathlib import Path

from core import digest, norm, sha, terms

from references import DOI

GAMMA = {"verified": 1.15, "hot": 1.05, "warm": 0.95, "cold": 0.90}
SYMBOLS = {
    "∫": ("int", "iint", "iiint"),
    "∂": ("partial",),
    "∇": ("nabla",),
    "∞": ("infty",),
    "∑": ("sum",),
    "∏": ("prod",),
    "√": ("sqrt",),
    "±": ("pm",),
    "→": ("to", "rightarrow"),
    "≤": ("le", "leq"),
    "≥": ("ge", "geq"),
    "≠": ("ne", "neq"),
    "⇌": ("rightleftharpoons",),
    "∈": ("in",),
    "⊂": ("subset",),
    "∆": ("delta",),
}


def symbols(q):
    """Expand only explicit symbols and TeX commands. Preserve the original note verbatim."""
    latex = set(re.findall(r"\\([a-zA-Z]+)", q.casefold()))
    for symbol, commands in SYMBOLS.items():
        if symbol in q or latex.intersection(commands):
            yield symbol
            yield from ("\\" + command for command in commands)


def lexical(q):
    doi = DOI.fullmatch(norm(q).removeprefix("https://doi.org/"))
    if doi:
        return '"' + doi.group() + '"'
    variants = [q, *symbols(q)]
    tokens = list(dict.fromkeys(t for variant in variants for t in terms(variant)))
    if not tokens:
        raise ValueError("请输入检索词")
    longer = [s for s in tokens if not re.fullmatch("[\u3400-\u9fff]", s)]
    return " OR ".join('"' + t + '"' for t in (longer or tokens)[:64])


def coverage(k, ids):
    warnings = []
    for sid in ids:
        s = k.sources.get(sid)
        if s:
            if not s["path"].is_dir() or k.one(
                "SELECT 1 FROM errors WHERE source_id=? AND warning='source_offline'", sid
            ):
                warnings.append({"source": sid, "warning": "source_offline"})
            if not k.one("SELECT 1 FROM nodes WHERE source_id=?", sid):
                warnings.append({"source": sid, "warning": "not_indexed"})
    for (
        sid,
        warning,
        count,
    ) in k.db.execute("""SELECT source_id,json_extract(extra,'$.toc_source'),count(*)
        FROM nodes WHERE node_type='source' AND json_extract(extra,'$.toc_source')='need_manual_toc'
        GROUP BY source_id"""):
        if sid in ids:
            warnings.append(dict(source=sid, warning=warning, count=count))
    for sid, warning, count in k.db.execute("""SELECT source_id,warning,count(*) FROM errors
        WHERE warning NOT LIKE 'link:%' AND warning<>'source_offline' GROUP BY source_id,warning"""):
        if sid in ids:
            warnings.append(dict(source=sid, warning=warning, count=count))
    return warnings


class E5:
    def __init__(self, k):
        import numpy as np
        import onnxruntime
        from tokenizers import Tokenizer

        c = k.cfg["e5"]
        if not c:
            raise ValueError("请先配置本地 E5 文件")
        paths = [(k.home / Path(c[a]).expanduser()).resolve() for a in ("model", "tokenizer")]
        self.np = np
        self.model = onnxruntime.InferenceSession(str(paths[0]), providers=["CPUExecutionProvider"])
        self.tokenizer = Tokenizer.from_file(str(paths[1]))
        self.tokenizer.enable_truncation(max_length=512)
        self.tokenizer.enable_padding(
            pad_id=self.tokenizer.token_to_id("<pad>") or 0, pad_token="<pad>"
        )
        self.key = digest([sha(p) for p in paths])
        self._lock = threading.Lock()
        self._dim = None

    def vector(self, text):
        np = self.np
        with getattr(self, "_lock", None) or contextlib.nullcontext():
            t = self.tokenizer.encode(text)
        arrays = {
            "input_ids": [t.ids],
            "attention_mask": [t.attention_mask],
            "token_type_ids": [t.type_ids],
        }
        out = self.model.run(
            None, {x.name: np.asarray(arrays[x.name], dtype=np.int64) for x in self.model.get_inputs()}
        )[0]
        if out.ndim == 3:
            mask = np.asarray([t.attention_mask], dtype=np.float32)[..., None]
            out = (out * mask).sum(axis=1) / np.maximum(mask.sum(axis=1), 1e-9)
        v = out[0].astype(np.float32)
        self._dim = int(v.shape[0])
        return v / max(float(np.linalg.norm(v)), 1e-9)

    def vectors(self, texts, batch_size=64, max_length=128):
        np = self.np
        items = list(texts)
        if not items:
            dim = getattr(self, "_dim", None)
            if dim is None:
                shape = self.model.get_outputs()[0].shape
                dim = int(shape[-1]) if shape and isinstance(shape[-1], int) else int(self.vector("passage: ").shape[0])
                self._dim = dim
            return np.zeros((0, dim), dtype=np.float32)
        pad_id = self.tokenizer.token_to_id("<pad>") or 0
        input_names = [x.name for x in self.model.get_inputs()]
        out_batches = []
        step = max(1, int(batch_size))
        lock = getattr(self, "_lock", None) or contextlib.nullcontext()
        for i in range(0, len(items), step):
            batch = items[i : i + step]
            with lock:
                self.tokenizer.enable_truncation(max_length=max_length)
                self.tokenizer.enable_padding(pad_id=pad_id, pad_token="<pad>")
                try:
                    encs = self.tokenizer.encode_batch(batch)
                finally:
                    self.tokenizer.enable_truncation(max_length=512)
                    self.tokenizer.enable_padding(pad_id=pad_id, pad_token="<pad>")
            arrays = {
                "input_ids": [e.ids for e in encs],
                "attention_mask": [e.attention_mask for e in encs],
                "token_type_ids": [e.type_ids for e in encs],
            }
            out = self.model.run(
                None, {name: np.asarray(arrays[name], dtype=np.int64) for name in input_names}
            )[0]
            if out.ndim == 3:
                mask = np.asarray(arrays["attention_mask"], dtype=np.float32)[..., None]
                out = (out * mask).sum(axis=1) / np.maximum(mask.sum(axis=1), 1e-9)
            vecs = out.astype(np.float32)
            norms = np.linalg.norm(vecs, axis=1, keepdims=True)
            out_batches.append(vecs / np.maximum(norms, 1e-9))
        mat = np.vstack(out_batches).astype(np.float32, copy=False)
        self._dim = int(mat.shape[1])
        return mat


def chunk_text(body, max_chars=900, overlap=150):
    text = (body or "").strip()
    if not text:
        return [""]
    step = max(1, max_chars - overlap)
    parts = []
    for para in (p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()):
        if len(para) <= max_chars:
            parts.append(para)
        else:
            for i in range(0, len(para), step):
                parts.append(para[i : i + max_chars])
                if i + max_chars >= len(para):
                    break
    chunks = []
    cur = ""
    for part in parts:
        if not cur:
            cur = part
        elif len(cur) + 2 + len(part) <= max_chars:
            cur = cur + "\n\n" + part
        else:
            chunks.append(cur)
            cur = part
    if cur:
        chunks.append(cur)
    return chunks or [""]


def embed(k):
    model = E5(k)
    np = model.np
    n = 0
    total_chunks = 0
    rows = k.db.execute(
        """SELECT d.id,d.title,d.body FROM docs d JOIN nodes n USING(uid)
        WHERE (n.node_type='note' OR (n.node_type='item' AND n.status<>'cold'))
        AND (
            d.model IS NULL OR d.model<>?
            OR NOT EXISTS (SELECT 1 FROM doc_chunks c WHERE c.doc_id=d.id AND c.model=?)
        )""",
        (model.key, model.key),
    ).fetchall()
    for row in rows:
        chunks = chunk_text(row["body"])
        k.db.execute("DELETE FROM doc_chunks WHERE doc_id=?", (row["id"],))
        vecs = []
        for idx, ch in enumerate(chunks):
            text = "passage: " + row["title"] + ("\n" + ch if ch else "")
            v = model.vector(text)
            vecs.append(v)
            k.db.execute(
                "INSERT INTO doc_chunks(doc_id,chunk_index,snippet,vector,model) VALUES(?,?,?,?,?)",
                (row["id"], idx, ch, v.tobytes(), model.key),
            )
        doc_vec = np.mean(vecs, axis=0).astype(np.float32)
        doc_vec = doc_vec / max(float(np.linalg.norm(doc_vec)), 1e-9)
        k.db.execute(
            "UPDATE docs SET vector=?,model=? WHERE id=?",
            (doc_vec.tobytes(), model.key, row["id"]),
        )
        n += 1
        total_chunks += len(chunks)
    return dict(embedded=n, chunks=total_chunks)


def search(k, q, scopes=None, limit=6, mode="hybrid"):
    if not 1 <= limit <= 100:
        raise ValueError("k 应为 1–100")
    ids = list(dict.fromkeys(scopes or [*k.sources, "refs"]))
    if set(ids) - set(k.sources) - {"refs"}:
        raise ValueError("未知或停用的源")
    warnings = coverage(k, ids)
    query = lexical(q)
    model = None
    if mode == "hybrid" and k.cfg.get("e5"):
        model = E5(k)
        v = model.vector("query: " + q)
    result = dict(
        main=[], external=[], pdf=[], coverage_warnings=warnings, active=ids, engines=["bm25"]
    )
    if model:
        result["engines"].append("e5")
    title_mod = None
    use_title_e5 = False
    if mode == "hybrid" and model is not None:
        try:
            import title_search as _title_search

            if _title_search.index_available(k):
                title_mod = _title_search
                use_title_e5 = True
        except Exception:
            title_mod = None
            use_title_e5 = False
    title_used = False
    groups = defaultdict(list)
    for sid in ids:
        trust = k.sources[sid]["trust"] if sid != "refs" else "source"
        groups[{"primary": "main", "external": "external", "source": "pdf"}[trust]].append(sid)
    kappa = k.cfg["kappa"]
    for group, active in groups.items():
        slots = ",".join("?" * len(active))
        # FTS rank is negative BM25. Phrase hits and title matches share the same engine.
        exact = "%" + q.strip().replace("!", "!!").replace("%", "!%").replace("_", "!_") + "%"
        hits = k.db.execute(
            f"""SELECT f.uid,bm25(search_fts,0,0,6,1,2) AS score FROM search_fts f
             JOIN nodes n ON n.uid=f.uid WHERE search_fts MATCH ? AND f.source_id IN ({slots})
             ORDER BY (n.title=? COLLATE NOCASE OR coalesce(n.doi,'')=? COLLATE NOCASE) DESC,
             (n.title LIKE ? ESCAPE '!') DESC,score,f.uid LIMIT ?""",
            (query, *active, q.strip(), q.strip(), exact, 3 * limit),
        ).fetchall()
        bm25_ranking = [r[0] for r in hits]
        content_ranking = []
        best_chunk = {}
        if model:
            rows = k.db.execute(
                f"""SELECT n.uid,c.snippet,c.vector FROM doc_chunks c
                    JOIN docs d ON d.id=c.doc_id JOIN nodes n ON n.uid=d.uid
                    WHERE c.model=? AND n.source_id IN ({slots})""",
                (model.key, *active),
            ).fetchall()
            if rows:
                mat = model.np.vstack(
                    [model.np.frombuffer(r[2], dtype=model.np.float32) for r in rows]
                )
                sims = mat @ v
                best_score = {}
                for (uid, snip, _), sc in zip(rows, sims.tolist()):
                    if uid not in best_score or sc > best_score[uid]:
                        best_score[uid] = sc
                        best_chunk[uid] = snip
                vec = [(sc, uid) for uid, sc in best_score.items()]
                content_ranking = [u for _, u in sorted(vec, reverse=True)[: 3 * limit]]
            else:
                warnings.append(dict(source=group, warning="no_embeddings"))
        title_ranking = []
        if use_title_e5 and title_mod is not None:
            try:
                thits = title_mod.vector_hits(k, q, scopes=active, limit=3 * limit)
                title_ranking = [row["uid"] for _, row in thits]
                title_used = True
            except Exception:
                title_ranking = []
        bm25_rrf = {uid: 1 / (kappa + rank) for rank, uid in enumerate(bm25_ranking, 1)}
        content_rrf = {uid: 1 / (kappa + rank) for rank, uid in enumerate(content_ranking, 1)}
        title_rrf = {uid: 1 / (kappa + rank) for rank, uid in enumerate(title_ranking, 1)}
        scores = {}
        for uid in set(bm25_rrf) | set(content_rrf) | set(title_rrf):
            b_score = bm25_rrf.get(uid, 0.0)
            if uid in content_rrf:
                # Nodes with actual content use content as primary and title only as fallback.
                sem_score = max(content_rrf[uid], 0.85 * title_rrf.get(uid, 0.0))
            else:
                # Cold nodes (no doc_chunks hit) rely on title vector + BM25.
                sem_score = title_rrf.get(uid, 0.0)
            scores[uid] = b_score + sem_score
        out = []
        for uid, rrf in scores.items():
            row = k.one("SELECT * FROM nodes WHERE uid=?", uid)
            if not row:
                continue
            n = dict(row)
            s = k.sources.get(n["source_id"], dict(name="引文", weight=1))
            doc_row = k.one("SELECT body FROM docs WHERE uid=?", uid)
            body = doc_row[0] if doc_row and doc_row[0] else ""
            body_norm = norm(body)
            pos = next((p for t in (q, *symbols(q)) if (p := body_norm.find(norm(t))) >= 0), -1)
            if pos >= 0:
                i = max(0, pos - 60)
                snippet = body[i : i + 200]
            elif best_chunk.get(uid):
                snippet = best_chunk[uid][:200]
            else:
                snippet = body[:200]
            meta = json.loads(n["extra"])
            out.append(
                dict(
                    uid=uid,
                    title=n["title"],
                    source=s["name"],
                    read_only=True,
                    type=n["node_type"],
                    status=n["status"],
                    avail=n["avail"],
                    book_uid=n["book_uid"] or (uid if n["pdf_end"] else None),
                    pdf_page=n["pdf_start"],
                    pdf_end=n["pdf_end"],
                    page_offset=n["page_offset"],
                    doi=n["doi"],
                    toc_source=meta.get("toc_source"),
                    attachments=meta.get("pdfs"),
                    hit_count=n["hit_count"],
                    snippet=snippet,
                    score=s["weight"] * GAMMA[n["status"]] * rrf,
                )
            )
        result[group] = sorted(out, key=lambda r: (-r["score"], r["uid"]))[:limit]
    if title_used:
        result["engines"].append("title_e5")
    return result
