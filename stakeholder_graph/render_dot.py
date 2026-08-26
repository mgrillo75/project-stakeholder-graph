"""Graphviz renderer (plan §4.1-4.2): build/graph.json -> one .dot (+ .svg if the
`dot` binary is on PATH) per project.

Visual grammar:
  - project: bold rounded box, center
  - org: ellipse filled by role color; internal = bold dark border; unknown =
    dashed grey border
  - people are clustered under their org, collapsed to a count badge by
    default (--show-people, or top-N by message_count, reveals individuals)
  - owner-side roles (client/end_user/principal) draw org -> project so they
    rank above it; delivery-side roles draw project -> org so they rank below
    it — this is what turns the layout into bands instead of a radial blob.
"""

from __future__ import annotations

import shutil
import subprocess

from . import paths
from .config import load_config

OWNER_SIDE_ROLES = {"client", "end_user", "principal"}

TOP_N_PEOPLE_DEFAULT = 5


def _escape(label: str) -> str:
    return (label or "").replace('"', '\\"')


def _org_style(role: str, colors: dict) -> dict:
    color = colors.get(role, colors.get("unknown", "#BBBBBB"))
    style = {"style": "filled", "fillcolor": color, "fontcolor": "white"}
    if role == "internal":
        style.update({"penwidth": "3", "color": "black"})
    elif role == "unknown":
        style.update({"style": "filled,dashed", "fontcolor": "black", "fillcolor": "#EEEEEE", "color": "#999999"})
    return style


def _attrs(d: dict) -> str:
    return ", ".join(f'{k}="{v}"' for k, v in d.items())


def render_project_dot(project: dict, show_people: bool, top_n: int) -> str:
    config = load_config()
    colors = config.org_role_colors

    lines = [
        "digraph stakeholders {",
        '  rankdir=TB; splines=true; nodesep=0.4; ranksep=0.6;',
        '  node [fontname="Helvetica"]; edge [fontname="Helvetica", fontsize=10];',
    ]

    proj_label = project["name"]
    if project.get("aliases"):
        proj_label += "\\n" + ", ".join(project["aliases"][:4])
    lines.append(
        f'  "{project["id"]}" [label="{_escape(proj_label)}", shape=box, '
        f'style="rounded,bold", fontsize=16, penwidth=2];'
    )

    org_nodes = [n for n in project["nodes"] if n["type"] == "org"]
    person_nodes = [n for n in project["nodes"] if n["type"] == "person"]
    people_by_org: dict[str, list[dict]] = {}
    for p in person_nodes:
        people_by_org.setdefault(p.get("org"), []).append(p)

    for org in org_nodes:
        style = _org_style(org["role"], colors)
        badge = f' ({org["person_count"]} people)' if org.get("person_count") else ""
        label = f'{org["label"]}{badge}'

        members = sorted(people_by_org.get(org["id"], []), key=lambda p: -(p.get("message_count") or 0))
        show_members = members if show_people else [m for m in members if m.get("function") not in (None, "participant")]
        show_members = show_members[:top_n] if not show_people else members

        if show_members:
            lines.append(f'  subgraph "cluster_{org["id"]}" {{')
            lines.append(f'    label="{_escape(label)} — {org["role"]}"; style=rounded; color="{style.get("fillcolor")}";')
            lines.append(f'    "{org["id"]}" [label="{_escape(label)}", shape=ellipse, {_attrs(style)}];')
            for person in show_members:
                title = f'\\n{person["title"]}' if person.get("title") else ""
                lines.append(
                    f'    "{person["id"]}" [label="{_escape(person["label"])}{title}", '
                    f'shape=plaintext, fontsize=10];'
                )
                lines.append(f'    "{org["id"]}" -> "{person["id"]}" [style=dotted, arrowhead=none, color=gray];')
            lines.append("  }")
        else:
            lines.append(f'  "{org["id"]}" [label="{_escape(label)}", shape=ellipse, {_attrs(style)}];')

        if org["role"] in OWNER_SIDE_ROLES:
            src, dst = org["id"], project["id"]
        else:
            src, dst = project["id"], org["id"]
        weight = max(1, org.get("evidence_count") or 1)
        lines.append(
            f'  "{src}" -> "{dst}" [label="{_escape(org["role"])}", penwidth={min(1 + weight ** 0.5, 6):.1f}];'
        )

    # People with no known org: explicit dashed grey edge straight to the project.
    for person in people_by_org.get(None, []):
        title = f'\\n{person["title"]}' if person.get("title") else ""
        lines.append(
            f'  "{person["id"]}" [label="{_escape(person["label"])}{title}", shape=plaintext, fontsize=10];'
        )
        lines.append(
            f'  "{person["id"]}" -> "{project["id"]}" '
            f'[label="{_escape(person.get("function") or "unknown")}", style=dashed, color=gray];'
        )

    for edge in project["edges"]:
        if edge["type"] != "contracted_by":
            continue
        lines.append(
            f'  "{edge["from"]}" -> "{edge["to"]}" [label="{_escape(edge["label"])}", '
            f'color="#555555", fontcolor="#555555", style=bold];'
        )

    lines.append("}")
    return "\n".join(lines)


def render_all(graph: dict, show_people: bool = False, top_n: int = TOP_N_PEOPLE_DEFAULT) -> None:
    paths.BUILD_DIR.mkdir(parents=True, exist_ok=True)
    dot_bin = shutil.which("dot")
    if not dot_bin:
        print("Note: `dot` (Graphviz) not found on PATH — writing .dot files only, no .svg.")

    for project in graph["projects"]:
        slug = project["id"]
        dot_text = render_project_dot(project, show_people, top_n)
        dot_path = paths.BUILD_DIR / f"{slug}.dot"
        dot_path.write_text(dot_text, encoding="utf-8")
        if dot_bin:
            svg_path = paths.BUILD_DIR / f"{slug}.svg"
            try:
                subprocess.run([dot_bin, "-Tsvg", str(dot_path), "-o", str(svg_path)], check=True, capture_output=True)
            except subprocess.CalledProcessError as e:
                print(f"  dot failed for {slug}: {e.stderr.decode(errors='replace')[:400]}")
    print(f"Wrote .dot files for {len(graph['projects'])} projects to {paths.BUILD_DIR}")
