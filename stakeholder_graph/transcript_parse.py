"""Parse stage for meeting transcripts (plan §2.1-2.2): normalizes .txt/.vtt/.srt
exports into a segment list and, where present, an attendee roster — "the single
highest-value field in the whole transcript" per the plan, since it's a clean
participant list that needs no LLM.

Deterministic only — no LLM calls happen here.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone
from pathlib import Path

from . import paths
from .models import Document, Participant, TranscriptSegment
from .textnorm import collapse_whitespace, stable_id

_TS_LINE_RE = re.compile(r"^\s*(\d{1,2}:)?\d{1,2}:\d{2}(\.\d+)?\s*$")
_VTT_TS_RE = re.compile(
    r"(\d{1,2}:)?\d{2}:\d{2}[.,]\d{3}\s*-->\s*(\d{1,2}:)?\d{2}:\d{2}[.,]\d{3}"
)
_SRT_INDEX_RE = re.compile(r"^\s*\d+\s*$")
_SPEAKER_PREFIX_RE = re.compile(r"^([A-Z][A-Za-z .'-]{1,40}):\s+(.*)$")
_ATTENDEE_HEADER_RE = re.compile(r"^(attendees?|participants?)\s*[:\-]?\s*$", re.IGNORECASE)
_FILENAME_DATE_RE = re.compile(r"(\d{4}-\d{2}-\d{2})")


def _ts_to_seconds(ts: str) -> float:
    parts = ts.split(":")
    parts = [float(p) for p in parts]
    while len(parts) < 3:
        parts.insert(0, 0.0)
    h, m, s = parts
    return h * 3600 + m * 60 + s


def _extract_attendees(lines: list[str]) -> list[Participant]:
    attendees: list[Participant] = []
    for i, line in enumerate(lines):
        if _ATTENDEE_HEADER_RE.match(line.strip()):
            for follow in lines[i + 1 :]:
                follow = follow.strip()
                if not follow or _ATTENDEE_HEADER_RE.match(follow):
                    break
                if _TS_LINE_RE.match(follow):
                    break
                name = re.split(r"[,;]| - ", follow)[0].strip("-• \t")
                if name:
                    attendees.append(Participant(name=name, kind="attendee"))
            break
    return attendees


def _parse_plaintext(text: str, doc_id: str) -> tuple[list[TranscriptSegment], list[Participant]]:
    """Our observed export shape: a bare 'MM:SS' timestamp on its own line,
    followed by one or more lines of spoken text until the next timestamp."""
    lines = text.splitlines()
    attendees = _extract_attendees(lines)

    segments: list[TranscriptSegment] = []
    current_ts = None
    buffer: list[str] = []
    seg_index = 0

    def flush():
        nonlocal seg_index
        joined = collapse_whitespace(" ".join(buffer))
        if joined:
            speaker_label = None
            m = _SPEAKER_PREFIX_RE.match(joined)
            if m:
                speaker_label, joined = m.group(1).strip(), m.group(2).strip()
            segments.append(
                TranscriptSegment(
                    seg_id=stable_id("seg", doc_id, str(seg_index)),
                    doc_id=doc_id,
                    speaker_label=speaker_label,
                    start_ts=current_ts,
                    text=joined,
                )
            )
            seg_index += 1
        buffer.clear()

    for line in lines:
        stripped = line.strip()
        if _TS_LINE_RE.match(stripped):
            flush()
            current_ts = _ts_to_seconds(stripped)
            continue
        if _ATTENDEE_HEADER_RE.match(stripped) or stripped.lower() == "was this transcript accurate?":
            continue
        if stripped:
            buffer.append(stripped)
    flush()
    return segments, attendees


def _parse_vtt_or_srt(text: str, doc_id: str) -> tuple[list[TranscriptSegment], list[Participant]]:
    lines = text.splitlines()
    attendees = _extract_attendees(lines)

    segments: list[TranscriptSegment] = []
    seg_index = 0
    current_ts = None
    buffer: list[str] = []

    def flush():
        nonlocal seg_index
        joined = collapse_whitespace(" ".join(buffer))
        if joined and joined.upper() != "WEBVTT":
            speaker_label = None
            m = _SPEAKER_PREFIX_RE.match(joined)
            if m:
                speaker_label, joined = m.group(1).strip(), m.group(2).strip()
            segments.append(
                TranscriptSegment(
                    seg_id=stable_id("seg", doc_id, str(seg_index)),
                    doc_id=doc_id,
                    speaker_label=speaker_label,
                    start_ts=current_ts,
                    text=joined,
                )
            )
            seg_index += 1
        buffer.clear()

    for line in lines:
        stripped = line.strip()
        if _VTT_TS_RE.search(stripped):
            flush()
            start = stripped.split("-->")[0].strip()
            current_ts = _ts_to_seconds(start.replace(",", "."))
            continue
        if _SRT_INDEX_RE.match(stripped) or not stripped:
            continue
        if _ATTENDEE_HEADER_RE.match(stripped):
            continue
        buffer.append(stripped)
    flush()
    return segments, attendees


def parse_transcript_file(path: Path) -> Document:
    text = path.read_text(encoding="utf-8", errors="replace")
    doc_id = stable_id("tx", path.name)

    if text.lstrip().upper().startswith("WEBVTT") or _VTT_TS_RE.search(text):
        segments, attendees = _parse_vtt_or_srt(text, doc_id)
    else:
        segments, attendees = _parse_plaintext(text, doc_id)

    date_match = _FILENAME_DATE_RE.search(path.stem)
    if date_match:
        sent_at = date_match.group(1) + "T00:00:00"
    else:
        sent_at = datetime.fromtimestamp(path.stat().st_mtime, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")

    title = collapse_whitespace(path.stem.replace("_", " ").replace("-", " "))

    return Document(
        doc_id=doc_id,
        source_type="transcript",
        thread_id=doc_id,  # each transcript is its own "thread"
        subject=title,
        sent_at=sent_at,
        raw_path=str(path),
        meeting_title=title,
        attendees=attendees,
        segments=segments,
    )


def parse_transcripts() -> list[Document]:
    docs = []
    if not paths.RAW_TRANSCRIPTS_DIR.exists():
        return docs
    for path in sorted(paths.RAW_TRANSCRIPTS_DIR.glob("*")):
        if path.is_file() and path.suffix.lower() in (".txt", ".vtt", ".srt"):
            docs.append(parse_transcript_file(path))
    print(f"Parsed {len(docs)} transcripts.")
    return docs
