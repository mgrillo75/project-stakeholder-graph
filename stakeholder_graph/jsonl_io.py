"""Tiny helpers for reading/writing .jsonl ledgers."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Iterable, Iterator

from pydantic import BaseModel


def read_jsonl(path: Path) -> Iterator[dict]:
    if not path.exists():
        return
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                yield json.loads(line)


def write_jsonl(path: Path, records: Iterable[BaseModel | dict]) -> int:
    """Overwrite path with records. Returns the count written."""
    path.parent.mkdir(parents=True, exist_ok=True)
    count = 0
    with open(path, "w", encoding="utf-8") as f:
        for r in records:
            data = r.model_dump() if isinstance(r, BaseModel) else r
            f.write(json.dumps(data, ensure_ascii=False) + "\n")
            count += 1
    return count


def append_jsonl(path: Path, records: Iterable[BaseModel | dict]) -> int:
    path.parent.mkdir(parents=True, exist_ok=True)
    count = 0
    with open(path, "a", encoding="utf-8") as f:
        for r in records:
            data = r.model_dump() if isinstance(r, BaseModel) else r
            f.write(json.dumps(data, ensure_ascii=False) + "\n")
            count += 1
    return count
