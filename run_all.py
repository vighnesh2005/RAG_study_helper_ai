"""One-command end-to-end VersionRAG pipeline runner."""

from __future__ import annotations

import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def run_step(label: str, cmd: list[str]) -> None:
    print(f"\n=== {label} ===")
    t0 = time.perf_counter()
    subprocess.run(cmd, cwd=ROOT, check=True)
    print(f"--- {label} finished in {time.perf_counter() - t0:.2f}s ---")


def main() -> None:
    py = sys.executable
    repos = ["click", "flask", "httpx", "requests", "rich"]
    run_step("1. Build AST ChronoGraphRAG Index (5 repos x 200 commits)", [py, "-m", "src.indexer.cli", "--repos", *repos, "--commits", "200"])
    run_step("2. Build No-AST Ablation Index", [py, "-m", "src.indexer.cli", "--repos", *repos, "--commits", "200", "--no-ast", "--index-dir", "data/index_no_ast"])
    run_step("3. Generate HistoryQA Benchmark (~200 Qs)", [py, "-m", "src.eval.build_historyqa", "--per-type", "50", "--sanity", "20"])
    run_step("4. Generate Localization & Coupling Benchmarks", [py, "-m", "src.eval.build_localization", "--n", "50"])
    run_step("5. Generate Multi-Function Coupling Benchmark", [py, "-m", "src.eval.build_coupling_bench", "--n", "50"])
    run_step("6. Run Baseline & Ablation Evaluations", [py, "-m", "src.eval.run_experiments"])
    run_step("7. Run Full ChronoGraphRAG, Coupling & Cache Suite", [py, "-m", "src.eval.run_chronograph_eval"])
    run_step("8. Run SHA-Free Stress Test", [py, "-m", "src.eval.run_nosha_eval"])
    run_step("9. Generate Figures & Results Markdown", [py, "-m", "src.eval.generate_figures_and_tables"])
    print("\nAll pipeline stages completed! See results/RESULTS.md and paper/GenAI_IIITDM2026.tex")


if __name__ == "__main__":
    main()
