"""Diff, inventory and conservative source synchronization."""

import json
import os
import re
import time
from collections import Counter, defaultdict
from datetime import UTC, datetime
from pathlib import Path

import books
import zotero
from core import PROTECTED, SCANNER_VERSION, clean_path, digest, dump, sha
from vault import relink, sync_note

from references import reconcile


def walk(s, pattern):
    root = s["path"]
    ext = ".md" if s["type"] == "vault" else ".pdf"
    excluded = {x.casefold() for x in s.get("exclude", [])} | {
        "node_modules",
        "venv",
        "__pycache__",
        "skills",
        "shits",
        "tests",
        "problems",
    }

    def ignore(p):
        return (
            p.name.startswith(".")
            or p.name.casefold() in excluded
            or PROTECTED in p.name
            or p.relative_to(root).as_posix().casefold() in excluded
            or p.is_symlink()
            or (hasattr(p, "is_junction") and p.is_junction())
        )

    def error(e):
        raise e

    for base, dirs, files in os.walk(root, onerror=error):
        dirs[:] = sorted(x for x in dirs if not ignore(Path(base) / x))
        for name in sorted(files):
            if not name.lower().endswith(ext):
                continue
            p = Path(base) / name
            if ignore(p) or (ext == ".pdf" and pattern and re.search(pattern, name, re.I)):
                continue
            rel = p.relative_to(root).as_posix()
            yield s["id"] + ":" + rel, rel, None


def diff(old, new):
    added = set(new) - set(old)
    removed = set(old) - set(new)
    moves = []

    def fingerprint(record):
        return (record["source"], record.get("sha"), record["kind"])

    prev = defaultdict(list)
    later = defaultdict(list)
    for uid in removed:
        prev[fingerprint(old[uid])].append(uid)
    for uid in added:
        later[fingerprint(new[uid])].append(uid)
    for key in sorted(set(prev) & set(later), key=str):
        if key[1] and len(prev[key]) == len(later[key]) == 1:
            a, b = prev[key][0], later[key][0]
            moves.append([a, b])
            removed.remove(a)
            added.remove(b)
    changed = sorted(u for u in old.keys() & new.keys() if new[u] != old[u])
    return dict(added=sorted(added), changed=changed, moved=moves, missing=sorted(removed))


def remove(k, uid):
    books.drop_children(k, uid)
    k.db.execute("UPDATE claims SET warning='missing_endpoint' WHERE owner=?", ("note:" + uid,))
    k.db.execute("DELETE FROM nodes WHERE uid=?", (uid,))


def scan(k, s, old, rehash):
    sid = s["id"]
    db = k.db
    if not s["path"].is_dir():
        raise FileNotFoundError(sid)
    db.execute(
        "DELETE FROM errors WHERE source_id=? AND warning NOT LIKE 'link:%' AND warning<>'invalid_yaml'",
        (sid,),
    )
    new = {}

    def warn(rel, what):
        db.execute("INSERT OR IGNORE INTO errors VALUES(?,?,?)", (sid, rel, what))

    if s.get("adapter") == "zotero":
        papers, attachments = zotero.records(k, s)
        for x in papers.values():
            uid, h = zotero.paper(k, s, x)
            new[uid] = dict(
                source=sid, kind="record", sha=h, title=x["ref"]["title"], pdfs=len(x["pdfs"])
            )
        entries = [(sid + ":pdf/" + key, rel, parent) for key, rel, parent in attachments]
    else:
        entries = list(walk(s, k.cfg.get("exclude_pdf_pattern")))
    if old and not entries and not new:
        raise OSError("empty_mount")
    entry_ids = {u for u, _, _ in entries}
    for uid, rel, parent in entries:
        h = None
        kind = "note" if s["type"] == "vault" else "pdf"
        record = dict(source=sid, kind=kind, path=rel, parent=parent)
        db.execute("SAVEPOINT file")
        try:
            if not rel:
                raise FileNotFoundError("linked_attachment")
            p = clean_path(s["path"], rel)
            st = p.stat()
            if books.cloud_only(st):
                record.update(state="online_only")
                if uid in old and old[uid].get("sha"):
                    record.update(sha=old[uid]["sha"])
                if not k.one("SELECT uid FROM nodes WHERE uid=?", uid):
                    k.put(uid, "source", p.stem, path=rel, extra=dump({"toc_source": "online_only"}))
                    k.index(uid, p.stem)
                    if parent:
                        k.edge(parent, uid, "contains", context=rel, status="verified")
                warn(rel, "online_only")
            else:
                stat = (st.st_mtime_ns, st.st_size, digest([parent, rel, SCANNER_VERSION[kind]]))
                prev = k.one("SELECT mtime,size,config_hash FROM files WHERE uid=?", uid)
                same = prev and tuple(prev) == stat and uid in old and old[uid].get("sha")
                h = old[uid]["sha"] if same and not rehash else sha(p)
                record.update(sha=h, size=st.st_size)
                if (
                    not prev
                    or uid not in old
                    or h != old[uid].get("sha")
                    or prev[2] != stat[2]
                    or old[uid].get("state")
                ):
                    if kind == "note":
                        db.execute(
                            "DELETE FROM errors WHERE source_id=? AND path=? AND warning='invalid_yaml'",
                            (sid, rel),
                        )
                        sync_note(k, s, uid, rel, p, h)
                    else:
                        prior = (
                            next(
                                (
                                    u
                                    for u, r in old.items()
                                    if r.get("sha") == h and u != uid and u not in entry_ids
                                ),
                                None,
                            )
                            if uid not in old and old
                            else None
                        )
                        if prior:
                            migrate_cache(k, prior, uid, h)
                        books.build_toc(k, s, uid, rel, p, h, parent=parent)
                    after = p.stat()
                    if (after.st_mtime_ns, after.st_size) != stat[:2]:
                        raise OSError("source_changed_during_scan")
                if not same:
                    db.execute("INSERT OR REPLACE INTO files VALUES(?,?,?,?)", (uid, *stat))
        except (OSError, ValueError, RuntimeError, books.pdf.FileDataError) as e:
            db.execute("ROLLBACK TO file")
            state = (
                "attachment_unavailable"
                if isinstance(e, FileNotFoundError)
                else "read_error:" + type(e).__name__
            )
            warn(rel or uid, state)
            record.update(state=state)
            record.pop("sha", None)
            if uid in old and old[uid].get("sha") and old[uid].get("sha") != h and kind == "pdf":
                books.drop_children(k, uid)
                db.execute("DELETE FROM files WHERE uid=?", (uid,))
                db.execute(
                    "UPDATE nodes SET pdf_end=NULL,content_hash=NULL,extra=? WHERE uid=?",
                    (dump({"toc_source": state}), uid),
                )
            if kind == "pdf" and rel and not k.one("SELECT 1 FROM nodes WHERE uid=?", uid):
                k.put(uid, "source", Path(rel).stem, path=rel, extra=dump({"toc_source": state}))
                k.index(uid, Path(rel).stem)
        db.execute("RELEASE file")
        new[uid] = record
    changes = diff(old, new)
    for a, b in changes["moved"]:
        # The new note has already regenerated its own claims. Only redirect
        # persistent evidence, never copy a second set of generated references.
        db.execute("DELETE FROM claims WHERE owner=?", ("note:" + a,))
        for col in ("src", "dst"):
            db.execute(
                f"""UPDATE claims SET {col}=?||substr({col},length(?)+1)
                         WHERE {col}=? OR substr({col},1,length(?)+1)=?||'#'""",
                (b, a, a, a, a),
            )
    for uid in old.keys() - new.keys():
        remove(k, uid)
    return new


def migrate_cache(k, old, uid, h):
    # Both locations are derived storage. Keep old material for recovery.
    from core import atomic

    base = books.folder(old, h)
    dest = books.folder(uid, h)
    for p in k.output(base).glob("*"):
        if p.suffix not in (".md", ".json", ".png"):
            continue
        target = k.output(dest + "/" + p.name)
        if not target.exists():
            data = p.read_bytes()
            if p.suffix == ".json":
                data = data.replace(base.encode(), dest.encode())
            atomic(target, data)


def sync(k, scope=None, rehash=False):
    start = time.monotonic()
    db = k.db
    old = {r[0]: json.loads(r[1]) for r in db.execute("SELECT * FROM inventory")}
    baseline = old
    manifest = k.output("inventory.json")
    if manifest.exists():
        saved = json.loads(manifest.read_text("utf8"))
        if saved.get("version") != 1:
            raise ValueError("清单版本不兼容")
        baseline = saved["entries"]
    data = dict(old)
    if scope and scope not in k.sources:
        raise ValueError("未知或停用的源")
    timings = {}
    offline = {}
    for sid, s in k.sources.items():
        if scope and scope != sid:
            continue
        t = time.monotonic()
        before = {u: r for u, r in old.items() if r["source"] == sid}
        db.execute("SAVEPOINT source")
        try:
            now = scan(k, s, before, rehash)
        except (OSError, RuntimeError, ValueError) as e:
            db.execute("ROLLBACK TO source")
            offline[sid] = type(e).__name__
            db.execute("INSERT OR REPLACE INTO errors VALUES(?, '', 'source_offline')", (sid,))
            now = before or {u: r for u, r in baseline.items() if r["source"] == sid}
        db.execute("RELEASE source")
        for uid in before.keys() - now.keys():
            data.pop(uid, None)
            db.execute("DELETE FROM inventory WHERE uid=?", (uid,))
        for uid, r in now.items():
            data[uid] = r
            if r != before.get(uid):
                db.execute("INSERT OR REPLACE INTO inventory VALUES(?,?)", (uid, dump(r)))
        timings[sid] = round(time.monotonic() - t, 3)
    signature = digest([list(k.sources), k.cfg["low"], k.cfg["high"], SCANNER_VERSION, 4])
    changed = (
        data != old
        or k.one("SELECT value FROM settings WHERE key='signature'") is None
        or k.one("SELECT value FROM settings WHERE key='signature'")[0] != signature
    )
    if changed or rehash:
        relink(k)
        reconcile(k)
        db.execute("INSERT OR REPLACE INTO settings VALUES('signature',?)", (signature,))
    changes = diff(baseline, data)
    counts = Counter(r["source"] + "/" + r["kind"] for r in data.values())
    # Keep derived counts outside entries so changing a TOC never looks like a changed PDF.
    directories = {}
    for uid, total, extra, size in db.execute("""
        SELECT b.uid,b.pdf_end,b.extra,count(s.uid)
        FROM nodes b LEFT JOIN nodes s ON b.uid=s.book_uid AND s.node_type='section'
        WHERE b.node_type='source' AND b.pdf_end IS NOT NULL GROUP BY b.uid
    """):
        if uid in data:
            meta = json.loads(extra)
            directories[uid] = dict(pages=total, sections=size, source=meta.get("toc_source"),
                                    method=meta.get("toc_method"), scope=meta.get("toc_scope"),
                                    skipped_exercises=meta.get("skipped_exercises", 0))
    report = dict(
        version=1,
        checked_at=datetime.now(UTC).isoformat(timespec="seconds"),
        counts=dict(counts),
        offline=offline,
        changes=changes,
        directories=directories,
        entries=data,
    )
    k.stage(
        "inventory.json",
        (json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode(),
    )
    export_suggest(k)
    warnings = Counter(r[0].split(":")[0] for r in db.execute("SELECT warning FROM errors"))
    return dict(
        counts=counts,
        changes={a: len(b) for a, b in changes.items()},
        warnings=warnings,
        offline=offline,
        seconds=round(time.monotonic() - start, 3),
        sources_seconds=timings,
    )


def export_suggest(k):
    """Export a compact read-only node catalog for Obsidian autocomplete plugins."""
    db = k.db
    sources = [
        dict(
            id=s["id"],
            name=s["name"],
            type=s["type"],
            trust=s["trust"],
            root=str(s["path"]),
        )
        for s in k.sources.values()
    ]
    book_titles = {}
    book_paths = {}
    rows = db.execute(
        """SELECT n.uid, n.source_id, n.node_type, n.title, n.first_author, n.year,
                  n.doi, n.isbn, n.book_uid, n.pdf_start, n.path, n.extra
           FROM nodes n JOIN sources s USING(source_id)
           WHERE s.enabled=1 AND n.avail<>'stub' AND n.source_id<>'refs'
           ORDER BY CASE n.node_type WHEN 'source' THEN 0 WHEN 'note' THEN 1 WHEN 'item' THEN 2 ELSE 3 END, n.uid"""
    ).fetchall()
    for r in rows:
        if r["node_type"] == "source":
            book_titles[r["uid"]] = r["title"]
            if r["path"] and r["source_id"] in k.sources:
                book_paths[r["uid"]] = str((k.sources[r["source_id"]]["path"] / r["path"]).resolve())
    nodes = []
    for r in rows:
        if PROTECTED in r["uid"] or PROTECTED in r["title"]:
            continue
        meta = json.loads(r["extra"] or "{}")
        abs_path = None
        if r["path"] and r["source_id"] in k.sources:
            abs_path = str((k.sources[r["source_id"]]["path"] / r["path"]).resolve())
        elif r["book_uid"] and r["book_uid"] in book_paths:
            abs_path = book_paths[r["book_uid"]]
        item = dict(
            uid=r["uid"],
            sid=r["source_id"],
            kind=r["node_type"],
            title=r["title"],
        )
        if r["first_author"]:
            item["author"] = r["first_author"]
        if meta.get("authors"):
            item["authors"] = meta["authors"]
        if r["year"]:
            item["year"] = r["year"]
        if r["doi"]:
            item["doi"] = r["doi"]
        if r["isbn"]:
            item["isbn"] = r["isbn"]
        if meta.get("zotero") and meta.get("key"):
            item["zotero_key"] = meta["key"]
        if r["book_uid"]:
            item["book_uid"] = r["book_uid"]
            if r["book_uid"] in book_titles:
                item["book_title"] = book_titles[r["book_uid"]]
        if r["pdf_start"]:
            item["page"] = r["pdf_start"]
        if abs_path:
            item["path"] = abs_path
        if r["node_type"] == "note" and r["path"]:
            item["rel"] = r["path"]
        nodes.append(item)
    payload = dict(
        version=1,
        generated_at=datetime.now(UTC).isoformat(timespec="seconds"),
        sources=sources,
        nodes=nodes,
    )
    k.stage(".book_cache/suggest-index.json", dump(payload).encode())
