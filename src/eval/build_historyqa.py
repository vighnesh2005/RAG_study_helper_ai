"""Phase 3A: Auto-generate HistoryQA benchmark from VersionRAG git lineage."""

from __future__ import annotations

import argparse
import difflib
import json
import random
import sqlite3
from collections import defaultdict
from pathlib import Path
from typing import Dict, List

from src.config import BENCHMARK_DIR, INDEX_DIR, RANDOM_SEED, RESULTS_DIR, ensure_dirs
from src.indexer.ast_chunker import parse_parameter_names


def _is_meaningful_message(msg: str) -> bool:
    low = msg.strip().lower()
    if len(low) < 18:
        return False
    noisy = ("merge pull request", "merge branch", "bump version", "release ", "pre-commit", "lint", "ruff", "black")
    return not any(low.startswith(n) or n in low for n in noisy)


def build_historyqa(
    index_dir: Path = INDEX_DIR,
    out_dir: Path = BENCHMARK_DIR,
    per_type: int = 50,
    sanity_n: int = 20,
    seed: int = RANDOM_SEED,
) -> Dict[str, object]:
    ensure_dirs()
    rng = random.Random(seed)
    db_path = index_dir / "versionrag.sqlite"

    with sqlite3.connect(db_path) as conn:
        rows = conn.execute(
            """
            SELECT l.repo, l.symbol_id, l.canonical_path, l.symbol_name, l.content_hash,
                   l.first_commit, l.last_commit, l.commit_message, l.author, l.date,
                   l.is_head, c.chunk_type, c.signature, c.text,
                   COALESCE(cm.commit_order, 0) AS ord
            FROM lineage l
            JOIN chunks c ON l.content_hash = c.content_hash
            LEFT JOIN commits cm ON l.repo = cm.repo AND l.first_commit = cm.commit_sha
            WHERE c.chunk_type IN ('function', 'method')
            ORDER BY l.repo, l.symbol_id, ord ASC, l.id ASC
            """
        ).fetchall()

    by_symbol: Dict[str, List[Dict[str, object]]] = defaultdict(list)
    for r in rows:
        by_symbol[r[1]].append(
            {
                "repo": r[0],
                "symbol_id": r[1],
                "path": r[2],
                "symbol_name": r[3],
                "content_hash": r[4],
                "first_commit": r[5],
                "last_commit": r[6],
                "commit_message": r[7],
                "author": r[8],
                "date": r[9],
                "is_head": bool(r[10]),
                "chunk_type": r[11],
                "signature": r[12],
                "text": r[13],
                "order": int(r[14]),
            }
        )

    candidates: Dict[str, List[Dict[str, object]]] = {
        "version_at_commit": [],
        "param_added_commit": [],
        "version_diff": [],
        "why_changed": [],
    }

    for sid, versions in by_symbol.items():
        if len(versions) < 2:
            continue
        for i in range(len(versions) - 1):
            old_v = versions[i]
            new_v = versions[i + 1]
            if old_v["content_hash"] == new_v["content_hash"]:
                continue
            repo = str(new_v["repo"])
            path = str(new_v["path"])
            sym = str(new_v["symbol_name"])
            old_sha = str(old_v["first_commit"])
            new_sha = str(new_v["first_commit"])

            # 1. version_at_commit
            candidates["version_at_commit"].append(
                {
                    "type": "version_at_commit",
                    "repo": repo,
                    "path": path,
                    "symbol_id": sid,
                    "symbol_name": sym,
                    "question": (
                        f"What did `{sym}` in {repo} ({path}) look like before commit {new_sha[:8]}?"
                        if i == 0
                        else f"What did `{sym}` in {repo} ({path}) look like at commit {old_sha[:8]}?"
                    ),
                    "gt_commit": old_sha,
                    "gt_content_hash": old_v["content_hash"],
                    "gt_text": old_v["text"],
                    "gt_answer": str(old_v["text"]),
                    "gt_message": old_v["commit_message"],
                }
            )

            # 2. param_added_commit (skip typing @overload stubs which share symbol_id)
            old_txt = str(old_v["text"])
            new_txt = str(new_v["text"])
            if "@overload" not in old_txt and "@t.overload" not in old_txt and "@overload" not in new_txt and "@t.overload" not in new_txt:
                old_params = set(parse_parameter_names(str(old_v["signature"])))
                new_params = parse_parameter_names(str(new_v["signature"]))
                added_params = [p for p in new_params if p not in old_params]
                for param in added_params:
                    candidates["param_added_commit"].append(
                        {
                            "type": "param_added_commit",
                            "repo": repo,
                            "path": path,
                            "symbol_id": sid,
                            "symbol_name": sym,
                            "added_param": param,
                            "question": (
                                f"In which commit was parameter `{param}` added to `{sym}` in {repo} ({path})?"
                            ),
                            "gt_commit": new_sha,
                            "gt_content_hash": new_v["content_hash"],
                            "gt_text": new_v["text"],
                            "gt_answer": new_sha[:8],
                            "gt_message": new_v["commit_message"],
                        }
                    )

            # 3. version_diff
            diff_lines = list(
                difflib.unified_diff(
                    str(old_v["text"]).splitlines(),
                    str(new_v["text"]).splitlines(),
                    fromfile=f"{path}@{old_sha[:7]}",
                    tofile=f"{path}@{new_sha[:7]}",
                    lineterm="",
                )
            )
            if diff_lines:
                candidates["version_diff"].append(
                    {
                        "type": "version_diff",
                        "repo": repo,
                        "path": path,
                        "symbol_id": sid,
                        "symbol_name": sym,
                        "question": (
                            f"What changed in `{sym}` ({path}) in {repo} between commit {old_sha[:8]} and commit {new_sha[:8]}?"
                        ),
                        "gt_commit": new_sha,
                        "gt_old_commit": old_sha,
                        "gt_content_hash": new_v["content_hash"],
                        "gt_old_hash": old_v["content_hash"],
                        "gt_diff": "\n".join(diff_lines),
                        "gt_answer": "\n".join(diff_lines),
                        "gt_message": new_v["commit_message"],
                    }
                )

            # 4. why_changed
            msg = str(new_v["commit_message"])
            if _is_meaningful_message(msg):
                candidates["why_changed"].append(
                    {
                        "type": "why_changed",
                        "repo": repo,
                        "path": path,
                        "symbol_id": sid,
                        "symbol_name": sym,
                        "question": (
                            f"Why was `{sym}` in {repo} ({path}) changed in commit {new_sha[:8]}?"
                        ),
                        "gt_commit": new_sha,
                        "gt_content_hash": new_v["content_hash"],
                        "gt_text": new_v["text"],
                        "gt_answer": msg,
                        "gt_message": msg,
                    }
                )

    def stratified_sample(items: List[Dict[str, object]], target_n: int) -> List[Dict[str, object]]:
        by_repo: Dict[str, List[Dict[str, object]]] = defaultdict(list)
        for it in items:
            by_repo[str(it["repo"])].append(it)
        for lst in by_repo.values():
            rng.shuffle(lst)
        selected: List[Dict[str, object]] = []
        repos = sorted(by_repo.keys())
        idx = 0
        while len(selected) < target_n and any(by_repo.values()):
            r = repos[idx % len(repos)]
            if by_repo[r]:
                selected.append(by_repo[r].pop())
            idx += 1
            if idx > target_n * 10 and not any(by_repo.values()):
                break
        return selected

    dataset: List[Dict[str, object]] = []
    counts = {}
    for qtype, pool in candidates.items():
        sampled = stratified_sample(pool, per_type)
        counts[qtype] = {"pool_size": len(pool), "sampled": len(sampled)}
        dataset.extend(sampled)

    for i, item in enumerate(dataset):
        item["qid"] = f"hqa_{i:04d}"

    # Split 20 stratified questions (5 per type) for manual sanity check
    sanity: List[Dict[str, object]] = []
    eval_set: List[Dict[str, object]] = []
    sanity_per_type = max(1, sanity_n // 4)
    taken: Dict[str, int] = defaultdict(int)
    for item in dataset:
        qt = str(item["type"])
        if taken[qt] < sanity_per_type and len(sanity) < sanity_n:
            sanity.append(item)
            taken[qt] += 1
        else:
            eval_set.append(item)

    out_dir.mkdir(parents=True, exist_ok=True)
    all_path = out_dir / "historyqa_all.jsonl"
    eval_path = out_dir / "historyqa_eval.jsonl"
    sanity_path = out_dir / "historyqa_sanity20.jsonl"

    for path_obj, rows_out in ((all_path, dataset), (eval_path, eval_set), (sanity_path, sanity)):
        with path_obj.open("w", encoding="utf-8") as f:
            for row in rows_out:
                f.write(json.dumps(row, ensure_ascii=False) + "\n")

    # Automated structural sanity check on the 20 held-out samples
    sanity_checks = []
    for s in sanity:
        ok = bool(s.get("question")) and bool(s.get("gt_commit")) and bool(s.get("gt_answer"))
        sanity_checks.append(
            {
                "qid": s["qid"],
                "type": s["type"],
                "repo": s["repo"],
                "symbol": s["symbol_name"],
                "question": s["question"],
                "gt_commit": str(s["gt_commit"])[:8],
                "valid": ok,
            }
        )

    summary = {
        "total_generated": len(dataset),
        "eval_count": len(eval_set),
        "sanity_count": len(sanity),
        "sanity_valid_count": sum(1 for c in sanity_checks if c["valid"]),
        "per_type_counts": counts,
        "sanity_samples": sanity_checks,
    }
    (RESULTS_DIR / "historyqa_generation_report.json").write_text(
        json.dumps(summary, indent=2), encoding="utf-8"
    )
    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description="Build HistoryQA benchmark")
    parser.add_argument("--per-type", type=int, default=50)
    parser.add_argument("--sanity", type=int, default=20)
    args = parser.parse_args()
    summary = build_historyqa(per_type=args.per_type, sanity_n=args.sanity)
    print(json.dumps({k: v for k, v in summary.items() if k != "sanity_samples"}, indent=2))


if __name__ == "__main__":
    main()
