"""Parse stage for emails (plan §2.1-2.2): reads raw/emails/*.json, strips quoted
reply chains, reconstructs threads, drops noise, and emits Document records.

Deterministic only — no LLM calls happen here.
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone

from email_reply_parser import EmailReplyParser

from . import paths
from .models import Document, Participant
from .textnorm import collapse_whitespace, stable_id

NOISE_SUBJECT_PATTERNS = [
    r"^automatic reply", r"^out of office", r"undeliverable", r"^delivery status notification",
    r"^read: ", r"^accepted: ", r"^declined: ", r"^tentative: ", r"^canceled: ", r"^cancelled: ",
    r"newsletter", r"unsubscribe",
]
_NOISE_SUBJECT_RE = re.compile("|".join(NOISE_SUBJECT_PATTERNS), re.IGNORECASE)

NOISE_SENDER_PATTERNS = [
    r"^noreply@", r"^no-reply@", r"^donotreply@", r"^notifications?@", r"^mailer-daemon@",
    r"^postmaster@",
]
_NOISE_SENDER_RE = re.compile("|".join(NOISE_SENDER_PATTERNS), re.IGNORECASE)

MIN_BODY_CHARS = 40

_SUBJECT_PREFIX_RE = re.compile(r"^\s*(re|fw|fwd)\s*:\s*", re.IGNORECASE)


def normalize_subject(subject: str) -> str:
    s = subject or ""
    while True:
        new_s = _SUBJECT_PREFIX_RE.sub("", s)
        if new_s == s:
            break
        s = new_s
    return collapse_whitespace(s).lower()


def strip_quoted_reply(body: str) -> str:
    if not body:
        return ""
    try:
        stripped = EmailReplyParser.parse_reply(body)
    except Exception:
        stripped = body
    return (stripped or "").strip()


def is_noise(subject: str, sender_email: str, stripped_body: str) -> bool:
    if subject and _NOISE_SUBJECT_RE.search(subject):
        return True
    if sender_email and _NOISE_SENDER_RE.search(sender_email):
        return True
    if len(stripped_body) < MIN_BODY_CHARS:
        return True
    return False


class _UnionFind:
    def __init__(self):
        self.parent: dict[str, str] = {}

    def find(self, x: str) -> str:
        self.parent.setdefault(x, x)
        while self.parent[x] != x:
            x = self.parent[x]
        return x

    def union(self, a: str, b: str) -> None:
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self.parent[ra] = rb


def _load_raw_emails() -> list[dict]:
    records = []
    if not paths.RAW_EMAILS_DIR.exists():
        return records
    for path in sorted(paths.RAW_EMAILS_DIR.glob("*.json")):
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
            data["_raw_path"] = str(path)
            records.append(data)
    return records


def reconstruct_threads(raw_emails: list[dict]) -> dict[str, str]:
    """Returns {email_id: thread_id}. Union-find over Message-ID / In-Reply-To /
    References; falls back to normalized subject when headers are missing
    (plan §2.1's "fallback of normalized-subject ... clustering")."""
    uf = _UnionFind()
    by_message_id: dict[str, str] = {}

    for raw in raw_emails:
        mid = raw.get("message_id")
        if mid:
            by_message_id[mid] = raw["email_id"]
            uf.find(mid)

    for raw in raw_emails:
        mid = raw.get("message_id")
        if not mid:
            continue
        linked_ids = list(raw.get("references") or [])
        if raw.get("in_reply_to"):
            linked_ids.append(raw["in_reply_to"])
        for ref in linked_ids:
            uf.union(mid, ref)

    email_id_to_thread: dict[str, str] = {}
    for raw in raw_emails:
        mid = raw.get("message_id")
        if mid:
            root = uf.find(mid)
            email_id_to_thread[raw["email_id"]] = stable_id("thread", root)
        else:
            subj_key = normalize_subject(raw.get("subject") or "") or raw["email_id"]
            email_id_to_thread[raw["email_id"]] = stable_id("thread", "subj", subj_key)

    return email_id_to_thread


def _participants(raw: dict) -> list[Participant]:
    parts = [Participant(name=raw.get("sender_name"), email=raw.get("sender_email"), kind="from")]
    for r in raw.get("to") or []:
        parts.append(Participant(name=r.get("name"), email=r.get("email"), kind="to"))
    for r in raw.get("cc") or []:
        parts.append(Participant(name=r.get("name"), email=r.get("email"), kind="cc"))
    return parts


def parse_emails() -> list[Document]:
    raw_emails = _load_raw_emails()
    thread_map = reconstruct_threads(raw_emails)

    docs = []
    dropped = 0
    for raw in raw_emails:
        stripped = strip_quoted_reply(raw.get("body") or "")
        if is_noise(raw.get("subject") or "", raw.get("sender_email") or "", stripped):
            dropped += 1
            continue
        docs.append(
            Document(
                doc_id=stable_id("msg", raw["email_id"]),
                source_type="email",
                thread_id=thread_map[raw["email_id"]],
                subject=raw.get("subject") or "",
                sent_at=raw.get("sent_time") or raw.get("received_time"),
                raw_path=raw.get("_raw_path"),
                participants=_participants(raw),
                body_stripped=stripped,
            )
        )
    print(f"Parsed {len(docs)} emails ({dropped} dropped as noise) into {len({d.thread_id for d in docs})} threads.")
    return docs
