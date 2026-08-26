"""Companion HTML views (plan §4.2): "the graph is for shape; the table is for
completeness" — a per-project stakeholder table plus an index across all
projects. Embeds the Graphviz SVG when available, otherwise falls back to
rendering the Mermaid diagram client-side via CDN.
"""

from __future__ import annotations

from jinja2 import Template

from . import db, paths

_BASE_CSS = """
body { font-family: -apple-system, Segoe UI, Helvetica, Arial, sans-serif; margin: 2rem; color: #1a1a1a; }
h1, h2 { margin-bottom: 0.3rem; }
.aliases { color: #666; font-size: 0.9rem; margin-bottom: 1.5rem; }
table { border-collapse: collapse; width: 100%; margin-top: 1rem; }
th, td { border: 1px solid #ddd; padding: 6px 10px; text-align: left; font-size: 0.9rem; }
th { background: #f4f4f4; }
tr:nth-child(even) { background: #fafafa; }
.badge { display: inline-block; padding: 2px 8px; border-radius: 10px; color: white; font-size: 0.8rem; }
a { color: #3B6FD4; }
.graph-wrap { margin: 1.5rem 0; }
"""

_INDEX_TEMPLATE = Template("""
<!doctype html><html><head><meta charset="utf-8"><title>Stakeholder Graphs</title>
<style>{{ css }}</style></head><body>
<h1>Project Stakeholder Graphs</h1>
<table>
<tr><th>Project</th><th>Aliases</th><th>Organizations</th><th>People</th><th>First seen</th><th>Last seen</th></tr>
{% for p in projects %}
<tr>
  <td><a href="{{ p.id }}.html">{{ p.name }}</a></td>
  <td>{{ p.aliases | join(', ') }}</td>
  <td>{{ p.org_count }}</td>
  <td>{{ p.person_count }}</td>
  <td>{{ p.first_seen or '' }}</td>
  <td>{{ p.last_seen or '' }}</td>
</tr>
{% endfor %}
</table>
</body></html>
""")

_PROJECT_TEMPLATE = Template("""
<!doctype html><html><head><meta charset="utf-8"><title>{{ project.name }}</title>
<style>{{ css }}</style>
{% if not has_svg %}<script src="https://cdn.jsdelivr.net/npm/mermaid/dist/mermaid.min.js"></script>{% endif %}
</head><body>
<p><a href="index.html">&larr; all projects</a></p>
<h1>{{ project.name }}</h1>
<div class="aliases">Aliases: {{ project.aliases | join(', ') or '(none)' }} — {{ project.first_seen or '?' }} to {{ project.last_seen or '?' }}</div>

<div class="graph-wrap">
{% if has_svg %}
<object data="{{ project.id }}.svg" type="image/svg+xml" style="max-width:100%"></object>
{% else %}
<pre class="mermaid">
{{ mermaid_text }}
</pre>
<script>mermaid.initialize({startOnLoad:true});</script>
{% endif %}
</div>

<h2>Organizations</h2>
<table>
<tr><th>Organization</th><th>Role</th><th>Alternate roles</th><th>Evidence</th><th>People</th><th>First seen</th><th>Last seen</th></tr>
{% for o in orgs %}
<tr>
  <td>{{ o.canonical_name }}{% if o.is_internal %} <span class="badge" style="background:#222">internal</span>{% endif %}</td>
  <td><span class="badge" style="background:{{ o.color }}">{{ o.role }}</span></td>
  <td>{{ o.alternate_roles }}</td>
  <td>{{ o.evidence_count }}</td>
  <td>{{ o.person_count }}</td>
  <td>{{ o.first_seen or '' }}</td>
  <td>{{ o.last_seen or '' }}</td>
</tr>
{% endfor %}
</table>

<h2>People</h2>
<table>
<tr><th>Person</th><th>Organization</th><th>Title</th><th>Function</th><th>Messages</th><th>Meetings</th><th>First seen</th><th>Last seen</th></tr>
{% for p in people %}
<tr>
  <td>{{ p.canonical_name }}</td>
  <td>{{ p.org_name or '(unknown)' }}</td>
  <td>{{ p.title or '' }}</td>
  <td>{{ p.function }}</td>
  <td>{{ p.message_count }}</td>
  <td>{{ p.meeting_count }}</td>
  <td>{{ p.first_seen or '' }}</td>
  <td>{{ p.last_seen or '' }}</td>
</tr>
{% endfor %}
</table>

<h2>Organization relationships</h2>
<table>
<tr><th>From</th><th>Nature</th><th>To</th><th>Evidence</th></tr>
{% for r in relationships %}
<tr><td>{{ r.from_name }}</td><td>{{ r.nature }}</td><td>{{ r.to_name }}</td><td>{{ r.evidence_count }}</td></tr>
{% endfor %}
</table>

</body></html>
""")


def render_index_and_tables(graph: dict) -> None:
    from .config import load_config
    from .render_mermaid import render_project_mermaid

    config = load_config()
    conn = db.get_connection()

    index_rows = []
    for project in graph["projects"]:
        pid = project["id"]
        orgs = []
        for o in [n for n in project["nodes"] if n["type"] == "org"]:
            row = conn.execute("SELECT * FROM organizations WHERE org_id=?", (o["id"],)).fetchone()
            orgs.append({
                "canonical_name": row["canonical_name"],
                "is_internal": bool(row["is_internal"]),
                "role": o["role"],
                "color": config.org_role_colors.get(o["role"], "#BBBBBB"),
                "evidence_count": o["evidence_count"],
                "person_count": o.get("person_count", 0),
                "first_seen": None,
                "last_seen": None,
            })

        people = []
        org_names = {n["id"]: n["label"] for n in project["nodes"] if n["type"] == "org"}
        for p in sorted([n for n in project["nodes"] if n["type"] == "person"], key=lambda p: -(p.get("message_count") or 0)):
            people.append({
                "canonical_name": p["label"],
                "org_name": org_names.get(p.get("org")),
                "title": p.get("title"),
                "function": p.get("function") or "unknown",
                "message_count": p.get("message_count") or 0,
                "meeting_count": p.get("meeting_count") or 0,
                "first_seen": None,
                "last_seen": None,
            })

        relationships = []
        for e in project["edges"]:
            if e["type"] != "contracted_by":
                continue
            from_org = conn.execute("SELECT canonical_name FROM organizations WHERE org_id=?", (e["from"],)).fetchone()
            to_org = conn.execute("SELECT canonical_name FROM organizations WHERE org_id=?", (e["to"],)).fetchone()
            relationships.append({
                "from_name": from_org["canonical_name"] if from_org else e["from"],
                "to_name": to_org["canonical_name"] if to_org else e["to"],
                "nature": e["label"],
                "evidence_count": e["weight"],
            })

        has_svg = (paths.BUILD_DIR / f"{pid}.svg").exists()
        html = _PROJECT_TEMPLATE.render(
            css=_BASE_CSS, project=project, orgs=orgs, people=people, relationships=relationships,
            has_svg=has_svg, mermaid_text=render_project_mermaid(project),
        )
        (paths.BUILD_DIR / f"{pid}.html").write_text(html, encoding="utf-8")

        index_rows.append({
            "id": pid, "name": project["name"], "aliases": project["aliases"],
            "org_count": len(orgs), "person_count": len(people),
            "first_seen": project.get("first_seen"), "last_seen": project.get("last_seen"),
        })

    conn.close()
    index_html = _INDEX_TEMPLATE.render(css=_BASE_CSS, projects=index_rows)
    (paths.BUILD_DIR / "index.html").write_text(index_html, encoding="utf-8")
    print(f"Wrote index.html + {len(index_rows)} project pages to {paths.BUILD_DIR}")
