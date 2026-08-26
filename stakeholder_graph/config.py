"""Loads the YAML seed/override files under config/ into plain Python structures.

Every consumer re-reads these fresh (they're tiny) so that editing a YAML file and
re-running `resolve`/`build` always picks up the latest version — no caching layer
to invalidate.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import yaml
from rapidfuzz import fuzz

from . import paths
from .textnorm import normalize_project_name

DISCOVERED_MATCH_THRESHOLD = 90


def _load_yaml(path):
    if not path.exists():
        return {}
    with open(path, "r", encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


@dataclass
class ProjectSeed:
    canonical: str
    codes: list[str] = field(default_factory=list)
    aliases: list[str] = field(default_factory=list)
    site: str | None = None
    status: str | None = None


@dataclass
class OrgAlias:
    canonical: str
    domains: list[str] = field(default_factory=list)
    aliases: list[str] = field(default_factory=list)
    is_internal: bool = False


@dataclass
class PersonAlias:
    canonical: str
    emails: list[str] = field(default_factory=list)
    aliases: list[str] = field(default_factory=list)
    org: str | None = None


@dataclass
class Config:
    org_roles: dict[str, str]
    org_role_colors: dict[str, str]
    person_functions: dict[str, str]
    org_relationship_natures: dict[str, str]

    project_seeds: list[ProjectSeed]
    project_code_patterns: list[str]

    org_aliases: list[OrgAlias]
    person_aliases: list[PersonAlias]
    project_alias_overrides: list[ProjectSeed]
    never_merge: list[list[str]]

    free_domains: set[str]
    nickname_groups: list[set[str]]

    def nickname_key(self, first_name: str) -> str:
        """Canonical key for a first name's nickname-equivalence group, or the
        lowercased name itself if it belongs to no group."""
        name = first_name.strip().lower()
        for group in self.nickname_groups:
            if name in group:
                return "|".join(sorted(group))
        return name


def load_config() -> Config:
    roles = _load_yaml(paths.ROLES_YAML)
    projects = _load_yaml(paths.PROJECTS_YAML)
    discovered = _load_yaml(paths.PROJECTS_DISCOVERED_YAML)
    aliases = _load_yaml(paths.ALIASES_YAML)
    blocklist = _load_yaml(paths.DOMAINS_BLOCKLIST_YAML)
    nicknames = _load_yaml(paths.NICKNAMES_YAML)

    # config/projects.yaml is the hand-curated seed list; config/projects.discovered.yaml
    # is written automatically by the project-discovery step (see
    # register_discovered_projects below) so the LLM can bootstrap the seed
    # list itself instead of requiring you to write it by hand first. Entries
    # already covered by a hand-curated seed are skipped.
    project_seeds = [ProjectSeed(**p) for p in (projects.get("projects") or [])]
    known_norms = {normalize_project_name(s.canonical) for s in project_seeds}
    for p in discovered.get("projects") or []:
        seed = ProjectSeed(**p)
        norm = normalize_project_name(seed.canonical)
        if norm not in known_norms:
            project_seeds.append(seed)
            known_norms.add(norm)
    org_aliases = [OrgAlias(**o) for o in (aliases.get("organizations") or [])]
    person_aliases = [PersonAlias(**p) for p in (aliases.get("people") or [])]
    project_overrides = [ProjectSeed(**p) for p in (aliases.get("projects") or [])]
    never_merge = (aliases.get("merge_overrides") or {}).get("never_merge") or []

    return Config(
        org_roles=roles.get("org_roles") or {},
        org_role_colors=roles.get("org_role_colors") or {},
        person_functions=roles.get("person_functions") or {},
        org_relationship_natures=roles.get("org_relationship_natures") or {},
        project_seeds=project_seeds,
        project_code_patterns=projects.get("project_code_patterns") or [],
        org_aliases=org_aliases,
        person_aliases=person_aliases,
        project_alias_overrides=project_overrides,
        never_merge=[list(pair) for pair in never_merge],
        free_domains={d.lower() for d in (blocklist.get("free_domains") or [])},
        nickname_groups=[set(g) for g in (nicknames.get("groups") or [])],
    )


def register_discovered_projects(candidate_names: list[str], config: Config) -> Config:
    """Programmatic project discovery: the LLM proposes candidate project
    names/codes it found in the corpus (project_assign.py's `NEW: ...`
    outcomes); this writes the genuinely new ones into
    config/projects.discovered.yaml and returns a freshly reloaded Config —
    so the pipeline can bootstrap its own seed list instead of requiring one
    to be hand-written first. Fuzzy-matches (>=90) against anything already
    known are skipped rather than added as a near-duplicate project."""
    existing = _load_yaml(paths.PROJECTS_DISCOVERED_YAML)
    existing_projects = existing.get("projects") or []
    known_names = [s.canonical for s in config.project_seeds]

    added = []
    for raw_name in candidate_names:
        name = raw_name.strip()
        if not name:
            continue
        norm = normalize_project_name(name)
        if any(fuzz.token_set_ratio(norm, normalize_project_name(k)) >= DISCOVERED_MATCH_THRESHOLD for k in known_names):
            continue
        existing_projects.append({"canonical": name, "codes": [], "aliases": []})
        known_names.append(name)
        added.append(name)

    if added:
        paths.CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        with open(paths.PROJECTS_DISCOVERED_YAML, "w", encoding="utf-8") as f:
            f.write(
                "# Auto-generated by project discovery — do not hand-edit comments here,\n"
                "# they will not survive the next write. To correct a discovered project's\n"
                "# name/aliases/codes permanently, move or edit it in config/projects.yaml\n"
                "# instead; a hand-curated entry always takes precedence over this file.\n"
            )
            yaml.safe_dump({"projects": existing_projects}, f, sort_keys=False, allow_unicode=True)
        print(f"Discovered {len(added)} new project(s), registered in {paths.PROJECTS_DISCOVERED_YAML}: {added}")

    return load_config()
