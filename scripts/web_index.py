"""Rebuild compact SQLite browsing indexes only when the underlying graph changes."""

from math import log1p

from core import dump, norm


def fold(text):
    return "".join(norm(text).split())


def watch(k):
    db = k.db
    db.execute("CREATE TEMP TABLE web_dirty (flag INTEGER PRIMARY KEY)")
    for table in ("nodes", "edges", "node_aliases"):
        for op in ("INSERT", "UPDATE", "DELETE"):
            db.execute(f"""CREATE TEMP TRIGGER web_{table}_{op} AFTER {op} ON {table}
                         WHEN NOT EXISTS (SELECT 1 FROM web_dirty)
                         BEGIN INSERT INTO web_dirty VALUES(1); END""")
    k.web_signature = dump([3, sorted(k.sources), k.cfg["theta"], k.cfg["beta"]])
    if not k.one("SELECT 1 FROM settings WHERE key='web_index' AND value=?", k.web_signature):
        db.execute("INSERT INTO web_dirty VALUES(1)")


def refresh(k):
    if not hasattr(k, "web_signature") or not k.one("SELECT 1 FROM web_dirty"):
        return
    db = k.db
    db.create_function("fold", 1, fold)
    db.create_function("log1p", 1, log1p)
    db.execute("DELETE FROM web_rank")
    # Calculate global statistics once in the writer's transaction. No titles or
    # citation lists are materialized as Python objects in the serving process.
    db.execute(
        """WITH visible AS MATERIALIZED (
        SELECT n.uid, n.avail, n.source_id='main' AND n.node_type='note' AS main
        FROM nodes n JOIN sources USING(source_id) WHERE enabled
    ), pairs AS MATERIALIZED (
        SELECT e.src_id a,e.dst_id b, e.rel='cites' c, x.avail='local' loc,x.main ma,y.main mb
        FROM edges e JOIN visible x ON x.uid=e.src_id JOIN visible y ON y.uid=e.dst_id
    ), degree AS (
        SELECT u,count(*) deg,sum(ct) inc,sum(ct*loc) local,max(linked) linked,max(paper) paper
        FROM (SELECT a u,0 ct,0 loc,mb linked,c paper FROM pairs UNION ALL
              SELECT b,c,loc,ma,c FROM pairs) GROUP BY u
    ), info AS (
        SELECT n.*,s.type,coalesce(d.inc,0) inc,coalesce(d.local,0) local,
          coalesce(d.deg,0) deg, coalesce(d.linked,0) linked,coalesce(d.paper,0) paper,
          json_extract(n.extra,'$.page') IS NOT NULL pg,
          json_extract(n.extra,'$.toc_source') toc,
          json_extract(n.extra,'$.zotero') IS NOT NULL record,
          (SELECT group_concat(alias_norm,' ') FROM node_aliases WHERE uid=n.uid) aliases
        FROM nodes n JOIN sources s USING(source_id) LEFT JOIN degree d ON n.uid=d.u WHERE s.enabled
    )
    INSERT INTO web_rank
    SELECT uid,source_id,node_type,avail,status,deg,inc,local,
      round(log1p(hit_count)+?*log1p(inc)+?*(source_id='main')+?*(status IN ('hot','verified')),8),
      CASE WHEN avail='stub' AND inc>=2 THEN 'reading_gap'
           WHEN type='pdf_library' AND hit_count>=? AND NOT linked THEN 'knowledge_gap' END,
      pg AND status='warm' AND (pinned OR hit_count>=?),
      EXISTS(SELECT 1 FROM node_aliases INDEXED BY by_alias_uid WHERE node_aliases.uid=info.uid AND alias_type='possible_match'),
      paper,pg,record,toc,
      avail='stub' AND coalesce(json_extract(extra,'$.title'),'')='' AND
        EXISTS(SELECT 1 FROM node_aliases INDEXED BY by_alias_uid WHERE node_aliases.uid=info.uid AND alias_type='openalex'),
      (source_id='main' AND node_type='note') OR (status IN ('warm','hot') AND hit_count>=?)
        OR (pg AND status='verified'),
      fold(title||' '||coalesce(doi,'')||' '||coalesce(arxiv_id,'')||' '||coalesce(isbn,'')||' '||
        coalesce(first_author,'')||' '||coalesce(json_extract(extra,'$.authors'),'')||' '||
        coalesce(json_extract(extra,'$.domain_group'),'')||' '||coalesce(json_extract(extra,'$.domain'),'')||' '||
        coalesce(json_extract(extra,'$.projects'),'')||' '||tags_json||' '||coalesce(aliases,''))
    FROM info""",
        (*k.cfg["beta"], *[k.cfg["theta"]] * 3),
    )
    db.execute("INSERT OR REPLACE INTO settings VALUES('web_index',?)", (k.web_signature,))
    db.execute("DELETE FROM web_dirty")
