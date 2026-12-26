"""Citation evidence ledger, entity resolution and graph contraction."""

import json
import re
from collections import defaultdict
from functools import lru_cache
from urllib.parse import unquote

from core import IDS, digest, dump, norm, title_norm

# Legacy SICI identifiers (including older AMS papers) can contain angle brackets.
DOI = re.compile(r"10\.\d{4,9}/[-a-z0-9._;()/:+]+(?:<[-a-z0-9._;()/:+]+>[-a-z0-9._;()/:+]+)?", re.I)
ARX = re.compile(r"(?:[a-z.-]+/\d{7}|\d{4}\.\d{4,5})(?:v\d+)?", re.I)


def descriptor(x):
    doi = DOI.search(unquote(norm(x.get("doi"))))
    doi = doi.group().rstrip(".,;:") if doi else None
    while doi and doi.count(")") > doi.count("("):
        doi = doi[:-1]
    arx = ARX.search(
        norm(
            x.get("arxiv_id")
            or x.get("arxiv")
            or (doi if doi and doi.startswith("10.48550/arxiv.") else "")
        )
    )
    isbn = re.sub(r"[^0-9X]", "", str(x.get("isbn") or "").upper())
    author = x.get("first_author") or x.get("author") or x.get("authors") or ""
    if isinstance(author, list):
        author = author[0] if author else ""
    author = re.split(r";|、|，|,| and | et al", norm(author))[0].strip()
    if author and not re.search("[\u3400-\u9fff]", author) and not x.get("first_author"):
        author = author.split()[-1]
    year = re.search(r"(?<!\d)(?:1[5-9]|20)\d{2}(?!\d)", str(x.get("year", "")))
    oa = norm(x.get("openalex")).split("/")[-1].upper()
    return dict(
        title=str(x.get("title") or "").strip(),
        doi=doi,
        arxiv_id=re.sub("v[0-9]+$", "", arx.group()) if arx else None,
        isbn=isbn if len(isbn) in (10, 13) else None,
        first_author=author or None,
        year=int(year.group()) if year else None,
        openalex=oa if re.fullmatch(r"W\d+", oa) else None,
    )


def identity(x):
    return {k: x[k] for k in (*IDS, "first_author", "year")}


@lru_cache(maxsize=8192)
def tokens(s):
    ts = set()
    for w in re.findall(r"[\u3400-\u9fff]+|[^\W_\u3400-\u9fff]+", title_norm(s)):
        if len(w) > 1 and "\u3400" <= w[0] <= "\u9fff":
            ts.update(w[i : i + 2] for i in range(len(w) - 1))
        else:
            ts.add(w)
    return ts


def similarity(a, b):
    ta, tb = tokens(a["title"]), tokens(b["title"])
    score = 0.65 * len(ta & tb) / len(ta | tb) if ta and tb else 0
    if a["first_author"] and a["first_author"] == b["first_author"]:
        score += 0.20
    if a["year"] and b["year"] and abs(a["year"] - b["year"]) <= 1:
        score += 0.15
    return score


def pdf_version(k, uid):
    if not uid:
        return None
    row = k.one(
        """SELECT n.node_type,n.title,n.pdf_start,n.pdf_end,coalesce(b.content_hash,n.content_hash)
                 FROM nodes n LEFT JOIN nodes b ON b.uid=n.book_uid
                 WHERE n.uid=? AND n.pdf_end IS NOT NULL""",
        uid,
    )
    if not row:
        return None
    # An outline edit can repurpose an ordinal even when the PDF bytes are identical.
    return digest(list(row)) if row[0] == "section" else row[4]


def claim(
    k, owner, src, ref=None, *, dst=None, rel="cites", page=None, context="", status="draft", weight=1
):
    if rel not in ("cites", "depends_on", "generalizes", "equivalent"):
        raise ValueError("非法语义边")
    if status not in ("verified", "draft") or status == "verified" and not (context or page):
        raise ValueError("缺少状态或证据")
    if page is not None and (type(page) is not int or page < 1):
        raise ValueError("页码必须为正整数")
    if ref is not None:
        ref = descriptor(ref)
        if not any(ref.get(i) for i in (*IDS, "title", "openalex")):
            raise ValueError("空引用描述")
    if not (dst or ref):
        raise ValueError("缺少目标")
    cid = digest([owner, src, dst, ref, rel, page, context, status])
    k.db.execute(
        "INSERT OR REPLACE INTO claims VALUES(?,?,?,?,?,?,?,?,?,?,NULL)",
        (cid, owner, src, dst, dump(ref) if ref else None, rel, page, context, status, weight),
    )
    if owner == "manual":
        k.db.execute(
            "INSERT INTO claim_versions VALUES(?,?,?)", (cid, pdf_version(k, src), pdf_version(k, dst))
        )
    return cid


class Resolver:
    def __init__(self, k):
        self.k = k
        self.exact = {}
        self.years = defaultdict(list)
        self.by_term = defaultdict(list)
        self.by_oa = {}
        self.stubs = set()
        self.memo = {}
        self.works = {r[0]: json.loads(r[1]) for r in k.db.execute("SELECT * FROM works")}
        self.oa_ids = {}
        self.manual = {r[0]: json.loads(r[1]) for r in k.db.execute("SELECT * FROM decisions")}
        for w in self.works.values():
            for i in IDS:
                if w.get(i):
                    self.oa_ids[i, w[i]] = w
        for r in k.db.execute("""SELECT n.* FROM nodes n JOIN sources s USING(source_id)
                 WHERE enabled=1 AND avail='local' AND (node_type='source' OR
                 (node_type='note' AND tags_json LIKE '%"paper-reading"%'))"""):
            for i in IDS:
                if r[i]:
                    self.exact[i, r[i]] = r["uid"]
            self.years[r["year"]].append(r)
            for token in tokens(r["title"]):
                self.by_term[token].append(r)

    def candidates(self, x):
        year = x.get("year")
        years = {year-1, year, year+1, None} if year else self.years.keys()
        # Without any shared title terms the maximum score is author + year.
        if self.k.cfg["low"] <= 0.35:
            for y in years:
                yield from self.years.get(y, ())
            return
        seen = set()
        for t in sorted(tokens(x["title"])):
            for row in self.by_term.get(t, ()):
                if row["year"] in years and row["uid"] not in seen:
                    seen.add(row["uid"])
                    yield row

    def locate(self, x):
        hits = {self.exact[i, x[i]] for i in IDS if (i, x.get(i)) in self.exact}
        if hits:
            return (next(iter(hits)), []) if len(hits) == 1 else (None, sorted(hits))
        candidates = []
        if x["title"]:
            for r in self.candidates(x):
                score = similarity(x, r)
                if score >= self.k.cfg["low"]:
                    conflict = any(x[i] and r[i] and x[i] != r[i] for i in IDS)
                    candidates.append((r["uid"], score, conflict))
        high = [uid for uid, s, bad in candidates if not bad and s >= self.k.cfg["high"]]
        if len(high) == 1:
            return high[0], []
        return None, [u for u, s, b in candidates]

    def resolve(self, ref):
        k = self.k
        x = descriptor(ref)
        w = self.works.get(x.get("openalex"))
        if not w:
            w = next((self.oa_ids[i, x[i]] for i in IDS if (i, x[i]) in self.oa_ids), None)
        if w:
            x.update({i: v for i, v in descriptor(w).items() if v and not x.get(i)})
        key = next((i + ":" + x[i] for i in (*IDS, "openalex") if x[i]), digest(x))
        memo_key = digest(x)
        if memo_key in self.memo:
            return self.memo[memo_key]
        uid, possible = self.locate(x)
        stub = "refs:" + key
        choice = self.manual.get(stub)
        if choice and choice in possible:
            uid = choice
        if not uid:
            uid = stub
            title = x["title"] or key.split(":", 1)[-1]
            if uid not in self.stubs or x["title"]:
                k.put(uid, "source", title, "stub", extra=dump(w or {}), **identity(x))
                k.index(uid, title, "", " ".join(str(v) for v in x.values() if v))
            self.stubs.add(uid)
            k.db.executemany(
                "INSERT OR IGNORE INTO node_aliases VALUES(?,?,'possible_match')",
                [(u, uid) for u in possible],
            )
        if w:
            k.db.execute(
                "INSERT OR IGNORE INTO node_aliases VALUES(?,?,'openalex')", (w["openalex"], uid)
            )
        self.memo[memo_key] = uid
        return uid

    def endpoint(self, uid):
        if uid and uid.startswith("oa:"):
            if uid not in self.by_oa:
                self.by_oa[uid] = self.resolve(self.works[uid[3:]])
            return self.by_oa[uid]
        if (
            uid
            and uid.startswith("refs:")
            and not uid.startswith("refs:concept/")
            and uid not in self.stubs
        ):
            old = self.k.one("SELECT * FROM nodes WHERE uid=? AND avail='stub'", uid)
            if old:
                return self.resolve(dict(old))
            saved = self.k.one("SELECT data FROM stub_history WHERE uid=?", uid)
            if saved:
                return self.resolve(json.loads(saved[0]))
        return uid


def reconcile(k, requested=None):
    # Replay semantic evidence only. All incoming AND outgoing stub edges move together.
    db = k.db
    for u, extra in db.execute("""SELECT uid,extra FROM nodes WHERE avail='local'
                          AND extra LIKE '%"shared_ids"%' ORDER BY uid""").fetchall():
        info = json.loads(extra)
        for field, value in list(info.get("shared_ids", {}).items()):
            if field in IDS and not k.one(
                f"SELECT 1 FROM nodes WHERE avail='local' AND {field}=?", value
            ):
                info["shared_ids"].pop(field)
                if not info["shared_ids"]:
                    info.pop("duplicate_of", None)
                db.execute(f"UPDATE nodes SET {field}=?,extra=? WHERE uid=?", (value, dump(info), u))
    r = Resolver(k)
    db.execute("DELETE FROM edges WHERE rel NOT IN ('contains','wikilink')")
    # Same bytes, distinct source locations. Keep one URI per copy, and use a star
    # so many identical copies require only n-1 proof-carrying equivalent edges.
    copies = {}
    for (
        uid,
        fingerprint,
    ) in db.execute("""SELECT uid, content_hash FROM nodes JOIN sources USING(source_id)
           WHERE enabled AND node_type='source' AND pdf_end IS NOT NULL AND content_hash IS NOT NULL
           ORDER BY uid"""):
        first = copies.setdefault(fingerprint, uid)
        if first != uid:
            k.edge(first, uid, "equivalent", context="PDF SHA-256 " + fingerprint, status="verified")
    db.execute("DELETE FROM node_aliases WHERE alias_type IN ('possible_match','openalex')")
    for w in r.works.values():
        if any((i, w.get(i)) in r.exact for i in IDS):
            r.resolve(w)
    for (snapshot,) in db.execute("SELECT data FROM snapshots"):
        center = json.loads(snapshot)["center"]
        if center in r.works:
            r.resolve(r.works[center])
    result = {}
    for c in db.execute(
        "SELECT * FROM claims LEFT JOIN claim_versions USING(id) ORDER BY id"
    ).fetchall():
        src = r.endpoint(c["src"])
        warning = None
        if not k.one("SELECT 1 FROM nodes WHERE uid=?", src):
            warning = "missing_endpoint"
        elif (c["src_version"] and pdf_version(k, src) != c["src_version"]) or (
            c["dst_version"] and pdf_version(k, c["dst"]) != c["dst_version"]
        ):
            warning = "stale_evidence"
        else:
            dst = r.resolve(json.loads(c["ref"])) if c["ref"] else r.endpoint(c["dst"])
        if warning:
            pass
        elif not k.one("SELECT 1 FROM nodes WHERE uid=?", dst):
            warning = "missing_endpoint"
        elif src == dst:
            warning = "self_reference"
        else:
            eid = k.edge(src, dst, c["rel"], c["page"], c["context"], c["status"], c["weight"])
            if c["id"] == requested:
                result = dict(edge_id=eid, resolved_uid=dst, is_stub=dst in r.stubs)
        if warning != c["warning"]:
            db.execute("UPDATE claims SET warning=? WHERE id=?", (warning, c["id"]))
    for row in db.execute("SELECT * FROM nodes WHERE avail='stub'").fetchall():
        if row["uid"] not in r.stubs:
            db.execute(
                "INSERT OR REPLACE INTO stub_history VALUES(?,?)",
                (row["uid"], dump(descriptor(dict(row)))),
            )
            db.execute("DELETE FROM nodes WHERE uid=?", (row["uid"],))
    db.execute("""DELETE FROM nodes WHERE node_type='concept' AND uid NOT IN
               (SELECT dst_id FROM edges UNION SELECT src_id FROM edges)""")
    k.check()
    return result
