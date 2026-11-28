"""Two-tier Hot-Chunk LRU + persistent SQLite frequency cache and token telemetry."""

from __future__ import annotations

import sqlite3
import time
from collections import OrderedDict
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple


class HotChunkCache:
    """In-memory LRU + SQLite frequency-tracked cache for multi-turn coding agents."""

    def __init__(
        self,
        db_path: Path,
        max_chunks: int = 2048,
        max_blobs: int = 512,
        max_queries: int = 512,
    ) -> None:
        self.db_path = Path(db_path)
        self.max_chunks = max_chunks
        self.max_blobs = max_blobs
        self.max_queries = max_queries

        self._chunk_lru: OrderedDict[str, Dict[str, Any]] = OrderedDict()
        self._blob_lru: OrderedDict[Tuple[str, str, str], List[str]] = OrderedDict()
        self._query_lru: OrderedDict[Tuple[Any, ...], Any] = OrderedDict()
        self._pending_counts: Dict[str, int] = {}

        self.chunk_hits = 0
        self.chunk_misses = 0
        self.blob_hits = 0
        self.blob_misses = 0
        self.query_hits = 0
        self.query_misses = 0
        self.served_tokens = 0
        self.full_file_equiv_tokens = 0

        self._init_schema()
        self.prewarm(limit=256)

    def _init_schema(self) -> None:
        if not self.db_path.exists():
            return
        with sqlite3.connect(self.db_path) as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS chunk_access_stats (
                    content_hash TEXT PRIMARY KEY,
                    access_count INTEGER NOT NULL DEFAULT 0,
                    last_accessed REAL NOT NULL
                )
                """
            )

    def prewarm(self, limit: int = 256) -> int:
        """Load the most frequently accessed chunks into warm memory on startup."""
        if not self.db_path.exists():
            return 0
        loaded = 0
        with sqlite3.connect(self.db_path) as conn:
            tables = {
                r[0]
                for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
            }
            if "chunk_access_stats" not in tables or "chunks" not in tables:
                return 0
            rows = conn.execute(
                """
                SELECT c.content_hash, c.chunk_type, c.symbol_name, c.text, c.token_count, s.access_count
                FROM chunk_access_stats s
                JOIN chunks c ON s.content_hash = c.content_hash
                ORDER BY s.access_count DESC, s.last_accessed DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
        for h, ctype, sym, txt, tok, cnt in rows:
            self._put_lru(
                self._chunk_lru,
                h,
                {
                    "content_hash": h,
                    "chunk_type": ctype,
                    "symbol_name": sym,
                    "text": txt,
                    "token_count": tok,
                    "access_count": cnt,
                },
                self.max_chunks,
            )
            loaded += 1
        return loaded

    @staticmethod
    def _put_lru(cache: OrderedDict, key: Any, val: Any, cap: int) -> None:
        if key in cache:
            cache.move_to_end(key)
            cache[key] = val
            return
        cache[key] = val
        if len(cache) > cap:
            cache.popitem(last=False)

    def get_chunk(self, content_hash: str) -> Optional[Dict[str, Any]]:
        val = self._chunk_lru.get(content_hash)
        if val is not None:
            self._chunk_lru.move_to_end(content_hash)
            self.chunk_hits += 1
            self._pending_counts[content_hash] = self._pending_counts.get(content_hash, 0) + 1
            return val
        self.chunk_misses += 1
        return None

    def put_chunk(self, content_hash: str, payload: Dict[str, Any]) -> None:
        self._put_lru(self._chunk_lru, content_hash, payload, self.max_chunks)
        self._pending_counts[content_hash] = self._pending_counts.get(content_hash, 0) + 1
        if len(self._pending_counts) >= 32:
            self.flush_stats()

    def get_blob(self, repo: str, commit_sha: str, path: str) -> Optional[List[str]]:
        key = (repo, commit_sha, path)
        val = self._blob_lru.get(key)
        if val is not None:
            self._blob_lru.move_to_end(key)
            self.blob_hits += 1
            return val
        self.blob_misses += 1
        return None

    def put_blob(self, repo: str, commit_sha: str, path: str, lines: List[str]) -> None:
        self._put_lru(self._blob_lru, (repo, commit_sha, path), lines, self.max_blobs)

    def get_query(self, key: Tuple[Any, ...]) -> Optional[Any]:
        val = self._query_lru.get(key)
        if val is not None:
            self._query_lru.move_to_end(key)
            self.query_hits += 1
            return val
        self.query_misses += 1
        return None

    def put_query(self, key: Tuple[Any, ...], response: Any) -> None:
        self._put_lru(self._query_lru, key, response, self.max_queries)

    def record_token_savings(self, served_tokens: int, full_file_equiv_tokens: int) -> None:
        self.served_tokens += max(0, int(served_tokens))
        self.full_file_equiv_tokens += max(0, int(full_file_equiv_tokens))

    def flush_stats(self) -> None:
        if not self._pending_counts or not self.db_path.exists():
            return
        now = time.time()
        items = list(self._pending_counts.items())
        self._pending_counts.clear()
        with sqlite3.connect(self.db_path) as conn:
            conn.executemany(
                """
                INSERT INTO chunk_access_stats (content_hash, access_count, last_accessed)
                VALUES (?, ?, ?)
                ON CONFLICT(content_hash) DO UPDATE SET
                    access_count = chunk_access_stats.access_count + excluded.access_count,
                    last_accessed = excluded.last_accessed
                """,
                [(h, cnt, now) for h, cnt in items],
            )

    def stats(self) -> Dict[str, Any]:
        self.flush_stats()
        total_chunk = self.chunk_hits + self.chunk_misses
        total_blob = self.blob_hits + self.blob_misses
        total_query = self.query_hits + self.query_misses
        total_ops = total_chunk + total_blob + total_query
        total_hits = self.chunk_hits + self.blob_hits + self.query_hits

        top_hot: List[Dict[str, Any]] = []
        if self.db_path.exists():
            with sqlite3.connect(self.db_path) as conn:
                rows = conn.execute(
                    """
                    SELECT s.content_hash, c.symbol_name, s.access_count
                    FROM chunk_access_stats s
                    LEFT JOIN chunks c ON s.content_hash = c.content_hash
                    ORDER BY s.access_count DESC
                    LIMIT 10
                    """
                ).fetchall()
                top_hot = [
                    {"content_hash": r[0][:12], "symbol_name": r[1] or "", "access_count": r[2]}
                    for r in rows
                ]

        tokens_saved = max(0, self.full_file_equiv_tokens - self.served_tokens)
        savings_pct = (
            round(100.0 * tokens_saved / self.full_file_equiv_tokens, 2)
            if self.full_file_equiv_tokens > 0
            else 0.0
        )
        return {
            "chunk_hits": self.chunk_hits,
            "chunk_misses": self.chunk_misses,
            "blob_hits": self.blob_hits,
            "blob_misses": self.blob_misses,
            "query_hits": self.query_hits,
            "query_misses": self.query_misses,
            "overall_hit_rate": round(total_hits / total_ops, 4) if total_ops else 0.0,
            "cached_chunks_in_ram": len(self._chunk_lru),
            "served_tokens": self.served_tokens,
            "full_file_equiv_tokens": self.full_file_equiv_tokens,
            "tokens_saved": tokens_saved,
            "token_savings_pct": savings_pct,
            "top_hot_chunks": top_hot,
        }
