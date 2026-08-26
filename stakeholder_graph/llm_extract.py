"""Track B — LLM structured extraction (plan §2.3).

Only ever asked for what deterministic rules can't give us: project mentions
(for classification), organization/person mentions beyond headers, and role /
org-relationship / person-function assertions. Every assertion is quote-gated
against the source document text and vocabulary-coerced before being written
to extracted/assertions.jsonl — the two "anti-hallucination rules enforced in
code, not in the prompt".
"""

from __future__ import annotations

from datetime import datetime, timezone

from .config import Config
from .llm_client import call_structured
from .models import Assertion, Document, LLM_EXTRACTION_SCHEMA, PROJECT_CLASSIFICATION_SCHEMA
from .project_assign import doc_search_text
from .textnorm import quote_appears_in, stable_id

CLASSIFY_SYSTEM = (
    "You classify which known project a piece of correspondence concerns. "
    "Answer only through the tool call. Do not guess if the text gives no clue."
)

EXTRACT_SYSTEM = (
    "You extract only what is stated or clearly implied by the given text: "
    "organizations, people, and (if present) their roles/relationships on the "
    "named project. Do not infer roles or relationships from your own general "
    "knowledge of any named company or person — only from this text. Every "
    "item you report must include a `quote` that is a short, verbatim "
    "substring of the text you were given."
)

CHUNK_CHAR_TARGET = 3000 * 4  # ~3000 tokens, rough chars-per-token proxy
CHUNK_OVERLAP_SEGMENTS = 2
EMAIL_BODY_CHAR_CAP = 12000


def classify_project(text: str, known_project_names: list[str]) -> str:
    listing = "\n".join(f"- {n}" for n in known_project_names) or "(no known projects yet)"
    user = (
        f"Known projects:\n{listing}\n\n"
        "Which known project does the following text concern? Reply with the "
        "exact project name from the list, 'NEW: <name>' if it clearly concerns "
        "a specific real project not on the list, or 'NONE' if you can't tell.\n\n"
        f"---\n{text}\n---"
    )
    result = call_structured(CLASSIFY_SYSTEM, user, PROJECT_CLASSIFICATION_SCHEMA, "classify_project")
    return result.get("answer", "NONE")


def _chunk_transcript(doc: Document) -> list[str]:
    """Chunks at ~CHUNK_CHAR_TARGET chars, respecting segment boundaries, with a
    small overlap of whole segments between consecutive chunks."""
    segs = doc.segments
    if not segs:
        return []
    chunks = []
    start, n = 0, len(segs)
    while start < n:
        end, length = start, 0
        while end < n and (length < CHUNK_CHAR_TARGET or end == start):
            length += len(segs[end].text)
            end += 1
        chunks.append(" ".join(s.text for s in segs[start:end]))
        if end >= n:
            break
        start = max(end - CHUNK_OVERLAP_SEGMENTS, start + 1)
    return chunks


def _doc_texts_for_extraction(doc: Document) -> list[str]:
    if doc.source_type == "email":
        return [doc.body_stripped[:EMAIL_BODY_CHAR_CAP]] if doc.body_stripped else []
    if not doc.segments:
        return []
    return _chunk_transcript(doc)


def _coerce_vocab(value: str, allowed: dict) -> str:
    return value if value in allowed else "unknown"


def extract_structured_assertions(doc: Document, config: Config) -> list[Assertion]:
    if not doc.project_as_written:
        return []

    texts = _doc_texts_for_extraction(doc)
    if not texts:
        return []

    known_projects = [s.canonical for s in config.project_seeds] or [doc.project_as_written]
    known_orgs = [o.canonical for o in config.org_aliases]
    org_roles = ", ".join(config.org_roles.keys())
    person_functions = ", ".join(config.person_functions.keys())
    relationship_natures = ", ".join(config.org_relationship_natures.keys())

    assertions: list[Assertion] = []
    now = datetime.now(timezone.utc).isoformat()

    for chunk_idx, chunk_text in enumerate(texts):
        context = (
            f"This text concerns project: {doc.project_as_written}\n"
            f"Known projects: {', '.join(known_projects)}\n"
            f"Known organizations so far: {', '.join(known_orgs) or '(none yet)'}\n"
            f"Valid `role` values: {org_roles}\n"
            f"Valid `function` values: {person_functions}\n"
            f"Valid `relation` values: {relationship_natures}\n\n"
            f"---\n{chunk_text}\n---"
        )
        try:
            result = call_structured(EXTRACT_SYSTEM, context, LLM_EXTRACTION_SCHEMA, "extract")
        except Exception as e:
            print(f"  LLM extraction failed for {doc.doc_id} chunk {chunk_idx}: {e}")
            continue

        def make(kind: str, payload: dict, quote: str) -> Assertion | None:
            if not quote_appears_in(quote, chunk_text):
                return None
            return Assertion(
                assertion_id=stable_id("assert", doc.doc_id, str(chunk_idx), kind, quote),
                doc_id=doc.doc_id,
                source_type=doc.source_type,
                kind=kind,
                payload=payload,
                quote=quote,
                extractor="llm:v1",
                extracted_at=now,
            )

        for m in result.get("project_mentions", []):
            a = make("project_mention", m, m.get("quote", ""))
            if a:
                assertions.append(a)
        for m in result.get("organization_mentions", []):
            a = make("organization_mention", m, m.get("quote", ""))
            if a:
                assertions.append(a)
        for m in result.get("person_mentions", []):
            a = make("person_mention", m, m.get("quote", ""))
            if a:
                assertions.append(a)
        for m in result.get("role_assertions", []):
            m = {**m, "role": _coerce_vocab(m.get("role", ""), config.org_roles)}
            a = make("role_assertion", m, m.get("quote", ""))
            if a:
                assertions.append(a)
        for m in result.get("org_relationship_assertions", []):
            m = {**m, "relation": _coerce_vocab(m.get("relation", ""), config.org_relationship_natures)}
            a = make("org_relationship_assertion", m, m.get("quote", ""))
            if a:
                assertions.append(a)
        for m in result.get("person_function_assertions", []):
            m = {**m, "function": _coerce_vocab(m.get("function", ""), config.person_functions)}
            a = make("person_function_assertion", m, m.get("quote", ""))
            if a:
                assertions.append(a)

    return assertions
