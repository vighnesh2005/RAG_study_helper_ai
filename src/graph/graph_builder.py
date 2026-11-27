"""Builds the 4D Codebase Graph (Hierarchical + Relational AST + Temporal Git) inside SQLite."""

from __future__ import annotations

import json
import sqlite3
import time
from collections import defaultdict
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple

import tree_sitter_python as tspython
from tree_sitter import Language, Node, Parser

from src.config import INDEX_DIR
from src.indexer.ast_chunker import _extract_docstring, _node_text, _unwrap_decorated

PY_LANGUAGE = Language(tspython.language())


def _collect_calls_and_refs(src_bytes: bytes, node: Node) -> Tuple[Set[str], Set[str]]:
    """Collect called function/method names and referenced attribute/identifier names inside an AST node."""
    calls: Set[str] = set()
    stack = [node]
    while stack:
        cur = stack.pop()
        if cur.type == "call":
            fn_node = cur.child_by_field_name("function")
            if fn_node is not None:
                if fn_node.type == "identifier":
                    calls.add(_node_text(src_bytes, fn_node))
                elif fn_node.type == "attribute":
                    attr = fn_node.child_by_field_name("attribute")
                    obj = fn_node.child_by_field_name("object")
                    if attr is not None:
                        attr_txt = _node_text(src_bytes, attr)
                        calls.add(attr_txt)
                        if obj is not None and obj.type == "identifier":
                            calls.add(f"{_node_text(src_bytes, obj)}.{attr_txt}")
        stack.extend(cur.children)
    return calls, set()


def _collect_imports_and_bases(src_bytes: bytes, root: Node) -> Tuple[Set[str], Dict[str, List[str]]]:
    """Extract imported module/symbol names and class base names from a Python module AST."""
    imports: Set[str] = set()
    bases_by_class: Dict[str, List[str]] = {}

    for child in root.children:
        if child.type == "import_statement":
            for sub in child.children:
                if sub.type == "dotted_name":
                    imports.add(_node_text(src_bytes, sub))
                elif sub.type == "aliased_import":
                    name_n = sub.child_by_field_name("name")
                    if name_n is not None:
                        imports.add(_node_text(src_bytes, name_n))
        elif child.type == "import_from_statement":
            mod_n = child.child_by_field_name("module_name")
            if mod_n is not None:
                imports.add(_node_text(src_bytes, mod_n).lstrip("."))
        actual = _unwrap_decorated(child)
        if actual.type == "class_definition":
            cname_n = actual.child_by_field_name("name")
            sup_n = actual.child_by_field_name("superclasses")
            if cname_n is not None and sup_n is not None:
                cname = _node_text(src_bytes, cname_n)
                bnames: List[str] = []
                for arg in sup_n.children:
                    if arg.type in ("identifier", "attribute"):
                        bnames.append(_node_text(src_bytes, arg).split(".")[-1])
                if bnames:
                    bases_by_class[cname] = bnames
    return imports, bases_by_class


def _compute_pagerank(nodes: List[str], edges: List[Tuple[str, str, float]], iters: int = 15, d: float = 0.85) -> Dict[str, float]:
    if not nodes:
        return {}
    n = len(nodes)
    out_links: Dict[str, List[Tuple[str, float]]] = defaultdict(list)
    out_weight: Dict[str, float] = defaultdict(float)
    for u, v, w in edges:
        if u != v:
            out_links[u].append((v, w))
            out_weight[u] += w
    pr = {u: 1.0 / n for u in nodes}
    for _ in range(iters):
        new_pr = {u: (1.0 - d) / n for u in nodes}
        for u, links in out_links.items():
            tot = out_weight[u]
            if tot <= 0:
                continue
            share = d * pr[u] / tot
            for v, w in links:
                if v in new_pr:
                    new_pr[v] += share * w
        pr = new_pr
    # Normalize to [0, 1]
    mx = max(pr.values()) if pr else 1.0
    if mx > 0:
        pr = {k: round(v / mx, 6) for k, v in pr.items()}
    return pr


class Graph4DBuilder:
    """Constructs the 4D Graph (Hierarchical + Relational + Temporal) from indexed repos."""

    def __init__(self, index_dir: Path = INDEX_DIR) -> None:
        self.index_dir = Path(index_dir)
        self.db_path = self.index_dir / "versionrag.sqlite"
        self.stats_path = self.index_dir / "graph4d_stats.json"
        self._init_schema()

    def _init_schema(self) -> None:
        with sqlite3.connect(self.db_path) as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS graph_nodes (
                    node_id TEXT PRIMARY KEY,
                    node_type TEXT NOT NULL,
                    repo TEXT NOT NULL,
                    path TEXT NOT NULL,
                    symbol_name TEXT NOT NULL,
                    content_hash TEXT DEFAULT '',
                    skeleton_text TEXT DEFAULT '',
                    pagerank REAL DEFAULT 0.0
                );
                CREATE TABLE IF NOT EXISTS graph_edges (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    repo TEXT NOT NULL,
                    src_id TEXT NOT NULL,
                    dst_id TEXT NOT NULL,
                    edge_type TEXT NOT NULL,
                    dimension TEXT NOT NULL,
                    weight REAL DEFAULT 1.0,
                    meta TEXT DEFAULT ''
                );
                CREATE INDEX IF NOT EXISTS idx_ge_src ON graph_edges(src_id, edge_type);
                CREATE INDEX IF NOT EXISTS idx_ge_dst ON graph_edges(dst_id, edge_type);
                CREATE INDEX IF NOT EXISTS idx_gn_repo ON graph_nodes(repo, node_type);
                """
            )

    def build(self) -> Dict[str, object]:
        t0 = time.perf_counter()
        parser = Parser(PY_LANGUAGE)

        with sqlite3.connect(self.db_path) as conn:
            conn.execute("DELETE FROM graph_nodes")
            conn.execute("DELETE FROM graph_edges")
            repos = conn.execute("SELECT repo, repo_path FROM repos").fetchall()
            head_occs = conn.execute(
                """
                SELECT o.repo, o.path, o.symbol_id, o.symbol_name, o.chunk_type, o.content_hash,
                       c.signature, c.docstring
                FROM chunk_occurrences o
                JOIN chunks c ON o.content_hash = c.content_hash
                WHERE o.is_head = 1
                """
            ).fetchall()
            lineage_rows = conn.execute(
                """
                SELECT l.repo, l.symbol_id, l.canonical_path, l.symbol_name, l.content_hash,
                       l.first_commit, l.last_commit, l.prev_path, COALESCE(cm.commit_order, 0) AS ord
                FROM lineage l
                LEFT JOIN commits cm ON l.repo = cm.repo AND l.first_commit = cm.commit_sha
                ORDER BY l.repo, l.symbol_id, ord ASC, l.id ASC
                """
            ).fetchall()

        nodes: Dict[str, Tuple[str, str, str, str, str, str]] = {}
        edges: List[Tuple[str, str, str, str, str, float, str]] = []

        # Lookup maps per repo for resolving CALLS, INHERITS, IMPORTS
        symbols_by_short_name: Dict[Tuple[str, str], List[str]] = defaultdict(list)
        classes_by_name: Dict[Tuple[str, str], List[str]] = defaultdict(list)
        module_nodes_by_modpath: Dict[Tuple[str, str], str] = {}
        head_hashes_by_sid: Dict[str, str] = {}

        # 1. D1-D2 Hierarchical Nodes & CONTAINS edges
        for repo, _ in repos:
            rnode = f"repo::{repo}"
            nodes[rnode] = ("repo", repo, "", repo, "", f"Repository {repo}")

        for repo, rel_path, sid, sname, ctype, chash, sig, doc in head_occs:
            head_hashes_by_sid[sid] = chash
            parts = rel_path.split("/")
            parent_id = f"repo::{repo}"
            cur_dir = ""
            for d in parts[:-1]:
                cur_dir = f"{cur_dir}/{d}" if cur_dir else d
                dnode = f"pkg::{repo}::{cur_dir}"
                if dnode not in nodes:
                    nodes[dnode] = ("package", repo, cur_dir, d, "", f"Package {cur_dir}")
                    edges.append((repo, parent_id, dnode, "CONTAINS", "D1_HIER", 1.0, ""))
                parent_id = dnode

            mnode = f"mod::{repo}::{rel_path}"
            if mnode not in nodes:
                nodes[mnode] = ("module", repo, rel_path, Path(rel_path).stem, "", f"Module {rel_path}")
                edges.append((repo, parent_id, mnode, "CONTAINS", "D1_HIER", 1.0, ""))
                mod_dotted = rel_path[:-3].replace("/", ".").removesuffix(".__init__")
                module_nodes_by_modpath[(repo, mod_dotted)] = mnode
                module_nodes_by_modpath[(repo, Path(rel_path).stem)] = mnode

            if ctype == "module":
                continue

            skel = f"{sig}: {doc[:160]}" if doc else sig
            nodes[sid] = (ctype, repo, rel_path, sname, chash, skel)
            if ctype == "method" and "." in sname:
                cls_name = sname.split(".", 1)[0]
                cls_sid = f"{repo}::{rel_path}::{cls_name}"
                edges.append((repo, cls_sid, sid, "CONTAINS", "D2_HIER", 1.0, ""))
            else:
                edges.append((repo, mnode, sid, "CONTAINS", "D2_HIER", 1.0, ""))

            short = sname.split(".")[-1]
            symbols_by_short_name[(repo, sname)].append(sid)
            symbols_by_short_name[(repo, short)].append(sid)
            if ctype == "class":
                classes_by_name[(repo, sname)].append(sid)

        # 2. D3 Relational AST edges (CALLS, INHERITS, IMPORTS) from HEAD files
        head_files_by_repo: Dict[str, Set[str]] = defaultdict(set)
        for repo, rel_path, *_ in head_occs:
            head_files_by_repo[repo].add(rel_path)

        for repo, repo_path_str in repos:
            rpath = Path(repo_path_str)
            for rel_path in sorted(head_files_by_repo[repo]):
                fpath = rpath / rel_path
                if not fpath.exists():
                    continue
                src = fpath.read_text(encoding="utf-8", errors="replace")
                src_bytes = src.encode("utf-8", errors="replace")
                tree = parser.parse(src_bytes)
                root = tree.root_node

                mnode = f"mod::{repo}::{rel_path}"
                imports, bases_by_class = _collect_imports_and_bases(src_bytes, root)
                for imp in imports:
                    target_m = module_nodes_by_modpath.get((repo, imp)) or module_nodes_by_modpath.get(
                        (repo, imp.split(".")[-1])
                    )
                    if target_m and target_m != mnode:
                        edges.append((repo, mnode, target_m, "IMPORTS", "D3_REL", 0.7, imp))

                for cname, bnames in bases_by_class.items():
                    cls_sid = f"{repo}::{rel_path}::{cname}"
                    if cls_sid not in nodes:
                        continue
                    for b in bnames:
                        for base_sid in classes_by_name.get((repo, b), []):
                            if base_sid != cls_sid:
                                edges.append((repo, cls_sid, base_sid, "INHERITS", "D3_REL", 0.9, b))

                # Function & method CALLS
                for child in root.children:
                    actual = _unwrap_decorated(child)
                    if actual.type == "function_definition":
                        fn_n = actual.child_by_field_name("name")
                        if fn_n is None:
                            continue
                        caller_sid = f"{repo}::{rel_path}::{_node_text(src_bytes, fn_n)}"
                        calls, _ = _collect_calls_and_refs(src_bytes, actual)
                        for callee_name in calls:
                            for target_sid in symbols_by_short_name.get((repo, callee_name), [])[:3]:
                                if target_sid != caller_sid:
                                    edges.append((repo, caller_sid, target_sid, "CALLS", "D3_REL", 0.85, callee_name))
                    elif actual.type == "class_definition":
                        cname_n = actual.child_by_field_name("name")
                        body_n = actual.child_by_field_name("body")
                        if cname_n is None or body_n is None:
                            continue
                        cname = _node_text(src_bytes, cname_n)
                        for member in body_n.children:
                            m_act = _unwrap_decorated(member)
                            if m_act.type == "function_definition":
                                mn_n = m_act.child_by_field_name("name")
                                if mn_n is None:
                                    continue
                                mname = _node_text(src_bytes, mn_n)
                                caller_sid = f"{repo}::{rel_path}::{cname}.{mname}"
                                calls, _ = _collect_calls_and_refs(src_bytes, m_act)
                                for callee_name in calls:
                                    # Prefer same-class self.foo resolution first
                                    if callee_name.startswith("self."):
                                        same_cls = f"{repo}::{rel_path}::{cname}.{callee_name.split('.', 1)[1]}"
                                        if same_cls in nodes and same_cls != caller_sid:
                                            edges.append((repo, caller_sid, same_cls, "CALLS", "D3_REL", 1.0, callee_name))
                                            continue
                                    for target_sid in symbols_by_short_name.get((repo, callee_name), [])[:3]:
                                        if target_sid != caller_sid:
                                            edges.append((repo, caller_sid, target_sid, "CALLS", "D3_REL", 0.85, callee_name))

        # 3. D4 Temporal Git edges (EVOLVES_TO, RENAMED_FROM, CO_CHANGED_WITH)
        by_sid_lin: Dict[str, List[Tuple]] = defaultdict(list)
        by_commit_sids: Dict[Tuple[str, str], Set[str]] = defaultdict(set)
        for row in lineage_rows:
            repo, sid, cpath, sname, chash, f_sha, l_sha, prev_p, ord_i = row
            by_sid_lin[sid].append(row)
            if sid in nodes:
                by_commit_sids[(repo, f_sha)].add(sid)
            if prev_p:
                edges.append((repo, sid, f"{repo}::{prev_p}::{sname}", "RENAMED_FROM", "D4_TEMP", 0.9, f_sha[:8]))

        for sid, vers in by_sid_lin.items():
            for i in range(len(vers) - 1):
                r_old, r_new = vers[i], vers[i + 1]
                v_old = f"ver::{sid}::{r_old[4][:12]}"
                v_new = f"ver::{sid}::{r_new[4][:12]}"
                edges.append((r_new[0], v_old, v_new, "EVOLVES_TO", "D4_TEMP", 1.0, r_new[5][:8]))

        co_counts: Dict[Tuple[str, str, str], int] = defaultdict(int)
        for (repo, _), sids in by_commit_sids.items():
            if len(sids) < 2 or len(sids) > 12:
                continue
            s_list = sorted(sids)
            for i in range(len(s_list)):
                for j in range(i + 1, len(s_list)):
                    co_counts[(repo, s_list[i], s_list[j])] += 1

        for (repo, u, v), cnt in co_counts.items():
            w = min(1.0, 0.4 + 0.2 * cnt)
            edges.append((repo, u, v, "CO_CHANGED_WITH", "D4_TEMP", w, str(cnt)))
            edges.append((repo, v, u, "CO_CHANGED_WITH", "D4_TEMP", w, str(cnt)))

        # Compute PageRank over symbol/module nodes using D2+D3+D4 structural & co-change edges
        pr_edges = [
            (src, dst, w)
            for _, src, dst, etype, _, w, _ in edges
            if etype in ("CALLS", "INHERITS", "IMPORTS", "CO_CHANGED_WITH", "CONTAINS")
        ]
        pr_scores = _compute_pagerank(list(nodes.keys()), pr_edges)

        with sqlite3.connect(self.db_path) as conn:
            conn.executemany(
                """
                INSERT INTO graph_nodes
                (node_id, node_type, repo, path, symbol_name, content_hash, skeleton_text, pagerank)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (nid, nt, rp, pt, sn, ch, sk, pr_scores.get(nid, 0.0))
                    for nid, (nt, rp, pt, sn, ch, sk) in nodes.items()
                ],
            )
            conn.executemany(
                """
                INSERT INTO graph_edges
                (repo, src_id, dst_id, edge_type, dimension, weight, meta)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                edges,
            )

        by_dim: Dict[str, int] = defaultdict(int)
        by_type: Dict[str, int] = defaultdict(int)
        for _, _, _, etype, dim, _, _ in edges:
            by_dim[dim] += 1
            by_type[etype] += 1

        stats = {
            "total_nodes": len(nodes),
            "total_edges": len(edges),
            "edges_by_dimension": dict(by_dim),
            "edges_by_type": dict(by_type),
            "build_time_sec": round(time.perf_counter() - t0, 2),
        }
        self.stats_path.write_text(json.dumps(stats, indent=2), encoding="utf-8")
        return stats


def main() -> None:
    stats = Graph4DBuilder().build()
    print(json.dumps(stats, indent=2))


if __name__ == "__main__":
    main()
