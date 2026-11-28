"""End-to-end smoke test for VersionRAG + ChronoGraphRAG 6-tool MCP server."""

from __future__ import annotations

import json
import subprocess
import sys

from src.config import INDEX_DIR, REPOS_DIR, ensure_dirs
from src.graph.graph_retriever import ChronoGraphRetriever
from src.indexer.cli import DEFAULT_REPOS, clone_repo
from src.indexer.git_indexer import VersionRAGIndexer
from src.retriever.search import search


def main() -> None:
    ensure_dirs()
    if not (INDEX_DIR / "versionrag.db").exists():
        print("[Setup] No prebuilt index found in data/index; building quick click demo index (30 commits)...")
        repo_path = clone_repo("click", DEFAULT_REPOS["click"], REPOS_DIR, depth=80)
        idx = VersionRAGIndexer(index_dir=INDEX_DIR)
        idx.index_repo("click", repo_path, commit_limit=30)
        idx.build_vectors_and_bm25()

    queries = [
        "How does click.option parse multiple arguments?",
        "What did echo look like in earlier commits?",
        "What changed in Command.parse_args between versions?",
    ]
    for q in queries:
        res = search(q, budget=1200)
        assert res["tokens_used"] <= 1200
        assert len(res["items"]) > 0
        top = res["items"][0]
        print(
            f"[VersionRAG:{res['route']}] tokens={res['tokens_used']}/1200 "
            f"top={top['path']}:{top['context_start_line']}-{top['context_end_line']} sym={top['symbol_name']}"
        )

    cg = ChronoGraphRetriever()
    r1 = cg.search("How does Command.parse_args work?", budget=1200, repo="click")
    r2 = cg.search("How does Command.parse_args work?", budget=1200, repo="click")
    assert "cache_hit" in r2.route_reason, f"Expected cache hit, got {r2.route_reason}"
    print(f"[ChronoGraphRAG Cache OK] cold={r1.latency_ms}ms warm={r2.latency_ms}ms")

    # Verify all 6 MCP tools over stdio
    reqs = [
        {"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "repo_outline", "arguments": {"repo": "click", "budget": 500}}},
        {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "search", "arguments": {"query": "What changed in Command.parse_args?", "budget": 800}}},
        {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "graph_neighborhood", "arguments": {"symbol_id": "click::src/click/core.py::Command.parse_args", "budget": 800}}},
        {"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": {"name": "impact_analysis", "arguments": {"symbol_id": "click::src/click/core.py::Command.parse_args", "budget": 800}}},
        {"jsonrpc": "2.0", "id": 6, "method": "tools/call", "params": {"name": "symbol_history", "arguments": {"symbol_id": "click::src/click/core.py::Command.parse_args", "budget": 800}}},
        {"jsonrpc": "2.0", "id": 7, "method": "tools/call", "params": {"name": "session_stats", "arguments": {}}},
    ]
    proc = subprocess.run(
        [sys.executable, "-m", "src.retriever.mcp_server", "--mcp"],
        input="\n".join(json.dumps(r) for r in reqs) + "\n",
        capture_output=True,
        text=True,
        check=True,
    )
    lines = [json.loads(ln) for ln in proc.stdout.strip().splitlines()]
    assert len(lines) == 7
    assert len(lines[0]["result"]["tools"]) == 6
    print("[MCP 6-Tool Suite OK] tools=", [t["name"] for t in lines[0]["result"]["tools"]])


if __name__ == "__main__":
    main()
