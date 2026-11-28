# ChronoGraphRAG: Hierarchical, Relational, Temporal, and Dual-State Code Retrieval for Token-Efficient Coding Agents

**ChronoGraphRAG** is a CPU-friendly, MCP-enabled retrieval layer built for coding agents (**Antigravity, Codex, Claude Code, Cursor**). It models Python codebases across four orthogonal axes:
1. **Hierarchy (`D1–D2`)**: `Repo → Package → Module → Class (skeleton + docstring) → Method / Function` via `tree-sitter-python`.
2. **Dependencies (`D3`)**: AST-extracted `CALLS`, `INHERITS`, and `IMPORTS` edges + PageRank centrality.
3. **Commit Time (`D4`)**: Normalized SHA-256 content-hash deduplication, SQLite `lineage` (`EVOLVES_TO`, `RENAMED_FROM`), and historical `CO_CHANGED_WITH` commit coupling.
4. **Dual State (`WORKING_TREE` vs. `COMMITTED_HISTORY`)**: Strictly isolates live uncommitted edits (`git status --porcelain`) from immutable committed git history, backed by a two-tier **Hot-Chunk LRU & SQLite Frequency Cache**.

All experimental artifacts live cleanly in [`results/`](results/) (kept separate from `analysis/results/`).

---

## Attach to Antigravity / Codex / Claude Code (6-Tool MCP Server)
Add this server to your MCP client config (e.g., `mcp_config.json` / `.codex/config.toml`):
```json
{
  "mcpServers": {
    "chronographrag": {
      "command": "D:/project-collage/home_work_helper/backend/venv/Scripts/python.exe",
      "args": ["-m", "src.retriever.mcp_server", "--mcp"],
      "cwd": "D:/project-collage/home_work_helper"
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

### 1. AST Index Deduplication & 4-Axis Graph (5 Repos, 955 Commits)
- **AST Index**: `14,824` occurrences → `8,933` unique embedded chunks (`39.74%` dedup), `73.08 MB`, `101.06s` embed time.
- **No-AST Sliding Window**: `40,892` occurrences → `32,104` unique embedded chunks (`21.49%` dedup), `173.43 MB`, `683.69s` embed time (**3.6× more chunks**).
- **4-Axis Graph (`1.05s` build)**: `3,056` nodes and `26,162` edges (`3,051` `CONTAINS`, `6,925` `CALLS`, `592` `IMPORTS`, `198` `INHERITS`, `8,112` `EVOLVES_TO`, `6,930` `CO_CHANGED_WITH`, `354` `RENAMED_FROM`).

### 2. HistoryQA (`N=180` eval, `20` sanity), SHA-Free (`N=80`), & Bug Localization (`N=50`) @ 2,000 Tokens
| System | HQA Exact-Ver (%) | HQA Answer (%) | SHA-Free Exact (%) | SHA-Free Ans (%) | Loc Sym Recall (%) | Loc MRR |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Full-File Grep | 0.0 | 8.9 | 0.0 | 10.0 | 24.0 | 0.240 |
| Grep + Window | 0.0 | 11.7 | — | — | 28.0 | 0.162 |
| Repo-Map (PageRank) | — | — | — | — | 36.0 | 0.194 |
| Dense Snapshot (HEAD) | 1.7 | 11.7 | 2.5 | 11.3 | 34.0 | 0.206 |
| BM25-Only | 1.7 | 16.1 | 1.3 | 15.0 | 36.0 | 0.282 |
| VersionRAG (Flat) | 80.6 | 75.6 | 61.3 | 57.5 | 36.0 | 0.303 |
| **ChronoGraphRAG (Ours)** | **91.1 [86.7, 95.0]** | **93.3 [89.4, 96.7]** | **73.8 [63.8, 83.8]** | **72.5 [62.5, 82.5]** | **48.0 [34.0, 62.0]** | **0.360** |

*ChronoGraphRAG HistoryQA scaling across budgets*: **81.7%** (`500` tok) → **88.9%** (`1k`) → **93.3%** (`2k`) → **96.1%** (`4k`) → **96.7%** (`8k`).

### 3. Multi-Function Agent Coupling (`N=50`) & Hot-Chunk Cache
| System | Cluster Recall @2k (%) | Full-Cluster Hit @2k (%) | Cluster Recall @4k (%) | Full-Cluster Hit @4k (%) | Token Savings @2k (%) |
| --- | ---: | ---: | ---: | ---: | ---: |
| Full-File Grep | 33.6 | 30.0 | 33.6 | 30.0 | 66.1 |
| Repo-Map (PageRank) | 45.7 | 18.0 | 62.6 | 32.0 | 66.2 |
| Dense Snapshot | 46.5 | 26.0 | 54.9 | 34.0 | 68.3 |
| VersionRAG (Flat) | 62.2 | 34.0 | 68.7 | 42.0 | 67.5 |
| ChronoGraph (No Rerank) | 65.6 | 38.0 | **75.8** | **56.0** | 66.9 |
| **ChronoGraphRAG (Ours)** | **67.5** | **42.0** | 75.4 | **56.0** | 66.7 |

- **Hot-Chunk Cache** (`20` queries × `3` turns): cold **`2,018.2 ms`** → warm **`42.2 ms`** (**`47.84×` speedup**), `47.47%` overall hit rate, **`859,368` tokens saved** out of `977,364` full-file equivalent tokens (**`87.93%` token savings**).

### 4. External Benchmark: `SWE-bench Lite` Localization (`N=30` across `requests`, `flask`, `seaborn`, `pylint`, `pytest`)
| System | File Recall @2k (%) | Sym Recall @2k (%) | File Recall @4k (%) | Sym Recall @4k (%) |
| --- | ---: | ---: | ---: | ---: |
| Full-File Grep | 20.0 | 20.0 | 20.0 | 20.0 |
| Grep + Window | 33.3 | 16.7 | 46.7 | 36.7 |
| Repo-Map (PageRank) | 66.7 | 26.7 | 76.7 | 36.7 |
| Dense Snapshot (HEAD) | 66.7 | 46.7 | 70.0 | 50.0 |
| BM25-Only | 43.3 | 40.0 | 53.3 | 50.0 |
| VersionRAG (Flat) | 63.3 | 43.3 | 70.0 | **56.7** |
| **ChronoGraph (No Rerank)** | **70.0** | **50.0** | **80.0** | **56.7** |
| ChronoGraphRAG (+ MS-MARCO) | 56.7 | 36.7 | **80.0** | 53.3 |

*(Note: Adding an English web-search cross-encoder `ms-marco-MiniLM-L-12-v2` helped short commit-subject localization but degraded long GitHub issue tracebacks, where pure 4-axis graph expansion led at `70.0%` file / `50.0%` symbol recall @ 2k.)*

### 5. End-to-End Local LLM Evaluation (`qwen3:4b` via Ollama, `N=16` @ 2,000 Tokens)
| System | Deterministic Answer (%) [95% CI] | LLM-Judge (%) [95% CI] | Avg Tokens Sent |
| --- | ---: | ---: | ---: |
| Full-File Grep | 0.0 [0.0, 0.0] | 6.3 [0.0, 18.8] | 1,964 |
| Dense Snapshot (HEAD) | 0.0 [0.0, 0.0] | 0.0 [0.0, 0.0] | 1,883 |
| **ChronoGraphRAG (Ours)** | **50.0 [25.0, 75.0]** | **56.3 [31.3, 81.3]** | 1,979 |

---

## One-Command Reproduction
```bash
backend/venv/Scripts/python.exe run_all.py
# Additional ChronoGraphRAG, Coupling, SWE-bench Lite, and Dual-State suites:
backend/venv/Scripts/python.exe -m tests.test_dual_state_and_cache
backend/venv/Scripts/python.exe -m tests.smoke_test
backend/venv/Scripts/python.exe -m src.eval.run_chronograph_eval
backend/venv/Scripts/python.exe -m src.eval.run_swebench_lite
backend/venv/Scripts/python.exe -m src.eval.run_llm_eval --provider ollama --model qwen3:4b --per-type 4 --budget 2000
backend/venv/Scripts/python.exe -m src.eval.generate_figures_and_tables
```
