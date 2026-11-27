# VersionRAG-4D: Agentic 4D-GraphRAG, Dual-State & Hot-Cache Plan

## Goal
Build **4D-GraphRAG**, a drop-in MCP retrieval layer for coding agents (**Antigravity, Codex, Claude Code, Cursor**) with **hierarchical + relational + temporal 4D indexing**, **two isolated repository states (`WORKING_TREE` vs `COMMITTED_HISTORY`)**, and a **hot-chunk frequency cache** for sub-millisecond multi-turn agent access.

---

## 1. Dual-State Architecture (`WORKING_TREE` vs. `COMMITTED_HISTORY`)
Strictly separates live uncommitted edits from immutable committed repository history:
- **State 1 — `WORKING_TREE` (Current Uncommitted Changes)**:
  - Detects modified, staged, and untracked `.py` files via `git status --porcelain` (fast, <20ms).
  - Parses only dirty files live with `tree-sitter-python` into an isolated `working_chunks` SQLite table + in-memory delta vectors/tokens (never pollutes immutable commit `lineage`).
  - Supports querying live edits (`state="working"`) and diffing uncommitted changes against `HEAD` (`mode="diff_working"`).
- **State 2 — `COMMITTED_HISTORY` (Immutable Committed Repo Index)**:
  - Holds `HEAD` and the last `N=200` committed snapshots in `chunks`, `chunk_occurrences`, `lineage`, and the 4D Graph (`graph_nodes`, `graph_edges`).
  - Supports `state="committed"` and seamless merging in `state="auto"` (overlaying `WORKING_TREE` chunks onto `HEAD` when files are dirty so agents never see stale `HEAD` lines for files they are actively editing).

---

## 2. Hot-Chunk Frequency & LRU Cache (`src/graph/hot_cache.py`)
- **Two-tier cache** for frequently accessed code chunks & query plans:
  1. **In-memory LRU cache** (configurable capacity, e.g., 2,048 chunks + 512 packed responses) eliminating repeated SQLite/FAISS/`git show` latency across multi-turn agent loops.
  2. **Persistent SQLite frequency table** (`chunk_access_stats(content_hash, access_count, last_accessed)`): promotes high-frequency core symbols into warm memory on startup and exposes cache telemetry (`hits`, `misses`, `hit_rate`, `warm_latency_ms` vs `cold_latency_ms`).

---

## 3. The 4D Graph Model (`src/graph/graph_builder.py` — 3,056 Nodes, 26,162 Edges)
- **D1–D2 Spatial Hierarchy (`CONTAINS`, 3,051 edges)**: `Repo → Package → Module → Class (skeleton) → Method / Function` (replaces bloated full-class blobs with compact skeletons + targeted child methods).
- **D3 Relational AST (`6,925 CALLS`, `592 IMPORTS`, `198 INHERITS` + PageRank)**: enables callers/callees/base-class traversal before editing.
- **D4 Temporal Git (`8,112 EVOLVES_TO`, `6,930 CO_CHANGED_WITH`, `354 RENAMED_FROM`)**: tracks commit evolution, diff-first packing, earliest parameter introductions, and historical co-change coupling.

---

## 4. Four Drop-In Agentic MCP Tools (`src/retriever/mcp_server.py`)
1. `repo_outline(repo, query="", budget=800, state="auto")` — Hierarchical map + PageRank hotspots + dirty working-tree summary.
2. `search(query, budget=2000, mode="auto", repo=None, state="auto")` — 4D hybrid search + graph expansion + hot-cache acceleration.
3. `graph_neighborhood(symbol_id, depth=1, budget=1500)` — 1-hop `CALLS`, `INHERITS`, `IMPORTS`, and `CO_CHANGED_WITH` neighbors.
4. `symbol_history(symbol_id, limit=5, budget=1500)` — Chronological `EVOLVES_TO` diffs + working-tree delta if dirty.

Includes ready-to-paste Antigravity / Codex MCP configuration in `README.md`.

---

## 5. Verification & Benchmarks (~18–20 min total)
1. **Dual-State & Hot-Cache Unit Tests**:
   - Create temporary uncommitted edits in a test repo clone, verify `WORKING_TREE` isolation from `COMMITTED_HISTORY`, verify `diff_working`, and measure cold vs. warm cache latency + hit rate.
2. **HistoryQA (`N=180`) + SHA-Free (`N=80`)**: Compare `Baselines → Flat VersionRAG → 4D-GraphRAG` (checking `param_added_commit` & `version_diff` gains).
3. **Bug-Commit Localization (`N=50`)**: Isolate `4D-GraphRAG (no reranker)` vs `4D-GraphRAG (+ Cross-Encoder)` + ablations (`w/o D3 Relational`, `w/o D4 Co-Change`, `w/o Hierarchical Pruning`).
4. **Multi-Function Agent Coupling Benchmark (`N=40–50`)**: Multi-function commits (2–5 coupled symbols) measuring **Coupled-Symbol Recall@B** and **Tokens Saved vs. Full-File Agent Reads**.
5. **End-to-End Local LLM (`qwen3:4b`, `N=16`)** without the `8500`-char context truncation, plus updated figures, `RESULTS.md`, `README.md`, and `paper/main.pdf`.
