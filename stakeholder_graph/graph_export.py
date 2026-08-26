"""Build stage: graph.db -> build/graph.json (plan §3.4), the renderer-agnostic
export every visualization reads from.
"""

from __future__ import annotations

import json

from . import db, paths


def export_graph() -> dict:
    conn = db.get_connection()

    projects = conn.execute("SELECT * FROM projects ORDER BY canonical_name").fetchall()
    out = {"projects": []}

    for proj in projects:
        pid = proj["project_id"]
        aliases = [r["alias"] for r in conn.execute(
            "SELECT alias FROM project_aliases WHERE project_id=? AND alias != ?", (pid, proj["canonical_name"])
        )]

        nodes, edges = [], []

        org_rows = conn.execute("SELECT * FROM party_to WHERE project_id=?", (pid,)).fetchall()
        person_count_by_org: dict[str, int] = {}
        for r in conn.execute(
            "SELECT primary_org_id, COUNT(*) c FROM persons p "
            "JOIN involved_in i ON i.person_id = p.person_id "
            "WHERE i.project_id=? GROUP BY primary_org_id", (pid,)
        ):
            person_count_by_org[r["primary_org_id"]] = r["c"]

        for r in org_rows:
            org = conn.execute("SELECT * FROM organizations WHERE org_id=?", (r["org_id"],)).fetchone()
            nodes.append({
                "id": r["org_id"], "type": "org", "label": org["canonical_name"],
                "role": r["role"], "evidence_count": r["evidence_count"],
                "is_internal": bool(org["is_internal"]),
                "person_count": person_count_by_org.get(r["org_id"], 0),
            })
            edges.append({
                "from": r["org_id"], "to": pid, "type": "party_to",
                "label": r["role"], "weight": r["evidence_count"],
            })

        rel_rows = conn.execute("SELECT * FROM org_relationship WHERE project_id=?", (pid,)).fetchall()
        for r in rel_rows:
            edges.append({
                "from": r["from_org_id"], "to": r["to_org_id"], "type": "contracted_by",
                "label": r["nature"], "weight": r["evidence_count"],
            })

        person_rows = conn.execute(
            "SELECT i.*, p.canonical_name, p.title, p.primary_org_id FROM involved_in i "
            "JOIN persons p ON p.person_id = i.person_id WHERE i.project_id=?", (pid,)
        ).fetchall()
        for r in person_rows:
            nodes.append({
                "id": r["person_id"], "type": "person", "label": r["canonical_name"],
                "org": r["primary_org_id"], "title": r["title"], "function": r["function"],
                "message_count": r["message_count"], "meeting_count": r["meeting_count"],
            })
            edges.append({
                "from": r["person_id"], "to": pid, "type": "involved_in",
                "label": r["function"], "weight": r["message_count"] + r["meeting_count"],
            })

        out["projects"].append({
            "id": pid, "name": proj["canonical_name"], "aliases": aliases,
            "first_seen": proj["first_seen"], "last_seen": proj["last_seen"],
            "nodes": nodes, "edges": edges,
        })

    conn.close()
    paths.BUILD_DIR.mkdir(parents=True, exist_ok=True)
    with open(paths.GRAPH_JSON, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=2)
    print(f"Wrote {paths.GRAPH_JSON} with {len(out['projects'])} projects.")
    return out
