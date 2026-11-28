# ChronoGraphRAG Experimental Results

## Index & 4-Axis Graph Summary

- Repos: click, flask, httpx, requests, rich | Commits: 955 | Occurrences: 14824 | Unique chunks: 8933 (dedup 39.74%) | Size: 82.37 MB


## HistoryQA & Bug Localization @ 2,000-Token Budget

| System | HQA Recall (%) | HQA Prec (%) | HQA F1 (%) | Exact-Ver (%) [95% CI] | Answer Correct (%) [95% CI] | Loc Rec (%) | Loc Prec (%) | Loc F1 (%) | Loc MRR |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Full-File Grep | 77.2 | 76.1 | 76.4 | 0.0 [0.0, 0.0] | 8.9 [5.0, 13.3] | 24.0 | 20.0 | 21.3 | 0.240 |
| Grep + Window | 79.4 | 43.4 | 53.4 | 0.0 [0.0, 0.0] | 11.7 [6.7, 16.7] | 28.0 | 9.2 | 13.4 | 0.162 |
| Dense Snapshot (HEAD) | 65.6 | 23.8 | 32.4 | 1.7 [0.0, 3.9] | 11.7 [7.2, 16.7] | 34.0 | 13.4 | 17.6 | 0.206 |
| BM25-Only | 83.3 | 36.5 | 47.9 | 1.7 [0.0, 3.9] | 16.1 [10.6, 21.7] | 36.0 | 19.1 | 23.4 | 0.282 |
| VersionRAG (Flat) | 96.7 | 68.4 | 75.9 | 80.6 [73.9, 86.1] | 75.6 [68.9, 82.2] | 36.0 | 15.2 | 19.9 | 0.303 |
| ChronoGraphRAG (Ours) | 96.1 | 68.1 | 75.8 | 91.1 [86.7, 95.0] | 93.3 [89.4, 96.7] | 42.0 | 14.7 | 20.7 | 0.299 |

## Multi-Function Agent Coupling (N=50) & Hot-Chunk Cache

| System | Cluster Rec @2k (%) | Cluster Prec @2k (%) | Cluster F1 @2k (%) | Full Hit @2k (%) | Cluster Rec @4k (%) | Token Savings @2k (%) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Full-File Grep | 33.6 | 36.0 | 34.4 | 30.0 | 33.6 | 66.1 |
| Repo-Map (PageRank) | 45.7 | 11.0 | 16.5 | 18.0 | 62.6 | 66.2 |
| Dense Snapshot (HEAD) | 46.5 | 36.6 | 38.4 | 26.0 | 54.9 | 68.3 |
| VersionRAG (Flat) | 62.2 | 58.5 | 57.5 | 34.0 | 68.7 | 67.5 |
| ChronoGraph (Flat Graph) | 65.6 | 41.2 | 48.3 | 38.0 | 75.8 | 66.9 |
| ChronoGraph (+MS-MARCO) | 70.1 | 49.2 | 55.0 | 42.0 | 80.3 | 66.8 |
| ChronoGraphRAG (Ours) | 71.5 | 48.2 | 55.1 | 48.0 | 78.6 | 66.8 |

- **Hot-Chunk Cache**: cold `1938.7 ms` -> warm `40.56 ms` (**47.79x** speedup), hit rate `49.86%`, tokens saved `859,368` / `977,364` (**87.93%**).


## SWE-bench Lite Localization (N=30)

| System | File Rec @2k (%) | File Prec @2k (%) | Sym Rec @2k (%) | Sym Prec @2k (%) | Sym F1 @2k (%) | File Rec @4k (%) | Sym Rec @4k (%) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Full-File Grep | 20.0 | 20.0 | 20.0 | 20.0 | 20.0 | 20.0 | 20.0 |
| Grep + Window | 33.3 | 18.3 | 16.7 | 5.4 | 7.5 | 53.3 | 30.0 |
| Repo-Map (PageRank) | 66.7 | 6.2 | 26.7 | 0.8 | 1.5 | 73.3 | 30.0 |
| Dense Snapshot (HEAD) | 66.7 | 25.3 | 46.7 | 10.7 | 15.4 | 70.0 | 56.7 |
| BM25-Only | 43.3 | 21.3 | 40.0 | 16.1 | 20.5 | 53.3 | 50.0 |
| VersionRAG (Flat) | 63.3 | 24.4 | 43.3 | 11.3 | 17.2 | 70.0 | 56.7 |
| ChronoGraph (Flat Graph) | 70.0 | 21.5 | 50.0 | 9.9 | 15.4 | 80.0 | 56.7 |
| ChronoGraph (+MS-MARCO) | 56.7 | 14.9 | 36.7 | 6.0 | 9.7 | 80.0 | 53.3 |
| ChronoGraphRAG (Ours) | 73.3 | 18.9 | 46.7 | 7.7 | 12.6 | 83.3 | 63.3 |

## End-to-End Local LLM Eval (gemma4:e4b, N=16)

| System | Deterministic Answer (%) | LLM-Judge (%) | Avg Tokens Sent |
| --- | ---: | ---: | ---: |
| Full-File Grep | 0.0 | 0.0 | 1964 |
| Dense Snapshot (HEAD) | 0.0 | 0.0 | 1883 |
| ChronoGraphRAG (Ours) | 62.5 | 62.5 | 1979 |

## End-to-End Local LLM Eval (gemma3:4b, N=16)

| System | Deterministic Answer (%) | LLM-Judge (%) | Avg Tokens Sent |
| --- | ---: | ---: | ---: |
| Full-File Grep | 18.8 | 31.2 | 1964 |
| Dense Snapshot (HEAD) | 12.5 | 18.8 | 1883 |
| ChronoGraphRAG (Ours) | 56.2 | 62.5 | 1979 |

## End-to-End Local LLM Eval (qwen3:4b, N=16)

| System | Deterministic Answer (%) | LLM-Judge (%) | Avg Tokens Sent |
| --- | ---: | ---: | ---: |
| Full-File Grep | 0.0 | 0.0 | 1964 |
| Dense Snapshot (HEAD) | 6.2 | 18.8 | 1883 |
| ChronoGraphRAG (Ours) | 75.0 | 50.0 | 1979 |

## End-to-End Local LLM Eval (qwen2.5-coder:3b, N=16)

| System | Deterministic Answer (%) | LLM-Judge (%) | Avg Tokens Sent |
| --- | ---: | ---: | ---: |
| Full-File Grep | 0.0 | 0.0 | 1964 |
| Dense Snapshot (HEAD) | 0.0 | 0.0 | 1883 |
| ChronoGraphRAG (Ours) | 43.8 | 31.2 | 1979 |

## Figures

![accuracy_vs_budget.png](figures/accuracy_vs_budget.png)

![historyqa_by_type.png](figures/historyqa_by_type.png)

![ablations.png](figures/ablations.png)

![localization_vs_budget.png](figures/localization_vs_budget.png)

![coupling_and_swebench.png](figures/coupling_and_swebench.png)
