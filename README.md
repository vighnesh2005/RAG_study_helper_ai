# VersionRAG: Git-Aware, AST-Chunked Retrieval for Token-Efficient Coding Agents

VersionRAG is a CPU-friendly retrieval layer for Python coding agents that combines **tree-sitter AST chunking**, **content-hash deduplication**, **SQLite commit lineage with rename tracking**, **hybrid FAISS + BM25 (RRF) search**, **rule-based query routing (`CURRENT` / `HISTORICAL` / `DIFF`)**, and **tiktoken budget packing**.

All VersionRAG results and figures are saved cleanly in [`results/`](results/) (kept separate from `analysis/results/`).

---

## Repository Structure
- [`src/indexer/`](src/indexer/) — `ast_chunker.py` (`tree-sitter-python` AST + sliding-window baseline), `git_indexer.py` (incremental commit walker, SHA-256 dedup, SQLite `lineage`, FAISS + BM25), `cli.py`
- [`src/router/`](src/router/) — `query_router.py` (`CURRENT` / `HISTORICAL` / `DIFF` classifier + commit/date/symbol hint extraction)
- [`src/retriever/`](src/retriever/) — `search.py` (`search(query, budget=2000, mode="auto")`), `mcp_server.py` (CLI + MCP JSON-RPC stdio server)
- [`src/eval/`](src/eval/) — `build_historyqa.py`, `build_localization.py`, `baselines.py`, `run_experiments.py`, `generate_figures_and_tables.py`
- [`src/llm.py`](src/llm.py) & [`src/config.py`](src/config.py) — central config and disk-cached LLM client (OpenCode Zen / Anthropic)
- [`results/`](results/) — `experiment_summary.json`, `historyqa_raw.jsonl`, `localization_raw.jsonl`, `RESULTS.md`, and `figures/*.png`
- [`paper/main.tex`](paper/main.tex) — arXiv-style research paper compiled to `paper/main.pdf`

---

## One-Command Reproduction
Using the existing `backend/venv` (or Python 3.11+ with dependencies installed):
```bash
make all
# Or cross-platform via Python:
backend/venv/Scripts/python.exe run_all.py
```

### Python API & MCP Tool Usage
```python
from src.retriever.search import search

res = search("What changed in Command.parse_args between versions?", budget=2000, mode="auto")
print(res["route"], res["tokens_used"], res["items"][0]["path"])
```
CLI / MCP stdio:
```bash
backend/venv/Scripts/python.exe -m src.retriever.mcp_server "How does click.option work?" --budget 2000
backend/venv/Scripts/python.exe -m src.retriever.mcp_server --mcp
```

---

## Experimental Results Summary (5 Repos × Up to 200 Commits = 955 Commits)
**Index Footprint**:
- **VersionRAG (AST)**: `14,824` chunk occurrences → `8,933` unique embedded chunks (`39.74%` dedup ratio), `73.08 MB`, `101.06s` embed time.
- **No-AST (40-line Sliding Window)**: `40,892` occurrences → `32,104` unique embedded chunks (`21.49%` dedup), `173.43 MB`, `683.69s` embed time.

**HistoryQA (N=180 eval, 20 held-out sanity) & Localization (N=50) @ 2,000-Token Budget**:

| System | HQA Recall (%) | HQA MRR | Exact-Version (%) [95% CI] | Answer Correct (%) [95% CI] | Avg Tokens | Latency (ms) | Loc Recall (%) | Loc MRR |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Full-File Grep | 77.2 | 0.772 | 0.0 [0.0, 0.0] | 8.9 [5.0, 13.3] | 1971 | 27.5 | 24.0 | 0.240 |
| Grep + Window | 79.4 | 0.668 | 0.0 [0.0, 0.0] | 11.7 [6.7, 16.7] | 1898 | 9.8 | 28.0 | 0.162 |
| Dense Snapshot (HEAD) | 65.6 | 0.484 | 1.7 [0.0, 3.9] | 11.7 [7.2, 16.7] | 1869 | 13.0 | 34.0 | 0.206 |
| BM25-Only | 83.3 | 0.690 | 1.7 [0.0, 3.9] | 16.1 [10.6, 21.7] | 1877 | 68.4 | 36.0 | 0.282 |
| **VersionRAG (Ours)** | **96.7** | **0.928** | **80.6 [73.9, 86.1]** | **75.6 [68.9, 82.2]** | 1962 | 167.1 | 36.0 | **0.303** |
| w/o AST Chunking | 31.1 | 0.254 | 16.1 [11.1, 22.2] | 35.6 [28.9, 42.2] | 1918 | 551.2 | 42.0 | 0.260 |
| w/o Hybrid (Dense) | 93.3 | 0.904 | 80.0 [73.9, 86.1] | 75.0 [68.3, 81.1] | 1960 | 120.6 | 36.0 | 0.246 |
| w/o Lineage | 93.3 | 0.884 | 50.6 [43.3, 57.2] | 62.2 [55.0, 69.4] | 1925 | 65.2 | 36.0 | 0.303 |
| w/o Query Router | 79.4 | 0.652 | 1.7 [0.0, 3.9] | 16.7 [11.1, 22.2] | 1946 | 55.0 | 34.0 | 0.263 |

See [`results/RESULTS.md`](results/RESULTS.md) for the full 500–8,000 token budget table and plots.

### SHA-Free Stress Test (`N=80` @ 2,000 tokens, commit SHAs stripped)
| System | Sym Recall (%) | Exact-Version (%) [95% CI] | Answer Correct (%) [95% CI] |
| --- | ---: | ---: | ---: |
| Full-File Grep | 73.8 | 0.0 [0.0, 0.0] | 10.0 [3.8, 17.5] |
| Dense Snapshot | 67.5 | 2.5 [0.0, 6.3] | 11.3 [5.0, 18.8] |
| BM25-Only | 78.8 | 1.3 [0.0, 3.8] | 15.0 [7.5, 23.8] |
| w/o Lineage | **92.5** | 47.5 [36.3, 58.8] | **57.5** [46.3, 67.5] |
| **VersionRAG (Ours)** | 91.3 | **61.3 [50.0, 71.3]** | **57.5 [46.3, 68.8]** |

### End-to-End Local LLM Evaluation (`qwen3:4b` via Ollama, `N=16` @ 2,000 tokens)
Run with:
```bash
backend/venv/Scripts/python.exe -m src.eval.run_llm_eval --provider ollama --model qwen3:4b --per-type 4 --budget 2000
```
| System | Deterministic Answer (%) [95% CI] | LLM-Judge (%) [95% CI] | Avg Tokens Sent |
| --- | ---: | ---: | ---: |
| Full-File Grep | 0.0 [0.0, 0.0] | 6.3 [0.0, 18.8] | 1,964 |
| Dense Snapshot (HEAD) | 0.0 [0.0, 0.0] | 6.3 [0.0, 18.9] | 1,883 |
| **VersionRAG (Ours)** | **50.0 [25.0, 75.0]** | **56.3 [31.3, 81.3]** | 1,977 |

---

## Engineering Log: What Worked & What Didn't
- **What Worked**:
  1. **Incremental chronological commit walking + `git cat-file --batch`**: Re-parsing only files touched in each commit cut git parsing across 955 commits to ~19s total, and content-hash deduplication cut unique embeddings by 39.74%.
  2. **AST chunking vs. sliding windows**: AST boundaries prevented line-offset drift from invalidating unchanged functions—cutting unique chunks 3.6× and lifting HistoryQA exact-version accuracy from 16.1% to 80.6%.
  3. **Manual 20-question sanity check**: Reviewing `historyqa_sanity20.jsonl` caught inline `# type: ignore` comments leaking into parameter lists and `@overload` stub collisions, yielding a clean 20/20 valid split after fixing.
  4. **Direct two-commit diff pairing + query embedding caching**: Pairing explicitly referenced commit SHAs in `_expand_lineage` lifted `version_diff` exact-version accuracy to 91.1%.
  5. **Local free `qwen3:4b` end-to-end eval + JSON judge**: After switching the answer prompt back to plain text (`max_tokens=300`) and keeping `format="json"` for the judge, `VersionRAG` achieved `56.3%` LLM-judged accuracy vs. `6.3%` for baselines.
- **What Didn't / Caveats**:
  1. **OpenCode Zen free-tier quota**: All 11 free models on `https://opencode.ai/zen/v1` returned `429 FreeUsageLimitError` for the provided API key, so live LLM evaluation used local free `qwen3:4b` via Ollama instead (disk-cached client in `src/llm.py` supports OpenCode, Ollama, and Anthropic).
  2. **Sliding windows on Localization @ 2k**: Sliding windows achieved higher raw symbol recall at 2k tokens (42.0% vs 36.0%) because smaller 40-line snippets pack more candidate regions per budget, whereas AST+hybrid achieved stronger top-rank precision (`0.303` vs `0.260` MRR).
  3. **Pre-existing repo git state**: The workspace had an unmerged `frontend/.gitignore` entry from prior repo history, so VersionRAG was built cleanly in isolated directories (`src/`, `data/`, `results/`, `paper/`, `tests/`).
