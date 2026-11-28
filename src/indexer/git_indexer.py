"""Git-history-aware indexer with content-hash dedup, rename tracking, SQLite lineage, FAISS, and BM25."""

from __future__ import annotations

import json
import pickle
import re
import sqlite3
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

import faiss
import numpy as np
from rank_bm25 import BM25Okapi
from sentence_transformers import SentenceTransformer

from src.config import DEFAULT_COMMIT_LIMIT, EMBEDDING_MODEL, INDEX_DIR, ensure_dirs
from src.indexer.ast_chunker import (
    CodeChunk,
    chunk_python_ast,
    chunk_python_sliding_window,
)


def _run_git(repo_path: Path, args: Sequence[str], text: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", "-C", str(repo_path), *args],
        capture_output=True,
        text=text,
        encoding="utf-8" if text else None,
        errors="replace" if text else None,
        check=False,
    )


def tokenize_code(text: str) -> List[str]:
    """Code-aware identifier and word tokenizer for BM25 and similarity."""
    raw_tokens = re.findall(r"[A-Za-z_][A-Za-z0-9_]*|[0-9]+", text)
    out: List[str] = []
    for tok in raw_tokens:
        low = tok.lower()
        out.append(low)
        # Split snake_case and CamelCase sub-tokens for stronger code search
        parts = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", tok).lower().split("_")
        for p in parts:
            if p and p != low:
                out.append(p)
    return out


def jaccard_sim(a_text: str, b_text: str) -> float:
    sa = set(tokenize_code(a_text))
    sb = set(tokenize_code(b_text))
    if not sa or not sb:
        return 0.0
    return len(sa & sb) / len(sa | sb)


class GitBatchReader:
    """Fast persistent `git cat-file --batch` reader for historical blobs."""

    def __init__(self, repo_path: Path) -> None:
        self.repo_path = repo_path
        self._proc = subprocess.Popen(
            ["git", "-C", str(repo_path), "cat-file", "--batch"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )

    def read_file(self, commit_sha: str, rel_path: str) -> Optional[str]:
        if self._proc.stdin is None or self._proc.stdout is None:
            return None
        spec = f"{commit_sha}:{rel_path}\n".encode("utf-8")
        self._proc.stdin.write(spec)
        self._proc.stdin.flush()
        header = self._proc.stdout.readline().decode("utf-8", errors="replace").strip()
        if not header or header.endswith("missing"):
            return None
        parts = header.split()
        if len(parts) < 3 or parts[1] != "blob":
            return None
        size = int(parts[2])
        data = self._proc.stdout.read(size)
        self._proc.stdout.read(1)  # trailing newline
        return data.decode("utf-8", errors="replace")

    def close(self) -> None:
        if self._proc.stdin:
            self._proc.stdin.close()
        self._proc.wait(timeout=5)


@dataclass
class IndexStats:
    repos: List[str]
    commits_scanned: int
    total_chunk_occurrences: int
    unique_chunks_embedded: int
    dedup_ratio: float
    head_chunks: int
    lineage_rows: int
    index_time_sec: float
    embed_time_sec: float
    index_size_mb: float


class VersionRAGIndexer:
    """Builds and updates VersionRAG SQLite + FAISS + BM25 indices across git history."""

    def __init__(
        self,
        index_dir: Path = INDEX_DIR,
        embedding_model_name: str = EMBEDDING_MODEL,
        use_ast: bool = True,
    ) -> None:
        ensure_dirs()
        self.index_dir = Path(index_dir)
        self.index_dir.mkdir(parents=True, exist_ok=True)
        self.db_path = self.index_dir / "versionrag.sqlite"
        self.faiss_path = self.index_dir / "faiss.index"
        self.hashes_path = self.index_dir / "faiss_hashes.json"
        self.bm25_path = self.index_dir / "bm25.pkl"
        self.stats_path = self.index_dir / "index_stats.json"
        self.embedding_model_name = embedding_model_name
        self.use_ast = use_ast
        self._embedder: Optional[SentenceTransformer] = None
        self._init_db()

    def _get_embedder(self) -> SentenceTransformer:
        if self._embedder is None:
            try:
                self._embedder = SentenceTransformer(
                    self.embedding_model_name,
                    device="cpu",
                    local_files_only=True,
                    trust_remote_code=True,
                )
            except Exception:
                self._embedder = SentenceTransformer(
                    self.embedding_model_name,
                    device="cpu",
                    trust_remote_code=True,
                )
        return self._embedder

    def _init_db(self) -> None:
        with sqlite3.connect(self.db_path) as conn:
            conn.executescript(
                """
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS repos (
                    repo TEXT PRIMARY KEY,
                    repo_path TEXT NOT NULL,
                    head_sha TEXT NOT NULL,
                    commits_scanned INTEGER NOT NULL,
                    indexed_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS commits (
                    repo TEXT NOT NULL,
                    commit_sha TEXT NOT NULL,
                    commit_order INTEGER NOT NULL,
                    author TEXT NOT NULL,
                    authored_date TEXT NOT NULL,
                    message TEXT NOT NULL,
                    PRIMARY KEY (repo, commit_sha)
                );
                CREATE TABLE IF NOT EXISTS chunks (
                    content_hash TEXT PRIMARY KEY,
                    chunk_type TEXT NOT NULL,
                    symbol_name TEXT NOT NULL,
                    signature TEXT NOT NULL,
                    docstring TEXT NOT NULL,
                    text TEXT NOT NULL,
                    token_count INTEGER NOT NULL,
                    embedded INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS chunk_occurrences (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    repo TEXT NOT NULL,
                    path TEXT NOT NULL,
                    symbol_id TEXT NOT NULL,
                    symbol_name TEXT NOT NULL,
                    chunk_type TEXT NOT NULL,
                    content_hash TEXT NOT NULL,
                    commit_sha TEXT NOT NULL,
                    start_line INTEGER NOT NULL,
                    end_line INTEGER NOT NULL,
                    is_head INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS lineage (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    repo TEXT NOT NULL,
                    symbol_id TEXT NOT NULL,
                    canonical_path TEXT NOT NULL,
                    symbol_name TEXT NOT NULL,
                    content_hash TEXT NOT NULL,
                    first_commit TEXT NOT NULL,
                    last_commit TEXT NOT NULL,
                    commit_message TEXT NOT NULL,
                    author TEXT NOT NULL,
                    date TEXT NOT NULL,
                    prev_path TEXT DEFAULT '',
                    is_head INTEGER NOT NULL DEFAULT 0
                );
                CREATE INDEX IF NOT EXISTS idx_occ_repo_head ON chunk_occurrences(repo, is_head);
                CREATE INDEX IF NOT EXISTS idx_occ_hash ON chunk_occurrences(content_hash);
                CREATE INDEX IF NOT EXISTS idx_lin_symbol ON lineage(symbol_id);
                CREATE INDEX IF NOT EXISTS idx_lin_hash ON lineage(content_hash);
                CREATE INDEX IF NOT EXISTS idx_lin_name ON lineage(symbol_name);
                """
            )

    def _chunk_source(self, repo: str, path: str, source: str) -> List[CodeChunk]:
        if self.use_ast:
            return chunk_python_ast(repo, path, source)
        return chunk_python_sliding_window(repo, path, source)

    def _get_commit_history(
        self, repo_path: Path, commit_limit: int
    ) -> List[Dict[str, object]]:
        """Return commits in chronological order (oldest -> HEAD) touching .py files."""
        sep = "\x1f"
        rec_sep = "\x1e"
        fmt = f"{rec_sep}%H{sep}%an{sep}%aI{sep}%s"
        res = _run_git(
            repo_path,
            [
                "log",
                "-n",
                str(commit_limit),
                "--first-parent",
                "-M",
                "--name-status",
                f"--format={fmt}",
                "--",
                "*.py",
            ],
        )
        if res.returncode != 0:
            raise RuntimeError(f"git log failed for {repo_path}: {res.stderr}")

        commits = []
        for raw_rec in res.stdout.split(rec_sep):
            raw_rec = raw_rec.strip()
            if not raw_rec:
                continue
            lines = raw_rec.splitlines()
            header_parts = lines[0].split(sep, 3)
            if len(header_parts) < 4:
                continue
            sha, author, date_str, msg = header_parts
            changes: List[Tuple[str, str, str]] = []
            for line in lines[1:]:
                line = line.strip()
                if not line:
                    continue
                cols = line.split("\t")
                status = cols[0]
                if status.startswith("R") and len(cols) >= 3:
                    changes.append(("R", cols[1], cols[2]))
                elif status in ("A", "M", "D") and len(cols) >= 2:
                    changes.append((status, cols[1], cols[1]))
            commits.append(
                {
                    "sha": sha,
                    "author": author,
                    "date": date_str,
                    "message": msg,
                    "changes": changes,
                }
            )
        commits.reverse()  # oldest -> HEAD
        return commits

    def _list_py_files_at_commit(self, repo_path: Path, commit_sha: str) -> List[str]:
        res = _run_git(repo_path, ["ls-tree", "-r", "--name-only", commit_sha, "--", "*.py"])
        if res.returncode != 0:
            return []
        return [
            p.strip()
            for p in res.stdout.splitlines()
            if p.strip().endswith(".py")
        ]

    @staticmethod
    def _should_skip_path(path: str) -> bool:
        """Skip huge vendor/generated paths if needed; keep src and tests."""
        low = path.lower()
        return any(seg in low for seg in ("/.venv/", "/venv/", "__pycache__/", "site-packages/"))

    def index_repo(
        self,
        repo_name: str,
        repo_path: Path,
        commit_limit: int = DEFAULT_COMMIT_LIMIT,
        include_tests: bool = False,
    ) -> Dict[str, int]:
        """Index one git repository across its last `commit_limit` Python commits."""
        repo_path = Path(repo_path)
        commits = self._get_commit_history(repo_path, commit_limit)
        if not commits:
            raise RuntimeError(f"No Python commits found in {repo_path}")

        head_sha = _run_git(repo_path, ["rev-parse", "HEAD"]).stdout.strip()
        reader = GitBatchReader(repo_path)

        # Clear any prior records for this repo so re-indexing is idempotent
        with sqlite3.connect(self.db_path) as conn:
            conn.execute("DELETE FROM commits WHERE repo = ?", (repo_name,))
            conn.execute("DELETE FROM chunk_occurrences WHERE repo = ?", (repo_name,))
            conn.execute("DELETE FROM lineage WHERE repo = ?", (repo_name,))

        # Active state keyed by canonical_path -> dict(symbol_id -> active chunk & lineage key)
        # Canonical path tracks file across renames via path_to_canonical
        active_by_path: Dict[str, Dict[str, CodeChunk]] = {}
        active_lineage: Dict[str, Dict[str, object]] = {}  # symbol_id -> active lineage dict
        completed_lineage: List[Dict[str, object]] = []
        occ_rows: List[Tuple] = []
        new_chunks: Dict[str, CodeChunk] = {}
        commit_rows: List[Tuple] = []

        def allow_file(p: str) -> bool:
            if not p.endswith(".py") or self._should_skip_path(p):
                return False
            if not include_tests and (p.startswith("tests/") or "/tests/" in p or p.startswith("test_")):
                return False
            return True

        try:
            # Initialize from the oldest commit in the window
            base_commit = commits[0]
            base_sha = str(base_commit["sha"])
            for rel_path in self._list_py_files_at_commit(repo_path, base_sha):
                if not allow_file(rel_path):
                    continue
                src = reader.read_file(base_sha, rel_path)
                if src is None:
                    continue
                chunks = self._chunk_source(repo_name, rel_path, src)
                sym_map: Dict[str, CodeChunk] = {}
                for ch in chunks:
                    sym_map[ch.symbol_id] = ch
                    new_chunks.setdefault(ch.content_hash, ch)
                    occ_rows.append(
                        (
                            repo_name,
                            ch.path,
                            ch.symbol_id,
                            ch.symbol_name,
                            ch.chunk_type,
                            ch.content_hash,
                            base_sha,
                            ch.start_line,
                            ch.end_line,
                            1 if len(commits) == 1 else 0,
                        )
                    )
                    active_lineage[ch.symbol_id] = {
                        "repo": repo_name,
                        "symbol_id": ch.symbol_id,
                        "canonical_path": ch.path,
                        "symbol_name": ch.symbol_name,
                        "content_hash": ch.content_hash,
                        "first_commit": base_sha,
                        "last_commit": base_sha,
                        "commit_message": str(base_commit["message"]),
                        "author": str(base_commit["author"]),
                        "date": str(base_commit["date"]),
                        "prev_path": "",
                        "is_head": 1 if len(commits) == 1 else 0,
                    }
                active_by_path[rel_path] = sym_map

            commit_rows.append(
                (
                    repo_name,
                    base_sha,
                    0,
                    str(base_commit["author"]),
                    str(base_commit["date"]),
                    str(base_commit["message"]),
                )
            )

            # Walk subsequent commits incrementally
            for idx, c in enumerate(commits[1:], start=1):
                sha = str(c["sha"])
                author = str(c["author"])
                date_str = str(c["date"])
                msg = str(c["message"])
                is_last = idx == len(commits) - 1
                commit_rows.append((repo_name, sha, idx, author, date_str, msg))

                # Update last_commit for all currently active lineage entries
                for lin in active_lineage.values():
                    lin["last_commit"] = sha

                deleted_chunks: List[CodeChunk] = []
                added_chunks: List[Tuple[str, CodeChunk]] = []  # (path, chunk)

                for status, old_p, new_p in c["changes"]:  # type: ignore[attr-defined]
                    if status == "D":
                        if old_p in active_by_path:
                            for sid, old_ch in active_by_path.pop(old_p).items():
                                deleted_chunks.append(old_ch)
                                if sid in active_lineage:
                                    completed_lineage.append(active_lineage.pop(sid))
                        continue

                    if status == "R":
                        old_map = active_by_path.pop(old_p, {})
                        for sid, old_ch in old_map.items():
                            if sid in active_lineage:
                                completed_lineage.append(active_lineage.pop(sid))
                        if not allow_file(new_p):
                            continue
                        src = reader.read_file(sha, new_p)
                        if src is None:
                            continue
                        chunks = self._chunk_source(repo_name, new_p, src)
                        sym_map = {}
                        for ch in chunks:
                            sym_map[ch.symbol_id] = ch
                            new_chunks.setdefault(ch.content_hash, ch)
                            occ_rows.append(
                                (
                                    repo_name,
                                    ch.path,
                                    ch.symbol_id,
                                    ch.symbol_name,
                                    ch.chunk_type,
                                    ch.content_hash,
                                    sha,
                                    ch.start_line,
                                    ch.end_line,
                                    0,
                                )
                            )
                            active_lineage[ch.symbol_id] = {
                                "repo": repo_name,
                                "symbol_id": ch.symbol_id,
                                "canonical_path": ch.path,
                                "symbol_name": ch.symbol_name,
                                "content_hash": ch.content_hash,
                                "first_commit": sha,
                                "last_commit": sha,
                                "commit_message": msg,
                                "author": author,
                                "date": date_str,
                                "prev_path": old_p,
                                "is_head": 0,
                            }
                        active_by_path[new_p] = sym_map
                        continue

                    # Status A or M
                    if not allow_file(new_p):
                        continue
                    src = reader.read_file(sha, new_p)
                    if src is None:
                        continue
                    prev_map = active_by_path.get(new_p, {})
                    new_map: Dict[str, CodeChunk] = {}
                    for ch in self._chunk_source(repo_name, new_p, src):
                        new_map[ch.symbol_id] = ch
                        new_chunks.setdefault(ch.content_hash, ch)
                        old_ch = prev_map.get(ch.symbol_id)
                        if old_ch is None:
                            added_chunks.append((new_p, ch))
                            occ_rows.append(
                                (
                                    repo_name,
                                    ch.path,
                                    ch.symbol_id,
                                    ch.symbol_name,
                                    ch.chunk_type,
                                    ch.content_hash,
                                    sha,
                                    ch.start_line,
                                    ch.end_line,
                                    0,
                                )
                            )
                            active_lineage[ch.symbol_id] = {
                                "repo": repo_name,
                                "symbol_id": ch.symbol_id,
                                "canonical_path": ch.path,
                                "symbol_name": ch.symbol_name,
                                "content_hash": ch.content_hash,
                                "first_commit": sha,
                                "last_commit": sha,
                                "commit_message": msg,
                                "author": author,
                                "date": date_str,
                                "prev_path": "",
                                "is_head": 0,
                            }
                        elif old_ch.content_hash != ch.content_hash:
                            # Symbol modified in this commit
                            if ch.symbol_id in active_lineage:
                                completed_lineage.append(active_lineage.pop(ch.symbol_id))
                            occ_rows.append(
                                (
                                    repo_name,
                                    ch.path,
                                    ch.symbol_id,
                                    ch.symbol_name,
                                    ch.chunk_type,
                                    ch.content_hash,
                                    sha,
                                    ch.start_line,
                                    ch.end_line,
                                    0,
                                )
                            )
                            active_lineage[ch.symbol_id] = {
                                "repo": repo_name,
                                "symbol_id": ch.symbol_id,
                                "canonical_path": ch.path,
                                "symbol_name": ch.symbol_name,
                                "content_hash": ch.content_hash,
                                "first_commit": sha,
                                "last_commit": sha,
                                "commit_message": msg,
                                "author": author,
                                "date": date_str,
                                "prev_path": "",
                                "is_head": 0,
                            }

                    # Any symbol present before in this file that vanished
                    for sid, old_ch in prev_map.items():
                        if sid not in new_map:
                            deleted_chunks.append(old_ch)
                            if sid in active_lineage:
                                completed_lineage.append(active_lineage.pop(sid))
                    active_by_path[new_p] = new_map

                # Similarity heuristic for cross-file symbol moves without git R flag
                if deleted_chunks and added_chunks:
                    for _, add_ch in added_chunks:
                        for del_ch in deleted_chunks:
                            if (
                                add_ch.symbol_name == del_ch.symbol_name
                                and add_ch.path != del_ch.path
                                and jaccard_sim(add_ch.text, del_ch.text) >= 0.70
                            ):
                                if add_ch.symbol_id in active_lineage:
                                    active_lineage[add_ch.symbol_id]["prev_path"] = del_ch.path
                                break

                if is_last:
                    # Emit HEAD snapshot occurrences cleanly
                    for sym_map in active_by_path.values():
                        for ch in sym_map.values():
                            occ_rows.append(
                                (
                                    repo_name,
                                    ch.path,
                                    ch.symbol_id,
                                    ch.symbol_name,
                                    ch.chunk_type,
                                    ch.content_hash,
                                    head_sha,
                                    ch.start_line,
                                    ch.end_line,
                                    1,
                                )
                            )
                            if ch.symbol_id in active_lineage:
                                active_lineage[ch.symbol_id]["is_head"] = 1
        finally:
            reader.close()

        all_lineage = completed_lineage + list(active_lineage.values())

        with sqlite3.connect(self.db_path) as conn:
            conn.execute(
                "INSERT OR REPLACE INTO repos (repo, repo_path, head_sha, commits_scanned, indexed_at) VALUES (?, ?, ?, ?, ?)",
                (repo_name, str(repo_path), head_sha, len(commits), time.time()),
            )
            conn.executemany(
                "INSERT OR IGNORE INTO commits (repo, commit_sha, commit_order, author, authored_date, message) VALUES (?, ?, ?, ?, ?, ?)",
                commit_rows,
            )
            conn.executemany(
                """
                INSERT OR IGNORE INTO chunks
                (content_hash, chunk_type, symbol_name, signature, docstring, text, token_count, embedded)
                VALUES (?, ?, ?, ?, ?, ?, ?, 0)
                """,
                [
                    (
                        ch.content_hash,
                        ch.chunk_type,
                        ch.symbol_name,
                        ch.signature,
                        ch.docstring,
                        ch.text,
                        ch.token_count,
                    )
                    for ch in new_chunks.values()
                ],
            )
            conn.executemany(
                """
                INSERT INTO chunk_occurrences
                (repo, path, symbol_id, symbol_name, chunk_type, content_hash, commit_sha, start_line, end_line, is_head)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                occ_rows,
            )
            conn.executemany(
                """
                INSERT INTO lineage
                (repo, symbol_id, canonical_path, symbol_name, content_hash, first_commit, last_commit, commit_message, author, date, prev_path, is_head)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        r["repo"],
                        r["symbol_id"],
                        r["canonical_path"],
                        r["symbol_name"],
                        r["content_hash"],
                        r["first_commit"],
                        r["last_commit"],
                        r["commit_message"],
                        r["author"],
                        r["date"],
                        r["prev_path"],
                        r["is_head"],
                    )
                    for r in all_lineage
                ],
            )

        return {
            "commits_scanned": len(commits),
            "occurrences_recorded": len(occ_rows),
            "unique_chunks_in_repo": len(new_chunks),
            "lineage_rows": len(all_lineage),
        }

    def reembed_all(self) -> IndexStats:
        """Reset embedded flags and rebuild FAISS + BM25 using the configured embedding model."""
        with sqlite3.connect(self.db_path) as conn:
            conn.execute("UPDATE chunks SET embedded = 0")
        if self.faiss_path.exists():
            self.faiss_path.unlink()
        if self.hashes_path.exists():
            self.hashes_path.unlink()
        return self.build_vectors_and_bm25()

    def build_vectors_and_bm25(self) -> IndexStats:
        """Embed only un-embedded unique content_hash chunks and rebuild FAISS + BM25."""
        t0 = time.perf_counter()
        with sqlite3.connect(self.db_path) as conn:
            unembedded = conn.execute(
                "SELECT content_hash, symbol_name, docstring, text FROM chunks WHERE embedded = 0"
            ).fetchall()

        embed_time = 0.0
        if unembedded:
            t_emb = time.perf_counter()
            embedder = self._get_embedder()
            docs = [
                f"{sym}\n{doc}\n{txt[:2000]}" if doc else f"{sym}\n{txt[:2000]}"
                for _, sym, doc, txt in unembedded
            ]
            vecs = embedder.encode(
                docs,
                batch_size=64,
                normalize_embeddings=True,
                convert_to_numpy=True,
                show_progress_bar=False,
            ).astype(np.float32)

            if self.faiss_path.exists() and self.hashes_path.exists():
                index = faiss.read_index(str(self.faiss_path))
                hashes = json.loads(self.hashes_path.read_text(encoding="utf-8"))
            else:
                index = faiss.IndexFlatIP(vecs.shape[1])
                hashes = []

            index.add(vecs)
            hashes.extend(row[0] for row in unembedded)
            faiss.write_index(index, str(self.faiss_path))
            self.hashes_path.write_text(json.dumps(hashes), encoding="utf-8")

            with sqlite3.connect(self.db_path) as conn:
                conn.executemany(
                    "UPDATE chunks SET embedded = 1 WHERE content_hash = ?",
                    [(row[0],) for row in unembedded],
                )
            embed_time = time.perf_counter() - t_emb

        # Build BM25 corpus over all indexed chunks + latest path/commit metadata
        with sqlite3.connect(self.db_path) as conn:
            rows = conn.execute(
                """
                SELECT c.content_hash, c.symbol_name, c.docstring, c.text,
                       COALESCE(MAX(o.path), '') AS any_path
                FROM chunks c
                LEFT JOIN chunk_occurrences o ON c.content_hash = o.content_hash
                GROUP BY c.content_hash
                """
            ).fetchall()

        bm25_hashes: List[str] = []
        tokenized_corpus: List[List[str]] = []
        for h, sym, doc, txt, path in rows:
            bm25_hashes.append(h)
            tokenized_corpus.append(tokenize_code(f"{path} {sym} {doc} {txt}"))

        bm25 = BM25Okapi(tokenized_corpus) if tokenized_corpus else None
        with self.bm25_path.open("wb") as f:
            pickle.dump({"hashes": bm25_hashes, "bm25": bm25}, f)

        stats = self.compute_stats(total_time=time.perf_counter() - t0, embed_time=embed_time)
        self.stats_path.write_text(json.dumps(stats.__dict__, indent=2), encoding="utf-8")
        return stats

    def compute_stats(self, total_time: float = 0.0, embed_time: float = 0.0) -> IndexStats:
        with sqlite3.connect(self.db_path) as conn:
            repos = [r[0] for r in conn.execute("SELECT repo FROM repos ORDER BY repo").fetchall()]
            commits_scanned = conn.execute(
                "SELECT COALESCE(SUM(commits_scanned), 0) FROM repos"
            ).fetchone()[0]
            total_occ = conn.execute("SELECT COUNT(*) FROM chunk_occurrences").fetchone()[0]
            unique_chunks = conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
            head_chunks = conn.execute(
                "SELECT COUNT(*) FROM chunk_occurrences WHERE is_head = 1"
            ).fetchone()[0]
            lineage_rows = conn.execute("SELECT COUNT(*) FROM lineage").fetchone()[0]

        dedup_ratio = 1.0 - (unique_chunks / total_occ) if total_occ else 0.0
        size_bytes = sum(
            p.stat().st_size
            for p in [self.db_path, self.faiss_path, self.hashes_path, self.bm25_path]
            if p.exists()
        )
        return IndexStats(
            repos=repos,
            commits_scanned=int(commits_scanned),
            total_chunk_occurrences=int(total_occ),
            unique_chunks_embedded=int(unique_chunks),
            dedup_ratio=round(dedup_ratio, 4),
            head_chunks=int(head_chunks),
            lineage_rows=int(lineage_rows),
            index_time_sec=round(total_time, 2),
            embed_time_sec=round(embed_time, 2),
            index_size_mb=round(size_bytes / (1024 * 1024), 2),
        )
