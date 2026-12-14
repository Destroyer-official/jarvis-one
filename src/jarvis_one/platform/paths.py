"""
Canonical filesystem paths for JARVIS ONE.

All runtime components resolve directories through this module so the project
can move without scattering relative paths across the codebase.
"""

from __future__ import annotations

import os
from pathlib import Path


def resolve_repo_root() -> Path:
    """Resolve the project root for source checkouts and installed builds.

    ``JARVIS_HOME`` wins when set (the container image uses ``/app``). A source
    checkout resolves from this file's location. A wheel/site-packages install
    falls back to ``/app`` when it exists, otherwise the current directory.
    """
    env = os.environ.get("JARVIS_HOME")
    if env:
        return Path(env).expanduser().resolve()
    candidate = Path(__file__).resolve().parents[3]
    if (candidate / "src" / "jarvis_one").is_dir():
        return candidate
    if Path("/app/src/jarvis_one").is_dir():
        return Path("/app")
    return Path.cwd()


# file: <repo>/src/jarvis_one/platform/paths.py
REPO_ROOT = resolve_repo_root()

SRC_DIR = REPO_ROOT / "src"
PACKAGE_DIR = SRC_DIR / "jarvis_one"
CONFIG_DIR = REPO_ROOT / "configs"
DATA_DIR = REPO_ROOT / "data"
MODELS_DIR = REPO_ROOT / "models"
ARTIFACTS_DIR = REPO_ROOT / "artifacts"
DOCS_DIR = REPO_ROOT / "docs"
TESTS_DIR = REPO_ROOT / "tests"

# The only embedding model the memory tiers load by default. Resolved from disk;
# it is never a Hugging Face hub id, so startup stays offline.
MEMORY_EMBEDDER_DIR = MODELS_DIR / "jarvis" / "memory_embedder"

LOG_DIR = DATA_DIR / "logs"
DB_DIR = DATA_DIR / "db"
MEMORY_DIR = DATA_DIR / "memory"
CORPUS_DIR = DATA_DIR / "corpus"
SKILLS_DIR = DATA_DIR / "skills"
STORAGE_DIR = DATA_DIR / "storage"

RUNTIME_DIRS = (LOG_DIR, DB_DIR, MEMORY_DIR, STORAGE_DIR, ARTIFACTS_DIR)


def ensure_runtime_dirs() -> None:
    """Create writable runtime directories if they do not exist."""
    for directory in RUNTIME_DIRS:
        directory.mkdir(parents=True, exist_ok=True)


def local_model_dir(*candidates: Path | str) -> Path | None:
    """Return the first on-disk model directory (must contain config.json).

    Missing candidates are skipped without touching the network, which is what
    keeps model loading offline-first.
    """
    for candidate in candidates:
        path = Path(candidate)
        if path.is_dir() and (path / "config.json").exists():
            return path
    return None
