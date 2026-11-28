# ChronoGraphRAG Experimental Results

## Index & 4-Axis Graph Summary

- Repos: click, flask, httpx, requests, rich | Commits: 955 | Occurrences: 14824 | Unique chunks: 8933 (dedup 39.74%) | Size: 73.08 MB


## HistoryQA & Bug Localization @ 2,000-Token Budget

| System | HQA Recall (%) | HQA MRR | Exact-Version (%) [95% CI] | Answer Correct (%) [95% CI] | Loc Recall (%) | Loc MRR |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Full-File Grep | 77.2 | 0.772 | 0.0 [0.0, 0.0] | 8.9 [5.0, 13.3] | 24.0 | 0.240 |
| Grep + Window | 79.4 | 0.668 | 0.0 [0.0, 0.0] | 11.7 [6.7, 16.7] | 28.0 | 0.162 |
| Dense Snapshot (HEAD) | 65.6 | 0.484 | 1.7 [0.0, 3.9] | 11.7 [7.2, 16.7] | 34.0 | 0.206 |
| BM25-Only | 83.3 | 0.690 | 1.7 [0.0, 3.9] | 16.1 [10.6, 21.7] | 36.0 | 0.282 |
| VersionRAG (Flat) | 96.7 | 0.928 | 80.6 [73.9, 86.1] | 75.6 [68.9, 82.2] | 36.0 | 0.303 |
| ChronoGraphRAG (Ours) | 96.1 | 0.938 | 91.1 [86.7, 95.0] | 93.3 [89.4, 96.7] | 48.0 | 0.360 |

## Multi-Function Agent Coupling (N=50) & Hot-Chunk Cache

| System | Cluster Recall @2k (%) | Full-Cluster Hit @2k (%) | Cluster Recall @4k (%) | Token Savings @2k (%) |
| --- | ---: | ---: | ---: | ---: |
| Full-File Grep | 33.6 | 30.0 | 33.6 | 66.1 |
| Repo-Map (PageRank) | 45.7 | 18.0 | 62.6 | 66.2 |
| Dense Snapshot (HEAD) | 46.5 | 26.0 | 54.9 | 68.3 |
| VersionRAG (Flat) | 62.2 | 34.0 | 68.7 | 67.5 |
| ChronoGraph (No Rerank) | 65.6 | 38.0 | 75.8 | 66.9 |
| ChronoGraphRAG (Ours) | 67.5 | 42.0 | 75.4 | 66.7 |

- **Hot-Chunk Cache**: cold `2018.2 ms` -> warm `42.18 ms` (**47.84x** speedup), hit rate `47.47%`, tokens saved `859,368` / `977,364` (**87.93%**).


## SWE-bench Lite Localization (N=30)

| System | File Recall @2k (%) | Sym Recall @2k (%) | File Recall @4k (%) | Sym Recall @4k (%) |
| --- | ---: | ---: | ---: | ---: |
| Full-File Grep | 20.0 | 20.0 | 20.0 | 20.0 |
| Grep + Window | 33.3 | 16.7 | 53.3 | 30.0 |
| Repo-Map (PageRank) | 66.7 | 26.7 | 73.3 | 30.0 |
| Dense Snapshot (HEAD) | 66.7 | 46.7 | 70.0 | 56.7 |
| BM25-Only | 43.3 | 40.0 | 53.3 | 50.0 |
| VersionRAG (Flat) | 63.3 | 43.3 | 70.0 | 56.7 |
| ChronoGraph (No Rerank) | 70.0 | 50.0 | 80.0 | 56.7 |
| ChronoGraphRAG (Ours) | 56.7 | 36.7 | 80.0 | 53.3 |

## End-to-End Local LLM Eval (qwen3:4b, N=16)

| System | Deterministic Answer (%) | LLM-Judge (%) | Avg Tokens Sent |
| --- | ---: | ---: | ---: |
| Full-File Grep | 0.0 | 6.2 | 1964 |
| Dense Snapshot (HEAD) | 0.0 | 0.0 | 1883 |
| ChronoGraphRAG (Ours) | 50.0 | 56.2 | 1979 |

## Figures

![accuracy_vs_budget.png](figures/accuracy_vs_budget.png)

![historyqa_by_type.png](figures/historyqa_by_type.png)

![ablations.png](figures/ablations.png)

![localization_vs_budget.png](figures/localization_vs_budget.png)

![coupling_and_swebench.png](figures/coupling_and_swebench.png)
