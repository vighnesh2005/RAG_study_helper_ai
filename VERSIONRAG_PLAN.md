# VersionRAG: Execution Plan & Environment Audit

## 1. Environment & Existing RAG Check
- **Existing RAG (`backend/` + `analysis/`)**:
  - `backend/venv` (Python 3.13.2) has `chromadb==1.1.0`, `faiss-cpu==1.12.0`, `sentence-transformers==5.1.1`, `tiktoken==0.11.0`, `matplotlib==3.10.7`, `scipy`, `numpy`, `torch==2.8.0`.
  - Local HF cache has `BAAI/bge-large-en-v1.5`, `sentence-transformers/all-MiniLM-L6-v2`, `cross-encoder/ms-marco-MiniLM-L-12-v2`, and `clip-ViT-B-32`.
  - Direct vector + reranker retrieval against `backend/chromadb` (`docs-text`: 3,663 docs) works locally (top score `9.13`).
  - FastAPI (`localhost:8000`) and Redis (`localhost:6379`) are not running, `backend/app/routes/query.py` lacks a `try/except` on Redis reads, and `frontend/.gitignore` has an unmerged git conflict (`both added`).
  - `analysis/` already defines the reporting layout (`tests.jsonl` -> `*.jsonl` + `summary.json` + `figures/*.png` + markdown report), which VersionRAG's evaluator will mirror.

- **LLM Backend Check (OpenCode Zen)**:
  - Endpoint verified: `https://opencode.ai/zen/v1` (OpenAI-compatible `/models` and `/chat/completions`).
  - Live `GET /zen/v1/models` returned **74 models**, including **11 free candidates**: `deepseek-v4.1-flash-free`, `mimo-v2.6-flash-free`, `big-pickle`, `iceman-free`, `beam-free`, `flint-40b-free`, `nemotron-3.5-super-vl-free`, `jev-1.13-free`, `nemotron-3.5-lightning-free`, `hy4-flash-free`, `seaglass-alpha-free`.
  - **Live test result**: All 11 free models currently return HTTP `429` (`FreeUsageLimitError`: *"Free usage limit reached. Free models work in OpenCode (https://opencode.ai); subscribe to OpenCode Go to keep going"*).
  - Config design: Support `OPENCODE_API_KEY` + configurable `MODEL_NAME` (default `deepseek-v4.1-flash-free`, OpenAI-compatible `base_url="https://opencode.ai/zen/v1"`) with disk response caching (`data/llm_cache.sqlite`) and clean fallback to deterministic/local evaluation if rate-limited (`429`). Store keys in `.env` (never commit secrets).

---

## 2. 10-Line Fast-Track Execution Plan
1. **Setup (15m)**: Install `tree-sitter`, `tree-sitter-python`, `rank_bm25`, `gitpython`, `openai` in `backend/venv`; create `src/`, `data/`, `results/`, `paper/`, `.env` (with `OPENCODE_API_KEY`, gitignored), and disk-cached LLM wrapper.
2. **Phase 1 — Indexer (45m)**: Build `src/indexer/` using `tree-sitter-python` (`function`, `method`, `class`+docstring, `module` chunks), normalized SHA256 dedup, SQLite `lineage` table across last `N=200` commits, and `git log --follow` rename tracking; test end-to-end on 1 small repo (`click`) first, then scale to 4–5 permissive OSS Python repos (`click`, `flask`, `httpx`, `requests`, `rich`).
3. **Phase 2 — Retriever & Router (45m)**: Build `src/retriever/` with FAISS dense + `rank_bm25` + Reciprocal Rank Fusion (RRF), rule-based query router (`CURRENT` / `HISTORICAL` / `DIFF`) + optional LLM fallback + lineage expansion, `tiktoken` token-budgeted packer with surrounding context & line ranges, and Python API + CLI/MCP-style tool `search(query, budget=2000, mode="auto")`.
4. **Phase 3A — HistoryQA Benchmark (45m)**: Auto-generate ~200 stratified questions from git history across 4 types (`version_at_commit`, `param_added_commit`, `version_diff`, `why_changed`) with ground truth; split 20 for manual sanity check and log verification accuracy.
5. **Phase 3B — Localization Benchmark (30m)**: Build deterministic function-level localization benchmark from real bugfix commits (commit/issue description -> gold modified functions).
6. **Phase 4 — Baselines & Ablations (60m)**: Evaluate at equal budgets (`500, 1000, 2000, 4000, 8000` tokens) with fixed seeds and 95% bootstrap CIs:
   - Baselines: (1) Full-file grep read, (2) Grep + sliding line windows, (3) Dense-only HEAD snapshot, (4) BM25-only, (5) VersionRAG (ours).
   - Ablations: `-AST` (line chunking), `-router`, `-lineage`, `-hybrid` (dense-only / BM25-only).
7. **Evaluation & Plots (20m)**: Save raw `results/*.jsonl`, `results/summary.json`, markdown comparison table, and matplotlib plots (accuracy vs. token budget curves, Recall@k / MRR / Exact-Version Accuracy, token savings, ablation bars).
8. **LLM Answer Eval (15m, gated on free quota)**: Run cached OpenCode free-model (`deepseek-v4.1-flash-free`) answer generation/judging on the primary budget; if `429 FreeUsageLimitError` persists, report deterministic + extractive scores cleanly without fabricating LLM results.
9. **Phase 5 — Paper & Reproducibility (45m)**: Draft `paper/main.tex` (arXiv-style, 6–8 pp., strictly empirical numbers from `results/`, `TODO` citation placeholders for unverified related work) and compile PDF via `pdflatex`.
10. **Docs & Scope-Cut Rule (15m)**: Add `Makefile` / `run_all.py` (`make all`), `README.md`, and "what worked / what didn't" log. If any phase overruns >30%, trim repos (5 -> 3) or questions (200 -> 120) rather than dropping baselines, ablations, or CIs.

---

## 3. Risks & Mitigations
1. **OpenCode Free Quota Exhausted (`429 FreeUsageLimitError`)**: Confirmed on all 11 free models right now.
   - *Mitigation*: Retrieval, HistoryQA, localization, token-budget curves, and deterministic answer/SHA/diff/symbol checks run 100% without LLM calls; OpenCode free model (`deepseek-v4.1-flash-free`) is wired via `OPENCODE_API_KEY` + disk cache for when quota resets or an alternate key is supplied.
2. **Python 3.13.2 Compatibility**: `backend/venv` is 3.13.2 (vs 3.11 spec).
   - *Mitigation*: Verify `tree-sitter` and `tree-sitter-python` install cleanly on 3.13.2 in Setup.
3. **Existing Repo Dirty Git State**: `frontend/.gitignore` has an unmerged conflict (`both added`) and `backend/app/routes/query.py` has uncommitted diffs.
   - *Mitigation*: Keep all VersionRAG code isolated in `src/`, `data/`, `results/`, `paper/` and avoid altering `backend/` or `frontend/` unless requested.
4. **CPU Indexing Runtime**: Embedding 200 commits × 5 repos on CPU.
   - *Mitigation*: Deduplicate by normalized `content_hash` before embedding, use locally cached `all-MiniLM-L6-v2`, and validate on 1 repo (`click`) first.
