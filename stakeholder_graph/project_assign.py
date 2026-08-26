"""Project-assignment cascade (plan §2.2 "the critical, urgent piece").

First match wins, applied at thread level and propagated to every message in
the thread:
  1. seed list match (config/projects.yaml canonical/aliases)
  2. project-code regex
  3. thread inheritance
  4. LLM classification against the known list (only for still-unmatched threads)
  5. __unassigned__

This only decides `project_as_written` + `project_assign_method` on each
Document — it does NOT resolve to a project_id. That mapping happens in the
`resolve` stage so that fixing a project's aliases never requires re-running
this (and possibly re-invoking the LLM).
"""

from __future__ import annotations

import re
from typing import Callable

from .config import Config, ProjectSeed, register_discovered_projects
from .models import Document
from .textnorm import collapse_whitespace, normalize_project_name

UNASSIGNED = "__unassigned__"

ClassifyFn = Callable[[str, list[str]], str]  # (text, known_project_names) -> answer


def doc_search_text(doc: Document) -> str:
    if doc.source_type == "email":
        return f"{doc.subject}\n{doc.body_stripped}"
    parts = [doc.subject or "", doc.meeting_title or ""]
    parts.extend(seg.text for seg in doc.segments)
    return "\n".join(parts)


def _seed_match(text: str, seeds: list[ProjectSeed]) -> str | None:
    norm_text = normalize_project_name(text)
    if not norm_text:
        return None
    for seed in seeds:
        candidates = [seed.canonical, *seed.aliases]
        for cand in candidates:
            norm_cand = normalize_project_name(cand)
            if norm_cand and norm_cand in norm_text:
                return seed.canonical
    return None


def _code_match(text: str, seeds: list[ProjectSeed], patterns: list[str]) -> str | None:
    # First, codes explicitly tied to a seeded project.
    for seed in seeds:
        for code in seed.codes:
            if re.search(re.escape(code), text, re.IGNORECASE):
                return seed.canonical
    # Then generic org-wide code patterns — a hit here is a strong "this belongs
    # to *some* project" signal even if we can't yet say which one; treat the
    # matched code itself as the (candidate) project identifier.
    for pattern in patterns:
        m = re.search(pattern, text)
        if m:
            code = m.group(0)
            for seed in seeds:
                if code in seed.codes:
                    return seed.canonical
            return f"NEW: {code}"
    return None


def _direct_match(doc: Document, config: Config) -> tuple[str | None, str | None]:
    text = doc_search_text(doc)
    hit = _seed_match(text, config.project_seeds)
    if hit:
        return hit, "seed"
    hit = _code_match(text, config.project_seeds, config.project_code_patterns)
    if hit:
        return hit, "code"
    return None, None


def assign_deterministic(docs: list[Document], config: Config) -> None:
    """Steps 1-3. Mutates docs in place."""
    threads: dict[str, list[Document]] = {}
    for d in docs:
        threads.setdefault(d.thread_id, []).append(d)

    for thread_docs in threads.values():
        direct = [(d, *_direct_match(d, config)) for d in thread_docs]
        thread_project = next((proj for _, proj, _ in direct if proj), None)
        if thread_project is None:
            continue
        for d, proj, method in direct:
            if proj == thread_project:
                d.project_as_written = thread_project
                d.project_assign_method = method
            else:
                d.project_as_written = thread_project
                d.project_assign_method = "thread"


def assign_llm(docs: list[Document], config: Config, classify_fn: ClassifyFn | None) -> None:
    """Step 4-5. Only touches documents still unassigned after step 1-3.

    `known_names` grows as threads are processed within this same pass, so a
    project discovered from one thread is available for exact-name reuse by
    the next thread instead of being re-invented under slightly different
    wording — this is what lets project discovery converge on one canonical
    name per real project without a human seeding it first.
    """
    threads: dict[str, list[Document]] = {}
    for d in docs:
        if d.project_as_written is None:
            threads.setdefault(d.thread_id, []).append(d)

    known_names = [s.canonical for s in config.project_seeds]
    for thread_docs in threads.values():
        if classify_fn is None:
            for d in thread_docs:
                d.project_assign_method = "unassigned"
            continue
        rep_text = max((doc_search_text(d) for d in thread_docs), key=len)
        answer = collapse_whitespace(classify_fn(rep_text[:6000], known_names))
        if answer.upper() == "NONE" or not answer:
            project_as_written, method = None, "unassigned"
        elif answer.upper().startswith("NEW:"):
            project_as_written, method = answer, "llm"
            discovered_name = answer.split(":", 1)[1].strip()
            if discovered_name and discovered_name not in known_names:
                known_names.append(discovered_name)
        elif answer in known_names:
            project_as_written, method = answer, "llm"
        else:
            # Model didn't follow the contract exactly; treat as a NEW candidate
            # rather than silently discarding or silently trusting it verbatim.
            project_as_written, method = f"NEW: {answer}", "llm"
            known_names.append(answer)
        for d in thread_docs:
            d.project_as_written = project_as_written
            d.project_assign_method = method


def _collect_new_candidates(docs: list[Document]) -> list[str]:
    """Everything the cascade flagged as `NEW: <name>` — from a bare
    project-code regex hit (deterministic) or the LLM's classification
    (`llm`) — is a project-discovery candidate, deduplicated in first-seen
    order."""
    seen, names = set(), []
    for d in docs:
        if d.project_as_written and d.project_as_written.startswith("NEW: "):
            name = d.project_as_written[len("NEW: "):].strip()
            if name and name not in seen:
                seen.add(name)
                names.append(name)
    return names


def assign_projects(docs: list[Document], config: Config, classify_fn: ClassifyFn | None = None) -> Config:
    """Runs the full cascade, including step-4-5's project *discovery*: any
    `NEW: <name>` candidate the cascade turns up gets registered as a real
    seed project (config/projects.discovered.yaml, via
    config.register_discovered_projects) and the deterministic steps are
    re-run so those documents flip from `llm`/`code` to a clean `seed` match
    — self-bootstrapping the seed list instead of requiring
    config/projects.yaml to be hand-written first. Returns the (possibly
    updated) Config so callers reuse it rather than re-reading stale seeds.
    """
    assign_deterministic(docs, config)
    assign_llm(docs, config, classify_fn)

    candidates = _collect_new_candidates(docs)
    if candidates:
        config = register_discovered_projects(candidates, config)
        # A discovered name is often a synthesized/paraphrased label (e.g. from
        # the LLM) rather than a literal substring of the source text, so a
        # deterministic re-match can't be relied on to pick it back up — instead
        # directly confirm it on the documents that produced it. A bare-code
        # discovery (verbatim regex hit) would also re-match deterministically,
        # but this is simpler and correct either way.
        registered = set(candidates)
        for d in docs:
            if d.project_as_written and d.project_as_written.startswith("NEW: "):
                name = d.project_as_written[len("NEW: "):].strip()
                if name in registered:
                    d.project_as_written = name

    counts: dict[str, int] = {}
    for d in docs:
        counts[d.project_assign_method] = counts.get(d.project_assign_method, 0) + 1
    print(f"Project assignment: {counts}")
    return config
