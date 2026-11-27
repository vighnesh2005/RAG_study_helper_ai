"""Rule-based query router with optional LLM fallback for CURRENT / HISTORICAL / DIFF."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import List, Optional

from src.llm import CachedLLMClient, LLMUnavailableError

DIFF_PATTERNS = [
    r"\bwhat\s+changed\b",
    r"\bhow\s+did\b.*\bchange\b",
    r"\bcompare\b",
    r"\bdifference\s+between\b",
    r"\bbetween\s+(?:version|commit|v\d|[0-9a-f]{7,})\b",
    r"\bdiff\b",
]

HISTORICAL_PATTERNS = [
    r"\bbefore\b",
    r"\bpreviously\b",
    r"\bused\s+to\b",
    r"\bwhen\s+was\b",
    r"\bwhich\s+commit\b",
    r"\bin\s+which\s+commit\b",
    r"\bwhat\s+commit\b",
    r"\bwhy\s+was\b",
    r"\bwhy\s+did\b",
    r"\bwho\s+(?:added|changed|wrote|removed|modified)\b",
    r"\badded\s+to\b",
    r"\bintroduced\b",
    r"\bremoved\s+from\b",
    r"\bat\s+commit\b",
    r"\bwhat\s+did\b.*\blook\s+like\b",
    r"\bhistory\b",
    r"\bprior\s+version\b",
    r"\bearlier\b",
]

SHA_RE = re.compile(r"\b([0-9a-f]{7,40})\b")
DATE_RE = re.compile(r"\b(20\d{2}[-/]\d{2}(?:[-/]\d{2})?)\b")
BACKTICK_RE = re.compile(r"`([A-Za-z_][A-Za-z0-9_.]*)`")
SNAKE_OR_DOTTED_RE = re.compile(r"\b([A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)+|[a-z]+_[a-z0-9_]+)\b")
STOPWORDS = {
    "what", "when", "where", "which", "why", "how", "who", "did", "does", "was",
    "were", "is", "are", "the", "a", "an", "in", "on", "at", "to", "for", "of",
    "from", "with", "by", "between", "and", "or", "before", "after", "commit",
    "function", "method", "class", "parameter", "version", "look", "like",
}


@dataclass
class RouteDecision:
    route: str  # CURRENT | HISTORICAL | DIFF
    confidence: float
    reason: str
    commit_refs: List[str] = field(default_factory=list)
    date_refs: List[str] = field(default_factory=list)
    symbol_hints: List[str] = field(default_factory=list)


def extract_symbol_hints(query: str) -> List[str]:
    hints: List[str] = []
    seen = set()
    for match in BACKTICK_RE.findall(query):
        if match not in seen:
            hints.append(match)
            seen.add(match)
    for match in SNAKE_OR_DOTTED_RE.findall(query):
        if match not in seen and match.lower() not in STOPWORDS:
            hints.append(match)
            seen.add(match)
    # Also capture CamelCase identifiers
    for match in re.findall(r"\b([A-Z][a-zA-Z0-9]{2,})\b", query):
        if match not in seen:
            hints.append(match)
            seen.add(match)
    return hints


def route_query(
    query: str,
    mode: str = "auto",
    use_llm_fallback: bool = False,
    llm_client: Optional[CachedLLMClient] = None,
) -> RouteDecision:
    """Classify a query into CURRENT, HISTORICAL, or DIFF."""
    norm_mode = (mode or "auto").strip().upper()
    commit_refs = SHA_RE.findall(query.lower())
    date_refs = DATE_RE.findall(query)
    symbol_hints = extract_symbol_hints(query)

    if norm_mode in ("CURRENT", "HISTORICAL", "DIFF"):
        return RouteDecision(
            route=norm_mode,
            confidence=1.0,
            reason="explicit_mode",
            commit_refs=commit_refs,
            date_refs=date_refs,
            symbol_hints=symbol_hints,
        )

    q_low = query.lower()

    for pat in DIFF_PATTERNS:
        if re.search(pat, q_low):
            return RouteDecision(
                route="DIFF",
                confidence=0.95,
                reason=f"matched_diff_rule:{pat}",
                commit_refs=commit_refs,
                date_refs=date_refs,
                symbol_hints=symbol_hints,
            )

    for pat in HISTORICAL_PATTERNS:
        if re.search(pat, q_low):
            return RouteDecision(
                route="HISTORICAL",
                confidence=0.92,
                reason=f"matched_historical_rule:{pat}",
                commit_refs=commit_refs,
                date_refs=date_refs,
                symbol_hints=symbol_hints,
            )

    if commit_refs or date_refs:
        return RouteDecision(
            route="HISTORICAL",
            confidence=0.88,
            reason="matched_commit_or_date_ref",
            commit_refs=commit_refs,
            date_refs=date_refs,
            symbol_hints=symbol_hints,
        )

    if use_llm_fallback and llm_client is not None:
        try:
            resp = llm_client.complete(
                prompt=(
                    "Classify this code query into exactly one label: CURRENT, HISTORICAL, or DIFF.\n"
                    f"Query: {query}\nLabel:"
                ),
                max_tokens=8,
            )
            label = resp.text.strip().upper()
            for candidate in ("DIFF", "HISTORICAL", "CURRENT"):
                if candidate in label:
                    return RouteDecision(
                        route=candidate,
                        confidence=0.75,
                        reason="llm_fallback",
                        commit_refs=commit_refs,
                        date_refs=date_refs,
                        symbol_hints=symbol_hints,
                    )
        except LLMUnavailableError:
            pass

    return RouteDecision(
        route="CURRENT",
        confidence=0.85,
        reason="default_head",
        commit_refs=commit_refs,
        date_refs=date_refs,
        symbol_hints=symbol_hints,
    )
