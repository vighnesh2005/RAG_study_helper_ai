"""Phase 4: Run all baselines and ablations across token budgets with 95% bootstrap CIs."""

from __future__ import annotations

import argparse
import json
import re
import time
from pathlib import Path
from typing import Callable, Dict, List, Tuple

import numpy as np

from src.config import (
    BENCHMARK_DIR,
    INDEX_DIR,
    RANDOM_SEED,
    RESULTS_DIR,
    TOKEN_BUDGETS,
    ensure_dirs,
)
from src.eval.baselines import FullFileGrepBaseline, GrepSlidingWindowBaseline
from src.indexer.ast_chunker import normalize_code
from src.indexer.git_indexer import tokenize_code
from src.retriever.search import VersionRAGRetriever


def load_jsonl(path: Path) -> List[Dict[str, object]]:
    rows = []
    with path.open("r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                rows.append(json.loads(line))
    return rows


def bootstrap_ci(values: List[float], n_boot: int = 1000, seed: int = RANDOM_SEED) -> Dict[str, float]:
    if not values:
        return {"mean": 0.0, "ci_low": 0.0, "ci_high": 0.0}
    arr = np.asarray(values, dtype=np.float64)
    mean = float(arr.mean())
    if len(arr) == 1:
        return {"mean": round(mean, 4), "ci_low": round(mean, 4), "ci_high": round(mean, 4)}
    rng = np.random.default_rng(seed)
    idx = rng.integers(0, len(arr), size=(n_boot, len(arr)))
    boot_means = arr[idx].mean(axis=1)
    lo, hi = np.percentile(boot_means, [2.5, 97.5])
    return {"mean": round(mean, 4), "ci_low": round(float(lo), 4), "ci_high": round(float(hi), 4)}


def _f1_score(precision: float, recall: float) -> float:
    return (2.0 * precision * recall / (precision + recall)) if (precision + recall) > 0.0 else 0.0


def _item_matches_symbol(item: Dict[str, object], q: Dict[str, object]) -> bool:
    sid = str(q.get("symbol_id", ""))
    sym = str(q.get("symbol_name", ""))
    path = str(q.get("path", ""))
    if item["symbol_id"] == sid:
        return True
    if item["path"] == path and (
        item["symbol_name"] == sym or sym.split(".")[-1] in str(item["text"])
    ):
        return True
    return False


def _item_matches_exact_version(item: Dict[str, object], q: Dict[str, object]) -> bool:
    qtype = str(q["type"])
    ihash = str(item.get("content_hash", ""))
    icommit = str(item.get("commit_sha", ""))
    gt_commit = str(q.get("gt_commit", ""))
    if qtype == "version_at_commit":
        return ihash == str(q["gt_content_hash"]) or (
            gt_commit and icommit.startswith(gt_commit[:8]) and _item_matches_symbol(item, q)
        )
    if qtype in ("param_added_commit", "why_changed"):
        return (ihash == str(q["gt_content_hash"]) and icommit.startswith(gt_commit[:8])) or (
            gt_commit and icommit.startswith(gt_commit[:8]) and _item_matches_symbol(item, q)
        )
    if qtype == "version_diff":
        has_hash = ihash in (str(q.get("gt_content_hash", "")), str(q.get("gt_old_hash", "")))
        has_diff = bool(item.get("diff_text"))
        return (has_hash and icommit.startswith(gt_commit[:8])) or (
            _item_matches_symbol(item, q) and has_diff
        )
    return False


def score_historyqa_item(q: Dict[str, object], resp_dict: Dict[str, object]) -> Dict[str, object]:
    items = resp_dict.get("items", [])
    ctx = str(resp_dict.get("context_text", ""))
    qtype = str(q["type"])

    sym_recall = 0.0
    mrr = 0.0
    exact_version = 0.0
    sym_hits = 0
    exact_hits = 0

    for rank, it in enumerate(items, start=1):
        if _item_matches_symbol(it, q):
            sym_hits += 1
            if sym_recall == 0.0:
                sym_recall = 1.0
                mrr = 1.0 / rank
        if _item_matches_exact_version(it, q):
            exact_hits += 1
            exact_version = 1.0

    sym_precision = (sym_hits / len(items)) if items else 0.0
    ver_precision = (exact_hits / len(items)) if items else 0.0
    sym_f1 = _f1_score(sym_precision, sym_recall)
    ver_f1 = _f1_score(ver_precision, exact_version)

    # Deterministic answer-level correctness from packed context returned to the coding agent
    ctx_norm = normalize_code(ctx)
    ans_correct = 0.0
    if qtype == "version_at_commit":
        gt_norm = normalize_code(str(q["gt_text"]))
        if gt_norm and gt_norm in ctx_norm:
            ans_correct = 1.0
        elif exact_version == 1.0:
            ans_correct = 1.0
        else:
            gt_toks = set(tokenize_code(gt_norm))
            ctx_toks = set(tokenize_code(ctx_norm))
            if gt_toks and (len(gt_toks & ctx_toks) / len(gt_toks)) >= 0.85 and sym_recall == 1.0:
                ans_correct = 1.0
    elif qtype == "param_added_commit":
        sha_short = str(q["gt_commit"])[:8]
        param = str(q.get("added_param", ""))
        if sha_short in ctx and param in ctx and exact_version == 1.0:
            ans_correct = 1.0
    elif qtype == "version_diff":
        gt_diff_lines = [
            ln[1:].strip()
            for ln in str(q.get("gt_diff", "")).splitlines()
            if (ln.startswith("+") or ln.startswith("-"))
            and not ln.startswith("+++")
            and not ln.startswith("---")
            and ln[1:].strip()
        ]
        if gt_diff_lines:
            hits = sum(1 for ln in gt_diff_lines if ln in ctx)
            if (hits / len(gt_diff_lines)) >= 0.60 and (
                str(q["gt_commit"])[:7] in ctx or str(q.get("gt_old_commit", ""))[:7] in ctx
            ):
                ans_correct = 1.0
    elif qtype == "why_changed":
        sha_short = str(q["gt_commit"])[:8]
        msg_toks = {t for t in tokenize_code(str(q["gt_message"])) if len(t) > 2}
        ctx_toks = set(tokenize_code(ctx))
        if sha_short in ctx and msg_toks and (len(msg_toks & ctx_toks) / len(msg_toks)) >= 0.65:
            ans_correct = 1.0

    return {
        "qid": q["qid"],
        "type": qtype,
        "repo": q["repo"],
        "sym_recall": sym_recall,
        "sym_precision": sym_precision,
        "sym_f1": sym_f1,
        "mrr": mrr,
        "exact_version": exact_version,
        "ver_precision": ver_precision,
        "ver_f1": ver_f1,
        "answer_correct": ans_correct,
        "tokens_used": int(resp_dict.get("tokens_used", 0)),
        "latency_ms": float(resp_dict.get("latency_ms", 0.0)),
        "route": resp_dict.get("route", ""),
    }


def score_localization_item(q: Dict[str, object], resp_dict: Dict[str, object]) -> Dict[str, object]:
    items = resp_dict.get("items", [])
    gt_sids = set(q["gt_symbol_ids"])  # type: ignore[arg-type]
    gt_names = {s.split(".")[-1] for s in q["gt_symbol_names"]}  # type: ignore[arg-type]
    gt_paths = set(q["gt_paths"])  # type: ignore[arg-type]

    sym_recall = 0.0
    mrr = 0.0
    file_recall = 0.0
    sym_hits = 0
    file_hits = 0
    for rank, it in enumerate(items, start=1):
        in_gt_path = it["path"] in gt_paths
        if in_gt_path:
            file_hits += 1
            if file_recall == 0.0:
                file_recall = 1.0
        matched_sym = (
            it["symbol_id"] in gt_sids
            or (in_gt_path and any(n in str(it["text"]) for n in gt_names))
        )
        if matched_sym:
            sym_hits += 1
            if sym_recall == 0.0:
                sym_recall = 1.0
                mrr = 1.0 / rank

    sym_precision = (sym_hits / len(items)) if items else 0.0
    file_precision = (file_hits / len(items)) if items else 0.0
    sym_f1 = _f1_score(sym_precision, sym_recall)

    return {
        "qid": q["qid"],
        "repo": q["repo"],
        "sym_recall": sym_recall,
        "sym_precision": sym_precision,
        "sym_f1": sym_f1,
        "mrr": mrr,
        "file_recall": file_recall,
        "file_precision": file_precision,
        "tokens_used": int(resp_dict.get("tokens_used", 0)),
        "latency_ms": float(resp_dict.get("latency_ms", 0.0)),
    }


def build_systems(
    index_dir: Path,
    no_ast_index_dir: Path,
) -> Dict[str, Callable[[str, int, str], Dict[str, object]]]:
    full_file = FullFileGrepBaseline(index_dir=index_dir)
    grep_win = GrepSlidingWindowBaseline(index_dir=index_dir)
    versionrag = VersionRAGRetriever(index_dir=index_dir, use_router=True, use_lineage=True, retrieval_mode="hybrid")
    shared_emb = versionrag._get_embedder()
    dense_head = VersionRAGRetriever(index_dir=index_dir, use_router=False, use_lineage=False, retrieval_mode="dense", shared_embedder=shared_emb)
    bm25_only = VersionRAGRetriever(index_dir=index_dir, use_router=False, use_lineage=False, retrieval_mode="bm25", shared_embedder=shared_emb)
    ab_no_router = VersionRAGRetriever(index_dir=index_dir, use_router=False, use_lineage=True, retrieval_mode="hybrid", shared_embedder=shared_emb)
    ab_no_lineage = VersionRAGRetriever(index_dir=index_dir, use_router=True, use_lineage=False, retrieval_mode="hybrid", shared_embedder=shared_emb)
    ab_no_hybrid_dense = VersionRAGRetriever(index_dir=index_dir, use_router=True, use_lineage=True, retrieval_mode="dense", shared_embedder=shared_emb)

    systems: Dict[str, Callable[[str, int, str], Dict[str, object]]] = {
        "full_file_grep": lambda q, b, r: full_file.search(q, budget=b, repo=r).to_dict(),
        "grep_sliding_window": lambda q, b, r: grep_win.search(q, budget=b, repo=r).to_dict(),
        "dense_snapshot": lambda q, b, r: dense_head.search(q, budget=b, mode="CURRENT", repo=r).to_dict(),
        "bm25_only": lambda q, b, r: bm25_only.search(q, budget=b, mode="CURRENT", repo=r).to_dict(),
        "versionrag": lambda q, b, r: versionrag.search(q, budget=b, mode="auto", repo=r).to_dict(),
        "ablation_no_router": lambda q, b, r: ab_no_router.search(q, budget=b, mode="auto", repo=r).to_dict(),
        "ablation_no_lineage": lambda q, b, r: ab_no_lineage.search(q, budget=b, mode="auto", repo=r).to_dict(),
        "ablation_no_hybrid": lambda q, b, r: ab_no_hybrid_dense.search(q, budget=b, mode="auto", repo=r).to_dict(),
    }

    if (no_ast_index_dir / "versionrag.sqlite").exists():
        ab_no_ast = VersionRAGRetriever(index_dir=no_ast_index_dir, use_router=True, use_lineage=True, retrieval_mode="hybrid", shared_embedder=shared_emb)
        systems["ablation_no_ast"] = lambda q, b, r: ab_no_ast.search(q, budget=b, mode="auto", repo=r).to_dict()

    return systems


def run_all(
    index_dir: Path = INDEX_DIR,
    no_ast_index_dir: Path = INDEX_DIR.parent / "index_no_ast",
    budgets: List[int] = TOKEN_BUDGETS,
) -> Dict[str, object]:
    ensure_dirs()
    t0 = time.perf_counter()
    hqa = load_jsonl(BENCHMARK_DIR / "historyqa_eval.jsonl")
    loc = load_jsonl(BENCHMARK_DIR / "localization.jsonl")

    systems = build_systems(index_dir, no_ast_index_dir)

    hqa_jsonl = RESULTS_DIR / "historyqa_raw.jsonl"
    loc_jsonl = RESULTS_DIR / "localization_raw.jsonl"
    summary: Dict[str, object] = {
        "budgets": budgets,
        "historyqa_n": len(hqa),
        "localization_n": len(loc),
        "historyqa": {},
        "historyqa_by_type": {},
        "localization": {},
    }

    with hqa_jsonl.open("w", encoding="utf-8") as fh_hqa:
        for sys_name, fn in systems.items():
            summary["historyqa"][sys_name] = {}
            summary["historyqa_by_type"][sys_name] = {}
            for b in budgets:
                rows = []
                for q in hqa:
                    resp = fn(str(q["question"]), b, str(q["repo"]))
                    sc = score_historyqa_item(q, resp)
                    sc["system"] = sys_name
                    sc["budget"] = b
                    rows.append(sc)
                    fh_hqa.write(json.dumps(sc) + "\n")

                summary["historyqa"][sys_name][str(b)] = {
                    "sym_recall": bootstrap_ci([r["sym_recall"] for r in rows]),
                    "sym_precision": bootstrap_ci([r["sym_precision"] for r in rows]),
                    "sym_f1": bootstrap_ci([r["sym_f1"] for r in rows]),
                    "mrr": bootstrap_ci([r["mrr"] for r in rows]),
                    "exact_version": bootstrap_ci([r["exact_version"] for r in rows]),
                    "ver_precision": bootstrap_ci([r["ver_precision"] for r in rows]),
                    "ver_f1": bootstrap_ci([r["ver_f1"] for r in rows]),
                    "answer_correct": bootstrap_ci([r["answer_correct"] for r in rows]),
                    "tokens_used": bootstrap_ci([float(r["tokens_used"]) for r in rows]),
                    "latency_ms": bootstrap_ci([float(r["latency_ms"]) for r in rows]),
                }
                if b == 2000:
                    by_t: Dict[str, Dict[str, object]] = {}
                    for qt in ("version_at_commit", "param_added_commit", "version_diff", "why_changed"):
                        sub = [r for r in rows if r["type"] == qt]
                        by_t[qt] = {
                            "n": len(sub),
                            "exact_version": bootstrap_ci([r["exact_version"] for r in sub]),
                            "answer_correct": bootstrap_ci([r["answer_correct"] for r in sub]),
                            "mrr": bootstrap_ci([r["mrr"] for r in sub]),
                        }
                    summary["historyqa_by_type"][sys_name] = by_t
            print(f"[HistoryQA] {sys_name} @2k exact_ver={summary['historyqa'][sys_name]['2000']['exact_version']['mean']:.3f} ans={summary['historyqa'][sys_name]['2000']['answer_correct']['mean']:.3f}")

    # Evaluate localization at primary budget 2000 + 4000 (and all budgets for VersionRAG vs baselines)
    with loc_jsonl.open("w", encoding="utf-8") as fh_loc:
        for sys_name, fn in systems.items():
            summary["localization"][sys_name] = {}
            for b in (500, 1000, 2000, 4000):
                rows = []
                for q in loc:
                    resp = fn(str(q["question"]), b, str(q["repo"]))
                    sc = score_localization_item(q, resp)
                    sc["system"] = sys_name
                    sc["budget"] = b
                    rows.append(sc)
                    fh_loc.write(json.dumps(sc) + "\n")
                summary["localization"][sys_name][str(b)] = {
                    "sym_recall": bootstrap_ci([r["sym_recall"] for r in rows]),
                    "sym_precision": bootstrap_ci([r["sym_precision"] for r in rows]),
                    "sym_f1": bootstrap_ci([r["sym_f1"] for r in rows]),
                    "mrr": bootstrap_ci([r["mrr"] for r in rows]),
                    "file_recall": bootstrap_ci([r["file_recall"] for r in rows]),
                    "file_precision": bootstrap_ci([r["file_precision"] for r in rows]),
                    "tokens_used": bootstrap_ci([float(r["tokens_used"]) for r in rows]),
                    "latency_ms": bootstrap_ci([float(r["latency_ms"]) for r in rows]),
                }
            print(f"[Localization] {sys_name} @2k sym_recall={summary['localization'][sys_name]['2000']['sym_recall']['mean']:.3f} mrr={summary['localization'][sys_name]['2000']['mrr']['mean']:.3f}")

    summary["elapsed_sec"] = round(time.perf_counter() - t0, 2)
    (RESULTS_DIR / "experiment_summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description="Run VersionRAG experiments")
    parser.add_argument("--index-dir", type=Path, default=INDEX_DIR)
    parser.add_argument("--no-ast-dir", type=Path, default=INDEX_DIR.parent / "index_no_ast")
    args = parser.parse_args()
    res = run_all(index_dir=args.index_dir, no_ast_index_dir=args.no_ast_dir)
    print(f"Experiments completed in {res['elapsed_sec']}s -> {RESULTS_DIR / 'experiment_summary.json'}")


if __name__ == "__main__":
    main()
