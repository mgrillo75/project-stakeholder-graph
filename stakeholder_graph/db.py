"""SQLite schema for graph.db (plan §3.2-3.3). One file, no server, trivially
rebuilt: `resolve` always DROPs and recreates every table before repopulating,
because everything in here is derived from documents.jsonl + assertions.jsonl.
"""

from __future__ import annotations

import sqlite3

from . import paths

SCHEMA = """
CREATE TABLE documents (
  doc_id TEXT PRIMARY KEY, source_type TEXT,
  thread_id TEXT, subject TEXT, sent_at TEXT,
  raw_path TEXT, body_stripped TEXT, project_id TEXT,
  project_as_written TEXT, project_assign_method TEXT
);

CREATE TABLE projects (
  project_id TEXT PRIMARY KEY, canonical_name TEXT,
  status TEXT, site TEXT, first_seen TEXT, last_seen TEXT
);
CREATE TABLE organizations (
  org_id TEXT PRIMARY KEY, canonical_name TEXT,
  is_internal INTEGER DEFAULT 0
);
CREATE TABLE persons (
  person_id TEXT PRIMARY KEY, canonical_name TEXT,
  title TEXT, primary_org_id TEXT
);

CREATE TABLE project_aliases (project_id TEXT, alias TEXT, kind TEXT);
CREATE TABLE org_aliases (org_id TEXT, alias TEXT);
CREATE TABLE org_domains (org_id TEXT, domain TEXT UNIQUE);
CREATE TABLE person_aliases (person_id TEXT, alias TEXT);
CREATE TABLE person_emails (person_id TEXT, email TEXT UNIQUE);

CREATE TABLE membership (
  person_id TEXT, org_id TEXT, title TEXT, source TEXT,
  first_seen TEXT, last_seen TEXT, PRIMARY KEY (person_id, org_id)
);

CREATE TABLE party_to (
  org_id TEXT, project_id TEXT, role TEXT, alternate_roles TEXT,
  evidence_count INTEGER, first_seen TEXT, last_seen TEXT,
  PRIMARY KEY (org_id, project_id)
);

CREATE TABLE involved_in (
  person_id TEXT, project_id TEXT, function TEXT,
  message_count INTEGER, meeting_count INTEGER,
  first_seen TEXT, last_seen TEXT, PRIMARY KEY (person_id, project_id)
);

CREATE TABLE org_relationship (
  from_org_id TEXT, to_org_id TEXT, project_id TEXT, nature TEXT,
  evidence_count INTEGER, PRIMARY KEY (from_org_id, to_org_id, project_id)
);

CREATE TABLE edge_evidence (
  edge_type TEXT, edge_key TEXT, doc_id TEXT, quote TEXT, extractor TEXT
);
CREATE TABLE review_queue (
  item_id TEXT PRIMARY KEY, kind TEXT,
  payload_json TEXT, status TEXT, resolved_at TEXT
);
CREATE TABLE merge_log (
  merged_from TEXT, merged_into TEXT, entity_type TEXT, decided_by TEXT, decided_at TEXT
);
"""

TABLES = [
    "documents", "projects", "organizations", "persons",
    "project_aliases", "org_aliases", "org_domains", "person_aliases", "person_emails",
    "membership", "party_to", "involved_in", "org_relationship",
    "edge_evidence", "review_queue", "merge_log",
]


def get_connection() -> sqlite3.Connection:
    conn = sqlite3.connect(paths.GRAPH_DB)
    conn.row_factory = sqlite3.Row
    return conn


def reset_schema(conn: sqlite3.Connection) -> None:
    for table in TABLES:
        conn.execute(f"DROP TABLE IF EXISTS {table}")
    conn.executescript(SCHEMA)
    conn.commit()
