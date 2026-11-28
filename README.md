# ChronoGraphRAG: Hierarchical, Relational, Temporal, and Dual-State Code Retrieval for Token-Efficient Coding Agents

**ChronoGraphRAG** is a CPU-friendly, MCP-enabled retrieval layer built for coding agents (**Antigravity, Codex, Claude Code, Cursor**). It models Python codebases across four orthogonal axes:
1. **Hierarchy (`D1–D2`)**: `Repo → Package → Module → Class (skeleton + docstring) → Method / Function` via `tree-sitter-python`.
2. **Dependencies (`D3`)**: AST-extracted `CALLS`, `INHERITS`, and `IMPORTS` edges + PageRank centrality.
3. **Commit Time (`D4`)**: Normalized SHA-256 content-hash deduplication, SQLite `lineage` (`EVOLVES_TO`, `RENAMED_FROM`), and historical `CO_CHANGED_WITH` commit coupling.
4. **Dual State (`WORKING_TREE` vs. `COMMITTED_HISTORY`)**: Strictly isolates live uncommitted edits (`git status --porcelain`) from immutable committed git history, backed by a two-tier **Hot-Chunk LRU & SQLite Frequency Cache**.

All experimental artifacts live in [`results/`](results/) and the compiled IEEE/ACM report is in [`paper/GenAI_IIITDM2026.pdf`](paper/GenAI_IIITDM2026.pdf).

---

## Quick Start (Fresh Clone)

### 1. Environment Setup (Python 3.10+)
```bash
git clone https://github.com/vighnesh2005/GenAI-Project.git
cd GenAI-Project

python -m venv .venv
# Windows PowerShell:
.venv\Scripts\Activate.ps1
# Linux / macOS:
# source .venv/bin/activate

pip install -r requirements.txt
```

### 2. Verify Installation & Run Smoke Tests
```bash
# Self-contained unit test for Dual-State isolation & Hot-Chunk Cache (no prior index needed):
python -m tests.test_dual_state_and_cache

# End-to-end search + 6-tool MCP server test (auto-builds a quick click demo index on first run):
python -m tests.smoke_test
```

### 3. Attach to Antigravity / Codex / Claude Code (6-Tool MCP Server)
Add this server to your MCP client config (e.g., `mcp_config.json` / `.codex/config.toml`):
```json
{
  "mcpServers": {
    "chronographrag": {
      "command": "python",
      "args": ["-m", "src.retriever.mcp_server", "--mcp"],
      "cwd": "/path/to/GenAI-Project"
    }
  }
}
```
### Exposed Agentic MCP Tools
1. `repo_outline(repo, query="", budget=800, state="auto")` — Coarse-to-fine D1–D2 skeleton + PageRank hotspots + dirty working-tree files.
2. `search(query, budget=2000, mode="auto", repo=None, state="auto")` — 4-axis retrieval (`CURRENT`, `HISTORICAL`, `DIFF`, `DIFF_WORKING`) with hot-cache acceleration and exact line ranges.
3. `graph_neighborhood(symbol_id, budget=1500)` — 1-hop `CALLS`, `INHERITS`, `CONTAINS`, and `CO_CHANGED_WITH` neighbors.
4. `impact_analysis(symbol_id, budget=1500)` — Blast-radius analysis (reverse callers, subclasses, historically co-changed functions) before editing.
5. `symbol_history(symbol_id, limit=5, budget=1500)` — Chronological `EVOLVES_TO` diffs and commit rationale.
6. `session_stats()` — Live Hot-Chunk Cache hit rate, cumulative token savings vs. full-file reads, and `WORKING_TREE` dirty files.

---

## Key Verified Results

### 1. AST Index Deduplication & 4-Axis Graph (5 Repos, 955 Commits, `jina-embeddings-v2-base-code`)
- **AST Index**: `14,824` occurrences → `8,933` unique embedded chunks (`39.74%` dedup), `82.37 MB`, `129.25s` embed time.
- **No-AST Sliding Window**: `40,892` occurrences → `32,104` unique embedded chunks (`21.49%` dedup), `173.43 MB`, `856.67s` embed time (**3.6× more chunks, 6.6× slower embedding**).
- **4-Axis Graph (`1.05s` build)**: `3,056` nodes and `26,162` edges (`3,051` `CONTAINS`, `6,925` `CALLS`, `592` `IMPORTS`, `198` `INHERITS`, `8,112` `EVOLVES_TO`, `6,930` `CO_CHANGED_WITH`, `354` `RENAMED_FROM`).

### 2. HistoryQA (`N=180` eval, `20` sanity), SHA-Free (`N=80`), & Bug Localization (`N=50`) @ 2,000 Tokens
| System | HQA Rec / Prec / F1 (%) | HQA Exact-Ver (%) | HQA Answer (%) | SHA-Free Exact / Ans (%) | Loc Sym Rec (%) | Loc MRR |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Full-File Grep | 77.2 / 76.1 / 76.4 | 0.0 | 8.9 | 0.0 / — | 24.0 | 0.240 |
| Grep + Window | 79.4 / 43.4 / 53.4 | 0.0 | 11.7 | — | 28.0 | 0.162 |
| Repo-Map (PageRank) | — | — | — | — | 36.0 | 0.194 |
| Dense Snapshot (HEAD) | 65.6 / 23.8 / 32.4 | 1.7 | 11.7 | — | 34.0 | 0.206 |
| BM25-Only | 83.3 / 36.5 / 47.9 | 1.7 | 16.1 | — | 36.0 | 0.282 |
| VersionRAG (Flat) | **96.7** / 68.4 / **75.9** | 80.6 | 75.6 | 61.3 / 57.5 | 36.0 | **0.303** |
| **ChronoGraphRAG (Ours)** | 96.1 / 68.1 / 75.8 | **91.1 [86.7, 95.0]** | **93.3 [89.4, 96.7]** | **73.8 / 72.5** | **42.0** | 0.299 |

*ChronoGraphRAG HistoryQA scaling across budgets*: **81.7%** (`500` tok, F1 `87.3%`) → **88.9%** (`1k`, F1 `81.5%`) → **93.3%** (`2k`, F1 `75.8%`) → **96.1%** (`4k`) → **96.7%** (`8k`).

### 3. Multi-Function Agent Coupling (`N=50`) & Hot-Chunk Cache
| System | Cluster Rec @2k (%) | Cluster Prec / F1 @2k (%) | Full Hit @2k (%) | Cluster Rec @4k (%) | Token Savings @2k (%) |
| --- | ---: | ---: | ---: | ---: | ---: |
| Full-File Grep | 33.6 | 36.0 / 34.4 | 30.0 | 33.6 | 66.1 |
| Repo-Map (PageRank) | 45.7 | 11.0 / 16.5 | 18.0 | 62.6 | 66.2 |
| Dense Snapshot | 46.5 | 36.6 / 38.4 | 26.0 | 54.9 | **68.3** |
| VersionRAG (Flat) | 62.2 | **58.5 / 57.5** | 34.0 | 68.7 | 67.5 |
| ChronoGraph (Flat Graph) | 65.6 | 41.2 / 48.3 | 38.0 | 75.8 | 66.9 |
| ChronoGraph (+MS-MARCO) | 70.1 | 49.2 / 55.0 | 42.0 | **80.3** | 66.8 |
| **ChronoGraphRAG (Ours)** | **71.5** | 48.2 / 55.1 | **48.0** | 78.6 | 66.8 |

- **Hot-Chunk Cache** (`20` queries × `3` turns): cold **`1,938.7 ms`** → warm **`40.56 ms`** (**`47.79×` speedup**), `49.86%` overall hit rate, **`859,368` tokens saved** out of `977,364` full-file equivalent tokens (**`87.93%` token savings**).

### 4. External Benchmark: `SWE-bench Lite` Localization (`N=30` across `requests`, `flask`, `seaborn`, `pylint`, `pytest`)
| System | File Rec @2k (%) | Sym Rec @2k (%) | MRR @2k | File Rec @4k (%) | Sym Rec @4k (%) |
| --- | ---: | ---: | ---: | ---: | ---: |
| Full-File Grep | 20.0 | 20.0 | 0.200 | 20.0 | 20.0 |
| Grep + Window | 33.3 | 16.7 | 0.123 | 53.3 | 30.0 |
| Repo-Map (PageRank) | 66.7 | 26.7 | 0.017 | 73.3 | 30.0 |
| Dense Snapshot (HEAD) | 66.7 | 46.7 | 0.331 | 70.0 | 56.7 |
| BM25-Only | 43.3 | 40.0 | **0.339** | 53.3 | 50.0 |
| VersionRAG (Flat) | 63.3 | 43.3 | 0.297 | 70.0 | 56.7 |
| ChronoGraph (Flat Graph) | 70.0 | **50.0** | 0.280 | 80.0 | 56.7 |
| ChronoGraph (+MS-MARCO) | 56.7 | 36.7 | 0.204 | 80.0 | 53.3 |
| **ChronoGraphRAG (Ours)** | **73.3** | 46.7 | 0.308 | **83.3** | **63.3** |

*(Diversity-aware Two-Stage Hierarchical Localization + 4D Graph leads SWE-bench Lite File Recall @2k and both File & Symbol Recall @4k, outperforming the English web-search cross-encoder `ms-marco-MiniLM-L-12-v2` across every metric.)*

### 5. End-to-End Local 4 GB GPU LLM Evaluation (`N=16` @ 2,000 Tokens)
| Local SLM (Ollama) | System | Deterministic Answer (%) [95% CI] | LLM-Judge (%) [95% CI] | Avg Tokens Sent |
| --- | --- | ---: | ---: | ---: |
| **gemma4:e4b** | Full-File Grep / Dense | 0.0 / 0.0 | 0.0 / 0.0 | 1,964 / 1,883 |
| **gemma4:e4b** | **ChronoGraphRAG (Ours)** | **62.5 [37.5, 87.5]** | **62.5 [37.5, 87.5]** | 1,979 |
| **gemma3:4b** | Full-File Grep / Dense | 18.8 / 12.5 | 31.3 / 18.8 | 1,964 / 1,883 |
| **gemma3:4b** | **ChronoGraphRAG (Ours)** | **56.3 [31.3, 81.3]** | **62.5 [37.5, 87.5]** | 1,979 |
| **qwen3:4b** | Full-File Grep / Dense | 0.0 / 6.3 | 0.0 / 18.8 | 1,964 / 1,883 |
| **qwen3:4b** | **ChronoGraphRAG (Ours)** | **75.0 [50.0, 93.8]** | **50.0 [25.0, 75.0]** | 1,979 |
| **qwen2.5-coder:3b** | Full-File Grep / Dense | 0.0 / 0.0 | 0.0 / 0.0 | 1,964 / 1,883 |
| **qwen2.5-coder:3b** | **ChronoGraphRAG (Ours)** | **43.8 [18.8, 62.7]** | **31.3 [12.5, 56.3]** | 1,979 |

---

## One-Command Full Reproduction (After Cloning)
```bash
# Full end-to-end indexing (clones 5 Python repos, 955 commits), benchmarks, ablations & figures:
python run_all.py

# Individual test & benchmark suites:
python -m tests.test_dual_state_and_cache
python -m tests.smoke_test
python -m src.eval.run_swebench_lite
python -m src.eval.generate_figures_and_tables

# Optional local GPU SLM evaluations (requires Ollama with 4 GB+ VRAM):
python -m src.eval.run_llm_eval --provider ollama --model gemma4:e4b --judge-model gemma4:e4b --per-type 4 --budget 2000 --out-stem llm_eval_gemma4_e4b
```
