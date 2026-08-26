"""Central place for the fixed directory layout described in plan §3.1."""

from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

CONFIG_DIR = ROOT / "config"
RAW_DIR = ROOT / "raw"
RAW_EMAILS_DIR = RAW_DIR / "emails"
RAW_TRANSCRIPTS_DIR = RAW_DIR / "transcripts"
NORMALIZED_DIR = ROOT / "normalized"
EXTRACTED_DIR = ROOT / "extracted"
BUILD_DIR = ROOT / "build"

DOCUMENTS_JSONL = NORMALIZED_DIR / "documents.jsonl"
ASSERTIONS_JSONL = EXTRACTED_DIR / "assertions.jsonl"
GRAPH_DB = ROOT / "graph.db"
GRAPH_JSON = BUILD_DIR / "graph.json"
REVIEW_CSV = BUILD_DIR / "review.csv"

PROJECTS_YAML = CONFIG_DIR / "projects.yaml"
PROJECTS_DISCOVERED_YAML = CONFIG_DIR / "projects.discovered.yaml"
ALIASES_YAML = CONFIG_DIR / "aliases.yaml"
ROLES_YAML = CONFIG_DIR / "roles.yaml"
DOMAINS_BLOCKLIST_YAML = CONFIG_DIR / "domains_blocklist.yaml"
NICKNAMES_YAML = CONFIG_DIR / "nicknames.yaml"


def ensure_dirs() -> None:
    for d in (
        CONFIG_DIR,
        RAW_EMAILS_DIR,
        RAW_TRANSCRIPTS_DIR,
        NORMALIZED_DIR,
        EXTRACTED_DIR,
        BUILD_DIR,
    ):
        d.mkdir(parents=True, exist_ok=True)
