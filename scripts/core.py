"""Local state and transaction boundary. No writer accepts a source path."""

import hashlib
import json
import math
import os
import re
import sqlite3
import tempfile
import unicodedata
from pathlib import Path

HOME = Path(__file__).resolve().parents[1]
PROTECTED = "重要的账号密码"
IDS = ("doi", "arxiv_id", "isbn")
SCANNER_VERSION = {"note": 3, "pdf": 4}


def dump(x):
    return json.dumps(x, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def digest(x):
    return hashlib.sha256(dump(x).encode()).hexdigest()


def sha(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def norm(s):
    return unicodedata.normalize("NFKC", str(s or "")).casefold().strip()


def title_norm(s):
    s = re.split(r"[:：]\s*(?=.{65})", norm(s))[0]
    s = re.sub(r"\b(?:the|a|an|of|and|in|on|for|to)\b", " ", s)
    return " ".join(re.findall(r"[^\W_]+", s)) or norm(s)


def terms(s):
    # Store single Han characters too, so one-character queries remain searchable.
    for word in re.findall(r"[\u3400-\u9fff]+|[a-z0-9]+(?:[._+-][a-z0-9]+)*|[^\s]", norm(s)):
        if "\u3400" <= word[0] <= "\u9fff":
            yield from word
            yield from (word[i : i + 2] for i in range(len(word) - 1))
        elif word.isalnum():
            yield word
        elif len(word) > 1:
            yield word
        elif word in "∑∏∫∂∇∞≤≥≠±→⇌∆√∈⊂":
            yield f"sym{ord(word)}"


def clean_path(base, relative):
    p = (base / relative).resolve()
    if not p.is_relative_to(base) or p == base or PROTECTED in str(p):
        raise ValueError("路径超出允许范围")
    return p


def atomic(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, suffix=".tmp", delete=False) as f:
        tmp = Path(f.name)
        try:
            f.write(content)
            f.flush()
            os.fsync(f.fileno())
        except BaseException:
            f.close()
            tmp.unlink(missing_ok=True)
            raise
    try:
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def config(home):
    c = json.loads((home / "sources.json").read_text("utf-8-sig"))
    if not 0 < c["low"] < c["high"] <= 1 or c["theta"] < 1 or c["kappa"] <= 0:
        raise ValueError("配置阈值不合法")
    seen = set()
    for s in c["sources"]:
        sid = s["id"]
        if sid in seen or not re.fullmatch("[a-z][a-z0-9_-]*", sid) or sid in ("refs", "concept"):
            raise ValueError("源 ID 重复或非法")
        seen.add(sid)
        if s["type"] not in ("vault", "pdf_library") or not 0 < s["weight"] < math.inf:
            raise ValueError("源类型或权重不合法")
        expected = (
            "source" if s["type"] == "pdf_library" else ("primary" if sid == "main" else "external")
        )
        if s["trust"] != expected or (s["writable"] != 0 and expected != "primary"):
            raise ValueError("外部库必须只读，且信任域必须与类型一致")
        s["path"] = (home / Path(s["root"]).expanduser()).resolve()
        if s["path"].is_relative_to(home):
            raise ValueError("禁止把技能运行目录或缓存注册为来源")
        if home.is_relative_to(s["path"]) and (
            home == s["path"] or home.relative_to(s["path"]).parts[0] not in s.get("exclude", [])
        ):
            raise ValueError("源包含运行目录，请显式排除 Skills")
    if not any(s["id"] == "main" and s["trust"] == "primary" for s in c["sources"]):
        raise ValueError("缺少 main Vault")
    return c


class Store:
    def __init__(self, home=HOME, readonly=False):
        self.home = home.resolve()
        self.cfg = config(self.home)
        self.sources = {s["id"]: s for s in self.cfg["sources"] if s.get("enabled", True)}
        path = self.output("kb.sqlite")
        self.db = sqlite3.connect(
            path.as_uri() + ("?mode=ro" if readonly else "?mode=rwc"), uri=True, timeout=30
        )
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA foreign_keys=ON")
        if self.db.execute("PRAGMA user_version").fetchone()[0] not in (0, 1):
            raise ValueError("索引版本不兼容")
        if readonly:
            return
        self.db.executescript((HOME / "scripts/schema.sql").read_text("utf8"))
        self.flush()
        self.db.execute("BEGIN IMMEDIATE")
        self.db.execute("UPDATE sources SET enabled=0")
        from web_index import watch

        watch(self)
        for s in [
            *self.sources.values(),
            dict(
                id="refs",
                name="引文与概念",
                type="pdf_library",
                trust="source",
                writable=0,
                weight=1,
                path="",
            ),
        ]:
            old = self.one("SELECT root_path,type,trust FROM sources WHERE source_id=?", s["id"])
            if old and tuple(old) != (str(s["path"]), s["type"], s["trust"]):
                raise ValueError(f"{s['id']} 已绑定其他位置或类型，请使用新 ID")
            self.db.execute(
                """INSERT INTO sources VALUES(?,?,?,?,?,?,?,1)
                ON CONFLICT(source_id) DO UPDATE SET name=excluded.name,weight=excluded.weight,
                writable=excluded.writable,enabled=1""",
                (
                    s["id"],
                    s["name"],
                    s["type"],
                    str(s["path"]),
                    s["writable"],
                    s["trust"],
                    s["weight"],
                ),
            )

    def one(self, sql, *args):
        return self.db.execute(sql, args).fetchone()

    def node(self, uid):
        r = self.one("SELECT * FROM nodes WHERE uid=?", uid)
        if not r:
            raise ValueError(f"未知节点 {uid}")
        return dict(r)

    def output(self, rel):
        if rel not in ("kb.sqlite", "inventory.json", "graph.html") and not rel.startswith(
            ".book_cache/"
        ):
            raise ValueError("禁止写入该路径")
        p = clean_path(self.home, rel)
        if (
            p != self.home / rel
            or ".." in Path(rel).parts
            or (p.exists() and p.stat().st_nlink > 1)
        ):
            raise ValueError("输出路径不能含链接或上级路径")
        return p

    def stage(self, rel, obj):
        data = obj if isinstance(obj, bytes) else (dump(obj) + "\n").encode()
        self.output(rel)
        self.db.execute("INSERT OR REPLACE INTO pending VALUES(?,?)", (rel, data))

    def flush(self):
        from web_index import refresh

        refresh(self)
        # Commit graph first. A crash before file replacement leaves a replayable outbox.
        self.db.commit()
        self.db.execute("BEGIN IMMEDIATE")
        for row in self.db.execute("SELECT * FROM pending"):
            atomic(self.output(row["path"]), row["data"])
        self.db.execute("DELETE FROM pending")
        self.db.commit()

    def put(self, uid, kind, title, avail="local", **fields):
        if avail == "local" and any(fields.get(field) for field in IDS):
            for field in IDS:
                value = fields.get(field)
                if not value:
                    continue
                same = self.one(
                    f"SELECT uid FROM nodes WHERE avail='local' AND {field}=? AND uid<>?",
                    value,
                    uid,
                )
                if same:
                    # Preserve the physical note/file while canonicalising the bibliographic identity.
                    extra = json.loads(fields.get("extra", "{}"))
                    extra.setdefault("shared_ids", {})[field] = value
                    extra["duplicate_of"] = same[0]
                    fields["extra"] = dump(extra)
                    fields[field] = None
        fields.update(
            source_id=uid.split(":", 1)[0],
            node_type=kind,
            avail=avail,
            title=title,
            norm_title=title_norm(title),
        )
        cols = ",".join(fields)
        update = ",".join(f"{k}=excluded.{k}" for k in fields)
        self.db.execute(
            f"""INSERT INTO nodes(uid,{cols}) VALUES(?{",?" * len(fields)})
              ON CONFLICT(uid) DO UPDATE SET {update},updated_at=CURRENT_TIMESTAMP""",
            (uid, *fields.values()),
        )

    def index(self, uid, title, body="", tags=""):
        old = self.one("SELECT * FROM docs WHERE uid=?", uid)
        if old and (old["title"], old["body"], old["tags"]) == (title, body, tags):
            return
        if old:
            self.db.execute("DELETE FROM docs WHERE uid=?", (uid,))
        rowid = self.db.execute(
            "INSERT INTO docs(uid,title,body,tags) VALUES(?,?,?,?)", (uid, title, body, tags)
        ).lastrowid
        self.db.execute(
            "INSERT INTO search_fts(rowid,uid,source_id,title,body,tags) VALUES(?,?,?,?,?,?)",
            (rowid, uid, uid.split(":", 1)[0], *(" ".join(terms(t)) for t in (title, body, tags))),
        )

    def edge(self, src, dst, rel, page=None, context="", status="draft", weight=1):
        key = digest([src, dst, rel, page])
        if status == "verified" and not (page or context):
            raise ValueError("验证边必须有证据")
        old = self.one("SELECT * FROM edges WHERE edge_id=?", key)
        if old:
            if old["status"] == "verified":
                status = "verified"
            weight = max(old["weight"], weight)
            context = "\n".join(
                dict.fromkeys(filter(None, (old["context"] + "\n" + context).splitlines()))
            )
        self.db.execute(
            "INSERT OR REPLACE INTO edges VALUES(?,?,?,?,?,?,?,?,?)",
            (key, src, dst, rel, src.split(":", 1)[0], page, context, status, weight),
        )
        return key

    def check(self):
        if (
            self.one("PRAGMA foreign_key_check")
            or self.one("SELECT count(*) FROM docs")[0]
            != self.one("SELECT count(*) FROM search_fts")[0]
        ):
            raise ValueError("索引一致性检查未通过")
