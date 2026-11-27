# ChronoGraphRAG: Complete Master Plan & Current Project Inventory

**Project Name**: **ChronoGraphRAG** — *Hierarchical, Relational, Temporal, and Dual-State Code Retrieval for Token-Efficient Coding Agents*

---

## Part A: What Is Already Built & Verified Today
1. **Core Indexer (`src/indexer/`)**:
   - `ast_chunker.py`: `tree-sitter-python` parser (`function`, `method`, `class`+docstring, `module`) + sliding-window baseline + `tiktoken` (`cl100k_base`) token counter + clean signature parameter extractor.
   - `git_indexer.py`: Incremental chronological commit walker (`git cat-file --batch`), normalized SHA-256 content-hash deduplication, SQLite `lineage` table + `git log -M` & Jaccard move tracking, `FAISS IndexFlatIP` (`all-MiniLM-L6-v2`) + `BM25Okapi`.
   - Indexed 5 permissive OSS Python repos (`click`, `flask`, `httpx`, `requests`, `rich`; **955 commits**):
     - **AST Index**: `14,824` occurrences → `8,933` unique chunks (`39.74%` dedup, `73.08 MB`, `101.06s` embed).
     - **No-AST Sliding Window Index**: `40,892` occurrences → `32,104` unique chunks (`21.49%` dedup, `173.43 MB`, `683.69s` embed).
2. **Router, Retriever & Initial MCP (`src/router/`, `src/retriever/`)**:
   - `query_router.py`: Rule-based classifier (`CURRENT` / `HISTORICAL` / `DIFF`) + commit SHA, date, and symbol hint extraction.
   - `search.py`: Hybrid FAISS + BM25 (RRF) + SQLite `lineage` expansion + `difflib` diffs + $\pm 3$ line context + strict `tiktoken` budget packing (`search(query, budget=2000, mode="auto")`).
   - `mcp_server.py`: Working CLI and MCP JSON-RPC stdio server (`tools/list`, `tools/call`).
3. **4-Axis Graph Prototype (`src/graph/`)**:
   - `graph_builder.py`: Already built and run (`3,056` nodes, `26,162` edges in `1.05s`):
     - Hierarchy (`CONTAINS`: `3,051`), Dependency (`CALLS`: `6,925`, `IMPORTS`: `592`, `INHERITS`: `198`), Commit Time (`EVOLVES_TO`: `8,112`, `CO_CHANGED_WITH`: `6,930`, `RENAMED_FROM`: `354`) + PageRank.
   - `graph_retriever.py`: Drafted (hierarchical pruning, cross-encoder reranker, graph propagation, earliest-param-intro walk, diff-first packing) — ready to upgrade with Dual-State & Hot-Cache tomorrow.
4. **Disk-Cached LLM Client (`src/llm.py`)**:
   - SQLite response cache (`data/llm_cache.sqlite`), supports OpenCode Zen, Anthropic, and local Ollama (`qwen3:4b` with `num_ctx=4096`, `json_mode`).
5. **Benchmarks & Saved Results (`data/benchmarks/`, `results/` — separate from `analysis/results/`)**:
   - **HistoryQA (`N=180` eval + `20` sanity)**: `80.6%` exact-version / `75.6%` answer @ 2k (`93.9%` / `91.1%` @ 8k) vs `0.0%–1.7%` exact-version baselines.
   - **SHA-Free Stress Test (`N=80` @ 2k)**: `61.3%` exact-version / `57.5%` answer vs `0.0%–2.5%` baselines.
   - **Bug-Commit Localization (`N=50`)**: `36.0%` recall / `0.303` MRR @ 2k; `54.0%` recall / `0.338` MRR @ 4k.
   - **End-to-End Local LLM (`qwen3:4b`, `N=16` @ 2k)**: `50.0%` det / `56.3%` LLM-judged vs `0.0%` / `6.3%` baselines.
   - **Paper & Packaging**: `paper/main.tex` → 6-page `paper/main.pdf` (verified Related Work citations, 4 matplotlib figures), `README.md`, `Makefile`, `run_all.py`, `tests/smoke_test.py`.

---

## Part B: Tomorrow's Execution Plan (~20 min) — Completing ChronoGraphRAG
1. **Hot-Chunk Frequency & LRU Cache (`src/graph/hot_cache.py`)**:
   - In-memory LRU + persistent SQLite frequency table (`chunk_access_stats(content_hash, access_count, last_accessed)`).
   - Caches hot AST chunks, git blob context slices, and query results; pre-warms top symbols; logs `hit_rate` and cold vs. warm latency.
2. **Dual-State Architecture (`WORKING_TREE` vs. `COMMITTED_HISTORY`)**:
   - **State 1 (`WORKING_TREE`)**: Live detection of dirty/untracked `.py` files (`git status --porcelain`), parsed with `tree-sitter-python` into `working_chunks` without mutating commit `lineage`. Supports `state="working"` and `mode="diff_working"` (uncommitted edits vs. `HEAD`).
   - **State 2 (`COMMITTED_HISTORY`)**: Immutable committed snapshots & 4D graph (`HEAD` + `N=200` commits). `state="auto"` overlays live working-tree chunks on top of `HEAD` for modified files.
3. **4-Tool Agentic MCP Server (`src/retriever/mcp_server.py`)**:
   - `repo_outline(repo, query="", budget=800, state="auto")`
   - `search(query, budget=2000, mode="auto", repo=None, state="auto")`
   - `graph_neighborhood(symbol_id, depth=1, budget=1500)`
   - `symbol_history(symbol_id, limit=5, budget=1500)`
   - Add Antigravity / Codex / Claude Code MCP JSON setup instructions to `README.md`.
4. **Verification & New Experiments**:
   - Unit tests for Dual-State isolation (`WORKING_TREE` vs `COMMITTED_HISTORY`, `diff_working`) + Hot-Cache hit-rate/speedup.
   - **Multi-Function Agent Coupling Benchmark (`N=40–50`)**: commits touching 2–5 coupled symbols measuring **Coupled-Symbol Recall@B** and **Tokens Saved vs. Full-File Reads**.
   - **Clean Graph-vs-Reranker Ablations** on Localization (`ChronoGraphRAG no-reranker` vs `ChronoGraphRAG + Cross-Encoder`, `w/o Dependency Edges`, `w/o Co-Change Temporal Edges`, `w/o Hierarchical Pruning`).
   - Re-run `HistoryQA` (`N=180`), `SHA-Free` (`N=80`), and un-truncated `qwen3:4b` (`N=16`) with `ChronoGraphRAG`.
5. **Final Polish**:
   - Regenerate plots + `results/RESULTS.md`, update `README.md` and `paper/main.tex` under the **ChronoGraphRAG** title, and recompile `paper/main.pdf`.
