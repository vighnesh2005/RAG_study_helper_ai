"""Central configuration for VersionRAG."""

from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent.parent
load_dotenv(PROJECT_ROOT / ".env", override=False)

DATA_DIR = PROJECT_ROOT / "data"
REPOS_DIR = DATA_DIR / "repos"
INDEX_DIR = DATA_DIR / "index"
BENCHMARK_DIR = DATA_DIR / "benchmarks"

# Dedicated results folder for VersionRAG (kept strictly separate from analysis/results)
RESULTS_DIR = PROJECT_ROOT / "results"
FIGURES_DIR = RESULTS_DIR / "figures"
PAPER_DIR = PROJECT_ROOT / "paper"
CACHE_DB_PATH = DATA_DIR / "llm_cache.sqlite"

EMBEDDING_MODEL = os.getenv("VERSIONRAG_EMBED_MODEL", "jinaai/jina-embeddings-v2-base-code")
DEFAULT_COMMIT_LIMIT = int(os.getenv("VERSIONRAG_COMMIT_LIMIT", "200"))

LLM_PROVIDER = os.getenv("VERSIONRAG_LLM_PROVIDER", "opencode")
OPENCODE_BASE_URL = os.getenv("OPENCODE_BASE_URL", "https://opencode.ai/zen/v1")
OPENCODE_API_KEY = os.getenv("OPENCODE_API_KEY", "")
LLM_MODEL = os.getenv("VERSIONRAG_LLM_MODEL", "deepseek-v4.1-flash-free")
FREE_FALLBACK_MODELS = [
    "deepseek-v4.1-flash-free",
    "mimo-v2.6-flash-free",
    "big-pickle",
    "flint-40b-free",
    "beam-free",
]

ANTHROPIC_API_KEY = os.getenv("ANTHROPIC_API_KEY", "")

RANDOM_SEED = 42
TOKEN_BUDGETS = [500, 1000, 2000, 4000, 8000]


def ensure_dirs() -> None:
    """Create required project directories if missing."""
    for d in [DATA_DIR, REPOS_DIR, INDEX_DIR, BENCHMARK_DIR, RESULTS_DIR, FIGURES_DIR, PAPER_DIR]:
        d.mkdir(parents=True, exist_ok=True)
