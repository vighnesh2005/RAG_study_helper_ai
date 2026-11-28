"""Dual-state manager strictly separating WORKING_TREE (uncommitted edits) from COMMITTED_HISTORY."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import subprocess
import time
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from src.indexer.ast_chunker import chunk_python_ast, count_tokens
from src.indexer.git_indexer import tokenize_code


class DualStateManager:
    """Tracks uncommitted WORKING_TREE Python chunks separately from immutable COMMITTED_HISTORY."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self._fingerprints: Dict[str, str] = {}
        self._init_schema()

    def _init_schema(self) -> None:
        if not self.db_path.exists():
            return
        with sqlite3.connect(self.db_path) as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS working_chunks (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    repo TEXT NOT NULL,
                    path TEXT NOT NULL,
                    symbol_id TEXT NOT NULL,
                    symbol_name TEXT NOT NULL,
                    chunk_type TEXT NOT NULL,
                    content_hash TEXT NOT NULL,
                    start_line INTEGER NOT NULL,
                    end_line INTEGER NOT NULL,
                    signature TEXT DEFAULT '',
                    docstring TEXT DEFAULT '',
                    text TEXT NOT NULL,
                    token_count INTEGER NOT NULL,
                    git_status TEXT NOT NULL,
                    updated_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS working_state_meta (
                    repo TEXT PRIMARY KEY,
                    fingerprint TEXT NOT NULL,
                    dirty_files_json TEXT NOT NULL,
                    updated_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_wc_repo_path ON working_chunks(repo, path);
                CREATE INDEX IF NOT EXISTS idx_wc_sid ON working_chunks(symbol_id);
                """
            )

    def _get_repos(self, repo_filter: Optional[str] = None) -> Dict[str, Path]:
        if not self.db_path.exists():
            return {}
        with sqlite3.connect(self.db_path) as conn:
            if repo_filter:
                rows = conn.execute(
                    "SELECT repo, repo_path FROM repos WHERE repo = ?", (repo_filter,)
                ).fetchall()
            else:
                rows = conn.execute("SELECT repo, repo_path FROM repos").fetchall()
        return {r: Path(p) for r, p in rows}

    @staticmethod
    def _scan_dirty_py(repo_path: Path) -> Tuple[str, List[Tuple[str, str]]]:
        """Return (fingerprint, [(status, rel_path), ...]) for dirty/untracked .py files."""
        if not repo_path.exists():
            return "missing", []
        res = subprocess.run(
            ["git", "-C", str(repo_path), "status", "--porcelain", "-uall"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        if res.returncode != 0:
            return "git_err", []

        dirty: List[Tuple[str, str]] = []
        fp_parts: List[str] = []
        for raw_line in res.stdout.splitlines():
            if len(raw_line) < 4:
                continue
            status = raw_line[:2].strip() or "M"
            rel_path = raw_line[3:].strip().strip('"')
            if " -> " in rel_path:
                rel_path = rel_path.split(" -> ", 1)[1].strip()
            if not rel_path.endswith(".py"):
                continue
            fpath = repo_path / rel_path
            if fpath.exists():
                st = fpath.stat()
                fp_parts.append(f"{status}:{rel_path}:{st.st_mtime_ns}:{st.st_size}")
            else:
                fp_parts.append(f"{status}:{rel_path}:deleted")
            dirty.append((status, rel_path))

        fp = hashlib.sha256("\n".join(sorted(fp_parts)).encode("utf-8")).hexdigest()[:16]
        return fp, dirty

    def refresh(self, repo_filter: Optional[str] = None) -> Dict[str, object]:
        """Incrementally synchronize WORKING_TREE state without touching COMMITTED_HISTORY."""
        repos = self._get_repos(repo_filter=repo_filter)
        dirty_summary: Dict[str, List[str]] = {}
        combined_fps: List[str] = []

        for repo, rpath in sorted(repos.items()):
            fp, dirty_list = self._scan_dirty_py(rpath)
            combined_fps.append(f"{repo}:{fp}")
            dirty_summary[repo] = [p for _, p in dirty_list]

            if self._fingerprints.get(repo) == fp:
                continue

            with sqlite3.connect(self.db_path) as conn:
                stored = conn.execute(
                    "SELECT fingerprint FROM working_state_meta WHERE repo = ?", (repo,)
                ).fetchone()
                if stored and stored[0] == fp:
                    self._fingerprints[repo] = fp
                    continue

                conn.execute("DELETE FROM working_chunks WHERE repo = ?", (repo,))
                now = time.time()
                rows_to_insert = []
                for status, rel_path in dirty_list:
                    fpath = rpath / rel_path
                    if not fpath.exists():
                        continue
                    src = fpath.read_text(encoding="utf-8", errors="replace")
                    for ch in chunk_python_ast(repo, rel_path, src):
                        rows_to_insert.append(
                            (
                                repo,
                                ch.path,
                                ch.symbol_id,
                                ch.symbol_name,
                                ch.chunk_type,
                                ch.content_hash,
                                ch.start_line,
                                ch.end_line,
                                ch.signature,
                                ch.docstring,
                                ch.text,
                                ch.token_count,
                                status,
                                now,
                            )
                        )
                if rows_to_insert:
                    conn.executemany(
                        """
                        INSERT INTO working_chunks
                        (repo, path, symbol_id, symbol_name, chunk_type, content_hash,
                         start_line, end_line, signature, docstring, text, token_count, git_status, updated_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        rows_to_insert,
                    )
                conn.execute(
                    "INSERT OR REPLACE INTO working_state_meta (repo, fingerprint, dirty_files_json, updated_at) VALUES (?, ?, ?, ?)",
                    (repo, fp, json.dumps([{"status": s, "path": p} for s, p in dirty_list]), now),
                )
            self._fingerprints[repo] = fp

        sig = hashlib.sha256("|".join(combined_fps).encode("utf-8")).hexdigest()[:16]
        return {"signature": sig, "dirty_files": dirty_summary}

    def get_dirty_paths(self, repo_filter: Optional[str] = None) -> set[Tuple[str, str]]:
        if not self.db_path.exists():
            return set()
        with sqlite3.connect(self.db_path) as conn:
            if repo_filter:
                rows = conn.execute(
                    "SELECT DISTINCT repo, path FROM working_chunks WHERE repo = ?", (repo_filter,)
                ).fetchall()
            else:
                rows = conn.execute("SELECT DISTINCT repo, path FROM working_chunks").fetchall()
        return {(r, p) for r, p in rows}

    def search_working(self, query: str, repo_filter: Optional[str] = None) -> List[Dict[str, object]]:
        """Rank live WORKING_TREE chunks lexically against query."""
        if not self.db_path.exists():
            return []
        q_tokens = set(tokenize_code(query))
        with sqlite3.connect(self.db_path) as conn:
            sql = """
                SELECT repo, path, symbol_id, symbol_name, chunk_type, content_hash,
                       start_line, end_line, signature, docstring, text, token_count, git_status
                FROM working_chunks
            """
            params: List[object] = []
            if repo_filter:
                sql += " WHERE repo = ?"
                params.append(repo_filter)
            rows = conn.execute(sql, params).fetchall()

        scored: List[Dict[str, object]] = []
        for r in rows:
            txt_tokens = set(tokenize_code(f"{r[1]} {r[3]} {r[9]} {r[10]}"))
            overlap = len(q_tokens & txt_tokens) if q_tokens else 1
            score = (overlap / max(1, len(q_tokens))) + (0.25 if overlap > 0 else 0.05)
            scored.append(
                {
                    "repo": r[0],
                    "path": r[1],
                    "symbol_id": r[2],
                    "symbol_name": r[3],
                    "chunk_type": r[4],
                    "content_hash": r[5],
                    "commit_sha": f"WORKING_TREE({r[12]})",
                    "start_line": int(r[6]),
                    "end_line": int(r[7]),
                    "signature": r[8],
                    "docstring": r[9],
                    "text": r[10],
                    "token_count": int(r[11]),
                    "commit_message": f"Uncommitted working-tree change ({r[12]})",
                    "author": "working_tree",
                    "date": "uncommitted",
                    "prev_path": "",
                    "is_head": True,
                    "state": "WORKING_TREE",
                    "score": score,
                }
            )
        scored.sort(key=lambda x: float(x["score"]), reverse=True)
        return scored

    def get_working_diff(self, repo: str, path: Optional[str] = None) -> str:
        """Return git diff of uncommitted WORKING_TREE changes vs HEAD."""
        repos = self._get_repos(repo_filter=repo)
        if repo not in repos:
            return ""
        cmd = ["git", "-C", str(repos[repo]), "diff", "HEAD"]
        if path:
            cmd.extend(["--", path])
        else:
            cmd.extend(["--", "*.py"])
        res = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", check=False)
        diff_out = res.stdout.strip()
        if diff_out:
            return diff_out
        # Include untracked .py files if no tracked diff exists
        with sqlite3.connect(self.db_path) as conn:
            sql = "SELECT path, text FROM working_chunks WHERE repo = ? AND git_status = '??'"
            params: List[object] = [repo]
            if path:
                sql += " AND path = ?"
                params.append(path)
            rows = conn.execute(sql, params).fetchall()
        blocks = []
        seen_p = set()
        for p, txt in rows:
            if p not in seen_p:
                seen_p.add(p)
                fpath = repos[repo] / p
                full_txt = fpath.read_text(encoding="utf-8", errors="replace") if fpath.exists() else txt
                blocks.append(f"+++ b/{p} (untracked working-tree file, {count_tokens(full_txt)} tok)\n{full_txt}")
        return "\n\n".join(blocks)
