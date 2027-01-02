"""Zotero Domain classification & reorganization engine for Vault Atlas.

Policy:
- Collections = Domains ONLY (strict 2-level hierarchy: Major Domain / Sub-domain).
- Each top-level item has ONE primary Domain collection.
- Zero empty shell collections; zero project folders inside collections.
- Tags = Projects (e.g. `proj/chempilot`), preserving all existing user tags.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import secrets
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from collections import defaultdict
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

HOME = Path(__file__).resolve().parents[1]
TAXONOMY_PATH = HOME / "domain_taxonomy.json"
ZOTERO_KEY_ALPHABET = "23456789ABCDEFGHIJKLMNPQRSTUVWXZ"
EXCLUDED_ITEM_TYPES = ("attachment", "note", "annotation")


def _utc_timestamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def _generate_zotero_key(existing_keys: set[str]) -> str:
    for _ in range(1000):
        key = "".join(secrets.choice(ZOTERO_KEY_ALPHABET) for _ in range(8))
        if key not in existing_keys:
            existing_keys.add(key)
            return key
    raise RuntimeError("无法生成唯一的 8 位 Zotero key")


_utc_now_str = _utc_timestamp
_gen_zotero_key = _generate_zotero_key


def _is_zotero_running() -> bool:
    if os.name == "nt":
        proc = subprocess.run(
            ["tasklist", "/FI", "IMAGENAME eq zotero.exe", "/FO", "CSV", "/NH"],
            capture_output=True,
            text=True,
            check=False,
        )
        out = (proc.stdout or "").lower()
        return "zotero.exe" in out
    proc = subprocess.run(["pgrep", "-xi", "zotero"], capture_output=True, text=True, check=False)
    return proc.returncode == 0


def _resolve_zotero_source(k) -> tuple[Path, int, Path]:
    """Return (zotero_dir, library_id, home_dir)."""
    if k is not None:
        home = Path(k.home).resolve()
        src = k.sources.get("zotero") if hasattr(k, "sources") else None
        if src:
            return Path(src["path"]).resolve(), int(src.get("library", 1)), home
    return (Path.home() / "Zotero").resolve(), 1, HOME


def _load_taxonomy(path: Path = TAXONOMY_PATH) -> dict:
    return json.loads(path.read_text(encoding="utf-8-sig"))


def _load_overrides(overrides) -> dict[str, dict]:
    """Normalize overrides from None, JSON path, or dict into {item_key: {domain_group, sub_domain, projects}}."""
    if not overrides:
        return {}
    if isinstance(overrides, (str, Path)):
        raw = json.loads(Path(overrides).read_text(encoding="utf-8-sig"))
    elif isinstance(overrides, dict):
        raw = overrides
    else:
        raise ValueError("overrides 必须为 JSON 路径或字典")

    out: dict[str, dict] = {}
    for item_key, spec in raw.items():
        if isinstance(spec, str):
            parts = [p.strip() for p in spec.split("/", 1)]
            if len(parts) != 2 or not parts[0] or not parts[1]:
                raise ValueError(f"覆盖项 {item_key} 格式无效，应为 'group / sub': {spec!r}")
            out[item_key] = {"domain_group": parts[0], "sub_domain": parts[1], "projects": []}
        elif isinstance(spec, dict):
            grp = spec.get("domain_group") or spec.get("group")
            sub = spec.get("sub_domain") or spec.get("sub")
            if not grp or not sub:
                dom = spec.get("domain", "")
                parts = [p.strip() for p in dom.split("/", 1)]
                if len(parts) == 2:
                    grp, sub = parts
            if not grp or not sub:
                raise ValueError(f"覆盖项 {item_key} 缺少 domain_group/sub_domain")
            projs = [str(p).lstrip("#").strip() for p in spec.get("projects", []) if str(p).strip()]
            out[item_key] = {"domain_group": grp, "sub_domain": sub, "projects": projs}
        else:
            raise ValueError(f"覆盖项 {item_key} 类型无效")
    return out


@contextmanager
def _readonly_zotero_snapshot(zotero_dir: Path, work_dir: Path):
    """Copy zotero.sqlite (+wal/shm) to a private temp dir and open read-only."""
    names = ("zotero.sqlite", "zotero.sqlite-wal", "zotero.sqlite-shm")

    def stamp():
        return [
            (n, (zotero_dir / n).stat().st_size, (zotero_dir / n).stat().st_mtime_ns)
            for n in names
            if (zotero_dir / n).exists()
        ]

    for _ in range(3):
        with tempfile.TemporaryDirectory(dir=work_dir) as td:
            td_path = Path(td)
            before = stamp()
            if not before or before[0][0] != "zotero.sqlite":
                raise FileNotFoundError(f"未找到 Zotero 数据库: {zotero_dir / 'zotero.sqlite'}")
            for n, _, _ in before:
                shutil.copyfile(zotero_dir / n, td_path / n)
            if stamp() != before:
                continue
            db = sqlite3.connect(td_path / "zotero.sqlite")
            db.row_factory = sqlite3.Row
            try:
                db.execute("PRAGMA query_only=ON")
                if db.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                    raise ValueError("Zotero 快照完整性检查失败")
                yield db
            finally:
                db.close()
            return
    raise RuntimeError("Zotero 数据库正在变动，请稍后重试")


def _backup_zotero_db(zotero_dir: Path, home_dir: Path) -> Path:
    """Copy zotero.sqlite (and -wal/-shm if present) to .private/zotero_backups/."""
    backup_dir = home_dir / ".private" / "zotero_backups"
    backup_dir.mkdir(parents=True, exist_ok=True)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    dst_main = backup_dir / f"zotero_{ts}.sqlite"
    src_main = zotero_dir / "zotero.sqlite"
    if not src_main.exists():
        raise FileNotFoundError(f"未找到 Zotero 数据库: {src_main}")
    shutil.copy2(src_main, dst_main)
    for suffix in ("-wal", "-shm"):
        src_extra = zotero_dir / f"zotero.sqlite{suffix}"
        if src_extra.exists():
            shutil.copy2(src_extra, backup_dir / f"zotero_{ts}.sqlite{suffix}")
    return dst_main


def _read_zotero_state(db: sqlite3.Connection, library_id: int) -> tuple[dict, list[dict]]:
    """Read collections and all non-deleted top-level items from Zotero DB."""
    if not db.execute(
        "SELECT 1 FROM libraries WHERE libraryID=? AND type='user'", (library_id,)
    ).fetchone():
        raise ValueError(f"仅支持本机个人文库 (libraryID={library_id})")

    cols = [
        dict(r)
        for r in db.execute(
            """SELECT collectionID, collectionName, parentCollectionID, key, version, synced
               FROM collections WHERE libraryID=? ORDER BY collectionID""",
            (library_id,),
        )
    ]
    col_by_id = {c["collectionID"]: c for c in cols}

    def col_path(cid: int) -> str:
        parts = []
        seen = set()
        cur = cid
        while cur and cur in col_by_id and cur not in seen:
            seen.add(cur)
            parts.append(col_by_id[cur]["collectionName"])
            cur = col_by_id[cur]["parentCollectionID"]
        return " / ".join(reversed(parts))

    for c in cols:
        c["path"] = col_path(c["collectionID"])

    placeholders = ",".join("?" for _ in EXCLUDED_ITEM_TYPES)
    items_map = {}
    for r in db.execute(
        f"""SELECT i.itemID, i.key, it.typeName
            FROM items i
            JOIN itemTypes it USING(itemTypeID)
            WHERE i.libraryID=?
              AND i.itemID NOT IN (SELECT itemID FROM deletedItems)
              AND it.typeName NOT IN ({placeholders})
            ORDER BY i.itemID""",
        (library_id, *EXCLUDED_ITEM_TYPES),
    ):
        items_map[r["itemID"]] = dict(r)

    fields_map: dict[int, dict[str, str]] = defaultdict(dict)
    for r in db.execute(
        """SELECT id.itemID, f.fieldName, v.value
           FROM itemData id
           JOIN fields f USING(fieldID)
           JOIN itemDataValues v USING(valueID)"""
    ):
        if r["itemID"] in items_map and r["value"] is not None:
            fields_map[r["itemID"]][r["fieldName"]] = str(r["value"])

    item_cols: dict[int, list[str]] = defaultdict(list)
    for r in db.execute("SELECT collectionID, itemID FROM collectionItems"):
        if r["itemID"] in items_map and r["collectionID"] in col_by_id:
            item_cols[r["itemID"]].append(col_by_id[r["collectionID"]]["path"])

    item_tags: dict[int, list[str]] = defaultdict(list)
    for r in db.execute(
        """SELECT it.itemID, t.name
           FROM itemTags it
           JOIN tags t USING(tagID)
           ORDER BY t.name"""
    ):
        if r["itemID"] in items_map:
            item_tags[r["itemID"]].append(r["name"])

    items = []
    for iid, base in items_map.items():
        f = fields_map[iid]
        items.append(
            {
                "itemID": iid,
                "key": base["key"],
                "type": base["typeName"],
                "title": f.get("title") or base["key"],
                "journal": f.get("publicationTitle")
                or f.get("proceedingsTitle")
                or f.get("bookTitle")
                or "",
                "abstract": f.get("abstractNote") or "",
                "collections": sorted(set(item_cols[iid])),
                "tags": sorted(set(item_tags[iid])),
            }
        )

    return {"by_id": col_by_id, "all": cols}, items


def _term_in_text(term: str, text_lower: str) -> bool:
    t = term.lower().strip()
    if not t:
        return False
    # For short ASCII tokens (<= 4 chars like DFT, MOF, RL, MoE), enforce word boundaries
    if len(t) <= 4 and t.isascii() and t.isalnum():
        return re.search(rf"(?<![a-z0-9]){re.escape(t)}(?![a-z0-9])", text_lower) is not None
    return t in text_lower


def _detect_project_tags(item: dict, taxonomy: dict, override_projects: list[str]) -> list[str]:
    found: set[str] = set()
    # Preserve existing proj/* tags
    for t in item["tags"]:
        norm_t = t.lstrip("#").strip()
        if norm_t.lower().startswith("proj/"):
            found.add(norm_t)
    # Apply taxonomy project rules based on existing collections
    for rule in taxonomy.get("project_rules", []):
        tag = rule["tag"]
        subs = rule.get("collection_substrings", [])
        if any(any(sub in c for sub in subs) for c in item["collections"]):
            found.add(tag)
    for p in override_projects:
        found.add(p)
    return sorted(found)


def classify_items(
    items: list[dict],
    taxonomy: dict,
    *,
    reorganize_all: bool = False,
    overrides: dict[str, dict] | None = None,
) -> list[dict]:
    """Classify top-level Zotero items into a strict 2-level Domain taxonomy."""
    overrides = overrides or {}
    valid_pairs: set[tuple[str, str]] = set()
    valid_paths: set[str] = set()
    domain_specs: list[dict] = []

    for g_idx, grp in enumerate(taxonomy["groups"]):
        g_name = grp["name"]
        for s_idx, sub in enumerate(grp["subdomains"]):
            s_name = sub["name"]
            valid_pairs.add((g_name, s_name))
            valid_paths.add(f"{g_name} / {s_name}")
            domain_specs.append(
                {
                    "group": g_name,
                    "sub": s_name,
                    "path": f"{g_name} / {s_name}",
                    "order": (g_idx, s_idx),
                    "legacy_collections": sub.get("legacy_collections", {}),
                    "tags": {t.lower() for t in sub.get("tags", [])},
                    "keywords": sub.get("keywords", []),
                }
            )

    fallback_group, fallback_sub = taxonomy["fallback_domain"]
    if (fallback_group, fallback_sub) not in valid_pairs:
        raise ValueError(f"fallback_domain 不在分类树中: {taxonomy['fallback_domain']}")
    low_threshold = float(taxonomy.get("low_confidence_threshold", 5.0))

    results: list[dict] = []
    for item in items:
        key = item["key"]
        existing_cols = item["collections"]
        ov = overrides.get(key)
        project_tags = _detect_project_tags(item, taxonomy, ov["projects"] if ov else [])

        # Incremental mode: preserve items already cleanly in recognized taxonomy collection(s)
        if not reorganize_all and not ov and existing_cols and all(c in valid_paths for c in existing_cols):
            first = existing_cols[0]
            g_name, s_name = [p.strip() for p in first.split(" / ", 1)]
            results.append(
                {
                    "itemID": item["itemID"],
                    "key": key,
                    "title": item["title"],
                    "domain_group": g_name,
                    "sub_domain": s_name,
                    "domain": first,
                    "projects": project_tags,
                    "old_collections": existing_cols,
                    "score": 100.0,
                    "reason": "kept_existing_taxonomy",
                    "action": "keep",
                    "low_confidence": False,
                }
            )
            continue

        if ov:
            g_name, s_name = ov["domain_group"], ov["sub_domain"]
            if (g_name, s_name) not in valid_pairs:
                raise ValueError(f"覆盖项 {key} 指向未知领域: {g_name} / {s_name}")
            target_path = f"{g_name} / {s_name}"
            changed = existing_cols != [target_path] or any(
                p not in item["tags"] for p in project_tags
            )
            results.append(
                {
                    "itemID": item["itemID"],
                    "key": key,
                    "title": item["title"],
                    "domain_group": g_name,
                    "sub_domain": s_name,
                    "domain": target_path,
                    "projects": project_tags,
                    "old_collections": existing_cols,
                    "score": 999.0,
                    "reason": "manual_override",
                    "action": "reassign" if changed else "keep",
                    "low_confidence": False,
                }
            )
            continue

        title_l = item["title"].lower()
        journal_l = item["journal"].lower()
        abstract_l = item["abstract"].lower()
        tags_l = {t.lower() for t in item["tags"]}

        best_spec = None
        best_score = -1.0
        best_reasons: list[str] = []

        for spec in domain_specs:
            score = 0.0
            reasons: list[str] = []

            # 1. Existing collection exact match (take highest matching weight per domain)
            col_best = 0.0
            col_hit = None
            for c in existing_cols:
                if c == spec["path"]:
                    if 12.0 > col_best:
                        col_best = 12.0
                        col_hit = c
                w = spec["legacy_collections"].get(c, 0.0)
                if w > col_best:
                    col_best = float(w)
                    col_hit = c
            if col_best > 0:
                score += col_best
                reasons.append(f"col:{col_hit}({col_best:.1f})")

            # 2. Tag hits (capped to avoid tag spam dominating collection/title)
            tag_hits = sorted(tags_l & spec["tags"])
            if tag_hits:
                t_score = min(6.0, 2.0 * len(tag_hits))
                score += t_score
                reasons.append(f"tags:{','.join(tag_hits[:3])}({t_score:.1f})")

            # 3. Keyword hits across title (x1.5), journal (x0.8), abstract (x0.5)
            kw_score = 0.0
            kw_hits: list[str] = []
            for term, weight in spec["keywords"]:
                w = float(weight)
                hit_w = 0.0
                if _term_in_text(term, title_l):
                    hit_w = max(hit_w, w * 1.5)
                if journal_l and _term_in_text(term, journal_l):
                    hit_w = max(hit_w, w * 0.8)
                if abstract_l and _term_in_text(term, abstract_l):
                    hit_w = max(hit_w, w * 0.5)
                if hit_w > 0:
                    kw_score += hit_w
                    kw_hits.append(term)
            if kw_score > 0:
                # Cap keyword contribution gently so extreme abstract length doesn't distort
                capped_kw = min(14.0, kw_score)
                score += capped_kw
                reasons.append(f"kw:{','.join(kw_hits[:3])}({capped_kw:.1f})")

            if score > best_score:
                best_score = score
                best_spec = spec
                best_reasons = reasons

        if best_spec is None or best_score <= 0.0:
            g_name, s_name = fallback_group, fallback_sub
            reason = "fallback_default"
            best_score = 0.0
        else:
            g_name, s_name = best_spec["group"], best_spec["sub"]
            reason = "; ".join(best_reasons[:3])

        target_path = f"{g_name} / {s_name}"
        changed = existing_cols != [target_path] or any(
            p not in item["tags"] for p in project_tags
        )
        results.append(
            {
                "itemID": item["itemID"],
                "key": key,
                "title": item["title"],
                "domain_group": g_name,
                "sub_domain": s_name,
                "domain": target_path,
                "projects": project_tags,
                "old_collections": existing_cols,
                "score": round(best_score, 2),
                "reason": reason,
                "action": "reassign" if changed else "keep",
                "low_confidence": best_score < low_threshold,
            }
        )

    return results


def _apply_plan(
    zotero_dir: Path,
    library_id: int,
    home_dir: Path,
    taxonomy: dict,
    plan_items: list[dict],
    *,
    reorganize_all: bool,
) -> dict:
    """Execute transactional reorganization on ~/Zotero/zotero.sqlite with safety rails."""
    if _is_zotero_running():
        raise RuntimeError("检测到 Zotero (zotero.exe) 正在运行，请先完全关闭 Zotero 后再执行 --apply")

    backup_path = _backup_zotero_db(zotero_dir, home_dir)
    db_path = zotero_dir / "zotero.sqlite"
    ts = _utc_timestamp()

    # Determine which target (group, sub) collections are actually needed (zero empty shells)
    needed_pairs: set[tuple[str, str]] = {
        (p["domain_group"], p["sub_domain"]) for p in plan_items
    }
    needed_groups: list[str] = [
        g["name"] for g in taxonomy["groups"] if any(gp == g["name"] for gp, _ in needed_pairs)
    ]

    db = sqlite3.connect(db_path, timeout=30)
    db.row_factory = sqlite3.Row
    try:
        db.execute("PRAGMA foreign_keys = ON")
        db.execute("BEGIN IMMEDIATE")

        # Existing keys to prevent collision
        existing_keys: set[str] = {
            r[0]
            for r in db.execute(
                "SELECT key FROM collections WHERE libraryID=? UNION SELECT key FROM items WHERE libraryID=?",
                (library_id, library_id),
            )
        }

        # Map existing collections by (parentCollectionID, collectionName)
        existing_cols: dict[tuple[int | None, str], int] = {
            (r["parentCollectionID"], r["collectionName"]): r["collectionID"]
            for r in db.execute(
                "SELECT collectionID, parentCollectionID, collectionName FROM collections WHERE libraryID=?",
                (library_id,),
            )
        }

        def ensure_collection(name: str, parent_id: int | None) -> int:
            lookup = (parent_id, name)
            if lookup in existing_cols:
                return existing_cols[lookup]
            new_key = _generate_zotero_key(existing_keys)
            cur = db.execute(
                """INSERT INTO collections
                   (collectionName, parentCollectionID, clientDateModified, libraryID, key, version, clientVersion, synced)
                   VALUES (?, ?, ?, ?, ?, 0, 0, 0)""",
                (name, parent_id, ts, library_id, new_key),
            )
            cid = int(cur.lastrowid)
            existing_cols[lookup] = cid
            return cid

        # 1. Create / reuse 2-level Domain collections
        group_ids: dict[str, int] = {}
        sub_ids: dict[tuple[str, str], int] = {}
        keep_collection_ids: set[int] = set()

        for g_name in needed_groups:
            gid = ensure_collection(g_name, None)
            group_ids[g_name] = gid
            keep_collection_ids.add(gid)

        for grp in taxonomy["groups"]:
            g_name = grp["name"]
            if g_name not in group_ids:
                continue
            for sub in grp["subdomains"]:
                s_name = sub["name"]
                if (g_name, s_name) in needed_pairs:
                    sid = ensure_collection(s_name, group_ids[g_name])
                    sub_ids[(g_name, s_name)] = sid
                    keep_collection_ids.add(sid)

        # 2. Ensure project tags exist in `tags`
        all_proj_tags = sorted({t for p in plan_items for t in p["projects"]})
        tag_id_map: dict[str, int] = {}
        for tname in all_proj_tags:
            row = db.execute("SELECT tagID FROM tags WHERE name=?", (tname,)).fetchone()
            if row:
                tag_id_map[tname] = int(row["tagID"])
            else:
                cur = db.execute(
                    "INSERT INTO tags (name, nameNormalized) VALUES (?, ?)",
                    (tname, tname.lower()),
                )
                tag_id_map[tname] = int(cur.lastrowid)

        # 3. Reassign collectionItems and attach project tags
        modified_item_ids: set[int] = set()
        for p in plan_items:
            iid = p["itemID"]
            target_cid = sub_ids[(p["domain_group"], p["sub_domain"])]

            if reorganize_all or p["action"] == "reassign":
                cur_cids = {
                    r[0]
                    for r in db.execute(
                        "SELECT collectionID FROM collectionItems WHERE itemID=?", (iid,)
                    )
                }
                if cur_cids != {target_cid}:
                    db.execute("DELETE FROM collectionItems WHERE itemID=?", (iid,))
                    db.execute(
                        "INSERT INTO collectionItems (collectionID, itemID, orderIndex) VALUES (?, ?, 0)",
                        (target_cid, iid),
                    )
                    modified_item_ids.add(iid)

            for tname in p["projects"]:
                tid = tag_id_map[tname]
                exists = db.execute(
                    "SELECT 1 FROM itemTags WHERE itemID=? AND tagID=?", (iid, tid)
                ).fetchone()
                if not exists:
                    db.execute(
                        "INSERT INTO itemTags (itemID, tagID, type) VALUES (?, ?, 0)",
                        (iid, tid),
                    )
                    modified_item_ids.add(iid)

        # Update timestamps & synced=0 for touched items (NEVER touch items.key)
        if modified_item_ids:
            db.executemany(
                "UPDATE items SET dateModified=?, clientDateModified=?, synced=0 WHERE itemID=?",
                [(ts, ts, iid) for iid in modified_item_ids],
            )

        # Mark kept collections as unsynced if newly touched
        if keep_collection_ids:
            db.executemany(
                "UPDATE collections SET clientDateModified=?, synced=0 WHERE collectionID=?",
                [(ts, cid) for cid in keep_collection_ids],
            )

        # 4. Remove emptied legacy collections (deepest first)
        removed_collections: list[str] = []
        if reorganize_all:
            all_cols = [
                dict(r)
                for r in db.execute(
                    "SELECT collectionID, collectionName, parentCollectionID FROM collections WHERE libraryID=?",
                    (library_id,),
                )
            ]
            by_id = {c["collectionID"]: c for c in all_cols}

            def depth(cid: int) -> int:
                d = 0
                cur = cid
                seen = set()
                while cur in by_id and by_id[cur]["parentCollectionID"] and cur not in seen:
                    seen.add(cur)
                    cur = by_id[cur]["parentCollectionID"]
                    d += 1
                return d

            legacy_cols = [c for c in all_cols if c["collectionID"] not in keep_collection_ids]
            legacy_cols.sort(key=lambda c: -depth(c["collectionID"]))
            for c in legacy_cols:
                cid = c["collectionID"]
                has_items = db.execute(
                    """SELECT 1 FROM collectionItems
                       WHERE collectionID=?
                         AND itemID NOT IN (SELECT itemID FROM deletedItems)
                       LIMIT 1""",
                    (cid,),
                ).fetchone()
                if has_items:
                    raise RuntimeError(f"旧集合 {c['collectionName']} (id={cid}) 仍含条目，中止删除")
                db.execute("DELETE FROM collections WHERE collectionID=?", (cid,))
                removed_collections.append(c["collectionName"])

        db.commit()

        # 5. Post-commit integrity & foreign key checks
        integrity = db.execute("PRAGMA integrity_check").fetchall()
        integrity_vals = [r[0] for r in integrity]
        if integrity_vals != ["ok"]:
            raise RuntimeError(f"PRAGMA integrity_check 失败: {integrity_vals}")

        fk_errors = [dict(r) for r in db.execute("PRAGMA foreign_key_check").fetchall()]
        if fk_errors:
            raise RuntimeError(f"PRAGMA foreign_key_check 发现外键异常: {fk_errors[:5]}")

        return {
            "backup_path": str(backup_path),
            "modified_items": len(modified_item_ids),
            "removed_collections_count": len(removed_collections),
            "integrity_check": "ok",
            "foreign_key_check": "ok",
        }
    except BaseException:
        if db.in_transaction:
            db.rollback()
        raise
    finally:
        db.close()


def run_zotero_domains(
    k,
    apply: bool = False,
    reorganize_all: bool = False,
    overrides=None,
    preview_limit: int = 20,
) -> dict:
    """Plan or apply Zotero Domain reorganization.

    Returns a JSON-serializable summary dict.
    """
    zotero_dir, library_id, home_dir = _resolve_zotero_source(k)
    taxonomy = _load_taxonomy(home_dir / "domain_taxonomy.json")
    override_map = _load_overrides(overrides)

    with _readonly_zotero_snapshot(zotero_dir, home_dir) as db:
        col_info, items = _read_zotero_state(db, library_id)

    plan_items = classify_items(
        items,
        taxonomy,
        reorganize_all=reorganize_all,
        overrides=override_map,
    )

    # Summarize counts per Domain group & sub-domain (preserving taxonomy order)
    domain_counts: dict[str, dict] = {}
    for grp in taxonomy["groups"]:
        g_name = grp["name"]
        subs = {sub["name"]: 0 for sub in grp["subdomains"]}
        domain_counts[g_name] = {"total": 0, "subs": subs}

    project_tag_counts: dict[str, int] = defaultdict(int)
    reassigned = []
    low_confidence = []

    for p in plan_items:
        g_name = p["domain_group"]
        s_name = p["sub_domain"]
        domain_counts[g_name]["total"] += 1
        domain_counts[g_name]["subs"][s_name] += 1
        for pt in p["projects"]:
            project_tag_counts[pt] += 1
        if p["action"] == "reassign":
            reassigned.append(p)
        if p["low_confidence"]:
            low_confidence.append(
                {
                    "key": p["key"],
                    "title": p["title"],
                    "domain": p["domain"],
                    "score": p["score"],
                    "reason": p["reason"],
                    "old_collections": p["old_collections"],
                }
            )

    existing_paths = {c["path"] for c in col_info["all"]}
    needed_paths = set()
    for grp in taxonomy["groups"]:
        g_name = grp["name"]
        if domain_counts[g_name]["total"] > 0:
            needed_paths.add(g_name)
        for sub in grp["subdomains"]:
            s_name = sub["name"]
            if domain_counts[g_name]["subs"][s_name] > 0:
                needed_paths.add(f"{g_name} / {s_name}")

    collections_to_create = sorted(needed_paths - existing_paths)
    collections_to_remove = (
        sorted(existing_paths - needed_paths) if reorganize_all else []
    )

    sample_reassignments = [
        {
            "key": p["key"],
            "title": p["title"],
            "from": p["old_collections"],
            "to": p["domain"],
            "projects": p["projects"],
            "score": p["score"],
            "reason": p["reason"],
        }
        for p in reassigned[: max(0, int(preview_limit))]
    ]

    result = {
        "mode": "apply" if apply else "plan",
        "reorganize_all": bool(reorganize_all),
        "zotero_db": str(zotero_dir / "zotero.sqlite"),
        "backup_path": None,
        "total_items": len(plan_items),
        "processed_items": len(reassigned),
        "unchanged_items": len(plan_items) - len(reassigned),
        "unfiled_after": sum(1 for p in plan_items if not p["domain"]),
        "domain_counts": domain_counts,
        "project_tag_counts": dict(sorted(project_tag_counts.items())),
        "collections_to_create": collections_to_create,
        "collections_to_remove": collections_to_remove,
        "sample_reassignments": sample_reassignments,
        "low_confidence": low_confidence,
        "errors": [],
    }

    if apply:
        apply_info = _apply_plan(
            zotero_dir,
            library_id,
            home_dir,
            taxonomy,
            plan_items,
            reorganize_all=reorganize_all,
        )
        result["backup_path"] = apply_info["backup_path"]
        result["apply_summary"] = apply_info

    return result


OVERRIDES_REL = ".private/domain_overrides.json"


def get_taxonomy_options(home_dir: Path | None = None) -> list[dict]:
    """Return ordered list of {name, subdomains: [str]} for UI dropdowns."""
    base = Path(home_dir) if home_dir else Path(__file__).resolve().parent.parent
    tax = _load_taxonomy(base / "domain_taxonomy.json")
    return [
        {
            "name": g["name"],
            "subdomains": [s["name"] for s in g.get("subdomains", [])],
        }
        for g in tax.get("groups", [])
    ]


def _overrides_file(home_dir: Path | None = None) -> Path:
    base = Path(home_dir) if home_dir else Path(__file__).resolve().parent.parent
    return base / OVERRIDES_REL


def load_pending_overrides(home_dir: Path | None = None) -> dict[str, dict]:
    p = _overrides_file(home_dir)
    if not p.is_file():
        return {}
    try:
        data = json.loads(p.read_text(encoding="utf-8-sig"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def save_pending_overrides(home_dir: Path | None, data: dict[str, dict]) -> None:
    p = _overrides_file(home_dir)
    p.parent.mkdir(parents=True, exist_ok=True)
    if not data:
        if p.exists():
            p.unlink()
        return
    p.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def normalize_projects(raw) -> list[str]:
    """Normalize project tag input (list or comma-separated str) into deduplicated proj/* tags."""
    if raw is None:
        return []
    parts: list[str] = []
    if isinstance(raw, str):
        parts = [x.strip() for x in re.split(r"[,，;；\n]+", raw) if x.strip()]
    elif isinstance(raw, list):
        for x in raw:
            if isinstance(x, str) and x.strip():
                parts.append(x.strip())
    out: list[str] = []
    seen: set[str] = set()
    for p in parts:
        cleaned = p.lstrip("#").strip()
        if not cleaned:
            continue
        if not cleaned.lower().startswith("proj/"):
            cleaned = "proj/" + cleaned
        low = cleaned.lower()
        if low not in seen:
            seen.add(low)
            out.append(low)
    return sorted(out)


def _validate_domain_pair(taxonomy: dict, domain_group: str, sub_domain: str) -> tuple[str, str]:
    for g in taxonomy.get("groups", []):
        if g["name"] == domain_group:
            for s in g.get("subdomains", []):
                if s["name"] == sub_domain:
                    return g["name"], s["name"]
    raise ValueError(f"未知的 Domain 组合：{domain_group} / {sub_domain}")


def _update_atlas_node_domain(
    k, item_key: str, domain_group: str, sub_domain: str, projects: list[str], queued: bool = False
) -> dict:
    """Update a Zotero record node in kb.sqlite immediately so Atlas UI reflects edits."""
    uid = item_key if item_key.startswith("zotero:") else f"zotero:{item_key}"
    row = k.db.execute(
        "SELECT title, tags_json, extra FROM nodes WHERE uid=?", (uid,)
    ).fetchone()
    if not row:
        raise KeyError(uid)
    title = row["title"] or ""
    old_tags = json.loads(row["tags_json"] or "[]")
    extra = json.loads(row["extra"] or "{}")

    old_domains = set(extra.get("domains") or [])
    if extra.get("domain"):
        old_domains.add(extra["domain"])
    if extra.get("domain_group"):
        old_domains.add(extra["domain_group"])
    old_projs = set(extra.get("projects") or [])

    full_domain = f"{domain_group} / {sub_domain}"
    extra["domain_group"] = domain_group
    extra["domain"] = full_domain
    extra["domains"] = [full_domain]
    extra["projects"] = list(projects)
    if queued:
        extra["pending_zotero_override"] = True
    else:
        extra.pop("pending_zotero_override", None)

    # Rebuild tags_json preserving non-domain, non-proj tags
    preserved = [
        t
        for t in old_tags
        if t not in old_domains
        and t not in old_projs
        and not t.lstrip("#").lower().startswith("proj/")
    ]
    merged: list[str] = []
    seen: set[str] = set()
    for t in [*preserved, domain_group, full_domain, *projects]:
        if t and t not in seen:
            seen.add(t)
            merged.append(t)

    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    k.db.execute(
        "UPDATE nodes SET tags_json=?, extra=?, updated_at=? WHERE uid=?",
        (json.dumps(merged, ensure_ascii=False), json.dumps(extra, ensure_ascii=False), now, uid),
    )
    return {"uid": uid, "title": title, "domain_group": domain_group, "domain": full_domain, "projects": projects}


def _apply_item_edits_to_zotero(
    zotero_dir: Path,
    library_id: int,
    home_dir: Path,
    taxonomy: dict,
    edits: dict[str, dict],
) -> dict:
    """Apply a dict of {item_key: {domain_group, sub_domain, projects}} to Zotero SQLite safely."""
    if _is_zotero_running():
        raise RuntimeError("请先关闭 Zotero 桌面端后再写入 Zotero 数据库。")

    src_db = zotero_dir / "zotero.sqlite"
    if not src_db.is_file():
        raise FileNotFoundError(f"未找到 Zotero 数据库: {src_db}")

    backup_path = _backup_zotero_db(zotero_dir, home_dir)
    db = sqlite3.connect(str(src_db), timeout=10.0)
    db.row_factory = sqlite3.Row
    try:
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("BEGIN IMMEDIATE")

        existing_keys = {
            r["key"]
            for r in db.execute("SELECT key FROM collections WHERE libraryID=?", (library_id,))
        }
        ts = _utc_now_str()

        def ensure_collection(name: str, parent_id: int | None) -> int:
            if parent_id is None:
                row = db.execute(
                    "SELECT collectionID FROM collections WHERE libraryID=? AND collectionName=? AND parentCollectionID IS NULL",
                    (library_id, name),
                ).fetchone()
            else:
                row = db.execute(
                    "SELECT collectionID FROM collections WHERE libraryID=? AND collectionName=? AND parentCollectionID=?",
                    (library_id, name, parent_id),
                ).fetchone()
            if row:
                return int(row["collectionID"])
            new_key = _gen_zotero_key(existing_keys)
            existing_keys.add(new_key)
            cur = db.execute(
                """INSERT INTO collections
                   (collectionName, parentCollectionID, clientDateModified, libraryID, key, version, synced)
                   VALUES (?, ?, ?, ?, ?, 0, 0)""",
                (name, parent_id, ts, library_id, new_key),
            )
            return int(cur.lastrowid)

        def ensure_tag(tname: str) -> int:
            row = db.execute("SELECT tagID FROM tags WHERE name=?", (tname,)).fetchone()
            if row:
                return int(row["tagID"])
            cur = db.execute(
                "INSERT INTO tags (name, nameNormalized) VALUES (?, ?)",
                (tname, tname.lower()),
            )
            return int(cur.lastrowid)

        applied_keys: list[str] = []
        missing_keys: list[str] = []
        touched_cids: set[int] = set()

        for raw_key, spec in edits.items():
            item_key = raw_key.split(":", 1)[1] if raw_key.startswith("zotero:") else raw_key
            g_name, s_name = _validate_domain_pair(
                taxonomy, spec["domain_group"], spec["sub_domain"]
            )
            projects = normalize_projects(spec.get("projects", []))

            irow = db.execute(
                """SELECT itemID FROM items
                   WHERE libraryID=? AND key=?
                     AND itemID NOT IN (SELECT itemID FROM deletedItems)""",
                (library_id, item_key),
            ).fetchone()
            if not irow:
                missing_keys.append(item_key)
                continue
            iid = int(irow["itemID"])

            gid = ensure_collection(g_name, None)
            sid = ensure_collection(s_name, gid)
            touched_cids.update((gid, sid))

            # Move item to the single target Domain collection
            db.execute("DELETE FROM collectionItems WHERE itemID=?", (iid,))
            db.execute(
                "INSERT INTO collectionItems (collectionID, itemID, orderIndex) VALUES (?, ?, 0)",
                (sid, iid),
            )

            # Sync proj/* tags (preserve all non-proj/* tags)
            existing_item_tags = [
                dict(r)
                for r in db.execute(
                    """SELECT it.tagID, t.name
                       FROM itemTags it JOIN tags t ON it.tagID=t.tagID
                       WHERE it.itemID=?""",
                    (iid,),
                )
            ]
            want_proj = set(projects)
            have_proj: set[str] = set()
            for et in existing_item_tags:
                t_norm = (et["name"] or "").lstrip("#").lower()
                if t_norm.startswith("proj/"):
                    if t_norm not in want_proj:
                        db.execute(
                            "DELETE FROM itemTags WHERE itemID=? AND tagID=?",
                            (iid, et["tagID"]),
                        )
                    else:
                        have_proj.add(t_norm)
            for pname in sorted(want_proj - have_proj):
                tid = ensure_tag(pname)
                db.execute(
                    "INSERT OR IGNORE INTO itemTags (itemID, tagID, type) VALUES (?, ?, 0)",
                    (iid, tid),
                )

            db.execute(
                "UPDATE items SET dateModified=?, clientDateModified=?, synced=0 WHERE itemID=?",
                (ts, ts, iid),
            )
            applied_keys.append(item_key)

        if touched_cids:
            db.executemany(
                "UPDATE collections SET clientDateModified=?, synced=0 WHERE collectionID=?",
                [(ts, cid) for cid in touched_cids],
            )

        db.commit()

        integrity = [r[0] for r in db.execute("PRAGMA integrity_check").fetchall()]
        if integrity != ["ok"]:
            raise RuntimeError(f"Zotero 完整性校验失败: {integrity}")
        fk_errors = [dict(r) for r in db.execute("PRAGMA foreign_key_check").fetchall()]
        if fk_errors:
            raise RuntimeError(f"Zotero 外键校验异常: {fk_errors[:3]}")

        return {
            "backup_path": str(backup_path),
            "applied_count": len(applied_keys),
            "applied_keys": applied_keys,
            "missing_keys": missing_keys,
            "integrity_check": "ok",
        }
    except BaseException:
        if db.in_transaction:
            db.rollback()
        raise
    finally:
        db.close()


def edit_item_domain(
    k,
    uid_or_key: str,
    domain_group: str,
    sub_domain: str,
    projects=None,
) -> dict:
    """Edit one Zotero item's Domain and project tags.

    - If Zotero is closed: writes directly to Zotero SQLite (with backup) + updates Atlas kb.sqlite.
    - If Zotero is running: queues into `.private/domain_overrides.json` + optimistically updates Atlas kb.sqlite.
    """
    zotero_dir, library_id, home_dir = _resolve_zotero_source(k)
    taxonomy = _load_taxonomy(home_dir / "domain_taxonomy.json")
    g_name, s_name = _validate_domain_pair(taxonomy, domain_group, sub_domain)
    proj_list = normalize_projects(projects)
    item_key = uid_or_key.split(":", 1)[1] if uid_or_key.startswith("zotero:") else uid_or_key

    pending = load_pending_overrides(home_dir)
    if _is_zotero_running():
        pending[item_key] = {
            "domain_group": g_name,
            "sub_domain": s_name,
            "projects": proj_list,
            "updated_at": _utc_now_str(),
        }
        save_pending_overrides(home_dir, pending)
        node_info = _update_atlas_node_domain(k, item_key, g_name, s_name, proj_list, queued=True)
        return {
            "mode": "queued",
            "message": f"Zotero 正在运行，已暂存微调（待应用 {len(pending)} 条）；关闭 Zotero 后点击「应用暂存微调」即可双端落库。",
            "item": node_info,
            "pending_overrides_count": len(pending),
        }

    apply_info = _apply_item_edits_to_zotero(
        zotero_dir,
        library_id,
        home_dir,
        taxonomy,
        {item_key: {"domain_group": g_name, "sub_domain": s_name, "projects": proj_list}},
    )
    if item_key in pending:
        pending.pop(item_key, None)
        save_pending_overrides(home_dir, pending)
    node_info = _update_atlas_node_domain(k, item_key, g_name, s_name, proj_list, queued=False)
    return {
        "mode": "live",
        "message": "已同步写入 Zotero 与知识星图。",
        "item": node_info,
        "backup_path": apply_info["backup_path"],
        "pending_overrides_count": len(pending),
    }


def batch_edit_items_domain(
    k,
    uids: list[str],
    domain_group: str | None = None,
    sub_domain: str | None = None,
    add_projects=None,
    remove_projects=None,
) -> dict:
    """Batch-edit Domain and/or project tags for up to 200 Zotero items.

    - If Zotero is running: queues all computed target edits into `.private/domain_overrides.json`
      and optimistically updates Atlas `kb.sqlite`.
    - If Zotero is closed: applies all edits to Zotero SQLite in a single transaction with ONE
      backup, clears applied keys from `domain_overrides.json`, and updates Atlas `kb.sqlite`.
    """
    if not isinstance(uids, list):
        raise ValueError("uids 必须为非空列表")

    item_keys: list[str] = []
    seen_keys: set[str] = set()
    for raw in uids:
        if not isinstance(raw, str):
            raise ValueError("uids 中包含非字符串项")
        s = raw.strip()
        if not s:
            continue
        if ":" in s:
            if not s.startswith("zotero:"):
                raise ValueError(f"仅支持 Zotero 条目：{s}")
            key = s.split(":", 1)[1].strip()
        else:
            key = s
        if not key:
            raise ValueError(f"无效的 Zotero UID：{s}")
        if key not in seen_keys:
            seen_keys.add(key)
            item_keys.append(key)

    if not item_keys:
        raise ValueError("uids 不能为空")
    if len(item_keys) > 200:
        raise ValueError("单次批量微调最多支持 200 篇文献")

    if domain_group is not None and not isinstance(domain_group, str):
        raise ValueError("domain_group 必须为字符串")
    if sub_domain is not None and not isinstance(sub_domain, str):
        raise ValueError("sub_domain 必须为字符串")

    dg_clean = (domain_group or "").strip() or None
    sd_clean = (sub_domain or "").strip() or None
    if bool(dg_clean) != bool(sd_clean):
        raise ValueError("更改领域时必须同时提供 domain_group 和 sub_domain")

    add_projs = normalize_projects(add_projects)
    rem_projs = set(normalize_projects(remove_projects))
    has_domain_change = bool(dg_clean and sd_clean)
    has_proj_change = bool(add_projs or rem_projs)
    if not has_domain_change and not has_proj_change:
        raise ValueError("请至少提供目标领域 (domain_group + sub_domain) 或项目标签变更 (add_projects / remove_projects)")

    zotero_dir, library_id, home_dir = _resolve_zotero_source(k)
    taxonomy = _load_taxonomy(home_dir / "domain_taxonomy.json")
    target_dg: str | None = None
    target_sd: str | None = None
    if has_domain_change:
        target_dg, target_sd = _validate_domain_pair(taxonomy, dg_clean, sd_clean)

    fallback_dg, fallback_sd = taxonomy["fallback_domain"]
    pending = load_pending_overrides(home_dir)

    computed_edits: dict[str, dict] = {}
    missing_keys: list[str] = []

    for item_key in item_keys:
        uid = f"zotero:{item_key}"
        row = k.db.execute("SELECT extra FROM nodes WHERE uid=?", (uid,)).fetchone()
        if not row:
            missing_keys.append(item_key)
            continue
        extra = json.loads(row["extra"] or "{}")

        if has_domain_change:
            dg, sd = target_dg, target_sd
        else:
            cur_dg = (extra.get("domain_group") or "").strip()
            cur_dom = (extra.get("domain") or "").strip()
            cur_sd = ""
            if cur_dom and " / " in cur_dom:
                p_dg, p_sd = [p.strip() for p in cur_dom.split(" / ", 1)]
                cur_dg = cur_dg or p_dg
                cur_sd = p_sd
            try:
                dg, sd = _validate_domain_pair(taxonomy, cur_dg, cur_sd)
            except ValueError:
                ov = pending.get(item_key)
                if isinstance(ov, dict):
                    try:
                        dg, sd = _validate_domain_pair(
                            taxonomy, ov.get("domain_group", ""), ov.get("sub_domain", "")
                        )
                    except ValueError:
                        dg, sd = fallback_dg, fallback_sd
                else:
                    dg, sd = fallback_dg, fallback_sd

        cur_projs = normalize_projects(extra.get("projects") or [])
        merged_projs = sorted((set(cur_projs) - rem_projs) | set(add_projs))
        computed_edits[item_key] = {
            "domain_group": dg,
            "sub_domain": sd,
            "projects": merged_projs,
        }

    if not computed_edits:
        raise KeyError(f"zotero:{item_keys[0]}")

    if _is_zotero_running():
        ts = _utc_now_str()
        updated_items: list[dict] = []
        for item_key, spec in computed_edits.items():
            pending[item_key] = {
                "domain_group": spec["domain_group"],
                "sub_domain": spec["sub_domain"],
                "projects": spec["projects"],
                "updated_at": ts,
            }
            node_info = _update_atlas_node_domain(
                k, item_key, spec["domain_group"], spec["sub_domain"], spec["projects"], queued=True
            )
            updated_items.append(node_info)
        save_pending_overrides(home_dir, pending)
        return {
            "mode": "queued",
            "edited_count": len(updated_items),
            "pending_overrides_count": len(pending),
            "items": updated_items,
            "missing_keys": missing_keys,
            "message": f"Zotero 正在运行，已暂存 {len(updated_items)} 篇文献微调（共待应用 {len(pending)} 条）；关闭 Zotero 后点击「应用暂存微调」即可双端落库。",
        }

    apply_info = _apply_item_edits_to_zotero(
        zotero_dir, library_id, home_dir, taxonomy, computed_edits
    )
    pending_changed = False
    updated_items = []
    for item_key in apply_info["applied_keys"]:
        spec = computed_edits[item_key]
        if item_key in pending:
            pending.pop(item_key, None)
            pending_changed = True
        node_info = _update_atlas_node_domain(
            k, item_key, spec["domain_group"], spec["sub_domain"], spec["projects"], queued=False
        )
        updated_items.append(node_info)
    if pending_changed:
        save_pending_overrides(home_dir, pending)

    all_missing = sorted(set(missing_keys) | set(apply_info.get("missing_keys") or []))
    return {
        "mode": "live",
        "edited_count": len(updated_items),
        "backup_path": apply_info["backup_path"],
        "pending_overrides_count": len(pending),
        "items": updated_items,
        "missing_keys": all_missing,
        "message": f"已将 {len(updated_items)} 篇文献微调同步写入 Zotero 与知识星图。",
    }


def apply_pending_overrides(k) -> dict:
    """Apply all queued overrides in `.private/domain_overrides.json` to Zotero + Atlas."""
    zotero_dir, library_id, home_dir = _resolve_zotero_source(k)
    taxonomy = _load_taxonomy(home_dir / "domain_taxonomy.json")
    pending = load_pending_overrides(home_dir)
    if not pending:
        return {
            "applied_count": 0,
            "pending_overrides_count": 0,
            "message": "当前没有待应用的暂存微调。",
        }
    apply_info = _apply_item_edits_to_zotero(zotero_dir, library_id, home_dir, taxonomy, pending)
    for item_key in apply_info["applied_keys"]:
        spec = pending.get(item_key)
        if spec:
            try:
                _update_atlas_node_domain(
                    k,
                    item_key,
                    spec["domain_group"],
                    spec["sub_domain"],
                    normalize_projects(spec.get("projects", [])),
                    queued=False,
                )
            except KeyError:
                pass
        pending.pop(item_key, None)
    save_pending_overrides(home_dir, pending)
    return {
        "applied_count": apply_info["applied_count"],
        "missing_keys": apply_info["missing_keys"],
        "backup_path": apply_info["backup_path"],
        "pending_overrides_count": len(pending),
        "message": f"已将 {apply_info['applied_count']} 条暂存微调写入 Zotero 并同步图谱。",
    }


def sync_zotero_domains_fast(k) -> dict:
    """Fast (<1s) sync of Zotero collections (Domains) and proj/* tags into kb.sqlite."""
    zotero_dir, library_id, home_dir = _resolve_zotero_source(k)
    with _readonly_zotero_snapshot(zotero_dir, home_dir) as db:
        _, items = _read_zotero_state(db, library_id)

    changed = 0
    checked = 0
    for it in items:
        item_key = it["key"]
        uid = f"zotero:{item_key}"
        row = k.db.execute(
            "SELECT tags_json, extra FROM nodes WHERE uid=?", (uid,)
        ).fetchone()
        if not row:
            continue
        checked += 1
        old_tags = json.loads(row["tags_json"] or "[]")
        extra = json.loads(row["extra"] or "{}")

        col_paths = sorted(it.get("collections") or [])
        primary = col_paths[0] if col_paths else ""
        domain_group = primary.split(" / ")[0] if primary else ""
        projects = sorted(
            {
                t.lstrip("#").lower()
                for t in (it.get("tags") or [])
                if t.lstrip("#").lower().startswith("proj/")
            }
        )

        if (
            extra.get("domain_group", "") == domain_group
            and extra.get("domain", "") == primary
            and (extra.get("domains") or []) == col_paths
            and (extra.get("projects") or []) == projects
            and not extra.get("pending_zotero_override")
        ):
            continue

        old_domains = set(extra.get("domains") or [])
        if extra.get("domain"):
            old_domains.add(extra["domain"])
        if extra.get("domain_group"):
            old_domains.add(extra["domain_group"])
        old_projs = set(extra.get("projects") or [])

        if domain_group:
            extra["domain_group"] = domain_group
        else:
            extra.pop("domain_group", None)
        if primary:
            extra["domain"] = primary
        else:
            extra.pop("domain", None)
        if col_paths:
            extra["domains"] = col_paths
        else:
            extra.pop("domains", None)
        if projects:
            extra["projects"] = projects
        else:
            extra.pop("projects", None)
        extra.pop("pending_zotero_override", None)

        preserved = [
            t
            for t in old_tags
            if t not in old_domains
            and t not in old_projs
            and not t.lstrip("#").lower().startswith("proj/")
        ]
        merged: list[str] = []
        seen: set[str] = set()
        for t in [*preserved, *( [domain_group] if domain_group else [] ), *col_paths, *projects]:
            if t and t not in seen:
                seen.add(t)
                merged.append(t)

        now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
        k.db.execute(
            "UPDATE nodes SET tags_json=?, extra=?, updated_at=? WHERE uid=?",
            (json.dumps(merged, ensure_ascii=False), json.dumps(extra, ensure_ascii=False), now, uid),
        )
        changed += 1

    return {"checked": checked, "changed": changed}


# ---------------------------------------------------------------------------
# Controlled Self-Evolution: Low-Confidence Taxonomy Proposals (Scheme B)
# ---------------------------------------------------------------------------

_PROPOSAL_STOPWORDS = {
    "the", "and", "for", "with", "from", "that", "this", "into", "over", "under",
    "using", "used", "based", "via", "through", "between", "within", "across",
    "study", "studies", "method", "methods", "approach", "approaches", "model",
    "models", "modeling", "system", "systems", "analysis", "review", "survey",
    "towards", "toward", "novel", "new", "high", "large", "small", "fast",
    "efficient", "accurate", "improved", "enhanced", "general", "universal",
    "deep", "learning", "neural", "network", "networks", "data", "driven",
    "design", "prediction", "predicting", "discovery", "framework", "benchmark",
    "performance", "properties", "property", "effect", "effects", "role",
    "mechanism", "mechanisms", "application", "applications", "theory",
    "structure", "structures", "dynamics", "state", "states", "energy",
    "surface", "reaction", "reactions", "chemical", "chemistry", "molecular",
    "molecules", "materials", "material", "quantum", "science", "scientific",
    "research", "基于", "研究", "方法", "模型", "分析", "综述", "系统", "设计",
}


def _proposals_path(home_dir: Path | None = None) -> Path:
    root = Path(home_dir).resolve() if home_dir else HOME
    return root / ".private" / "taxonomy_proposals.json"


def load_taxonomy_proposals(home_dir: Path | None = None) -> dict:
    p = _proposals_path(home_dir)
    if not p.is_file():
        return {"proposals": [], "dismissed_ids": [], "updated_at": None}
    try:
        data = json.loads(p.read_text(encoding="utf-8-sig"))
        if isinstance(data, dict):
            data.setdefault("proposals", [])
            data.setdefault("dismissed_ids", [])
            return data
    except Exception:
        pass
    return {"proposals": [], "dismissed_ids": [], "updated_at": None}


def _save_taxonomy_proposals(home_dir: Path | None, data: dict) -> None:
    p = _proposals_path(home_dir)
    p.parent.mkdir(parents=True, exist_ok=True)
    data["updated_at"] = _utc_timestamp()
    p.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def _extract_topic_terms(title: str) -> set[str]:
    terms: set[str] = set()
    if not title:
        return terms
    for m in re.finditer(r"[A-Za-z][A-Za-z0-9\-]{2,}", title):
        tok = m.group(0).lower().strip("-")
        if len(tok) >= 4 and tok not in _PROPOSAL_STOPWORDS:
            terms.add(tok)
        elif len(tok) == 3 and m.group(0).isupper() and tok not in _PROPOSAL_STOPWORDS:
            terms.add(tok)
    for m in re.finditer(r"[\u4e00-\u9fff]{2,6}", title):
        seg = m.group(0)
        if seg not in _PROPOSAL_STOPWORDS:
            terms.add(seg)
    return terms


def detect_taxonomy_proposals(
    plan_items: list[dict],
    home_dir: Path | None = None,
    *,
    min_cluster_size: int = 3,
    persist: bool = True,
) -> dict:
    """Cluster low-confidence / fallback papers to propose new controlled sub-domains."""
    import hashlib

    store = load_taxonomy_proposals(home_dir)
    dismissed = set(store.get("dismissed_ids") or [])
    existing_by_id = {p["id"]: p for p in store.get("proposals") or [] if isinstance(p, dict) and p.get("id")}

    low_items = [
        p for p in plan_items if p.get("low_confidence") or p.get("reason") == "fallback_default"
    ]
    if len(low_items) < min_cluster_size:
        pending = [p for p in existing_by_id.values() if p.get("status") == "pending"]
        return {"pending_count": len(pending), "proposals": pending, "low_confidence_total": len(low_items)}

    term_to_indices: dict[str, set[int]] = defaultdict(set)
    item_terms: list[set[str]] = []
    for idx, p in enumerate(low_items):
        tset = _extract_topic_terms(p.get("title") or "")
        item_terms.append(tset)
        for tok in tset:
            term_to_indices[tok].add(idx)

    # Candidate seed terms appearing in >= min_cluster_size low-confidence papers
    frequent_terms = sorted(
        ((len(idxs), tok, idxs) for tok, idxs in term_to_indices.items() if len(idxs) >= min_cluster_size),
        key=lambda x: (-x[0], x[1]),
    )

    used_items: set[int] = set()
    new_proposals: list[dict] = []
    for _, seed_term, idxs in frequent_terms:
        cluster = sorted(idxs - used_items)
        if len(cluster) < min_cluster_size:
            continue
        # Rank shared terms inside this cluster
        freq: dict[str, int] = defaultdict(int)
        group_votes: dict[str, int] = defaultdict(int)
        for i in cluster:
            for tok in item_terms[i]:
                freq[tok] += 1
            grp = low_items[i].get("domain_group")
            if grp:
                group_votes[grp] += 1
        top_terms = [
            tok for tok, cnt in sorted(freq.items(), key=lambda kv: (-kv[1], kv[0])) if cnt >= 2
        ][:6]
        if not top_terms:
            top_terms = [seed_term]

        sig = hashlib.sha1("|".join(sorted(top_terms[:3])).encode("utf-8")).hexdigest()[:8]
        pid = f"prop_{sig}"
        if pid in dismissed:
            used_items.update(cluster)
            continue
        if pid in existing_by_id and existing_by_id[pid].get("status") == "approved":
            used_items.update(cluster)
            continue

        suggested_group = (
            max(group_votes.items(), key=lambda kv: kv[1])[0]
            if group_votes
            else "99 · 通识与课程资料"
        )
        suggested_sub = " / ".join(top_terms[:2]).title() if top_terms else seed_term.title()
        prop = {
            "id": pid,
            "status": "pending",
            "suggested_group": suggested_group,
            "suggested_sub": suggested_sub,
            "keywords": top_terms,
            "paper_count": len(cluster),
            "sample_papers": [
                {"key": low_items[i]["key"], "title": low_items[i]["title"]}
                for i in cluster[:8]
            ],
            "detected_at": _utc_timestamp(),
        }
        existing_by_id[pid] = prop
        new_proposals.append(prop)
        used_items.update(cluster)

    all_props = sorted(
        existing_by_id.values(),
        key=lambda x: (x.get("status") != "pending", -int(x.get("paper_count", 0)), x.get("id", "")),
    )
    if persist:
        store["proposals"] = all_props
        store["dismissed_ids"] = sorted(dismissed)
        _save_taxonomy_proposals(home_dir, store)

    pending = [p for p in all_props if p.get("status") == "pending"]
    return {
        "pending_count": len(pending),
        "new_detected": len(new_proposals),
        "low_confidence_total": len(low_items),
        "proposals": pending,
    }


def dismiss_taxonomy_proposal(home_dir: Path | None, proposal_id: str) -> dict:
    store = load_taxonomy_proposals(home_dir)
    dismissed = set(store.get("dismissed_ids") or [])
    dismissed.add(proposal_id)
    found = False
    for p in store.get("proposals") or []:
        if p.get("id") == proposal_id:
            p["status"] = "dismissed"
            found = True
    store["dismissed_ids"] = sorted(dismissed)
    _save_taxonomy_proposals(home_dir, store)
    return {"ok": True, "proposal_id": proposal_id, "found": found, "status": "dismissed"}


def approve_taxonomy_proposal(
    k,
    proposal_id: str,
    *,
    group_name: str | None = None,
    sub_name: str | None = None,
    keywords: list[str] | None = None,
    apply: bool = False,
) -> dict:
    """Approve a pending taxonomy proposal, expand domain_taxonomy.json, and optionally apply."""
    home_dir = Path(k.home).resolve() if (k is not None and hasattr(k, "home")) else _resolve_zotero_source(k)[2]
    store = load_taxonomy_proposals(home_dir)
    target = next((p for p in store.get("proposals") or [] if p.get("id") == proposal_id), None)
    if not target:
        raise KeyError(f"未找到提案 {proposal_id}")

    grp = (group_name or target.get("suggested_group") or "").strip()
    sub = (sub_name or target.get("suggested_sub") or "").strip()
    kws = [str(w).strip() for w in (keywords if keywords is not None else target.get("keywords") or []) if str(w).strip()]
    if not grp or not sub:
        raise ValueError("必须提供有效的 group_name 和 sub_name")

    tax_path = home_dir / "domain_taxonomy.json"
    taxonomy = _load_taxonomy(tax_path)

    # Backup taxonomy before modifying
    bak_dir = home_dir / ".private" / "backups"
    bak_dir.mkdir(parents=True, exist_ok=True)
    bak_path = bak_dir / f"domain_taxonomy_{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}.json"
    shutil.copy2(tax_path, bak_path)

    group_obj = next((g for g in taxonomy.get("groups", []) if g.get("name") == grp), None)
    if group_obj is None:
        group_obj = {"name": grp, "subdomains": []}
        taxonomy.setdefault("groups", []).append(group_obj)

    sub_obj = next((s for s in group_obj.get("subdomains", []) if s.get("name") == sub), None)
    if sub_obj is None:
        group_obj.setdefault("subdomains", []).append(
            {"name": sub, "keywords": kws, "weight": 3.0}
        )
    else:
        existing_kws = list(sub_obj.get("keywords") or [])
        for w in kws:
            if w not in existing_kws:
                existing_kws.append(w)
        sub_obj["keywords"] = existing_kws

    tax_path.write_text(json.dumps(taxonomy, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    target["status"] = "approved"
    target["approved_group"] = grp
    target["approved_sub"] = sub
    target["approved_at"] = _utc_timestamp()
    _save_taxonomy_proposals(home_dir, store)

    out = {
        "ok": True,
        "proposal_id": proposal_id,
        "group": grp,
        "sub_domain": sub,
        "keywords": kws,
        "taxonomy_backup": str(bak_path),
        "applied": False,
    }
    if apply:
        if _is_zotero_running():
            out["note"] = "词表已扩容，但 Zotero 正在运行；关闭 Zotero 后下次巡检或运行 zotero-domains --apply 将自动归类。"
        else:
            res = run_zotero_domains(k, apply=True, reorganize_all=False)
            sync_fast = sync_zotero_domains_fast(k) if k is not None else None
            out["applied"] = True
            out["apply_result"] = {
                "processed_items": res.get("processed_items", 0),
                "synced_fast": bool(sync_fast),
            }
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Zotero Domain 分类与重组引擎")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--plan", action="store_true", help="只读预览分类计划（默认）")
    mode.add_argument("--apply", action="store_true", help="执行迁移（先备份并校验 Zotero 未运行）")
    parser.add_argument(
        "--reorganize-all",
        action="store_true",
        help="全量重组所有条目并清理旧集合（默认仅处理未归类或非标准集合条目）",
    )
    parser.add_argument("--overrides", help="可选 JSON 覆盖文件路径")
    parser.add_argument("--preview-limit", type=int, default=20, help="预览变更条数上限")
    args = parser.parse_args(argv)

    res = run_zotero_domains(
        None,
        apply=bool(args.apply),
        reorganize_all=bool(args.reorganize_all),
        overrides=args.overrides,
        preview_limit=args.preview_limit,
    )
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
