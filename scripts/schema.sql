PRAGMA foreign_keys=ON;
CREATE TABLE IF NOT EXISTS sources(
 source_id TEXT PRIMARY KEY, name TEXT NOT NULL, type TEXT NOT NULL, root_path TEXT NOT NULL,
 writable INTEGER NOT NULL, trust TEXT NOT NULL, weight REAL CHECK(weight>0), enabled INTEGER,
 CHECK(writable=0 OR (trust='primary' AND type='vault'))
);
CREATE TABLE IF NOT EXISTS nodes(
 uid TEXT PRIMARY KEY, source_id TEXT NOT NULL REFERENCES sources,
 node_type TEXT NOT NULL CHECK(node_type IN ('source','section','item','concept','note')),
 avail TEXT NOT NULL CHECK(avail IN ('local','external','stub')),
 title TEXT NOT NULL,norm_title TEXT NOT NULL, first_author TEXT,year INTEGER,
 doi TEXT,arxiv_id TEXT,isbn TEXT,pdf_start INTEGER,pdf_end INTEGER,page_offset INTEGER,
 content_hash TEXT,hit_count INTEGER DEFAULT 0,pinned INTEGER DEFAULT 0,
 status TEXT DEFAULT 'cold' CHECK(status IN ('cold','warm','hot','verified')),
 tags_json TEXT DEFAULT '[]',updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
 book_uid TEXT, path TEXT, extra TEXT DEFAULT '{}'
);
CREATE UNIQUE INDEX IF NOT EXISTS doi_unique ON nodes(doi) WHERE avail='local' AND doi IS NOT NULL;
CREATE UNIQUE INDEX IF NOT EXISTS arx_unique ON nodes(arxiv_id) WHERE avail='local' AND arxiv_id IS NOT NULL;
CREATE UNIQUE INDEX IF NOT EXISTS isbn_unique ON nodes(isbn) WHERE avail='local' AND isbn IS NOT NULL;
CREATE INDEX IF NOT EXISTS by_source ON nodes(source_id,node_type);
CREATE INDEX IF NOT EXISTS by_book ON nodes(book_uid);
CREATE TABLE IF NOT EXISTS edges(
 edge_id TEXT PRIMARY KEY, src_id TEXT NOT NULL REFERENCES nodes ON DELETE CASCADE,
 dst_id TEXT NOT NULL REFERENCES nodes ON DELETE CASCADE,
 rel TEXT NOT NULL CHECK(rel IN ('wikilink','contains','depends_on','cites','equivalent','generalizes')),
 evidence_src TEXT NOT NULL,evidence_page INTEGER,context TEXT,
 status TEXT CHECK(status IN ('draft','verified')),weight REAL DEFAULT 1
);
CREATE INDEX IF NOT EXISTS outgoing ON edges(src_id,rel);
CREATE INDEX IF NOT EXISTS incoming ON edges(dst_id,rel);
CREATE TABLE IF NOT EXISTS node_aliases(
 alias_norm TEXT,uid TEXT REFERENCES nodes ON DELETE CASCADE,alias_type TEXT,
 PRIMARY KEY(alias_norm,uid,alias_type)
);
CREATE INDEX IF NOT EXISTS by_alias_uid ON node_aliases(uid);
CREATE TABLE IF NOT EXISTS page_cache(
 book_uid TEXT,pdf_page INTEGER,printed_page INTEGER,md_path TEXT,png_path TEXT,
 cache_status TEXT CHECK(cache_status IN ('draft','mineru','verified','stale')),
 hit_count INTEGER,source_sha256 TEXT,pinned INTEGER,metadata TEXT,PRIMARY KEY(book_uid,pdf_page)
);
CREATE VIRTUAL TABLE IF NOT EXISTS search_fts USING fts5(uid UNINDEXED,source_id UNINDEXED,title,body,tags);
CREATE TABLE IF NOT EXISTS docs(
 id INTEGER PRIMARY KEY,uid TEXT UNIQUE REFERENCES nodes ON DELETE CASCADE,
 title TEXT,body TEXT,tags TEXT,vector BLOB,model TEXT
);
CREATE TABLE IF NOT EXISTS doc_chunks(
 doc_id INTEGER NOT NULL REFERENCES docs(id) ON DELETE CASCADE,
 chunk_index INTEGER NOT NULL,
 snippet TEXT NOT NULL,
 vector BLOB NOT NULL,
 model TEXT NOT NULL,
 PRIMARY KEY(doc_id, chunk_index)
);
CREATE INDEX IF NOT EXISTS by_chunk_model ON doc_chunks(model, doc_id);
CREATE TRIGGER IF NOT EXISTS remove_fts AFTER DELETE ON docs BEGIN
 DELETE FROM search_fts WHERE rowid=old.id;
END;
CREATE TABLE IF NOT EXISTS files(
 uid TEXT PRIMARY KEY REFERENCES nodes ON DELETE CASCADE,mtime INTEGER,size INTEGER,config_hash TEXT
);
CREATE TABLE IF NOT EXISTS links(
 uid TEXT REFERENCES nodes ON DELETE CASCADE,target TEXT,kind TEXT,context TEXT,
 PRIMARY KEY(uid,target,kind,context)
);
-- Evidence stays separate from the deduplicated graph, including unresolved references.
CREATE TABLE IF NOT EXISTS claims(
 id TEXT PRIMARY KEY,owner TEXT,src TEXT,dst TEXT,ref TEXT,rel TEXT,page INTEGER,context TEXT,
 status TEXT,weight REAL,warning TEXT
);
CREATE INDEX IF NOT EXISTS by_owner ON claims(owner);
CREATE TABLE IF NOT EXISTS claim_versions(
 id TEXT PRIMARY KEY REFERENCES claims(id) ON DELETE CASCADE, src_version TEXT, dst_version TEXT
);
CREATE TABLE IF NOT EXISTS errors(source_id TEXT,path TEXT,warning TEXT,PRIMARY KEY(source_id,path,warning));
CREATE TABLE IF NOT EXISTS pending(path TEXT PRIMARY KEY,data BLOB);
CREATE TABLE IF NOT EXISTS works(id TEXT PRIMARY KEY,data TEXT);
CREATE TABLE IF NOT EXISTS snapshots(id TEXT PRIMARY KEY,data TEXT);
CREATE TABLE IF NOT EXISTS decisions(id TEXT PRIMARY KEY,data TEXT);
CREATE TABLE IF NOT EXISTS stub_history(uid TEXT PRIMARY KEY,data TEXT);
CREATE TABLE IF NOT EXISTS inventory(uid TEXT PRIMARY KEY,data TEXT);
CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY,value TEXT);
PRAGMA user_version=1;

-- Derived ranking and search keys for the loopback reader. Canonical rows stay in nodes/edges.
CREATE TABLE IF NOT EXISTS web_rank(
 uid TEXT PRIMARY KEY,sid TEXT,kind TEXT,availability TEXT,temp TEXT,degree INTEGER,
 inc INTEGER,local INTEGER,pri REAL,gap TEXT,review INTEGER,uncertain INTEGER,
 paper INTEGER,pg INTEGER,record INTEGER,toc TEXT,id_only INTEGER,seed INTEGER,searchable TEXT
);
CREATE INDEX IF NOT EXISTS web_source ON web_rank(sid,uid);
CREATE INDEX IF NOT EXISTS web_top ON web_rank(pri DESC,degree DESC,uid);
CREATE INDEX IF NOT EXISTS web_gap ON web_rank(gap,local DESC,pri DESC);
CREATE INDEX IF NOT EXISTS web_oa ON node_aliases(alias_type,alias_norm);
