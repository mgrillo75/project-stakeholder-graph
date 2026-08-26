"""Thin wrapper around the Anthropic API for the LLM extraction pass (plan §2.3).

Uses `output_config.format` (structured JSON outputs) rather than a forced
tool call — the current Anthropic API's recommended way to constrain a
response to an exact JSON schema. No sampling-temperature knob is exposed by
this API generation; determinism instead comes from the schema constraint
itself plus a low reasoning effort.
"""

from __future__ import annotations

import json
import os

from dotenv import load_dotenv

load_dotenv()

DEFAULT_MODEL = os.environ.get("STAKEHOLDER_GRAPH_LLM_MODEL", "claude-haiku-4-5")

_client = None


def get_client():
    global _client
    if _client is None:
        import anthropic

        _client = anthropic.Anthropic()
    return _client


def call_structured(system: str, user: str, schema: dict, tool_name: str, model: str | None = None) -> dict:
    """Returns a dict matching `schema`, enforced via output_config.format
    (structured JSON outputs). `tool_name` is only used in error messages."""
    client = get_client()
    response = client.messages.create(
        model=model or DEFAULT_MODEL,
        max_tokens=4096,
        system=system,
        messages=[{"role": "user", "content": user}],
        output_config={"format": {"type": "json_schema", "schema": schema}},
    )
    text = next((b.text for b in response.content if b.type == "text"), None)
    if text is None:
        raise RuntimeError(f"Model did not return a text block for {tool_name}.")
    return json.loads(text)
