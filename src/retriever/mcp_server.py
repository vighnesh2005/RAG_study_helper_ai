"""CLI and 6-tool Agentic MCP JSON-RPC stdio server for ChronoGraphRAG."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from src.config import INDEX_DIR
from src.graph.graph_retriever import ChronoGraphRetriever

MCP_TOOLS = [
    {
        "name": "repo_outline",
        "description": "Hierarchical D1-D2 repo outline with PageRank hotspots and dirty WORKING_TREE status.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "repo": {"type": "string"},
                "query": {"type": "string", "default": ""},
                "budget": {"type": "integer", "default": 800},
                "state": {"type": "string", "enum": ["auto", "working", "committed"], "default": "auto"},
            },
            "required": ["repo"],
        },
    },
    {
        "name": "search",
        "description": "ChronoGraphRAG 4-axis retrieval (Hierarchy + Dependencies + Commit Time + Dual-State) with token budgeting.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string"},
                "budget": {"type": "integer", "default": 2000},
                "mode": {
                    "type": "string",
                    "enum": ["auto", "CURRENT", "HISTORICAL", "DIFF", "DIFF_WORKING"],
                    "default": "auto",
                },
                "repo": {"type": "string"},
                "state": {"type": "string", "enum": ["auto", "working", "committed"], "default": "auto"},
            },
            "required": ["query"],
        },
    },
    {
        "name": "graph_neighborhood",
        "description": "1-hop CALLS, INHERITS, CONTAINS, and CO_CHANGED_WITH neighbors for a symbol_id.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "symbol_id": {"type": "string"},
                "budget": {"type": "integer", "default": 1500},
            },
            "required": ["symbol_id"],
        },
    },
    {
        "name": "impact_analysis",
        "description": "Blast-radius analysis (reverse callers, subclasses, and D4 historically co-changed symbols) before editing.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "symbol_id": {"type": "string"},
                "budget": {"type": "integer", "default": 1500},
            },
            "required": ["symbol_id"],
        },
    },
    {
        "name": "symbol_history",
        "description": "Chronological EVOLVES_TO diffs and commit rationale for a symbol_id.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "symbol_id": {"type": "string"},
                "limit": {"type": "integer", "default": 5},
                "budget": {"type": "integer", "default": 1500},
            },
            "required": ["symbol_id"],
        },
    },
    {
        "name": "session_stats",
        "description": "Live Hot-Chunk Cache hit rate, token savings vs full-file reads, and WORKING_TREE dirty files.",
        "inputSchema": {"type": "object", "properties": {}},
    },
]


def handle_mcp_request(req: dict, retriever: ChronoGraphRetriever) -> dict:
    req_id = req.get("id")
    method = req.get("method", "")
    params = req.get("params") or {}

    if method == "initialize":
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": "2024-11-05",
                "serverInfo": {"name": "chronographrag", "version": "0.2.0"},
                "capabilities": {"tools": {}},
            },
        }
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": MCP_TOOLS}}

    if method == "tools/call":
        name = params.get("name")
        args = params.get("arguments") or {}
        if name == "search":
            res = retriever.search(
                query=str(args.get("query", "")),
                budget=int(args.get("budget", 2000)),
                mode=str(args.get("mode", "auto")),
                repo=args.get("repo"),
                state=str(args.get("state", "auto")),
            ).to_dict()
        elif name == "repo_outline":
            res = retriever.repo_outline(
                repo=str(args.get("repo", "")),
                query=str(args.get("query", "")),
                budget=int(args.get("budget", 800)),
                state=str(args.get("state", "auto")),
            )
        elif name == "graph_neighborhood":
            res = retriever.graph_neighborhood(
                symbol_id=str(args.get("symbol_id", "")),
                budget=int(args.get("budget", 1500)),
            )
        elif name == "impact_analysis":
            res = retriever.impact_analysis(
                symbol_id=str(args.get("symbol_id", "")),
                budget=int(args.get("budget", 1500)),
            )
        elif name == "symbol_history":
            res = retriever.symbol_history(
                symbol_id=str(args.get("symbol_id", "")),
                limit=int(args.get("limit", 5)),
                budget=int(args.get("budget", 1500)),
            )
        elif name == "session_stats":
            res = retriever.session_stats()
        else:
            return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32601, "message": f"Unknown tool: {name}"}}
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {"content": [{"type": "text", "text": json.dumps(res, indent=2)}]},
        }
    return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32601, "message": f"Unknown method: {method}"}}


def run_mcp_stdio(retriever: ChronoGraphRetriever) -> None:
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
            resp = handle_mcp_request(req, retriever)
        except Exception as exc:
            resp = {"jsonrpc": "2.0", "id": None, "error": {"code": -32603, "message": str(exc)}}
        sys.stdout.write(json.dumps(resp) + "\n")
        sys.stdout.flush()


def main() -> None:
    parser = argparse.ArgumentParser(description="ChronoGraphRAG CLI / 6-Tool MCP Server")
    parser.add_argument("query", nargs="?", help="Search query")
    parser.add_argument("--budget", type=int, default=2000)
    parser.add_argument("--mode", default="auto", choices=["auto", "CURRENT", "HISTORICAL", "DIFF", "DIFF_WORKING"])
    parser.add_argument("--state", default="auto", choices=["auto", "working", "committed"])
    parser.add_argument("--repo", default=None)
    parser.add_argument("--index-dir", type=Path, default=INDEX_DIR)
    parser.add_argument("--mcp", action="store_true", help="Run as 6-tool MCP JSON-RPC stdio server")
    args = parser.parse_args()

    retriever = ChronoGraphRetriever(index_dir=args.index_dir)
    if args.mcp:
        run_mcp_stdio(retriever)
        return
    if not args.query:
        parser.error("Provide a query or pass --mcp")
    res = retriever.search(query=args.query, budget=args.budget, mode=args.mode, repo=args.repo, state=args.state)
    print(json.dumps(res.to_dict(), indent=2))


if __name__ == "__main__":
    main()
