"""Google Gemini REST API client with tool calling, multimodal support, retries, and usage tracking."""

from __future__ import annotations

import json
import os
import random
import re
import threading
import time
from typing import Any

import requests

from config import (
    USAGE_LOG_PATH,
    estimate_cost_usd,
    get_gemini_api_key,
    get_timeout_seconds,
)

GEMINI_API_BASE = "https://generativelanguage.googleapis.com/v1beta/models"


class UsageTracker:
    """Thread-safe recorder for all LLM API calls, token counts, and estimated costs."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._events: list[dict[str, Any]] = []

    def reset(self) -> None:
        with self._lock:
            self._events.clear()
        USAGE_LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        if USAGE_LOG_PATH.exists():
            USAGE_LOG_PATH.unlink()

    def record(
        self,
        *,
        provider: str,
        model: str,
        purpose: str,
        case_id: str | None,
        prompt_tokens: int,
        output_tokens: int,
        thoughts_tokens: int = 0,
        cached_tokens: int = 0,
        latency_ms: int = 0,
    ) -> dict[str, Any]:
        # Gemini bills thoughts tokens at the output token rate; include them in billable output tokens.
        billable_output = output_tokens + thoughts_tokens
        cost = estimate_cost_usd(model, prompt_tokens, billable_output, cached_tokens)
        event = {
            "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "provider": provider,
            "model": model,
            "purpose": purpose,
            "case_id": case_id,
            "prompt_tokens": prompt_tokens,
            "output_tokens": output_tokens,
            "thoughts_tokens": thoughts_tokens,
            "billable_output_tokens": billable_output,
            "cached_tokens": cached_tokens,
            "total_tokens": prompt_tokens + billable_output,
            "estimated_cost_usd": round(cost, 8),
            "latency_ms": latency_ms,
        }
        with self._lock:
            self._events.append(event)
            USAGE_LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
            with USAGE_LOG_PATH.open("a", encoding="utf-8", newline="\n") as f:
                f.write(json.dumps(event, separators=(",", ":")) + "\n")
        return event

    def snapshot(self) -> list[dict[str, Any]]:
        with self._lock:
            return list(self._events)


GLOBAL_USAGE = UsageTracker()


def _thinking_budget() -> int | None:
    raw = os.environ.get("GEMINI_THINKING_BUDGET", "1024").strip()
    if not raw:
        return None
    try:
        return int(raw)
    except ValueError:
        return 1024


def _parse_retry_delay(resp_text: str) -> float | None:
    m = re.search(r'"retryDelay"\s*:\s*"(\d+(?:\.\d+)?)s"', resp_text)
    if m:
        return float(m.group(1))
    m2 = re.search(r"Please retry in (\d+(?:\.\d+)?)s", resp_text)
    if m2:
        return float(m2.group(1))
    return None


def call_gemini(
    *,
    model: str,
    contents: list[dict[str, Any]],
    system_instruction: str | None = None,
    tools: list[dict[str, Any]] | None = None,
    temperature: float = 0.0,
    response_mime_type: str | None = None,
    purpose: str = "agent",
    case_id: str | None = None,
    max_retries: int = 8,
) -> dict[str, Any]:
    """Call Gemini generateContent REST API with retries and usage logging."""
    api_key = get_gemini_api_key()
    url = f"{GEMINI_API_BASE}/{model}:generateContent"
    headers = {
        "Content-Type": "application/json",
        "x-goog-api-key": api_key,
    }

    gen_cfg: dict[str, Any] = {"temperature": temperature}
    if response_mime_type:
        gen_cfg["responseMimeType"] = response_mime_type

    tb = _thinking_budget()
    if tb is not None and ("2.5" in model or "3." in model):
        gen_cfg["thinkingConfig"] = {"thinkingBudget": tb}

    payload: dict[str, Any] = {
        "contents": contents,
        "generationConfig": gen_cfg,
    }
    if system_instruction:
        payload["systemInstruction"] = {"parts": [{"text": system_instruction}]}
    if tools:
        payload["tools"] = [{"functionDeclarations": tools}]

    timeout = get_timeout_seconds()
    last_err: Exception | None = None

    for attempt in range(max_retries):
        t0 = time.monotonic()
        try:
            resp = requests.post(url, headers=headers, json=payload, timeout=timeout)
            latency_ms = int((time.monotonic() - t0) * 1000)

            if resp.status_code in (429, 500, 502, 503, 504):
                retry_hint = _parse_retry_delay(resp.text) if resp.status_code == 429 else None
                if retry_hint is not None and retry_hint > 120.0:
                    raise RuntimeError(
                        f"Gemini quota exhausted (retryDelay={retry_hint:.0f}s): {resp.text[:500]}"
                    )
                wait_s = (
                    retry_hint + random.uniform(0.5, 2.0)
                    if retry_hint is not None
                    else min(65.0, (2 ** attempt) + random.uniform(0.5, 2.0))
                )
                last_err = RuntimeError(f"HTTP {resp.status_code}: {resp.text[:500]}")
                time.sleep(wait_s)
                continue

            if resp.status_code >= 400:
                raise RuntimeError(f"Gemini API error {resp.status_code}: {resp.text[:600]}")

            data = resp.json()
            usage = data.get("usageMetadata") or {}
            prompt_tok = int(usage.get("promptTokenCount") or 0)
            cand_tok = int(usage.get("candidatesTokenCount") or 0)
            thoughts_tok = int(usage.get("thoughtsTokenCount") or 0)
            cached_tok = int(usage.get("cachedContentTokenCount") or 0)

            usage_ev = GLOBAL_USAGE.record(
                provider="google",
                model=model,
                purpose=purpose,
                case_id=case_id,
                prompt_tokens=prompt_tok,
                output_tokens=cand_tok,
                thoughts_tokens=thoughts_tok,
                cached_tokens=cached_tok,
                latency_ms=latency_ms,
            )
            data["_recorded_usage"] = usage_ev
            return data
        except (requests.RequestException, json.JSONDecodeError) as exc:
            last_err = exc
            wait_s = min(60.0, (2 ** attempt) + random.uniform(0.2, 1.2))
            time.sleep(wait_s)

    raise RuntimeError(f"Gemini API failed after {max_retries} attempts: {last_err}")
