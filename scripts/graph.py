"""On-demand SQLite projection shared by the command line and loopback viewer."""

import json
import os
import re
import sqlite3
from collections import defaultdict
from pathlib import Path
from urllib.parse import quote

from web_index import fold, refresh

DISCIPLINE_SPECS = [
    {
        "key": "chemistry",
        "label": "化学 · Chemistry",
        "short": "化学",
        "color": "#55dfcc",
        "note_tags": (
            "chemistry",
            "physical-chemistry",
            "structural-chemistry",
            "organic-chemistry",
            "inorganic-chemistry",
            "analytical-chemistry",
            "ChO",
        ),
        "sub_tags": (
            "physical-chemistry",
            "inorganic-chemistry",
            "analytical-chemistry",
            "structural-chemistry",
            "organic-chemistry",
        ),
        "folder_prefixes": ("chem/",),
        "query": "化学",
    },
    {
        "key": "math",
        "label": "数学 · Mathematics",
        "short": "数学",
        "color": "#65a9ff",
        "note_tags": (
            "math",
            "analysis",
            "calculus",
            "ODE",
            "algebra",
            "geometry",
            "primary-math",
            "estimate",
        ),
        "sub_tags": ("analysis", "calculus", "ODE", "algebra", "geometry", "estimate"),
        "folder_prefixes": ("math/",),
        "query": "数学",
    },
    {
        "key": "physics",
        "label": "物理 · Physics",
        "short": "物理",
        "color": "#ff92ad",
        "note_tags": ("physics",),
        "sub_tags": (),
        "folder_prefixes": ("physics/",),
        "query": "物理",
    },
    {
        "key": "cs_ai",
        "label": "计算机与 AI · CS & AI",
        "short": "AI & CS",
        "color": "#af98ff",
        "note_tags": ("CS", "AI", "Git", "tool"),
        "sub_tags": ("AI", "CS", "tool"),
        "folder_prefixes": ("cs/", "ai/"),
        "query": "AI",
    },
    {
        "key": "other",
        "label": "通识、思考与库内资料",
        "short": "通识与思考",
        "color": "#e7c579",
        "note_tags": ("thinking", "university", "education", "文化素养", "life"),
        "sub_tags": ("university", "thinking", "education", "paper-reading"),
        "folder_prefixes": (),
        "query": "",
    },
]
DISCIPLINE_BY_KEY = {d["key"]: d for d in DISCIPLINE_SPECS}

ORDER = "pri DESC,degree DESC,uid"
ALL = ("wikilink", "contains", "cites", "equivalent", "depends_on", "generalizes")
TYPES = {
    "all": "1",
    "record": "record",
    "pdf": "toc IS NOT NULL",
    "stub": "availability='stub'",
    "idOnly": "id_only",
    "single": "toc='single_page'",
    "manual": "toc='need_manual_toc'",
    "online": "toc='online_only'",
    **{t: f"kind='{t}'" for t in ("item", "note", "section", "concept", "source")},
}
GAPS = {
    "reading_gap": "gap='reading_gap'",
    "knowledge_gap": "gap='knowledge_gap'",
    "review": "review",
    "match": "uncertain",
}


def marks(items):
    return ",".join("?" for _ in items) or "NULL"


def visibility(opt):
    tests, args = ["1"], []
    for field, key in [("sid", "sources"), ("temp", "temps")]:
        items = opt.get(key)
        if items is not None:
            tests.append(f"{field} IN ({marks(items)})")
            args.extend(items)
    if not opt.get("stubs", True):
        tests.append("availability!='stub'")
    if not opt.get("cold", True):
        tests.append("temp!='cold'")
    if opt.get("domain"):
        tests.append(
            "uid IN (SELECT uid FROM nodes WHERE json_extract(extra,'$.domain')=? OR EXISTS (SELECT 1 FROM json_each(coalesce(json_extract(extra,'$.domains'),'[]')) WHERE value=?))"
        )
        args.extend([opt["domain"], opt["domain"]])
    elif opt.get("domain_group"):
        tests.append(
            "uid IN (SELECT uid FROM nodes WHERE json_extract(extra,'$.domain_group')=?)"
        )
        args.append(opt["domain_group"])
    if opt.get("project"):
        tests.append(
            "uid IN (SELECT uid FROM nodes WHERE EXISTS (SELECT 1 FROM json_each(coalesce(json_extract(extra,'$.projects'),'[]')) WHERE value=?))"
        )
        args.append(opt["project"])
    disc_key = opt.get("discipline")
    if disc_key and disc_key in DISCIPLINE_BY_KEY:
        spec = DISCIPLINE_BY_KEY[disc_key]
        if disc_key != "other":
            or_parts = []
            if spec["note_tags"]:
                or_parts.append(
                    f"(n.node_type='note' AND EXISTS (SELECT 1 FROM json_each(coalesce(n.tags_json,'[]')) WHERE value IN ({marks(spec['note_tags'])})))"
                )
                args.extend(spec["note_tags"])
            for pref in spec["folder_prefixes"]:
                like_pat = pref + "%"
                or_parts.append("(n.path IS NOT NULL AND lower(replace(n.path,'\\','/')) LIKE ?)")
                args.append(like_pat)
                or_parts.append(
                    "(n.book_uid IS NOT NULL AND EXISTS (SELECT 1 FROM nodes b WHERE b.uid=n.book_uid AND b.path IS NOT NULL AND lower(replace(b.path,'\\','/')) LIKE ?))"
                )
                args.append(like_pat)
            if or_parts:
                tests.append(
                    f"EXISTS (SELECT 1 FROM nodes n WHERE n.uid=web_rank.uid AND ({' OR '.join(or_parts)}))"
                )
        else:
            all_primary_tags = [t for d in DISCIPLINE_SPECS[:-1] for t in d["note_tags"]]
            all_primary_prefs = [p for d in DISCIPLINE_SPECS[:-1] for p in d["folder_prefixes"]]
            excl = [
                f"(n.node_type='note' AND EXISTS (SELECT 1 FROM json_each(coalesce(n.tags_json,'[]')) WHERE value IN ({marks(all_primary_tags)})))"
            ]
            args.extend(all_primary_tags)
            for pref in all_primary_prefs:
                like_pat = pref + "%"
                excl.append("(n.path IS NOT NULL AND lower(replace(n.path,'\\','/')) LIKE ?)")
                args.append(like_pat)
                excl.append(
                    "(n.book_uid IS NOT NULL AND EXISTS (SELECT 1 FROM nodes b WHERE b.uid=n.book_uid AND b.path IS NOT NULL AND lower(replace(b.path,'\\','/')) LIKE ?))"
                )
                args.append(like_pat)
            tests.append(
                f"EXISTS (SELECT 1 FROM nodes n WHERE n.uid=web_rank.uid AND NOT ({' OR '.join(excl)}))"
            )
    return " AND ".join(tests), args


class Graph:
    def __init__(self, k, web=False):
        self.k = k
        self.db = k.db
        self.web = web
        refresh(k)

    def sources(self):
        sources = {
            sid: dict(name=name, trust=trust, type=tp, files={}, count=0)
            for sid, name, trust, tp in self.db.execute(
                "SELECT source_id,name,trust,type FROM sources WHERE enabled"
            )
        }
        for sid, kind, total in self.db.execute("""SELECT json_extract(data,'$.source'),
                json_extract(data,'$.kind'),count(*) FROM inventory GROUP BY 1,2"""):
            if sid in sources:
                sources[sid]["files"][kind] = total
        for sid, count in self.db.execute("SELECT sid,count(*) FROM web_rank GROUP BY sid"):
            sources[sid]["count"] = count
        return sources

    def stats(self):
        nodes, stubs, degree = (
            self.db.execute("""SELECT count(*),coalesce(sum(availability='stub'),0),
                                              coalesce(sum(degree),0) FROM web_rank""").fetchone()
        )
        return dict(nodes=nodes, edges=degree // 2, stubs=stubs)

    def domains(self, opt=None):
        where, args = visibility(opt or {})
        rows = self.db.execute(
            f"""SELECT json_extract(n.extra,'$.domain_group') AS dg,
                       json_extract(n.extra,'$.domain') AS d,
                       json_extract(n.extra,'$.projects') AS projs
                FROM nodes n JOIN web_rank w USING(uid)
                WHERE {where} AND w.record=1""",
            args,
        )
        groups = {}
        projects = defaultdict(int)
        total = 0
        for dg, d, projs_raw in rows:
            total += 1
            if dg:
                g = groups.setdefault(dg, {"name": dg, "count": 0, "subs": defaultdict(int)})
                g["count"] += 1
                if d and d != dg:
                    g["subs"][d] += 1
            if projs_raw:
                try:
                    for p in json.loads(projs_raw):
                        if p:
                            projects[p] += 1
                except Exception:
                    pass
        out_groups = []
        for name in sorted(groups):
            g = groups[name]
            subs = [
                {"name": sub, "label": sub.split(" / ", 1)[-1], "count": cnt}
                for sub, cnt in sorted(g["subs"].items(), key=lambda kv: (-kv[1], kv[0]))
            ]
            out_groups.append({"name": name, "count": g["count"], "subs": subs})
        out_projects = [
            {"name": p, "count": cnt}
            for p, cnt in sorted(projects.items(), key=lambda kv: (-kv[1], kv[0]))
        ]
        return {"total": total, "groups": out_groups, "projects": out_projects}

    def serialize(self, ids):
        if not ids:
            return []
        k = self.k
        ids = list(dict.fromkeys(ids))
        parents = [
            r[0]
            for r in self.db.execute(
                f"SELECT DISTINCT book_uid FROM nodes WHERE uid IN ({marks(ids)}) AND book_uid IS NOT NULL",
                ids,
            )
        ]
        ids = list(dict.fromkeys(ids + parents))
        aliases = defaultdict(list)
        oa = {}
        for name, u, kind, cited, oa_year in self.db.execute(
            f"""SELECT alias_norm,uid,alias_type,
              json_extract(w.data,'$.cited_by'),json_extract(w.data,'$.year') FROM node_aliases a INDEXED BY by_alias_uid LEFT JOIN works w
              ON a.alias_type='openalex' AND w.id=a.alias_norm WHERE uid IN ({marks(ids)})""",
            ids,
        ):
            aliases[u].append((kind, name))
            oa[name] = {"cited_by": cited, "year": oa_year}
        rows = self.db.execute(
            f"""SELECT n.*,w.degree,w.inc,w.local,w.pri,w.gap FROM nodes n
               JOIN web_rank w USING(uid) WHERE n.uid IN ({marks(ids)})""",
            ids,
        )

        def pdfurl(u):
            return "/pdf?uid=" + quote(u, safe="")

        result = []
        for r in rows:
            u, sid, kind = r["uid"], r["source_id"], r["node_type"]
            extra = json.loads(r["extra"])
            node = dict(
                u=u,
                t=r["title"],
                s=sid,
                k=kind,
                a=r["avail"],
                c=r["status"],
                degree=r["degree"],
                pri=r["pri"],
            )
            if r["book_uid"]:
                node["b"] = r["book_uid"]
            if r["gap"]:
                node["gap"] = r["gap"]
            if r["inc"]:
                node.update(inc=r["inc"], local=r["local"])
            if r["path"]:
                if kind == "note":
                    vault = k.sources[sid].get("vault_name") or k.sources[sid]["path"].name
                    node["url"] = (
                        "obsidian://open?vault="
                        + quote(vault)
                        + "&file="
                        + quote(r["path"], safe="")
                    )
                else:
                    node["url"] = (
                        pdfurl(u) if self.web else (k.sources[sid]["path"] / r["path"]).as_uri()
                    )
            if extra.get("zotero"):
                node["url"] = "zotero://select/library/items/" + extra["key"]
                node["pdfs"] = len(extra["pdfs"])
                node["authors"] = extra.get("authors", [])[:5]
                node["journal"] = extra.get("journal")
                if extra.get("domain_group"):
                    node["domain_group"] = extra["domain_group"]
                if extra.get("domain"):
                    node["domain"] = extra["domain"]
                if extra.get("domains"):
                    node["domains"] = extra["domains"]
                if extra.get("projects"):
                    node["projects"] = extra["projects"]
            if r["pdf_start"]:
                node.update(p=r["pdf_start"], end=r["pdf_end"])
            if r["page_offset"] is not None:
                node["delta"] = r["page_offset"]
            if extra.get("toc_source"):
                node["toc"] = extra["toc_source"]
                if extra.get("toc_scope"):
                    node["scope"] = extra["toc_scope"]
                    node["method"] = extra.get("toc_method")
                    node["tocPages"] = extra.get("toc_pages")
                    if extra.get("toc_ranges"):
                        node["tocRanges"] = extra["toc_ranges"]
                    if extra.get("companion"):
                        comp = k.one(
                            "SELECT path,source_id,content_hash FROM nodes WHERE uid=?",
                            extra["companion"],
                        )
                        if comp and comp[2] == extra.get("companion_sha") and comp[1] in k.sources:
                            node["companionUrl"] = (
                                pdfurl(extra["companion"])
                                if self.web
                                else (k.sources[comp[1]]["path"] / comp[0]).as_uri()
                            )
                if extra.get("variable_pagination"):
                    node["variable"] = True
            if extra.get("page"):
                node["page"] = True
            if r["hit_count"]:
                node["h"] = r["hit_count"]
            if r["pinned"]:
                node["pin"] = True
            if r["tags_json"] != "[]":
                node["tags"] = json.loads(r["tags_json"])
            for attr in ["doi", "arxiv_id", "isbn", "year", "first_author"]:
                if r[attr]:
                    node[attr] = r[attr]
            for tp, name in aliases[u]:
                if tp == "openalex":
                    node.update(oa=name, oaCount=oa.get(name, {}).get("cited_by"))
                    oa_y = oa.get(name, {}).get("year")
                    if isinstance(oa_y, int) and 1900 <= oa_y <= 2100:
                        if not node.get("year") or (
                            (r["arxiv_id"] or str(r["doi"] or "").lower().startswith("10.48550/arxiv."))
                            and oa_y < node["year"]
                        ):
                            node["year"] = oa_y
                elif tp == "possible_match":
                    node.setdefault("possible", []).append(name)
                else:
                    node.setdefault("aliases", []).append(name)
            ax_raw = str(r["arxiv_id"] or "")
            if not ax_raw and str(r["doi"] or "").lower().startswith("10.48550/arxiv."):
                ax_raw = str(r["doi"]).split("arxiv.", 1)[-1]
            m_ax = re.fullmatch(r"(\d{2})(0[1-9]|1[0-2])\.\d{4,5}(?:v\d+)?", ax_raw.strip(), re.I)
            if m_ax:
                yy = int(m_ax.group(1))
                ax_year = (2000 + yy) if yy <= 35 else (1900 + yy)
                if not node.get("year") or ax_year < node["year"]:
                    node["year"] = ax_year
            if node["a"] == "stub":
                if node.get("oa") and not extra.get("title"):
                    node["idOnly"] = True
                if node.get("oa"):
                    node["uri"] = "https://openalex.org/" + node["oa"]
                elif node.get("doi"):
                    node["uri"] = "https://doi.org/" + quote(node["doi"], safe="/")
                elif node.get("arxiv_id"):
                    node["uri"] = "https://arxiv.org/abs/" + quote(node["arxiv_id"], safe="/")
            result.append(node)
        return result

    def ids(self, where, args=(), limit=250, order=ORDER, offset=0):
        return [
            r[0]
            for r in self.db.execute(
                f"""SELECT uid FROM web_rank WHERE {where}
             ORDER BY {order} LIMIT ? OFFSET ?""",
                [*args, limit, offset],
            )
        ]

    def adjacent(self, ids, rels):
        if not ids or not rels:
            return set()
        out = set()
        for a, b in [("src_id", "dst_id"), ("dst_id", "src_id")]:
            out.update(
                r[0]
                for r in self.db.execute(
                    f"SELECT {b} FROM edges WHERE {a} IN ({marks(ids)}) AND rel IN ({marks(rels)})",
                    [*ids, *rels],
                )
            )
        return out

    def trunk(self, where, args, rels, limit):
        keep = {}

        def group(uid, types, cap):
            near = self.adjacent([uid], set(rels) & set(types))
            if near:
                ids = self.ids(f"{where} AND uid IN ({marks(near)})", [*args, *near], cap)
                if ids:
                    keep[uid] = 0
                    keep.update(dict.fromkeys(ids, 1))

        main = where + " AND sid='main' AND kind='note'"
        for u in self.ids(main, args, 75):
            group(u, ["wikilink"], 10)
        for u in self.ids(main + " AND paper", args, 6):
            group(u, ["cites"], 9)
        for u in self.ids(
            where
            + """ AND availability!='stub' AND uid IN (
            SELECT uid FROM node_aliases WHERE alias_type='openalex')""",
            args,
            1,
        ):
            group(u, ["cites"], 10)
        for (sid,) in self.db.execute("SELECT source_id FROM sources WHERE enabled"):
            if any(u.startswith(sid + ":") for u in keep):
                continue
            for u in self.ids(
                where + " AND sid=?", [*args, sid], 1, "pg DESC,(kind='source') DESC," + ORDER
            ):
                group(u, rels, 7)
                keep[u] = 0
        if len(keep) < 8:
            keep.update(
                dict.fromkeys(
                    self.ids(where + " AND kind!='section'", args, min(limit, 120)), 0
                )
            )
        return dict(list(keep.items())[:limit])

    def project(self, opt):
        limit = int(opt.get("limit", 250))
        radius = int(opt.get("radius", 1))
        if radius not in (1, 2) or not 1 <= limit <= 2000:
            raise ValueError("Invalid graph bounds")
        view = opt.get("view", "ego")
        where, args = visibility(opt)
        rels = opt.get("rels")
        rels = ALL if rels is None else rels
        if view == "trunk":
            chosen = self.trunk(where, args, rels, limit)
        elif view == "papers":
            rels = ["cites"] if "cites" in rels else []
            chosen = {}
            if rels:
                sql = f"""WITH visible AS MATERIALIZED (SELECT uid FROM web_rank WHERE paper AND {where}),
                pairs AS MATERIALIZED (SELECT src_id,dst_id FROM edges WHERE rel='cites'
                 AND src_id IN visible AND dst_id IN visible)
                SELECT uid FROM web_rank WHERE uid IN (SELECT src_id FROM pairs UNION SELECT dst_id FROM pairs)
                ORDER BY {ORDER} LIMIT ?"""
                chosen = dict.fromkeys((r[0] for r in self.db.execute(sql, [*args, limit])), 0)
        elif view in ("focus", "ego"):
            seeds = opt.get("focus") or []
            if not seeds and view == "focus":
                raise ValueError("Missing focus")
            allow_stub_refs = bool(opt.get("stubs", True)) and (
                opt.get("sources") is None or "refs" in opt.get("sources")
            )
            chosen = {}
            layer = set(seeds)
            for depth in range(radius + 1):
                if depth or seeds:
                    layer.difference_update(chosen)
                    if not layer:
                        break
                    cond, params = f"uid IN ({marks(layer)})", list(layer)
                else:
                    cond, params = "seed", []
                eff_where = (
                    f"(({where}) OR (sid='refs' AND availability='stub'))"
                    if allow_stub_refs and (depth > 0 or seeds)
                    else where
                )
                take = self.ids(eff_where + " AND " + cond, [*args, *params], limit - len(chosen))
                chosen.update(dict.fromkeys(take, depth))
                if not take or len(chosen) >= limit or depth == radius:
                    break
                layer = self.adjacent(take, rels)
        else:
            raise ValueError("Invalid view")
        edges = []
        if chosen and rels:
            sql = f"""SELECT src_id,dst_id,rel,evidence_page,
                    CASE WHEN rel='contains' THEN '' ELSE substr(context,1,400) END,status,weight
                    FROM edges WHERE src_id IN ({marks(chosen)}) AND dst_id IN ({marks(chosen)})
                    AND rel IN ({marks(rels)}) ORDER BY src_id,dst_id,rel,evidence_page"""
            edges = [list(r) for r in self.db.execute(sql, [*chosen, *chosen, *rels])]
        if self.web and chosen:
            chosen, edges = self._collapse_pages(
                chosen, edges, where, args, rels, set(opt.get("focus") or [])
            )
        return dict(nodes=self.serialize(list(chosen)), ids=list(chosen), edges=edges, depth=chosen)

    def _collapse_pages(self, chosen, edges, where, args, rels, focus_seeds):
        """In web views, collapse intermediate page nodes (`pg=1`) that already have
        visible child concept/theorem items so the canvas renders `Section -> Item`
        cleanly while keeping `page_cache` and underlying storage intact."""
        page_rows = list(
            self.db.execute(
                f"""SELECT w.uid, n.book_uid, n.pdf_start
                    FROM web_rank w JOIN nodes n USING(uid)
                    WHERE w.pg=1 AND w.uid IN ({marks(chosen)})""",
                list(chosen),
            )
        )
        page_meta = {u: (b, p) for u, b, p in page_rows if u not in focus_seeds}
        if not page_meta:
            return chosen, edges

        child_rows = list(
            self.db.execute(
                f"""SELECT e.src_id, e.dst_id, e.evidence_page, e.status, e.weight
                    FROM edges e JOIN web_rank w ON w.uid=e.dst_id
                    WHERE e.rel='contains' AND NOT w.pg
                      AND e.src_id IN ({marks(page_meta)}) AND ({where})""",
                [*page_meta, *args],
            )
        )
        children_by_page = defaultdict(list)
        for src, dst, ev_page, st, wt in child_rows:
            children_by_page[src].append((dst, ev_page, st, wt))
        if not children_by_page:
            return chosen, edges

        parent_by_page = {}
        for a, b, rel, *_ in edges:
            if (
                rel == "contains"
                and b in children_by_page
                and a in chosen
                and a not in page_meta
                and b not in parent_by_page
            ):
                parent_by_page[b] = a
        for pg in children_by_page:
            if pg not in parent_by_page:
                book_uid = page_meta[pg][0]
                if book_uid and book_uid in chosen and book_uid not in page_meta:
                    parent_by_page[pg] = book_uid

        collapsed = {pg: parent_by_page[pg] for pg in children_by_page if pg in parent_by_page}
        if not collapsed:
            return chosen, edges

        chosen = dict(chosen)
        added_children = set()
        for pg in collapsed:
            pg_depth = chosen[pg]
            for child_uid, *_ in children_by_page[pg]:
                if child_uid not in chosen:
                    chosen[child_uid] = pg_depth
                    added_children.add(child_uid)
        for pg in collapsed:
            chosen.pop(pg, None)

        new_edges = []
        seen = set()

        def add_edge(row):
            a, b, rel, ev = row[0], row[1], row[2], row[3]
            if a == b or a not in chosen or b not in chosen:
                return
            key = (a, b, rel, ev)
            if key not in seen:
                seen.add(key)
                new_edges.append(row)

        for row in edges:
            a, b, rel = row[0], row[1], row[2]
            if a in collapsed or b in collapsed:
                if rel == "contains":
                    continue
                na = collapsed.get(a, a)
                nb = collapsed.get(b, b)
                add_edge([na, nb, *row[2:]])
            else:
                add_edge(row)

        if "contains" in rels:
            for pg, parent in collapsed.items():
                pg_num = page_meta[pg][1]
                for child_uid, ev_page, st, wt in children_by_page[pg]:
                    add_edge([parent, child_uid, "contains", ev_page or pg_num, "", st, wt])

        if added_children and rels:
            extra_sql = f"""SELECT src_id,dst_id,rel,evidence_page,
                    CASE WHEN rel='contains' THEN '' ELSE substr(context,1,400) END,status,weight
                    FROM edges
                    WHERE ((src_id IN ({marks(added_children)}) AND dst_id IN ({marks(chosen)}))
                        OR (dst_id IN ({marks(added_children)}) AND src_id IN ({marks(chosen)})))
                      AND rel IN ({marks(rels)})
                    ORDER BY src_id,dst_id,rel,evidence_page"""
            for r in self.db.execute(
                extra_sql, [*added_children, *chosen, *added_children, *chosen, *rels]
            ):
                add_edge(list(r))

        return chosen, new_edges

    def payload(self, **opts):
        result = self.project(opts)
        order = {u: i for i, u in enumerate(result["ids"])}
        by = {r["u"]: r for r in result["nodes"]}
        nodes = []
        for u in order:
            n = dict(by[u], depth=result["depth"][u])
            if "b" in n:
                root = by[n.pop("b")]
                n.update(book_uid=root["u"], url=root["url"] + "#page=" + str(n["p"]))
            if "url" in n:
                n["uri"] = n["url"]
            nodes.append(n)
        return dict(
            nodes=nodes, edges=[[order[a], order[b], *other] for a, b, *other in result["edges"]]
        )

    def detail(self, uid, category="all", page=0):
        if not self.k.one("SELECT 1 FROM web_rank WHERE uid=?", uid):
            raise KeyError(uid)
        # Page even highly cited works. Translation links are always pinned in the actions.
        sql = """WITH links AS (
            SELECT *,dst_id other,1 outgoing FROM edges WHERE src_id=?
            UNION ALL SELECT *,src_id other,0 outgoing FROM edges WHERE dst_id=?
        ) """
        rules = {
            "all": "1",
            "refs": "rel='cites' AND outgoing",
            "citing": "rel='cites' AND NOT outgoing",
            "children": "rel='contains' AND outgoing",
        }
        counts = dict(
            zip(
                rules,
                self.db.execute(
                    sql
                    + "SELECT "
                    + ",".join("total(" + r + ")" for r in rules.values())
                    + " FROM links JOIN web_rank ON uid=other",
                    (uid, uid),
                ).fetchone(),
            )
        )

        def links(cond, limit, offset):
            return [
                list(r)
                for r in self.db.execute(
                    sql
                    + """SELECT src_id,dst_id,rel,evidence_page,
                substr(context,1,400),links.status,weight FROM links JOIN web_rank ON uid=other
                JOIN nodes n USING(uid) WHERE """
                    + cond
                    + """ ORDER BY (rel='equivalent') DESC,
                (rel='contains' AND outgoing) DESC,CASE WHEN rel='contains' THEN n.pdf_start END,
                pri DESC,degree DESC,uid LIMIT ? OFFSET ?""",
                    (uid, uid, limit, offset),
                )
            ]

        edges = links(rules[category], 30, page * 30)
        editions = links("rel='equivalent' AND context LIKE '中英对照 · %'", 10, 0)
        ids = [uid] + [b if a == uid else a for a, b, *_ in edges + editions]
        ids.extend(
            r[0]
            for r in self.db.execute(
                """SELECT alias_norm FROM node_aliases INDEXED BY by_alias_uid
                    WHERE uid=? AND alias_type='possible_match' LIMIT 20""",
                (uid,),
            )
        )
        preview = self._preview(uid) if (page == 0 and category == "all") else None
        paper_card = None
        if page == 0 and category == "all" and uid.startswith("zotero:"):
            try:
                import paper_cards

                paper_card = paper_cards.get_paper_card(self.k, uid)
            except Exception:
                paper_card = None
        return dict(
            nodes=self.serialize(ids),
            edges=edges,
            editions=editions,
            counts=counts,
            preview=preview,
            paper_card=paper_card,
        )

    def _preview(self, uid):
        """Return a fast, safe inline preview (note excerpt, Zotero abstract, or warm/hot page text)."""
        row = self.k.one(
            "SELECT source_id, node_type, path, book_uid, pdf_start, extra FROM nodes WHERE uid=?",
            uid,
        )
        if not row:
            return None
        sid, kind, rel_path, book_uid, pdf_start, extra_raw = row
        # 1. Markdown note preview (main / shared_vault)
        if kind == "note" and rel_path and sid in self.k.sources:
            try:
                root = Path(self.k.sources[sid]["path"]).resolve()
                target = (root / rel_path).resolve()
                if target.is_relative_to(root) and target.is_file():
                    raw = target.read_text(encoding="utf-8", errors="ignore")
                    body = raw
                    if body.startswith("---"):
                        end_fm = body.find("\n---", 3)
                        if end_fm != -1:
                            body = body[end_fm + 4 :]
                    headings = [
                        m.group(2).strip()
                        for m in re.finditer(r"^(#{1,4})\s+(.+)$", body, re.M)
                    ][:8]
                    lines = [ln.strip() for ln in body.splitlines() if ln.strip() and not ln.strip().startswith("#")]
                    excerpt = "\n".join(lines)[:760].strip()
                    if excerpt or headings:
                        return {
                            "kind": "note",
                            "label": "笔记正文预览",
                            "headings": headings,
                            "text": excerpt + ("…" if len("\n".join(lines)) > 760 else ""),
                        }
            except Exception:
                pass
        # 2. Zotero paper abstract (fast single-key immutable read)
        if sid == "zotero" and kind == "source" and uid.startswith("zotero:") and not uid.startswith("zotero:pdf/"):
            item_key = uid.split(":", 1)[1]
            try:
                zsrc = self.k.sources.get("zotero")
                zroot = Path(zsrc["path"]) if zsrc else Path(os.path.expanduser("~/Zotero"))
                zdb_path = zroot / "zotero.sqlite"
                if zdb_path.is_file():
                    zconn = sqlite3.connect(
                        f"file:{zdb_path}?mode=ro&immutable=1", uri=True, timeout=0.6
                    )
                    try:
                        arow = zconn.execute(
                            """SELECT v.value FROM items i
                               JOIN itemData d ON i.itemID=d.itemID
                               JOIN fields f ON d.fieldID=f.fieldID
                               JOIN itemDataValues v ON d.valueID=v.valueID
                               WHERE i.key=? AND f.fieldName='abstractNote' LIMIT 1""",
                            (item_key,),
                        ).fetchone()
                        if arow and arow[0] and arow[0].strip():
                            txt = re.sub(r"<[^>]+>", " ", arow[0])
                            txt = re.sub(r"\s+", " ", txt).strip()
                            return {
                                "kind": "abstract",
                                "label": "论文摘要（Zotero）",
                                "text": txt[:1200] + ("…" if len(txt) > 1200 else ""),
                            }
                    finally:
                        zconn.close()
            except Exception:
                pass
        # 3. Warm / Hot / Verified cached PDF page Markdown preview
        target_book = book_uid or uid
        pc = None
        if pdf_start:
            pc = self.k.one(
                "SELECT pdf_page, md_path, cache_status FROM page_cache WHERE book_uid=? AND pdf_page=? AND md_path IS NOT NULL",
                target_book,
                pdf_start,
            )
        if not pc:
            pc = self.k.one(
                """SELECT pdf_page, md_path, cache_status FROM page_cache
                   WHERE book_uid=? AND md_path IS NOT NULL
                   ORDER BY (cache_status='verified') DESC, (cache_status='mineru') DESC, hit_count DESC, pdf_page
                   LIMIT 1""",
                target_book,
            )
        if pc and pc[1]:
            try:
                mp = Path(pc[1])
                if not mp.is_absolute():
                    mp = (self.k.home / mp).resolve()
                if mp.is_file():
                    md_txt = mp.read_text(encoding="utf-8", errors="ignore").strip()
                    if md_txt:
                        st_label = {"draft": "温层草稿", "mineru": "热层精转", "verified": "已核验"}.get(
                            pc[2], pc[2]
                        )
                        return {
                            "kind": "page",
                            "label": f"已读页转写预览 · PDF p.{pc[0]}（{st_label}）",
                            "page": pc[0],
                            "status": pc[2],
                            "text": md_txt[:900] + ("…" if len(md_txt) > 900 else ""),
                        }
            except Exception:
                pass
        return None

    def listing(self, opt, mode):
        where, args = visibility({} if mode == "search" else opt)
        size = 30 if mode == "search" else 60
        order = "(kind='section')," + ORDER
        counts = {}
        if mode == "gaps":
            counts = dict(
                zip(
                    GAPS,
                    self.db.execute(
                        "SELECT "
                        + ",".join("total(" + r + ")" for r in GAPS.values())
                        + " FROM web_rank WHERE "
                        + where,
                        args,
                    ).fetchone(),
                )
            )
            where += " AND " + GAPS[opt["gap"]]
            order = "local DESC," + ORDER
        elif mode == "tile":
            where += " AND sid=?"
            args.append(opt["sid"])
            order = "uid"
            size = 100
        else:
            where += " AND " + TYPES[opt.get("filter", "all")]
        q = fold(opt.get("q", ""))
        rank = []
        if q:
            where += " AND (instr(searchable,?) OR instr(lower(uid),?))"
            args.extend([q, q])
            order = (
                """CASE WHEN lower(uid)=? OR EXISTS (SELECT 1 FROM nodes n WHERE n.uid=web_rank.uid
                AND (fold(n.title)=? OR n.doi=?)) THEN 0 WHEN instr(searchable,?)=1 THEN 1
                WHEN instr(searchable,?)>0 THEN 2 ELSE 3 END,"""
                + ORDER
            )
            self.db.create_function("fold", 1, fold)
            rank = [q] * 5
        count = self.k.one("SELECT count(*) FROM web_rank WHERE " + where, *args)[0]
        page = min(opt.get("page", 0), max(0, (count - 1) // size))
        ids = self.ids(where, args + rank, size, order, page * size)
        raw_q = (opt.get("q") or "").strip()
        if (
            mode == "search"
            and len(raw_q) >= 2
            and not raw_q.startswith("10.")
            and not re.match(r"^[A-Za-z0-9_-]+:(?:\S|$)", raw_q)
        ):
            try:
                import title_search

                filt = opt.get("filter", "all")
                hits = title_search.vector_hits(
                    self.k,
                    raw_q,
                    scopes=opt.get("sources"),
                    kinds=[filt] if filt in ("note", "source", "section") else None,
                    limit=max(size * 2, 40),
                    min_sim=0.72,
                    no_cold=not opt.get("cold", True),
                    no_stubs=not opt.get("stubs", True),
                )
                seen = set(ids)
                cand = []
                for _score, item in hits:
                    uid = item.get("uid") if isinstance(item, dict) else item
                    if uid and uid not in seen:
                        seen.add(uid)
                        cand.append(uid)
                if cand:
                    sem_where, sem_args = visibility(opt)
                    sem_where += " AND " + TYPES[filt]
                    valid = {
                        r[0]
                        for r in self.db.execute(
                            f"SELECT uid FROM web_rank WHERE {sem_where} AND uid IN ({marks(cand)})",
                            [*sem_args, *cand],
                        )
                    }
                    extra = [u for u in cand if u in valid]
                    if extra:
                        count += len(extra)
                        if len(ids) < size:
                            ids.extend(extra[: size - len(ids)])
            except Exception:
                pass
        return dict(total=count, page=page, counts=counts, ids=ids, nodes=self.serialize(ids))

    def panorama(self, opt):
        where, args = visibility(opt)
        groups = dict(
            self.db.execute(
                "SELECT sid,count(*) FROM web_rank WHERE " + where + " GROUP BY sid", args
            )
        )
        return dict(groups=groups, total=sum(groups.values()))

    def study_overview(self):
        """Aggregate foundational study notes (main) and PDF bookshelves (icloud/lectures/books) by discipline."""
        disciplines = [
            {
                "key": "chemistry",
                "label": "化学 · Chemistry",
                "color": "#55dfcc",
                "note_tags": {
                    "chemistry",
                    "physical-chemistry",
                    "structural-chemistry",
                    "organic-chemistry",
                    "inorganic-chemistry",
                    "analytical-chemistry",
                    "ChO",
                },
                "sub_tags": [
                    "physical-chemistry",
                    "inorganic-chemistry",
                    "analytical-chemistry",
                    "structural-chemistry",
                    "organic-chemistry",
                ],
                "folder_prefixes": ("chem",),
                "query": "化学",
            },
            {
                "key": "math",
                "label": "数学 · Mathematics",
                "color": "#65a9ff",
                "note_tags": {
                    "math",
                    "analysis",
                    "calculus",
                    "ODE",
                    "algebra",
                    "geometry",
                    "primary-math",
                    "estimate",
                },
                "sub_tags": ["analysis", "calculus", "ODE", "algebra", "geometry", "estimate"],
                "folder_prefixes": ("math",),
                "query": "数学",
            },
            {
                "key": "physics",
                "label": "物理 · Physics",
                "color": "#ff92ad",
                "note_tags": {"physics"},
                "sub_tags": [],
                "folder_prefixes": ("physics",),
                "query": "物理",
            },
            {
                "key": "cs_ai",
                "label": "计算机与 AI · CS & AI",
                "color": "#af98ff",
                "note_tags": {"CS", "AI", "Git", "tool"},
                "sub_tags": ["AI", "CS", "tool"],
                "folder_prefixes": ("cs", "ai"),
                "query": "AI",
            },
            {
                "key": "other",
                "label": "通识、思考与库内资料",
                "color": "#e7c579",
                "note_tags": {"thinking", "university", "education", "文化素养", "life"},
                "sub_tags": ["university", "thinking", "education", "paper-reading"],
                "folder_prefixes": (),
                "query": "",
            },
        ]

        # 1. Read page_cache counts per book_uid
        read_by_book = dict(
            self.db.execute(
                "SELECT book_uid, count(*) FROM page_cache WHERE cache_status IN ('draft','mineru','verified') GROUP BY book_uid"
            )
        )
        hot_by_book = dict(
            self.db.execute(
                "SELECT book_uid, count(*) FROM page_cache WHERE cache_status IN ('mineru','verified') GROUP BY book_uid"
            )
        )

        # 2. Gather main:note records
        notes = [
            dict(r)
            for r in self.db.execute(
                "SELECT uid, title, tags_json, updated_at FROM nodes WHERE source_id='main' AND node_type='note' ORDER BY updated_at DESC, title"
            )
        ]
        # 3. Gather PDF sources (icloud, lectures, books)
        pdfs = [
            dict(r)
            for r in self.db.execute(
                "SELECT uid, source_id, title, path FROM nodes WHERE source_id IN ('icloud','lectures','books') AND node_type='source' ORDER BY title"
            )
        ]

        buckets = {}
        for d in disciplines:
            buckets[d["key"]] = {
                "key": d["key"],
                "label": d["label"],
                "color": d["color"],
                "query": d["query"],
                "notes": [],
                "sub_tag_counts": {},
                "shelves": {},
                "books_count": 0,
                "read_pages": 0,
                "hot_pages": 0,
            }

        # Assign each main note to its matching discipline(s) (primary first)
        for n in notes:
            tags = set(json.loads(n["tags_json"] or "[]"))
            matched_keys = []
            for d in disciplines[:-1]:
                if tags & d["note_tags"]:
                    matched_keys.append(d["key"])
            if not matched_keys:
                matched_keys = ["other"]
            for dk in matched_keys:
                b = buckets[dk]
                b["notes"].append({"uid": n["uid"], "title": n["title"]})
                spec = next(x for x in disciplines if x["key"] == dk)
                for st in spec["sub_tags"]:
                    if st in tags:
                        b["sub_tag_counts"][st] = b["sub_tag_counts"].get(st, 0) + 1

        # Assign each PDF book/lecture to its discipline + real folder shelf
        src_labels = {"icloud": "教材", "lectures": "讲义", "books": "库内"}
        for p in pdfs:
            sid = p["source_id"]
            parts = [seg for seg in (p["path"] or "").replace("\\", "/").split("/") if seg]
            top = parts[0].lower() if len(parts) > 1 else ""
            dk = "other"
            for d in disciplines[:-1]:
                if top in d["folder_prefixes"]:
                    dk = d["key"]
                    break
            if len(parts) >= 3:
                shelf_name = parts[1]
                shelf_path = f"{parts[0]}/{parts[1]}"
            elif len(parts) == 2:
                shelf_name = parts[0]
                shelf_path = parts[0]
            else:
                shelf_name = "根目录"
                shelf_path = ""
            shelf_key = f"{sid}:{shelf_path}"
            b = buckets[dk]
            rp = int(read_by_book.get(p["uid"], 0))
            hp = int(hot_by_book.get(p["uid"], 0))
            b["books_count"] += 1
            b["read_pages"] += rp
            b["hot_pages"] += hp
            sh = b["shelves"].setdefault(
                shelf_key,
                {
                    "key": shelf_key,
                    "source_id": sid,
                    "source_tag": src_labels.get(sid, sid),
                    "label": shelf_name,
                    "path": shelf_path,
                    "count": 0,
                    "read_pages": 0,
                    "hot_pages": 0,
                    "items": [],
                },
            )
            sh["count"] += 1
            sh["read_pages"] += rp
            sh["hot_pages"] += hp
            sh["items"].append(
                {
                    "uid": p["uid"],
                    "title": p["title"],
                    "source_id": sid,
                    "read_pages": rp,
                    "hot_pages": hp,
                }
            )

        out = []
        for d in disciplines:
            b = buckets[d["key"]]
            shelves_list = sorted(
                b["shelves"].values(),
                key=lambda s: (-s["read_pages"], -s["count"], s["label"]),
            )
            for sh in shelves_list:
                sh["items"].sort(key=lambda x: (-x["read_pages"], x["title"].lower()))
            sub_tags_list = [
                {"tag": t, "count": c}
                for t, c in sorted(b["sub_tag_counts"].items(), key=lambda kv: (-kv[1], kv[0]))
            ]
            out.append(
                {
                    "key": b["key"],
                    "label": b["label"],
                    "color": b["color"],
                    "query": b["query"],
                    "notes_count": len(b["notes"]),
                    "recent_notes": b["notes"][:4],
                    "all_notes": b["notes"],
                    "sub_tags": sub_tags_list,
                    "books_count": b["books_count"],
                    "read_pages": b["read_pages"],
                    "hot_pages": b["hot_pages"],
                    "shelves": shelves_list,
                }
            )

        shared_count = self.k.one(
            "SELECT count(*) FROM nodes WHERE source_id='shared_vault' AND node_type='note'"
        )[0]
        return {
            "total_notes": len(notes),
            "total_books": len(pdfs),
            "total_read_pages": sum(read_by_book.values()),
            "shared_notes": shared_count,
            "disciplines": out,
        }

    def export(self, **opts):
        from viewer import launchpad

        return launchpad(self.k, opts)
