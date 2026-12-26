"""Build one-hop bibliographies from existing OpenAlex snapshots. No recursive expansion."""
import json
import time
from collections import Counter
from datetime import UTC, datetime

from core import atomic, digest, dump
from library_edges import plan
from openalex import SCHEMA, ingest, request, wid


def bibliography(k):
    _, records = plan(k)
    local = {wid(w["id"]): w for w in records.values()}
    edges = {(src, wid(target)) for src, work in local.items()
             for target in work.get("referenced_works") or () if wid(target) != src}
    # The catalog snapshot already contains the pairs between local works.
    return local, {(u, v) for u, v in edges if v not in local}


def cached(k, requested):
    result = {}
    for path in sorted(k.output(".book_cache/bibliography").glob("*.json")):
        body = json.loads(path.read_text("utf8"))
        if path.stem != digest(body):
            raise ValueError("参考文献缓存校验失败")
        for work in body["works"]:
            key = wid(work["id"])
            if key in requested and work.get("title"):
                result[key] = work
    return result


def download(k, pending, chunk=100):
    """Checkpoint public metadata per request. Persist no API keys or local paths."""
    errors = []
    for start in range(0, len(pending), chunk):
        wanted = pending[start:start + chunk]
        try:
            response = request(filter="openalex_id:" + "|".join(wanted), per_page=len(wanted),
                               select="id,doi,title,publication_year,authorships,cited_by_count")
        except RuntimeError as e:
            if chunk > 50 and str(e) == "OpenAlex HTTP 400":
                return download(k, pending[start:], 50)
            errors.append(str(e))
            break
        works = []
        for w in response["results"]:
            if wid(w["id"]) not in wanted:
                continue
            # Only the first author is used in bibliographic resolution.
            author = ((w.get("authorships") or [{}])[0].get("author") or {}).get("display_name")
            w["authorships"] = [{"author": {"display_name": author}}] if author else []
            works.append(w)
        body = dict(requested=wanted, works=works)
        dest = k.output(".book_cache/bibliography/" + digest(body) + ".json")
        atomic(dest, (dump(body) + "\n").encode())
        time.sleep(0.15)
    return errors


def expand(k, fetch=False, apply=False, limit=25000):
    if not 1 <= limit <= 100000:
        raise ValueError("请提供 1 至 100000 个 ID 的上限")
    local, edges = bibliography(k)
    freq = Counter(v for _, v in edges)
    known = cached(k, freq)
    errors = []
    if fetch:
        todo = sorted(freq.keys()-known.keys(), key=lambda v: (-freq[v], v))
        errors = download(k, todo[:limit])
        known = cached(k, freq)
    report = dict(centers=len(local), references=len(freq), edges=len(edges), titled=len(known),
                  missing=len(freq)-len(known), errors=errors)
    if not edges or not apply:
        return report
    # Replaying unchanged evidence does not create snapshots with a new timestamp.
    nodes = {key: known.get(key) or {"id": "https://openalex.org/" + key} for key in freq}
    for src, _ in edges:
        nodes[src] = {"id": local[src]["id"], "doi": local[src]["doi"]}
    fingerprint = digest([nodes, sorted(edges)])
    if k.one("SELECT id FROM snapshots WHERE json_extract(data,'$.scope.version')=?", fingerprint):
        return {**report, "unchanged": True}
    snap = dict(
        schema=SCHEMA, source="OpenAlex", snapshot_id=fingerprint,
        created_at=datetime.now(UTC).isoformat(timespec="seconds"),
        scope=dict(kind="local_references", complete=False, version=fingerprint, **report),
        center_id=nodes[min(u for u, _ in edges)]["id"],
        nodes=[dict(work=nodes[ident]) for ident in sorted(nodes)],
        edges=[dict(source=nodes[u]["id"], target=nodes[v]["id"], type="cites")
               for u, v in sorted(edges)],
    )
    report["snapshot"] = ingest(k, snap)
    return report
