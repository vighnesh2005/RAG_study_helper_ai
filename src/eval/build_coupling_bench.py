"""Build Multi-Function Agent Coupling Benchmark (2-5 co-modified symbols per commit)."""

from __future__ import annotations

import argparse
import json
import random
import re
import sqlite3
from collections import defaultdict
from pathlib import Path
from typing import Dict, List

from src.config import BENCHMARK_DIR, INDEX_DIR, RANDOM_SEED, ensure_dirs
from src.indexer.ast_chunker import count_tokens


def build_coupling_benchmark(
    index_dir: Path = INDEX_DIR,
    out_dir: Path = BENCHMARK_DIR,
    target_n: int = 50,
    seed: int = RANDOM_SEED,
) -> Dict[str, object]:
    ensure_dirs()
    rng = random.Random(seed)
    db_path = Path(index_dir) / "versionrag.sqlite"

    with sqlite3.connect(db_path) as conn:
        repo_paths = dict(conn.execute("SELECT repo, repo_path FROM repos").fetchall())
        head_symbols = {
            r[0]
            for r in conn.execute(
                "SELECT DISTINCT symbol_id FROM chunk_occurrences WHERE is_head = 1 AND chunk_type IN ('function', 'method')"
            ).fetchall()
        }
        rows = conn.execute(
            """
            SELECT l.repo, l.first_commit, l.commit_message, l.symbol_id, l.symbol_name, l.canonical_path
            FROM lineage l
            JOIN chunks c ON l.content_hash = c.content_hash
            WHERE c.chunk_type IN ('function', 'method')
            """
        ).fetchall()

    by_commit: Dict[tuple[str, str], Dict[str, object]] = {}
    for repo, sha, msg, sid, sname, path in rows:
        if sid not in head_symbols or len(msg.strip()) < 22:
            continue
        low = msg.lower()
        if any(n in low for n in ("merge pull request", "merge branch", "bump version", "lint", "black", "ruff")):
            continue
        entry = by_commit.setdefault(
            (repo, sha),
            {
                "repo": repo,
                "commit_sha": sha,
                "commit_message": msg,
                "symbol_ids": [],
                "symbol_names": [],
                "paths": [],
            },
        )
        if sid not in entry["symbol_ids"]:
            entry["symbol_ids"].append(sid)
            entry["symbol_names"].append(sname)
            if path not in entry["paths"]:
                entry["paths"].append(path)

    eligible = [v for v in by_commit.values() if 2 <= len(v["symbol_ids"]) <= 5]
    by_repo: Dict[str, List[Dict[str, object]]] = defaultdict(list)
    for it in eligible:
        by_repo[str(it["repo"])].append(it)
    for lst in by_repo.values():
        rng.shuffle(lst)

    selected: List[Dict[str, object]] = []
    repos = sorted(by_repo.keys())
    idx = 0
    while len(selected) < target_n and any(by_repo.values()):
        r = repos[idx % len(repos)]
        if by_repo[r]:
            raw = by_repo[r].pop()
            # Compute total full-file tokens of all ground-truth files touched in this commit
            full_tok = 0
            rpath = Path(repo_paths[r])
            for rel_p in raw["paths"]:  # type: ignore[attr-defined]
                fp = rpath / rel_p
                if fp.exists():
                    full_tok += count_tokens(fp.read_text(encoding="utf-8", errors="replace"))
            cleaned_msg = re.sub(r"\(#\d+\)", "", str(raw["commit_message"])).strip()
            anchor_sym = raw["symbol_names"][0]  # type: ignore[index]
            selected.append(
                {
                    "qid": f"cpl_{len(selected):04d}",
                    "repo": r,
                    "commit_sha": raw["commit_sha"],
                    "question": (
                        f"In `{r}`, to implement/optimize '{cleaned_msg}' starting around `{anchor_sym}`, "
                        "retrieve all coupled functions/methods that must be inspected together."
                    ),
                    "gt_symbol_ids": raw["symbol_ids"],
                    "gt_symbol_names": raw["symbol_names"],
                    "gt_paths": raw["paths"],
                    "gt_full_files_tokens": full_tok,
                }
            )
        idx += 1

    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / "coupling.jsonl"
    with out_path.open("w", encoding="utf-8") as f:
        for row in selected:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
    return {"total_eligible": len(eligible), "selected": len(selected), "path": str(out_path)}


def main() -> None:
    parser = argparse.ArgumentParser(description="Build Multi-Function Agent Coupling Benchmark")
    parser.add_argument("--n", type=int, default=50)
    args = parser.parse_args()
    print(json.dumps(build_coupling_benchmark(target_n=args.n), indent=2))


if __name__ == "__main__":
    main()
