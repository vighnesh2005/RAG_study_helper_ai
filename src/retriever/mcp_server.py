"""CLI and MCP-style JSON-RPC stdio tool for VersionRAG search."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from src.config import INDEX_DIR
from src.retriever.search import VersionRAGRetriever


def handle_mcp_request(req: dict, retriever: VersionRAGRetriever) -> dict:
    req_id = req.get("id")
    method = req.get("method", "")
    params = req.get("params") or {}

    if method == "initialize":
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": "2024-11-05",
                "serverInfo": {"name": "versionrag", "version": "0.1.0"},
                "capabilities": {"tools": {}},
            },
        }
    if method == "tools/list":
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "tools": [
                    {
                        "name": "search",
                        "description": "Git-aware, AST-chunked code retrieval with token budgeting.",
                        "inputSchema": {
                            "type": "object",
                            "properties": {
                                "query": {"type": "string"},
                                "budget": {"type": "integer", "default": 2000},
                                "mode": {
                                    "type": "string",
                                    "enum": ["auto", "CURRENT", "HISTORICAL", "DIFF"],
                                    "default": "auto",
                                },
                                "repo": {"type": "string"},
                            },
                            "required": ["query"],
                        },
                    }
                ]
            },
        }
    if method == "tools/call":
        name = params.get("name")
        args = params.get("arguments") or {}
        if name != "search":
            return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32601, "message": f"Unknown tool: {name}"}}
        res = retriever.search(
            query=str(args.get("query", "")),
            budget=int(args.get("budget", 2000)),
            mode=str(args.get("mode", "auto")),
            repo=args.get("repo"),
        ).to_dict()
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {"content": [{"type": "text", "text": json.dumps(res, indent=2)}]},
        }
    return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32601, "message": f"Unknown method: {method}"}}


def run_mcp_stdio(retriever: VersionRAGRetriever) -> None:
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
    parser = argparse.ArgumentParser(description="VersionRAG Search CLI / MCP Server")
    parser.add_argument("query", nargs="?", help="Search query")
    parser.add_argument("--budget", type=int, default=2000)
    parser.add_argument("--mode", default="auto", choices=["auto", "CURRENT", "HISTORICAL", "DIFF"])
    parser.add_argument("--repo", default=None)
    parser.add_argument("--index-dir", type=Path, default=INDEX_DIR)
    parser.add_argument("--mcp", action="store_true", help="Run as MCP JSON-RPC stdio server")
    args = parser.parse_args()

    retriever = VersionRAGRetriever(index_dir=args.index_dir)
    if args.mcp:
        run_mcp_stdio(retriever)
        return
    if not args.query:
        parser.error("Provide a query or pass --mcp")
    res = retriever.search(query=args.query, budget=args.budget, mode=args.mode, repo=args.repo)
    print(json.dumps(res.to_dict(), indent=2))


if __name__ == "__main__":
    main()
