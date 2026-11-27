"""Generate publication-quality matplotlib figures and markdown/LaTeX tables from saved JSON results."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Dict, List

import matplotlib.pyplot as plt

from src.config import FIGURES_DIR, INDEX_DIR, RESULTS_DIR, ensure_dirs

SYSTEM_LABELS = {
    "full_file_grep": "Full-File Grep",
    "grep_sliding_window": "Grep + Window",
    "dense_snapshot": "Dense Snapshot (HEAD)",
    "bm25_only": "BM25-Only",
    "versionrag": "VersionRAG (Ours)",
    "ablation_no_ast": "w/o AST Chunking",
    "ablation_no_router": "w/o Query Router",
    "ablation_no_lineage": "w/o Lineage",
    "ablation_no_hybrid": "w/o Hybrid (Dense)",
}


def plot_accuracy_vs_budget(summary: Dict[str, object], out_dir: Path) -> None:
    budgets = summary["budgets"]
    hqa = summary["historyqa"]
    main_systems = ["full_file_grep", "grep_sliding_window", "dense_snapshot", "bm25_only", "versionrag"]
    colors = ["#7f7f7f", "#8c564b", "#1f77b4", "#ff7f0e", "#2ca02c"]
    markers = ["s", "^", "o", "D", "*"]

    fig, axes = plt.subplots(1, 2, figsize=(11.5, 4.3))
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
            lw = 2.6 if sys_name == "versionrag" else 1.7
            ms = 9 if sys_name == "versionrag" else 6
            ax.plot(budgets, ys, label=SYSTEM_LABELS[sys_name], color=col, marker=mk, linewidth=lw, markersize=ms)
            ax.fill_between(budgets, lo, hi, color=col, alpha=0.12)
        ax.set_xscale("log")
        ax.set_xticks(budgets)
        ax.set_xticklabels([str(b) for b in budgets])
        ax.set_xlabel("Token Budget (cl100k_base)")
        ax.set_ylabel("Accuracy (%)")
        ax.set_ylim(0, 100)
        ax.grid(True, linestyle="--", alpha=0.35)
        ax.set_title(title, fontsize=10.5)
    axes[1].legend(loc="upper left", fontsize=8.5, frameon=True)
    fig.tight_layout()
    fig.savefig(out_dir / "accuracy_vs_budget.png", dpi=240)
    plt.close(fig)


def plot_by_question_type(summary: Dict[str, object], out_dir: Path) -> None:
    by_type = summary["historyqa_by_type"]
    qtypes = ["version_at_commit", "param_added_commit", "version_diff", "why_changed"]
    qlabels = ["Version @ Commit", "Param Added", "Version Diff", "Why Changed"]
    systems = ["full_file_grep", "dense_snapshot", "bm25_only", "versionrag"]
    colors = ["#7f7f7f", "#1f77b4", "#ff7f0e", "#2ca02c"]

    x = list(range(len(qtypes)))
    width = 0.19
    fig, ax = plt.subplots(figsize=(9.5, 4.3))
    for i, (sys_name, col) in enumerate(zip(systems, colors)):
        if sys_name not in by_type:
            continue
        vals = [by_type[sys_name][qt]["answer_correct"]["mean"] * 100.0 for qt in qtypes]
        pos = [xi + (i - 1.5) * width for xi in x]
        ax.bar(pos, vals, width=width, label=SYSTEM_LABELS[sys_name], color=col)
    ax.set_xticks(x)
    ax.set_xticklabels(qlabels)
    ax.set_ylabel("Answer Correctness (%) @ 2k Budget")
    ax.set_ylim(0, 105)
    ax.grid(axis="y", linestyle="--", alpha=0.35)
    ax.set_title("HistoryQA Breakdown by Question Type (2,000-Token Budget)")
    ax.legend(fontsize=8.5)
    fig.tight_layout()
    fig.savefig(out_dir / "historyqa_by_type.png", dpi=240)
    plt.close(fig)


def plot_ablations(summary: Dict[str, object], out_dir: Path) -> None:
    hqa = summary["historyqa"]
    loc = summary["localization"]
    ab_systems = ["versionrag", "ablation_no_ast", "ablation_no_hybrid", "ablation_no_lineage", "ablation_no_router"]
    labels = [SYSTEM_LABELS[s] for s in ab_systems if s in hqa]
    present = [s for s in ab_systems if s in hqa]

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
    ax.set_title("VersionRAG Ablation Study at 2,000-Token Budget")
    ax.legend(fontsize=8.5)
    fig.tight_layout()
    fig.savefig(out_dir / "ablations.png", dpi=240)
    plt.close(fig)


def plot_localization_curve(summary: Dict[str, object], out_dir: Path) -> None:
    loc = summary["localization"]
    budgets = [500, 1000, 2000, 4000]
    systems = ["full_file_grep", "grep_sliding_window", "dense_snapshot", "bm25_only", "versionrag"]
    colors = ["#7f7f7f", "#8c564b", "#1f77b4", "#ff7f0e", "#2ca02c"]
    markers = ["s", "^", "o", "D", "*"]

    fig, ax = plt.subplots(figsize=(6.8, 4.2))
    for s, col, mk in zip(systems, colors, markers):
        if s not in loc:
            continue
        ys = [loc[s][str(b)]["sym_recall"]["mean"] * 100.0 for b in budgets]
        ax.plot(budgets, ys, label=SYSTEM_LABELS[s], color=col, marker=mk, linewidth=2.4 if s == "versionrag" else 1.6)
    ax.set_xscale("log")
    ax.set_xticks(budgets)
    ax.set_xticklabels([str(b) for b in budgets])
    ax.set_xlabel("Token Budget")
    ax.set_ylabel("Symbol Localization Recall (%)")
    ax.set_ylim(0, 100)
    ax.grid(True, linestyle="--", alpha=0.35)
    ax.set_title("Bug-Commit Function Localization Recall vs. Token Budget")
    ax.legend(fontsize=8.5)
    fig.tight_layout()
    fig.savefig(out_dir / "localization_vs_budget.png", dpi=240)
    plt.close(fig)


def write_markdown_report(summary: Dict[str, object], index_report: Dict[str, object], out_path: Path) -> None:
    hqa = summary["historyqa"]
    loc = summary["localization"]
    lines: List[str] = []
    lines.append("# VersionRAG Experimental Results\n")
    if index_report:
        gs = index_report.get("global_stats", {})
        lines.append("## Index Summary\n")
        lines.append(
            f"- Repos: {', '.join(gs.get('repos', []))} | Commits scanned: {gs.get('commits_scanned')} | "
            f"Occurrences: {gs.get('total_chunk_occurrences')} | Unique embedded chunks: {gs.get('unique_chunks_embedded')} | "
            f"Dedup ratio: {gs.get('dedup_ratio', 0)*100:.2f}% | Index size: {gs.get('index_size_mb')} MB | "
            f"Embed time: {gs.get('embed_time_sec')} s\n"
        )

    lines.append("\n## HistoryQA & Localization @ 2,000-Token Budget (Mean [95% Bootstrap CI])\n")
    lines.append(
        "| System | HQA Recall (%) | HQA MRR | Exact-Version (%) | Answer Correct (%) | Avg Tokens | Latency (ms) | Loc Recall (%) | Loc MRR |"
    )
    lines.append("| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |")

    order = [
        "full_file_grep",
        "grep_sliding_window",
        "dense_snapshot",
        "bm25_only",
        "versionrag",
        "ablation_no_ast",
        "ablation_no_hybrid",
        "ablation_no_lineage",
        "ablation_no_router",
    ]
    for s in order:
        if s not in hqa:
            continue
        r = hqa[s]["2000"]
        lr = loc[s]["2000"]
        lines.append(
            f"| {SYSTEM_LABELS.get(s, s)} "
            f"| {r['sym_recall']['mean']*100:.1f} "
            f"| {r['mrr']['mean']:.3f} "
            f"| {r['exact_version']['mean']*100:.1f} [{r['exact_version']['ci_low']*100:.1f}, {r['exact_version']['ci_high']*100:.1f}] "
            f"| {r['answer_correct']['mean']*100:.1f} [{r['answer_correct']['ci_low']*100:.1f}, {r['answer_correct']['ci_high']*100:.1f}] "
            f"| {r['tokens_used']['mean']:.0f} "
            f"| {r['latency_ms']['mean']:.1f} "
            f"| {lr['sym_recall']['mean']*100:.1f} "
            f"| {lr['mrr']['mean']:.3f} |"
        )

    lines.append("\n## Accuracy vs. Token Budget (HistoryQA Answer Correctness %)\n")
    budgets = summary["budgets"]
    lines.append("| System | " + " | ".join(f"{b} tok" for b in budgets) + " |")
    lines.append("| --- | " + " | ".join(["---:"] * len(budgets)) + " |")
    for s in ["full_file_grep", "grep_sliding_window", "dense_snapshot", "bm25_only", "versionrag"]:
        if s not in hqa:
            continue
        vals = " | ".join(f"{hqa[s][str(b)]['answer_correct']['mean']*100:.1f}" for b in budgets)
        lines.append(f"| {SYSTEM_LABELS.get(s, s)} | {vals} |")

    lines.append("\n## Figures\n")
    for fname in ("accuracy_vs_budget.png", "historyqa_by_type.png", "ablations.png", "localization_vs_budget.png"):
        lines.append(f"![{fname}](figures/{fname})\n")

    out_path.write_text("\n".join(lines), encoding="utf-8")


def main() -> None:
    ensure_dirs()
    summary = json.loads((RESULTS_DIR / "experiment_summary.json").read_text(encoding="utf-8"))
    idx_rep_path = INDEX_DIR / "index_report.json"
    index_report = json.loads(idx_rep_path.read_text(encoding="utf-8")) if idx_rep_path.exists() else {}

    plot_accuracy_vs_budget(summary, FIGURES_DIR)
    plot_by_question_type(summary, FIGURES_DIR)
    plot_ablations(summary, FIGURES_DIR)
    plot_localization_curve(summary, FIGURES_DIR)
    write_markdown_report(summary, index_report, RESULTS_DIR / "RESULTS.md")
    print(f"Saved figures and {RESULTS_DIR / 'RESULTS.md'}")


if __name__ == "__main__":
    main()
