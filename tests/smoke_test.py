"""End-to-end smoke test for VersionRAG Phase 1 + Phase 2."""

from __future__ import annotations

import json
import subprocess
import sys

from src.retriever.search import search


def main() -> None:
    queries = [
        "How does click.option parse multiple arguments?",
        "What did echo look like in earlier commits?",
        "What changed in Command.parse_args between versions?",
    ]
    for q in queries:
        res = search(q, budget=1200)
        assert res["tokens_used"] <= 1200, f"Budget exceeded: {res['tokens_used']}"
        assert len(res["items"]) > 0, f"No items returned for {q}"
        top = res["items"][0]
        print(
            f"[{res['route']}] ({res['route_reason']}) tokens={res['tokens_used']}/1200 "
            f"latency={res['latency_ms']}ms top={top['path']}:{top['context_start_line']}-{top['context_end_line']} "
            f"sym={top['symbol_name']} commit={top['commit_sha'][:8]} diff_len={len(top['diff_text'])}"
        )

    # Test MCP tools/call over stdin/stdout
    req = {
        "jsonrpc": "2.0",
        "id": 2,
        "method": "tools/call",
        "params": {"name": "search", "arguments": {"query": "What changed in Command.parse_args?", "budget": 800}},
    }
    proc = subprocess.run(
        [sys.executable, "-m", "src.retriever.mcp_server", "--mcp"],
        input=json.dumps(req) + "\n",
        capture_output=True,
        text=True,
        check=True,
    )
    resp = json.loads(proc.stdout.strip().splitlines()[0])
    payload = json.loads(resp["result"]["content"][0]["text"])
    assert payload["route"] == "DIFF"
    assert payload["tokens_used"] <= 800
    print(f"[MCP tools/call OK] route={payload['route']} tokens={payload['tokens_used']}")


if __name__ == "__main__":
    main()
