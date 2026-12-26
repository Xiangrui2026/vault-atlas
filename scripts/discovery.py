"""Click-only OpenAlex lookup. Never ingests candidates or creates graph edges."""

import json
from collections import OrderedDict
from datetime import datetime, timezone
from threading import BoundedSemaphore, Lock
from time import monotonic
from urllib.parse import quote

import openalex as oa
from core import HOME, Store, atomic, dump

from references import descriptor

SIZE = 10
FIELDS = "id,title,doi,publication_year,authorships,primary_location,cited_by_count,ids"
CENTER = "id,title,doi,related_works,referenced_works,cited_by_count"
DIRECTIONS = ("related", "refs", "citing")
LIST = HOME / ".private" / "reading-list.json"
_lock = Lock()
_slots = BoundedSemaphore(3)
_cache = OrderedDict()
_seen = OrderedDict()


def remember(store, key, value, capacity):
    store[key] = value
    store.move_to_end(key)
    while len(store) > capacity:
        store.popitem(last=False)


def cached(key, fetch):
    now = monotonic()
    with _lock:
        entry = _cache.get(key)
        if entry and now - entry[0] < 900:
            return entry[1]
    data = fetch()
    with _lock:
        remember(_cache, key, (now, data), 100)
    return data


def request(path="", **kw):
    return oa.request(path, timeout=9, attempts=1, **kw)


def summary(work):
    m = oa.metadata(work)
    m["authors"] = [
        a["author"]["display_name"]
        for a in work.get("authorships") or []
        if (a.get("author") or {}).get("display_name")
    ][:4]
    m["title"] = m["title"] or m["openalex"]
    return m


def origin(k, uid):
    row = k.node(uid)
    meta = json.loads(row["extra"])
    if row["node_type"] != "source" and not (row["node_type"] == "note" and row["doi"]):
        raise ValueError("不是论文条目")
    alias = k.one(
        """SELECT alias_norm FROM node_aliases INDEXED BY by_alias_uid
                 WHERE uid=? AND alias_type='openalex' LIMIT 1""",
        row["uid"],
    )
    if alias:
        return oa.wid(alias[0]), None
    doi = descriptor({"doi": row["doi"] or meta.get("shared_ids", {}).get("doi")})["doi"]
    if doi:
        return "https://doi.org/" + quote(doi, safe="/"), None
    if meta.get("zotero") or row["source_id"] in ("papers", "refs"):
        return None, row["title"][:300]
    raise ValueError("此条目没有可用的论文标识")


def candidates(title):
    items = request(search=title, per_page=6, select=FIELDS)["results"]
    return [summary(w) for w in items]


def page_data(target, kind, page):
    if kind not in DIRECTIONS:
        raise ValueError("未知查询类型")
    center = cached(("center", target), lambda: request("/" + target, select=CENTER))
    cid = oa.wid(center["id"])

    def ids(key):
        return list(dict.fromkeys(oa.wid(x) for x in center.get(key) or [] if oa.wid(x) != cid))

    groups = {"related": ids("related_works"), "refs": ids("referenced_works")}
    counts = {key: len(v) for key, v in groups.items()}
    counts["citing"] = center.get("cited_by_count") or 0

    def fetch():
        if kind == "citing":
            result = request(
                filter="cites:" + cid,
                sort="cited_by_count:desc",
                page=page + 1,
                per_page=SIZE,
                select=FIELDS,
            )
            return [summary(w) for w in result["results"]], result["meta"]["count"]
        selected = groups[kind][page * SIZE : (page + 1) * SIZE]
        if not selected:
            return [], counts[kind]
        result = request(filter="openalex_id:" + "|".join(selected), per_page=SIZE, select=FIELDS)
        by_id = {oa.wid(w["id"]): summary(w) for w in result["results"]}
        return [
            by_id.get(w, dict(openalex=w, title=w, authors=[], unresolved=True)) for w in selected
        ], counts[kind]

    items, counts[kind] = cached((cid, kind, page), fetch)
    return dict(
        center=cid,
        title=center.get("title") or cid,
        counts=counts,
        items=items,
        page=page,
        size=SIZE,
        kind=kind,
    )


def local_match(k, item):
    row = k.one(
        """SELECT n.uid,n.avail,n.pdf_end,n.extra FROM nodes n JOIN sources s USING(source_id)
        WHERE s.enabled AND (n.uid IN (SELECT uid FROM node_aliases WHERE alias_type='openalex'
        AND alias_norm=?) OR (n.doi=? AND n.avail='local'))
        ORDER BY (n.avail='local') DESC,n.pdf_end DESC LIMIT 1""",
        item["openalex"],
        item.get("doi"),
    )
    if not row:
        return {}
    uid, avail, pages, meta = row
    status = "图中虚引用" if avail == "stub" else "已收录"
    if avail == "local":
        if pages or k.one(
            """SELECT 1 FROM edges e JOIN nodes n ON n.uid=e.dst_id
                   WHERE e.src_id=? AND e.rel='contains' AND n.pdf_end IS NOT NULL
                   AND n.node_type='source' LIMIT 1""",
            uid,
        ):
            status = "本地 PDF"
        elif json.loads(meta).get("zotero"):
            status = "Zotero 书目"
    return dict(uid=uid, local_status=status)


def discover(opt):
    """Only use a title after the user has previewed and confirmed it."""
    if not _slots.acquire(blocking=False):
        raise RuntimeError("当前查询较多，请稍后重试")
    try:
        k = Store(readonly=True)
        try:
            uid = opt["uid"]
            node = k.node(uid)
            parent = json.loads(node["extra"]).get("parent")
            if parent and node["source_id"] == "zotero":
                uid = parent
                node = k.node(uid)
            target, title = origin(k, uid)
            if node["node_type"] == "source" and node["source_id"] in ("zotero", "papers", "refs"):
                title = node["title"][:300]
        finally:
            k.db.close()

        def lookup(identifier):
            return page_data(identifier, opt["kind"], opt["page"])

        result = None
        if target and not opt.get("confirm"):
            try:
                result = lookup(target)
            except RuntimeError as exc:
                if "404" not in str(exc) or not title:
                    raise
        if result is None:
            if not title:
                raise ValueError("不可搜索私人标题")
            if not opt.get("confirm"):
                return dict(needs_title=title)
            choices = cached(("search", title), lambda: candidates(title))
            selected = opt.get("candidate")
            if not selected:
                return dict(choices=choices)
            if selected not in {w["openalex"] for w in choices}:
                raise ValueError("候选已失效")
            result = lookup(selected)
        k = Store(readonly=True)
        try:
            items = [{**m, **local_match(k, m)} for m in result["items"]]
        finally:
            k.db.close()
        with _lock:
            for m in result["items"]:
                remember(_seen, (result["center"], result["kind"], m["openalex"]), m, 2000)
        return {**result, "items": items}
    finally:
        _slots.release()


def saved():
    return json.loads(LIST.read_text("utf8")) if LIST.exists() else {}


def queue(opt):
    with _lock:
        items = saved()
        action = opt.get("action", "list")
        if action != "list":
            wid = oa.wid(opt["id"])
            if action == "remove":
                items.pop(wid, None)
            elif action == "add":
                key = (opt["center"], opt["kind"], wid)
                if key not in _seen:
                    raise ValueError("请重新查询该页后再收藏")
                items[wid] = {
                    **_seen[key],
                    "center": key[0],
                    "kind": key[1],
                    "saved_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                }
            else:
                raise ValueError("无效操作")
            atomic(LIST, (dump(items) + "\n").encode())
        return dict(items=list(items.values()))
