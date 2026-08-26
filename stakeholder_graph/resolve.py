"""Entity resolution (plan §2.4-2.5): a deterministic, re-runnable stage that
turns documents.jsonl + assertions.jsonl into the canonical entities/edges in
graph.db. Never calls an LLM. Safe to re-run any number of times after editing
config/aliases.yaml — it always rebuilds graph.db from scratch.

Known, deliberate simplifications versus the full plan (documented rather than
silently done):
  - No dedicated signature-block parser; titles/orgs stated in a signature are
    still picked up because the LLM extraction pass sees the whole message body.
  - Organization acronym matching doesn't restrict itself to "both appear in
    the same project's corpus" — it's a plain initials match.
"""

from __future__ import annotations

import csv
import json
from collections import defaultdict

from rapidfuzz import fuzz

from . import db, paths
from .config import Config, load_config
from .jsonl_io import read_jsonl
from .models import Assertion, Document
from .textnorm import (
    acronym_of,
    domain_of_email,
    first_name_of,
    normalize_org_name,
    normalize_person_key,
    normalize_project_name,
    stable_id,
)

ORG_AUTO_MERGE_THRESHOLD = 92
ORG_REVIEW_THRESHOLD = 80
PROJECT_AUTO_ATTACH_THRESHOLD = 90


# ---------------------------------------------------------------------------
# Load
# ---------------------------------------------------------------------------

def load_documents() -> list[Document]:
    return [Document(**r) for r in read_jsonl(paths.DOCUMENTS_JSONL)]


def load_assertions() -> list[Assertion]:
    return [Assertion(**r) for r in read_jsonl(paths.ASSERTIONS_JSONL)]


# ---------------------------------------------------------------------------
# Review queue / merge log (accumulated across the whole run)
# ---------------------------------------------------------------------------

class Ledger:
    def __init__(self):
        self.review_items: list[dict] = []
        self.merges: list[dict] = []
        self.evidence: list[dict] = []

    def review(self, kind: str, payload: dict) -> None:
        self.review_items.append(
            {
                "item_id": stable_id("review", kind, json.dumps(payload, sort_keys=True)),
                "kind": kind,
                "payload_json": json.dumps(payload, ensure_ascii=False),
                "status": "pending",
                "resolved_at": None,
            }
        )

    def merge(self, merged_from: str, merged_into: str, entity_type: str, decided_by: str) -> None:
        self.merges.append(
            {
                "merged_from": merged_from,
                "merged_into": merged_into,
                "entity_type": entity_type,
                "decided_by": decided_by,
                "decided_at": None,
            }
        )

    def evidence_row(self, edge_type: str, edge_key: str, doc_id: str, quote: str | None, extractor: str) -> None:
        self.evidence.append(
            {"edge_type": edge_type, "edge_key": edge_key, "doc_id": doc_id, "quote": quote, "extractor": extractor}
        )


# ---------------------------------------------------------------------------
# Project resolution
# ---------------------------------------------------------------------------

class ProjectRegistry:
    def __init__(self, config: Config, ledger: Ledger):
        self.config = config
        self.ledger = ledger
        self.projects: dict[str, dict] = {}  # project_id -> {canonical, aliases:set, codes:set}
        self.by_norm_name: dict[str, str] = {}
        self.by_code: dict[str, str] = {}

        for seed in config.project_seeds:
            self._register(seed.canonical, seed.aliases, seed.codes)
        for override in config.project_alias_overrides:
            self._register(override.canonical, override.aliases, override.codes)

    def _register(self, canonical: str, aliases: list[str], codes: list[str]) -> str:
        norm = normalize_project_name(canonical)
        pid = self.by_norm_name.get(norm) or stable_id("proj", norm)
        entry = self.projects.setdefault(pid, {"canonical": canonical, "aliases": set(), "codes": set()})
        entry["aliases"].add(canonical)
        for a in aliases:
            entry["aliases"].add(a)
            self.by_norm_name[normalize_project_name(a)] = pid
        for c in codes:
            entry["codes"].add(c)
            self.by_code[c] = pid
        self.by_norm_name[norm] = pid
        return pid

    def resolve(self, raw_written: str | None) -> str | None:
        """Returns a project_id, or None if this is an unconfirmed candidate
        (NEW: ...) or doesn't resolve — those never enter the graph."""
        if not raw_written:
            return None
        if raw_written.startswith("NEW: "):
            candidate = raw_written[len("NEW: "):].strip()
            self.ledger.review("new_project", {"candidate_name": candidate})
            return None

        norm = normalize_project_name(raw_written)
        if norm in self.by_norm_name:
            return self.by_norm_name[norm]

        best_pid, best_score = None, 0
        for pid, entry in self.projects.items():
            score = max(fuzz.token_set_ratio(norm, normalize_project_name(a)) for a in entry["aliases"])
            if score > best_score:
                best_pid, best_score = pid, score

        if best_pid and best_score >= PROJECT_AUTO_ATTACH_THRESHOLD:
            self.projects[best_pid]["aliases"].add(raw_written)
            self.by_norm_name[norm] = best_pid
            self.ledger.review(
                "dup_candidate",
                {"entity_type": "project", "raw_name": raw_written, "matched": self.projects[best_pid]["canonical"], "score": best_score},
            )
            return best_pid

        self.ledger.review("new_project", {"candidate_name": raw_written})
        return None


# ---------------------------------------------------------------------------
# Organization resolution
# ---------------------------------------------------------------------------

class OrgRegistry:
    def __init__(self, config: Config, ledger: Ledger):
        self.config = config
        self.ledger = ledger
        self.orgs: dict[str, dict] = {}  # org_id -> {canonical, aliases:set, domains:set, is_internal}
        self.by_domain: dict[str, str] = {}
        self.by_norm_name: dict[str, str] = {}
        self.by_acronym: dict[str, str] = {}

        for oa in config.org_aliases:
            self._register(oa.canonical, oa.aliases, oa.domains, oa.is_internal)

    def _register(self, canonical: str, aliases: list[str], domains: list[str], is_internal: bool) -> str:
        norm = normalize_org_name(canonical)
        oid = self.by_norm_name.get(norm) or stable_id("org", norm)
        entry = self.orgs.setdefault(
            oid, {"canonical": canonical, "aliases": set(), "domains": set(), "is_internal": is_internal}
        )
        entry["is_internal"] = entry["is_internal"] or is_internal
        entry["aliases"].add(canonical)
        self.by_norm_name[norm] = oid
        self.by_acronym[acronym_of(norm)] = oid
        for a in aliases:
            entry["aliases"].add(a)
            self.by_norm_name[normalize_org_name(a)] = oid
        for d in domains:
            entry["domains"].add(d.lower())
            self.by_domain[d.lower()] = oid
        return oid

    def resolve_domain(self, domain: str) -> str:
        """Domain -> org, creating a placeholder org from the domain if unknown
        (plan step 1, strongest signal)."""
        if domain in self.by_domain:
            return self.by_domain[domain]
        display = domain.split(".")[0].replace("-", " ").title()
        return self._register(display, [], [domain], False)

    def resolve_mention(self, name_as_written: str) -> str:
        norm = normalize_org_name(name_as_written)
        if not norm:
            return self._register(name_as_written or "Unknown Org", [], [], False)
        if norm in self.by_norm_name:
            return self.by_norm_name[norm]

        # Acronym match (plan step 4): mention itself looks like initials.
        if name_as_written.isupper() and 2 <= len(name_as_written) <= 6:
            hit = self.by_acronym.get(name_as_written.lower())
            if hit:
                self.orgs[hit]["aliases"].add(name_as_written)
                self.by_norm_name[norm] = hit
                return hit

        best_oid, best_score = None, 0
        for oid, entry in self.orgs.items():
            score = max(fuzz.token_set_ratio(norm, normalize_org_name(a)) for a in entry["aliases"])
            if score > best_score:
                best_oid, best_score = oid, score

        if best_oid and best_score >= ORG_AUTO_MERGE_THRESHOLD:
            self.orgs[best_oid]["aliases"].add(name_as_written)
            self.by_norm_name[norm] = best_oid
            self.ledger.merge(name_as_written, self.orgs[best_oid]["canonical"], "organization", "fuzzy_auto")
            return best_oid
        if best_oid and best_score >= ORG_REVIEW_THRESHOLD:
            self.ledger.review(
                "dup_candidate",
                {"entity_type": "organization", "raw_name": name_as_written, "matched": self.orgs[best_oid]["canonical"], "score": best_score},
            )
            # Still create/keep it separate until a human confirms the merge.

        oid = self.by_norm_name.get(norm)
        if oid:
            return oid
        return self._register(name_as_written, [], [], False)


# ---------------------------------------------------------------------------
# Person resolution
# ---------------------------------------------------------------------------

class PersonRegistry:
    def __init__(self, config: Config, ledger: Ledger, orgs: OrgRegistry):
        self.config = config
        self.ledger = ledger
        self.orgs = orgs
        self.persons: dict[str, dict] = {}  # person_id -> {canonical, emails:set, aliases:set, org_id}
        self.by_email: dict[str, str] = {}
        self.by_norm_name: dict[str, str] = {}
        self.never_merge = {frozenset(pair) for pair in config.never_merge}

        for pa in config.person_aliases:
            org_id = None
            if pa.org:
                org_id = orgs.resolve_mention(pa.org)
            self._register(pa.canonical, pa.emails, pa.aliases, org_id)

    def _register(self, canonical: str, emails: list[str], aliases: list[str], org_id: str | None) -> str:
        key = normalize_person_key(canonical)
        pid = self.by_norm_name.get(key) or stable_id("per", key)
        entry = self.persons.setdefault(
            pid, {"canonical": canonical, "emails": set(), "aliases": set(), "org_id": org_id, "title": None}
        )
        if org_id and not entry["org_id"]:
            entry["org_id"] = org_id
        entry["aliases"].add(canonical)
        self.by_norm_name[key] = pid
        for e in emails:
            entry["emails"].add(e.lower())
            self.by_email[e.lower()] = pid
        for a in aliases:
            entry["aliases"].add(a)
            self.by_norm_name[normalize_person_key(a)] = pid
        return pid

    def _blocked(self, name_a: str, name_b: str) -> bool:
        return frozenset((name_a, name_b)) in self.never_merge

    def resolve_by_email(self, email: str, display_name: str | None) -> str:
        email = email.lower()
        if email in self.by_email:
            pid = self.by_email[email]
            if display_name:
                self.persons[pid]["aliases"].add(display_name)
            return pid
        # Same normalized display name as an existing person -> merge addresses
        # (plan step 1: "share a normalized display name").
        if display_name:
            key = normalize_person_key(display_name)
            existing = self.by_norm_name.get(key)
            if existing and not self._blocked(display_name, self.persons[existing]["canonical"]):
                self.persons[existing]["emails"].add(email)
                self.by_email[email] = existing
                self.ledger.merge(email, self.persons[existing]["canonical"], "person", "same_display_name")
                return existing
        canonical = display_name or email.split("@")[0]
        return self._register(canonical, [email], [], None)

    def resolve_full_name(self, name_as_written: str, org_hint_id: str | None) -> str:
        key = normalize_person_key(name_as_written)
        if key in self.by_norm_name:
            pid = self.by_norm_name[key]
            if org_hint_id and not self.persons[pid]["org_id"]:
                self.persons[pid]["org_id"] = org_hint_id
            return pid

        # Nickname + surname match against known persons.
        tokens = key.split()
        if len(tokens) >= 2:
            first, surname = tokens[0], tokens[-1]
            nick_key = self.config.nickname_key(first)
            for pid, entry in self.persons.items():
                existing_tokens = normalize_person_key(entry["canonical"]).split()
                if not existing_tokens:
                    continue
                if existing_tokens[-1] == surname and self.config.nickname_key(existing_tokens[0]) == nick_key:
                    if self._blocked(name_as_written, entry["canonical"]):
                        continue
                    self.by_norm_name[key] = pid
                    return pid

        return self._register(name_as_written, [], [], org_hint_id)

    def resolve_bare_first_name(self, first_name: str, candidate_person_ids: set[str]) -> str | None:
        """Plan step 4: resolve a bare first name ONLY within the given
        project-scoped candidate set. 0 or >=2 matches -> unresolved."""
        nick_key = self.config.nickname_key(first_name)
        matches = [
            pid for pid in candidate_person_ids
            if self.config.nickname_key(first_name_of(self.persons[pid]["canonical"])) == nick_key
        ]
        if len(matches) == 1:
            return matches[0]
        return None


# ---------------------------------------------------------------------------
# Main resolve pass
# ---------------------------------------------------------------------------

def resolve() -> None:
    config = load_config()
    documents = load_documents()
    assertions = load_assertions()
    ledger = Ledger()

    docs_by_id = {d.doc_id: d for d in documents}
    assertions_by_doc: dict[str, list[Assertion]] = defaultdict(list)
    for a in assertions:
        assertions_by_doc[a.doc_id].append(a)

    # --- Projects -----------------------------------------------------
    projects = ProjectRegistry(config, ledger)
    doc_project: dict[str, str | None] = {}
    unassigned_threads: set[str] = set()
    for d in documents:
        pid = projects.resolve(d.project_as_written)
        doc_project[d.doc_id] = pid
        if pid is None and d.project_assign_method == "unassigned":
            unassigned_threads.add(d.thread_id)
    for tid in unassigned_threads:
        ledger.review("unassigned_thread", {"thread_id": tid})

    # --- Organizations --------------------------------------------------
    orgs = OrgRegistry(config, ledger)
    persons = PersonRegistry(config, ledger, orgs)

    # domain-derived org per person-email (Track A)
    email_to_org: dict[str, str | None] = {}

    def org_for_email(email: str) -> str | None:
        if email in email_to_org:
            return email_to_org[email]
        domain = domain_of_email(email)
        if not domain or domain in config.free_domains:
            email_to_org[email] = None
            return None
        oid = orgs.resolve_domain(domain)
        email_to_org[email] = oid
        return oid

    # --- People from email headers + transcript attendee lists ---------
    project_members: dict[str, set[str]] = defaultdict(set)
    # (person_id, project_id) -> {"message_count": n, "meeting_count": n, docs:set}
    involved: dict[tuple[str, str], dict] = defaultdict(lambda: {"message_count": 0, "meeting_count": 0, "docs": set()})
    membership_evidence: dict[tuple[str, str], set[str]] = defaultdict(set)  # (person_id, org_id) -> doc_ids

    def link_person_to_project(pid: str, project_id: str | None, doc: Document, org_id: str | None):
        if org_id and pid:
            membership_evidence[(pid, org_id)].add(doc.doc_id)
        if not project_id:
            return
        project_members[project_id].add(pid)
        key = (pid, project_id)
        if doc.source_type == "email":
            involved[key]["message_count"] += 1
        else:
            involved[key]["meeting_count"] += 1
        involved[key]["docs"].add(doc.doc_id)

    for d in documents:
        project_id = doc_project[d.doc_id]
        if d.source_type == "email":
            for p in d.participants:
                if not p.email:
                    continue
                pid = persons.resolve_by_email(p.email, p.name)
                org_id = org_for_email(p.email)
                if org_id is None:
                    ledger.review("no_org_person", {"person": persons.persons[pid]["canonical"], "email": p.email})
                link_person_to_project(pid, project_id, d, org_id)
        else:
            for a in d.attendees:
                if not a.name:
                    continue
                pid = persons.resolve_full_name(a.name, None)
                link_person_to_project(pid, project_id, d, None)
            for s in d.segments:
                if s.speaker_label and " " in s.speaker_label:
                    pid = persons.resolve_full_name(s.speaker_label, None)
                    link_person_to_project(pid, project_id, d, None)

    # --- LLM assertions: mentions, roles, relationships, functions ------
    role_votes: dict[tuple[str, str], dict[str, set[str]]] = defaultdict(lambda: defaultdict(set))  # (org,proj)->role->docs
    function_votes: dict[tuple[str, str], dict[str, set[str]]] = defaultdict(lambda: defaultdict(set))  # (person,proj)->func->docs
    relationship_evidence: dict[tuple[str, str, str], dict] = defaultdict(lambda: {"nature": defaultdict(set)})
    bare_name_queue: list[tuple[str, str | None, str]] = []  # (first_name, project_id, doc_id)
    person_title: dict[str, str] = {}
    person_org_from_mentions: dict[str, str] = {}

    for d in documents:
        project_id = doc_project[d.doc_id]
        for a in assertions_by_doc.get(d.doc_id, []):
            if a.kind == "organization_mention":
                oid = orgs.resolve_mention(a.payload.get("name_as_written", ""))
                if project_id:
                    role_votes[(oid, project_id)]  # ensure the pair exists even w/o an explicit role
            elif a.kind == "person_mention":
                name = a.payload.get("name_as_written", "")
                email = a.payload.get("email_if_stated")
                org_written = a.payload.get("org_as_written")
                org_id = orgs.resolve_mention(org_written) if org_written else None
                if email:
                    pid = persons.resolve_by_email(email, name)
                    link_person_to_project(pid, project_id, d, org_id)
                else:
                    tokens = name.strip().split()
                    if len(tokens) >= 2:
                        pid = persons.resolve_full_name(name, org_id)
                        link_person_to_project(pid, project_id, d, org_id)
                    elif tokens:
                        bare_name_queue.append((tokens[0], project_id, d.doc_id))
                        pid = None
                    else:
                        pid = None
                if a.payload.get("title_as_written") and email:
                    person_title[persons.by_email.get(email.lower(), "")] = a.payload["title_as_written"]
            elif a.kind == "role_assertion" and project_id:
                oid = orgs.resolve_mention(a.payload.get("org_as_written", ""))
                role = a.payload.get("role", "unknown")
                role_votes[(oid, project_id)][role].add(d.doc_id)
                ledger.evidence_row("party_to", f"{oid}|{project_id}", d.doc_id, a.quote, a.extractor)
            elif a.kind == "org_relationship_assertion" and project_id:
                from_oid = orgs.resolve_mention(a.payload.get("from_org", ""))
                to_oid = orgs.resolve_mention(a.payload.get("to_org", ""))
                nature = a.payload.get("relation", "unknown")
                relationship_evidence[(from_oid, to_oid, project_id)]["nature"][nature].add(d.doc_id)
                ledger.evidence_row("org_relationship", f"{from_oid}|{to_oid}|{project_id}", d.doc_id, a.quote, a.extractor)
            elif a.kind == "person_function_assertion" and project_id:
                # Resolve against people already known on this project when possible.
                name = a.payload.get("person_as_written", "")
                tokens = name.strip().split()
                pid = None
                if len(tokens) >= 2:
                    pid = persons.resolve_full_name(name, None)
                elif tokens:
                    pid = persons.resolve_bare_first_name(tokens[0], project_members[project_id])
                if pid:
                    function_votes[(pid, project_id)][a.payload.get("function", "unknown")].add(d.doc_id)
                    ledger.evidence_row("involved_in", f"{pid}|{project_id}", d.doc_id, a.quote, a.extractor)

    # Second pass: bare first-name person_mentions, now that project_members is populated.
    for first_name, project_id, doc_id in bare_name_queue:
        if not project_id:
            continue
        pid = persons.resolve_bare_first_name(first_name, project_members[project_id])
        if pid:
            link_person_to_project(pid, project_id, docs_by_id[doc_id], None)
        else:
            ledger.review("unresolved_person", {"first_name": first_name, "project_id": project_id, "doc_id": doc_id})

    # --- Vote resolution: org role, person function ---------------------
    def resolve_vote(votes_by_value: dict[str, set[str]]) -> tuple[str, list[str], bool]:
        ranked = sorted(votes_by_value.items(), key=lambda kv: -len(kv[1]))
        if not ranked:
            return "unknown", [], False
        top_value, top_docs = ranked[0]
        if len(ranked) > 1 and len(ranked[1][1]) >= len(top_docs) - 1 and len(ranked[1][1]) > 0:
            return "unknown", [v for v, _ in ranked], True
        return top_value, [v for v, _ in ranked[1:]], False

    # Fill in a best-effort primary org for people we only ever saw via a
    # domain-derived email membership (never given an explicit org hint).
    person_orgs: dict[str, set[str]] = defaultdict(set)
    for pid, entry in persons.persons.items():
        if entry.get("org_id"):
            person_orgs[pid].add(entry["org_id"])
    for (pid, org_id) in membership_evidence.keys():
        person_orgs[pid].add(org_id)
    for pid, org_ids in person_orgs.items():
        if not persons.persons[pid].get("org_id") and org_ids:
            persons.persons[pid]["org_id"] = next(iter(org_ids))

    # --- Build party_to (org -> project): an org is a party to a project when
    # one of its people is shown to be involved in that project.
    org_project_docs: dict[tuple[str, str], set[str]] = defaultdict(set)
    for (pid, project_id), info in involved.items():
        for org_id in person_orgs.get(pid, ()):
            org_project_docs[(org_id, project_id)].update(info["docs"])
    # An org named in a CONTRACTED_BY relationship is, by definition, a party
    # to that project too — otherwise it would show up as an edge endpoint
    # with no corresponding node (plan §4.2 draws contracted_by *between* org
    # nodes, so both ends must exist as party_to org nodes).
    for (from_oid, to_oid, project_id), data in relationship_evidence.items():
        evidence_docs = set().union(*data["nature"].values())
        org_project_docs[(from_oid, project_id)].update(evidence_docs)
        org_project_docs[(to_oid, project_id)].update(evidence_docs)

    party_to_rows = []
    for key in set(list(role_votes.keys()) + list(org_project_docs.keys())):
        org_id, project_id = key
        role_docs = role_votes.get(key, {})
        role, alternates, conflict = resolve_vote(role_docs)
        if role == "unknown" and orgs.orgs[org_id]["is_internal"]:
            role = "internal"
        evidence_docs = set().union(*role_docs.values()) if role_docs else set()
        evidence_docs |= org_project_docs.get(key, set())
        if not evidence_docs:
            continue
        if conflict:
            ledger.review("role_conflict", {"org": orgs.orgs[org_id]["canonical"], "project_id": project_id, "candidates": alternates})
        sent_ats = [docs_by_id[did].sent_at for did in evidence_docs if did in docs_by_id and docs_by_id[did].sent_at]
        party_to_rows.append(
            {
                "org_id": org_id, "project_id": project_id, "role": role,
                "alternate_roles": json.dumps(alternates), "evidence_count": len(evidence_docs),
                "first_seen": min(sent_ats) if sent_ats else None, "last_seen": max(sent_ats) if sent_ats else None,
            }
        )
        for did in evidence_docs:
            if not any(e["edge_type"] == "party_to" and e["edge_key"] == f"{org_id}|{project_id}" and e["doc_id"] == did for e in ledger.evidence):
                ledger.evidence_row("party_to", f"{org_id}|{project_id}", did, None, "membership_hint")

    # --- Build involved_in (person -> project) ---------------------------
    involved_rows = []
    for (pid, project_id), info in involved.items():
        func_docs = function_votes.get((pid, project_id), {})
        function, _, _ = resolve_vote(func_docs)
        sent_ats = [docs_by_id[did].sent_at for did in info["docs"] if did in docs_by_id and docs_by_id[did].sent_at]
        involved_rows.append(
            {
                "person_id": pid, "project_id": project_id, "function": function,
                "message_count": info["message_count"], "meeting_count": info["meeting_count"],
                "first_seen": min(sent_ats) if sent_ats else None, "last_seen": max(sent_ats) if sent_ats else None,
            }
        )

    # --- Build org_relationship (org -> org, project-scoped) ------------
    relationship_rows = []
    for (from_oid, to_oid, project_id), data in relationship_evidence.items():
        nature, _, _ = resolve_vote(data["nature"])
        evidence_docs = set().union(*data["nature"].values())
        relationship_rows.append(
            {
                "from_org_id": from_oid, "to_org_id": to_oid, "project_id": project_id,
                "nature": nature, "evidence_count": len(evidence_docs),
            }
        )

    # --- Membership (person -> org) --------------------------------------
    membership_rows = []
    for (pid, org_id), doc_ids in membership_evidence.items():
        sent_ats = [docs_by_id[did].sent_at for did in doc_ids if did in docs_by_id and docs_by_id[did].sent_at]
        membership_rows.append(
            {
                "person_id": pid, "org_id": org_id, "title": person_title.get(pid),
                "source": "domain_derived", "first_seen": min(sent_ats) if sent_ats else None,
                "last_seen": max(sent_ats) if sent_ats else None,
            }
        )
        for did in doc_ids:
            ledger.evidence_row("membership", f"{pid}|{org_id}", did, None, "header_rule:domain")

    # --- Persist ----------------------------------------------------------
    _write_db(config, projects, orgs, persons, documents, doc_project, party_to_rows, involved_rows, relationship_rows, membership_rows, ledger)
    _write_review_csv(ledger)
    print(
        f"Resolved {len(projects.projects)} projects, {len(orgs.orgs)} orgs, {len(persons.persons)} persons, "
        f"{len(party_to_rows)} party_to edges, {len(involved_rows)} involved_in edges, "
        f"{len(relationship_rows)} org_relationship edges. {len(ledger.review_items)} review items."
    )


def _write_db(config, projects, orgs, persons, documents, doc_project, party_to_rows, involved_rows, relationship_rows, membership_rows, ledger):
    conn = db.get_connection()
    db.reset_schema(conn)

    for pid, entry in projects.projects.items():
        docs_for_p = [d for d in documents if doc_project[d.doc_id] == pid]
        sent_ats = [d.sent_at for d in docs_for_p if d.sent_at]
        conn.execute(
            "INSERT INTO projects VALUES (?,?,?,?,?,?)",
            (pid, entry["canonical"], None, None, min(sent_ats) if sent_ats else None, max(sent_ats) if sent_ats else None),
        )
        for alias in entry["aliases"]:
            conn.execute("INSERT INTO project_aliases VALUES (?,?,?)", (pid, alias, "name"))
        for code in entry["codes"]:
            conn.execute("INSERT INTO project_aliases VALUES (?,?,?)", (pid, code, "code"))

    for oid, entry in orgs.orgs.items():
        conn.execute("INSERT INTO organizations VALUES (?,?,?)", (oid, entry["canonical"], int(entry["is_internal"])))
        for alias in entry["aliases"]:
            conn.execute("INSERT INTO org_aliases VALUES (?,?)", (oid, alias))
        for domain in entry["domains"]:
            conn.execute("INSERT OR IGNORE INTO org_domains VALUES (?,?)", (oid, domain))

    for pid, entry in persons.persons.items():
        conn.execute("INSERT INTO persons VALUES (?,?,?,?)", (pid, entry["canonical"], entry.get("title"), entry.get("org_id")))
        for alias in entry["aliases"]:
            conn.execute("INSERT INTO person_aliases VALUES (?,?)", (pid, alias))
        for email in entry["emails"]:
            conn.execute("INSERT OR IGNORE INTO person_emails VALUES (?,?)", (pid, email))

    for d in documents:
        conn.execute(
            "INSERT INTO documents VALUES (?,?,?,?,?,?,?,?,?,?)",
            (
                d.doc_id, d.source_type, d.thread_id, d.subject, d.sent_at, d.raw_path,
                d.body_stripped, doc_project.get(d.doc_id), d.project_as_written, d.project_assign_method,
            ),
        )

    for row in membership_rows:
        conn.execute(
            "INSERT INTO membership VALUES (?,?,?,?,?,?)",
            (row["person_id"], row["org_id"], row["title"], row["source"], row["first_seen"], row["last_seen"]),
        )
    for row in party_to_rows:
        conn.execute(
            "INSERT INTO party_to VALUES (?,?,?,?,?,?,?)",
            (row["org_id"], row["project_id"], row["role"], row["alternate_roles"], row["evidence_count"], row["first_seen"], row["last_seen"]),
        )
    for row in involved_rows:
        conn.execute(
            "INSERT INTO involved_in VALUES (?,?,?,?,?,?,?)",
            (row["person_id"], row["project_id"], row["function"], row["message_count"], row["meeting_count"], row["first_seen"], row["last_seen"]),
        )
    for row in relationship_rows:
        conn.execute(
            "INSERT INTO org_relationship VALUES (?,?,?,?,?)",
            (row["from_org_id"], row["to_org_id"], row["project_id"], row["nature"], row["evidence_count"]),
        )
    for row in ledger.evidence:
        conn.execute(
            "INSERT INTO edge_evidence VALUES (?,?,?,?,?)",
            (row["edge_type"], row["edge_key"], row["doc_id"], row["quote"], row["extractor"]),
        )
    for row in ledger.review_items:
        conn.execute(
            "INSERT OR IGNORE INTO review_queue VALUES (?,?,?,?,?)",
            (row["item_id"], row["kind"], row["payload_json"], row["status"], row["resolved_at"]),
        )
    for row in ledger.merges:
        conn.execute(
            "INSERT INTO merge_log VALUES (?,?,?,?,?)",
            (row["merged_from"], row["merged_into"], row["entity_type"], row["decided_by"], row["decided_at"]),
        )

    conn.commit()
    conn.close()


def _write_review_csv(ledger: Ledger) -> None:
    paths.BUILD_DIR.mkdir(parents=True, exist_ok=True)
    with open(paths.REVIEW_CSV, "w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(["item_id", "kind", "payload_json", "status", "decision"])
        for row in ledger.review_items:
            writer.writerow([row["item_id"], row["kind"], row["payload_json"], row["status"], ""])
