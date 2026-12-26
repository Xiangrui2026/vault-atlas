"""Offline fuzzy semantic title search engine backed by .private/title_index/."""

import gc
import hashlib
import json
import os
import re
import tempfile
import threading
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

from core import atomic, digest, dump, norm
from search import E5, coverage, lexical

_INDEX_REL = Path(".private") / "title_index"
_CACHE_LOCK = threading.Lock()
_INDEX_CACHE = {}  # home_key -> (mtime_ns, meta_dict, vectors_mmap)
_E5_CACHE = {}  # home_key -> (cfg_sig, E5)

_PURE_NUMBER_RE = re.compile(
    r"^(?:"
    r"(?:§+\s*)?\d+(?:[.\-–—]\d+)*\.?"
    r"|(?:chapter|ch\.?|section|sec\.?|part|unit|module|lecture|lec\.?|appendix|app\.?)"
    r"\s*[0-9ivxlcdm]+(?:[.\-–—][0-9a-z]+)*\.?"
    r"|第\s*[0-9一二三四五六七八九十百千万两]+\s*[章节篇部讲课节回卷册]"
    r"|[（(]?[0-9一二三四五六七八九十ivxlcdm]+[）).、]"
    r"|[ivxlcdm]+\.?"
    r")$",
    re.IGNORECASE,
)

_LEADING_NUM_RE = re.compile(
    r"^(?:§+\s*)?(?:"
    r"(?:chapter|ch\.?|section|sec\.?|part|unit|module|lecture|lec\.?|appendix|app\.?)"
    r"\s*[0-9ivxlcdm]+(?:[.\-–—][0-9a-z]+)*"
    r"|第\s*[0-9一二三四五六七八九十百千万两]+\s*[章节篇部讲课节回卷册]"
    r"|[0-9]+(?:[.\-–—][0-9]+)*"
    r"|[（(][0-9一二三四五六七八九十ivxlcdm]+[）)]"
    r")[\s.:：、\-–—]*",
    re.IGNORECASE,
)

_GENERIC_HEADING_RE = re.compile(
    r"^(?:"
    r"(?:chapter\s+|section\s+|review\s+|selected\s+|additional\s+|further\s+)?"
    r"(?:exercises?|problems?|problem\s+sets?|questions?|homework|drills?)"
    r"|introduction|intro\.?|preface|foreword|prologue|epilogue"
    r"|acknowledg(?:e)?ments?|about\s+the\s+authors?"
    r"|appendix(?:\s+[a-z0-9]+)?|appendices"
    r"|(?:author\s+|subject\s+|name\s+)?index|indices"
    r"|(?:table\s+of\s+|brief\s+)?contents"
    r"|(?:chapter\s+|section\s+)?(?:review|summary|conclusions?|overview|recap)"
    r"|references?|bibliography|further\s+reading|suggested\s+reading"
    r"|glossary|notation|symbols?|list\s+of\s+(?:figures?|tables?|symbols?)"
    r"|(?:answers?|solutions?)(?:\s+to\s+(?:selected\s+)?(?:exercises?|problems?))?"
    r"|cover|front\s+cover|back\s+cover|title\s+page|copyright(?:\s+page)?"
    r"|(?:本章|课后|综合|复习|补充)?(?:习题|练习|练习题|思考题|思考与练习|复习题|复习思考题|自测题|作业)"
    r"|引言|绪论|导言|导论|前言|序|序言|自序|译者序|再版序|目录|总目录|索引|附录(?:\s*[a-z0-9一二三四五六七八九十]+)?"
    r"|(?:主要)?(?:参考文献|参考书目)|版权页|封面|封底|扉页|致谢|后记|鸣谢"
    r"|(?:本章)?小结|内容提要|摘要|符号说明|(?:习题|参考)?答案"
    r")[\s.:：\-–—0-9]*$",
    re.IGNORECASE,
)


def _index_dir(k):
    return k.home / _INDEX_REL


def _index_paths(k):
    d = _index_dir(k)
    return d / "vectors.npy", d / "meta.json"


def _is_noisy_section(title):
    s = re.sub(r"\s+", " ", (title or "").strip())
    if len(s) <= 1:
        return True
    if _PURE_NUMBER_RE.match(s):
        return True
    core = _LEADING_NUM_RE.sub("", s).strip()
    if not core:
        return True
    if _GENERIC_HEADING_RE.match(s) or _GENERIC_HEADING_RE.match(core):
        return True
    return False


def _path_dir(path_str):
    if not path_str:
        return ""
    parent = Path(path_str).parent.as_posix()
    return "" if parent in ("", ".") else parent


def _format_tags(tags_json):
    if not tags_json:
        return ""
    try:
        tags = json.loads(tags_json)
    except Exception:
        return ""
    if not isinstance(tags, list):
        return ""
    return ", ".join(str(t).strip() for t in tags if str(t).strip())


def _build_passage(node_type, title, *, tags="", first_author="", path_dir="", aliases="", book_title=""):
    if node_type == "note":
        parts = [title, tags, path_dir, aliases]
    elif node_type == "source":
        parts = [title, first_author, path_dir, aliases]
    elif node_type == "section":
        parts = [book_title, title, path_dir]
    elif node_type == "item":
        parts = [book_title, title]
    else:
        parts = [title]
    body = " | ".join(p.strip() for p in parts if p and p.strip())
    return "passage: " + body


def _eligible_sql(*, books_only=False, include_refs=False):
    type_clause = (
        "(n.node_type IN ('note','source') OR (n.node_type='item' AND n.status<>'cold'))"
        if books_only
        else "(n.node_type IN ('note','source','section') OR (n.node_type='item' AND n.status<>'cold'))"
    )
    ref_clause = "" if include_refs else " AND n.source_id<>'refs'"
    return type_clause + ref_clause


def _eligible_count(k, *, books_only=False, include_refs=False):
    where = _eligible_sql(books_only=books_only, include_refs=include_refs)
    return int(k.one(f"SELECT count(*) FROM nodes n WHERE {where}")[0])


def _close_mmap(arr):
    if arr is None:
        return
    mm = getattr(arr, "_mmap", None)
    if mm is not None:
        try:
            mm.close()
        except Exception:
            pass


def _drop_cache(home):
    key = str(Path(home).resolve())
    with _CACHE_LOCK:
        entry = _INDEX_CACHE.pop(key, None)
    if entry is not None:
        _close_mmap(entry[2])
        del entry
        gc.collect()


def _get_e5(k):
    cfg = k.cfg.get("e5")
    if not cfg:
        return None
    key = str(k.home.resolve())
    sig = digest(cfg)
    with _CACHE_LOCK:
        cached = _E5_CACHE.get(key)
        if cached and cached[0] == sig:
            return cached[1]
    model = E5(k)
    with _CACHE_LOCK:
        _E5_CACHE[key] = (sig, model)
    return model


def _load_index(k):
    vec_path, meta_path = _index_paths(k)
    if not vec_path.is_file() or not meta_path.is_file():
        return None, None
    key = str(k.home.resolve())
    mtime_ns = meta_path.stat().st_mtime_ns
    with _CACHE_LOCK:
        cached = _INDEX_CACHE.get(key)
        if cached and cached[0] == mtime_ns:
            return cached[1], cached[2]
    import numpy as np

    meta = json.loads(meta_path.read_text("utf-8"))
    vecs = np.load(str(vec_path), mmap_mode="r")
    with _CACHE_LOCK:
        old = _INDEX_CACHE.get(key)
        if old and old[0] != mtime_ns:
            _close_mmap(old[2])
        _INDEX_CACHE[key] = (mtime_ns, meta, vecs)
    return meta, vecs


def _atomic_npy(path, arr):
    import numpy as np

    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, suffix=".tmp", delete=False) as f:
        tmp = Path(f.name)
        try:
            np.save(f, arr)
            f.flush()
            os.fsync(f.fileno())
        except BaseException:
            f.close()
            tmp.unlink(missing_ok=True)
            raise
    try:
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def index_available(k):
    try:
        vec_path, meta_path = _index_paths(k)
        return vec_path.is_file() and meta_path.is_file()
    except Exception:
        return False


def index_stale(k):
    try:
        if not index_available(k):
            return True
        _, meta_path = _index_paths(k)
        meta = json.loads(meta_path.read_text("utf-8"))
        db_path = k.home / "kb.sqlite"
        if db_path.is_file():
            db_mtime = db_path.stat().st_mtime
            ref_mtime = meta.get("db_mtime")
            if ref_mtime is not None:
                if db_mtime > float(ref_mtime) + 1e-3:
                    return True
            elif db_mtime > meta_path.stat().st_mtime + 1e-3:
                return True
        books_only = bool(meta.get("books_only", False))
        include_refs = bool(meta.get("include_refs", False))
        cur_count = _eligible_count(k, books_only=books_only, include_refs=include_refs)
        if "node_count" in meta:
            if cur_count != int(meta["node_count"]):
                return True
        else:
            if cur_count > 0 and len(meta.get("rows", [])) == 0:
                return True
        return False
    except Exception:
        return True


def embed_titles(k, *, books_only=False, include_refs=False, batch_size=64, rebuild=False):
    model = _get_e5(k)
    if model is None:
        raise ValueError("请先配置本地 E5 文件")
    np = model.np

    vec_path, meta_path = _index_paths(k)
    old_map = {}
    old_dim = None
    if not rebuild and vec_path.is_file() and meta_path.is_file():
        try:
            old_meta = json.loads(meta_path.read_text("utf-8"))
            if old_meta.get("model") == model.key:
                old_vecs = np.array(np.load(str(vec_path)), dtype=np.float32, copy=True)
                old_rows = old_meta.get("rows", [])
                if old_vecs.ndim == 2 and len(old_rows) == old_vecs.shape[0]:
                    old_dim = int(old_vecs.shape[1])
                    for i, r in enumerate(old_rows):
                        uid = r.get("uid")
                        tsha = r.get("text_sha")
                        if uid and tsha:
                            old_map[(uid, tsha)] = old_vecs[i]
        except Exception:
            old_map = {}

    aliases_by_uid = defaultdict(list)
    for uid, alias in k.db.execute(
        """SELECT uid, alias_norm FROM node_aliases
        WHERE alias_type NOT IN ('openalex', 'possible_match') AND alias_norm IS NOT NULL"""
    ):
        a = str(alias).strip()
        if a and len(aliases_by_uid[uid]) < 5:
            aliases_by_uid[uid].append(a)

    where = _eligible_sql(books_only=books_only, include_refs=include_refs)
    db_rows = k.db.execute(
        f"""SELECT n.uid, n.book_uid, n.source_id, n.node_type, n.avail, n.status,
            n.title, n.first_author, n.tags_json, n.path,
            n.pdf_start, n.pdf_end, n.page_offset,
            b.title AS book_title, b.path AS book_path
        FROM nodes n
        LEFT JOIN nodes b ON b.uid = n.book_uid
        WHERE {where}
        ORDER BY n.source_id, n.node_type, n.uid"""
    ).fetchall()

    rows_out = []
    reused_slots = {}
    to_embed_indices = []
    to_embed_texts = []
    skipped_noise = 0
    reused = 0

    for r in db_rows:
        node_type = r["node_type"]
        title = r["title"] or ""
        if node_type == "section" and _is_noisy_section(title):
            skipped_noise += 1
            continue
        book_title = r["book_title"] or ""
        raw_path = r["path"] or r["book_path"] or ""
        pdir = _path_dir(raw_path)
        tags = _format_tags(r["tags_json"]) if node_type == "note" else ""
        first_author = (r["first_author"] or "").strip() if node_type == "source" else ""
        aliases = ", ".join(dict.fromkeys(aliases_by_uid.get(r["uid"], ())))
        passage = _build_passage(
            node_type,
            title,
            tags=tags,
            first_author=first_author,
            path_dir=pdir,
            aliases=aliases,
            book_title=book_title,
        )
        text_sha = hashlib.sha256(passage.encode("utf-8")).hexdigest()
        idx = len(rows_out)
        rows_out.append(
            {
                "uid": r["uid"],
                "book_uid": r["book_uid"],
                "source_id": r["source_id"],
                "node_type": node_type,
                "avail": r["avail"],
                "status": r["status"],
                "title": title,
                "book_title": book_title,
                "pdf_start": r["pdf_start"],
                "pdf_end": r["pdf_end"],
                "page_offset": r["page_offset"],
                "text_sha": text_sha,
            }
        )
        cached_vec = old_map.get((r["uid"], text_sha))
        if cached_vec is not None:
            reused_slots[idx] = cached_vec
            reused += 1
        else:
            to_embed_indices.append(idx)
            to_embed_texts.append(passage)

    embedded = len(to_embed_texts)
    new_vecs = None
    if embedded:
        new_vecs = model.vectors(to_embed_texts, batch_size=batch_size, max_length=128)
        dim = int(new_vecs.shape[1])
    elif reused_slots:
        dim = int(next(iter(reused_slots.values())).shape[0])
    elif old_dim:
        dim = old_dim
    else:
        dim = int(model.vectors([], batch_size=batch_size, max_length=128).shape[1])

    total = len(rows_out)
    mat = np.empty((total, dim), dtype=np.float32)
    for idx, vec in reused_slots.items():
        mat[idx] = vec
    if new_vecs is not None:
        for pos, idx in enumerate(to_embed_indices):
            mat[idx] = new_vecs[pos]

    db_path = k.home / "kb.sqlite"
    db_mtime = db_path.stat().st_mtime if db_path.is_file() else 0.0
    meta = {
        "model": model.key,
        "dim": dim,
        "built_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "books_only": bool(books_only),
        "include_refs": bool(include_refs),
        "db_mtime": db_mtime,
        "node_count": len(db_rows),
        "rows": rows_out,
    }

    # Release any open mmap on vectors.npy before replacing on Windows.
    _drop_cache(k.home)
    _atomic_npy(vec_path, mat)
    atomic(meta_path, (dump(meta) + "\n").encode("utf-8"))

    return dict(
        total=total,
        embedded=embedded,
        reused=reused,
        skipped_noise=skipped_noise,
        dim=dim,
        model=model.key,
    )


def vector_hits(
    k,
    query,
    *,
    scopes=None,
    kinds=None,
    limit=30,
    min_sim=0.72,
    no_cold=False,
    no_stubs=False,
):
    q = (query or "").strip()
    if not q or limit <= 0:
        return []
    try:
        meta, vecs = _load_index(k)
        if meta is None or vecs is None or vecs.shape[0] == 0:
            return []
        model = _get_e5(k)
        if model is None or meta.get("model") != model.key:
            return []
        np = model.np
        qv = model.vector("query: " + q)
        if vecs.ndim != 2 or vecs.shape[1] != qv.shape[0]:
            return []
        sims = vecs @ qv
        cand = np.flatnonzero(sims >= float(min_sim))
        if cand.size == 0:
            return []
        order = cand[np.argsort(-sims[cand])]
        rows = meta.get("rows", [])
        scope_set = set(scopes) if scopes is not None else None
        if kinds is None:
            kind_set = None
        elif isinstance(kinds, str):
            kind_set = {kinds}
        else:
            kind_set = set(kinds)
        out = []
        for idx in order.tolist():
            if idx >= len(rows):
                continue
            row = rows[idx]
            if scope_set is not None and row.get("source_id") not in scope_set:
                continue
            if kind_set is not None and row.get("node_type") not in kind_set:
                continue
            if no_cold and row.get("status") == "cold":
                continue
            if no_stubs and row.get("avail") == "stub":
                continue
            out.append((float(sims[idx]), row))
            if len(out) >= limit:
                break
        return out
    except Exception:
        return []


def _lexical_title_hits(k, query, ids, kinds, limit):
    q = query.strip()
    if not q or not ids:
        return []
    slots = ",".join("?" * len(ids))
    kind_sql = ""
    kind_args = ()
    if kinds:
        kslots = ",".join("?" * len(kinds))
        kind_sql = f" AND n.node_type IN ({kslots})"
        kind_args = tuple(kinds)

    exact = "%" + q.replace("!", "!!").replace("%", "!%").replace("_", "!_") + "%"
    q_norm = norm(q)
    exact_norm = "%" + q_norm.replace("!", "!!").replace("%", "!%").replace("_", "!_") + "%"

    ordered = []
    seen = set()

    def _add(uids):
        for u in uids:
            if u not in seen:
                seen.add(u)
                ordered.append(u)

    # 1. Exact and substring title matches on nodes
    like_rows = k.db.execute(
        f"""SELECT n.uid FROM nodes n
        WHERE n.source_id IN ({slots}){kind_sql}
          AND (n.title LIKE ? ESCAPE '!' OR n.norm_title LIKE ? ESCAPE '!')
        ORDER BY (n.title=? COLLATE NOCASE) DESC,
                 (n.norm_title=?) DESC,
                 length(n.title) ASC,
                 n.uid
        LIMIT ?""",
        (*ids, *kind_args, exact, exact_norm, q, q_norm, limit),
    ).fetchall()
    _add(r[0] for r in like_rows)

    # 2. Alias matches on node_aliases
    alias_rows = k.db.execute(
        f"""SELECT DISTINCT n.uid FROM node_aliases a
        JOIN nodes n ON n.uid=a.uid
        WHERE n.source_id IN ({slots}){kind_sql}
          AND a.alias_type<>'possible_match'
          AND a.alias_norm LIKE ? ESCAPE '!'
        ORDER BY (a.alias_norm=?) DESC, n.uid
        LIMIT ?""",
        (*ids, *kind_args, exact_norm, q_norm, limit),
    ).fetchall()
    _add(r[0] for r in alias_rows)

    # 3. FTS BM25 matches (title-weighted)
    try:
        fts_q = lexical(q)
    except ValueError:
        fts_q = None
    if fts_q:
        fts_rows = k.db.execute(
            f"""SELECT f.uid, bm25(search_fts,0,0,10,1,3) AS score
            FROM search_fts f
            JOIN nodes n ON n.uid=f.uid
            WHERE search_fts MATCH ? AND f.source_id IN ({slots}){kind_sql}
            ORDER BY (n.title=? COLLATE NOCASE) DESC,
                     (n.title LIKE ? ESCAPE '!') DESC,
                     score, f.uid
            LIMIT ?""",
            (fts_q, *ids, *kind_args, q, exact, limit),
        ).fetchall()
        _add(r[0] for r in fts_rows)

    return ordered[:limit]


def search_titles(
    k,
    query,
    *,
    scopes=None,
    kind="all",
    limit=10,
    flat=False,
    mode="hybrid",
    min_sim=0.72,
):
    if not 1 <= limit <= 100:
        raise ValueError("limit 应为 1–100")
    q = (query or "").strip()
    if not q:
        raise ValueError("请输入检索词")
    if mode not in ("hybrid", "vector", "bm25"):
        raise ValueError("未知检索模式")
    ids = list(dict.fromkeys(scopes or [*k.sources, "refs"]))
    if set(ids) - set(k.sources) - {"refs"}:
        raise ValueError("未知或停用的源")
    kinds = None if kind == "all" else [kind]
    warnings = coverage(k, ids)
    engines = []

    pool = max(limit * 6, 60)
    vec_ranking = []
    vec_sim = {}
    if mode in ("hybrid", "vector"):
        if index_available(k):
            vhits = vector_hits(k, q, scopes=ids, kinds=kinds, limit=pool, min_sim=min_sim)
            # Only report title_e5 when model/index were actually usable.
            try:
                if _get_e5(k) is not None:
                    engines.append("title_e5")
            except Exception:
                pass
            for sim, row in vhits:
                uid = row["uid"]
                if uid not in vec_sim:
                    vec_sim[uid] = sim
                    vec_ranking.append(uid)
        else:
            warnings.append({"source": "title_index", "warning": "no_title_index"})

    lex_ranking = []
    if mode in ("hybrid", "bm25"):
        engines.append("bm25")
        lex_ranking = _lexical_title_hits(k, q, ids, kinds, pool)

    kappa = k.cfg["kappa"]
    rrf = defaultdict(float)
    for rank, uid in enumerate(vec_ranking, 1):
        rrf[uid] += 1 / (kappa + rank)
    for rank, uid in enumerate(lex_ranking, 1):
        rrf[uid] += 1 / (kappa + rank)

    if not rrf:
        return dict(
            query=q,
            mode=mode,
            engines=engines,
            results=[],
            coverage_warnings=warnings,
        )

    uids = list(rrf.keys())
    uslots = ",".join("?" * len(uids))
    node_map = {}
    for r in k.db.execute(
        f"""SELECT n.*, b.title AS book_title
        FROM nodes n
        LEFT JOIN nodes b ON b.uid=n.book_uid
        WHERE n.uid IN ({uslots})""",
        uids,
    ):
        node_map[r["uid"]] = dict(r)

    items = []
    for uid, base_rrf in rrf.items():
        n = node_map.get(uid)
        if not n:
            continue
        s = k.sources.get(n["source_id"], dict(name="引文", weight=1.0))
        type_boost = 1.1 if n["node_type"] in ("source", "note") else 1.0
        score = s["weight"] * type_boost * base_rrf
        items.append(
            {
                "uid": uid,
                "title": n["title"],
                "type": n["node_type"],
                "source_id": n["source_id"],
                "source": s["name"],
                "status": n["status"],
                "avail": n["avail"],
                "book_uid": n["book_uid"] or (uid if n["node_type"] == "source" else None),
                "book_title": n.get("book_title") or (n["title"] if n["node_type"] == "source" else ""),
                "pdf_start": n["pdf_start"],
                "pdf_end": n["pdf_end"],
                "page_offset": n["page_offset"],
                "score": score,
                "sim": round(vec_sim[uid], 4) if uid in vec_sim else None,
            }
        )

    items.sort(key=lambda r: (-r["score"], r["uid"]))

    if flat:
        results = items[:limit]
    else:
        grouped = {}
        standalone = []
        sections_by_book = defaultdict(list)

        for item in items:
            if item["type"] == "section" and item["book_uid"]:
                sections_by_book[item["book_uid"]].append(item)
            elif item["type"] == "source":
                entry = dict(item)
                entry["sections"] = []
                grouped[item["uid"]] = entry
            else:
                standalone.append(item)

        missing_books = [buid for buid in sections_by_book if buid not in grouped]
        book_rows = {}
        if missing_books:
            bslots = ",".join("?" * len(missing_books))
            for r in k.db.execute(f"SELECT * FROM nodes WHERE uid IN ({bslots})", missing_books):
                book_rows[r["uid"]] = dict(r)

        for buid, secs in sections_by_book.items():
            top_secs = [
                {
                    "uid": sec["uid"],
                    "title": sec["title"],
                    "pdf_start": sec["pdf_start"],
                    "pdf_end": sec["pdf_end"],
                    "page_offset": sec["page_offset"],
                    "score": sec["score"],
                    "sim": sec["sim"],
                }
                for sec in secs[:2]
            ]
            if buid in grouped:
                grouped[buid]["sections"] = top_secs
                if secs[0]["score"] > grouped[buid]["score"]:
                    grouped[buid]["score"] = secs[0]["score"]
                if grouped[buid]["sim"] is None and secs[0]["sim"] is not None:
                    grouped[buid]["sim"] = secs[0]["sim"]
            elif buid in book_rows:
                b = book_rows[buid]
                s = k.sources.get(b["source_id"], dict(name="引文", weight=1.0))
                grouped[buid] = {
                    "uid": buid,
                    "title": b["title"],
                    "type": b["node_type"],
                    "source_id": b["source_id"],
                    "source": s["name"],
                    "status": b["status"],
                    "avail": b["avail"],
                    "book_uid": buid,
                    "book_title": b["title"],
                    "pdf_start": b["pdf_start"],
                    "pdf_end": b["pdf_end"],
                    "page_offset": b["page_offset"],
                    "score": secs[0]["score"],
                    "sim": secs[0]["sim"],
                    "sections": top_secs,
                }
            else:
                standalone.extend(secs[:2])

        combined = [*grouped.values(), *standalone]
        combined.sort(key=lambda r: (-r["score"], r["uid"]))
        results = combined[:limit]

    return dict(
        query=q,
        mode=mode,
        engines=engines,
        results=results,
        coverage_warnings=warnings,
    )
