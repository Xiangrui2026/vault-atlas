"""Obsidian scan. Keep raw targets for later re-resolution after adds or renames."""

import posixpath
import re
from collections import defaultdict
from pathlib import PurePosixPath
from urllib.parse import unquote

import yaml
from core import PROTECTED, dump, norm

from references import DOI, claim, descriptor, identity


CITATION_MARKER = re.compile(r"\^\{((?:\\[{}\\]|[^{}\\\r\n]|\\(?![{}\\]))*)\}")
INLINE_SKIP = re.compile(
    r"(?<!`)(`+)(?!`).*?(?<!`)\1(?!`)|(?<!\\)\$\$.*?(?<!\\)\$\$|(?<![\\$])\$(?![\s$])(?:\\.|[^$\n])+?(?<!\s)\$(?![\d$])"
)
ZOTERO_KEY_REF = re.compile(r"^(.+?)\s*\|zotero:([A-Z0-9]{8})$")
ATLAS_REF = re.compile(r"^(.+?)\s*\|atlas:(.+?)(?:#p(\d+))?$")


def values(x):
    return [str(v) for v in (x if isinstance(x, list) else [x]) if v]


def parse(text):
    meta = {}
    fm = re.match(r"\A---[ \t]*\n(.*?)\n(?:---|\.\.\.)[ \t]*(?:\n|$)", text, re.S)
    error = None
    if fm:
        try:
            meta = yaml.safe_load(fm[1]) or {}
            if not isinstance(meta, dict):
                raise ValueError()
        except (yaml.YAMLError, ValueError):
            error = "invalid_yaml"
            meta = {}
        text = text[fm.end() :]
    clean = re.sub(r"(?ms)^[ \t]*(\x60{3,}|~{3,})[^\n]*\n.*?^\s*\1\s*$|<!--.*?-->|%%.*?%%", "", text)
    headings = re.findall(r"(?m)^#{1,2}\s+([^\n]+)", clean)
    links = set()
    refs = []
    for line in clean.splitlines():
        context = line.strip()
        plain = INLINE_SKIP.sub(" ", line)
        matches = re.findall(r"\[\[([^\[\]\n]+?)\]\]", plain)
        matches += re.findall(r"\]\(<?([^)]*\.(?:pdf|md)(?:#[^)>]*)?)>?\)", plain, re.I)
        for target in matches:
            target = (
                unquote(re.split(r"[#|]", target, maxsplit=1)[0])
                .strip()
                .rstrip("\\")
                .replace("\\", "/")
            )
            if not target or "://" in target or PROTECTED in target:
                continue
            ext = PurePosixPath(target).suffix.lower()
            if ext in (
                ".png",
                ".jpg",
                ".jpeg",
                ".webp",
                ".gif",
                ".svg",
                ".mp4",
                ".mov",
                ".docx",
                ".xlsx",
                ".zip",
                ".m4a",
                ".jsonl",
                ".json",
                ".html",
                ".wav",
                ".mp3",
                ".pptx",
                ".csv",
                ".tex",
            ):
                continue
            links.add((target, "pdf" if ext == ".pdf" else "note", context[:280]))
        for m in CITATION_MARKER.finditer(plain):
            label = re.sub(r"\\([{}\\])", r"\1", m[1]).strip()
            if not label or label == "=" or label.isdigit() or PROTECTED in label:
                continue
            atlas_m = ATLAS_REF.fullmatch(label)
            if atlas_m:
                target = atlas_m[2].strip() + ("#p" + atlas_m[3] if atlas_m[3] else "")
                links.add((target, "atlas", context[:280]))
                continue
            zot_m = ZOTERO_KEY_REF.fullmatch(label)
            if zot_m:
                links.add((zot_m[2], "zotero_key", context[:280]))
                continue
            links.add((label, "zotero_title", context[:280]))
        for pattern, key in [
            (DOI, "doi"),
            (r"(?i)(?:arxiv[:\s]+|arxiv.org/(?:abs|pdf)/)([\w.-]+/\d{7}|\d{4}\.\d{4,5})", "arxiv_id"),
            (r"(?i)ISBN(?:-1[03])?[:\s：]+([0-9X-]{10,17})", "isbn"),
        ]:
            for m in re.finditer(pattern, line):
                refs.append(
                    (
                        {key: m[1] if m.groups() else m[0]},
                        context[max(0, m.start() - 80) : m.end() + 90],
                    )
                )
    return meta, headings, links, refs, error


def sync_note(k, s, uid, rel, p, h):
    text = p.read_text("utf-8-sig")
    text = "\n".join(line for line in text.splitlines() if PROTECTED not in line)
    meta, headings, links, refs, error = parse(text)
    tags = values(meta.get("tags"))
    aliases = values(meta.get("aliases") or meta.get("alias"))
    title = str(meta.get("title") or p.stem)
    ref = descriptor({str(a).lower(): b for a, b in meta.items()} if "paper-reading" in tags else {})
    available = "external" if s["trust"] == "external" else "local"
    k.put(
        uid,
        "note",
        title,
        available,
        content_hash=h,
        tags_json=dump(tags),
        path=rel,
        status="verified" if s["trust"] == "primary" else "cold",
        extra=dump(dict(headings=headings)),
        **identity(ref),
    )
    k.index(uid, " ".join([title, p.stem, *aliases, *headings]), text, " ".join(tags))
    db = k.db
    db.execute("DELETE FROM node_aliases WHERE uid=? AND alias_type='title'", (uid,))
    db.executemany(
        "INSERT OR IGNORE INTO node_aliases VALUES(?,?,'title')", [(norm(a), uid) for a in aliases]
    )
    db.execute("DELETE FROM links WHERE uid=?", (uid,))
    db.executemany("INSERT INTO links VALUES(?,?,?,?)", [(uid, *row) for row in sorted(links)])
    db.execute("DELETE FROM claims WHERE owner=?", ("note:" + uid,))
    for r, context in refs:
        x = descriptor(r)
        if any(x[i] and x[i] != ref[i] for i in ("doi", "arxiv_id", "isbn")):
            claim(k, "note:" + uid, uid, x, context=context)
    if error:
        db.execute("INSERT OR IGNORE INTO errors VALUES(?,?,?)", (s["id"], rel, error))


def relink(k):
    # Only rewrite changed outgoing link sets. An unchanged note can gain a previously missing target.
    db = k.db
    names = defaultdict(set)
    pdf = defaultdict(set)
    zotero_keys = defaultdict(set)
    zotero_titles = defaultdict(set)
    atlas_nodes = {}
    for r in db.execute("""SELECT uid,source_id,path,node_type,title,pdf_start,pdf_end,extra FROM nodes
                JOIN sources USING(source_id) WHERE enabled"""):
        atlas_nodes[r["uid"]] = (r["pdf_start"], r["pdf_end"])
        if r["node_type"] == "source" and r["extra"]:
            if '"zotero":true' in r["extra"] or '"zotero": true' in r["extra"]:
                key_m = re.search(r'"key"\s*:\s*"([A-Z0-9]{8})"', r["extra"])
                if key_m:
                    zotero_keys[key_m[1]].add(r["uid"])
                zotero_titles[norm(r["title"])].add(r["uid"])
        if not r["path"] or r["node_type"] not in ("note", "source"):
            continue
        path = norm(r["path"])
        if r["node_type"] == "note":
            for name in (path, path[:-3], posixpath.basename(path)[:-3], norm(r["title"])):
                names[r["source_id"], name].add(r["uid"])
        elif path.endswith(".pdf") and r["source_id"] in k.sources:
            root = k.sources[r["source_id"]]["path"]
            for name in (path, posixpath.basename(path)):
                pdf[root, name].add(r["uid"])
    for alias, uid in db.execute("SELECT alias_norm,uid FROM node_aliases WHERE alias_type='title'"):
        names[uid.split(":", 1)[0], alias].add(uid)
    old = defaultdict(lambda: defaultdict(set))
    new = defaultdict(lambda: defaultdict(set))
    for src, dst, ctx in db.execute("SELECT src_id,dst_id,context FROM edges WHERE rel='wikilink'"):
        old[src][dst].update(ctx.splitlines())
    db.execute("DELETE FROM errors WHERE warning LIKE 'link:%'")
    book_edges = set()
    cite_edges = set()
    for uid, target, kind, ctx in db.execute("SELECT * FROM links ORDER BY uid,target"):
        sid, rel = uid.split(":", 1)
        if sid not in k.sources:
            continue
        if kind == "atlas":
            page = None
            target_uid = target
            if "#p" in target:
                base, pstr = target.rsplit("#p", 1)
                if pstr.isdigit() and int(pstr) >= 1:
                    target_uid = base
                    page = int(pstr)
            if target_uid in atlas_nodes and target_uid != uid:
                pstart, pend = atlas_nodes[target_uid]
                if page is not None and pend is not None and not ((pstart or 1) <= page <= pend):
                    page = None
                cite_edges.add((uid, target_uid, page, ctx))
                continue
            db.execute(
                "INSERT OR IGNORE INTO errors VALUES(?,?,?)",
                (sid, rel, "link:missing:atlas:" + target),
            )
            continue
        if kind == "zotero_key":
            matches = zotero_keys[target]
            if len(matches) == 1:
                dst = next(iter(matches))
                if dst != uid:
                    cite_edges.add((uid, dst, None, ctx))
                continue
            db.execute(
                "INSERT OR IGNORE INTO errors VALUES(?,?,?)",
                (sid, rel, "link:" + ("ambiguous:" if matches else "missing:") + "zotero:" + target),
            )
            continue
        if kind == "zotero_title":
            matches = zotero_titles[norm(target)]
            if len(matches) == 1:
                dst = next(iter(matches))
                if dst != uid:
                    cite_edges.add((uid, dst, None, ctx))
                continue
            db.execute(
                "INSERT OR IGNORE INTO errors VALUES(?,?,?)",
                (sid, rel, "link:" + ("ambiguous:" if matches else "missing:") + target),
            )
            continue
        t = norm(target).lstrip("/")
        relative = posixpath.normpath(posixpath.join(posixpath.dirname(norm(rel)), t))
        if kind == "note":
            matches = names[sid, relative] or names[sid, t.removesuffix(".md")]
            if len(matches) == 1:
                dst = next(iter(matches))
                if dst != uid:
                    new[uid][dst].add(ctx)
                continue
        else:
            root = k.sources[sid]["path"]
            matches = pdf[root, relative] or pdf[root, t]
            if len(matches) == 1:
                book_edges.add((uid, next(iter(matches)), ctx))
                continue
        db.execute(
            "INSERT OR IGNORE INTO errors VALUES(?,?,?)",
            (sid, rel, "link:" + ("ambiguous:" if matches else "missing:") + target),
        )
    for src in set(old) | set(new):
        if old[src] != new[src] and src.split(":", 1)[0] in k.sources:
            db.execute("DELETE FROM edges WHERE src_id=? AND rel='wikilink'", (src,))
            for dst, contexts in new[src].items():
                k.edge(src, dst, "wikilink", context="\n".join(sorted(contexts)), status="verified")
    db.execute("DELETE FROM claims WHERE owner='pdf-links'")
    for src, dst, ctx in sorted(book_edges):
        claim(k, "pdf-links", src, dst=dst, context=ctx, status="verified")
    db.execute("DELETE FROM claims WHERE owner='cite-links'")
    for src, dst, page, ctx in sorted(cite_edges, key=lambda r: (r[0], r[1], r[2] or 0, r[3])):
        claim(k, "cite-links", src, dst=dst, rel="cites", page=page, context=ctx, status="verified")
