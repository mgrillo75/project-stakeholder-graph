# Project Stakeholder Graph

Implements Phase 1 and most of Phase 2 of `fable-implementation-plan.md`: a batch
pipeline that reads emails and meeting transcripts and produces, per project, a
graph of every person and organization involved, their roles, and how they
relate to each other and to the project.

## Setup

```bash
pip install -r requirements.txt
```

Put your Anthropic API key in `.env` as `ANTHROPIC_API_KEY=...` (already present).
Install [Graphviz](https://graphviz.org/download/) and put `dot` on your PATH if
you want rendered `.svg` files — the pipeline works without it, it just skips
the SVG step and falls back to Mermaid + the HTML table.

## Seed configs

- `config/projects.yaml` — hand-curated project names/codes/aliases, empty by
  default. You don't have to fill this in first: the `extract` stage now
  **discovers projects itself**. Whenever a thread doesn't match a known
  project, the LLM either names a real project it found (`NEW: <name>`, e.g.
  from a subject line, project code, or a clearly-named initiative in a
  transcript) or says `NONE` if the text genuinely doesn't state one — it's
  instructed never to invent a name from nothing. Every `NEW:` candidate is
  written to `config/projects.discovered.yaml` (auto-generated, merged into
  the seed list on every future load) and that document is immediately
  confirmed against it — no manual YAML authoring required. A thread that
  states no project name at all still lands in `__unassigned__`, surfaced in
  `build/review.csv`, since there's nothing to discover. Use
  `config/projects.yaml` for renames/merges/codes you want to fix permanently
  — a hand-curated entry there always takes precedence over a discovered one.
- `config/aliases.yaml` — override file for organizations/people/projects.
  Already seeds Solaris (`solaris-energy.com`, `is_internal: true`).
- `config/roles.yaml`, `config/domains_blocklist.yaml`, `config/nicknames.yaml`
  — vocabularies and lookup tables; sensible defaults are shipped.

## Getting source data in

**Emails:** run the Outlook puller on a machine with Outlook installed and the
target profile open (adapted from `source-data/read-email-test-solaris.py`):

```bash
python -m stakeholder_graph.sources.outlook_source --folder Inbox --since 2025-01-01
```

This only reads the mailbox and writes JSON to `raw/emails/` — it never sends
anything anywhere. Re-run any time; it skips files it already wrote.

**Transcripts:** drop `.txt` (plain speaker/timestamp export), `.vtt`, or `.srt`
files into `raw/transcripts/`.

## Running the pipeline

```bash
python -m stakeholder_graph.cli run          # parse -> extract -> resolve -> build -> render
```

Or stage by stage (each is independently re-runnable):

```bash
python -m stakeholder_graph.cli parse
python -m stakeholder_graph.cli extract   # calls the Anthropic API — costs money, add --no-llm to skip
python -m stakeholder_graph.cli resolve   # deterministic, re-run after editing config/aliases.yaml
python -m stakeholder_graph.cli build
python -m stakeholder_graph.cli render [--show-people] [--top-n N]
```

Output lands in `build/`: `graph.json`, one `.dot`/`.svg`/`.mmd`/`.html` per
project, `index.html`, and `review.csv` (candidate new projects, possible
duplicate orgs/projects, unresolved bare-name mentions, people with no
resolvable organization, and role conflicts — curate `config/aliases.yaml` and
`config/projects.yaml` from these, then re-run `resolve` + `build` + `render`,
no LLM cost).

## Architecture

Matches plan §3.1: `raw/` → `normalized/documents.jsonl` → `extracted/assertions.jsonl`
→ `graph.db` (SQLite) → `build/graph.json` → rendered output. `documents.jsonl`
and `assertions.jsonl` are the only files extraction ever writes to; everything
from `resolve` onward is fully derived and gets rebuilt from scratch every run.

## Known simplifications versus the full plan

- No dedicated signature-block parser (plan §2.2). Titles and legal company
  names stated in a signature are still usually picked up because the LLM
  extraction pass sees the whole message body, just without the extra
  precision a dedicated regex/LLM signature pass would add.
- Organization acronym matching (plan §2.4 step 4) is a plain initials match;
  it doesn't additionally require both forms to appear in the same project's
  corpus.
- `review.csv` is export-only. The plan's Phase 2 round-trip (edit a `decision`
  column, import it back into `aliases.yaml`) isn't automated — curate
  `config/aliases.yaml` / `config/projects.yaml` by hand from the CSV.
- Phase 3 (Cytoscape.js interactive view, cross-project org map, derived
  `CORRESPONDS_WITH` edges) and Phase 4 (incremental ingest, scheduled refresh,
  new-stakeholder digest) are not built.
