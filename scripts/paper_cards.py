"""Markdown-backed 5-slot Paper Cards (`Research/Cards/*.md`) indexed into Vault Atlas SQLite."""

import hashlib
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

CARDS_DIR_REL = "Research/Cards"

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS paper_cards (
    uid TEXT PRIMARY KEY,
    zotero_key TEXT NOT NULL,
    path TEXT NOT NULL,
    title TEXT DEFAULT '',
    doi TEXT DEFAULT '',
    domain TEXT DEFAULT '',
    projects_json TEXT DEFAULT '[]',
    card_status TEXT DEFAULT 'ai_distilled',
    problem TEXT DEFAULT '',
    mechanisms TEXT DEFAULT '',
    limitations TEXT DEFAULT '',
    open_problems TEXT DEFAULT '',
    links_json TEXT DEFAULT '[]',
    content_hash TEXT DEFAULT '',
    updated_at TEXT DEFAULT ''
)
"""

_SLOT_MAP = [
    ("problem", ("核心问题", "问题与假设", "problem", "core assumption")),
    ("mechanisms", ("有效机制", "mechanism", "what works")),
    ("limitations", ("失效边界", "局限", "limitation", "where it breaks", "failure")),
    ("open_problems", ("未解问题", "遗留", "open problem")),
    ("links", ("强类型关联", "关联", "typed link", "links")),
]


def ensure_table(db) -> None:
    db.execute(SCHEMA_SQL)


def _vault_root(k) -> Path:
    s = k.sources.get("main")
    if s and s.get("path"):
        return Path(s["path"]).resolve()
    return (k.home / "../..").resolve()


def _parse_frontmatter(raw: str) -> tuple[dict, str]:
    """Minimal stdlib YAML frontmatter parser supporting scalar keys and '- item' lists."""
    text = raw.lstrip("\ufeff")
    if not text.startswith("---"):
        return {}, text
    end = text.find("\n---", 3)
    if end == -1:
        return {}, text
    fm_block = text[3:end].strip()
    body = text[end + 4 :].lstrip("\r\n")
    meta: dict = {}
    cur_list_key: str | None = None
    for line in fm_block.splitlines():
        if not line.strip() or line.strip().startswith("#"):
            continue
        m_item = re.match(r"^\s*-\s+(.*)$", line)
        if m_item and cur_list_key:
            val = m_item.group(1).strip().strip('"').strip("'")
            meta.setdefault(cur_list_key, []).append(val)
            continue
        m_kv = re.match(r"^([A-Za-z0-9_-]+)\s*:\s*(.*)$", line)
        if m_kv:
            key = m_kv.group(1).strip()
            val = m_kv.group(2).strip()
            if not val:
                meta[key] = []
                cur_list_key = key
            elif val.startswith("[") and val.endswith("]"):
                inner = val[1:-1].strip()
                items = [
                    x.strip().strip('"').strip("'")
                    for x in inner.split(",")
                    if x.strip()
                ]
                meta[key] = items
                cur_list_key = None
            else:
                meta[key] = val.strip('"').strip("'")
                cur_list_key = None
    return meta, body


def _match_slot(heading: str) -> str | None:
    low = heading.lower()
    for slot, keywords in _SLOT_MAP:
        if any(kw in low for kw in keywords):
            return slot
    return None


def _parse_links(raw_links: str) -> list[dict]:
    """Extract typed links with 1-line rationale from the links section."""
    out: list[dict] = []
    for line in raw_links.splitlines():
        s = line.strip()
        if not s or not s.startswith(("-", "*", "•")):
            continue
        s = re.sub(r"^[-*•]\s*", "", s).strip()
        rel_m = re.match(r"`?([a-z_]+)`?\s*(?:→|->|:)\s*(.+)$", s, re.I)
        rel = rel_m.group(1).lower() if rel_m else "related"
        rest = rel_m.group(2).strip() if rel_m else s
        target = ""
        target_kind = "note"
        wl = re.search(r"\[\[([^\]|#]+)(?:#[^\]|]+)?(?:\|[^\]]+)?\]\]", rest)
        zk = re.search(r"\b(zotero:[A-Z0-9]{8})\b", rest)
        if zk:
            target = zk.group(1)
            target_kind = "zotero"
        elif wl:
            target = wl.group(1).strip()
            target_kind = "note"
        if not target:
            continue
        reason = rest
        reason = re.sub(r"`?zotero:[A-Z0-9]{8}`?", "", reason)
        reason = re.sub(r"\[\[[^\]]+\]\]", "", reason)
        reason = re.sub(r"^[\s（(：:—–\-]+", "", reason)
        reason = re.sub(r"[\s）)]+$", "", reason).strip()
        out.append({"rel": rel, "target": target, "target_kind": target_kind, "reason": reason})
    return out


def parse_card_file(path: Path, vault_root: Path) -> dict | None:
    raw = path.read_text(encoding="utf-8", errors="ignore")
    chash = hashlib.sha256(raw.encode("utf-8")).hexdigest()
    meta, body = _parse_frontmatter(raw)

    zkey = str(meta.get("zotero_key") or "").strip()
    if not zkey:
        m = re.search(r"([A-Z0-9]{8})\.md$", path.name)
        if m:
            zkey = m.group(1)
    if not zkey:
        return None
    uid = zkey if zkey.startswith("zotero:") else f"zotero:{zkey}"
    zkey_clean = uid.split(":", 1)[1]

    # Split body by ### headings
    sections: dict[str, list[str]] = {
        "problem": [],
        "mechanisms": [],
        "limitations": [],
        "open_problems": [],
        "links": [],
    }
    cur_slot: str | None = None
    for line in body.splitlines():
        m_h = re.match(r"^#{2,4}\s+(.+)$", line.strip())
        if m_h:
            cur_slot = _match_slot(m_h.group(1).strip())
            continue
        if cur_slot:
            sections[cur_slot].append(line)

    projects = meta.get("projects") or []
    if isinstance(projects, str):
        projects = [x.strip() for x in projects.split(",") if x.strip()]

    status = str(meta.get("card_status") or "ai_distilled").strip().lower()
    if status not in ("ai_distilled", "verified", "draft"):
        status = "ai_distilled"

    rel_path = path.relative_to(vault_root).as_posix()
    links = _parse_links("\n".join(sections["links"]))
    return {
        "uid": uid,
        "zotero_key": zkey_clean,
        "path": rel_path,
        "title": str(meta.get("title") or path.stem).strip(),
        "doi": str(meta.get("doi") or "").strip(),
        "domain": str(meta.get("domain") or "").strip(),
        "projects_json": json.dumps(projects, ensure_ascii=False),
        "card_status": status,
        "problem": "\n".join(sections["problem"]).strip(),
        "mechanisms": "\n".join(sections["mechanisms"]).strip(),
        "limitations": "\n".join(sections["limitations"]).strip(),
        "open_problems": "\n".join(sections["open_problems"]).strip(),
        "links_json": json.dumps(links, ensure_ascii=False),
        "content_hash": chash,
        "updated_at": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"),
    }


def sync_paper_cards(k) -> dict:
    """Scan `<vault>/Research/Cards/*.md` and sync into `paper_cards` table."""
    ensure_table(k.db)
    vroot = _vault_root(k)
    cards_dir = vroot / CARDS_DIR_REL
    existing = {
        r["uid"]: (r["content_hash"], r["path"])
        for r in k.db.execute("SELECT uid, content_hash, path FROM paper_cards")
    }
    seen_uids: set[str] = set()
    added = 0
    updated = 0
    verified = 0
    ai_distilled = 0

    if cards_dir.is_dir():
        for md_file in sorted(cards_dir.glob("*.md")):
            card = parse_card_file(md_file, vroot)
            if not card:
                continue
            uid = card["uid"]
            seen_uids.add(uid)
            if card["card_status"] == "verified":
                verified += 1
            else:
                ai_distilled += 1
            if existing.get(uid) == (card["content_hash"], card["path"]):
                continue
            if uid in existing:
                updated += 1
            else:
                added += 1
            k.db.execute(
                """INSERT OR REPLACE INTO paper_cards
                   (uid, zotero_key, path, title, doi, domain, projects_json, card_status,
                    problem, mechanisms, limitations, open_problems, links_json, content_hash, updated_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    card["uid"],
                    card["zotero_key"],
                    card["path"],
                    card["title"],
                    card["doi"],
                    card["domain"],
                    card["projects_json"],
                    card["card_status"],
                    card["problem"],
                    card["mechanisms"],
                    card["limitations"],
                    card["open_problems"],
                    card["links_json"],
                    card["content_hash"],
                    card["updated_at"],
                ),
            )

    deleted_uids = sorted(set(existing) - seen_uids)
    for uid in deleted_uids:
        k.db.execute("DELETE FROM paper_cards WHERE uid=?", (uid,))

    return {
        "cards_dir": str(cards_dir),
        "total": len(seen_uids),
        "added": added,
        "updated": updated,
        "deleted": len(deleted_uids),
        "verified": verified,
        "ai_distilled": ai_distilled,
    }


def get_paper_card(k, uid: str) -> dict | None:
    """Return structured 5-slot paper card for a Zotero node, or None."""
    try:
        row = k.db.execute("SELECT * FROM paper_cards WHERE uid=?", (uid,)).fetchone()
    except Exception:
        return None
    if not row:
        return None
    vroot = _vault_root(k)
    vault_name = vroot.name
    rel = row["path"]
    obsidian_url = f"obsidian://open?vault={quote(vault_name)}&file={quote(rel)}"
    return {
        "uid": row["uid"],
        "zotero_key": row["zotero_key"],
        "path": rel,
        "obsidian_url": obsidian_url,
        "title": row["title"],
        "doi": row["doi"],
        "domain": row["domain"],
        "projects": json.loads(row["projects_json"] or "[]"),
        "card_status": row["card_status"],
        "problem": row["problem"],
        "mechanisms": row["mechanisms"],
        "limitations": row["limitations"],
        "open_problems": row["open_problems"],
        "links": json.loads(row["links_json"] or "[]"),
        "updated_at": row["updated_at"],
    }
