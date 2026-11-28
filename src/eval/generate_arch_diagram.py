"""Generate crisp architecture flowchart diagram for ChronoGraphRAG Methodologies section."""

from __future__ import annotations

from pathlib import Path
import matplotlib.pyplot as plt
from matplotlib.patches import FancyBboxPatch

from src.config import FIGURES_DIR, ensure_dirs


def draw_box(ax, x, y, w, h, title, subtitle, fc="#EEF4FF", ec="#2B5B84", title_color="#102A43"):
    box = FancyBboxPatch(
        (x, y), w, h,
        boxstyle="round,pad=0.015,rounding_size=0.025",
        facecolor=fc, edgecolor=ec, linewidth=1.6,
    )
    ax.add_patch(box)
    ax.text(x + w / 2, y + h * 0.64, title, ha="center", va="center", fontsize=8.8, fontweight="bold", color=title_color)
    ax.text(x + w / 2, y + h * 0.30, subtitle, ha="center", va="center", fontsize=7.2, color="#334E68")


def draw_arrow(ax, x1, y1, x2, y2, color="#334E68", rad: float = 0.0):
    ax.annotate(
        "", xy=(x2, y2), xytext=(x1, y1),
        arrowprops=dict(
            arrowstyle="-|>,head_width=0.28,head_length=0.45",
            color=color,
            lw=1.4,
            connectionstyle=f"arc3,rad={rad}",
        ),
    )


def main() -> None:
    ensure_dirs()
    fig, ax = plt.subplots(figsize=(10.5, 4.1))
    ax.set_xlim(0, 1)
    ax.set_ylim(0, 1)
    ax.axis("off")

    # Left column: Offline + Incremental Indexing
    draw_box(ax, 0.02, 0.68, 0.21, 0.24, "1. Git + AST Parser", "git cat-file --batch\ntree-sitter + SHA-256 Dedup", fc="#F0F7FF", ec="#1D4ED8")
    draw_box(ax, 0.02, 0.36, 0.21, 0.24, "2. Hybrid Index", "Code Embeddings (FAISS)\n+ BM25 + SQLite Lineage", fc="#F0F7FF", ec="#1D4ED8")
    draw_box(ax, 0.02, 0.05, 0.21, 0.24, "3. 4-Axis Code Graph", "D1-D2 HIER | D3 CALLS/IMP\nD4 EVOLVES + CO_CHANGED", fc="#FFF4E6", ec="#C05621")

    # Middle top: Query + Cache + Dual-State
    draw_box(ax, 0.29, 0.72, 0.22, 0.20, "4. Hot-Chunk Cache", "Tier-1 LRU + Tier-2 SQLite\nExact / Token Savings Log", fc="#ECFDF5", ec="#047857")
    draw_box(ax, 0.29, 0.42, 0.22, 0.22, "5. Dual-State Router", "WORKING_TREE vs HEAD\nCURRENT | HIST | DIFF | PRIOR", fc="#FEF3C7", ec="#B45309")
    draw_box(ax, 0.29, 0.08, 0.22, 0.25, "6. Working Overlay", "Uncommitted AST Diffs\nIsolated from Git Lineage", fc="#ECFDF5", ec="#047857")

    # Right-middle: Retrieval Engine
    draw_box(ax, 0.56, 0.54, 0.22, 0.36, "7. Two-Stage Hier Loc", "Stage 1: File RRF+PR+IMPORTS\nStage 2: Intra-File + 4D Graph\n(CALLS / CO_CHANGED / EVOLVES)", fc="#F5F3FF", ec="#6D28D9")
    draw_box(ax, 0.56, 0.08, 0.22, 0.36, "8. Budget Packer", "Greedy cl100k_base Packing\nUnified Diffs + Surround Lines\nClass Bloat Pruning (>220 tok)", fc="#FDF2F8", ec="#BE185D")

    # Far right: MCP + Local Agent
    draw_box(ax, 0.83, 0.28, 0.15, 0.48, "9. 6-Tool MCP &\nLocal Coding LLM", "repo_outline\nsearch\ngraph_neighborhood\nimpact_analysis\nsymbol_history\nsession_stats", fc="#1E293B", ec="#0F172A", title_color="#FFFFFF")
    # Re-color subtitle cleanly for dark box
    ax.texts[-1].set_color("#E2E8F0")

    # Arrows (routed cleanly through whitespace gutters without crossing any box text)
    draw_arrow(ax, 0.125, 0.68, 0.125, 0.60)
    draw_arrow(ax, 0.125, 0.36, 0.125, 0.29)
    draw_arrow(ax, 0.23, 0.48, 0.29, 0.52)
    # Orthogonal elbow from Box 3 -> gap below Box 5 (y=0.375) -> Box 7
    ax.plot([0.23, 0.255, 0.255, 0.535, 0.535], [0.17, 0.17, 0.375, 0.375, 0.62], color="#334E68", lw=1.4)
    draw_arrow(ax, 0.535, 0.62, 0.56, 0.62)
    draw_arrow(ax, 0.40, 0.64, 0.40, 0.72)
    draw_arrow(ax, 0.40, 0.42, 0.40, 0.33)
    draw_arrow(ax, 0.51, 0.53, 0.56, 0.70)
    draw_arrow(ax, 0.51, 0.20, 0.56, 0.26)
    draw_arrow(ax, 0.67, 0.54, 0.67, 0.44)
    draw_arrow(ax, 0.78, 0.70, 0.83, 0.58)
    draw_arrow(ax, 0.78, 0.28, 0.83, 0.45)

    fig.tight_layout()
    out_p = Path(FIGURES_DIR) / "architecture_flowchart.png"
    fig.savefig(out_p, dpi=260, bbox_inches="tight")
    plt.close(fig)
    print(f"Saved {out_p}")


if __name__ == "__main__":
    main()
