# VersionRAG Experimental Results

## Index Summary

- Repos: click, flask, httpx, requests, rich | Commits scanned: 955 | Occurrences: 14824 | Unique embedded chunks: 8933 | Dedup ratio: 39.74% | Index size: 73.08 MB | Embed time: 101.06 s


## HistoryQA & Localization @ 2,000-Token Budget (Mean [95% Bootstrap CI])

| System | HQA Recall (%) | HQA MRR | Exact-Version (%) | Answer Correct (%) | Avg Tokens | Latency (ms) | Loc Recall (%) | Loc MRR |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Full-File Grep | 77.2 | 0.772 | 0.0 [0.0, 0.0] | 8.9 [5.0, 13.3] | 1971 | 27.5 | 24.0 | 0.240 |
| Grep + Window | 79.4 | 0.668 | 0.0 [0.0, 0.0] | 11.7 [6.7, 16.7] | 1898 | 9.8 | 28.0 | 0.162 |
| Dense Snapshot (HEAD) | 65.6 | 0.484 | 1.7 [0.0, 3.9] | 11.7 [7.2, 16.7] | 1869 | 13.0 | 34.0 | 0.206 |
| BM25-Only | 83.3 | 0.690 | 1.7 [0.0, 3.9] | 16.1 [10.6, 21.7] | 1877 | 68.4 | 36.0 | 0.282 |
| VersionRAG (Ours) | 96.7 | 0.928 | 80.6 [73.9, 86.1] | 75.6 [68.9, 82.2] | 1962 | 167.1 | 36.0 | 0.303 |
| w/o AST Chunking | 31.1 | 0.254 | 16.1 [11.1, 22.2] | 35.6 [28.9, 42.2] | 1918 | 551.2 | 42.0 | 0.260 |
| w/o Hybrid (Dense) | 93.3 | 0.904 | 80.0 [73.9, 86.1] | 75.0 [68.3, 81.1] | 1960 | 120.6 | 36.0 | 0.246 |
| w/o Lineage | 93.3 | 0.884 | 50.6 [43.3, 57.2] | 62.2 [55.0, 69.4] | 1925 | 65.2 | 36.0 | 0.303 |
| w/o Query Router | 79.4 | 0.652 | 1.7 [0.0, 3.9] | 16.7 [11.1, 22.2] | 1946 | 55.0 | 34.0 | 0.263 |

## Accuracy vs. Token Budget (HistoryQA Answer Correctness %)

| System | 500 tok | 1000 tok | 2000 tok | 4000 tok | 8000 tok |
| --- | ---: | ---: | ---: | ---: | ---: |
| Full-File Grep | 0.6 | 4.4 | 8.9 | 10.0 | 15.0 |
| Grep + Window | 3.9 | 10.0 | 11.7 | 13.9 | 19.4 |
| Dense Snapshot (HEAD) | 7.8 | 10.6 | 11.7 | 15.0 | 17.8 |
| BM25-Only | 10.0 | 12.8 | 16.1 | 17.8 | 19.4 |
| VersionRAG (Ours) | 55.6 | 65.6 | 75.6 | 84.4 | 91.1 |

## Figures

![accuracy_vs_budget.png](figures/accuracy_vs_budget.png)

![historyqa_by_type.png](figures/historyqa_by_type.png)

![ablations.png](figures/ablations.png)

![localization_vs_budget.png](figures/localization_vs_budget.png)
