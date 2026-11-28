"""CLI for cloning permissive Python repos and building the VersionRAG index."""

from __future__ import annotations

import argparse
import json
import subprocess
import time
from pathlib import Path
from typing import Dict

from src.config import DEFAULT_COMMIT_LIMIT, INDEX_DIR, REPOS_DIR, ensure_dirs
from src.indexer.git_indexer import VersionRAGIndexer

DEFAULT_REPOS: Dict[str, str] = {
    "click": "https://github.com/pallets/click.git",
    "flask": "https://github.com/pallets/flask.git",
    "httpx": "https://github.com/encode/httpx.git",
    "requests": "https://github.com/psf/requests.git",
    "rich": "https://github.com/Textualize/rich.git",
}


def clone_repo(name: str, url: str, repos_dir: Path = REPOS_DIR, depth: int = 350) -> Path:
    dest = repos_dir / name
    if dest.exists() and (dest / ".git").exists():
        return dest
    repos_dir.mkdir(parents=True, exist_ok=True)
    res = subprocess.run(
        ["git", "clone", "--depth", str(depth), url, str(dest)],
        capture_output=True,
        text=True,
        check=False,
    )
    if res.returncode != 0:
        raise RuntimeError(f"Failed to clone {url}: {res.stderr}")
    return dest


def detect_license(repo_path: Path) -> str:
    for fname in ("LICENSE", "LICENSE.txt", "LICENSE.rst", "LICENSE.md"):
        p = repo_path / fname
        if p.exists():
            txt = p.read_text(encoding="utf-8", errors="replace")[:500].lower()
            if "bsd" in txt:
                return "BSD"
            if "mit" in txt:
                return "MIT"
            if "apache" in txt:
                return "Apache-2.0"
            return "Other"
    return "Unknown"


def main() -> None:
    parser = argparse.ArgumentParser(description="VersionRAG Phase 1 Indexer")
    parser.add_argument(
        "--repos",
        nargs="+",
        default=["click"],
        help="Repo names from defaults (click, flask, httpx, requests, rich)",
    )
    parser.add_argument("--commits", type=int, default=DEFAULT_COMMIT_LIMIT)
    parser.add_argument("--index-dir", type=Path, default=INDEX_DIR)
    parser.add_argument("--no-ast", action="store_true", help="Use sliding window instead of AST")
    parser.add_argument(
        "--reembed",
        action="store_true",
        help="Re-embed all existing SQLite chunks with the current embedding model without re-cloning",
    )
    args = parser.parse_args()

    ensure_dirs()
    t0 = time.perf_counter()
    indexer = VersionRAGIndexer(index_dir=args.index_dir, use_ast=not args.no_ast)

    if args.reembed:
        stats = indexer.reembed_all()
        total_elapsed = round(time.perf_counter() - t0, 2)
        payload = {"mode": "reembed", "global_stats": stats.__dict__, "total_elapsed_sec": total_elapsed}
        (args.index_dir / "reembed_report.json").write_text(json.dumps(payload, indent=2), encoding="utf-8")
        print("\n=== Re-embed Index Stats ===")
        print(json.dumps(payload, indent=2))
        return

    per_repo = {}
    for name in args.repos:
        if name not in DEFAULT_REPOS:
            raise ValueError(f"Unknown repo '{name}'. Choose from {list(DEFAULT_REPOS)}")
        rpath = clone_repo(name, DEFAULT_REPOS[name], depth=max(350, args.commits + 50))
        lic = detect_license(rpath)
        t_r = time.perf_counter()
        res = indexer.index_repo(name, rpath, commit_limit=args.commits)
        res["license"] = lic
        res["git_parse_time_sec"] = round(time.perf_counter() - t_r, 2)
        per_repo[name] = res
        print(f"[Indexed {name} ({lic})] {res}")

    stats = indexer.build_vectors_and_bm25()
    total_elapsed = round(time.perf_counter() - t0, 2)
    payload = {"per_repo": per_repo, "global_stats": stats.__dict__, "total_elapsed_sec": total_elapsed}
    (args.index_dir / "index_report.json").write_text(json.dumps(payload, indent=2), encoding="utf-8")
    print("\n=== Phase 1 Index Stats ===")
    print(json.dumps(payload, indent=2))


if __name__ == "__main__":
    main()
