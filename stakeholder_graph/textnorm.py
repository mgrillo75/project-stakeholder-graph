"""Deterministic text-normalization helpers shared by extraction and resolution.

Nothing here calls an LLM. Everything here must be safe to re-run any number of
times on the same input (idempotent), since resolution re-runs constantly.
"""

from __future__ import annotations

import hashlib
import re
import unicodedata

LEGAL_SUFFIXES = [
    "incorporated", "inc", "llc", "l.l.c", "ltd", "limited", "corp", "corporation",
    "co", "company", "gmbh", "pty", "pte", "bv", "sa", "srl", "plc", "llp",
]
_LEGAL_SUFFIX_RE = re.compile(
    r"[,\.]?\s+(" + "|".join(re.escape(s) for s in LEGAL_SUFFIXES) + r")\.?\s*$",
    re.IGNORECASE,
)

NAME_TITLES = [
    "mr", "mrs", "ms", "dr", "prof", "pe", "p.e", "p.eng", "eng", "eit",
]
_NAME_TITLE_RE = re.compile(
    r"^(" + "|".join(re.escape(t) for t in NAME_TITLES) + r")\.?\s+",
    re.IGNORECASE,
)
_NAME_SUFFIX_RE = re.compile(
    r",?\s+(" + "|".join(re.escape(t) for t in NAME_TITLES) + r")\.?$",
    re.IGNORECASE,
)

_WHITESPACE_RE = re.compile(r"\s+")
_PUNCT_RE = re.compile(r"[^\w\s&]")


def strip_diacritics(text: str) -> str:
    normalized = unicodedata.normalize("NFKD", text)
    return "".join(c for c in normalized if not unicodedata.combining(c))


def collapse_whitespace(text: str) -> str:
    return _WHITESPACE_RE.sub(" ", text).strip()


def normalize_display_name(raw: str) -> str:
    """"Sanchez, Michael" -> "Michael Sanchez"; strips titles/quotes/whitespace."""
    if not raw:
        return ""
    name = raw.strip().strip('"').strip()
    name = strip_diacritics(name)
    if "," in name:
        parts = [p.strip() for p in name.split(",", 1)]
        if len(parts) == 2 and parts[0] and parts[1]:
            name = f"{parts[1]} {parts[0]}"
    name = _NAME_TITLE_RE.sub("", name)
    name = _NAME_SUFFIX_RE.sub("", name)
    return collapse_whitespace(name)


def normalize_person_key(raw: str) -> str:
    """Lowercase, diacritic-free, title-free key used for exact-match resolution."""
    return normalize_display_name(raw).lower()


def first_name_of(canonical_name: str) -> str:
    parts = canonical_name.strip().split()
    return parts[0] if parts else ""


def normalize_org_name(raw: str) -> str:
    if not raw:
        return ""
    name = strip_diacritics(raw.strip())
    name = name.replace("&", " and ")
    name = _PUNCT_RE.sub(" ", name)
    name = collapse_whitespace(name).lower()
    # Strip a trailing legal suffix once (handles "Acme Controls Systems LLC" etc).
    name = re.sub(
        r"\s+(" + "|".join(re.escape(s.replace(".", "")) for s in LEGAL_SUFFIXES) + r")$",
        "",
        name,
    )
    return collapse_whitespace(name)


def acronym_of(normalized_org_name: str) -> str:
    return "".join(w[0] for w in normalized_org_name.split() if w)


def normalize_project_name(raw: str) -> str:
    if not raw:
        return ""
    name = strip_diacritics(raw.strip())
    name = collapse_whitespace(name).lower()
    name = re.sub(r"[^\w\s-]", "", name)
    return collapse_whitespace(name)


def domain_of_email(email: str) -> str | None:
    if not email or "@" not in email:
        return None
    return email.strip().lower().split("@")[-1].strip(">").strip()


def normalize_quote(text: str) -> str:
    return collapse_whitespace(strip_diacritics(text)).lower()


def quote_appears_in(quote: str, source_text: str) -> bool:
    """Anti-hallucination gate (plan §2.3): the model's quote must actually be
    findable, modulo whitespace/diacritics/case, in the source text."""
    if not quote or not source_text:
        return False
    return normalize_quote(quote) in normalize_quote(source_text)


def stable_id(prefix: str, *parts: str) -> str:
    """Deterministic id: same inputs always hash to the same id, so re-running
    resolve() is idempotent and ids stay stable across runs (plan §5 Phase 4)."""
    digest = hashlib.sha1("\x1f".join(parts).encode("utf-8")).hexdigest()[:12]
    return f"{prefix}_{digest}"
