"""VersionRAG hybrid retriever (FAISS + BM25 + RRF + Lineage + Token-Budget Packer)."""

from __future__ import annotations

import difflib
import json
import pickle
import re
import sqlite3
import subprocess
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

import faiss
import numpy as np
from sentence_transformers import SentenceTransformer

from src.config import EMBEDDING_MODEL, INDEX_DIR
from src.indexer.ast_chunker import count_tokens
from src.indexer.git_indexer import tokenize_code
from src.router.query_router import RouteDecision, route_query

PRIOR_VERSION_RE = re.compile(
    r"\b(previous|before|earlier|prior|used\s+to|old(?:er)?|original)\b",
    re.IGNORECASE,
)


@dataclass
class RetrievedChunk:
    repo: str
    path: str
    symbol_id: str
    symbol_name: str
    chunk_type: str
    content_hash: str
    commit_sha: str
    start_line: int
    end_line: int
    context_start_line: int
    context_end_line: int
    commit_message: str
    author: str
    date: str
    prev_path: str
    score: float
    text: str
    token_count: int
    diff_text: str = ""
    is_head: bool = False


@dataclass
class SearchResponse:
    query: str
    route: str
    route_reason: str
    budget: int
    tokens_used: int
    latency_ms: float
    items: List[RetrievedChunk] = field(default_factory=list)
    context_text: str = ""

    def to_dict(self) -> Dict[str, object]:
        return {
            "query": self.query,
            "route": self.route,
            "route_reason": self.route_reason,
            "budget": self.budget,
            "tokens_used": self.tokens_used,
            "latency_ms": self.latency_ms,
            "items": [asdict(it) for it in self.items],
            "context_text": self.context_text,
        }


class VersionRAGRetriever:
    """Hybrid retriever supporting CURRENT, HISTORICAL, and DIFF queries plus ablations."""

    def __init__(
        self,
        index_dir: Path = INDEX_DIR,
        embedding_model_name: str = EMBEDDING_MODEL,
        use_router: bool = True,
        use_lineage: bool = True,
        retrieval_mode: str = "hybrid",  # hybrid | dense | bm25
        shared_embedder: Optional[SentenceTransformer] = None,
    ) -> None:
        self.index_dir = Path(index_dir)
        self.db_path = self.index_dir / "versionrag.sqlite"
        self.faiss_path = self.index_dir / "faiss.index"
        self.hashes_path = self.index_dir / "faiss_hashes.json"
        self.bm25_path = self.index_dir / "bm25.pkl"
        self.embedding_model_name = embedding_model_name
        self.use_router = use_router
        self.use_lineage = use_lineage
        self.retrieval_mode = retrieval_mode

        self._embedder: Optional[SentenceTransformer] = shared_embedder
        self._query_emb_cache: Dict[str, np.ndarray] = {}
        self._faiss_index = faiss.read_index(str(self.faiss_path)) if self.faiss_path.exists() else None
        self._faiss_hashes: List[str] = (
            json.loads(self.hashes_path.read_text(encoding="utf-8"))
            if self.hashes_path.exists()
            else []
        )
        if self.bm25_path.exists():
            with self.bm25_path.open("rb") as f:
                bm = pickle.load(f)
            self._bm25_hashes: List[str] = bm["hashes"]
            self._bm25 = bm["bm25"]
        else:
            self._bm25_hashes = []
            self._bm25 = None

        self._repo_paths: Dict[str, str] = {}
        self._head_hashes: Optional[set[str]] = None
        self._blob_cache: Dict[Tuple[str, str, str], List[str]] = {}
        self._load_repo_metadata()

    def _load_repo_metadata(self) -> None:
        if not self.db_path.exists():
            return
        with sqlite3.connect(self.db_path) as conn:
            self._repo_paths = dict(conn.execute("SELECT repo, repo_path FROM repos").fetchall())
            self._head_hashes = {
                r[0]
                for r in conn.execute(
                    "SELECT DISTINCT content_hash FROM chunk_occurrences WHERE is_head = 1"
                ).fetchall()
            }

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

    def _dense_rank(self, query: str, top_k: int = 60) -> List[Tuple[str, float]]:
        if self._faiss_index is None or not self._faiss_hashes:
            return []
        qvec = self._query_emb_cache.get(query)
        if qvec is None:
            embedder = self._get_embedder()
            qvec = embedder.encode(
                [query], normalize_embeddings=True, convert_to_numpy=True, show_progress_bar=False
            ).astype(np.float32)
            self._query_emb_cache[query] = qvec
        k = min(top_k, len(self._faiss_hashes))
        scores, idxs = self._faiss_index.search(qvec, k)
        out: List[Tuple[str, float]] = []
        for idx, score in zip(idxs[0], scores[0]):
            if 0 <= idx < len(self._faiss_hashes):
                out.append((self._faiss_hashes[idx], float(score)))
        return out

    def _bm25_rank(self, query: str, top_k: int = 60) -> List[Tuple[str, float]]:
        if self._bm25 is None or not self._bm25_hashes:
            return []
        tokens = tokenize_code(query)
        if not tokens:
            return []
        scores = self._bm25.get_scores(tokens)
        top_idx = np.argsort(scores)[::-1][:top_k]
        return [(self._bm25_hashes[i], float(scores[i])) for i in top_idx if scores[i] > 0]

    @staticmethod
    def _rrf_merge(
        ranked_lists: Sequence[List[Tuple[str, float]]],
        k_rrf: int = 60,
    ) -> List[Tuple[str, float]]:
        fused: Dict[str, float] = {}
        for rlist in ranked_lists:
            for rank, (h, _) in enumerate(rlist, start=1):
                fused[h] = fused.get(h, 0.0) + 1.0 / (k_rrf + rank)
        return sorted(fused.items(), key=lambda x: x[1], reverse=True)

    def _read_surrounding_context(
        self,
        repo: str,
        commit_sha: str,
        path: str,
        start_line: int,
        end_line: int,
        base_text: str,
        context_lines: int = 3,
    ) -> Tuple[int, int, str]:
        if context_lines <= 0 or repo not in self._repo_paths:
            return start_line, end_line, base_text
        cache_key = (repo, commit_sha, path)
        lines = self._blob_cache.get(cache_key)
        if lines is None:
            repo_path = self._repo_paths[repo]
            res = subprocess.run(
                ["git", "-C", repo_path, "show", f"{commit_sha}:{path}"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                check=False,
            )
            if res.returncode != 0:
                return start_line, end_line, base_text
            lines = res.stdout.splitlines()
            self._blob_cache[cache_key] = lines
        ctx_start = max(1, start_line - context_lines)
        ctx_end = min(len(lines), end_line + context_lines)
        snippet = "\n".join(lines[ctx_start - 1 : ctx_end])
        return ctx_start, ctx_end, snippet

    def _fetch_chunk_rows(
        self,
        hashes: Sequence[str],
        repo_filter: Optional[str],
        head_only: bool,
    ) -> Dict[str, Dict[str, object]]:
        if not hashes:
            return {}
        placeholders = ",".join("?" for _ in hashes)
        params: List[object] = list(hashes)
        where_extra = []
        if repo_filter:
            where_extra.append("o.repo = ?")
            params.append(repo_filter)
        if head_only:
            where_extra.append("o.is_head = 1")
        extra_sql = (" AND " + " AND ".join(where_extra)) if where_extra else ""

        sql = f"""
            SELECT c.content_hash, c.chunk_type, c.symbol_name, c.text, c.token_count,
                   o.repo, o.path, o.symbol_id, o.commit_sha, o.start_line, o.end_line, o.is_head,
                   COALESCE(cm.message, '') AS message,
                   COALESCE(cm.author, '') AS author,
                   COALESCE(cm.authored_date, '') AS authored_date
            FROM chunks c
            JOIN chunk_occurrences o ON c.content_hash = o.content_hash
            LEFT JOIN commits cm ON o.repo = cm.repo AND o.commit_sha = cm.commit_sha
            WHERE c.content_hash IN ({placeholders}) {extra_sql}
            ORDER BY o.is_head DESC, COALESCE(cm.commit_order, 0) DESC
        """
        out: Dict[str, Dict[str, object]] = {}
        with sqlite3.connect(self.db_path) as conn:
            for row in conn.execute(sql, params).fetchall():
                h = row[0]
                if h not in out:
                    out[h] = {
                        "content_hash": h,
                        "chunk_type": row[1],
                        "symbol_name": row[2],
                        "text": row[3],
                        "token_count": row[4],
                        "repo": row[5],
                        "path": row[6],
                        "symbol_id": row[7],
                        "commit_sha": row[8],
                        "start_line": row[9],
                        "end_line": row[10],
                        "is_head": bool(row[11]),
                        "commit_message": row[12],
                        "author": row[13],
                        "date": row[14],
                        "prev_path": "",
                    }
        return out

    def _expand_lineage(
        self,
        decision: RouteDecision,
        seed_items: List[Dict[str, object]],
        repo_filter: Optional[str],
        top_symbols: int = 5,
        query: str = "",
    ) -> List[Dict[str, object]]:
        """Expand candidate symbols via the SQLite lineage table for HISTORICAL/DIFF queries."""
        candidate_symbol_ids: List[str] = []
        seen_sids = set()
        for it in seed_items:
            sid = str(it["symbol_id"])
            if sid not in seen_sids:
                candidate_symbol_ids.append(sid)
                seen_sids.add(sid)
            if len(candidate_symbol_ids) >= top_symbols:
                break

        with sqlite3.connect(self.db_path) as conn:
            # Also match symbol_hints directly in lineage
            for hint in decision.symbol_hints:
                like_pat = f"%{hint}%"
                sql = "SELECT DISTINCT symbol_id FROM lineage WHERE (symbol_name LIKE ? OR canonical_path LIKE ?)"
                params: List[object] = [like_pat, like_pat]
                if repo_filter:
                    sql += " AND repo = ?"
                    params.append(repo_filter)
                sql += " LIMIT 5"
                for (sid,) in conn.execute(sql, params).fetchall():
                    if sid not in seen_sids:
                        candidate_symbol_ids.append(sid)
                        seen_sids.add(sid)

            # Match explicit commit SHAs directly if present in query
            expanded: List[Dict[str, object]] = []
            seen_pairs = set()
            ref_rows: List[Tuple] = []
            for c_ref in decision.commit_refs:
                sql = """
                    SELECT l.repo, l.canonical_path, l.symbol_id, l.symbol_name, c.chunk_type,
                           l.content_hash, l.first_commit, l.commit_message, l.author, l.date,
                           l.prev_path, l.is_head, c.text, c.token_count,
                           COALESCE(o.start_line, 1), COALESCE(o.end_line, 1),
                           COALESCE(cm.commit_order, 0) AS ord
                    FROM lineage l
                    JOIN chunks c ON l.content_hash = c.content_hash
                    LEFT JOIN commits cm ON l.repo = cm.repo AND l.first_commit = cm.commit_sha
                    LEFT JOIN chunk_occurrences o
                      ON o.repo = l.repo AND o.symbol_id = l.symbol_id
                     AND o.content_hash = l.content_hash AND o.commit_sha = l.first_commit
                    WHERE (l.first_commit LIKE ? OR l.last_commit LIKE ?)
                """
                params = [f"{c_ref}%", f"{c_ref}%"]
                if repo_filter:
                    sql += " AND l.repo = ?"
                    params.append(repo_filter)
                for row in conn.execute(sql, params).fetchall():
                    ref_rows.append(row)

            # Prioritize rows matching symbol hints when commit refs hit multiple symbols in a commit
            hints_low = [h.lower() for h in decision.symbol_hints]
            ref_rows.sort(
                key=lambda r: (
                    1
                    if any(
                        h == str(r[3]).lower() or h.split(".")[-1] == str(r[3]).lower().split(".")[-1]
                        for h in hints_low
                    )
                    else 0,
                    int(r[16]),
                ),
                reverse=True,
            )

            # Group ref_rows by symbol_id so DIFF queries between two commits emit direct diffs
            by_sid_refs: Dict[str, List[Tuple]] = {}
            for row in ref_rows:
                by_sid_refs.setdefault(str(row[2]), []).append(row)

            for sid, rlist in by_sid_refs.items():
                rlist_sorted = sorted(rlist, key=lambda r: int(r[16]), reverse=True)
                for idx_r, row in enumerate(rlist_sorted):
                    key = (row[2], row[5], row[6])
                    if key in seen_pairs:
                        continue
                    seen_pairs.add(key)
                    diff_text = ""
                    if decision.route == "DIFF" and idx_r + 1 < len(rlist_sorted):
                        older_r = rlist_sorted[idx_r + 1]
                        diff_text = "\n".join(
                            difflib.unified_diff(
                                str(older_r[12]).splitlines(),
                                str(row[12]).splitlines(),
                                fromfile=f"{row[1]}@{str(older_r[6])[:7]}",
                                tofile=f"{row[1]}@{str(row[6])[:7]}",
                                lineterm="",
                            )
                        )
                    hint_hit = any(
                        h == str(row[3]).lower() or h.split(".")[-1] == str(row[3]).lower().split(".")[-1]
                        for h in hints_low
                    )
                    expanded.append(
                        {
                            "repo": row[0],
                            "path": row[1],
                            "symbol_id": row[2],
                            "symbol_name": row[3],
                            "chunk_type": row[4],
                            "content_hash": row[5],
                            "commit_sha": row[6],
                            "commit_message": row[7],
                            "author": row[8],
                            "date": row[9],
                            "prev_path": row[10] or "",
                            "is_head": bool(row[11]),
                            "text": row[12],
                            "token_count": row[13],
                            "start_line": int(row[14]),
                            "end_line": max(int(row[14]), int(row[15])),
                            "diff_text": diff_text,
                            "boost": 4.0 if hint_hit else 2.0,
                        }
                    )

            for sid in candidate_symbol_ids[:top_symbols]:
                sql = """
                    SELECT l.repo, l.canonical_path, l.symbol_id, l.symbol_name, c.chunk_type,
                           l.content_hash, l.first_commit, l.commit_message, l.author, l.date,
                           l.prev_path, l.is_head, c.text, c.token_count,
                           COALESCE(cm.commit_order, 0) AS ord,
                           COALESCE(o.start_line, 1), COALESCE(o.end_line, 1)
                    FROM lineage l
                    JOIN chunks c ON l.content_hash = c.content_hash
                    LEFT JOIN commits cm ON l.repo = cm.repo AND l.first_commit = cm.commit_sha
                    LEFT JOIN chunk_occurrences o
                      ON o.repo = l.repo AND o.symbol_id = l.symbol_id
                     AND o.content_hash = l.content_hash AND o.commit_sha = l.first_commit
                    WHERE l.symbol_id = ?
                    ORDER BY ord DESC, l.id DESC
                    LIMIT 20
                """
                rows = conn.execute(sql, (sid,)).fetchall()
                if not decision.commit_refs and PRIOR_VERSION_RE.search(query) and len(rows) > 1:
                    # Rank prior historical versions ahead of HEAD when user asks for previous/before without a SHA
                    rows = rows[1:] + rows[:1]
                for idx_r, row in enumerate(rows):
                    key = (row[2], row[5], row[6])
                    if key in seen_pairs:
                        continue
                    seen_pairs.add(key)
                    diff_text = ""
                    if decision.route == "DIFF" and idx_r + 1 < len(rows):
                        older_txt = rows[idx_r + 1][12].splitlines()
                        newer_txt = row[12].splitlines()
                        diff_text = "\n".join(
                            difflib.unified_diff(
                                older_txt,
                                newer_txt,
                                fromfile=f"{row[1]}@{rows[idx_r + 1][6][:7]}",
                                tofile=f"{row[1]}@{row[6][:7]}",
                                lineterm="",
                            )
                        )
                    expanded.append(
                        {
                            "repo": row[0],
                            "path": row[1],
                            "symbol_id": row[2],
                            "symbol_name": row[3],
                            "chunk_type": row[4],
                            "content_hash": row[5],
                            "commit_sha": row[6],
                            "commit_message": row[7],
                            "author": row[8],
                            "date": row[9],
                            "prev_path": row[10] or "",
                            "is_head": bool(row[11]),
                            "text": row[12],
                            "token_count": row[13],
                            "start_line": int(row[15]),
                            "end_line": max(int(row[15]), int(row[16])),
                            "diff_text": diff_text,
                            "boost": 1.0,
                        }
                    )
        return expanded

    def search(
        self,
        query: str,
        budget: int = 2000,
        mode: str = "auto",
        repo: Optional[str] = None,
        context_lines: int = 3,
        top_k: int = 30,
    ) -> SearchResponse:
        t0 = time.perf_counter()

        if self.use_router:
            decision = route_query(query, mode=mode)
        else:
            decision = RouteDecision(route="CURRENT", confidence=1.0, reason="router_disabled")

        # Rank candidates
        dense_list = (
            self._dense_rank(query, top_k=80)
            if self.retrieval_mode in ("hybrid", "dense")
            else []
        )
        bm25_list = (
            self._bm25_rank(query, top_k=80)
            if self.retrieval_mode in ("hybrid", "bm25")
            else []
        )

        if self.retrieval_mode == "hybrid":
            ranked = self._rrf_merge([dense_list, bm25_list])
        elif self.retrieval_mode == "dense":
            ranked = dense_list
        else:
            ranked = bm25_list

        head_only = decision.route == "CURRENT"
        candidate_hashes = [h for h, _ in ranked]
        if head_only and self._head_hashes is not None:
            filtered = [(h, s) for h, s in ranked if h in self._head_hashes]
            if filtered:
                ranked = filtered
                candidate_hashes = [h for h, _ in ranked]

        meta_map = self._fetch_chunk_rows(candidate_hashes[:top_k], repo_filter=repo, head_only=head_only)
        ordered_candidates: List[Dict[str, object]] = []
        for h, score in ranked:
            if h in meta_map:
                rec = dict(meta_map[h])
                rec["score"] = score
                ordered_candidates.append(rec)

        # Boost exact symbol hint matches
        if decision.symbol_hints:
            hints_low = [sh.lower() for sh in decision.symbol_hints]
            for rec in ordered_candidates:
                sname = str(rec["symbol_name"]).lower()
                if any(h == sname or h.split(".")[-1] == sname.split(".")[-1] for h in hints_low):
                    rec["score"] = float(rec["score"]) + 0.5
            ordered_candidates.sort(key=lambda r: float(r["score"]), reverse=True)

        # Lineage expansion for HISTORICAL / DIFF when enabled
        if self.use_lineage and decision.route in ("HISTORICAL", "DIFF"):
            lin_items = self._expand_lineage(
                decision, ordered_candidates, repo_filter=repo, query=query
            )
            seen = {(str(it["content_hash"]), str(it["commit_sha"])) for it in lin_items}
            merged: List[Dict[str, object]] = []
            for idx, it in enumerate(lin_items):
                it["score"] = float(it.get("boost", 1.0)) + 1.0 / (10 + idx)
                merged.append(it)
            for it in ordered_candidates:
                k = (str(it["content_hash"]), str(it["commit_sha"]))
                if k not in seen:
                    seen.add(k)
                    merged.append(it)
            ordered_candidates = merged

        # Token-budgeted packing
        packed: List[RetrievedChunk] = []
        tokens_used = 0
        context_blocks: List[str] = []

        for rec in ordered_candidates:
            c_repo = str(rec["repo"])
            c_path = str(rec["path"])
            c_sha = str(rec["commit_sha"])
            s_line = int(rec["start_line"])
            e_line = int(rec["end_line"])
            raw_text = str(rec["text"])
            diff_text = str(rec.get("diff_text", ""))

            ctx_s, ctx_e, expanded_text = self._read_surrounding_context(
                c_repo, c_sha, c_path, s_line, e_line, raw_text, context_lines=context_lines
            )
            header = (
                f"### [{c_repo}] {c_path}:{ctx_s}-{ctx_e} | symbol={rec['symbol_name']} "
                f"| commit={c_sha[:8]} | date={str(rec['date'])[:10]} "
                f"| msg={str(rec['commit_message'])[:120]}"
            )
            block = f"{header}\n{expanded_text}"
            if diff_text:
                block += f"\n--- DIFF ---\n{diff_text}"

            block_tokens = count_tokens(block)
            if packed and tokens_used + block_tokens > budget:
                continue
            if not packed and block_tokens > budget:
                # Truncate first item proportionally to fit strictly within budget
                ratio = max(0.1, (budget - 40) / max(1, block_tokens))
                char_cap = max(120, int(len(block) * ratio))
                block = block[:char_cap] + "\n... [truncated to fit budget]"
                block_tokens = min(budget, count_tokens(block))

            tokens_used += block_tokens
            context_blocks.append(block)
            packed.append(
                RetrievedChunk(
                    repo=c_repo,
                    path=c_path,
                    symbol_id=str(rec["symbol_id"]),
                    symbol_name=str(rec["symbol_name"]),
                    chunk_type=str(rec["chunk_type"]),
                    content_hash=str(rec["content_hash"]),
                    commit_sha=c_sha,
                    start_line=s_line,
                    end_line=e_line,
                    context_start_line=ctx_s,
                    context_end_line=ctx_e,
                    commit_message=str(rec["commit_message"]),
                    author=str(rec["author"]),
                    date=str(rec["date"]),
                    prev_path=str(rec.get("prev_path", "")),
                    score=round(float(rec.get("score", 0.0)), 6),
                    text=expanded_text,
                    token_count=block_tokens,
                    diff_text=diff_text,
                    is_head=bool(rec.get("is_head", False)),
                )
            )
            if tokens_used >= budget:
                break

        latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        return SearchResponse(
            query=query,
            route=decision.route,
            route_reason=decision.reason,
            budget=budget,
            tokens_used=tokens_used,
            latency_ms=latency_ms,
            items=packed,
            context_text="\n\n".join(context_blocks),
        )


_DEFAULT_RETRIEVER: Optional[VersionRAGRetriever] = None


def search(
    query: str,
    budget: int = 2000,
    mode: str = "auto",
    repo: Optional[str] = None,
    index_dir: Path = INDEX_DIR,
) -> Dict[str, object]:
    """Top-level Python API: search(query, budget=2000, mode='auto')."""
    global _DEFAULT_RETRIEVER
    if _DEFAULT_RETRIEVER is None or _DEFAULT_RETRIEVER.index_dir != Path(index_dir):
        _DEFAULT_RETRIEVER = VersionRAGRetriever(index_dir=index_dir)
    return _DEFAULT_RETRIEVER.search(query=query, budget=budget, mode=mode, repo=repo).to_dict()
