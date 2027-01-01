"""On-demand Semantic Scholar citation context (cached in kb.sqlite) and OpenAlex similar papers."""

import json
import os
import re
import sqlite3
from datetime import datetime, timezone
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen

S2_API = "https://api.semanticscholar.org/graph/v1/paper"
S2_REF_FIELDS = (
    "contexts,intents,isInfluential,"
    "citedPaper.paperId,citedPaper.title,citedPaper.year,citedPaper.authors,"
    "citedPaper.externalIds,citedPaper.citationCount,citedPaper.venue"
)
S2_CIT_FIELDS = (
    "contexts,intents,isInfluential,"
    "citingPaper.paperId,citingPaper.title,citingPaper.year,citingPaper.authors,"
    "citingPaper.externalIds,citingPaper.citationCount,citingPaper.venue"
)
OA_API = "https://api.openalex.org/works"
OA_ITEM_SELECT = (
    "id,doi,title,publication_year,cited_by_count,authorships,primary_location,open_access"
)
USER_AGENT = "VaultAtlas/1.0"
HTTP_TIMEOUT = 12

CACHE_DDL = """
CREATE TABLE IF NOT EXISTS citation_contexts (
    doi TEXT PRIMARY KEY,
    payload_json TEXT NOT NULL,
    fetched_at TEXT NOT NULL,
    source TEXT NOT NULL DEFAULT 's2_public'
)
"""


def normalize_doi(raw):
    """Normalize a DOI string to bare lowercase form, or return None."""
    if not raw or not isinstance(raw, str):
        return None
    s = raw.strip()
    s = re.sub(r"^https?://(?:dx\.)?doi\.org/", "", s, flags=re.I)
    s = re.sub(r"^doi:\s*", "", s, flags=re.I)
    s = s.strip().lower()
    return s or None


def normalize_openalex_id(raw):
    """Extract canonical uppercase OpenAlex work ID (W...), or return None."""
    if not raw or not isinstance(raw, str):
        return None
    m = re.fullmatch(r"(?:https?://openalex\.org/)?(W\d+)", raw.strip(), flags=re.I)
    return m.group(1).upper() if m else None


def _clean_text(text):
    if not text or not isinstance(text, str):
        return ""
    return re.sub(r"\s+", " ", text).strip()


def _resolve_node(k, uid):
    """Fetch node row, following Zotero child attachment parent if present."""
    row = k.one(
        "SELECT uid, source_id, node_type, title, doi, year, extra FROM nodes WHERE uid=?",
        uid,
    )
    if not row:
        raise KeyError(uid)
    node = dict(row)
    extra = json.loads(node.get("extra") or "{}")
    parent = extra.get("parent")
    if parent and node.get("source_id") == "zotero":
        prow = k.one(
            "SELECT uid, source_id, node_type, title, doi, year, extra FROM nodes WHERE uid=?",
            parent,
        )
        if prow:
            node = dict(prow)
            extra = json.loads(node.get("extra") or "{}")
    node["_extra"] = extra
    return node


def _extract_doi(k, node):
    extra = node.get("_extra") or {}
    candidates = [
        node.get("doi"),
        extra.get("doi"),
        (extra.get("shared_ids") or {}).get("doi"),
    ]
    for raw in candidates:
        d = normalize_doi(raw)
        if d:
            return d
    alias = k.one(
        "SELECT alias_norm FROM node_aliases WHERE uid=? AND alias_type='doi' LIMIT 1",
        node["uid"],
    )
    if alias:
        return normalize_doi(alias[0])
    return None


def _extract_openalex_id(k, node):
    alias = k.one(
        "SELECT alias_norm FROM node_aliases WHERE uid=? AND alias_type='openalex' LIMIT 1",
        node["uid"],
    )
    if alias:
        return normalize_openalex_id(alias[0])
    extra = node.get("_extra") or {}
    return normalize_openalex_id(extra.get("openalex") or extra.get("openalex_id"))


def _get_s2_api_key(k):
    env_key = (os.environ.get("S2_API_KEY") or "").strip()
    if env_key:
        return env_key
    try:
        row = k.one("SELECT value FROM settings WHERE key='s2_api_key'")
    except sqlite3.OperationalError:
        return ""
    if not row or not row[0]:
        return ""
    val = str(row[0]).strip()
    if val.startswith('"') and val.endswith('"'):
        try:
            val = json.loads(val)
        except ValueError:
            pass
    return str(val or "").strip()


def _http_get_json(url, headers=None, timeout=HTTP_TIMEOUT):
    req_headers = {"Accept": "application/json", "User-Agent": USER_AGENT}
    if headers:
        req_headers.update(headers)
    req = Request(url, headers=req_headers)
    with urlopen(req, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8", errors="replace")
        return json.loads(raw)


def _lookup_local_by_dois(k, dois):
    """Map normalized lowercase DOI -> local uid (preferring zotero & local)."""
    clean = sorted({d for d in dois if d})
    if not clean:
        return {}
    result = {}
    placeholders = ",".join("?" for _ in clean)
    for uid, doi in k.db.execute(
        f"""SELECT uid, doi FROM nodes
            WHERE doi IS NOT NULL
              AND (source_id='zotero' OR avail='local')
              AND lower(doi) IN ({placeholders})
            ORDER BY (source_id='zotero') DESC, (avail='local') DESC, uid""",
        clean,
    ):
        nd = normalize_doi(doi)
        if nd and nd not in result:
            result[nd] = uid
    for uid, alias in k.db.execute(
        f"""SELECT a.uid, a.alias_norm
            FROM node_aliases a
            JOIN nodes n ON n.uid = a.uid
            WHERE a.alias_type='doi'
              AND (n.source_id='zotero' OR n.avail='local')
              AND lower(a.alias_norm) IN ({placeholders})
            ORDER BY (n.source_id='zotero') DESC, (n.avail='local') DESC, a.uid""",
        clean,
    ):
        nd = normalize_doi(alias)
        if nd and nd not in result:
            result[nd] = uid
    return result


def _lookup_local_by_openalex(k, oa_ids):
    """Map canonical uppercase OpenAlex ID -> local uid."""
    clean = sorted({x for x in oa_ids if x})
    if not clean:
        return {}
    lower_vals = [x.lower() for x in clean]
    all_vals = list(dict.fromkeys(clean + lower_vals))
    placeholders = ",".join("?" for _ in all_vals)
    result = {}
    for uid, alias in k.db.execute(
        f"""SELECT a.uid, a.alias_norm
            FROM node_aliases a
            JOIN nodes n ON n.uid = a.uid
            WHERE a.alias_type='openalex'
              AND (n.source_id='zotero' OR n.avail='local')
              AND a.alias_norm IN ({placeholders})
            ORDER BY (n.source_id='zotero') DESC, (n.avail='local') DESC, a.uid""",
        all_vals,
    ):
        wid = normalize_openalex_id(alias)
        if wid and wid not in result:
            result[wid] = uid
    return result


def _annotate_doi_items(k, items):
    dois = [normalize_doi(it.get("doi")) for it in items]
    local_map = _lookup_local_by_dois(k, dois)
    annotated = []
    for it in items:
        d = normalize_doi(it.get("doi"))
        local_uid = local_map.get(d) if d else None
        annotated.append(
            {
                **it,
                "in_library": bool(local_uid),
                "local_uid": local_uid,
            }
        )
    return annotated


def _normalize_s2_entry(entry, paper_key):
    paper = entry.get(paper_key) or {}
    if not isinstance(paper, dict):
        return None
    title = _clean_text(paper.get("title"))
    paper_id = (paper.get("paperId") or "").strip()
    ext = paper.get("externalIds") or {}
    doi = normalize_doi(ext.get("DOI") or ext.get("doi"))
    if not title and not doi and not paper_id:
        return None
    title = title or doi or paper_id

    year = paper.get("year")
    if isinstance(year, bool) or not isinstance(year, int):
        try:
            year = int(year) if year is not None else None
        except (TypeError, ValueError):
            year = None

    authors = []
    for a in paper.get("authors") or []:
        if isinstance(a, dict):
            name = _clean_text(a.get("name"))
            if name:
                authors.append(name)
        if len(authors) >= 3:
            break

    venue = _clean_text(paper.get("venue")) or None
    try:
        cited_by = int(paper.get("citationCount") or 0)
    except (TypeError, ValueError):
        cited_by = 0

    is_influential = bool(entry.get("isInfluential"))

    intents = []
    seen_intents = set()
    for intent in entry.get("intents") or []:
        iv = _clean_text(str(intent)).lower()
        if iv and iv not in seen_intents:
            seen_intents.add(iv)
            intents.append(iv)

    contexts = []
    for ctx in entry.get("contexts") or []:
        cv = _clean_text(ctx)
        if cv:
            contexts.append(cv)
        if len(contexts) >= 3:
            break

    if doi:
        url = f"https://doi.org/{doi}"
    elif paper_id:
        url = f"https://www.semanticscholar.org/paper/{paper_id}"
    else:
        url = None

    return {
        "title": title,
        "year": year,
        "authors": authors,
        "venue": venue,
        "doi": doi,
        "cited_by": cited_by,
        "is_influential": is_influential,
        "intents": intents,
        "contexts": contexts,
        "url": url,
        "in_library": False,
        "local_uid": None,
    }


def _sort_s2_items(items):
    return sorted(
        items,
        key=lambda x: (
            1 if x.get("is_influential") else 0,
            len(x.get("contexts") or ()),
            int(x.get("cited_by") or 0),
        ),
        reverse=True,
    )


def _read_cache(k, doi):
    try:
        row = k.one(
            "SELECT payload_json, fetched_at, source FROM citation_contexts WHERE doi=?",
            doi,
        )
    except sqlite3.OperationalError:
        return None
    if not row:
        return None
    try:
        payload = json.loads(row[0])
    except ValueError:
        return None
    return payload, row[1], row[2]


def save_citation_context(k, doi, references, citations, fetched_at, source):
    """Persist normalized citation context payload into kb.sqlite."""
    k.db.execute(CACHE_DDL)
    raw_refs = [{**r, "in_library": False, "local_uid": None} for r in references]
    raw_cits = [{**c, "in_library": False, "local_uid": None} for c in citations]
    payload = json.dumps(
        {"references": raw_refs, "citations": raw_cits},
        ensure_ascii=False,
        separators=(",", ":"),
    )
    k.db.execute(
        """INSERT OR REPLACE INTO citation_contexts(doi, payload_json, fetched_at, source)
           VALUES (?, ?, ?, ?)""",
        (doi, payload, fetched_at, source),
    )


def fetch_citation_context(k, uid, force=False, allow_write=True):
    """Fetch (or load cached) Semantic Scholar citation contexts for a local node."""
    node = _resolve_node(k, uid)
    doi = _extract_doi(k, node)
    if not doi:
        return {
            "ok": False,
            "no_doi": True,
            "error": "该论文缺少 DOI，无法查询 Semantic Scholar 引用上下文",
            "references": [],
            "citations": [],
        }

    if not force:
        cached = _read_cache(k, doi)
        if cached is not None:
            payload, fetched_at, source = cached
            refs = _annotate_doi_items(k, payload.get("references") or [])
            cits = _annotate_doi_items(k, payload.get("citations") or [])
            return {
                "ok": True,
                "cached": True,
                "source": source,
                "fetched_at": fetched_at,
                "doi": doi,
                "references": refs,
                "citations": cits,
            }

    api_key = _get_s2_api_key(k)
    headers = {"x-api-key": api_key} if api_key else {}
    source = "s2_key" if api_key else "s2_public"

    enc_doi = quote(doi, safe="")
    ref_url = f"{S2_API}/DOI:{enc_doi}/references?fields={S2_REF_FIELDS}&limit=40"
    cit_url = f"{S2_API}/DOI:{enc_doi}/citations?fields={S2_CIT_FIELDS}&limit=40"

    try:
        ref_data = _http_get_json(ref_url, headers=headers, timeout=HTTP_TIMEOUT)
        cit_data = _http_get_json(cit_url, headers=headers, timeout=HTTP_TIMEOUT)
    except HTTPError as e:
        if e.code == 429:
            return {
                "ok": False,
                "rate_limited": True,
                "error": "Semantic Scholar 公共接口当前限流（429），请 1–2 分钟后再试；若已申请 S2_API_KEY 可配置提速。",
                "references": [],
                "citations": [],
            }
        if e.code == 404:
            return {
                "ok": False,
                "not_found": True,
                "error": "Semantic Scholar 暂未收录该 DOI",
                "references": [],
                "citations": [],
            }
        return {
            "ok": False,
            "error": f"Semantic Scholar 查询失败（HTTP {e.code}）",
            "references": [],
            "citations": [],
        }
    except (URLError, TimeoutError, OSError, ValueError) as e:
        return {
            "ok": False,
            "error": f"Semantic Scholar 网络请求失败（{type(e).__name__}）",
            "references": [],
            "citations": [],
        }

    refs = _sort_s2_items(
        [
            item
            for item in (
                _normalize_s2_entry(entry, "citedPaper")
                for entry in (ref_data.get("data") or [])
            )
            if item is not None
        ]
    )
    cits = _sort_s2_items(
        [
            item
            for item in (
                _normalize_s2_entry(entry, "citingPaper")
                for entry in (cit_data.get("data") or [])
            )
            if item is not None
        ]
    )
    fetched_at = datetime.now(timezone.utc).isoformat(timespec="seconds")

    if allow_write:
        save_citation_context(k, doi, refs, cits, fetched_at, source)
        k.db.commit()

    refs = _annotate_doi_items(k, refs)
    cits = _annotate_doi_items(k, cits)

    return {
        "ok": True,
        "cached": False,
        "source": source,
        "fetched_at": fetched_at,
        "doi": doi,
        "references": refs,
        "citations": cits,
    }


def _oa_headers_and_params():
    headers = {"Accept": "application/json", "User-Agent": USER_AGENT}
    token = (os.environ.get("OPENALEX_API_KEY") or "").strip()
    if token:
        headers["Authorization"] = f"Bearer {token}"
    params = {}
    mailto = (os.environ.get("OPENALEX_MAILTO") or "").strip()
    if mailto:
        headers["User-Agent"] = f"{USER_AGENT} (mailto:{mailto})"
        params["mailto"] = mailto
    return headers, params


def _oa_url(path, params):
    q = urlencode(params, safe=":|,")
    return f"{OA_API}{path}?{q}" if q else f"{OA_API}{path}"


def _normalize_oa_work(work):
    oa_id = normalize_openalex_id(work.get("id"))
    if not oa_id:
        return None
    doi = normalize_doi(work.get("doi"))
    title = _clean_text(work.get("title") or work.get("display_name")) or oa_id

    year = work.get("publication_year")
    if isinstance(year, bool) or not isinstance(year, int):
        try:
            year = int(year) if year is not None else None
        except (TypeError, ValueError):
            year = None

    authors = []
    for auth in work.get("authorships") or []:
        if isinstance(auth, dict):
            name = _clean_text((auth.get("author") or {}).get("display_name"))
            if name:
                authors.append(name)
        if len(authors) >= 3:
            break

    primary_loc = work.get("primary_location") or {}
    source_obj = primary_loc.get("source") or {}
    venue = _clean_text(source_obj.get("display_name")) or None

    try:
        cited_by = int(work.get("cited_by_count") or 0)
    except (TypeError, ValueError):
        cited_by = 0

    url = f"https://doi.org/{doi}" if doi else f"https://openalex.org/{oa_id}"
    oa_info = work.get("open_access") or {}
    oa_url = oa_info.get("oa_url") or primary_loc.get("pdf_url") or None

    return {
        "openalex_id": oa_id,
        "doi": doi,
        "title": title,
        "year": year,
        "authors": authors,
        "venue": venue,
        "cited_by": cited_by,
        "url": url,
        "oa_url": oa_url,
        "in_library": False,
        "local_uid": None,
    }


def _register_for_queue(center, items):
    """Register OpenAlex similar papers in discovery._seen so POST /api/queue works directly."""
    try:
        import discovery
    except Exception:
        return
    with discovery._lock:
        for item in items:
            oa_id = item.get("openalex_id")
            if not oa_id:
                continue
            summary_obj = {
                "openalex": oa_id,
                "title": item["title"],
                "authors": item["authors"],
                "year": item["year"],
                "journal": item["venue"],
                "cited_by": item["cited_by"],
                "doi": item["doi"],
            }
            discovery.remember(
                discovery._seen,
                (center, "related", oa_id),
                summary_obj,
                2000,
            )


def fetch_similar_papers(k, uid, limit=15):
    """Find similar papers via OpenAlex related_works (with search fallback)."""
    if isinstance(limit, bool):
        raise ValueError("limit 必须为整数")
    limit = max(1, min(25, int(limit)))

    node = _resolve_node(k, uid)
    seed_title = _clean_text(node.get("title")) or uid
    doi = _extract_doi(k, node)
    oa_id = _extract_openalex_id(k, node)

    headers, base_params = _oa_headers_and_params()
    seed_oa_id = oa_id
    related_ids = []

    try:
        # Step 1: Fetch seed work for related_works if OpenAlex ID or DOI is available.
        seed_path = None
        if oa_id:
            seed_path = f"/{oa_id}"
        elif doi:
            seed_path = f"/https://doi.org/{quote(doi, safe='')}"

        if seed_path:
            try:
                seed_data = _http_get_json(
                    _oa_url(seed_path, {**base_params, "select": "id,title,related_works"}),
                    headers=headers,
                    timeout=HTTP_TIMEOUT,
                )
                seed_oa_id = normalize_openalex_id(seed_data.get("id")) or seed_oa_id
                if seed_data.get("title"):
                    seed_title = _clean_text(seed_data["title"]) or seed_title
                seen_rel = set()
                for rw in seed_data.get("related_works") or []:
                    wid = normalize_openalex_id(rw)
                    if wid and wid != seed_oa_id and wid not in seen_rel:
                        seen_rel.add(wid)
                        related_ids.append(wid)
                    if len(related_ids) >= limit:
                        break
            except HTTPError as e:
                if e.code != 404:
                    raise

        # Step 2: Batch-fetch related_works or fall back to title search.
        if related_ids:
            batch_data = _http_get_json(
                _oa_url(
                    "",
                    {
                        **base_params,
                        "filter": "openalex:" + "|".join(related_ids),
                        "per-page": limit,
                        "select": OA_ITEM_SELECT,
                    },
                ),
                headers=headers,
                timeout=HTTP_TIMEOUT,
            )
            by_id = {}
            for w in batch_data.get("results") or []:
                norm = _normalize_oa_work(w)
                if norm:
                    by_id[norm["openalex_id"]] = norm
            items = [by_id[wid] for wid in related_ids if wid in by_id]
            source = "openalex_related"
        else:
            query_title = _clean_text(node.get("title"))
            if not query_title:
                return {
                    "ok": False,
                    "error": "该论文缺少 OpenAlex 标识、DOI 与标题，无法检索相似论文",
                    "items": [],
                }
            search_data = _http_get_json(
                _oa_url(
                    "",
                    {
                        **base_params,
                        "search": query_title[:160],
                        "per-page": limit + 2,
                        "select": OA_ITEM_SELECT,
                    },
                ),
                headers=headers,
                timeout=HTTP_TIMEOUT,
            )
            seed_title_lower = seed_title.lower()
            items = []
            for w in search_data.get("results") or []:
                norm = _normalize_oa_work(w)
                if not norm:
                    continue
                if seed_oa_id and norm["openalex_id"] == seed_oa_id:
                    continue
                if doi and norm["doi"] and norm["doi"] == doi:
                    continue
                if norm["title"].lower() == seed_title_lower:
                    continue
                items.append(norm)
                if len(items) >= limit:
                    break
            source = "openalex_search"
    except HTTPError as e:
        if e.code == 429:
            return {
                "ok": False,
                "rate_limited": True,
                "error": "OpenAlex 当前请求过于频繁（429），请稍后再试。",
                "items": [],
            }
        return {
            "ok": False,
            "error": f"OpenAlex 相似论文查询失败（HTTP {e.code}）",
            "items": [],
        }
    except (URLError, TimeoutError, OSError, ValueError) as e:
        return {
            "ok": False,
            "error": f"OpenAlex 网络请求失败（{type(e).__name__}）",
            "items": [],
        }

    oa_map = _lookup_local_by_openalex(k, [it["openalex_id"] for it in items])
    doi_map = _lookup_local_by_dois(k, [it["doi"] for it in items if it.get("doi")])
    for it in items:
        local_uid = oa_map.get(it["openalex_id"]) or (doi_map.get(it["doi"]) if it.get("doi") else None)
        it["in_library"] = bool(local_uid)
        it["local_uid"] = local_uid

    center = seed_oa_id or node["uid"]
    _register_for_queue(center, items)

    return {
        "ok": True,
        "source": source,
        "seed_title": seed_title,
        "center": center,
        "queue_kind": "related",
        "items": items,
    }
