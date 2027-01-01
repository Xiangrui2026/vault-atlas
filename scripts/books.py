"""PDF outlines, verified page offsets and strictly bounded visual reads."""

import json
import re
from collections import Counter
from xml.etree import ElementTree

import pymupdf as pdf
from core import clean_path, digest, dump, sha

from references import claim, descriptor, identity

pdf.TOOLS.mupdf_display_errors(False)
pdf.TOOLS.mupdf_display_warnings(False)

# Exclude exercise destinations, not mathematical topics such as "boundary value problems".
_EXERCISE = re.compile(
    r"习题|参考答案|课后练习|思考题|自测题|复习题|练习答案|试题解析|"
    r"^(?:第[一二三四五六七八九十\d]+章\s*|[\d.、\- ]+)?(?:练习|测试题|选择题|判断题|填空题|课后作业|作业题|单选题|多选题)(?:\s|$|[一二三四五六七八九十\d：:])|"
    r"\bexercises?\b|^(?:[\d. -]+\s*)?(?:answers? to|solutions? to|additional|review|practice|end.of.chapter|chapter)?\s*"
    r"(?:problems?|review questions|self.assessment questions|problem sets?|homework|quiz)(?:\s*[\d.:–-].*|\s*)$",
    re.I,
)
_EMPTY_HEADING = re.compile(
    r"^(?:空白页[面]?|blank page|幻灯片(?:编号)?\s*\d+|slide\s+\d+|\d{4}-\d\d-\d\d(?: \(\d+\))?)$", re.I
)
_PAGE_NUMBER_HEADING = re.compile(r"^(?:p\.?|page|第)?\s*(?:\d+|[ivxlcdm]+)\s*页?$", re.I)


def is_page_number_outline(outline):
    """Detect degenerate per-page numeric bookmarks (e.g. Chaoxing/Duxiu scans) that lack real chapters."""
    if len(outline) < 15:
        return False
    page_like = sum(
        1 for _, title, _ in outline if _PAGE_NUMBER_HEADING.fullmatch(title.replace("\x00", "").strip())
    )
    return page_like >= 15 and page_like / len(outline) >= 0.5


def usable_sections(outline, total):
    """Keep the original ordinal and physical boundaries even when some subtrees are omitted."""
    rows = sections(outline, total)
    omitted, placeholders = set(), set()
    for i, row in enumerate(rows):
        title = " ".join(row["title"].split())
        title = re.sub(r"^(?:幻灯片|Slide)\s*\d+\s*[:：]\s*(?=\S)", "", title, flags=re.I)
        row["title"] = title
        if row["parent"] in omitted or _EXERCISE.search(title):
            omitted.add(i)
        elif _EMPTY_HEADING.fullmatch(title):
            placeholders.add(i)
    kept = {}
    for i, row in enumerate(rows):
        if i in omitted or i in placeholders:
            continue
        while row["parent"] in placeholders:
            row["parent"] = rows[row["parent"]]["parent"]
        kept[i] = row
    return kept, len(omitted), len(placeholders)


def calibration(samples):
    offsets = {}
    for physical, printed in samples:
        if type(physical) is not int or type(printed) is not int or min(physical, printed) < 1:
            raise ValueError("校准必须使用正整数页码")
        if physical in offsets and offsets[physical] != physical - printed:
            raise ValueError("同一物理页不能有两种页码")
        offsets[physical] = physical - printed
    votes = Counter(offsets.values())
    if votes:
        delta, num = votes.most_common(1)[0]
        if num >= 2 and num > len(offsets) / 2:
            return delta
    return None


def label_samples(doc, outline):
    labels = [r for r in doc.get_page_labels() if r["style"] == "D" and not r.get("prefix")]
    if not labels:
        return []
    start = labels[-1]["startpage"] + 1
    pages = sorted(set(p for _, _, p in outline if p >= start))
    if not pages:
        return []
    chosen = sorted(set([pages[0], pages[len(pages) // 2], pages[-1]]))
    out = []
    for p in chosen:
        label = doc[p - 1].get_label()
        if label.isdecimal() and int(label) > 0:
            out.append([p, int(label)])
    return out


def sections(outline, count):
    stack = []
    rows = []
    for level, title, start in outline:
        if not title.strip() or not 1 <= start <= count or level < 1:
            continue
        while stack and rows[stack[-1]]["level"] >= level:
            prev = rows[stack.pop()]
            prev["end"] = max(prev["start"], start - 1)
        rows.append(
            dict(
                level=level,
                title=title.strip(),
                start=start,
                end=count,
                parent=stack[-1] if stack else None,
            )
        )
        stack.append(len(rows) - 1)
    return rows


def folder(uid, h):
    sid = uid.split(":", 1)[0]
    return f".book_cache/{sid}/{digest(uid)[:20]}/{h[:20]}"


def bibliographic_metadata(doc, path):
    """Only inspect explicit identifiers, never scan a book's reference list for its own DOI."""
    ids = {}
    raw = doc.get_xml_metadata() or ""
    if raw and len(raw) < 2_000_000 and "<!DOCTYPE" not in raw:
        try:
            for element in ElementTree.fromstring(raw).iter():
                field = element.tag.rsplit("}", 1)[-1].lower()
                value = (element.text or "").strip()
                if field in ("doi", "isbn", "arxiv", "arxiv_id") and value:
                    ids[field] = value
                if field == "identifier" and value.lower().startswith(
                    ("doi:", "10.", "https://doi.org/")
                ):
                    ids.setdefault("doi", value)
        except ElementTree.ParseError:
            pass
    if re.fullmatch(r"(?:arxiv[ _.-]*)?\d{4}\.\d{4,5}(?:v\d+)?", path.stem, re.I):
        ids.setdefault("arxiv_id", path.stem)
    return ids


def drop_children(k, uid):
    k.db.execute("UPDATE page_cache SET cache_status='stale' WHERE book_uid=?", (uid,))
    k.db.execute("DELETE FROM claims WHERE owner IN (SELECT uid FROM nodes WHERE book_uid=?)", (uid,))
    k.db.execute("DELETE FROM nodes WHERE book_uid=?", (uid,))


def build_toc(k, s, uid, rel, path, h, manual=None, parent=None, restore=True):
    base = folder(uid, h)
    file = k.output(base + "/toc.json")
    manual = (
        manual if manual is not None else (json.loads(file.read_text("utf8")) if file.exists() else {})
    )
    if manual.get("sha", h) != h:
        raise ValueError("目录缓存与 PDF 哈希不一致")
    with pdf.open(path) as doc:
        if doc.needs_pass or not len(doc):
            raise ValueError("locked_or_empty_pdf")
        total = len(doc)
        md = doc.metadata or {}
        identifiers = bibliographic_metadata(doc, path) if not parent else {}
        try:
            outline = [
                (int(level), str(t).replace("\x00", "").strip(), int(p))
                for level, t, p in doc.get_toc()
                if 1 <= p <= total and str(t).replace("\x00", "").strip()
            ]
        except (ValueError, RuntimeError, TypeError):
            outline = []
        ignored_page_outline = False
        if "sections" not in manual and is_page_number_outline(outline):
            ignored_page_outline = True
            outline = []
        samples = manual.get("samples")
        if samples is None:
            try:
                samples = label_samples(doc, outline)
            except (IndexError, KeyError, RuntimeError, TypeError, ValueError):
                samples = []
    if len(samples) > 3 or any(p > total for p, _ in samples):
        raise ValueError("请提供 2–3 个有效的正文页样本")
    offset = calibration(samples)
    if manual.get("variable_pagination"):
        offset = None
    origin = "outline" if outline else "need_manual_toc"
    if "sections" in manual:
        outline = []
        for row in manual["sections"]:
            p = row.get("pdf_page")
            if p is None:
                if offset is None:
                    raise ValueError("印刷目录尚无可靠偏移，请补充样本或明确 pdf_page")
                p = row["printed_page"] + offset
            if not 1 <= p <= total or not row["title"].strip() or not 1 <= row["level"] <= 20:
                raise ValueError("无效目录行")
            outline.append((row["level"], row["title"], p))
        origin = "visual" if outline else "need_manual_toc"
    back = manual.get("back_index_pages")
    if back and not 1 <= back[0] <= back[1] <= total:
        raise ValueError("索引区间越界")
    rows, skipped, placeholders = usable_sections(outline, total)
    if not rows:
        origin = "single_page" if total == 1 else "need_manual_toc"
    extra = dict(
        toc_source=origin,
        ignored_page_outline=ignored_page_outline,
        skipped_exercises=skipped,
        skipped_placeholders=placeholders,
        toc_method=manual.get("method"),
        toc_pages=manual.get("toc_pages"),
        toc_ranges=manual.get("toc_ranges"),
        companion=manual.get("companion"),
        companion_sha=manual.get("companion_sha"),
        toc_digest=digest(manual) if manual else None,
        toc_scope=manual.get("scope"),
        variable_pagination=bool(manual.get("variable_pagination")),
        samples=samples,
        offset_unverified=offset is None,
        back_index_pages=back,
        parent=parent,
        metadata_title=str(md.get("title", "")).replace("\x00", "").strip(),
    )
    meta = {**identifiers, **manual.get("metadata", {})}
    title = meta.get("title") or path.stem
    ref = descriptor({"author": md.get("author"), **meta})
    old = k.one("SELECT content_hash FROM nodes WHERE uid=?", uid)
    if old and old[0] and old[0] != h:
        extra["replaced"] = True
    drop_children(k, uid)
    k.put(
        uid,
        "source",
        title,
        content_hash=h,
        path=rel,
        pdf_start=1,
        pdf_end=total,
        page_offset=offset,
        status="cold",
        hit_count=0,
        pinned=0,
        extra=dump(extra),
        **identity(ref),
    )
    k.index(uid, title, "", " ".join(str(v) for v in [path.stem, md.get("title"), *ref.values()] if v))
    if parent:
        k.db.execute("DELETE FROM edges WHERE rel='contains' AND dst_id=?", (uid,))
        k.edge(parent, uid, "contains", context=rel, status="verified")
    ids = {}
    for i, r in rows.items():
        key = f"{uid}#s{i + 1}"
        par = ids[r["parent"]] if r["parent"] is not None else uid
        ids[i] = key
        section_delta = offset
        if manual.get("sections") and "printed_page" in manual["sections"][i]:
            section_delta = r["start"] - manual["sections"][i]["printed_page"]
        k.put(
            key,
            "section",
            r["title"],
            book_uid=uid,
            pdf_start=r["start"],
            pdf_end=r["end"],
            page_offset=section_delta,
            extra=dump({"level": r["level"]}),
        )
        k.index(key, r["title"], "", title)
        k.edge(par, key, "contains", r["start"], origin, "verified" if origin == "outline" else "draft")
    if manual:
        k.stage(base + "/toc.json", manual)
    if restore:
        for f in sorted(k.output(base).glob("p*.json")):
            data = json.loads(f.read_text("utf8"))
            if data["sha"] == h:
                data["md"] = k.output(data["md_path"]).read_text("utf8")
                save_page(k, uid, data)
    return dict(book_uid=uid, toc_source=origin, offset=offset, sections=len(rows), pages=total)


def book(k, uid, verify=True):
    n = k.node(uid)
    if n["source_id"] not in k.sources or n["node_type"] != "source" or not n["pdf_end"]:
        raise ValueError("请选择可用 PDF 根节点")
    p = clean_path(k.sources[n["source_id"]]["path"], n["path"])
    if cloud_only(p.stat()):
        raise ValueError("文件仅在线，请先下载并清点")
    if verify and sha(p) != n["content_hash"]:
        raise ValueError("PDF 已变更，请重新清点")
    return n, p


def cloud_only(st):
    return bool(getattr(st, "st_file_attributes", 0) & (0x1000 | 0x40000 | 0x400000))


def printed(n, p):
    d = n["page_offset"]
    return p - d if d is not None and p - d > 0 else None


def render(k, uid, start, end=None, dpi=150, toc=False):
    n, p = book(k, uid)
    end = end or start
    if not 1 <= start <= end <= n["pdf_end"] or end - start >= 5:
        raise ValueError("每次限 1–5 页，不能越界")
    if not (dpi == 150 or dpi in range(220, 251) and start == end or toc and dpi == 85 and end <= 15):
        raise ValueError("常规 150 dpi，精读仅单页 220–250 dpi，目录缩略图 85 dpi")
    out = []
    with pdf.open(p) as doc:
        for i in range(start, end + 1):
            page = doc[i - 1]
            rel = folder(uid, n["content_hash"]) + f"/p{i:04}_{dpi}.png"
            target = k.output(rel)
            if not target.exists():
                if page.rect.get_area() * (dpi / 72) ** 2 > 50_000_000:
                    raise ValueError("页面过大，请使用更低分辨率")
                k.stage(rel, page.get_pixmap(dpi=dpi, alpha=False).tobytes("png"))
            out.append(
                dict(pdf_page=i, printed_page=printed(n, i), png=str(target), sha=n["content_hash"])
            )
    return out


def save_page(k, uid, d):
    n = k.node(uid)
    p = d["page"]
    page = f"{uid}#p{p}"
    base = folder(uid, n["content_hash"]) + f"/p{p:04}"
    status = {"draft": "warm", "mineru": "hot", "verified": "verified"}[d["status"]]
    md = d["md"].strip()
    if not md or not 1 <= p <= n["pdf_end"] or d["sha"] != n["content_hash"]:
        raise ValueError("空转写、页码越界或原页版本不匹配")
    d["md_path"] = base + ".md"
    meta = {a: b for a, b in d.items() if a != "md"}
    k.stage(base + ".md", md.encode())
    k.stage(base + ".json", meta)
    db = k.db
    db.execute(
        "INSERT OR REPLACE INTO page_cache VALUES(?,?,?,?,?,?,?,?,?,?)",
        (
            uid,
            p,
            printed(n, p),
            d["md_path"],
            d.get("png"),
            d["status"],
            d["hits"],
            d["sha"],
            int(d["pin"]),
            dump(meta),
        ),
    )
    sec = k.one(
        """SELECT uid,title FROM nodes WHERE book_uid=? AND node_type='section'
                 AND pdf_start<=? AND pdf_end>=? ORDER BY pdf_start DESC,pdf_end,
                 json_extract(extra,'$.level') DESC LIMIT 1""",
        uid,
        p,
        p,
    )
    db.execute("DELETE FROM claims WHERE owner=?", (page,))
    db.execute("DELETE FROM nodes WHERE book_uid=? AND node_type='item' AND pdf_start=?", (uid, p))
    title = (sec["title"] if sec else n["title"]) + f" · p.{p}"
    k.put(
        page,
        "item",
        title,
        book_uid=uid,
        pdf_start=p,
        pdf_end=p,
        status=status,
        hit_count=d["hits"],
        pinned=int(d["pin"]),
        page_offset=n["page_offset"],
        extra=dump({"page": True}),
    )
    k.index(page, title, md, n["title"])
    k.edge(sec["uid"] if sec else uid, page, "contains", p, "PDF", "verified")
    item_ids = {}
    seen_norm_titles = {}
    dedup_linked = []

    def _norm_concept(text: str) -> str:
        return re.sub(r"[\s·•\-—–_:：,，.。()（）\[\]【】]+", "", (text or "").strip().lower())

    for item in d.get("items", []):
        title_clean = re.sub(r"\s+", " ", (item.get("title") or "").strip())
        if not title_clean:
            raise ValueError("空条目")
        key = item.get("id") or title_clean
        nt = _norm_concept(title_clean)
        # Same-page deduplication: reuse existing normalized concept on this page
        if nt in seen_norm_titles:
            item_ids[key] = seen_norm_titles[nt]
            continue
        if key in item_ids:
            raise ValueError("重复条目标识")
        iid = page + "@" + digest(key)[:16]
        item_ids[key] = iid
        seen_norm_titles[nt] = iid
        k.put(
            iid,
            "item",
            title_clean,
            book_uid=uid,
            pdf_start=p,
            pdf_end=p,
            status=status,
            page_offset=n["page_offset"],
            extra=dump({"kind": item.get("kind", "item"), "section": sec["uid"] if sec else None}),
        )
        k.index(iid, title_clean, item.get("text", ""), title)
        k.edge(
            page,
            iid,
            "contains",
            p,
            item.get("kind", "item"),
            "verified" if status == "verified" else "draft",
        )
        # Cross-page same-book concept deduplication link (prevents fragmented duplicates)
        if nt and len(nt) >= 2:
            existing_peers = k.db.execute(
                """SELECT uid, title, pdf_start FROM nodes
                   WHERE book_uid=? AND node_type='item' AND pdf_start!=?
                     AND json_extract(extra,'$.page') IS NULL""",
                (uid, p),
            ).fetchall()
            for peer in existing_peers:
                if _norm_concept(peer["title"]) == nt:
                    claim(
                        k,
                        page,
                        iid,
                        dst=peer["uid"],
                        rel="equivalent",
                        page=p,
                        context=f"同书跨页概念归并（p.{p} ↔ p.{peer['pdf_start']}）",
                        status="draft",
                    )
                    dedup_linked.append({"item": iid, "peer": peer["uid"], "title": title_clean})
                    break
    for x in d.get("citations", []):
        claim(
            k,
            page,
            item_ids[x["from"]] if x.get("from") else page,
            x,
            page=p,
            context=x.get("context", ""),
            status=x.get("status", "draft"),
        )
    for e in d.get("edges", []):
        src = item_ids[e["from"]] if e.get("from") else page
        if "concept" in e:
            cname = re.sub(r"\s+", " ", str(e["concept"]).strip())
            dest = "refs:concept/" + digest(_norm_concept(cname))[:20]
            k.put(dest, "concept", cname)
            k.index(dest, cname)
        else:
            dest = item_ids.get(e["to"], e["to"])
        k.node(dest)
        claim(
            k,
            page,
            src,
            dst=dest,
            rel=e["rel"],
            context=e.get("context", ""),
            page=p,
            status=e.get("status", "draft"),
        )
    return dict(
        uid=page,
        section=sec["uid"] if sec else None,
        status=status,
        hit_count=d["hits"],
        printed_page=printed(n, p),
        dedup_linked=dedup_linked,
        promotion_due=status == "warm" and (d["pin"] or d["hits"] >= k.cfg["theta"]),
    )


def commit(k, uid, p, data):
    n, _ = book(k, uid)
    if data.get("sha") != n["content_hash"]:
        raise ValueError("需要本次读图返回的 sha")
    old = k.one(
        "SELECT * FROM page_cache WHERE book_uid=? AND pdf_page=? AND cache_status!='stale'", uid, p
    )
    prev = json.loads(old["metadata"]) if old else {}
    if not 1 <= p <= n["pdf_end"]:
        raise ValueError("页码越界")
    if "md" not in data:
        if not old:
            raise ValueError("首次转写需要 md 正文")
        data = {**data, "md": k.output(old["md_path"]).read_text("utf8")}
    if old and old["cache_status"] == "verified" and "review" not in data:
        if data["md"].strip() != k.output(old["md_path"]).read_text("utf8").strip():
            raise ValueError("修改已核验正文需要新的 review")
    data = {**prev, **data}
    if data.get("status", "draft") not in ("draft", "mineru", "verified"):
        raise ValueError("无效缓存状态")
    if old and old["cache_status"] == "verified" and data.get("status") != "verified":
        raise ValueError("禁止降级覆盖已核验页")
    if data.get("status") == "verified" and not data.get("review"):
        raise ValueError("需要填写原图核验记录 review")
    png = folder(uid, n["content_hash"]) + f"/p{p:04}_{int(data.get('dpi', 150))}.png"
    if not k.output(png).is_file():
        raise ValueError("请先渲染并阅读对应原页")
    token = "pin:" + digest([uid, p, n["content_hash"]])
    pin = bool(data.get("pin") or k.one("SELECT value FROM settings WHERE key=?", token))
    k.db.execute("DELETE FROM settings WHERE key=?", (token,))
    # Mutating or retrying a transcription never counts as a second reading.
    data.update(page=p, hits=(old["hit_count"] if old else 1), png=png, pin=pin)
    data.setdefault("status", "draft")
    return save_page(k, uid, data)


def read_page(k, uid, p, precise=False, pin=False):
    n, _ = book(k, uid)
    old = k.one(
        "SELECT * FROM page_cache WHERE book_uid=? AND pdf_page=? AND cache_status!='stale'", uid, p
    )
    if not old:
        if pin:
            k.db.execute(
                "INSERT OR REPLACE INTO settings VALUES(?, '1')",
                ("pin:" + digest([uid, p, n["content_hash"]]),),
            )
        return dict(action="read_image_then_commit", pin=pin, image=render(k, uid, p)[0])
    d = json.loads(old["metadata"])
    d["hits"] += 1
    d["pin"] = pin or d["pin"]
    k.db.execute(
        "UPDATE page_cache SET hit_count=?,pinned=?,metadata=? WHERE book_uid=? AND pdf_page=?",
        (d["hits"], int(d["pin"]), dump(d), uid, p),
    )
    k.db.execute(
        "UPDATE nodes SET hit_count=?,pinned=? WHERE uid=?", (d["hits"], int(d["pin"]), f"{uid}#p{p}")
    )
    k.stage(d["md_path"][:-3] + ".json", d)
    due = d["status"] == "draft" and (d["pin"] or d["hits"] >= k.cfg["theta"])
    result = dict(
        hit_count=d["hits"],
        status=d["status"],
        sha=d["sha"],
        promotion_due=due,
        printed_page=old["printed_page"],
        pdf_page=p,
    )
    if precise and d["status"] == "draft":
        return dict(result, action="verify_image_before_answer", image=render(k, uid, p, dpi=230)[0])
    return dict(result, md=k.output(d["md_path"]).read_text("utf8"))
