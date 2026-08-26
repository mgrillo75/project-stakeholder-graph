"""Pydantic records for the two append-only ledgers: normalized/documents.jsonl
and extracted/assertions.jsonl (plan §3.1). Everything downstream of these two
files is derived and safe to delete and rebuild.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

SourceType = Literal["email", "transcript"]
ProjectAssignMethod = Literal["seed", "code", "thread", "llm", "manual", "unassigned"]

AssertionKind = Literal[
    "project_mention",
    "organization_mention",
    "person_mention",
    "role_assertion",
    "org_relationship_assertion",
    "person_function_assertion",
    "membership_hint",  # Track A: person -> org, derived from an email domain
]


class Participant(BaseModel):
    name: str | None = None
    email: str | None = None
    kind: Literal["from", "to", "cc", "attendee", "speaker"] = "to"


class TranscriptSegment(BaseModel):
    seg_id: str
    doc_id: str
    speaker_label: str | None = None
    start_ts: float | None = None
    text: str


class Document(BaseModel):
    doc_id: str
    source_type: SourceType
    thread_id: str
    subject: str = ""
    sent_at: str | None = None  # ISO 8601
    raw_path: str | None = None

    # email fields
    participants: list[Participant] = Field(default_factory=list)
    body_stripped: str = ""

    # transcript fields
    meeting_title: str | None = None
    attendees: list[Participant] = Field(default_factory=list)
    segments: list[TranscriptSegment] = Field(default_factory=list)

    # project assignment (filled by the project_assign stage)
    project_id: str | None = None
    project_assign_method: ProjectAssignMethod = "unassigned"
    project_as_written: str | None = None  # raw matched text, pre-resolution


class Assertion(BaseModel):
    assertion_id: str
    doc_id: str
    source_type: SourceType
    kind: AssertionKind
    payload: dict
    quote: str | None = None
    extractor: str  # e.g. "header_rule:from_field", "llm:v1", "manual"
    extracted_at: str


# ---------------------------------------------------------------------------
# LLM structured-output contract (plan §2.3). This is passed to Anthropic as a
# tool's input_schema so the model is forced to emit exactly this shape.
# ---------------------------------------------------------------------------

LLM_EXTRACTION_SCHEMA = {
    "type": "object",
    "properties": {
        "project_mentions": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "name_as_written": {"type": "string"},
                    "quote": {"type": "string"},
                    "confidence": {"type": "string", "enum": ["explicit", "implied"]},
                },
                "required": ["name_as_written", "quote", "confidence"],
            },
        },
        "organization_mentions": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "name_as_written": {"type": "string"},
                    "quote": {"type": "string"},
                },
                "required": ["name_as_written", "quote"],
            },
        },
        "person_mentions": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "name_as_written": {"type": "string"},
                    "email_if_stated": {"type": ["string", "null"]},
                    "org_as_written": {"type": ["string", "null"]},
                    "title_as_written": {"type": ["string", "null"]},
                    "quote": {"type": "string"},
                },
                "required": ["name_as_written", "quote"],
            },
        },
        "role_assertions": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "org_as_written": {"type": "string"},
                    "project_as_written": {"type": "string"},
                    "role": {"type": "string"},
                    "quote": {"type": "string"},
                },
                "required": ["org_as_written", "project_as_written", "role", "quote"],
            },
        },
        "org_relationship_assertions": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "from_org": {"type": "string"},
                    "to_org": {"type": "string"},
                    "relation": {"type": "string"},
                    "project_as_written": {"type": "string"},
                    "quote": {"type": "string"},
                },
                "required": ["from_org", "to_org", "relation", "project_as_written", "quote"],
            },
        },
        "person_function_assertions": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "person_as_written": {"type": "string"},
                    "project_as_written": {"type": "string"},
                    "function": {"type": "string"},
                    "quote": {"type": "string"},
                },
                "required": ["person_as_written", "project_as_written", "function", "quote"],
            },
        },
    },
    "required": [
        "project_mentions",
        "organization_mentions",
        "person_mentions",
        "role_assertions",
        "org_relationship_assertions",
        "person_function_assertions",
    ],
}

PROJECT_CLASSIFICATION_SCHEMA = {
    "type": "object",
    "properties": {
        "answer": {
            "type": "string",
            "description": (
                "Exactly one known project name from the supplied list, "
                "or 'NEW: <name>' if the text clearly concerns a real, "
                "specific project not on the list, or 'NONE'."
            ),
        }
    },
    "required": ["answer"],
}


def _seal_strict_json_schema(node: dict) -> dict:
    """Structured-output JSON schemas require `additionalProperties: false`
    plus every property name present in `required` on every object node
    (optionality is instead expressed by a nullable `type`). Applied
    recursively so the hand-written schemas above only need to state intent
    once and don't have to repeat this boilerplate at every nesting level."""
    if node.get("type") == "object" and "properties" in node:
        node["additionalProperties"] = False
        node["required"] = list(node["properties"].keys())
        for prop in node["properties"].values():
            _seal_strict_json_schema(prop)
    elif node.get("type") == "array" and "items" in node:
        _seal_strict_json_schema(node["items"])
    return node


LLM_EXTRACTION_SCHEMA = _seal_strict_json_schema(LLM_EXTRACTION_SCHEMA)
PROJECT_CLASSIFICATION_SCHEMA = _seal_strict_json_schema(PROJECT_CLASSIFICATION_SCHEMA)
