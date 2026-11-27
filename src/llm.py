"""Disk-cached LLM client supporting OpenCode Zen free models and Claude."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import time
from dataclasses import dataclass
from typing import Optional

from src.config import (
    ANTHROPIC_API_KEY,
    CACHE_DB_PATH,
    LLM_MODEL,
    LLM_PROVIDER,
    OPENCODE_API_KEY,
    OPENCODE_BASE_URL,
    ensure_dirs,
)


class LLMUnavailableError(RuntimeError):
    """Raised when LLM API quota is exhausted or credentials are absent."""


@dataclass
class LLMResponse:
    text: str
    model: str
    provider: str
    cached: bool
    tokens_in: int = 0
    tokens_out: int = 0


class CachedLLMClient:
    """SQLite-backed LLM client with disk caching and rate-limit safety."""

    def __init__(
        self,
        provider: str = LLM_PROVIDER,
        model: str = LLM_MODEL,
        cache_path=CACHE_DB_PATH,
    ) -> None:
        ensure_dirs()
        self.provider = provider
        self.model = model
        self.cache_path = cache_path
        self._init_db()
        self._client = None

    def _init_db(self) -> None:
        with sqlite3.connect(self.cache_path) as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS llm_cache (
                    cache_key TEXT PRIMARY KEY,
                    provider TEXT NOT NULL,
                    model TEXT NOT NULL,
                    system_prompt TEXT,
                    user_prompt TEXT NOT NULL,
                    response_text TEXT NOT NULL,
                    tokens_in INTEGER DEFAULT 0,
                    tokens_out INTEGER DEFAULT 0,
                    created_at REAL NOT NULL
                )
                """
            )

    @staticmethod
    def _make_key(provider: str, model: str, system: str, prompt: str) -> str:
        payload = json.dumps(
            {"provider": provider, "model": model, "system": system, "prompt": prompt},
            sort_keys=True,
        )
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()

    def _get_cached(self, key: str) -> Optional[LLMResponse]:
        with sqlite3.connect(self.cache_path) as conn:
            row = conn.execute(
                "SELECT response_text, model, provider, tokens_in, tokens_out FROM llm_cache WHERE cache_key = ?",
                (key,),
            ).fetchone()
        if not row:
            return None
        return LLMResponse(
            text=row[0],
            model=row[1],
            provider=row[2],
            cached=True,
            tokens_in=row[3] or 0,
            tokens_out=row[4] or 0,
        )

    def _set_cached(
        self,
        key: str,
        system: str,
        prompt: str,
        resp: LLMResponse,
    ) -> None:
        with sqlite3.connect(self.cache_path) as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO llm_cache
                (cache_key, provider, model, system_prompt, user_prompt, response_text, tokens_in, tokens_out, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    key,
                    resp.provider,
                    resp.model,
                    system,
                    prompt,
                    resp.text,
                    resp.tokens_in,
                    resp.tokens_out,
                    time.time(),
                ),
            )

    def complete(
        self,
        prompt: str,
        system: str = "",
        max_tokens: int = 512,
        json_mode: bool = False,
    ) -> LLMResponse:
        key = self._make_key(self.provider, self.model, f"{system}|json={json_mode}", prompt)
        cached = self._get_cached(key)
        if cached is not None:
            return cached

        if self.provider == "opencode":
            resp = self._call_opencode(prompt, system, max_tokens)
        elif self.provider == "anthropic":
            resp = self._call_anthropic(prompt, system, max_tokens)
        elif self.provider == "ollama":
            resp = self._call_ollama(prompt, system, max_tokens, json_mode=json_mode)
        else:
            raise LLMUnavailableError(f"Unsupported LLM provider: {self.provider}")

        self._set_cached(key, system, prompt, resp)
        return resp

    def _call_opencode(self, prompt: str, system: str, max_tokens: int) -> LLMResponse:
        if not OPENCODE_API_KEY:
            raise LLMUnavailableError("OPENCODE_API_KEY is not configured.")
        from openai import OpenAI

        if self._client is None:
            self._client = OpenAI(api_key=OPENCODE_API_KEY, base_url=OPENCODE_BASE_URL)
        messages = []
        if system:
            messages.append({"role": "system", "content": system})
        messages.append({"role": "user", "content": prompt})
        try:
            completion = self._client.chat.completions.create(
                model=self.model,
                messages=messages,
                max_tokens=max_tokens,
                temperature=0.0,
            )
        except Exception as exc:
            raise LLMUnavailableError(f"OpenCode API error ({self.model}): {exc}") from exc

        text = completion.choices[0].message.content or ""
        usage = getattr(completion, "usage", None)
        return LLMResponse(
            text=text,
            model=self.model,
            provider="opencode",
            cached=False,
            tokens_in=getattr(usage, "prompt_tokens", 0) or 0,
            tokens_out=getattr(usage, "completion_tokens", 0) or 0,
        )

    def _call_ollama(
        self, prompt: str, system: str, max_tokens: int, json_mode: bool = False
    ) -> LLMResponse:
        import requests

        messages = []
        if system:
            messages.append({"role": "system", "content": system})
        messages.append({"role": "user", "content": prompt})
        payload = {
            "model": self.model,
            "messages": messages,
            "stream": False,
            "think": False,
            "options": {"temperature": 0.0, "num_predict": max_tokens, "num_ctx": 4096},
        }
        if json_mode:
            payload["format"] = "json"
        try:
            r = requests.post(
                "http://localhost:11434/api/chat",
                json=payload,
                timeout=180,
            )
            r.raise_for_status()
            data = r.json()
        except Exception as exc:
            raise LLMUnavailableError(f"Ollama API error ({self.model}): {exc}") from exc

        text = (data.get("message") or {}).get("content", "")
        return LLMResponse(
            text=text,
            model=self.model,
            provider="ollama",
            cached=False,
            tokens_in=int(data.get("prompt_eval_count", 0) or 0),
            tokens_out=int(data.get("eval_count", 0) or 0),
        )

    def _call_anthropic(self, prompt: str, system: str, max_tokens: int) -> LLMResponse:
        if not ANTHROPIC_API_KEY:
            raise LLMUnavailableError("ANTHROPIC_API_KEY is not configured.")
        import anthropic

        client = anthropic.Anthropic(api_key=ANTHROPIC_API_KEY)
        try:
            msg = client.messages.create(
                model=self.model,
                max_tokens=max_tokens,
                temperature=0.0,
                system=system or "",
                messages=[{"role": "user", "content": prompt}],
            )
        except Exception as exc:
            raise LLMUnavailableError(f"Anthropic API error: {exc}") from exc
        text = "".join(block.text for block in msg.content if hasattr(block, "text"))
        return LLMResponse(
            text=text,
            model=self.model,
            provider="anthropic",
            cached=False,
            tokens_in=getattr(msg.usage, "input_tokens", 0) or 0,
            tokens_out=getattr(msg.usage, "output_tokens", 0) or 0,
        )
