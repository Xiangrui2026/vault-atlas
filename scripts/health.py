"""Read-only integrity checks for the SQLite graph, viewer and backing evidence."""

import json

from core import HOME, IDS, PROTECTED, digest
from graph import Graph


def audit(k):
    k.check()
    errors = {}
    if k.one("PRAGMA quick_check")[0] != "ok":
        errors["sqlite"] = True
    checks = {
        "mismatched_fts": """SELECT count(*) FROM docs d LEFT JOIN search_fts f ON d.id=f.rowid
            WHERE f.uid IS NULL OR d.uid!=f.uid""",
        "unindexed_nodes": "SELECT count(*) FROM nodes n LEFT JOIN docs d ON n.uid=d.uid WHERE d.uid IS NULL",
        "invalid_ranges": """SELECT count(*) FROM nodes n LEFT JOIN nodes b ON n.book_uid=b.uid
            WHERE n.pdf_start<1 OR n.pdf_start>n.pdf_end OR
            (n.book_uid IS NOT NULL AND (b.uid IS NULL OR n.pdf_end>b.pdf_end))""",
        "missing_evidence": """SELECT count(*) FROM edges WHERE evidence_src IS NULL
            OR (status='verified' AND evidence_page IS NULL AND coalesce(context,'')='')""",
        "wrong_page_version": """SELECT count(*) FROM page_cache p LEFT JOIN nodes n ON n.uid=p.book_uid
            WHERE p.cache_status!='stale' AND (n.uid IS NULL OR p.source_sha256 IS NOT n.content_hash
            OR p.pdf_page>n.pdf_end OR p.pdf_page<1)""",
        "pending_files": "SELECT count(*) FROM pending",
        "cross_vault_wiki": """SELECT count(*) FROM edges e JOIN nodes a ON e.src_id=a.uid
            JOIN nodes b ON e.dst_id=b.uid WHERE rel='wikilink' AND a.source_id<>b.source_id""",
    }
    for key, sql in checks.items():
        num = k.one(sql)[0]
        if num:
            errors[key] = num
    for key in IDS:
        num = k.one(f"""SELECT count(*) FROM nodes a JOIN nodes b ON a.{key}=b.{key}
              JOIN sources s ON b.source_id=s.source_id WHERE a.avail='stub'
              AND b.avail='local' AND s.enabled""")[0]
        if num:
            errors["ambiguous_" + key] = num
    for row in k.db.execute("SELECT * FROM page_cache WHERE cache_status<>'stale'"):
        file = k.output(row["md_path"])
        indexed = k.one(
            "SELECT body FROM docs WHERE uid=?", row["book_uid"] + "#p" + str(row["pdf_page"])
        )
        if not file.exists() or not indexed or file.read_text("utf8").strip() != indexed[0].strip():
            errors["page_diverged"] = errors.get("page_diverged", 0) + 1
    manifest = json.loads(k.output("inventory.json").read_text("utf8"))
    if manifest["entries"] != {
        u: json.loads(d) for u, d in k.db.execute("SELECT * FROM inventory")
    }:
        errors["inventory_mismatch"] = True
    graph = Graph(k)
    html = k.output("graph.html").read_bytes()
    if html != (HOME / "assets/launch.html").read_bytes() or len(html) > 4096:
        errors["snapshot_outdated"] = True
    stats = graph.stats()
    if (
        stats["nodes"]
        != k.one("SELECT count(*) FROM nodes JOIN sources USING(source_id) WHERE enabled")[0]
    ):
        errors["web_nodes"] = True
    if (
        stats["edges"]
        != k.one("""SELECT count(*) FROM edges e JOIN web_rank a ON e.src_id=a.uid
                                  JOIN web_rank b ON e.dst_id=b.uid""")[0]
    ):
        errors["web_edges"] = True
    if (
        PROTECTED.encode() in html
        or PROTECTED in str(manifest)
        or k.one("SELECT 1 FROM nodes WHERE instr(uid,?) OR instr(title,?)", PROTECTED, PROTECTED)
    ):
        errors["protected_record"] = True
    for (snapshot,) in k.db.execute("SELECT id FROM snapshots"):
        path = k.output(".book_cache/snapshots/" + snapshot + ".json")
        if not path.is_file() or digest(json.loads(path.read_text("utf8"))) != snapshot:
            errors["snapshot_digest"] = True
    if errors:
        raise ValueError("一致性检查失败 " + str(errors))
    return dict(
        ok=True,
        nodes=stats["nodes"],
        edges=stats["edges"],
        files=len(manifest["entries"]),
        indexed=k.one("SELECT count(*) FROM docs")[0],
        unresolved_links=k.one("SELECT count(*) FROM errors WHERE warning LIKE 'link:%'")[0],
        claims_to_review=k.one("SELECT count(*) FROM claims WHERE warning IS NOT NULL")[0],
    )
