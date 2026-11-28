"""Generate publication-quality matplotlib figures and markdown summary from all saved ChronoGraphRAG JSON results."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Dict, List

import matplotlib.pyplot as plt

from src.config import FIGURES_DIR, INDEX_DIR, RESULTS_DIR, ensure_dirs

SYSTEM_LABELS = {
    "full_file_grep": "Full-File Grep",
    "grep_sliding_window": "Grep + Window",
    "repo_map_pagerank": "Repo-Map (PageRank)",
    "dense_snapshot": "Dense Snapshot (HEAD)",
    "bm25_only": "BM25-Only",
    "versionrag": "VersionRAG (Flat)",
    "versionrag_flat": "VersionRAG (Flat)",
    "chrono_graph_only": "ChronoGraph (Flat Graph)",
    "chrono_flat_graph": "ChronoGraph (Flat Graph)",
    "chrono_msmarco": "ChronoGraph (+MS-MARCO)",
    "chronograph_no_rerank": "ChronoGraph (Flat Graph)",
    "chronograph_msmarco": "ChronoGraph (+MS-MARCO)",
    "chronographrag": "ChronoGraphRAG (Ours)",
    "ablation_no_ast": "w/o AST Chunking",
    "ablation_no_router": "w/o Query Router",
    "ablation_no_lineage": "w/o Lineage",
    "ablation_no_hybrid": "w/o Hybrid (Dense)",
}


def plot_accuracy_vs_budget(base_sum: Dict, chrono_sum: Dict, out_dir: Path) -> None:
    budgets = base_sum["budgets"]
    hqa = dict(base_sum["historyqa"])
    if chrono_sum and "historyqa" in chrono_sum:
        hqa.update(chrono_sum["historyqa"])

    main_systems = ["full_file_grep", "grep_sliding_window", "dense_snapshot", "bm25_only", "versionrag", "chronographrag"]
    colors = ["#7f7f7f", "#8c564b", "#1f77b4", "#ff7f0e", "#2ca02c", "#d62728"]
    markers = ["s", "^", "o", "D", "P", "*"]

    fig, axes = plt.subplots(1, 2, figsize=(11.8, 4.4))
    for metric, ax, title in [
        ("exact_version", axes[0], "HistoryQA: Exact-Version Accuracy vs. Token Budget"),
        ("answer_correct", axes[1], "HistoryQA: Answer Correctness vs. Token Budget"),
    ]:
        for sys_name, col, mk in zip(main_systems, colors, markers):
            if sys_name not in hqa:
                continue
            ys = [hqa[sys_name][str(b)][metric]["mean"] * 100.0 for b in budgets]
            lo = [hqa[sys_name][str(b)][metric]["ci_low"] * 100.0 for b in budgets]
            hi = [hqa[sys_name][str(b)][metric]["ci_high"] * 100.0 for b in budgets]
            lw = 2.7 if sys_name == "chronographrag" else (2.0 if sys_name == "versionrag" else 1.5)
            ms = 9 if sys_name == "chronographrag" else 6
            ax.plot(budgets, ys, label=SYSTEM_LABELS[sys_name], color=col, marker=mk, linewidth=lw, markersize=ms)
            ax.fill_between(budgets, lo, hi, color=col, alpha=0.11)
        ax.set_xscale("log")
        ax.set_xticks(budgets)
        ax.set_xticklabels([str(b) for b in budgets])
        ax.set_xlabel("Token Budget (cl100k_base)")
        ax.set_ylabel("Accuracy (%)")
        ax.set_ylim(0, 103)
        ax.grid(True, linestyle="--", alpha=0.35)
        ax.set_title(title, fontsize=10.5)
    axes[1].legend(loc="center right", fontsize=8.0, frameon=True)
    fig.tight_layout()
    fig.savefig(out_dir / "accuracy_vs_budget.png", dpi=240)
    plt.close(fig)


def plot_by_question_type(base_sum: Dict, chrono_sum: Dict, out_dir: Path) -> None:
    by_type = dict(base_sum["historyqa_by_type"])
    if chrono_sum and "historyqa_by_type_2k" in chrono_sum:
        by_type["chronographrag"] = chrono_sum["historyqa_by_type_2k"]

    qtypes = ["version_at_commit", "param_added_commit", "version_diff", "why_changed"]
    qlabels = ["Version @ Commit", "Param Added", "Version Diff", "Why Changed"]
    systems = ["full_file_grep", "dense_snapshot", "bm25_only", "versionrag", "chronographrag"]
    colors = ["#7f7f7f", "#1f77b4", "#ff7f0e", "#2ca02c", "#d62728"]

    x = list(range(len(qtypes)))
    width = 0.16
    fig, ax = plt.subplots(figsize=(9.8, 4.3))
    for i, (sys_name, col) in enumerate(zip(systems, colors)):
        if sys_name not in by_type:
            continue
        vals = [by_type[sys_name][qt]["answer_correct"]["mean"] * 100.0 for qt in qtypes]
        pos = [xi + (i - 2.0) * width for xi in x]
        ax.bar(pos, vals, width=width, label=SYSTEM_LABELS[sys_name], color=col)
    ax.set_xticks(x)
    ax.set_xticklabels(qlabels)
    ax.set_ylabel("Answer Correctness (%) @ 2k Budget")
    ax.set_ylim(0, 108)
    ax.grid(axis="y", linestyle="--", alpha=0.35)
    ax.set_title("HistoryQA Breakdown by Question Type (2,000-Token Budget)")
    ax.legend(fontsize=8.2, ncol=2)
    fig.tight_layout()
    fig.savefig(out_dir / "historyqa_by_type.png", dpi=240)
    plt.close(fig)


def plot_ablations(base_sum: Dict, out_dir: Path) -> None:
    hqa = base_sum["historyqa"]
    loc = base_sum["localization"]
    ab_systems = ["versionrag", "ablation_no_ast", "ablation_no_hybrid", "ablation_no_lineage", "ablation_no_router"]
    present = [s for s in ab_systems if s in hqa]
    labels = [SYSTEM_LABELS[s] for s in present]

    exact_vals = [hqa[s]["2000"]["exact_version"]["mean"] * 100.0 for s in present]
    ans_vals = [hqa[s]["2000"]["answer_correct"]["mean"] * 100.0 for s in present]
    loc_vals = [loc[s]["2000"]["sym_recall"]["mean"] * 100.0 for s in present]

    x = list(range(len(present)))
    w = 0.25
    fig, ax = plt.subplots(figsize=(9.5, 4.3))
    ax.bar([xi - w for xi in x], exact_vals, width=w, label="HistoryQA Exact-Version (%)", color="#2ca02c")
    ax.bar(x, ans_vals, width=w, label="HistoryQA Answer Correct (%)", color="#1f77b4")
    ax.bar([xi + w for xi in x], loc_vals, width=w, label="Localization Recall@2k (%)", color="#ff7f0e")
    ax.set_xticks(x)
    ax.set_xticklabels(labels, rotation=12, ha="right")
    ax.set_ylabel("Score (%)")
    ax.set_ylim(0, 105)
    ax.grid(axis="y", linestyle="--", alpha=0.35)
    ax.set_title("Core Indexing & Routing Ablation Study (2,000-Token Budget)")
    ax.legend(fontsize=8.5)
    fig.tight_layout()
    fig.savefig(out_dir / "ablations.png", dpi=240)
    plt.close(fig)


def plot_coupling_and_swebench(chrono_sum: Dict, swe_sum: Dict, out_dir: Path) -> None:
    fig, axes = plt.subplots(1, 2, figsize=(11.8, 4.3))

    # Left: Multi-Function Coupling @2k & @4k
    if chrono_sum and "coupling" in chrono_sum:
        cpl = chrono_sum["coupling"]
        sys_order = ["full_file_grep", "repo_map_pagerank", "dense_snapshot", "versionrag_flat", "chrono_flat_graph", "chrono_graph_only", "chronographrag"]
        present = [s for s in sys_order if s in cpl]
        x = list(range(len(present)))
        w = 0.35
        y2 = [cpl[s]["2000"]["cluster_recall"]["mean"] * 100.0 for s in present]
        y4 = [cpl[s]["4000"]["cluster_recall"]["mean"] * 100.0 for s in present]
        axes[0].bar([xi - w / 2 for xi in x], y2, width=w, label="@ 2,000 tokens", color="#1f77b4")
        axes[0].bar([xi + w / 2 for xi in x], y4, width=w, label="@ 4,000 tokens", color="#d62728")
        axes[0].set_xticks(x)
        axes[0].set_xticklabels([SYSTEM_LABELS[s] for s in present], rotation=18, ha="right", fontsize=8)
        axes[0].set_ylabel("Coupled-Cluster Recall (%)")
        axes[0].set_ylim(0, 95)
        axes[0].grid(axis="y", linestyle="--", alpha=0.35)
        axes[0].set_title("Multi-Function Agent Coupling (N=50)")
        axes[0].legend(fontsize=8.2)

    # Right: SWE-bench Lite Localization @2k
    if swe_sum and "systems" in swe_sum:
        ss = swe_sum["systems"]
        sys_order = ["full_file_grep", "grep_sliding_window", "repo_map_pagerank", "dense_snapshot", "versionrag_flat", "chronograph_no_rerank", "chronographrag"]
        present = [s for s in sys_order if s in ss]
        x = list(range(len(present)))
        w = 0.35
        f2 = [ss[s]["2000"]["file_recall"]["mean"] * 100.0 for s in present]
        s2 = [ss[s]["2000"]["sym_recall"]["mean"] * 100.0 for s in present]
        axes[1].bar([xi - w / 2 for xi in x], f2, width=w, label="File Recall @ 2k", color="#2ca02c")
        axes[1].bar([xi + w / 2 for xi in x], s2, width=w, label="Symbol Recall @ 2k", color="#ff7f0e")
        axes[1].set_xticks(x)
        axes[1].set_xticklabels([SYSTEM_LABELS.get(s, s) for s in present], rotation=18, ha="right", fontsize=8)
        axes[1].set_ylabel("Recall (%)")
        axes[1].set_ylim(0, 95)
        axes[1].grid(axis="y", linestyle="--", alpha=0.35)
        axes[1].set_title(f"SWE-bench Lite Localization (N={swe_sum.get('n_instances', 30)})")
        axes[1].legend(fontsize=8.2)

    fig.tight_layout()
    fig.savefig(out_dir / "coupling_and_swebench.png", dpi=240)
    plt.close(fig)


def plot_localization_curve(base_sum: Dict, chrono_sum: Dict, out_dir: Path) -> None:
    loc = dict(base_sum["localization"])
    if chrono_sum and "localization" in chrono_sum:
        for k, v in chrono_sum["localization"].items():
            loc[k] = v

    budgets = [500, 1000, 2000, 4000]
    systems = ["full_file_grep", "grep_sliding_window", "repo_map_pagerank", "dense_snapshot", "versionrag", "chronographrag"]
    colors = ["#7f7f7f", "#8c564b", "#9467bd", "#1f77b4", "#2ca02c", "#d62728"]
    markers = ["s", "^", "v", "o", "P", "*"]

    fig, ax = plt.subplots(figsize=(7.2, 4.3))
    for s, col, mk in zip(systems, colors, markers):
        if s not in loc:
            continue
        ys = [loc[s][str(b)]["sym_recall"]["mean"] * 100.0 for b in budgets]
        ax.plot(budgets, ys, label=SYSTEM_LABELS[s], color=col, marker=mk, linewidth=2.5 if s == "chronographrag" else 1.6)
    ax.set_xscale("log")
    ax.set_xticks(budgets)
    ax.set_xticklabels([str(b) for b in budgets])
    ax.set_xlabel("Token Budget")
    ax.set_ylabel("Symbol Localization Recall (%)")
    ax.set_ylim(0, 75)
    ax.grid(True, linestyle="--", alpha=0.35)
    ax.set_title("Bug-Commit Function Localization Recall vs. Token Budget")
    ax.legend(fontsize=8.0, loc="upper left")
    fig.tight_layout()
    fig.savefig(out_dir / "localization_vs_budget.png", dpi=240)
    plt.close(fig)


def write_markdown_report(
    base_sum: Dict,
    chrono_sum: Dict,
    swe_sum: Dict,
    llm_sums: List[Dict],
    index_report: Dict,
    out_path: Path,
) -> None:
    lines: List[str] = ["# ChronoGraphRAG Experimental Results\n"]
    if index_report:
        gs = index_report.get("global_stats", {})
        lines.append("## Index & 4-Axis Graph Summary\n")
        lines.append(
            f"- Repos: {', '.join(gs.get('repos', []))} | Commits: {gs.get('commits_scanned')} | "
            f"Occurrences: {gs.get('total_chunk_occurrences')} | Unique chunks: {gs.get('unique_chunks_embedded')} "
            f"(dedup {gs.get('dedup_ratio', 0)*100:.2f}%) | Size: {gs.get('index_size_mb')} MB\n"
        )

    hqa = dict(base_sum["historyqa"])
    if chrono_sum and "historyqa" in chrono_sum:
        hqa.update(chrono_sum["historyqa"])
    loc = dict(base_sum["localization"])
    if chrono_sum and "localization" in chrono_sum:
        loc.update(chrono_sum["localization"])

    lines.append("\n## HistoryQA & Bug Localization @ 2,000-Token Budget\n")
    lines.append("| System | HQA Recall (%) | HQA Prec (%) | HQA F1 (%) | Exact-Ver (%) [95% CI] | Answer Correct (%) [95% CI] | Loc Rec (%) | Loc Prec (%) | Loc F1 (%) | Loc MRR |")
    lines.append("| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |")
    for s in ["full_file_grep", "grep_sliding_window", "dense_snapshot", "bm25_only", "versionrag", "chronographrag"]:
        if s not in hqa:
            continue
        r = hqa[s]["2000"]
        lr = loc.get(s, loc.get("versionrag_flat", {}))["2000"]
        hp = r.get("sym_precision", {}).get("mean", 0.0) * 100.0
        hf = r.get("sym_f1", {}).get("mean", 0.0) * 100.0
        lp = lr.get("sym_precision", {}).get("mean", 0.0) * 100.0
        lf = lr.get("sym_f1", {}).get("mean", 0.0) * 100.0
        lines.append(
            f"| {SYSTEM_LABELS.get(s, s)} | {r['sym_recall']['mean']*100:.1f} | {hp:.1f} | {hf:.1f} | "
            f"{r['exact_version']['mean']*100:.1f} [{r['exact_version']['ci_low']*100:.1f}, {r['exact_version']['ci_high']*100:.1f}] | "
            f"{r['answer_correct']['mean']*100:.1f} [{r['answer_correct']['ci_low']*100:.1f}, {r['answer_correct']['ci_high']*100:.1f}] | "
            f"{lr['sym_recall']['mean']*100:.1f} | {lp:.1f} | {lf:.1f} | {lr['mrr']['mean']:.3f} |"
        )

    if chrono_sum and "coupling" in chrono_sum:
        lines.append("\n## Multi-Function Agent Coupling (N=50) & Hot-Chunk Cache\n")
        lines.append("| System | Cluster Rec @2k (%) | Cluster Prec @2k (%) | Cluster F1 @2k (%) | Full Hit @2k (%) | Cluster Rec @4k (%) | Token Savings @2k (%) |")
        lines.append("| --- | ---: | ---: | ---: | ---: | ---: | ---: |")
        for s in ["full_file_grep", "repo_map_pagerank", "dense_snapshot", "versionrag_flat", "chrono_flat_graph", "chrono_msmarco", "chrono_graph_only", "chronographrag"]:
            if s not in chrono_sum["coupling"]:
                continue
            c2 = chrono_sum["coupling"][s]["2000"]
            c4 = chrono_sum["coupling"][s]["4000"]
            cp = c2.get("cluster_precision", {}).get("mean", 0.0) * 100.0
            cf = c2.get("cluster_f1", {}).get("mean", 0.0) * 100.0
            lines.append(
                f"| {SYSTEM_LABELS.get(s, s)} | {c2['cluster_recall']['mean']*100:.1f} | {cp:.1f} | {cf:.1f} | "
                f"{c2['full_cluster_hit']['mean']*100:.1f} | {c4['cluster_recall']['mean']*100:.1f} | {c2['token_savings_pct']['mean']*100:.1f} |"
            )
        hc = chrono_sum.get("hot_cache", {})
        if hc:
            lines.append(
                f"\n- **Hot-Chunk Cache**: cold `{hc['cold_latency_ms']['mean']:.1f} ms` -> warm `{hc['warm_latency_ms']['mean']:.2f} ms` "
                f"(**{hc['speedup_x']}x** speedup), hit rate `{hc['overall_hit_rate']*100:.2f}%`, tokens saved `{hc['tokens_saved']:,}` / `{hc['full_file_equiv_tokens']:,}` (**{hc['token_savings_pct']}%**).\n"
            )

    if swe_sum and "systems" in swe_sum:
        lines.append(f"\n## SWE-bench Lite Localization (N={swe_sum.get('n_instances', 30)})\n")
        lines.append("| System | File Rec @2k (%) | File Prec @2k (%) | Sym Rec @2k (%) | Sym Prec @2k (%) | Sym F1 @2k (%) | File Rec @4k (%) | Sym Rec @4k (%) |")
        lines.append("| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |")
        for s, bd in swe_sum["systems"].items():
            b2 = bd["2000"]
            b4 = bd["4000"]
            fp = b2.get("file_precision", {}).get("mean", 0.0) * 100.0
            sp = b2.get("sym_precision", {}).get("mean", 0.0) * 100.0
            sf = b2.get("sym_f1", {}).get("mean", 0.0) * 100.0
            lines.append(
                f"| {SYSTEM_LABELS.get(s, s)} | {b2['file_recall']['mean']*100:.1f} | {fp:.1f} | {b2['sym_recall']['mean']*100:.1f} | {sp:.1f} | {sf:.1f} | "
                f"{b4['file_recall']['mean']*100:.1f} | {b4['sym_recall']['mean']*100:.1f} |"
            )

    for llm_sum in llm_sums:
        if llm_sum and "systems" in llm_sum:
            lines.append(f"\n## End-to-End Local LLM Eval ({llm_sum.get('model')}, N={llm_sum.get('n_questions')})\n")
            lines.append("| System | Deterministic Answer (%) | LLM-Judge (%) | Avg Tokens Sent |")
            lines.append("| --- | ---: | ---: | ---: |")
            for s, metrics in llm_sum["systems"].items():
                lines.append(
                    f"| {SYSTEM_LABELS.get(s, s)} | {metrics['det_correct']['mean']*100:.1f} | {metrics['judge_correct']['mean']*100:.1f} | {metrics['tokens_sent']['mean']:.0f} |"
                )

    lines.append("\n## Figures\n")
    for fname in ("accuracy_vs_budget.png", "historyqa_by_type.png", "ablations.png", "localization_vs_budget.png", "coupling_and_swebench.png"):
        lines.append(f"![{fname}](figures/{fname})\n")

    out_path.write_text("\n".join(lines), encoding="utf-8")


def main() -> None:
    ensure_dirs()
    base_sum = json.loads((RESULTS_DIR / "experiment_summary.json").read_text(encoding="utf-8"))
    chrono_p = RESULTS_DIR / "chronograph_summary.json"
    chrono_sum = json.loads(chrono_p.read_text(encoding="utf-8")) if chrono_p.exists() else {}
    swe_p = RESULTS_DIR / "swebench_lite_summary.json"
    swe_sum = json.loads(swe_p.read_text(encoding="utf-8")) if swe_p.exists() else {}
    llm_sums = []
    for lp in (
        RESULTS_DIR / "llm_eval_gemma3_4b_summary.json",
        RESULTS_DIR / "llm_eval_summary.json",
        RESULTS_DIR / "llm_eval_qwen25coder3b_summary.json",
    ):
        if lp.exists():
            llm_sums.append(json.loads(lp.read_text(encoding="utf-8")))
    idx_reembed = INDEX_DIR / "reembed_report.json"
    idx_rep_p = idx_reembed if idx_reembed.exists() else (INDEX_DIR / "index_report.json")
    index_report = json.loads(idx_rep_p.read_text(encoding="utf-8")) if idx_rep_p.exists() else {}

    plot_accuracy_vs_budget(base_sum, chrono_sum, FIGURES_DIR)
    plot_by_question_type(base_sum, chrono_sum, FIGURES_DIR)
    plot_ablations(base_sum, FIGURES_DIR)
    plot_localization_curve(base_sum, chrono_sum, FIGURES_DIR)
    plot_coupling_and_swebench(chrono_sum, swe_sum, FIGURES_DIR)
    write_markdown_report(base_sum, chrono_sum, swe_sum, llm_sums, index_report, RESULTS_DIR / "RESULTS.md")
    print(f"Updated figures and {RESULTS_DIR / 'RESULTS.md'}")


if __name__ == "__main__":
    main()
