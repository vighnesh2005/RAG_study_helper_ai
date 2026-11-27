"""Stress-test VersionRAG on HistoryQA queries with all commit SHAs stripped (SHA-free natural queries)."""

from __future__ import annotations

import json
import re
from collections import defaultdict
from pathlib import Path
from typing import Dict, List

from src.config import BENCHMARK_DIR, INDEX_DIR, RESULTS_DIR, ensure_dirs
from src.eval.run_experiments import (
    bootstrap_ci,
    build_systems,
    load_jsonl,
    score_historyqa_item,
)


def strip_shas(q: Dict[str, object]) -> Dict[str, object]:
    out = dict(q)
    qt = str(q["type"])
    sym = str(q["symbol_name"])
    repo = str(q["repo"])
    path = str(q["path"])
    if qt == "version_at_commit":
        out["question"] = f"What did `{sym}` in {repo} ({path}) look like in its previous version?"
    elif qt == "version_diff":
        out["question"] = f"What changed in `{sym}` ({path}) in {repo} between recent versions?"
    elif qt == "why_changed":
        out["question"] = f"Why was `{sym}` in {repo} ({path}) changed in its recent modification?"
    else:
        # param_added_commit already has no SHA in prompt
        out["question"] = re.sub(r"\b[0-9a-f]{7,40}\b", "", str(q["question"]))
    return out


def main() -> None:
    ensure_dirs()
    hqa = load_jsonl(BENCHMARK_DIR / "historyqa_eval.jsonl")
    by_t: Dict[str, List[Dict[str, object]]] = defaultdict(list)
    for r in hqa:
        by_t[str(r["type"])].append(r)

    subset: List[Dict[str, object]] = []
    for qt in ("version_at_commit", "param_added_commit", "version_diff", "why_changed"):
        for r in by_t[qt][:20]:
            subset.append(strip_shas(r))

    systems = build_systems(INDEX_DIR, INDEX_DIR.parent / "index_no_ast")
    eval_sys = ["full_file_grep", "dense_snapshot", "bm25_only", "versionrag", "ablation_no_lineage"]

    summary: Dict[str, object] = {"n_questions": len(subset), "budget": 2000, "systems": {}}
    for sys_name in eval_sys:
        fn = systems[sys_name]
        rows = []
        for q in subset:
            resp = fn(str(q["question"]), 2000, str(q["repo"]))
            sc = score_historyqa_item(q, resp)
            rows.append(sc)
        summary["systems"][sys_name] = {
            "sym_recall": bootstrap_ci([r["sym_recall"] for r in rows]),
            "exact_version": bootstrap_ci([r["exact_version"] for r in rows]),
            "answer_correct": bootstrap_ci([r["answer_correct"] for r in rows]),
        }
        print(f"[SHA-Free @2k] {sys_name}: {summary['systems'][sys_name]}")

    (RESULTS_DIR / "nosha_summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
