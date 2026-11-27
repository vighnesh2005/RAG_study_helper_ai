"""Phase 3B: Auto-generate deterministic function-localization benchmark from bugfix commits."""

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

FIX_KEYWORDS = ("fix", "bug", "error", "issue", "prevent", "handle", "avoid", "correct", "crash", "fail")


def _clean_issue_prompt(repo: str, msg: str) -> str:
    cleaned = re.sub(r"\(#\d+\)", "", msg).strip()
    cleaned = re.sub(r"\s+", " ", cleaned)
    return (
        f"In repository `{repo}`, locate the Python function or method most relevant to this issue: "
        f"{cleaned}"
    )


def build_localization_benchmark(
    index_dir: Path = INDEX_DIR,
    out_dir: Path = BENCHMARK_DIR,
    target_n: int = 50,
    seed: int = RANDOM_SEED,
) -> Dict[str, object]:
    ensure_dirs()
    rng = random.Random(seed)
    db_path = index_dir / "versionrag.sqlite"

    with sqlite3.connect(db_path) as conn:
        # Find commits that modified 1-3 functions/methods and also still have HEAD symbols
        head_symbols = {
            r[0]
            for r in conn.execute(
                "SELECT DISTINCT symbol_id FROM chunk_occurrences WHERE is_head = 1 AND chunk_type IN ('function', 'method')"
            ).fetchall()
        }
        rows = conn.execute(
            """
            SELECT l.repo, l.first_commit, l.commit_message, l.symbol_id, l.symbol_name,
                   l.canonical_path, l.content_hash
            FROM lineage l
            JOIN chunks c ON l.content_hash = c.content_hash
            WHERE c.chunk_type IN ('function', 'method')
            """
        ).fetchall()

    by_commit: Dict[tuple[str, str], Dict[str, object]] = {}
    for repo, sha, msg, sid, sym, path, chash in rows:
        if sid not in head_symbols:
            continue
        low = msg.lower()
        if len(msg.strip()) < 22 or not any(k in low for k in FIX_KEYWORDS):
            continue
        key = (repo, sha)
        entry = by_commit.setdefault(
            key,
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
            entry["symbol_names"].append(sym)
            if path not in entry["paths"]:
                entry["paths"].append(path)

    eligible = [
        v for v in by_commit.values() if 1 <= len(v["symbol_ids"]) <= 3
    ]
    by_repo: Dict[str, List[Dict[str, object]]] = defaultdict(list)
    for item in eligible:
        by_repo[str(item["repo"])].append(item)
    for lst in by_repo.values():
        rng.shuffle(lst)

    selected: List[Dict[str, object]] = []
    repos = sorted(by_repo.keys())
    idx = 0
    while len(selected) < target_n and any(by_repo.values()):
        r = repos[idx % len(repos)]
        if by_repo[r]:
            raw = by_repo[r].pop()
            selected.append(
                {
                    "qid": f"loc_{len(selected):04d}",
                    "repo": raw["repo"],
                    "commit_sha": raw["commit_sha"],
                    "question": _clean_issue_prompt(str(raw["repo"]), str(raw["commit_message"])),
                    "gt_symbol_ids": raw["symbol_ids"],
                    "gt_symbol_names": raw["symbol_names"],
                    "gt_paths": raw["paths"],
                }
            )
        idx += 1

    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / "localization.jsonl"
    with out_path.open("w", encoding="utf-8") as f:
        for row in selected:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")

    return {"total_eligible": len(eligible), "selected": len(selected), "path": str(out_path)}


def main() -> None:
    parser = argparse.ArgumentParser(description="Build code localization benchmark")
    parser.add_argument("--n", type=int, default=50)
    args = parser.parse_args()
    print(json.dumps(build_localization_benchmark(target_n=args.n), indent=2))


if __name__ == "__main__":
    main()
