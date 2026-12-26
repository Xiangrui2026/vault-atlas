"""Read a consistent private copy, including committed WAL frames. Never open the live DB for writing."""

import re
import shutil
import sqlite3
import tempfile
from collections import defaultdict
from contextlib import contextmanager
from html import unescape
from pathlib import Path

from core import clean_path, digest, dump

from references import descriptor, identity


@contextmanager
def snapshot(k, s):
    base = s["path"]
    names = ["zotero.sqlite", "zotero.sqlite-wal"]

    def stamp():
        return [
            (a, (base / a).stat().st_size, (base / a).stat().st_mtime_ns)
            for a in names
            if (base / a).exists()
        ]

    for _ in range(3):
        with tempfile.TemporaryDirectory(dir=k.home) as td:
            before = stamp()
            if not before or before[0][0] != names[0]:
                raise FileNotFoundError("Zotero database offline")
            for a, _, _ in before:
                shutil.copyfile(base / a, Path(td) / a)
            if stamp() != before:
                continue
            db = sqlite3.connect(Path(td) / names[0])
            db.row_factory = sqlite3.Row
            try:
                db.execute("PRAGMA query_only=ON")
                if db.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                    raise ValueError("Zotero 快照检查失败")
                yield db
            finally:
                db.close()
            return
    raise RuntimeError("Zotero 正在同步，请稍后重试")


def records(k, s):
    with snapshot(k, s) as db:
        lid = s.get("library", 1)
        if not db.execute(
            "SELECT 1 FROM libraries WHERE libraryID=? AND type='user'", (lid,)
        ).fetchone():
            raise ValueError("仅支持本机个人文库")
        items = {
            i: (key, kind)
            for i, key, kind in db.execute(
                """SELECT itemID,key,typeName FROM items
            JOIN itemTypes USING(itemTypeID) WHERE libraryID=? AND itemID NOT IN (SELECT itemID FROM deletedItems)""",
                (lid,),
            )
        }
        fields = defaultdict(dict)
        for i, name, value in db.execute("""SELECT itemID,fieldName,value FROM itemData
                JOIN fields USING(fieldID) JOIN itemDataValues USING(valueID)"""):
            if i in items:
                fields[i][name] = value
        authors = defaultdict(list)
        for (
            i,
            last,
        ) in db.execute("""SELECT itemID,lastName FROM itemCreators JOIN creators USING(creatorID)
                                   ORDER BY itemID,orderIndex"""):
            if last:
                authors[i].append(last)
        tags = defaultdict(list)
        for i, t in db.execute("SELECT itemID,name FROM itemTags JOIN tags USING(tagID) ORDER BY name"):
            tags[i].append(t)
        notes = defaultdict(list)
        for i, parent, note in db.execute(
            "SELECT itemID,parentItemID,note FROM itemNotes ORDER BY itemID"
        ):
            if i in items and parent in items:
                notes[parent].append(unescape(re.sub("<[^>]+>", " ", note)))
        papers = {}
        attachments = []
        for i, (key, kind) in items.items():
            if kind in ("attachment", "annotation", "note"):
                continue
            m = fields[i]
            title = m.get("title") or key
            ext = m.get("extra", "")
            doi = m.get("DOI") or next(iter(re.findall(r"(?im)^doi:\s*(\S+)", ext)), None)
            arx = m.get("archiveID") if "arxiv" in m.get("repository", "").lower() else None
            if "arxiv.org/" in m.get("url", ""):
                arx = m["url"].split("/")[-1]
            x = descriptor(
                dict(
                    title=title,
                    doi=doi,
                    arxiv_id=arx,
                    isbn=m.get("ISBN") if kind == "book" else None,
                    year=m.get("date"),
                    first_author=next(iter(authors[i]), None),
                )
            )
            papers[i] = dict(
                key=key,
                kind=kind,
                ref=x,
                tags=tags[i],
                authors=authors[i],
                journal=m.get("publicationTitle", ""),
                abstract=m.get("abstractNote", ""),
                notes=notes[i],
                pdfs=[],
            )
        for i, par, path in db.execute("""SELECT itemID,parentItemID,path FROM itemAttachments
                                      WHERE contentType='application/pdf' ORDER BY itemID"""):
            if i not in items or (par and par not in papers):
                continue
            key = items[i][0]
            rel = "storage/" + key + "/" + path[8:] if path and path.startswith("storage:") else None
            if rel:
                clean_path(s["path"], rel)
            parent = s["id"] + ":" + papers[par]["key"] if par else None
            if parent:
                papers[par]["pdfs"].append(key)
            attachments.append((key, rel, parent))
    return papers, attachments


def paper(k, s, x):
    uid = s["id"] + ":" + x["key"]
    ref = x["ref"]
    h = digest(x)
    extra = {a: x[a] for a in ("kind", "key", "journal", "pdfs", "authors")}
    extra["zotero"] = True
    if k.one("SELECT 1 FROM nodes WHERE uid=? AND content_hash=?", uid, h):
        return uid, h
    ids = identity(ref)
    k.put(
        uid, "source", ref["title"], tags_json=dump(x["tags"]), content_hash=h, extra=dump(extra), **ids
    )
    k.index(
        uid,
        ref["title"],
        "\n".join([x["abstract"], *x["notes"]]),
        " ".join([*x["authors"], *x["tags"], x["journal"], *(str(v) for v in ref.values() if v)]),
    )
    return uid, h
