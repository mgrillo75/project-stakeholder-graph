--- plan ---

# Project Stakeholder Graph — Implementation Plan

**Scope:** A standalone tool that reads only emails and meeting transcripts, and produces, per project, a simple but descriptive graph of every party involved (people and organizations), their roles, and how they relate to each other and to the project.

**Explicitly out of scope:** document ingestion of any other type, revision/conflict logic, confidence frameworks, vector retrieval, agents, chat UI. This is a batch pipeline + a rendered picture.

**Primary success criterion (Phase 1):** For any project you name, the system can show you the project's canonical name, its aliases, and the list of people and organizations associated with it — rendered as a readable graph — with better recall than you could reconstruct manually in an hour.

---



## 1. Entity and Relationship Model



### 1.1 Design principles

1. **Roles are project-scoped, not intrinsic.** "Integrator" is not a property of Acme Controls; it is a property of the (Acme Controls, Project Odessa) pair. The same company can be a client on one project and a subcontractor on another. This must be modeled as an edge attribute, never as a node attribute.
2. **Every edge carries evidence.** Each relationship points back to at least one source message/transcript segment and a verbatim quote or header field. No evidence, no edge.
3. **Unknown is a first-class value.** A person attached to a project with `role = unknown` is useful output — it shows you a gap. Do not silently drop things you can't classify.
4. **Identity anchors beat text.** Email addresses are near-perfect identity keys; domains are near-perfect organization keys. Lean on them hard, and use text/LLM extraction only for what headers cannot give you (roles, org-to-org relationships, transcript-only people).



### 1.2 Node types


| Node             | Key fields                                                                                                                       |
| ---------------- | -------------------------------------------------------------------------------------------------------------------------------- |
| **Project**      | `project_id`, `canonical_name`, `aliases[]`, `codes[]` (e.g. `SOL-1042`), `site/location?`, `status?`, `first_seen`, `last_seen` |
| **Organization** | `org_id`, `canonical_name`, `aliases[]`, `domains[]`, `is_internal` (Solaris = true), `notes`                                    |
| **Person**       | `person_id`, `canonical_name`, `aliases[]`, `emails[]`, `title?`, `primary_org_id?`, `first_seen`, `last_seen`                   |


That's it — three node types. Resist adding Site, Equipment, Vendor-as-separate-type, etc. Sites can be a project attribute for now; equipment is out of scope.

### 1.3 Edge types


| Edge                                    | From → To                   | Attributes                                                                                |
| --------------------------------------- | --------------------------- | ----------------------------------------------------------------------------------------- |
| `MEMBER_OF`                             | Person → Organization       | `since?`, `until?`, `title?`, `source` (domain-derived / signature / stated)              |
| `PARTY_TO`                              | Organization → Project      | `role` (see vocabulary), `evidence_count`, `first_seen`, `last_seen`                      |
| `INVOLVED_IN`                           | Person → Project            | `function` (see vocabulary), `message_count`, `meeting_count`, `first_seen`, `last_seen`  |
| `CONTRACTED_BY`                         | Organization → Organization | `project_id` (scoped), `nature` (`prime_contract`, `subcontract`, `supply`, `consulting`) |
| `REPORTS_TO` *(optional, Phase 3)*      | Person → Person             | `project_id?`                                                                             |
| `CORRESPONDS_WITH` *(derived, Phase 3)* | Person ↔ Person             | `project_id`, `weight` = co-occurrence count on threads/meetings                          |


`CONTRACTED_BY` is the edge that answers "how do they relate to *each other*" rather than only to the project. It is what turns a star diagram into a descriptive one (e.g. Solaris → subcontracted by → Acme Controls → contracted by → Permian Energy (client) → operating on behalf of → Midland Power (end user)).

### 1.4 Role vocabulary (Organization → Project)

Fixed, small, and configurable in one YAML file. Regional usage of "principal" varies, so define it explicitly in config:

```yaml
org_roles:
  client:                 # direct contracting counterparty that pays us
  end_user:               # long-term owner/operator of the asset
  principal:              # ultimate contracting authority / project owner above the client
  prime_contractor:       # EPC / main contractor
  integrator:             # SCADA / controls systems integrator
  subcontractor:          # works under another party on this project
  oem_vendor:             # equipment supplier
  consultant:             # engineer of record, owner's engineer, specialist consultant
  commissioning:          # commissioning contractor
  operations:             # O&M party
  internal:               # Solaris
  unknown:
```



### 1.5 Function vocabulary (Person → Project)

```yaml
person_functions:
  project_manager, lead_engineer, controls_engineer, electrical_engineer,
  commissioning_lead, site_contact, procurement, executive_sponsor,
  participant, unknown
```

`participant` is the default for anyone who appears on project correspondence without an identifiable function. Do not over-engineer this list.

### 1.6 Provenance record (attached to every edge)

```json
{
  "source_id": "msg_2026-03-14T09:12_a91f",
  "source_type": "email | transcript",
  "quote": "Acme will be handling the SCADA integration under our contract with Permian.",
  "extractor": "header_rule:from_field | llm:v1 | manual",
  "extracted_at": "2026-03-20T11:04:00Z"
}
```

---



## 2. Extraction from Emails and Transcripts

Use a **two-track extractor**: deterministic rules for everything headers and structure can give you (high precision, zero cost, no hallucination), and an LLM pass for everything else (recall on roles and relationships). Rules always win over LLM output on conflict.

### 2.1 Source acquisition and preprocessing

**Emails**

- Input formats: `.mbox`, `.eml`, `.pst`/`.msg` (Outlook export), or Microsoft Graph API pull if IT permits. Start with a manual export of your relevant mail folders — do not build live sync in Phase 1.
- Parse with Python `email` / `mailbox` stdlib; `extract_msg` for `.msg`.
- **Strip quoted reply chains** using `talon` or `email-reply-parser` so a 12-reply thread doesn't count the same statement 12 times. Keep the stripped quote block separately — it's useful for recovering participants who were on early messages but dropped off later.
- **Reconstruct threads** via `Message-ID` / `In-Reply-To` / `References`, with a fallback of normalized-subject + participant-set clustering for broken headers.
- Drop obvious noise before extraction: automated notifications, newsletters, calendar accept/decline bodies, out-of-office replies. A simple sender/subject blocklist plus a "body < 40 chars after quote-stripping" rule removes most of it.

**Transcripts**

- Input: plain text or VTT/SRT from Teams/Zoom/Otter/Fireflies.
- Normalize into a segment list: `[{speaker_label, start_ts, text}]`.
- Capture the **meeting title and attendee list** if the export contains them — the attendee list is the single highest-value field in the whole transcript, since it is a clean participant roster. Teams and Zoom exports usually include it; if not, ask for the calendar invite `.ics` alongside the transcript.
- Chunk for the LLM at ~2,000–3,000 tokens with 200-token overlap, respecting speaker boundaries.



### 2.2 Track A — Deterministic signal mining (build this first)

**From email headers:**

- Every address in `From`/`To`/`Cc` → a Person mention with a hard identity key.
- Display name → Person alias (`"Sanchez, Michael"` → normalize to `Michael Sanchez`).
- Address domain → Organization, via a `domain → org` registry. Maintain a **free/consumer-domain blocklist** (`gmail`, `outlook`, `hotmail`, `yahoo`, `icloud`, `me.com`, `aol`, regional equivalents) — those addresses produce a Person with **no** org edge, flagged for review.
- `Date` → `first_seen` / `last_seen` on every edge touched.
- Message volume per (person, project) → `message_count`, used later for visual weighting.

**From signature blocks:**

- Take the last ~15 lines of the quote-stripped body. Apply regex for phone numbers, `www.`, and known org names; if hits ≥ 2, treat as a signature block and run a small LLM call (or a title-keyword regex) to pull `name / title / company`.
- Signatures are the best source of **job titles** and of the **legal company name** behind a domain (`@acmectrl.com` → "Acme Controls Systems, LLC").

**From transcripts:**

- Speaker labels → Person mentions. If labels are real names, resolve directly; if they are `Speaker 1`, use the local-coref step in 2.3.
- Meeting attendee list → `INVOLVED_IN` edges for every attendee on the meeting's project, function `participant`, before any LLM runs.

**Project assignment (the critical, urgent piece):**

Run a cascade, first match wins, applied at **thread level** then propagated to all messages in the thread:

1. **Seed list match.** Ask the user up front for a list of active project names, codes, and known aliases (`projects.yaml`). This takes 20 minutes to write and gives you 80% of Phase 1's value immediately. Match on subject line and body with normalized, case-insensitive, whitespace-tolerant comparison.
2. **Project code regex.** Patterns like `SOL-\d{4}`, `[A-Z]{2,4}-\d{3,5}`, bracketed subject tags `[Odessa MG]`. Configurable per-org pattern list.
3. **Thread inheritance.** If any message in a thread matched, label the whole thread.
4. **LLM classification.** For unmatched threads, ask the model: "Which of these known projects does this thread concern? Answer with a project name from the list, `NEW: <name>` if it clearly concerns a project not listed, or `NONE`." Constraining to a known list dramatically reduces invented project names.
5. `__unassigned__`**.** Everything else goes to a bucket that is surfaced in a review queue and can be bulk-labeled.

New candidate project names (from step 4) go to the review queue, never straight into the graph, until confirmed once.

### 2.3 Track B — LLM structured extraction

One call per email (post-strip) or per transcript chunk, temperature 0, **strict JSON schema output** (function calling / JSON mode), with the following contract:

```json
{
  "project_mentions": [
    {"name_as_written": "Odessa Microgrid", "quote": "...", "confidence": "explicit|implied"}
  ],
  "organization_mentions": [
    {"name_as_written": "Acme Controls", "quote": "..."}
  ],
  "person_mentions": [
    {"name_as_written": "Mike Sanchez",
     "email_if_stated": null,
     "org_as_written": "Acme Controls",
     "title_as_written": "SCADA Lead",
     "quote": "..."}
  ],
  "role_assertions": [
    {"org_as_written": "Acme Controls",
     "project_as_written": "Odessa Microgrid",
     "role": "integrator",
     "quote": "Acme is the SCADA integrator on Odessa."}
  ],
  "org_relationship_assertions": [
    {"from_org": "Solaris", "to_org": "Acme Controls",
     "relation": "subcontracted_by", "project_as_written": "Odessa Microgrid",
     "quote": "Solaris is working under Acme's contract."}
  ],
  "person_function_assertions": [
    {"person_as_written": "Dana Whitfield", "project_as_written": "Odessa Microgrid",
     "function": "project_manager", "quote": "Dana is running the project for Permian."}
  ]
}
```

**Anti-hallucination rules, enforced in code, not in the prompt:**

- Every assertion must include a `quote`. Post-validate that the quote string actually appears (normalized) in the source text. Drop the assertion if it doesn't. This one check removes most fabrication without needing a confidence-scoring subsystem.
- `role`, `relation`, and `function` must be members of the fixed vocabulary; anything else is coerced to `unknown` and logged.
- The prompt supplies the current known project list, org list, and role definitions as context, and instructs: *"Extract only what is stated or clearly implied by this text. Do not infer roles from your general knowledge of these companies."*

**Local coreference (within a single document, before global resolution):**
Resolve `"Mike"`, `"he"`, `"the Acme guy"`, `Speaker 2` to the document's own mention set first. For transcripts, seed this with the attendee roster and any self-introductions ("Hi, this is Dana from Permian"). Only after local resolution do mentions get sent to global entity resolution. This prevents a bare "Mike" in one email from being matched against the global registry with no context.

### 2.4 Entity resolution (the ambiguity playbook)

Resolution runs as a **separate, deterministic, re-runnable stage** after extraction. It must never require re-invoking the LLM.

**Organizations**

1. Domain match → exact org. (Strongest signal; a `domain → org_id` table is your ground truth.)
2. Normalize name: lowercase, strip punctuation, strip legal suffixes (`inc, llc, l.l.c., ltd, limited, corp, co, gmbh, pty, pte, bv, sa, srl`), collapse whitespace, expand `&`→`and`.
3. Exact match on normalized name → merge.
4. Acronym expansion: `ACS` matches `Acme Controls Systems` if the initials of the token sequence match and both appear in the same project's corpus.
5. Fuzzy match (`rapidfuzz` token_set_ratio): ≥ 92 → auto-merge; 80–92 → **candidate duplicate in review queue**; < 80 → separate entities.

**People**

1. Email address match → exact person. Multiple addresses merge into one person when they share a normalized display name, or when a signature block links them.
2. Normalized name: strip titles (`Mr., Dr., PE, P.Eng`), handle `Last, First` inversion, strip diacritics, handle hyphenated and multi-word surnames.
3. **Nickname dictionary** (`mike↔michael`, `bob↔robert`, `dave↔david`, `liz↔elizabeth`, `sue↔susan`, ~200 entries; ship a standard list). Nickname equivalence + same surname + same org → merge.
4. **First-name-only mentions** (very common in transcripts): resolve *only within the project scope*. If exactly one known participant on that project has that first name (or a nickname equivalent) → link. If zero or ≥ 2 candidates → leave as an unresolved mention and queue it. **Never resolve a bare first name across projects.**
5. Same name, different org, no shared project → keep separate; queue as a possible duplicate only if their projects overlap.

**Projects**

1. Match against seed aliases and codes (exact, normalized).
2. Fuzzy ≥ 90 on normalized name → propose alias attachment to existing project (review queue).
3. Otherwise → candidate new project, review queue.
4. Sites and phases: treat `"Odessa Phase 2"` as an **alias of** `Odessa Microgrid` with a `phase` attribute rather than a separate project, unless the user says otherwise. Configurable per project.

**The escape hatch that makes this work:** a human-editable `aliases.yaml` (or three DB tables) that **always overrides** algorithmic resolution:

```yaml
organizations:
  - canonical: "Acme Controls Systems"
    domains: ["acmectrl.com", "acme-controls.com"]
    aliases: ["Acme", "Acme Controls", "ACS", "Acme Ctrl"]
people:
  - canonical: "Michael Sanchez"
    emails: ["msanchez@acmectrl.com", "mike.sanchez@acmectrl.com"]
    aliases: ["Mike Sanchez", "Mike S", "M. Sanchez", "Sanchez, Michael"]
    org: "Acme Controls Systems"
projects:
  - canonical: "Odessa Microgrid"
    codes: ["SOL-1042"]
    aliases: ["Odessa MG", "Odessa Phase 2", "Permian Odessa"]
merge_overrides:
  never_merge: [["John Smith @ Permian", "John Smith @ Baker"]]
```

Expect to spend 30–60 minutes curating this file after the first run. That curation is the single highest-ROI activity in the whole project, and it's why resolution must be re-runnable without re-extraction.

### 2.5 Role determination

For each (org, project) pair, collect all `role_assertions` plus rule-based hints:

- The org whose domain appears in `From` on the earliest contract/kickoff-ish threads is a client candidate.
- Language cues: "our client", "the owner", "on behalf of", "under our contract with", "your subcontractor", "PO from", "the end user will operate".
- Solaris's own domain → `internal`, always.

Then take the **plurality of supporting evidence** (simple count of distinct source documents per role value), store the winner as `role`, and keep runner-ups in `alternate_roles[]`. If the top two are within one evidence item of each other, set `role = unknown` and push to the review queue. This is intentionally a vote count, not a probabilistic score.       

---



## 3. Intermediate Data Structures and Storage



### 3.1 Pipeline stages and artifacts

```
raw/                        source .eml / .mbox / .vtt / .txt (read-only, never modified)
  ↓ parse
normalized/documents.jsonl  one record per email or per transcript (+ segments)
  ↓ extract (rules + LLM)
extracted/assertions.jsonl  append-only ledger of raw, unresolved assertions
  ↓ resolve (deterministic, idempotent, re-runnable)
graph.db (SQLite)           canonical entities + edges + evidence
  ↓ build
build/graph.json            renderer-agnostic node/edge export
build/*.dot, *.svg, *.html  rendered output
```

**The key architectural decision:** `assertions.jsonl` is append-only and immutable. Entities and edges in `graph.db` are *derived*. When you improve `aliases.yaml`, you re-run `resolve` and `build` in seconds — no LLM cost, no re-parsing. Extraction is expensive and slow; resolution is cheap and iterated constantly.

### 3.2 Storage recommendation: SQLite

One file, zero infrastructure, transactional, queryable with SQL, trivially versioned and backed up. Not Neo4j. The graph is a few hundred nodes at most; a graph database buys you nothing here and costs you an operations burden. If this later merges into the broader Solaris knowledge system's graph layer, exporting from these tables is a simple job.

### 3.3 Schema sketch

```sql
-- Sources
CREATE TABLE documents (
  doc_id TEXT PRIMARY KEY, source_type TEXT,          -- email | transcript
  thread_id TEXT, subject TEXT, sent_at TEXT,
  raw_path TEXT, body_stripped TEXT, project_id TEXT, -- nullable
  project_assign_method TEXT                          -- seed|code|thread|llm|manual|unassigned
);
CREATE TABLE transcript_segments (
  seg_id TEXT PRIMARY KEY, doc_id TEXT, speaker_label TEXT,
  person_id TEXT, start_ts REAL, text TEXT
);

-- Canonical entities
CREATE TABLE projects       (project_id TEXT PRIMARY KEY, canonical_name TEXT,
                             status TEXT, site TEXT, first_seen TEXT, last_seen TEXT);
CREATE TABLE organizations  (org_id TEXT PRIMARY KEY, canonical_name TEXT,
                             is_internal INTEGER DEFAULT 0);
CREATE TABLE persons        (person_id TEXT PRIMARY KEY, canonical_name TEXT,
                             title TEXT, primary_org_id TEXT);

CREATE TABLE project_aliases (project_id TEXT, alias TEXT, kind TEXT);  -- name|code
CREATE TABLE org_aliases     (org_id TEXT, alias TEXT);
CREATE TABLE org_domains     (org_id TEXT, domain TEXT UNIQUE);
CREATE TABLE person_aliases  (person_id TEXT, alias TEXT);
CREATE TABLE person_emails   (person_id TEXT, email TEXT UNIQUE);

-- Edges
CREATE TABLE membership (
  person_id TEXT, org_id TEXT, title TEXT, source TEXT,
  first_seen TEXT, last_seen TEXT, PRIMARY KEY (person_id, org_id));

CREATE TABLE party_to (          -- Organization -> Project
  org_id TEXT, project_id TEXT, role TEXT, alternate_roles TEXT,
  evidence_count INTEGER, first_seen TEXT, last_seen TEXT,
  PRIMARY KEY (org_id, project_id));

CREATE TABLE involved_in (       -- Person -> Project
  person_id TEXT, project_id TEXT, function TEXT,
  message_count INTEGER, meeting_count INTEGER,
  first_seen TEXT, last_seen TEXT, PRIMARY KEY (person_id, project_id));

CREATE TABLE org_relationship (  -- Organization -> Organization, project-scoped
  from_org_id TEXT, to_org_id TEXT, project_id TEXT, nature TEXT,
  evidence_count INTEGER, PRIMARY KEY (from_org_id, to_org_id, project_id));

-- Provenance + operations
CREATE TABLE edge_evidence (
  edge_type TEXT, edge_key TEXT, doc_id TEXT, quote TEXT, extractor TEXT);
CREATE TABLE review_queue (
  item_id TEXT PRIMARY KEY, kind TEXT,   -- new_project|dup_candidate|unresolved_person|
                                          -- role_conflict|unassigned_thread|no_org_person
  payload_json TEXT, status TEXT, resolved_at TEXT);
CREATE TABLE merge_log (
  merged_from TEXT, merged_into TEXT, entity_type TEXT, decided_by TEXT, decided_at TEXT);
```



### 3.4 The render-ready export

`build/graph.json` — a single renderer-agnostic file so you can swap visualization tools without touching the pipeline:

```json
{
  "projects": [{
    "id": "proj_odessa", "name": "Odessa Microgrid", "aliases": ["Odessa MG", "SOL-1042"],
    "nodes": [
      {"id": "org_permian", "type": "org", "label": "Permian Energy",
       "role": "client", "evidence_count": 14},
      {"id": "per_dwhitfield", "type": "person", "label": "Dana Whitfield",
       "org": "org_permian", "function": "project_manager", "message_count": 62}
    ],
    "edges": [
      {"from": "org_permian", "to": "proj_odessa", "type": "party_to",
       "label": "client", "weight": 14},
      {"from": "org_solaris", "to": "org_acme", "type": "contracted_by",
       "label": "subcontracted by", "weight": 3}
    ]
  }]
}
```

---



## 4. Visualization Approach



### 4.1 Recommendation

**Phase 1–2: Graphviz (DOT → SVG), one static file per project, plus an HTML index page.**

Why: deterministic layout, excellent automatic edge routing, native support for subgraph clusters (perfect for grouping people under their organization), no server, no JS build, no runtime dependencies, renders to SVG that you can paste into a document or email. `graphviz` Python bindings or just write DOT text and shell out to `dot`.

**Phase 3: add an interactive single-page HTML view using Cytoscape.js** reading `graph.json` directly. Still no backend — just `index.html` + `graph.json` opened from disk or served by `python -m http.server`. Cytoscape.js over vis.js/pyvis because it has better layout algorithms (`fcose`, `dagre`), proper compound/parent nodes for org grouping, and a clean filtering API.

**Explicitly not recommended:** Neo4j + Bloom, Linkurious, Gephi, or any dedicated graph-database UI. Overhead vastly exceeds the value for a few hundred nodes, and they pull you toward maintaining a second database.

**Also worth generating for free:** a **Mermaid** `.mmd` per project. Mermaid renders inline in GitHub, Notion, Obsidian, and most markdown tools, which means the stakeholder map can live inside your existing project notes with zero extra tooling. It's ~40 lines of code to emit alongside the DOT.

### 4.2 Visual grammar (this is what makes it "descriptive" rather than a hairball)


| Element                      | Encoding                                                                                                                                                                                                                                                                                               |
| ---------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| Project                      | Large rounded box, center, bold; label includes canonical name + code                                                                                                                                                                                                                                  |
| Organization                 | Ellipse, filled by role color                                                                                                                                                                                                                                                                          |
| Person                       | Small circle/plaintext node inside its org's cluster                                                                                                                                                                                                                                                   |
| Role color                   | client = blue, end_user = teal, principal = navy, prime_contractor = purple, integrator = orange, subcontractor = amber, oem_vendor = green, consultant = grey-blue, commissioning = pink, operations = brown, **internal (Solaris) = dark outline/bold**, **unknown = light grey with dashed border** |
| `PARTY_TO` edge              | Solid, labeled with the role, thickness ∝ log(evidence_count)                                                                                                                                                                                                                                          |
| `CONTRACTED_BY` edge         | Solid arrow between orgs, labeled "subcontracted by" / "supplies" — draw these *between* org nodes so contractual chains read visually                                                                                                                                                                 |
| `INVOLVED_IN`                | Implicit (person sits in an org cluster attached to the project); drawn explicitly only for people with no known org                                                                                                                                                                                   |
| `CORRESPONDS_WITH`           | Dashed, thin, only in the interactive view with a toggle                                                                                                                                                                                                                                               |
| Unknown role / no-org person | Grey dashed — makes gaps visible on purpose                                                                                                                                                                                                                                                            |


**Layout:** project at center; organizations arranged in **role bands** using Graphviz `rank` constraints — owner-side parties (principal / end_user / client) above the project, delivery-side parties (prime, integrator, subcontractors, OEMs) below. This produces a contractual-hierarchy read rather than a random radial blob.

**Density control (essential):**

- Collapse people by default; show org nodes with a count badge (`Acme Controls (6 people)`).
- `--show-people` flag, or show only the top *N* people per org by `message_count`, or only people with a non-`participant` function.
- Emit a **per-project companion table** (HTML/markdown) listing every person, org, role, title, message count, and first/last-seen date. The graph is for shape; the table is for completeness. Together they're far more useful than either alone.

**Views to generate:**

1. **Per-project stakeholder graph** (the main deliverable).
2. **Index page** — list of all projects with aliases, party count, person count, date range, and a thumbnail link.
3. **Cross-project organization map** (Phase 3) — orgs and projects as nodes, showing which partners recur across projects. This is where the recurring-relationship insight lives.

---



## 5. Rollout



### Phase 0 — Setup

- Confirm the policy/privacy position on exporting mail and transcripts; agree what's in scope (project folders only, no HR/personal), where data lives (local disk, encrypted), and whether an external LLM API is permitted or an on-prem/approved model is required. Settle this before writing code.
- Export a pilot corpus: 2–3 projects, ~500–2,000 emails, 5–15 transcripts.
- Hand-write `projects.yaml` (project names, codes, known aliases) and the initial `domain → org` map from your address book.  
- Repo skeleton: `parse / extract / resolve / build / render` as five independently runnable CLI commands.

**Exit criterion:** corpus in `raw/`, seed configs written, legal/IT green light.

---



### Phase 1 — MVP: project names + associated people and organizations

Deliver the urgent goal and nothing else.

**Build:**

- Email parsing, quote stripping, thread reconstruction.
- Transcript parsing into speaker segments; attendee-roster ingestion.
- Deterministic extraction only from headers/domains/signatures/attendee lists.
- Project assignment cascade steps 1–3 (seed list, code regex, thread inheritance) + an `__unassigned__` bucket.
- LLM pass limited to: `project_mentions`, `organization_mentions`, `person_mentions` (**no roles yet**) and project classification for unmatched threads.
- Entity resolution with `aliases.yaml` override, exact + normalized + domain matching, nickname dictionary.
- SQLite persistence; `graph.json` export.
- Graphviz renderer: project at center, orgs around it, people collapsed by default, **all** `PARTY_TO` **edges unlabeled/grey (role unknown)**, plus the per-project stakeholder table.

**Deliberately deferred:** roles, org-to-org edges, interactivity, correspondence edges, review UI (use a CSV export + hand-edited YAML instead).

**Acceptance test:** pick two projects you know well. For each, list from memory every org and person involved. The tool must find ≥ 90% of the orgs and ≥ 80% of the people, with < 10% false-positive orgs after one curation pass on `aliases.yaml`.

---



### Phase 2 — Roles and inter-party relationships

**Build:**

- Full LLM assertion schema: `role_assertions`, `org_relationship_assertions`, `person_function_assertions`, with quote-verification enforcement.
- Role vote/plurality resolution with `alternate_roles` and conflict flagging.
- `CONTRACTED_BY` edges rendered between org nodes.
- Role-colored, role-labeled rendering with owner-side / delivery-side rank bands.
- `review_queue` table + a `review.csv` round-trip: export pending items → you edit a `decision` column → import writes back to `aliases.yaml` and re-runs `resolve`+`build`. No web UI yet; a spreadsheet loop is faster to build and faster to use.
- Fuzzy matching (`rapidfuzz`) with auto-merge / review-band thresholds; `merge_log` for idempotent re-runs.

**Acceptance test:** for two known projects, ≥ 85% of org roles are correct, and the client → prime → integrator → subcontractor chain is drawn correctly where one exists.

---



### Phase 3 — Interactive exploration and cross-project view

**Build:**

- Cytoscape.js single-page app over `graph.json`: filter by role, toggle people on/off, toggle `CORRESPONDS_WITH`, search by name, click a node or edge to see the supporting evidence quotes and source document IDs in a side panel.
- Cross-project organization map.
- Derived `CORRESPONDS_WITH` edges from thread/meeting co-occurrence.
- Time attributes surfaced: first/last contact per party; optional date-range slider to see who was involved during a given phase.
- Transcript speaker-label resolution improvements (self-introduction mining, project-scoped first-name matching).

---



### Phase 4 — Operationalization (ongoing)

- Incremental ingest: process only new messages since last run (watermark on `sent_at` / `Message-ID` set); assertions append, resolution re-runs in full.
- Scheduled weekly refresh writing to a shared folder or static internal page.
- A "new stakeholder detected" digest — when a previously unseen person or org appears on a project, list them for confirmation. This is where the tool starts telling you things instead of just showing you things.
- Clean export contract (`graph.json` + SQLite) so the broader Solaris knowledge agent's graph layer and its people/responsibility context can consume these entities rather than re-deriving them. Keep `project_id`, `org_id`, and `person_id` stable and namespaced from day one so that merge is painless.

---



## 6. Stack, and Risks

**Stack:** Python 3.11+ · `email`/`mailbox`/`extract_msg` · `talon` or `email-reply-parser` · `pydantic` (schema validation) · `rapidfuzz` (fuzzy matching) · SQLite · an LLM API with JSON-schema output (or an approved local model) · `graphviz` · `jinja2` (index/tables) · Cytoscape.js (Phase 3).

**Risks and mitigations:**


| Risk                                                         | Mitigation                                                                                                                                      |
| ------------------------------------------------------------ | ----------------------------------------------------------------------------------------------------------------------------------------------- |
| Mail export blocked by policy                                | Settle in Phase 0; fall back to a manually exported subset of project folders                                                                   |
| Sending internal mail to an external LLM                     | Use an approved/enterprise endpoint or a local model; Phase 1's deterministic track works with *no* LLM at all if necessary                     |
| Project names ambiguous or unstated in most threads          | Seed list + thread inheritance carries most of it; `__unassigned__` bucket + bulk labeling handles the rest — never guess silently              |
| Transcript speakers unlabeled                                | Require attendee lists / calendar invites alongside transcripts; project-scoped first-name matching; leave unresolved rather than mis-attribute |
| LLM invents roles from world knowledge about known companies | Quote-verification gate + explicit prompt prohibition + vocabulary coercion                                                                     |
| Graph becomes an unreadable hairball                         | People collapsed by default, top-N filtering, role rank bands, companion table for completeness                                                 |
| Personal-domain contacts produce orphan people               | Flagged to review queue with `no_org_person`; resolve via `aliases.yaml`                                                                        |


