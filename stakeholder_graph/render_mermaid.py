"""Mermaid renderer (plan §4.1): a .mmd per project, "worth generating for
free" since it renders inline in GitHub/Notion/Obsidian with zero tooling.
"""

from __future__ import annotations

from . import paths

OWNER_SIDE_ROLES = {"client", "end_user", "principal"}


def _clean(label: str) -> str:
    return (label or "").replace('"', "'").replace("\n", " ")


def render_project_mermaid(project: dict) -> str:
    lines = ["flowchart TD", f'  {project["id"]}["{_clean(project["name"])}"]']

    org_nodes = {n["id"]: n for n in project["nodes"] if n["type"] == "org"}
    person_nodes = [n for n in project["nodes"] if n["type"] == "person"]

    for org in org_nodes.values():
        badge = f' ({org["person_count"]} people)' if org.get("person_count") else ""
        lines.append(f'  {org["id"]}(["{_clean(org["label"])}{badge} · {org["role"]}"])')
        if org["role"] in OWNER_SIDE_ROLES:
            lines.append(f'  {org["id"]} -->|{org["role"]}| {project["id"]}')
        else:
            lines.append(f'  {project["id"]} -->|{org["role"]}| {org["id"]}')

    for edge in project["edges"]:
        if edge["type"] == "contracted_by":
            lines.append(f'  {edge["from"]} -.->|{_clean(edge["label"])}| {edge["to"]}')

    for person in person_nodes:
        if person.get("org") in org_nodes:
            continue  # collapsed into the org's count badge
        lines.append(f'  {person["id"]}(("{_clean(person["label"])}"))')
        lines.append(f'  {person["id"]} -.->|{person.get("function") or "unknown"}| {project["id"]}')

    return "\n".join(lines)


def render_all(graph: dict) -> None:
    paths.BUILD_DIR.mkdir(parents=True, exist_ok=True)
    for project in graph["projects"]:
        mmd_path = paths.BUILD_DIR / f"{project['id']}.mmd"
        mmd_path.write_text(render_project_mermaid(project), encoding="utf-8")
    print(f"Wrote .mmd files for {len(graph['projects'])} projects to {paths.BUILD_DIR}")
