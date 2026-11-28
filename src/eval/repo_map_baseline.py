"""Aider-style AST PageRank Repo-Map baseline for equal-budget comparison."""

from __future__ import annotations

import sqlite3
import time
from pathlib import Path
from typing import Dict, List, Optional

from src.config import INDEX_DIR
from src.indexer.ast_chunker import count_tokens
from src.indexer.git_indexer import tokenize_code
from src.retriever.search import RetrievedChunk, SearchResponse


class RepoMapBaseline:
    """AST PageRank Repo-Map baseline: ranks AST skeletons by PageRank + query lexical match."""

    name = "repo_map_pagerank"

    def __init__(self, index_dir: Path = INDEX_DIR) -> None:
        self.db_path = Path(index_dir) / "versionrag.sqlite"
        self._entries: List[Dict[str, object]] = []
        self._load()

    def _load(self) -> None:
        if not self.db_path.exists():
            return
        with sqlite3.connect(self.db_path) as conn:
            rows = conn.execute(
                """
                SELECT gn.node_id, gn.node_type, gn.repo, gn.path, gn.symbol_name,
                       gn.content_hash, gn.skeleton_text, gn.pagerank,
                       o.start_line, o.end_line, o.commit_sha, c.text
                FROM graph_nodes gn
                JOIN chunk_occurrences o ON gn.node_id = o.symbol_id AND o.is_head = 1
                JOIN chunks c ON o.content_hash = c.content_hash
                WHERE gn.node_type IN ('function', 'method', 'class')
                """
            ).fetchall()
        for r in rows:
            tok_set = set(tokenize_code(f"{r[3]} {r[4]} {r[6]} {r[11][:400]}"))
            self._entries.append(
                {
                    "symbol_id": r[0],
                    "chunk_type": r[1],
                    "repo": r[2],
                    "path": r[3],
                    "symbol_name": r[4],
                    "content_hash": r[5],
                    "skeleton": r[6],
                    "pagerank": float(r[7] or 0.0),
                    "start_line": int(r[8]),
                    "end_line": int(r[9]),
                    "commit_sha": r[10],
                    "text": r[11],
                    "token_set": tok_set,
                }
            )

    def search(self, query: str, budget: int = 2000, repo: Optional[str] = None, **_) -> SearchResponse:
        t0 = time.perf_counter()
        q_set = set(tokenize_code(query))
        scored = []
        for e in self._entries:
            if repo and e["repo"] != repo:
                continue
            overlap = len(q_set & e["token_set"]) / max(1, len(q_set))  # type: ignore[operator]
            score = 0.70 * overlap + 0.30 * float(e["pagerank"])
            scored.append((score, e))
        scored.sort(key=lambda x: x[0], reverse=True)

        items: List[RetrievedChunk] = []
        blocks: List[str] = []
        tokens_used = 0
        for idx, (score, e) in enumerate(scored[:60]):
            # Pack full body for top-3 matched symbols and compact AST skeletons for the rest
            body = str(e["text"]) if idx < 3 else f"# [RepoMap skeleton] {e['skeleton']}"
            header = f"### [{e['repo']}] {e['path']}:{e['start_line']}-{e['end_line']} | {e['symbol_name']} | pr={e['pagerank']:.3f}"
            block = f"{header}\n{body}"
            btok = count_tokens(block)
            if items and tokens_used + btok > budget:
                continue
            if not items and btok > budget:
                block = block[: max(120, int(len(block) * (budget / max(1, btok))))]
                btok = min(budget, count_tokens(block))
            tokens_used += btok
            blocks.append(block)
            items.append(
                RetrievedChunk(
                    repo=str(e["repo"]),
                    path=str(e["path"]),
                    symbol_id=str(e["symbol_id"]),
                    symbol_name=str(e["symbol_name"]),
                    chunk_type=str(e["chunk_type"]),
                    content_hash=str(e["content_hash"]),
                    commit_sha=str(e["commit_sha"]),
                    start_line=int(e["start_line"]),
                    end_line=int(e["end_line"]),
                    context_start_line=int(e["start_line"]),
                    context_end_line=int(e["end_line"]),
                    commit_message="",
                    author="",
                    date="",
                    prev_path="",
                    score=float(score),
                    text=body,
                    token_count=btok,
                    is_head=True,
                )
            )
            if tokens_used >= budget:
                break

        return SearchResponse(
            query=query,
            route="CURRENT",
            route_reason="baseline_repo_map_pagerank",
            budget=budget,
            tokens_used=tokens_used,
            latency_ms=round((time.perf_counter() - t0) * 1000.0, 2),
            items=items,
            context_text="\n\n".join(blocks),
        )
