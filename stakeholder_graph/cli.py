"""CLI entry point: `python -m stakeholder_graph.cli <stage> [options]`.

Stages mirror the pipeline in plan §3.1: parse -> extract -> resolve -> build -> render.
`run` chains all of them. Each stage is independently re-runnable.
"""

from __future__ import annotations

import argparse
import json

from . import paths
from .config import load_config
from .email_parse import parse_emails
from .jsonl_io import read_jsonl, write_jsonl
from .models import Document
from .project_assign import assign_projects
from .transcript_parse import parse_transcripts


def cmd_parse(args) -> None:
    paths.ensure_dirs()
    docs = parse_emails() + parse_transcripts()
    write_jsonl(paths.DOCUMENTS_JSONL, docs)
    print(f"Wrote {len(docs)} documents to {paths.DOCUMENTS_JSONL}")


def cmd_extract(args) -> None:
    from . import llm_extract

    paths.ensure_dirs()
    config = load_config()
    docs = [Document(**r) for r in read_jsonl(paths.DOCUMENTS_JSONL)]
    if not docs:
        print("No documents found — run `parse` first.")
        return

    classify_fn = None if args.no_llm else llm_extract.classify_project
    config = assign_projects(docs, config, classify_fn)
    write_jsonl(paths.DOCUMENTS_JSONL, docs)

    existing = list(read_jsonl(paths.ASSERTIONS_JSONL))
    already_llm_extracted = {r["doc_id"] for r in existing if r.get("extractor", "").startswith("llm")}
    kept = existing if not args.force_llm else [r for r in existing if not r.get("extractor", "").startswith("llm")]

    new_assertions = []
    if not args.no_llm:
        todo = [d for d in docs if d.doc_id not in already_llm_extracted or args.force_llm]
        todo = [d for d in todo if d.project_as_written and not d.project_as_written.startswith("NEW: ")]
        print(f"Running LLM extraction on {len(todo)} documents...")
        for i, d in enumerate(todo, 1):
            new_assertions.extend(llm_extract.extract_structured_assertions(d, config))
            if i % 10 == 0 or i == len(todo):
                print(f"  {i}/{len(todo)}")

    all_assertions = kept + [a.model_dump() for a in new_assertions]
    write_jsonl(paths.ASSERTIONS_JSONL, all_assertions)
    print(f"Wrote {len(all_assertions)} assertions to {paths.ASSERTIONS_JSONL} ({len(new_assertions)} new).")


def cmd_resolve(args) -> None:
    from . import resolve as resolve_mod

    paths.ensure_dirs()
    resolve_mod.resolve()


def cmd_build(args) -> None:
    from . import graph_export

    paths.ensure_dirs()
    graph_export.export_graph()


def cmd_render(args) -> None:
    from . import render_dot, render_html, render_mermaid

    paths.ensure_dirs()
    with open(paths.GRAPH_JSON, "r", encoding="utf-8") as f:
        graph = json.load(f)
    render_dot.render_all(graph, show_people=args.show_people, top_n=args.top_n)
    render_mermaid.render_all(graph)
    render_html.render_index_and_tables(graph)


def cmd_run(args) -> None:
    cmd_parse(args)
    cmd_extract(args)
    cmd_resolve(args)
    cmd_build(args)
    cmd_render(args)


def main() -> None:
    ap = argparse.ArgumentParser(description="Project stakeholder graph pipeline")
    sub = ap.add_subparsers(dest="stage", required=True)

    p = sub.add_parser("parse", help="raw/ -> normalized/documents.jsonl")
    p.set_defaults(func=cmd_parse)

    p = sub.add_parser("extract", help="assign projects + LLM structured extraction -> extracted/assertions.jsonl")
    p.add_argument("--no-llm", action="store_true", help="deterministic-only, no API calls")
    p.add_argument("--force-llm", action="store_true", help="re-run LLM extraction even for already-processed docs")
    p.set_defaults(func=cmd_extract)

    p = sub.add_parser("resolve", help="deterministic entity resolution -> graph.db")
    p.set_defaults(func=cmd_resolve)

    p = sub.add_parser("build", help="graph.db -> build/graph.json")
    p.set_defaults(func=cmd_build)

    p = sub.add_parser("render", help="build/graph.json -> .dot/.svg/.mmd/.html")
    p.add_argument("--show-people", action="store_true", help="show all people, not just top-N/non-participant")
    p.add_argument("--top-n", type=int, default=5, help="people shown per org when --show-people is off")
    p.set_defaults(func=cmd_render)

    p = sub.add_parser("run", help="run the full pipeline end to end")
    p.add_argument("--no-llm", action="store_true")
    p.add_argument("--force-llm", action="store_true")
    p.add_argument("--show-people", action="store_true")
    p.add_argument("--top-n", type=int, default=5)
    p.set_defaults(func=cmd_run)

    args = ap.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
