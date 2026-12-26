"""Optional, explicitly requested OpenAlex matching of Zotero records against one another."""

import json
from datetime import UTC, datetime

from core import digest
from openalex import SCHEMA, ingest, request, wid

from references import descriptor


def catalog(k):
    records = {}
    for row in k.db.execute("""SELECT source_id,uid,doi,extra FROM nodes
            WHERE node_type='source' AND avail='local' AND json_extract(extra,'$.zotero')=1"""):
        if row["source_id"] not in k.sources:
            continue
        doi = row["doi"] or json.loads(row["extra"]).get("shared_ids", {}).get("doi")
        if doi:
            records[doi] = row["uid"]
    return records


def plan(k):
    records = catalog(k)
    entries = {}
    for row in k.db.execute("SELECT data FROM snapshots"):
        snap = json.loads(row[0])
        p = k.output(".book_cache/snapshots/" + snap["snapshot"] + ".json")
        if not p.exists():
            continue
        raw = json.loads(p.read_text("utf8"))
        if digest(raw) != snap["snapshot"]:
            raise ValueError("书目快照摘要不一致")
        for n in raw["nodes"]:
            work = n["work"]
            doi = descriptor(work)["doi"]
            if doi in records and isinstance(work.get("referenced_works"), list):
                entries[doi] = work
    return records, entries


def update(k, apply=False, limit=500, refresh=False):
    """Only transmit explicitly authorized public DOIs. Keep the response scoped to local records."""
    records, entries = plan(k)
    pending = sorted(records if refresh else set(records) - set(entries))
    if not 1 <= limit <= 2000:
        raise ValueError("单次批处理上限应为 1–2000")
    summary = dict(
        total=len(records),
        cached=len(entries),
        pending=len(pending),
        submitted=0,
        errors=[],
        imported=0,
    )
    if not apply or not pending:
        return summary
    chosen = pending[:limit]
    now = datetime.now(UTC).isoformat(timespec="seconds")
    for i in range(0, len(chosen), 25):
        batch = chosen[i : i + 25]
        summary["submitted"] += len(batch)
        try:
            response = request(filter="doi:" + "|".join(batch), per_page=len(batch))
        except RuntimeError as e:
            summary["errors"].append(str(e))
            break
        for work in response["results"]:
            doi = descriptor(work)["doi"]
            if doi not in batch:
                continue
            wid(work["id"])
            work["retrieved_at"] = now
            entries[doi] = work
            summary["imported"] += 1
    summary["pending"] = len(set(records) - set(entries))
    if not summary["imported"]:
        return summary
    byid = {wid(w["id"]): w for w in entries.values()}
    pairs = set()
    for u, w in byid.items():
        for url in w.get("referenced_works") or []:
            v = wid(url)
            if v in byid and u != v:
                pairs.add((u, v))
    snap = dict(
        schema=SCHEMA,
        source="OpenAlex",
        created_at=now,
        snapshot_id=digest([now, sorted(byid)]),
        center_id=byid[min(byid)]["id"],
        nodes=[dict(work=byid[t]) for t in sorted(byid)],
        edges=[
            dict(source=byid[u]["id"], target=byid[v]["id"], type="cites") for u, v in sorted(pairs)
        ],
        scope=dict(
            kind="zotero_intersection",
            complete=False,
            errors=summary["errors"],
            total=len(records),
            matched=len(entries),
            pending=summary["pending"],
        ),
    )
    summary["snapshot"] = ingest(k, snap)
    return summary
