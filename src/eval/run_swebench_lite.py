"""External Benchmark: 30-instance SWE-bench Lite Function & File Localization."""

from __future__ import annotations

import argparse
import json
import pickle
import re
import sqlite3
import subprocess
import time
import urllib.request
from collections import defaultdict
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple

import faiss
import numpy as np
from rank_bm25 import BM25Okapi
from sentence_transformers import CrossEncoder, SentenceTransformer

from src.config import BENCHMARK_DIR, DATA_DIR, EMBEDDING_MODEL, RANDOM_SEED, RESULTS_DIR, ensure_dirs
from src.eval.run_experiments import _f1_score, bootstrap_ci
from src.graph.graph_builder import Graph4DBuilder
from src.indexer.ast_chunker import chunk_python_ast, chunk_python_sliding_window, count_tokens
from src.indexer.git_indexer import GitBatchReader, tokenize_code

TARGET_COUNTS = {
    "psf/requests": 6,
    "pallets/flask": 3,
    "mwaskom/seaborn": 4,
    "pylint-dev/pylint": 6,
    "pytest-dev/pytest": 11,
}

HUNK_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")


def _run_git(repo_dir: Path, args: List[str]) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", "-C", str(repo_dir), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )


def parse_patch_targets(patch_text: str) -> Dict[str, Set[int]]:
    """Return {rel_path: set_of_old_line_numbers} modified by a SWE-bench gold patch."""
    targets: Dict[str, Set[int]] = defaultdict(set)
    cur_file: Optional[str] = None
    old_line = 0
    for line in patch_text.splitlines():
        if line.startswith("diff --git "):
            cur_file = None
        elif line.startswith("--- a/"):
            cand = line[6:].strip()
            cur_file = cand if cand.endswith(".py") else None
        elif line.startswith("+++ b/"):
            if cur_file is None:
                cand = line[6:].strip()
                if cand.endswith(".py") and cand != "/dev/null":
                    cur_file = cand
        elif cur_file and line.startswith("@@ "):
            m = HUNK_RE.match(line)
            if m:
                old_line = int(m.group(1))
        elif cur_file:
            if line.startswith("-") and not line.startswith("---"):
                targets[cur_file].add(old_line)
                old_line += 1
            elif line.startswith("+") and not line.startswith("+++"):
                targets[cur_file].add(max(1, old_line))
            elif line.startswith(" "):
                old_line += 1
    return {k: v for k, v in targets.items() if k and not k.startswith("tests/")}


def fetch_swebench_30(cache_path: Path = BENCHMARK_DIR / "swebench_lite_30.jsonl") -> List[Dict[str, object]]:
    if cache_path.exists():
        return [json.loads(ln) for ln in cache_path.read_text(encoding="utf-8").splitlines() if ln.strip()]

    picked: Dict[str, List[Dict[str, object]]] = defaultdict(list)
    for offset in (0, 100, 200):
        url = f"https://datasets-server.huggingface.co/rows?dataset=princeton-nlp%2FSWE-bench_Lite&config=default&split=test&offset={offset}&length=100"
        with urllib.request.urlopen(url, timeout=20) as resp:
            rows = json.loads(resp.read().decode("utf-8")).get("rows", [])
        for item in rows:
            row = item["row"]
            repo = row["repo"]
            if repo in TARGET_COUNTS and len(picked[repo]) < TARGET_COUNTS[repo]:
                targets = parse_patch_targets(row["patch"])
                if not targets:
                    continue
                picked[repo].append(
                    {
                        "instance_id": row["instance_id"],
                        "repo": repo,
                        "base_commit": row["base_commit"],
                        "problem_statement": row["problem_statement"],
                        "patch_targets": {k: sorted(v) for k, v in targets.items()},
                    }
                )

    out = [inst for repo in sorted(picked) for inst in picked[repo]]
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    with cache_path.open("w", encoding="utf-8") as f:
        for r in out:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    return out


def ensure_swebench_repo(repo_slug: str, commits: List[str]) -> Path:
    short = repo_slug.replace("/", "__")
    dest = DATA_DIR / "swebench_repos" / short
    dest.parent.mkdir(parents=True, exist_ok=True)
    if not dest.exists():
        subprocess.run(
            ["git", "clone", "--filter=blob:none", "--no-checkout", f"https://github.com/{repo_slug}.git", str(dest)],
            capture_output=True,
            text=True,
            check=True,
        )
    for sha in commits:
        chk = _run_git(dest, ["cat-file", "-e", f"{sha}^{{commit}}"])
        if chk.returncode != 0:
            _run_git(dest, ["fetch", "--depth", "1", "origin", sha])
    return dest


def evaluate_swebench_lite(budgets: Tuple[int, ...] = (2000, 4000)) -> Dict[str, object]:
    ensure_dirs()
    t0 = time.perf_counter()
    instances = fetch_swebench_30()
    by_repo: Dict[str, List[Dict[str, object]]] = defaultdict(list)
    for inst in instances:
        by_repo[str(inst["repo"])].append(inst)

    try:
        embedder = SentenceTransformer(
            EMBEDDING_MODEL, device="cpu", local_files_only=True, trust_remote_code=True
        )
    except Exception:
        embedder = SentenceTransformer(EMBEDDING_MODEL, device="cpu", trust_remote_code=True)
    try:
        reranker = CrossEncoder("cross-encoder/ms-marco-MiniLM-L-12-v2", device="cpu", local_files_only=True)
    except Exception:
        reranker = CrossEncoder("cross-encoder/ms-marco-MiniLM-L-12-v2", device="cpu")

    systems_list = [
        "full_file_grep",
        "grep_sliding_window",
        "repo_map_pagerank",
        "dense_snapshot",
        "bm25_only",
        "versionrag_flat",
        "chronograph_no_rerank",
        "chronograph_msmarco",
        "chronographrag",
    ]
    raw_records: List[Dict[str, object]] = []
    agg: Dict[str, Dict[str, List[Dict[str, float]]]] = {
        s: {str(b): [] for b in budgets} for s in systems_list
    }

    for repo_slug, repo_insts in sorted(by_repo.items()):
        shas = sorted({str(i["base_commit"]) for i in repo_insts})
        repo_dir = ensure_swebench_repo(repo_slug, shas)
        try:
            for inst in repo_insts:
                sha = str(inst["base_commit"])
                query = f"{repo_slug}: {str(inst['problem_statement'])[:1000]}"
                q_tokens = set(tokenize_code(query))
                patch_targets: Dict[str, List[int]] = inst["patch_targets"]  # type: ignore[assignment]
                gt_paths = set(patch_targets.keys())

                # Checkout base_commit once (blobless clone fetches commit tree+blobs in one batch)
                _run_git(repo_dir, ["checkout", "-f", sha])
                ls_res = _run_git(repo_dir, ["ls-tree", "-r", "--name-only", sha])
                py_files = [
                    p.strip()
                    for p in ls_res.stdout.splitlines()
                    if p.strip().endswith(".py")
                    and not p.startswith(("test/", "tests/", "doc/", "docs/", "testing/"))
                    and "/tests/" not in p
                ]

                file_texts: Dict[str, str] = {}
                ast_chunks = []
                win_chunks = []
                gt_sids: Set[str] = set()
                gt_full_tokens = 0

                for p in py_files:
                    fpath = repo_dir / p
                    if not fpath.exists():
                        continue
                    src = fpath.read_text(encoding="utf-8", errors="replace")
                    file_texts[p] = src
                    if p in gt_paths:
                        gt_full_tokens += count_tokens(src)
                    chunks = chunk_python_ast(repo_slug, p, src)
                    ast_chunks.extend(chunks)
                    win_chunks.extend(chunk_python_sliding_window(repo_slug, p, src, window_lines=40, stride_lines=20))
                    if p in patch_targets:
                        tlines = set(patch_targets[p])
                        for ch in chunks:
                            if ch.chunk_type in ("function", "method") and not tlines.isdisjoint(range(ch.start_line, ch.end_line + 1)):
                                gt_sids.add(ch.symbol_id)
                        if not any(s.startswith(f"{repo_slug}::{p}::") for s in gt_sids):
                            for ch in chunks:
                                if not tlines.isdisjoint(range(ch.start_line, ch.end_line + 1)):
                                    gt_sids.add(ch.symbol_id)

                if not ast_chunks or not gt_sids:
                    continue

                # Build lightweight per-instance AST graph edges (CONTAINS + CALLS + CO_CHANGED proxy)
                import tree_sitter_python as tspython
                from tree_sitter import Language, Parser
                from src.graph.graph_builder import _collect_calls_and_refs, _collect_imports_and_bases, _compute_pagerank

                parser = Parser(Language(tspython.language()))
                sym_by_short: Dict[str, List[str]] = defaultdict(list)
                class_has_methods: Set[str] = set()
                for ch in ast_chunks:
                    if ch.chunk_type != "module":
                        sym_by_short[ch.symbol_name].append(ch.symbol_id)
                        sym_by_short[ch.symbol_name.split(".")[-1]].append(ch.symbol_id)
                    if ch.chunk_type == "method" and "." in ch.symbol_name:
                        cls_sid = f"{repo_slug}::{ch.path}::{ch.symbol_name.split('.', 1)[0]}"
                        class_has_methods.add(cls_sid)

                g_edges: List[Tuple[str, str, float]] = []
                g_adj: Dict[str, List[Tuple[str, str, float]]] = defaultdict(list)
                mod_to_path: Dict[str, str] = {}
                for p in file_texts:
                    stem = p[:-3].replace("/", ".")
                    mod_to_path[stem] = p
                    mod_to_path[Path(p).stem] = p
                file_imports: Dict[str, Set[str]] = defaultdict(set)
                for p, src in file_texts.items():
                    sbytes = src.encode("utf-8", errors="replace")
                    tree = parser.parse(sbytes)
                    imp_names, bases_by_cls = _collect_imports_and_bases(sbytes, tree.root_node)
                    for imp in imp_names:
                        target_p = mod_to_path.get(imp) or mod_to_path.get(imp.split(".")[-1])
                        if target_p and target_p != p:
                            file_imports[p].add(target_p)
                            file_imports[target_p].add(p)
                    for cname, bnames in bases_by_cls.items():
                        csid = f"{repo_slug}::{p}::{cname}"
                        for b in bnames:
                            for t in sym_by_short.get(b, [])[:2]:
                                if t != csid:
                                    g_edges.append((csid, t, 0.9))
                                    g_adj[csid].append((t, "INHERITS", 0.9))
                                    g_adj[t].append((csid, "INHERITS", 0.9))
                    calls, _ = _collect_calls_and_refs(sbytes, tree.root_node)
                    file_syms = [ch.symbol_id for ch in ast_chunks if ch.path == p and ch.chunk_type in ("function", "method")]
                    for ch in ast_chunks:
                        if ch.path == p and ch.chunk_type in ("function", "method"):
                            for fs in file_syms:
                                if fs != ch.symbol_id:
                                    g_edges.append((ch.symbol_id, fs, 0.55))
                                    g_adj[ch.symbol_id].append((fs, "CONTAINS_SIB", 0.55))
                            for c_name in calls:
                                if c_name in ch.text:
                                    for t in sym_by_short.get(c_name, [])[:2]:
                                        if t != ch.symbol_id:
                                            g_edges.append((ch.symbol_id, t, 0.85))
                                            g_adj[ch.symbol_id].append((t, "CALLS", 0.85))
                                            g_adj[t].append((ch.symbol_id, "CALLS", 0.85))

                pr = _compute_pagerank([c.symbol_id for c in ast_chunks], g_edges)

                # Encode query & AST chunks once per instance
                docs = [f"{c.path} {c.symbol_name}\n{c.docstring}\n{c.text[:1500]}" for c in ast_chunks]
                doc_vecs = embedder.encode(docs, batch_size=64, normalize_embeddings=True, convert_to_numpy=True, show_progress_bar=False).astype(np.float32)
                q_vec = embedder.encode([query], normalize_embeddings=True, convert_to_numpy=True, show_progress_bar=False).astype(np.float32)[0]
                dense_scores = doc_vecs @ q_vec

                bm25 = BM25Okapi([tokenize_code(f"{c.path} {c.symbol_name} {c.docstring} {c.text}") for c in ast_chunks])
                bm25_scores = bm25.get_scores(tokenize_code(query))

                dense_rank = np.argsort(dense_scores)[::-1]
                bm25_rank = np.argsort(bm25_scores)[::-1]
                rrf: Dict[int, float] = defaultdict(float)
                for rk, i in enumerate(dense_rank[:80], start=1):
                    rrf[int(i)] += 1.0 / (60 + rk)
                for rk, i in enumerate(bm25_rank[:80], start=1):
                    rrf[int(i)] += 1.0 / (60 + rk)
                hybrid_order = sorted(rrf, key=lambda i: rrf[i], reverse=True)

                # Cross-encoder rerank top-25 AST candidates (non-bloated)
                pruned_order = [
                    i for i in hybrid_order
                    if not (ast_chunks[i].chunk_type == "class" and ast_chunks[i].symbol_id in class_has_methods and ast_chunks[i].token_count > 220)
                ]
                ce_head = pruned_order[:25]
                ce_scores = reranker.predict([(query, f"{ast_chunks[i].path} | {ast_chunks[i].symbol_name}\n{ast_chunks[i].text[:1100]}") for i in ce_head], show_progress_bar=False)
                ce_map = {i: float(sc) for i, sc in zip(ce_head, ce_scores)}

                def pack_and_score(sys_name: str, ranked_items: List[Tuple[str, str, str, str, int]], budget: int) -> Dict[str, float]:
                    used = 0
                    packed = []
                    for sid, p, sname, txt, btok in ranked_items:
                        if packed and used + btok > budget:
                            continue
                        if not packed and btok > budget:
                            btok = budget
                        used += btok
                        packed.append((sid, p, sname, txt))
                        if used >= budget:
                            break
                    f_rec = 1.0 if any(p in gt_paths for _, p, _, _ in packed) else 0.0
                    f_hits = sum(1 for _, p, _, _ in packed if p in gt_paths)
                    f_prec = (f_hits / len(packed)) if packed else 0.0
                    s_rec = 0.0
                    s_hits = 0
                    mrr = 0.0
                    for rk, (sid, p, _, txt) in enumerate(packed, start=1):
                        hit = sid in gt_sids or (p in gt_paths and any(g.split("::")[-1].split(".")[-1] in txt for g in gt_sids))
                        if hit:
                            s_hits += 1
                            if s_rec == 0.0:
                                s_rec = 1.0
                                mrr = 1.0 / rk
                    s_prec = (s_hits / len(packed)) if packed else 0.0
                    s_f1 = _f1_score(s_prec, s_rec)
                    return {
                        "file_recall": f_rec,
                        "file_precision": f_prec,
                        "sym_recall": s_rec,
                        "sym_precision": s_prec,
                        "sym_f1": s_f1,
                        "mrr": mrr,
                        "tokens_used": float(used),
                        "gt_full_tokens": float(gt_full_tokens),
                    }

                # Build ranked lists for all 8 systems
                full_files_ranked = sorted(
                    [
                        (
                            f"{repo_slug}::{p}::<file>",
                            p,
                            "<file>",
                            src,
                            count_tokens(f"### {p}\n{src}"),
                            len(q_tokens & set(tokenize_code(f"{p} {src}"))) + sum(2 for qt in q_tokens if len(qt) > 2 and qt in p.lower()),
                        )
                        for p, src in file_texts.items()
                    ],
                    key=lambda x: x[5],
                    reverse=True,
                )
                win_ranked = sorted(
                    [
                        (w.symbol_id, w.path, w.symbol_name, w.text, w.token_count + 15, len(q_tokens & set(tokenize_code(f"{w.path} {w.text}"))))
                        for w in win_chunks
                    ],
                    key=lambda x: x[5],
                    reverse=True,
                )
                repomap_ranked = sorted(
                    [
                        (
                            c.symbol_id,
                            c.path,
                            c.symbol_name,
                            c.text if idx_c < 3 else f"# {c.signature}: {c.docstring[:120]}",
                            count_tokens(c.text if idx_c < 3 else f"# {c.signature}: {c.docstring[:120]}") + 15,
                            0.70 * (len(q_tokens & set(tokenize_code(f"{c.path} {c.symbol_name} {c.text[:400]}"))) / max(1, len(q_tokens))) + 0.30 * pr.get(c.symbol_id, 0.0),
                        )
                        for idx_c, c in enumerate(ast_chunks)
                        if c.chunk_type != "module"
                    ],
                    key=lambda x: x[5],
                    reverse=True,
                )

                # Graph expansion without reranker & with reranker
                def graph_expand(base_indices: List[int], score_fn) -> List[Tuple[str, str, str, str, int]]:
                    idx_by_sid = {c.symbol_id: i for i, c in enumerate(ast_chunks)}
                    sc_by_idx: Dict[int, float] = {i: score_fn(i) for i in base_indices[:35]}
                    for rk, i in enumerate(base_indices[:5]):
                        sid = ast_chunks[i].symbol_id
                        base_s = sc_by_idx[i] / (1.0 + 0.25 * rk)
                        for nb_sid, _, w in g_adj.get(sid, []):
                            ni = idx_by_sid.get(nb_sid)
                            if ni is None:
                                continue
                            if ast_chunks[ni].chunk_type == "class" and nb_sid in class_has_methods and ast_chunks[ni].token_count > 220:
                                continue
                            cand_s = base_s * w * 0.75 + 0.08 * pr.get(nb_sid, 0.0)
                            if cand_s > sc_by_idx.get(ni, -1e9):
                                sc_by_idx[ni] = cand_s
                    final_idx = sorted(sc_by_idx, key=lambda i: sc_by_idx[i], reverse=True)
                    return [(ast_chunks[i].symbol_id, ast_chunks[i].path, ast_chunks[i].symbol_name, ast_chunks[i].text, ast_chunks[i].token_count + 18) for i in final_idx]

                # Two-Stage Hierarchical File Scoring (Stage 1: aggregate chunks + path + PageRank + IMPORTS)
                file_chunk_rrfs: Dict[str, List[float]] = defaultdict(list)
                file_max_pr: Dict[str, float] = defaultdict(float)
                for idx_i in pruned_order[:80]:
                    ch_i = ast_chunks[idx_i]
                    file_chunk_rrfs[ch_i.path].append(rrf[idx_i] * 20.0)
                    file_max_pr[ch_i.path] = max(file_max_pr[ch_i.path], pr.get(ch_i.symbol_id, 0.0))

                base_file_sc: Dict[str, float] = {}
                for fp, scs in file_chunk_rrfs.items():
                    scs_s = sorted(scs, reverse=True)
                    p_toks = set(tokenize_code(fp))
                    base_file_sc[fp] = (
                        scs_s[0]
                        + 0.35 * sum(scs_s[1:4])
                        + 0.015 * len(q_tokens & p_toks)
                        + 0.12 * file_max_pr[fp]
                    )
                prop_file_sc: Dict[str, float] = dict(base_file_sc)
                for src_fp, src_sc in sorted(base_file_sc.items(), key=lambda kv: kv[1], reverse=True)[:5]:
                    for nb_fp in file_imports.get(src_fp, ()):
                        if nb_fp in base_file_sc:
                            prop_file_sc[nb_fp] = prop_file_sc.get(nb_fp, 0.0) + 0.22 * src_sc
                top5_files = sorted(prop_file_sc.items(), key=lambda kv: kv[1], reverse=True)[:5]
                max_fsc = max(1e-6, top5_files[0][1]) if top5_files else 1.0
                file_boost: Dict[str, float] = {
                    fp: 0.09 * (sc / max_fsc) + (0.05 / (1.0 + 0.5 * rk))
                    for rk, (fp, sc) in enumerate(top5_files)
                }
                raw_hier = sorted(
                    pruned_order,
                    key=lambda i: rrf[i] * 20.0 + file_boost.get(ast_chunks[i].path, 0.0) + 0.10 * pr.get(ast_chunks[i].symbol_id, 0.0),
                    reverse=True,
                )
                # Diversity-aware Stage-2 weighting: preserve top chunks per file while preventing a single file from monopolizing the 2k budget
                seen_per_file: Dict[str, int] = defaultdict(int)
                hier_scores: Dict[int, float] = {}
                for i in raw_hier:
                    fp = ast_chunks[i].path
                    cnt = seen_per_file[fp]
                    seen_per_file[fp] = cnt + 1
                    raw_sc = rrf[i] * 20.0 + file_boost.get(fp, 0.0) + 0.10 * pr.get(ast_chunks[i].symbol_id, 0.0)
                    hier_scores[i] = raw_sc if cnt < 2 else raw_sc * 0.72
                hier_order = sorted(raw_hier, key=lambda i: hier_scores[i], reverse=True)

                lists = {
                    "full_file_grep": [(a, b, c, d, e) for a, b, c, d, e, _ in full_files_ranked[:25]],
                    "grep_sliding_window": [(a, b, c, d, e) for a, b, c, d, e, _ in win_ranked[:40]],
                    "repo_map_pagerank": [(a, b, c, d, e) for a, b, c, d, e, _ in repomap_ranked[:50]],
                    "dense_snapshot": [(ast_chunks[i].symbol_id, ast_chunks[i].path, ast_chunks[i].symbol_name, ast_chunks[i].text, ast_chunks[i].token_count + 18) for i in dense_rank[:40]],
                    "bm25_only": [(ast_chunks[i].symbol_id, ast_chunks[i].path, ast_chunks[i].symbol_name, ast_chunks[i].text, ast_chunks[i].token_count + 18) for i in bm25_rank[:40]],
                    "versionrag_flat": [(ast_chunks[i].symbol_id, ast_chunks[i].path, ast_chunks[i].symbol_name, ast_chunks[i].text, ast_chunks[i].token_count + 18) for i in hybrid_order[:40]],
                    "chronograph_no_rerank": graph_expand(pruned_order, lambda i: rrf[i] * 20.0 + 0.10 * pr.get(ast_chunks[i].symbol_id, 0.0)),
                    "chronograph_msmarco": graph_expand(ce_head, lambda i: 0.70 / (1.0 + np.exp(-np.clip(ce_map.get(i, -5.0), -12, 12))) + 0.20 * rrf[i] * 20.0 + 0.10 * pr.get(ast_chunks[i].symbol_id, 0.0)),
                    "chronographrag": graph_expand(hier_order, lambda i: hier_scores[i]),
                }

                for b in budgets:
                    for sname, rlist in lists.items():
                        sc = pack_and_score(sname, rlist, b)
                        agg[sname][str(b)].append(sc)
                        raw_records.append({"instance_id": inst["instance_id"], "repo": repo_slug, "system": sname, "budget": b, **sc})
                print(f"  [SWE-bench Lite] {inst['instance_id']} evaluated (gt_sids={len(gt_sids)})", flush=True)
        except Exception as exc:
            print(f"  [SWE-bench Lite ERR] {repo_slug}: {exc}", flush=True)

    summary: Dict[str, object] = {
        "n_instances": len(agg["chronographrag"][str(budgets[0])]),
        "budgets": list(budgets),
        "systems": {},
        "elapsed_sec": round(time.perf_counter() - t0, 2),
    }
    for sname in systems_list:
        summary["systems"][sname] = {}
        for b in budgets:
            rows = agg[sname][str(b)]
            summary["systems"][sname][str(b)] = {
                "file_recall": bootstrap_ci([r["file_recall"] for r in rows]),
                "file_precision": bootstrap_ci([r["file_precision"] for r in rows]),
                "sym_recall": bootstrap_ci([r["sym_recall"] for r in rows]),
                "sym_precision": bootstrap_ci([r["sym_precision"] for r in rows]),
                "sym_f1": bootstrap_ci([r["sym_f1"] for r in rows]),
                "mrr": bootstrap_ci([r["mrr"] for r in rows]),
                "tokens_used": bootstrap_ci([r["tokens_used"] for r in rows]),
            }
        b2 = summary["systems"][sname]["2000"]
        print(f"[SWE-bench Lite @2k] {sname}: file_rec={b2['file_recall']['mean']:.3f} file_prec={b2['file_precision']['mean']:.3f} sym_rec={b2['sym_recall']['mean']:.3f} sym_prec={b2['sym_precision']['mean']:.3f} f1={b2['sym_f1']['mean']:.3f} mrr={b2['mrr']['mean']:.3f}")

    with (RESULTS_DIR / "swebench_lite_raw.jsonl").open("w", encoding="utf-8") as fh:
        for r in raw_records:
            fh.write(json.dumps(r) + "\n")
    (RESULTS_DIR / "swebench_lite_summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description="Run 30-instance SWE-bench Lite localization eval")
    parser.parse_args()
    evaluate_swebench_lite()


if __name__ == "__main__":
    main()
