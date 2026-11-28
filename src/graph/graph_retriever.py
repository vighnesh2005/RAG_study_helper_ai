"""ChronoGraphRAG Retriever: Dual-State (WORKING_TREE vs COMMITTED_HISTORY), Hot-Chunk Cache, and 4-Axis Graph Traversal."""

from __future__ import annotations

import difflib
import re
import sqlite3
import subprocess
import time
from collections import defaultdict
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from sentence_transformers import CrossEncoder

from src.config import EMBEDDING_MODEL, INDEX_DIR
from src.graph.dual_state import DualStateManager
from src.graph.hot_cache import HotChunkCache
from src.indexer.ast_chunker import count_tokens
from src.indexer.git_indexer import tokenize_code
from src.retriever.search import RetrievedChunk, SearchResponse, VersionRAGRetriever
from src.router.query_router import RouteDecision, route_query

PARAM_ADDED_RE = re.compile(r"parameter\s+[`'\"]?([A-Za-z_][A-Za-z0-9_]*)[`'\"]?\s+added", re.IGNORECASE)
WORKING_DIFF_RE = re.compile(r"\b(working\s+tree|uncommitted|local\s+changes|what\s+did\s+i\s+change|dirty)\b", re.IGNORECASE)


class ChronoGraphRetriever(VersionRAGRetriever):
    """ChronoGraphRAG: Hierarchy + Dependencies + Commit Time + Dual-State + Hot-Chunk Cache."""

    def __init__(
        self,
        index_dir: Path = INDEX_DIR,
        embedding_model_name: str = EMBEDDING_MODEL,
        reranker_model_name: str = "cross-encoder/ms-marco-MiniLM-L-12-v2",
        use_reranker: bool = False,
        use_graph_expansion: bool = True,
        use_hierarchical_pruning: bool = True,
        use_two_stage_hier: bool = True,
        use_dependency_edges: bool = True,
        use_temporal_4d: bool = True,
        use_cache: bool = True,
        use_dual_state: bool = True,
        shared_embedder=None,
        shared_reranker: Optional[CrossEncoder] = None,
    ) -> None:
        super().__init__(
            index_dir=index_dir,
            embedding_model_name=embedding_model_name,
            use_router=True,
            use_lineage=True,
            retrieval_mode="hybrid",
            shared_embedder=shared_embedder,
        )
        self.reranker_model_name = reranker_model_name
        self.use_reranker = use_reranker
        self.use_graph_expansion = use_graph_expansion
        self.use_hierarchical_pruning = use_hierarchical_pruning
        self.use_two_stage_hier = use_two_stage_hier
        self.use_dependency_edges = use_dependency_edges
        self.use_temporal_4d = use_temporal_4d
        self.use_cache = use_cache
        self.use_dual_state = use_dual_state

        self._reranker: Optional[CrossEncoder] = shared_reranker
        self._rerank_cache: Dict[Tuple[str, str], float] = {}
        self._class_has_methods: set[str] = set()
        self._pagerank: Dict[str, float] = {}
        self._skeletons: Dict[str, str] = {}
        self._module_pr: Dict[Tuple[str, str], float] = {}
        self._file_imports: Dict[Tuple[str, str], List[Tuple[str, str]]] = defaultdict(list)
        self._file_tokens_cache: Dict[Tuple[str, str], int] = {}

        self.hot_cache = HotChunkCache(self.db_path) if use_cache else None
        self.dual_state = DualStateManager(self.db_path) if use_dual_state else None
        self._load_graph_metadata()

    def _load_graph_metadata(self) -> None:
        if not self.db_path.exists():
            return
        with sqlite3.connect(self.db_path) as conn:
            tables = {
                r[0]
                for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
            }
            if "graph_nodes" not in tables:
                return
            node_repo_path: Dict[str, Tuple[str, str]] = {}
            for nid, repo_n, ntype, fpath, skel, pr in conn.execute(
                "SELECT node_id, repo, node_type, path, skeleton_text, pagerank FROM graph_nodes"
            ).fetchall():
                pr_val = float(pr or 0.0)
                self._pagerank[nid] = pr_val
                self._skeletons[nid] = str(skel or "")
                if fpath:
                    node_repo_path[nid] = (str(repo_n), str(fpath))
                    if ntype == "module" or pr_val > self._module_pr.get((str(repo_n), str(fpath)), 0.0):
                        self._module_pr[(str(repo_n), str(fpath))] = max(
                            self._module_pr.get((str(repo_n), str(fpath)), 0.0), pr_val
                        )
            for (src_id,) in conn.execute(
                "SELECT DISTINCT src_id FROM graph_edges WHERE edge_type='CONTAINS' AND dimension='D2_HIER'"
            ).fetchall():
                if "::" in src_id and not src_id.startswith("mod::"):
                    self._class_has_methods.add(src_id)
            for src_id, dst_id in conn.execute(
                "SELECT src_id, dst_id FROM graph_edges WHERE edge_type='IMPORTS'"
            ).fetchall():
                s_rp = node_repo_path.get(src_id)
                d_rp = node_repo_path.get(dst_id)
                if s_rp and d_rp and s_rp != d_rp:
                    self._file_imports[s_rp].append(d_rp)
                    self._file_imports[d_rp].append(s_rp)

    def _get_reranker(self) -> CrossEncoder:
        if self._reranker is None:
            try:
                self._reranker = CrossEncoder(
                    self.reranker_model_name, device="cpu", local_files_only=True
                )
            except Exception:
                self._reranker = CrossEncoder(self.reranker_model_name, device="cpu")
        return self._reranker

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
        if commit_sha.startswith("WORKING_TREE"):
            fpath = Path(self._repo_paths[repo]) / path
            if not fpath.exists():
                return start_line, end_line, base_text
            lines = fpath.read_text(encoding="utf-8", errors="replace").splitlines()
        else:
            lines = self.hot_cache.get_blob(repo, commit_sha, path) if self.hot_cache else None
            if lines is None:
                lines = self._blob_cache.get((repo, commit_sha, path))
                if lines is None:
                    res = subprocess.run(
                        ["git", "-C", self._repo_paths[repo], "show", f"{commit_sha}:{path}"],
                        capture_output=True,
                        text=True,
                        encoding="utf-8",
                        errors="replace",
                        check=False,
                    )
                    if res.returncode != 0:
                        return start_line, end_line, base_text
                    lines = res.stdout.splitlines()
                    self._blob_cache[(repo, commit_sha, path)] = lines
                if self.hot_cache:
                    self.hot_cache.put_blob(repo, commit_sha, path, lines)
        ctx_start = max(1, start_line - context_lines)
        ctx_end = min(len(lines), end_line + context_lines)
        return ctx_start, ctx_end, "\n".join(lines[ctx_start - 1 : ctx_end])

    def _estimate_full_file_tokens(self, items: List[RetrievedChunk]) -> int:
        seen_files = set()
        total = 0
        for it in items:
            key = (it.repo, it.path)
            if key in seen_files:
                continue
            seen_files.add(key)
            tok = self._file_tokens_cache.get(key)
            if tok is None:
                if it.repo in self._repo_paths:
                    fpath = Path(self._repo_paths[it.repo]) / it.path
                    if fpath.exists():
                        tok = count_tokens(fpath.read_text(encoding="utf-8", errors="replace"))
                if tok is None:
                    tok = max(it.token_count * 3, 600)
                self._file_tokens_cache[key] = tok
            total += tok
        return total

    def _apply_two_stage_hierarchical(
        self,
        query: str,
        candidates: List[Dict[str, object]],
        top_files: int = 5,
    ) -> None:
        """Stage 1: file-level ranking (chunks + path + PageRank + D3 IMPORTS); Stage 2: boost symbols inside top-K files."""
        if not candidates:
            return
        q_toks = {t for t in tokenize_code(query) if len(t) > 2}
        file_chunk_scores: Dict[Tuple[str, str], List[float]] = defaultdict(list)
        for rec in candidates:
            rk = (str(rec["repo"]), str(rec["path"]))
            file_chunk_scores[rk].append(float(rec["score"]))

        base_file_scores: Dict[Tuple[str, str], float] = {}
        for rk, sc_list in file_chunk_scores.items():
            sc_sorted = sorted(sc_list, reverse=True)
            agg = sc_sorted[0] + 0.35 * sum(sc_sorted[1:4])
            path_toks = set(tokenize_code(rk[1]))
            path_bonus = 0.015 * len(q_toks & path_toks)
            pr_bonus = 0.12 * self._module_pr.get(rk, 0.0)
            base_file_scores[rk] = agg + path_bonus + pr_bonus

        # Propagate Stage-1 evidence across D3 IMPORTS file edges
        prop_scores: Dict[Tuple[str, str], float] = dict(base_file_scores)
        if self.use_dependency_edges and self._file_imports:
            top_seeds = sorted(base_file_scores.items(), key=lambda kv: kv[1], reverse=True)[:5]
            for src_rk, src_sc in top_seeds:
                for nb_rk in self._file_imports.get(src_rk, []):
                    if nb_rk in base_file_scores:
                        prop_scores[nb_rk] = prop_scores.get(nb_rk, 0.0) + 0.22 * src_sc

        ranked_files = sorted(prop_scores.items(), key=lambda kv: kv[1], reverse=True)[:top_files]
        if not ranked_files:
            return
        max_f = max(1e-6, ranked_files[0][1])
        file_boost_map: Dict[Tuple[str, str], float] = {
            rk: 0.40 * (sc / max_f) + (0.20 / (1.0 + 0.35 * idx))
            for idx, (rk, sc) in enumerate(ranked_files)
        }
        for rec in candidates:
            rk = (str(rec["repo"]), str(rec["path"]))
            fb = file_boost_map.get(rk, 0.0)
            pr = self._pagerank.get(str(rec["symbol_id"]), 0.0)
            rec["score"] = float(rec["score"]) + fb + 0.08 * pr
        candidates.sort(key=lambda r: float(r["score"]), reverse=True)

    def _rerank_candidates(self, query: str, candidates: List[Dict[str, object]], top_n: int = 25) -> None:
        if not self.use_reranker or not candidates:
            return
        head = candidates[:top_n]
        to_score: List[Tuple[int, str, str]] = []
        for idx, rec in enumerate(head):
            chash = str(rec["content_hash"])
            ckey = (query, chash)
            if ckey not in self._rerank_cache:
                doc = f"{rec['path']} | {rec['symbol_name']}\n{str(rec['text'])[:1100]}"
                to_score.append((idx, chash, doc))
        if to_score:
            reranker = self._get_reranker()
            scores = reranker.predict([(query, d) for _, _, d in to_score], show_progress_bar=False)
            for (_, chash, _), sc in zip(to_score, scores):
                self._rerank_cache[(query, chash)] = float(sc)

        for rec in head:
            ce = self._rerank_cache.get((query, str(rec["content_hash"])), 0.0)
            pr = self._pagerank.get(str(rec["symbol_id"]), 0.0)
            sig_ce = 1.0 / (1.0 + pow(2.718281828, -max(-12.0, min(12.0, ce))))
            rec["score"] = 0.70 * sig_ce + 0.20 * float(rec["score"]) * 20.0 + 0.10 * pr
        candidates[:top_n] = sorted(head, key=lambda r: float(r["score"]), reverse=True)

    def _expand_4d_graph_neighbors(
        self,
        seed_records: List[Dict[str, object]],
        repo_filter: Optional[str],
        top_seeds: int = 5,
    ) -> List[Dict[str, object]]:
        if not self.use_graph_expansion or not seed_records:
            return seed_records

        allowed_edges = ["CONTAINS"]
        if self.use_dependency_edges:
            allowed_edges.extend(["CALLS", "INHERITS"])
        if self.use_temporal_4d:
            allowed_edges.append("CO_CHANGED_WITH")
        edge_placeholders = ",".join("?" for _ in allowed_edges)

        neighbor_scores: Dict[str, float] = defaultdict(float)
        neighbor_reason: Dict[str, str] = {}
        seen_sids = {str(r["symbol_id"]) for r in seed_records[:top_seeds]}

        with sqlite3.connect(self.db_path) as conn:
            for rank, rec in enumerate(seed_records[:top_seeds]):
                sid = str(rec["symbol_id"])
                base_sc = float(rec["score"]) / (1.0 + 0.25 * rank)
                rows = conn.execute(
                    f"""
                    SELECT dst_id, edge_type, weight FROM graph_edges
                    WHERE src_id = ? AND edge_type IN ({edge_placeholders})
                    UNION ALL
                    SELECT src_id, edge_type, weight FROM graph_edges
                    WHERE dst_id = ? AND edge_type IN ({edge_placeholders})
                    """,
                    (sid, *allowed_edges, sid, *allowed_edges),
                ).fetchall()
                for nid, etype, weight in rows:
                    if nid.startswith(("repo::", "pkg::", "mod::", "ver::")) or nid in seen_sids:
                        continue
                    if self.use_hierarchical_pruning and nid in self._class_has_methods:
                        continue
                    mult = {
                        "CO_CHANGED_WITH": 0.90,
                        "CALLS": 0.80,
                        "INHERITS": 0.70,
                        "CONTAINS": 0.50,
                    }.get(etype, 0.4)
                    contrib = base_sc * float(weight) * mult + 0.08 * self._pagerank.get(nid, 0.0)
                    if contrib > neighbor_scores[nid]:
                        neighbor_scores[nid] = contrib
                        neighbor_reason[nid] = f"{etype}<-{rec['symbol_name']}"

            if not neighbor_scores:
                return seed_records

            top_nids = sorted(neighbor_scores, key=lambda k: neighbor_scores[k], reverse=True)[:12]
            placeholders = ",".join("?" for _ in top_nids)
            params: List[object] = list(top_nids)
            repo_sql = ""
            if repo_filter:
                repo_sql = " AND o.repo = ?"
                params.append(repo_filter)

            rows = conn.execute(
                f"""
                SELECT c.content_hash, c.chunk_type, c.symbol_name, c.text, c.token_count,
                       o.repo, o.path, o.symbol_id, o.commit_sha, o.start_line, o.end_line, o.is_head,
                       COALESCE(cm.message, ''), COALESCE(cm.author, ''), COALESCE(cm.authored_date, '')
                FROM chunk_occurrences o
                JOIN chunks c ON o.content_hash = c.content_hash
                LEFT JOIN commits cm ON o.repo = cm.repo AND o.commit_sha = cm.commit_sha
                WHERE o.is_head = 1 AND o.symbol_id IN ({placeholders}) {repo_sql}
                """,
                params,
            ).fetchall()

        existing_sids = {str(r["symbol_id"]) for r in seed_records}
        added: List[Dict[str, object]] = []
        for row in rows:
            sid = str(row[7])
            if sid in existing_sids:
                continue
            existing_sids.add(sid)
            added.append(
                {
                    "content_hash": row[0],
                    "chunk_type": row[1],
                    "symbol_name": row[2],
                    "text": row[3],
                    "token_count": row[4],
                    "repo": row[5],
                    "path": row[6],
                    "symbol_id": sid,
                    "commit_sha": row[8],
                    "start_line": row[9],
                    "end_line": row[10],
                    "is_head": bool(row[11]),
                    "commit_message": row[12],
                    "author": row[13],
                    "date": row[14],
                    "prev_path": "",
                    "score": neighbor_scores.get(sid, 0.1),
                    "graph_edge": neighbor_reason.get(sid, "GRAPH_NEIGHBOR"),
                }
            )
        combined = list(seed_records) + added
        combined.sort(key=lambda r: float(r["score"]), reverse=True)
        return combined

    def _expand_4d_temporal(
        self,
        query: str,
        decision: RouteDecision,
        seed_items: List[Dict[str, object]],
        repo_filter: Optional[str],
    ) -> List[Dict[str, object]]:
        base_expanded = self._expand_lineage(
            decision, seed_items, repo_filter=repo_filter, top_symbols=5, query=query
        )
        if not self.use_temporal_4d:
            return base_expanded

        param_match = PARAM_ADDED_RE.search(query)
        target_param = param_match.group(1) if param_match else None

        sids: List[str] = []
        seen_s = set()
        for it in seed_items[:5]:
            s = str(it["symbol_id"])
            if s not in seen_s:
                sids.append(s)
                seen_s.add(s)

        with sqlite3.connect(self.db_path) as conn:
            for hint in decision.symbol_hints:
                sql = "SELECT DISTINCT symbol_id FROM lineage WHERE (symbol_name LIKE ? OR canonical_path LIKE ?)"
                params: List[object] = [f"%{hint}%", f"%{hint}%"]
                if repo_filter:
                    sql += " AND repo = ?"
                    params.append(repo_filter)
                for (s,) in conn.execute(sql + " LIMIT 5", params).fetchall():
                    if s not in seen_s:
                        sids.append(s)
                        seen_s.add(s)

            if target_param and sids:
                prioritized: List[Dict[str, object]] = []
                seen_keys = set()
                for sid in sids[:4]:
                    rows = conn.execute(
                        """
                        SELECT l.repo, l.canonical_path, l.symbol_id, l.symbol_name, c.chunk_type,
                               l.content_hash, l.first_commit, l.commit_message, l.author, l.date,
                               l.prev_path, l.is_head, c.text, c.token_count, c.signature,
                               COALESCE(cm.commit_order, 0) AS ord,
                               COALESCE(o.start_line, 1), COALESCE(o.end_line, 1)
                        FROM lineage l
                        JOIN chunks c ON l.content_hash = c.content_hash
                        LEFT JOIN commits cm ON l.repo = cm.repo AND l.first_commit = cm.commit_sha
                        LEFT JOIN chunk_occurrences o
                          ON o.repo = l.repo AND o.symbol_id = l.symbol_id
                         AND o.content_hash = l.content_hash AND o.commit_sha = l.first_commit
                        WHERE l.symbol_id = ?
                        ORDER BY ord ASC, l.id ASC
                        """,
                        (sid,),
                    ).fetchall()
                    for idx_r, row in enumerate(rows):
                        sig_or_txt = f"{row[14]}\n{row[12][:400]}"
                        if re.search(rf"\b{re.escape(target_param)}\b", sig_or_txt):
                            prev_had = (
                                idx_r > 0
                                and re.search(
                                    rf"\b{re.escape(target_param)}\b",
                                    f"{rows[idx_r-1][14]}\n{rows[idx_r-1][12][:400]}",
                                )
                                is not None
                            )
                            boost = 10.0 if (idx_r > 0 and not prev_had) else 4.0
                            key = (row[2], row[5], row[6])
                            if key not in seen_keys:
                                seen_keys.add(key)
                                prioritized.append(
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
                                        "start_line": int(row[16]),
                                        "end_line": max(int(row[16]), int(row[17])),
                                        "diff_text": "",
                                        "boost": boost,
                                    }
                                )
                            if boost == 10.0:
                                break
                if prioritized:
                    prioritized.sort(key=lambda r: float(r["boost"]), reverse=True)
                    for it in base_expanded:
                        k = (it["symbol_id"], it["content_hash"], it["commit_sha"])
                        if k not in seen_keys:
                            seen_keys.add(k)
                            prioritized.append(it)
                    return prioritized

            if decision.route == "DIFF" and len(decision.commit_refs) >= 2 and sids:
                c1, c2 = decision.commit_refs[0], decision.commit_refs[1]
                for it in base_expanded:
                    if it.get("diff_text"):
                        continue
                    sid = str(it["symbol_id"])
                    pair_rows = conn.execute(
                        """
                        SELECT l.first_commit, c.text, l.canonical_path, COALESCE(cm.commit_order, 0) AS ord
                        FROM lineage l
                        JOIN chunks c ON l.content_hash = c.content_hash
                        LEFT JOIN commits cm ON l.repo = cm.repo AND l.first_commit = cm.commit_sha
                        WHERE l.symbol_id = ? AND (l.first_commit LIKE ? OR l.first_commit LIKE ?)
                        ORDER BY ord ASC
                        """,
                        (sid, f"{c1}%", f"{c2}%"),
                    ).fetchall()
                    if len(pair_rows) >= 2:
                        it["diff_text"] = "\n".join(
                            difflib.unified_diff(
                                str(pair_rows[0][1]).splitlines(),
                                str(pair_rows[-1][1]).splitlines(),
                                fromfile=f"{pair_rows[0][2]}@{str(pair_rows[0][0])[:7]}",
                                tofile=f"{pair_rows[-1][2]}@{str(pair_rows[-1][0])[:7]}",
                                lineterm="",
                            )
                        )
                        it["boost"] = float(it.get("boost", 1.0)) + 3.0

        return base_expanded

    def search(
        self,
        query: str,
        budget: int = 2000,
        mode: str = "auto",
        repo: Optional[str] = None,
        state: str = "auto",  # auto | working | committed
        context_lines: int = 3,
        top_k: int = 35,
    ) -> SearchResponse:
        t0 = time.perf_counter()
        norm_state = (state or "auto").strip().lower()
        working_sig = "committed_only"
        dirty_paths: set[Tuple[str, str]] = set()

        if self.dual_state is not None and norm_state in ("auto", "working"):
            w_info = self.dual_state.refresh(repo_filter=repo)
            working_sig = str(w_info["signature"])
            dirty_paths = self.dual_state.get_dirty_paths(repo_filter=repo)

        cache_key = (
            "chrono",
            norm_state,
            mode,
            repo or "*",
            budget,
            working_sig if norm_state != "committed" else "committed",
            query,
            self.use_reranker,
            self.use_graph_expansion,
            self.use_hierarchical_pruning,
            self.use_two_stage_hier,
            self.use_dependency_edges,
            self.use_temporal_4d,
        )
        if self.hot_cache is not None:
            cached_resp = self.hot_cache.get_query(cache_key)
            if cached_resp is not None:
                # Re-return cloned response with updated warm latency
                warm_ms = round((time.perf_counter() - t0) * 1000.0, 3)
                self.hot_cache.record_token_savings(
                    cached_resp.tokens_used, self._estimate_full_file_tokens(cached_resp.items)
                )
                return SearchResponse(
                    query=cached_resp.query,
                    route=cached_resp.route,
                    route_reason=f"{cached_resp.route_reason}|cache_hit",
                    budget=cached_resp.budget,
                    tokens_used=cached_resp.tokens_used,
                    latency_ms=warm_ms,
                    items=cached_resp.items,
                    context_text=cached_resp.context_text,
                )

        # Explicit DIFF_WORKING or working-tree diff intent
        if self.dual_state is not None and (
            mode.upper() == "DIFF_WORKING"
            or (norm_state == "working" and WORKING_DIFF_RE.search(query))
            or (norm_state == "auto" and WORKING_DIFF_RE.search(query) and dirty_paths)
        ):
            target_repos = [repo] if repo else sorted({r for r, _ in dirty_paths})
            diff_blocks = []
            for rp in target_repos:
                d_txt = self.dual_state.get_working_diff(rp)
                if d_txt:
                    diff_blocks.append(f"### [{rp}] WORKING_TREE vs HEAD\n{d_txt}")
            joined = "\n\n".join(diff_blocks) or "No uncommitted Python changes in WORKING_TREE."
            toks = count_tokens(joined)
            if toks > budget:
                joined = joined[: max(200, int(len(joined) * (budget / max(1, toks))))] + "\n... [truncated]"
                toks = min(budget, count_tokens(joined))
            resp = SearchResponse(
                query=query,
                route="DIFF_WORKING",
                route_reason="dual_state:working_vs_head",
                budget=budget,
                tokens_used=toks,
                latency_ms=round((time.perf_counter() - t0) * 1000.0, 2),
                items=[],
                context_text=joined,
            )
            if self.hot_cache:
                self.hot_cache.put_query(cache_key, resp)
            return resp

        if norm_state == "working" and self.dual_state is not None:
            ordered_candidates = self.dual_state.search_working(query, repo_filter=repo)
            decision = RouteDecision(route="WORKING_TREE", confidence=1.0, reason="state_working_only")
        else:
            decision = route_query(query, mode=mode)
            dense_list = self._dense_rank(query, top_k=80)
            bm25_list = self._bm25_rank(query, top_k=80)
            ranked = self._rrf_merge([dense_list, bm25_list])

            head_only = decision.route == "CURRENT"
            if head_only and self._head_hashes is not None:
                filtered = [(h, s) for h, s in ranked if h in self._head_hashes]
                if filtered:
                    ranked = filtered

            candidate_hashes = [h for h, _ in ranked[:top_k]]
            meta_map = self._fetch_chunk_rows(candidate_hashes, repo_filter=repo, head_only=head_only)
            ordered_candidates = []
            for h, score in ranked:
                if h not in meta_map:
                    continue
                rec = dict(meta_map[h])
                rec["score"] = score
                # In state=auto, suppress stale HEAD chunks for files modified in WORKING_TREE
                if head_only and norm_state == "auto" and (str(rec["repo"]), str(rec["path"])) in dirty_paths:
                    continue
                if (
                    head_only
                    and self.use_hierarchical_pruning
                    and rec["chunk_type"] == "class"
                    and str(rec["symbol_id"]) in self._class_has_methods
                    and int(rec["token_count"]) > 220
                ):
                    continue
                ordered_candidates.append(rec)

            # Overlay live WORKING_TREE chunks in state=auto when CURRENT
            if head_only and norm_state == "auto" and self.dual_state is not None and dirty_paths:
                w_hits = self.dual_state.search_working(query, repo_filter=repo)
                for wh in w_hits:
                    wh["score"] = float(wh["score"]) + 0.35
                ordered_candidates.extend(w_hits)

            if decision.symbol_hints:
                hints_low = [sh.lower() for sh in decision.symbol_hints]
                for rec in ordered_candidates:
                    sname = str(rec["symbol_name"]).lower()
                    if any(h == sname or h.split(".")[-1] == sname.split(".")[-1] for h in hints_low):
                        rec["score"] = float(rec["score"]) + 0.5
                ordered_candidates.sort(key=lambda r: float(r["score"]), reverse=True)

            if head_only:
                if self.use_two_stage_hier:
                    self._apply_two_stage_hierarchical(query, ordered_candidates, top_files=5)
                self._rerank_candidates(query, ordered_candidates, top_n=25)
                ordered_candidates = self._expand_4d_graph_neighbors(
                    ordered_candidates, repo_filter=repo, top_seeds=5
                )
            else:
                lin_items = self._expand_4d_temporal(query, decision, ordered_candidates, repo_filter=repo)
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
            chash = str(rec["content_hash"])
            edge_tag = f" | graph={rec['graph_edge']}" if rec.get("graph_edge") else ""
            state_tag = f" | state={rec['state']}" if rec.get("state") else ""

            if self.hot_cache is not None and chash:
                c_hit = self.hot_cache.get_chunk(chash)
                if c_hit is None:
                    self.hot_cache.put_chunk(
                        chash,
                        {
                            "content_hash": chash,
                            "symbol_name": rec["symbol_name"],
                            "text": raw_text,
                            "token_count": rec["token_count"],
                        },
                    )

            ctx_s, ctx_e, expanded_text = self._read_surrounding_context(
                c_repo, c_sha, c_path, s_line, e_line, raw_text, context_lines=context_lines
            )
            header = (
                f"### [{c_repo}] {c_path}:{ctx_s}-{ctx_e} | symbol={rec['symbol_name']} "
                f"| commit={c_sha[:12] if c_sha.startswith('WORKING') else c_sha[:8]} "
                f"| date={str(rec['date'])[:10]} | msg={str(rec['commit_message'])[:120]}{edge_tag}{state_tag}"
            )
            if diff_text and self.use_temporal_4d:
                block = f"{header}\n--- DIFF ---\n{diff_text}\n--- CODE ---\n{expanded_text}"
            elif diff_text:
                block = f"{header}\n{expanded_text}\n--- DIFF ---\n{diff_text}"
            else:
                block = f"{header}\n{expanded_text}"

            block_tokens = count_tokens(block)
            if packed and tokens_used + block_tokens > budget:
                if diff_text and self.use_temporal_4d:
                    compact_block = f"{header}\n--- DIFF ---\n{diff_text}"
                    c_tok = count_tokens(compact_block)
                    if tokens_used + c_tok <= budget:
                        block = compact_block
                        block_tokens = c_tok
                    else:
                        continue
                else:
                    continue
            elif not packed and block_tokens > budget:
                ratio = max(0.1, (budget - 40) / max(1, block_tokens))
                block = block[: max(120, int(len(block) * ratio))] + "\n... [truncated to fit budget]"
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
                    content_hash=chash,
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

        resp = SearchResponse(
            query=query,
            route=decision.route,
            route_reason=f"chrono4d:{decision.reason}",
            budget=budget,
            tokens_used=tokens_used,
            latency_ms=round((time.perf_counter() - t0) * 1000.0, 2),
            items=packed,
            context_text="\n\n".join(context_blocks),
        )
        if self.hot_cache is not None:
            self.hot_cache.put_query(cache_key, resp)
            self.hot_cache.record_token_savings(tokens_used, self._estimate_full_file_tokens(packed))
        return resp

    # --- Progressive Agentic MCP Methods ---

    def repo_outline(self, repo: str, query: str = "", budget: int = 800, state: str = "auto") -> Dict[str, Any]:
        """D1-D2 hierarchical skeleton + PageRank hotspots + WORKING_TREE dirty summary."""
        dirty = []
        if self.dual_state is not None and state != "committed":
            info = self.dual_state.refresh(repo_filter=repo)
            dirty = info["dirty_files"].get(repo, [])

        with sqlite3.connect(self.db_path) as conn:
            rows = conn.execute(
                """
                SELECT node_id, node_type, path, symbol_name, skeleton_text, pagerank
                FROM graph_nodes
                WHERE repo = ? AND node_type IN ('module', 'class', 'function', 'method')
                ORDER BY pagerank DESC
                LIMIT 120
                """,
                (repo,),
            ).fetchall()

        q_low = query.lower().split()
        ranked_rows = sorted(
            rows,
            key=lambda r: (
                sum(1 for t in q_low if t in f"{r[2]} {r[3]} {r[4]}".lower()),
                float(r[5] or 0.0),
            ),
            reverse=True,
        )
        lines = [f"# Repo Outline: {repo} | dirty_working_files={dirty}"]
        used = count_tokens(lines[0])
        included = []
        for nid, ntype, path, sname, skel, pr in ranked_rows:
            line = f"- [{ntype}] {path} :: {sname} (pr={pr:.3f}) — {skel[:110]}"
            ltok = count_tokens(line)
            if used + ltok > budget:
                continue
            lines.append(line)
            used += ltok
            included.append({"node_id": nid, "type": ntype, "path": path, "symbol": sname, "pagerank": pr})
        return {"repo": repo, "tokens_used": used, "dirty_files": dirty, "nodes": included, "outline_text": "\n".join(lines)}

    def graph_neighborhood(self, symbol_id: str, budget: int = 1500) -> Dict[str, Any]:
        """1-hop D2-D4 neighborhood (CALLS, INHERITS, IMPORTS, CO_CHANGED_WITH) for safe refactoring."""
        with sqlite3.connect(self.db_path) as conn:
            edges = conn.execute(
                """
                SELECT src_id, dst_id, edge_type, dimension, weight, meta
                FROM graph_edges
                WHERE (src_id = ? OR dst_id = ?) AND edge_type IN ('CALLS', 'INHERITS', 'CO_CHANGED_WITH', 'CONTAINS')
                ORDER BY weight DESC
                LIMIT 25
                """,
                (symbol_id, symbol_id),
            ).fetchall()
            neighbor_ids = []
            edge_map = {}
            for src, dst, etype, dim, w, meta in edges:
                other = dst if src == symbol_id else src
                direction = "OUT" if src == symbol_id else "IN"
                if other not in edge_map and not other.startswith(("repo::", "pkg::", "mod::", "ver::")):
                    neighbor_ids.append(other)
                    edge_map[other] = f"{direction}:{etype}({dim},w={w:.2f})"

            blocks = []
            used = 0
            items = []
            if neighbor_ids:
                ph = ",".join("?" for _ in neighbor_ids)
                rows = conn.execute(
                    f"""
                    SELECT o.symbol_id, o.repo, o.path, o.symbol_name, o.start_line, o.end_line, c.text, c.content_hash
                    FROM chunk_occurrences o
                    JOIN chunks c ON o.content_hash = c.content_hash
                    WHERE o.is_head = 1 AND o.symbol_id IN ({ph})
                    """,
                    neighbor_ids,
                ).fetchall()
                for sid, rp, pt, sn, sl, el, txt, chash in rows:
                    blk = f"### [{rp}] {pt}:{sl}-{el} | {sn} | edge={edge_map.get(sid)}\n{txt}"
                    btok = count_tokens(blk)
                    if items and used + btok > budget:
                        continue
                    used += btok
                    blocks.append(blk)
                    items.append({"symbol_id": sid, "path": pt, "lines": f"{sl}-{el}", "edge": edge_map.get(sid)})
        return {"symbol_id": symbol_id, "tokens_used": used, "neighbors": items, "context_text": "\n\n".join(blocks)}

    def impact_analysis(self, symbol_id: str, budget: int = 1500) -> Dict[str, Any]:
        """Blast-radius analyzer: reverse callers, subclasses, and historically co-changed symbols."""
        with sqlite3.connect(self.db_path) as conn:
            in_calls = conn.execute(
                "SELECT src_id, weight FROM graph_edges WHERE dst_id = ? AND edge_type = 'CALLS' ORDER BY weight DESC LIMIT 12",
                (symbol_id,),
            ).fetchall()
            subclasses = conn.execute(
                "SELECT src_id, weight FROM graph_edges WHERE dst_id = ? AND edge_type = 'INHERITS' LIMIT 8",
                (symbol_id,),
            ).fetchall()
            co_changed = conn.execute(
                "SELECT dst_id, weight, meta FROM graph_edges WHERE src_id = ? AND edge_type = 'CO_CHANGED_WITH' ORDER BY weight DESC LIMIT 12",
                (symbol_id,),
            ).fetchall()

        lines = [f"# Blast-Radius Impact Analysis for {symbol_id}"]
        for label, group in [("Callers (CALLS in)", in_calls), ("Subclasses (INHERITS in)", subclasses), ("Co-changed (D4 commits)", co_changed)]:
            lines.append(f"\n## {label} ({len(group)})")
            for row in group:
                lines.append(f"- {row[0]} (weight={row[1]:.2f})")
        text = "\n".join(lines)
        tok = count_tokens(text)
        if tok > budget:
            text = text[: int(len(text) * (budget / max(1, tok)))]
            tok = min(budget, count_tokens(text))
        return {
            "symbol_id": symbol_id,
            "callers": [r[0] for r in in_calls],
            "subclasses": [r[0] for r in subclasses],
            "co_changed": [r[0] for r in co_changed],
            "tokens_used": tok,
            "impact_text": text,
        }

    def symbol_history(self, symbol_id: str, limit: int = 5, budget: int = 1500) -> Dict[str, Any]:
        """Chronological EVOLVES_TO commit diffs + WORKING_TREE delta if dirty."""
        with sqlite3.connect(self.db_path) as conn:
            rows = conn.execute(
                """
                SELECT l.first_commit, l.commit_message, l.author, l.date, l.canonical_path, l.prev_path, c.text
                FROM lineage l
                JOIN chunks c ON l.content_hash = c.content_hash
                LEFT JOIN commits cm ON l.repo = cm.repo AND l.first_commit = cm.commit_sha
                WHERE l.symbol_id = ?
                ORDER BY COALESCE(cm.commit_order, 0) DESC, l.id DESC
                LIMIT ?
                """,
                (symbol_id, limit + 1),
            ).fetchall()
        blocks = []
        used = 0
        versions = []
        for idx, (sha, msg, auth, dt, cpath, prev_p, txt) in enumerate(rows[:limit]):
            diff_str = ""
            if idx + 1 < len(rows):
                diff_str = "\n".join(
                    difflib.unified_diff(
                        rows[idx + 1][6].splitlines(),
                        txt.splitlines(),
                        fromfile=f"{cpath}@{rows[idx + 1][0][:7]}",
                        tofile=f"{cpath}@{sha[:7]}",
                        lineterm="",
                    )
                )
            blk = f"### commit={sha[:8]} | {dt[:10]} | {auth} | prev_path={prev_p or '-'}\nmsg: {msg}\n{diff_str or txt[:500]}"
            btok = count_tokens(blk)
            if versions and used + btok > budget:
                break
            used += btok
            blocks.append(blk)
            versions.append({"commit": sha[:8], "date": dt[:10], "author": auth, "message": msg})
        return {"symbol_id": symbol_id, "tokens_used": used, "versions": versions, "history_text": "\n\n".join(blocks)}

    def session_stats(self) -> Dict[str, Any]:
        """Return live Hot-Chunk Cache, token savings, and WORKING_TREE state telemetry."""
        dirty = self.dual_state.refresh() if self.dual_state else {"dirty_files": {}}
        cache_stats = self.hot_cache.stats() if self.hot_cache else {}
        return {"cache": cache_stats, "working_tree": dirty}
