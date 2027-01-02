"""Deterministic Vault Atlas maintenance: main drift sync, MinerU hot promotion, and orphan PNG audit."""

import os
import re
import time
from datetime import UTC, datetime
from pathlib import Path

import mineru
from core import clean_path, sha
from inventory import sync, walk
from references import reconcile
from search import embed

_PAGE_PNG = re.compile(r"^p(\d{4})_(\d+)\.png$", re.I)
_SKIP_CACHE_DIRS = {"assets", "mineru_raw", "snapshots"}


def check_main_drift(k):
    """Compare eligible main-vault Markdown files on disk against nodes in SQLite."""
    s = k.sources.get("main")
    if not s or not s["path"].is_dir():
        raise FileNotFoundError("main")

    db_notes = {
        r["uid"]: {"path": r["path"], "content_hash": r["content_hash"]}
        for r in k.db.execute(
            "SELECT uid, path, content_hash FROM nodes WHERE source_id='main' AND node_type='note'"
        )
    }

    disk_hashes = {}
    read_errors = []
    for uid, rel, _ in walk(s, k.cfg.get("exclude_pdf_pattern")):
        try:
            p = clean_path(s["path"], rel)
            disk_hashes[uid] = sha(p)
        except (OSError, ValueError) as exc:
            read_errors.append({"uid": uid, "path": rel, "error": str(exc), "type": type(exc).__name__})

    disk_uids = set(disk_hashes)
    db_uids = set(db_notes)
    added = sorted(disk_uids - db_uids)
    deleted = sorted(db_uids - disk_uids)
    hash_drift = sorted(
        u for u in (disk_uids & db_uids) if disk_hashes[u] != db_notes[u]["content_hash"]
    )
    return {
        "disk_files": len(disk_hashes),
        "db_notes": len(db_notes),
        "added": added,
        "deleted": deleted,
        "hash_drift": hash_drift,
        "read_errors": read_errors,
        "has_drift": bool(added or deleted or hash_drift),
    }


def collect_pending_promotions(k, limit=0):
    """Find draft pages eligible for MinerU hot-tier promotion and group into <=5-page batches."""
    theta = k.cfg["theta"]
    rows = k.db.execute(
        """SELECT book_uid, pdf_page, hit_count, pinned
           FROM page_cache
           WHERE cache_status='draft' AND (hit_count>=? OR pinned=1)
           ORDER BY book_uid, pdf_page""",
        (theta,),
    ).fetchall()

    total_pending = len(rows)
    selected = rows[:limit] if limit and limit > 0 else rows

    batches = []
    for r in selected:
        uid = r["book_uid"]
        page = int(r["pdf_page"])
        if (
            batches
            and batches[-1]["book_uid"] == uid
            and page == batches[-1]["end_page"] + 1
            and batches[-1]["pages_count"] < 5
        ):
            batches[-1]["end_page"] = page
            batches[-1]["pages"].append(page)
            batches[-1]["pages_count"] += 1
        else:
            batches.append(
                {
                    "book_uid": uid,
                    "start_page": page,
                    "end_page": page,
                    "pages": [page],
                    "pages_count": 1,
                }
            )
    return total_pending, len(selected), batches


def _normalize_cache_rel(home, raw_path):
    if not raw_path:
        return None
    text = str(raw_path).strip().replace("\\", "/")
    if not text:
        return None
    p = Path(text)
    if p.is_absolute():
        try:
            return p.resolve().relative_to(home).as_posix()
        except ValueError:
            return text
    while text.startswith("./"):
        text = text[2:]
    return text


def scan_orphan_pngs(k, recent_limit=20):
    """Scan .book_cache for rendered page PNGs not committed in page_cache.png_path."""
    committed = set()
    for (raw_path,) in k.db.execute(
        "SELECT png_path FROM page_cache WHERE png_path IS NOT NULL AND png_path<>''"
    ):
        rel = _normalize_cache_rel(k.home, raw_path)
        if rel:
            committed.add(rel.casefold())

    cache_root = k.home / ".book_cache"
    total_rendered = 0
    orphans = []

    if cache_root.is_dir():
        for base, dirs, files in os.walk(cache_root):
            dirs[:] = sorted(d for d in dirs if d.casefold() not in _SKIP_CACHE_DIRS)
            for name in files:
                m = _PAGE_PNG.fullmatch(name)
                if not m:
                    continue
                dpi = int(m.group(2))
                if dpi == 85:
                    continue
                p = Path(base) / name
                rel = p.relative_to(k.home).as_posix()
                total_rendered += 1
                if rel.casefold() not in committed:
                    try:
                        st = p.stat()
                        mtime_ns = st.st_mtime_ns
                        mtime_iso = datetime.fromtimestamp(st.st_mtime, UTC).isoformat(
                            timespec="seconds"
                        )
                    except OSError:
                        mtime_ns = 0
                        mtime_iso = None
                    orphans.append((mtime_ns, rel, mtime_iso))

    orphans.sort(key=lambda item: (-item[0], item[1]))
    cap = max(0, int(recent_limit))
    return {
        "total_rendered_pngs": total_rendered,
        "committed_png_paths": len(committed),
        "orphan_count": len(orphans),
        "recent_orphans": [
            {"path": rel, "mtime": mtime_iso} for _, rel, mtime_iso in orphans[:cap]
        ],
    }


def maintain_zotero_domains(k, *, dry_run=False, no_domains=False):
    """Safely auto-classify newly added uncategorized Zotero papers when Zotero is closed."""
    if "zotero" not in getattr(k, "sources", {}):
        return {"pending_unclassified": 0, "applied": 0, "skipped_reason": "zotero_not_configured"}
    import zotero_domains

    try:
        zotero_dir, _, _ = zotero_domains._resolve_zotero_source(k)
        if not (zotero_dir / "zotero.sqlite").is_file():
            return {
                "pending_unclassified": 0,
                "applied": 0,
                "skipped_reason": "zotero_inaccessible",
            }
        plan = zotero_domains.run_zotero_domains(k, apply=False, reorganize_all=False, preview_limit=10)
    except Exception as exc:
        return {
            "pending_unclassified": 0,
            "applied": 0,
            "skipped_reason": "zotero_inaccessible",
            "error": str(exc),
        }

    pending = int(plan.get("processed_items", 0))
    # Detect emerging low-confidence clusters for self-evolving taxonomy proposals (Scheme B)
    proposals_summary = None
    try:
        zotero_dir, library_id, home_dir = zotero_domains._resolve_zotero_source(k)
        taxonomy = zotero_domains._load_taxonomy(home_dir / "domain_taxonomy.json")
        with zotero_domains._readonly_zotero_snapshot(zotero_dir, home_dir) as zdb:
            _, zitems = zotero_domains._read_zotero_state(zdb, library_id)
        plan_items = zotero_domains.classify_items(zitems, taxonomy, reorganize_all=False)
        proposals_summary = zotero_domains.detect_taxonomy_proposals(
            plan_items, home_dir, persist=not dry_run
        )
    except Exception:
        proposals_summary = None

    if pending == 0:
        return {
            "total_items": plan.get("total_items", 0),
            "pending_unclassified": 0,
            "applied": 0,
            "taxonomy_proposals": proposals_summary,
            "skipped_reason": "up_to_date",
        }
    if dry_run:
        return {
            "total_items": plan.get("total_items", 0),
            "pending_unclassified": pending,
            "applied": 0,
            "sample": plan.get("sample_reassignments", []),
            "taxonomy_proposals": proposals_summary,
            "skipped_reason": "dry_run",
        }
    if no_domains:
        return {
            "total_items": plan.get("total_items", 0),
            "pending_unclassified": pending,
            "applied": 0,
            "taxonomy_proposals": proposals_summary,
            "skipped_reason": "no_domains",
        }
    if zotero_domains._is_zotero_running():
        return {
            "total_items": plan.get("total_items", 0),
            "pending_unclassified": pending,
            "applied": 0,
            "sample": plan.get("sample_reassignments", []),
            "taxonomy_proposals": proposals_summary,
            "skipped_reason": "zotero_running",
            "note": f"检测到 {pending} 篇未归类新论文，但 Zotero 正在运行；关闭 Zotero 后下次巡检将自动归类。",
        }
    try:
        res = zotero_domains.run_zotero_domains(k, apply=True, reorganize_all=False, preview_limit=10)
        sync_fast = zotero_domains.sync_zotero_domains_fast(k)
        return {
            "total_items": res.get("total_items", 0),
            "pending_unclassified": pending,
            "applied": int(res.get("apply_summary", {}).get("modified_items", pending)),
            "sample": res.get("sample_reassignments", []),
            "taxonomy_proposals": proposals_summary,
            "synced_fast": bool(sync_fast),
            "skipped_reason": None,
        }
    except Exception as exc:
        return {
            "total_items": plan.get("total_items", 0),
            "pending_unclassified": pending,
            "applied": 0,
            "skipped_reason": "apply_error",
            "error": str(exc),
        }


def run_maintain(
    k,
    *,
    dry_run=False,
    no_promote=False,
    no_align=False,
    no_domains=False,
    limit=0,
    recent_orphans=20,
    embed_titles=False,
    restore_fn=None,
    archive_fn=None,
):
    """Run deterministic Vault Atlas maintenance and return a structured JSON report."""
    started = time.monotonic()

    # 1. Main vault drift check & auto-sync
    drift = check_main_drift(k)
    main_section = {**drift, "synced": False}
    if drift["has_drift"] and not dry_run:
        if restore_fn is not None:
            restore_fn(k)
        main_section["sync"] = sync(k, "main", False)
        main_section["synced"] = True
        if k.cfg.get("e5"):
            main_section["embed"] = embed(k)
        if archive_fn is not None:
            archive_fn(k)
        if embed_titles:
            import title_search

            main_section["title_embed"] = title_search.embed_titles(k)

    # 2. Pending hot-tier promotion (draft -> MinerU hot)
    total_pending, selected_pages, batches = collect_pending_promotions(k, limit=limit)
    cfg = mineru.load_config(k)
    promotion = {
        "theta": k.cfg["theta"],
        "total_pending_pages": total_pending,
        "selected_pages": selected_pages,
        "planned_batches": batches,
        "token_configured": cfg["token_configured"],
        "promoted_pages": 0,
        "succeeded": [],
        "failed": [],
        "reconciled": False,
        "skipped_reason": None,
    }

    if dry_run:
        promotion["skipped_reason"] = "dry_run"
    elif no_promote:
        promotion["skipped_reason"] = "no_promote"
    elif not batches:
        promotion["skipped_reason"] = "no_pending_pages"
    elif not cfg["token_configured"]:
        promotion["skipped_reason"] = "mineru_token_not_configured"
    else:
        for batch in batches:
            k.db.execute("SAVEPOINT mineru_batch")
            try:
                res = mineru.run_mineru(
                    k,
                    batch["book_uid"],
                    batch["start_page"],
                    end_page=batch["end_page"],
                )
                k.db.execute("RELEASE mineru_batch")
                committed_pages = [p["pdf_page"] for p in res.get("pages", [])]
                promotion["promoted_pages"] += len(committed_pages)
                promotion["succeeded"].append(
                    {
                        "book_uid": batch["book_uid"],
                        "start_page": batch["start_page"],
                        "end_page": batch["end_page"],
                        "committed_pages": committed_pages,
                        "assets_count": len(res.get("assets", [])),
                        "job": res.get("job"),
                    }
                )
            except Exception as exc:
                k.db.execute("ROLLBACK TO mineru_batch")
                k.db.execute("RELEASE mineru_batch")
                promotion["failed"].append(
                    {
                        "book_uid": batch["book_uid"],
                        "start_page": batch["start_page"],
                        "end_page": batch["end_page"],
                        "error": str(exc),
                        "type": type(exc).__name__,
                    }
                )
        if promotion["succeeded"]:
            reconcile(k)
            promotion["reconciled"] = True

    # 3. Uncommitted orphan PNG scan
    orphans = scan_orphan_pngs(k, recent_limit=recent_orphans)

    # 4. Sync Markdown Paper Cards (Research/Cards/*.md) when not dry-run
    cards_summary = None
    if not dry_run:
        import paper_cards

        cards_summary = paper_cards.sync_paper_cards(k)

    # 5. Incremental OpenAlex citation alignment for newly added Zotero papers
    import library_edges

    oa_summary = library_edges.update(k, apply=not (dry_run or no_align), limit=500)

    # 6. Safe incremental Zotero Domain auto-classification (only when Zotero is closed)
    domains_summary = maintain_zotero_domains(k, dry_run=dry_run, no_domains=no_domains)

    return {
        "dry_run": dry_run,
        "no_promote": no_promote,
        "no_align": no_align,
        "no_domains": no_domains,
        "limit": limit,
        "main_vault": main_section,
        "hot_promotion": promotion,
        "orphan_pngs": orphans,
        "paper_cards": cards_summary,
        "oa_sync": oa_summary,
        "zotero_domains": domains_summary,
        "seconds": round(time.monotonic() - started, 3),
    }
