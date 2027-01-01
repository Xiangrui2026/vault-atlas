"""General-purpose narrowed direct-PDF locator for cold books, lectures, and papers.

Locates specific concepts, definitions, theorems, equations, or methods inside cold PDFs
without building a heavy full-text OCR index. Automatically downranks TOC/index/reference pages
and maps each hit to its containing section and calibrated printed page.
"""

import re
from pathlib import Path

import books
import pymupdf

_TOC_NOISE_RE = re.compile(
    r"(?:^|\n)\s*(?:contents|table of contents|目录|目\s*录|references|bibliography|参考文献|index|索\s*引)\b",
    re.I,
)
_DOTTED_LEADER_RE = re.compile(r"\.{4,}\s*\d+")
_EXERCISE_RANGE_RE = re.compile(r"\b(?:problems?|exercises?)\s+\d+\s*[-–—]\s*\d+|习题\s*\d+", re.I)
_STATEMENT_BOOST_RE = re.compile(
    r"(?:^|\n)\s*(?:theorem|lemma|proposition|corollary|definition|example|remark|law|equation|principle|method|定理|引理|命题|推论|定义|例\s*\d|定律|方程|原理|机理|方法)\b",
    re.I,
)


def _extract_terms(query: str) -> list[str]:
    """Split query into compact hard-concept tokens preserving formulas and bilingual phrases."""
    raw = query.strip()
    if not raw:
        return []
    # Keep quoted phrases intact, then split remaining by whitespace / punctuation
    terms: list[str] = []
    seen: set[str] = set()
    for m in re.finditer(r'"([^"]+)"|([^\s,，;；]+)', raw):
        tok = (m.group(1) or m.group(2) or "").strip()
        if not tok:
            continue
        low = tok.lower()
        if len(low) == 1 and low.isascii() and not low.isdigit():
            continue
        if low not in seen:
            seen.add(low)
            terms.append(tok)
    return terms


def _candidate_books(k, book_uid: str | None, shelf: str | None, source: str | None, max_books: int) -> list[dict]:
    if book_uid:
        n, p = books.book(k, book_uid, verify=False)
        return [{"node": n, "path": p}]
    clauses = ["node_type='source'", "avail='local'", "pdf_end IS NOT NULL"]
    params: list = []
    if source:
        clauses.append("source_id=?")
        params.append(source)
    else:
        clauses.append("source_id IN ('icloud','lectures','zotero')")
    if shelf:
        clauses.append("(lower(replace(coalesce(path,''),'\\','/')) LIKE ? OR lower(title) LIKE ?)")
        pat = f"%{shelf.strip().lower().replace(chr(92), '/')}%"
        params.extend([pat, pat])
    sql = f"SELECT uid FROM nodes WHERE {' AND '.join(clauses)} ORDER BY hit_count DESC, updated_at DESC LIMIT ?"
    params.append(max(1, min(max_books, 30)))
    out = []
    for (uid,) in k.db.execute(sql, params):
        try:
            n, p = books.book(k, uid, verify=False)
            if p.is_file():
                out.append({"node": n, "path": p})
        except Exception:
            continue
    return out


def _score_page(text: str, query_low: str, terms_low: list[str]) -> tuple[float, str, str, list[str], list[str]]:
    """Return (score, match_type, snippet, matched_terms, missing_terms)."""
    if not text or not text.strip():
        return 0.0, "none", "", [], list(terms_low)
    low = text.lower()
    matched = [t for t in terms_low if t in low]
    if not matched:
        return 0.0, "none", "", [], list(terms_low)
    missing = [t for t in terms_low if t not in low]

    coverage = len(matched) / max(1, len(terms_low))
    exact_phrase = query_low in low and len(terms_low) > 1

    # Local-window concentration: find best 5-line window
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    best_win_hits = 0
    best_win_text = ""
    win_size = 5
    for idx in range(max(1, len(lines) - win_size + 1)):
        chunk = " ".join(lines[idx : idx + win_size])
        clow = chunk.lower()
        hits = sum(1 for t in terms_low if t in clow)
        if hits > best_win_hits:
            best_win_hits = hits
            best_win_text = chunk
            if hits == len(terms_low):
                break
    local_cov = best_win_hits / max(1, len(terms_low))

    score = coverage * 5.0 + local_cov * 4.0 + (2.5 if exact_phrase else 0.0)
    if _STATEMENT_BOOST_RE.search(best_win_text or text[:1200]):
        score += 1.2

    # Downrank TOC, index, reference, and pure exercise-range pages
    if _TOC_NOISE_RE.search(text[:500]) or len(_DOTTED_LEADER_RE.findall(text)) >= 4:
        score *= 0.25
    elif _EXERCISE_RANGE_RE.search(best_win_text):
        score *= 0.65

    if exact_phrase or (coverage == 1.0 and local_cov >= 0.8 and score >= 7.0):
        match_type = "exact_hit"
    elif coverage >= 0.75 and local_cov >= 0.5:
        match_type = "near_exact"
    else:
        match_type = "nearby"

    snippet = (best_win_text or " ".join(lines[:4]))[:260]
    return round(score, 3), match_type, snippet, matched, missing


def locate(
    k,
    query: str,
    book_uid: str | None = None,
    shelf: str | None = None,
    source: str | None = None,
    limit: int = 8,
    max_books: int = 12,
) -> dict:
    """Narrowed direct-PDF page locator for any concept, theorem, equation, or method."""
    terms = _extract_terms(query)
    if not terms:
        raise ValueError("查询词不能为空")
    terms_low = [t.lower() for t in terms]
    query_low = query.strip().lower()

    cands = _candidate_books(k, book_uid, shelf, source, max_books)
    hits: list[dict] = []
    scanned_books = 0
    scanned_pages = 0
    unreadable: list[dict] = []
    image_only_books: list[dict] = []

    for c in cands:
        n = c["node"]
        p = c["path"]
        uid = n["uid"]
        try:
            doc = pymupdf.open(str(p))
        except Exception as exc:
            unreadable.append({"book_uid": uid, "error": str(exc)})
            continue
        scanned_books += 1
        text_pages = 0
        try:
            for idx in range(len(doc)):
                scanned_pages += 1
                txt = doc[idx].get_text("text")
                if len(txt.strip()) >= 20:
                    text_pages += 1
                score, mtype, snippet, matched, missing = _score_page(txt, query_low, terms_low)
                if score <= 0:
                    continue
                pdf_page = idx + 1
                sec = k.one(
                    """SELECT uid, title FROM nodes
                       WHERE book_uid=? AND node_type='section'
                         AND pdf_start<=? AND pdf_end>=?
                       ORDER BY pdf_start DESC, pdf_end, json_extract(extra,'$.level') DESC
                       LIMIT 1""",
                    uid,
                    pdf_page,
                    pdf_page,
                )
                hits.append(
                    {
                        "book_uid": uid,
                        "book_title": n["title"],
                        "section_uid": sec["uid"] if sec else None,
                        "section_title": sec["title"] if sec else None,
                        "pdf_page": pdf_page,
                        "printed_page": books.printed(n, pdf_page),
                        "match_type": mtype,
                        "score": score,
                        "matched_terms": matched,
                        "missing_terms": missing,
                        "snippet": snippet,
                    }
                )
        finally:
            if len(doc) > 0 and text_pages == 0:
                image_only_books.append({"book_uid": uid, "book_title": n["title"], "pages": len(doc)})
            doc.close()

    hits.sort(key=lambda x: (-x["score"], x["book_uid"], x["pdf_page"]))
    return {
        "query": query,
        "terms": terms,
        "scope": {"book": book_uid, "shelf": shelf, "source": source},
        "scanned_books": scanned_books,
        "scanned_pages": scanned_pages,
        "image_only_books": image_only_books,
        "unreadable_books": unreadable,
        "total_hits": len(hits),
        "hits": hits[: max(1, limit)],
    }
