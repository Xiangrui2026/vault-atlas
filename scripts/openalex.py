"""Bounded OpenAlex client and offline openalex-citation-snapshot/1 adapter."""

import json
import os
import re
import time
from datetime import UTC, datetime
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen

from core import digest, dump

from references import claim, descriptor, reconcile

SCHEMA = "openalex-citation-snapshot/1"
API = "https://api.openalex.org/works"
FIELDS = (
    "id,doi,title,ids,authorships,publication_year,cited_by_count,referenced_works,primary_location"
)


def wid(url):
    if not re.fullmatch(r"(?:https://openalex.org/)?W\d+", url or "", re.I):
        raise ValueError("无效 OpenAlex ID")
    return url.rsplit("/", 1)[-1].upper()


def request(path="", *, timeout=20, attempts=3, **params):
    headers = {"Accept": "application/json", "User-Agent": "VaultAtlas/1"}
    token = os.getenv("OPENALEX_API_KEY")
    if token:
        headers["Authorization"] = "Bearer " + token
    q = urlencode({"select": FIELDS, **params}, safe=":|,")
    for i in range(attempts):
        try:
            with urlopen(Request(API + path + "?" + q, headers=headers), timeout=timeout) as r:
                return json.load(r)
        except HTTPError as e:
            reason = f"OpenAlex HTTP {e.code}"
            if e.code < 500 and e.code != 429:
                break
        except (TimeoutError, URLError):
            reason = "OpenAlex network unavailable"
        if i + 1 < attempts:
            time.sleep(2**i)
    raise RuntimeError(reason)


def lookup(query, limit=6):
    if not 1 <= limit <= 50:
        raise ValueError("limit 1–50")
    return [metadata(x) for x in request(search=query, per_page=limit)["results"]]


def fetch(identifier, limit=20):
    if not 1 <= limit <= 100:
        raise ValueError("limit 1–100")
    doi = descriptor({"doi": identifier})["doi"]
    target = "https://doi.org/" + quote(doi, safe="/") if doi else wid(identifier)
    center = request("/" + target)
    cid = wid(center["id"])
    nodes = {cid: center}
    references = [wid(x) for x in (center.get("referenced_works") or []) if wid(x) != cid]
    errors = []
    for start in range(0, min(limit, len(references)), 50):
        group = references[start : min(start + 50, limit)]
        try:
            for w in request(filter="openalex_id:" + "|".join(group), per_page=len(group))[
                "results"
            ]:
                nodes[wid(w["id"])] = w
        except RuntimeError as e:
            errors.append(str(e))
        for ident in group:
            nodes.setdefault(ident, dict(id="https://openalex.org/" + ident))
    citing = []
    try:
        for w in request(filter="cites:" + cid, sort="cited_by_count:desc", per_page=limit)[
            "results"
        ]:
            t = wid(w["id"])
            if t != cid:
                nodes[t] = w
                citing.append(t)
    except RuntimeError as e:
        errors.append(str(e))
    pairs = {(u, cid) for u in citing}
    for src, w in nodes.items():
        for target in w.get("referenced_works") or []:
            dst = wid(target)
            if src != dst and dst in nodes:
                pairs.add((src, dst))
    now = datetime.now(UTC).isoformat(timespec="seconds")
    return dict(
        schema=SCHEMA,
        source="OpenAlex",
        created_at=now,
        center_id=center["id"],
        snapshot_id=digest([cid, now, limit]),
        nodes=[{"work": n} for n in nodes.values()],
        edges=[
            dict(source=nodes[u]["id"], target=nodes[v]["id"], type="cites")
            for u, v in sorted(pairs)
        ],
        scope=dict(
            kind="bounded_query",
            limit_per_direction=limit,
            complete=False,
            errors=errors,
            references_total=len(references),
            citations_total=center.get("cited_by_count"),
            missing_metadata=sum(not w.get("title") for w in nodes.values()),
        ),
    )


def metadata(w):
    authors = [(a.get("author") or {}).get("display_name") for a in w.get("authorships") or []]
    ids = w.get("ids") or {}
    r = descriptor(
        dict(
            doi=w.get("doi"),
            arxiv=ids.get("arxiv"),
            title=w.get("title") or w.get("display_name"),
            authors=authors,
            year=w.get("publication_year"),
            openalex=wid(w["id"]),
        )
    )
    r.update(
        journal=(((w.get("primary_location") or {}).get("source") or {}).get("display_name")),
        cited_by=w.get("cited_by_count"),
    )
    return r


def ingest(k, snap, refresh=True):
    if (
        snap.get("schema") != SCHEMA
        or not snap.get("snapshot_id")
        or not isinstance(snap.get("scope"), dict)
    ):
        raise ValueError("需要 openalex-citation-snapshot/1 格式快照")
    rows = [metadata(row["work"]) for row in snap["nodes"]]
    works = {r["openalex"]: r for r in rows}
    center = wid(snap["center_id"])
    if center not in works or len(works) != len(rows):
        raise ValueError("中心缺失或节点重复")
    pairs = set()
    for e in snap["edges"]:
        src, dst = wid(e["source"]), wid(e["target"])
        if e["type"] != "cites" or src not in works or dst not in works or src == dst:
            raise ValueError("无效引文，拒绝整个快照")
        pairs.add((src, dst))
    for ident, w in works.items():
        prev = k.one("SELECT data FROM works WHERE id=?", ident)
        if prev:
            w = {**json.loads(prev[0]), **{a: b for a, b in w.items() if b is not None and b != ""}}
        k.db.execute("INSERT OR REPLACE INTO works VALUES(?,?)", (ident, dump(w)))
    key = digest(snap)
    summary = dict(
        center=center,
        created_at=snap.get("created_at"),
        scope=snap["scope"],
        nodes=len(works),
        edges=len(pairs),
        upstream=sum(a == center for a, b in pairs),
        downstream=sum(b == center for a, b in pairs),
        snapshot=key,
    )
    k.db.execute("INSERT OR REPLACE INTO snapshots VALUES(?,?)", (key, dump(summary)))
    for a, b in sorted(pairs):
        claim(
            k,
            "openalex:" + key,
            "oa:" + a,
            dst="oa:" + b,
            context=f"OpenAlex · {a} → {b} · {summary['created_at']} · {key[:10]}",
            status="verified",
        )
    k.stage(".book_cache/snapshots/" + key + ".json", snap)
    if refresh:
        reconcile(k)
    return summary


def neighborhood(k, uid):
    k.node(uid)

    def side(u, outgoing):
        a, b = ("src_id", "dst_id") if outgoing else ("dst_id", "src_id")
        return {
            r[0] for r in k.db.execute(f"SELECT {b} FROM edges WHERE {a}=? AND rel='cites'", (u,))
        }

    up = side(uid, True)
    down = side(uid, False)

    def shared(group, direction):
        result = {}
        for v in group:
            for other in side(v, direction) - {uid}:
                result.setdefault(other, []).append(v)
        return sorted(
            [dict(uid=u, shared=sorted(vs), count=len(vs)) for u, vs in result.items()],
            key=lambda x: (-x["count"], x["uid"]),
        )

    return dict(
        references=sorted(up),
        citing=sorted(down),
        coupling=shared(up, False),
        cocitation=shared(down, True),
        scope="当前图谱内的已知有向引文，含笔记与书页",
    )
