"""End-to-end LLM answer generation & LLM-as-judge evaluation using CachedLLMClient."""

from __future__ import annotations

import argparse
import json
import re
import time
from collections import defaultdict
from pathlib import Path
from typing import Dict, List

from src.config import INDEX_DIR, RESULTS_DIR, ensure_dirs
from src.eval.run_experiments import bootstrap_ci, build_systems, load_jsonl
from src.graph.graph_retriever import ChronoGraphRetriever
from src.indexer.ast_chunker import normalize_code
from src.indexer.git_indexer import tokenize_code
from src.llm import CachedLLMClient

ANSWER_SYSTEM_PROMPT = (
    "You are a concise coding assistant. Answer using ONLY the Context below. "
    "Output ONLY the direct answer (commit SHA, code body, diff summary, or commit reason) with no preamble. "
    "If the Context lacks the requested commit or version, output strictly: INSUFFICIENT_CONTEXT"
)

JUDGE_SYSTEM_PROMPT = (
    "You are a strict technical evaluator. Compare Candidate Answer against Ground Truth. "
    "Respond ONLY with JSON: {\"correct\": true} or {\"correct\": false}."
)


def stratified_subset(rows: List[Dict[str, object]], per_type: int = 10) -> List[Dict[str, object]]:
    by_t: Dict[str, List[Dict[str, object]]] = defaultdict(list)
    for r in rows:
        by_t[str(r["type"])].append(r)
    out: List[Dict[str, object]] = []
    for qt in ("version_at_commit", "param_added_commit", "version_diff", "why_changed"):
        out.extend(by_t[qt][:per_type])
    return out


def _is_refusal(low: str) -> bool:
    refusal_cues = (
        "insufficient_context",
        "does not contain",
        "do not contain",
        "not contain the",
        "no information about",
        "not provided in the context",
        "cannot determine",
        "cannot answer",
        "only shows",
        "only provides",
    )
    return any(cue in low for cue in refusal_cues)


def deterministic_llm_answer_score(q: Dict[str, object], answer: str) -> float:
    low = answer.strip().lower()
    if not low or _is_refusal(low):
        return 0.0
    qtype = str(q["type"])
    if qtype == "param_added_commit":
        sha7 = str(q["gt_commit"])[:7].lower()
        return 1.0 if sha7 in low else 0.0
    if qtype == "version_at_commit":
        gt_toks = set(tokenize_code(normalize_code(str(q["gt_text"]))))
        ans_toks = set(tokenize_code(normalize_code(answer)))
        if not gt_toks:
            return 0.0
        return 1.0 if (len(gt_toks & ans_toks) / len(gt_toks)) >= 0.65 else 0.0
    if qtype == "version_diff":
        gt_lines = [
            ln[1:].strip()
            for ln in str(q.get("gt_diff", "")).splitlines()
            if (ln.startswith("+") or ln.startswith("-"))
            and not ln.startswith("+++")
            and not ln.startswith("---")
            and len(ln[1:].strip()) >= 4
        ]
        if not gt_lines:
            return 0.0
        hits = sum(1 for ln in gt_lines if ln.lower() in low)
        return 1.0 if (hits / len(gt_lines)) >= 0.40 else 0.0
    if qtype == "why_changed":
        msg_toks = {t for t in tokenize_code(str(q["gt_message"])) if len(t) > 2}
        ans_toks = set(tokenize_code(answer))
        return 1.0 if (msg_toks and len(msg_toks & ans_toks) / len(msg_toks) >= 0.50) else 0.0
    return 0.0


def judge_with_llm(llm: CachedLLMClient, q: Dict[str, object], answer: str) -> float:
    low = answer.strip().lower()
    if not low or _is_refusal(low):
        return 0.0
    gt_ref = str(q.get("gt_answer", ""))[:1200]
    prompt = (
        f"Question: {q['question']}\n"
        f"Question Type: {q['type']}\n"
        f"Ground Truth: {gt_ref}\n"
        f"Candidate Answer: {answer[:1200]}\n"
        "Return JSON {\"correct\": true} if the candidate answer provides the correct code/commit/diff/reason, else {\"correct\": false}."
    )
    resp = llm.complete(prompt=prompt, system=JUDGE_SYSTEM_PROMPT, max_tokens=40, json_mode=True)
    txt = resp.text.strip()
    try:
        parsed = json.loads(txt)
        return 1.0 if bool(parsed.get("correct")) else 0.0
    except Exception:
        m = re.search(r'"correct"\s*:\s*(true|false)', txt.lower())
        if m:
            return 1.0 if m.group(1) == "true" else 0.0
        return 0.0


def run_llm_eval(
    provider: str = "ollama",
    model: str = "qwen3:4b",
    per_type: int = 5,
    budget: int = 2000,
    eval_sys: List[str] | None = None,
) -> Dict[str, object]:
    ensure_dirs()
    t0 = time.perf_counter()
    hqa = load_jsonl(INDEX_DIR.parent / "benchmarks" / "historyqa_eval.jsonl")
    subset = stratified_subset(hqa, per_type=per_type)
    systems = build_systems(INDEX_DIR, INDEX_DIR.parent / "index_no_ast")
    chrono = ChronoGraphRetriever(index_dir=INDEX_DIR, use_cache=False, use_dual_state=False)
    systems["chronographrag"] = lambda q, b, r: chrono.search(q, budget=b, repo=r, state="committed").to_dict()
    if eval_sys is None:
        eval_sys = ["full_file_grep", "dense_snapshot", "chronographrag"]

    llm = CachedLLMClient(provider=provider, model=model)
    raw_path = RESULTS_DIR / "llm_eval_raw.jsonl"
    summary: Dict[str, object] = {
        "provider": provider,
        "model": model,
        "budget": budget,
        "n_questions": len(subset),
        "systems": {},
    }

    with raw_path.open("w", encoding="utf-8") as fh:
        for sys_name in eval_sys:
            fn = systems[sys_name]
            rows = []
            for idx, q in enumerate(subset, start=1):
                resp = fn(str(q["question"]), budget, str(q["repo"]))
                ctx = str(resp.get("context_text", ""))[:14000]
                ans_prompt = f"Context:\n{ctx}\n\nQuestion: {q['question']}\nDirect final answer (no repetition):"
                llm_resp = llm.complete(prompt=ans_prompt, system=ANSWER_SYSTEM_PROMPT, max_tokens=300, json_mode=False)
                ans_text = llm_resp.text.strip()
                det_ok = deterministic_llm_answer_score(q, ans_text)
                judge_ok = judge_with_llm(llm, q, ans_text)
                rec = {
                    "qid": q["qid"],
                    "type": q["type"],
                    "repo": q["repo"],
                    "system": sys_name,
                    "budget": budget,
                    "tokens_sent": resp.get("tokens_used", 0),
                    "llm_tokens_in": llm_resp.tokens_in,
                    "llm_tokens_out": llm_resp.tokens_out,
                    "det_correct": det_ok,
                    "judge_correct": judge_ok,
                    "answer_preview": ans_text[:250],
                }
                rows.append(rec)
                fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
                fh.flush()
                if idx % 5 == 0:
                    print(f"  [{sys_name}] {idx}/{len(subset)} det={sum(r['det_correct'] for r in rows)/len(rows):.2f} judge={sum(r['judge_correct'] for r in rows)/len(rows):.2f}", flush=True)

            summary["systems"][sys_name] = {
                "det_correct": bootstrap_ci([r["det_correct"] for r in rows]),
                "judge_correct": bootstrap_ci([r["judge_correct"] for r in rows]),
                "tokens_sent": bootstrap_ci([float(r["tokens_sent"]) for r in rows]),
            }
            print(f"[LLM Eval DONE] {sys_name}: {summary['systems'][sys_name]}", flush=True)

    summary["elapsed_sec"] = round(time.perf_counter() - t0, 2)
    (RESULTS_DIR / "llm_eval_summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description="Run end-to-end LLM evaluation")
    parser.add_argument("--provider", default="ollama")
    parser.add_argument("--model", default="qwen3:4b")
    parser.add_argument("--per-type", type=int, default=5)
    parser.add_argument("--budget", type=int, default=2000)
    parser.add_argument("--systems", nargs="+", default=["full_file_grep", "dense_snapshot", "chronographrag"])
    args = parser.parse_args()
    res = run_llm_eval(
        provider=args.provider,
        model=args.model,
        per_type=args.per_type,
        budget=args.budget,
        eval_sys=args.systems,
    )
    print(json.dumps(res, indent=2))


if __name__ == "__main__":
    main()
