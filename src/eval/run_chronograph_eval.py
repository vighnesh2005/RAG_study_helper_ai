"""Phase 4 Upgrade: Evaluate ChronoGraphRAG, Repo-Map baseline, Graph-vs-Reranker ablations, Coupling, and Hot-Cache."""

from __future__ import annotations

import json
import time
from collections import defaultdict
from pathlib import Path
from typing import Callable, Dict, List

from src.config import BENCHMARK_DIR, INDEX_DIR, RESULTS_DIR, TOKEN_BUDGETS, ensure_dirs
from src.eval.baselines import FullFileGrepBaseline
from src.eval.repo_map_baseline import RepoMapBaseline
from src.eval.run_experiments import (
    _f1_score,
    bootstrap_ci,
    load_jsonl,
    score_historyqa_item,
    score_localization_item,
)
from src.eval.run_nosha_eval import strip_shas
from src.graph.graph_retriever import ChronoGraphRetriever
from src.retriever.search import VersionRAGRetriever


def score_coupling_item(q: Dict[str, object], resp_dict: Dict[str, object]) -> Dict[str, float]:
    items = resp_dict.get("items", [])
    gt_sids = set(q["gt_symbol_ids"])  # type: ignore[arg-type]
    gt_paths = set(q["gt_paths"])  # type: ignore[arg-type]
    matched = set()
    sym_hit_items = 0
    file_hit_items = 0
    for it in items:
        in_gt_path = it["path"] in gt_paths
        if in_gt_path:
            file_hit_items += 1
        it_matched = False
        if it["symbol_id"] in gt_sids:
            matched.add(it["symbol_id"])
            it_matched = True
        elif in_gt_path:
            for gs in gt_sids:
                short = gs.split("::")[-1].split(".")[-1]
                if short in str(it["text"]):
                    matched.add(gs)
                    it_matched = True
        if it_matched:
            sym_hit_items += 1
    cluster_recall = len(matched) / max(1, len(gt_sids))
    cluster_precision = (sym_hit_items / len(items)) if items else 0.0
    cluster_f1 = _f1_score(cluster_precision, cluster_recall)
    file_precision = (file_hit_items / len(items)) if items else 0.0
    full_hit = 1.0 if len(matched) == len(gt_sids) else 0.0
    tok_used = int(resp_dict.get("tokens_used", 0))
    gt_full = max(tok_used, int(q.get("gt_full_files_tokens", tok_used)))
    return {
        "cluster_recall": cluster_recall,
        "cluster_precision": cluster_precision,
        "cluster_f1": cluster_f1,
        "file_precision": file_precision,
        "full_cluster_hit": full_hit,
        "tokens_used": float(tok_used),
        "gt_full_tokens": float(gt_full),
        "token_savings_pct": max(0.0, (gt_full - tok_used) / max(1, gt_full)),
    }


def main() -> None:
    ensure_dirs()
    t0 = time.perf_counter()

    hqa = load_jsonl(BENCHMARK_DIR / "historyqa_eval.jsonl")
    loc = load_jsonl(BENCHMARK_DIR / "localization.jsonl")
    cpl = load_jsonl(BENCHMARK_DIR / "coupling.jsonl")

    by_t: Dict[str, List[Dict[str, object]]] = defaultdict(list)
    for r in hqa:
        by_t[str(r["type"])].append(r)
    nosha = [strip_shas(r) for qt in ("version_at_commit", "param_added_commit", "version_diff", "why_changed") for r in by_t[qt][:20]]

    # Load shared models once (ChronoGraphRAG defaults to Two-Stage Hier + 4D Graph, without English MS-MARCO)
    chrono = ChronoGraphRetriever(index_dir=INDEX_DIR, use_cache=False, use_dual_state=False)
    emb = chrono._get_embedder()
    rerank = chrono._get_reranker()

    full_file = FullFileGrepBaseline(index_dir=INDEX_DIR)
    repo_map = RepoMapBaseline(index_dir=INDEX_DIR)
    dense_head = VersionRAGRetriever(index_dir=INDEX_DIR, use_router=False, use_lineage=False, retrieval_mode="dense", shared_embedder=emb)
    vrag_flat = VersionRAGRetriever(index_dir=INDEX_DIR, use_router=True, use_lineage=True, retrieval_mode="hybrid", shared_embedder=emb)

    chrono_no_two_stage = ChronoGraphRetriever(index_dir=INDEX_DIR, use_reranker=False, use_two_stage_hier=False, use_cache=False, use_dual_state=False, shared_embedder=emb, shared_reranker=rerank)
    chrono_msmarco = ChronoGraphRetriever(index_dir=INDEX_DIR, use_reranker=True, use_two_stage_hier=True, use_cache=False, use_dual_state=False, shared_embedder=emb, shared_reranker=rerank)
    chrono_no_deps = ChronoGraphRetriever(index_dir=INDEX_DIR, use_dependency_edges=False, use_cache=False, use_dual_state=False, shared_embedder=emb, shared_reranker=rerank)
    chrono_no_temp = ChronoGraphRetriever(index_dir=INDEX_DIR, use_temporal_4d=False, use_cache=False, use_dual_state=False, shared_embedder=emb, shared_reranker=rerank)
    chrono_no_hier = ChronoGraphRetriever(index_dir=INDEX_DIR, use_hierarchical_pruning=False, use_two_stage_hier=False, use_cache=False, use_dual_state=False, shared_embedder=emb, shared_reranker=rerank)

    summary: Dict[str, object] = {
        "historyqa": {},
        "historyqa_by_type_2k": {},
        "nosha_2k": {},
        "localization": {},
        "coupling": {},
        "hot_cache": {},
    }

    # 1. HistoryQA across all 5 budgets for ChronoGraphRAG
    summary["historyqa"]["chronographrag"] = {}
    for b in TOKEN_BUDGETS:
        rows = [score_historyqa_item(q, chrono.search(str(q["question"]), budget=b, repo=str(q["repo"]), state="committed").to_dict()) for q in hqa]
        summary["historyqa"]["chronographrag"][str(b)] = {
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
            for qt in ("version_at_commit", "param_added_commit", "version_diff", "why_changed"):
                sub = [r for r in rows if r["type"] == qt]
                summary["historyqa_by_type_2k"][qt] = {
                    "exact_version": bootstrap_ci([r["exact_version"] for r in sub]),
                    "answer_correct": bootstrap_ci([r["answer_correct"] for r in sub]),
                    "mrr": bootstrap_ci([r["mrr"] for r in sub]),
                }
        print(f"[Chrono HQA @{b}] exact={summary['historyqa']['chronographrag'][str(b)]['exact_version']['mean']:.3f} ans={summary['historyqa']['chronographrag'][str(b)]['answer_correct']['mean']:.3f}", flush=True)

    # 2. SHA-Free @2k for ChronoGraphRAG & VersionRAG
    nosha_rows = [score_historyqa_item(q, chrono.search(str(q["question"]), budget=2000, repo=str(q["repo"]), state="committed").to_dict()) for q in nosha]
    nosha_vrag = [score_historyqa_item(q, vrag_flat.search(str(q["question"]), budget=2000, repo=str(q["repo"])).to_dict()) for q in nosha]
    summary["nosha_2k"]["chronographrag"] = {
        "sym_recall": bootstrap_ci([r["sym_recall"] for r in nosha_rows]),
        "sym_precision": bootstrap_ci([r["sym_precision"] for r in nosha_rows]),
        "sym_f1": bootstrap_ci([r["sym_f1"] for r in nosha_rows]),
        "exact_version": bootstrap_ci([r["exact_version"] for r in nosha_rows]),
        "ver_precision": bootstrap_ci([r["ver_precision"] for r in nosha_rows]),
        "answer_correct": bootstrap_ci([r["answer_correct"] for r in nosha_rows]),
    }
    summary["nosha_2k"]["versionrag_flat"] = {
        "sym_recall": bootstrap_ci([r["sym_recall"] for r in nosha_vrag]),
        "sym_precision": bootstrap_ci([r["sym_precision"] for r in nosha_vrag]),
        "sym_f1": bootstrap_ci([r["sym_f1"] for r in nosha_vrag]),
        "exact_version": bootstrap_ci([r["exact_version"] for r in nosha_vrag]),
        "ver_precision": bootstrap_ci([r["ver_precision"] for r in nosha_vrag]),
        "answer_correct": bootstrap_ci([r["answer_correct"] for r in nosha_vrag]),
    }
    print(f"[Chrono SHA-Free @2k] {summary['nosha_2k']['chronographrag']}", flush=True)

    # 3. Localization with clean Two-Stage Hier vs Flat-Graph vs MS-MARCO separation
    loc_systems: Dict[str, Callable[[str, int, str], Dict[str, object]]] = {
        "repo_map_pagerank": lambda q, b, r: repo_map.search(q, budget=b, repo=r).to_dict(),
        "dense_snapshot": lambda q, b, r: dense_head.search(q, budget=b, mode="CURRENT", repo=r).to_dict(),
        "versionrag_flat": lambda q, b, r: vrag_flat.search(q, budget=b, mode="CURRENT", repo=r).to_dict(),
        "chrono_flat_graph": lambda q, b, r: chrono_no_two_stage.search(q, budget=b, mode="CURRENT", repo=r, state="committed").to_dict(),
        "chrono_msmarco": lambda q, b, r: chrono_msmarco.search(q, budget=b, mode="CURRENT", repo=r, state="committed").to_dict(),
        "chrono_no_deps": lambda q, b, r: chrono_no_deps.search(q, budget=b, mode="CURRENT", repo=r, state="committed").to_dict(),
        "chrono_no_temporal": lambda q, b, r: chrono_no_temp.search(q, budget=b, mode="CURRENT", repo=r, state="committed").to_dict(),
        "chrono_no_hier": lambda q, b, r: chrono_no_hier.search(q, budget=b, mode="CURRENT", repo=r, state="committed").to_dict(),
        "chronographrag": lambda q, b, r: chrono.search(q, budget=b, mode="CURRENT", repo=r, state="committed").to_dict(),
    }
    for sname, fn in loc_systems.items():
        summary["localization"][sname] = {}
        for b in (500, 1000, 2000, 4000):
            rows = [score_localization_item(q, fn(str(q["question"]), b, str(q["repo"]))) for q in loc]
            summary["localization"][sname][str(b)] = {
                "sym_recall": bootstrap_ci([r["sym_recall"] for r in rows]),
                "sym_precision": bootstrap_ci([r["sym_precision"] for r in rows]),
                "sym_f1": bootstrap_ci([r["sym_f1"] for r in rows]),
                "mrr": bootstrap_ci([r["mrr"] for r in rows]),
                "file_recall": bootstrap_ci([r["file_recall"] for r in rows]),
                "file_precision": bootstrap_ci([r["file_precision"] for r in rows]),
                "tokens_used": bootstrap_ci([float(r["tokens_used"]) for r in rows]),
            }
        l2 = summary["localization"][sname]["2000"]
        print(f"[Loc @2k] {sname}: sym_rec={l2['sym_recall']['mean']:.3f} sym_prec={l2['sym_precision']['mean']:.3f} f1={l2['sym_f1']['mean']:.3f} mrr={l2['mrr']['mean']:.3f} file={l2['file_recall']['mean']:.3f}", flush=True)

    # 4. Multi-Function Agent Coupling Benchmark @ 2000 & 4000
    cpl_systems: Dict[str, Callable[[str, int, str], Dict[str, object]]] = {
        "full_file_grep": lambda q, b, r: full_file.search(q, budget=b, repo=r).to_dict(),
        "repo_map_pagerank": lambda q, b, r: repo_map.search(q, budget=b, repo=r).to_dict(),
        "dense_snapshot": lambda q, b, r: dense_head.search(q, budget=b, mode="CURRENT", repo=r).to_dict(),
        "versionrag_flat": lambda q, b, r: vrag_flat.search(q, budget=b, mode="CURRENT", repo=r).to_dict(),
        "chrono_flat_graph": lambda q, b, r: chrono_no_two_stage.search(q, budget=b, mode="CURRENT", repo=r, state="committed").to_dict(),
        "chrono_msmarco": lambda q, b, r: chrono_msmarco.search(q, budget=b, mode="CURRENT", repo=r, state="committed").to_dict(),
        "chronographrag": lambda q, b, r: chrono.search(q, budget=b, mode="CURRENT", repo=r, state="committed").to_dict(),
    }
    for sname, fn in cpl_systems.items():
        summary["coupling"][sname] = {}
        for b in (2000, 4000):
            rows = [score_coupling_item(q, fn(str(q["question"]), b, str(q["repo"]))) for q in cpl]
            summary["coupling"][sname][str(b)] = {
                "cluster_recall": bootstrap_ci([r["cluster_recall"] for r in rows]),
                "cluster_precision": bootstrap_ci([r["cluster_precision"] for r in rows]),
                "cluster_f1": bootstrap_ci([r["cluster_f1"] for r in rows]),
                "file_precision": bootstrap_ci([r["file_precision"] for r in rows]),
                "full_cluster_hit": bootstrap_ci([r["full_cluster_hit"] for r in rows]),
                "tokens_used": bootstrap_ci([r["tokens_used"] for r in rows]),
                "gt_full_tokens": bootstrap_ci([r["gt_full_tokens"] for r in rows]),
                "token_savings_pct": bootstrap_ci([r["token_savings_pct"] for r in rows]),
            }
        c2 = summary["coupling"][sname]["2000"]
        print(f"[Coupling @2k] {sname}: cluster_rec={c2['cluster_recall']['mean']:.3f} full_hit={c2['full_cluster_hit']['mean']:.3f} save={c2['token_savings_pct']['mean']*100:.1f}%", flush=True)

    # 5. Hot-Chunk Cache multi-turn agent latency benchmark (20 queries x 3 turns)
    cached_chrono = ChronoGraphRetriever(index_dir=INDEX_DIR, use_cache=True, use_dual_state=True, shared_embedder=emb, shared_reranker=rerank)
    cold_lat = []
    warm_lat = []
    for q in hqa[:20]:
        r_cold = cached_chrono.search(str(q["question"]), budget=2000, repo=str(q["repo"]))
        cold_lat.append(r_cold.latency_ms)
    for _ in range(2):
        for q in hqa[:20]:
            r_warm = cached_chrono.search(str(q["question"]), budget=2000, repo=str(q["repo"]))
            warm_lat.append(r_warm.latency_ms)
    c_stats = cached_chrono.session_stats()["cache"]
    summary["hot_cache"] = {
        "cold_latency_ms": bootstrap_ci(cold_lat),
        "warm_latency_ms": bootstrap_ci(warm_lat),
        "speedup_x": round(sum(cold_lat) / max(0.01, sum(warm_lat) / 2.0), 2),
        **c_stats,
    }
    print(f"[HotCache] cold={summary['hot_cache']['cold_latency_ms']['mean']:.1f}ms warm={summary['hot_cache']['warm_latency_ms']['mean']:.2f}ms hit_rate={c_stats['overall_hit_rate']}", flush=True)

    summary["elapsed_sec"] = round(time.perf_counter() - t0, 2)
    (RESULTS_DIR / "chronograph_summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    print(f"Done in {summary['elapsed_sec']}s -> results/chronograph_summary.json")


if __name__ == "__main__":
    main()
