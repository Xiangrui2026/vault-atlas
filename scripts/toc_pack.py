"""Validate and import a batch of independently reviewed, content-addressed TOCs."""
import json
from collections import Counter

import books
from core import clean_path, digest, sha
from references import reconcile


def validate_ranges(k, row, data):
    """A split volume may borrow the TOC from another PDF, never its page offsets."""
    evidence = row
    if data.get("method") == "companion_contents":
        evidence = k.node(data["companion"])
        if (not evidence["pdf_end"] or evidence["node_type"] != "source" or
                evidence["content_hash"] != data["companion_sha"]):
            raise ValueError("分册目录所引的原卷与清单不符")
        books.book(k, evidence["uid"])
    ranges = data.get("toc_ranges") or ([data["toc_pages"]] if data.get("toc_pages") else [])
    for start, end in ranges:
        if type(start) is not int or type(end) is not int or not 1 <= start <= end <= evidence["pdf_end"]:
            raise ValueError("目录的依据页码超出 PDF 范围")


def load_entries(k, entries, apply=False):
    if not isinstance(entries, list):
        raise ValueError("清单须为数组，每项需有 book_uid、sha 和 sections")
    seen = set()
    todo = []
    unchanged = 0
    for item in entries:
        uid = item["book_uid"]
        data = {key: value for key, value in item.items() if key != "book_uid"}
        row = k.node(uid)
        if uid in seen or not row["pdf_end"] or row["node_type"] != "source":
            raise ValueError(f"目标重复或 PDF 不可用 {uid}")
        seen.add(uid)
        if row["content_hash"] != data["sha"]:
            raise ValueError(f"PDF 版本已改变 {uid}")
        path = clean_path(k.sources[row["source_id"]]["path"], row["path"])
        cache = k.output(books.folder(uid, data["sha"]) + "/toc.json")
        validate_ranges(k, row, data)
        if (cache.is_file() and json.loads(row["extra"]).get("toc_digest") == digest(data)
                and digest(json.loads(cache.read_text("utf8"))) == digest(data)):
            unchanged += 1
            continue
        if not data.get("sections"):
            raise ValueError(f"缺少可用章节 {uid}")
        samples = data.get("samples", [])
        offset = books.calibration(samples)
        if len(samples) > 3 or any(p > row["pdf_end"] for p, _ in samples):
            raise ValueError(f"无效的校准页 {uid}")
        if data.get("variable_pagination"):
            offset = None
        previous, level = 0, 0
        for section in data["sections"]:
            p = section.get("pdf_page")
            printed = section.get("printed_page")
            if printed is not None and (type(printed) is not int or printed < 1 or
                    (p is not None and offset is not None and p != printed + offset)):
                raise ValueError(f"印刷页与校准不一致 {uid}")
            if p is None and offset is not None:
                p = section["printed_page"] + offset
            if (type(p) is not int or not 1 <= p <= row["pdf_end"] or p < previous or
                    type(section["level"]) is not int or not 1 <= section["level"] <= min(20, level+1)
                    or not section["title"].strip() or "\ufffd" in section["title"]):
                raise ValueError(f"目录页码、顺序、层级或标题异常 {uid} {section}")
            previous, level = p, section["level"]
        if not books.usable_sections([(x["level"], x["title"], x.get("pdf_page") or
                                      x["printed_page"] + offset) for x in data["sections"]], row["pdf_end"])[0]:
            raise ValueError(f"没有可索引标题 {uid}")
        todo.append((row, data, path))
    counts = Counter()
    for row, data, path in todo:
        sid, uid = row["source_id"], row["uid"]
        stat = path.stat()
        if books.cloud_only(stat) or sha(path) != data["sha"]:
            raise ValueError(f"无法读取原版本 {uid}")
        if apply:
            books.build_toc(k, k.sources[sid], uid, row["path"], path, data["sha"],
                            data, parent=json.loads(row["extra"]).get("parent"))
            after = path.stat()
            if (stat.st_mtime_ns,stat.st_size) != (after.st_mtime_ns,after.st_size):
                raise ValueError(f"导入时文件发生改变 {uid}")
        counts[sid] += 1
    if apply and todo:
        reconcile(k)
    return dict(applied=apply, files=len(todo), unchanged=unchanged, by_source=counts,
                sections=sum(len(data["sections"]) for _, data, _ in todo))
