"""Async client for NVIDIA Nemotron models served by OpenRouter or NVIDIA (OpenAI-compatible API).

Every call goes through the response cache and the hard budget. The `thinking`
argument is the router's knob: 0 disables reasoning, N > 0 enables it and allows up
to N reasoning tokens on top of the answer tokens.
"""

from __future__ import annotations

import asyncio
import json
import math
import re
from dataclasses import dataclass, replace

import httpx

from nightshift.config import MODELS, ModelSpec, Settings
from nightshift.llm.budget import Budget, BudgetExceeded, cost_usd
from nightshift.llm.cache import ResponseCache, cache_key

RETRYABLE_STATUS = {408, 429, 500, 502, 503, 504}
MAX_RETRY_AFTER_S = 60.0
# Wall-clock limit for one request. httpx's read timeout only bounds the gap between bytes, so a provider
# that holds the connection open blocked an evaluation for two hours on one call.
REQUEST_DEADLINE_S = 300.0
THINK_BLOCK = re.compile(r"<think>(.*?)</think>", re.DOTALL)
JSON_FENCE = re.compile(r"```(?:json)?\s*(.*?)```", re.DOTALL)


class RateLimited(RuntimeError):
    """The provider refused the request for rate or quota reasons; the message is the provider's own."""


def _provider_message(response: httpx.Response) -> str:
    try:
        error = response.json().get("error", {})
        message = str(error.get("message") or "")
        raw = (error.get("metadata") or {}).get("raw")
        return (message + (f" ({raw})" if raw else "")).strip()[:400] or response.text[:400]
    except (ValueError, AttributeError):
        return response.text[:400]


def _reset_time(response: httpx.Response) -> str:
    """OpenRouter's X-RateLimit-Reset (epoch milliseconds) as a UTC time, if present."""
    from datetime import datetime, timezone

    value = response.headers.get("x-ratelimit-reset")
    if value is None:
        try:
            headers = (response.json().get("error", {}).get("metadata") or {}).get("headers") or {}
            value = headers.get("X-RateLimit-Reset")
        except (ValueError, AttributeError):
            value = None
    try:
        return datetime.fromtimestamp(int(value) / 1000, tz=timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    except (TypeError, ValueError, OverflowError, OSError):
        return ""


class ProviderError(RuntimeError):
    """The provider returned HTTP 200 with an error object instead of a completion."""

    def __init__(self, code: object, message: str):
        super().__init__(f"provider error {code}: {message}")
        self.code = code if type(code) is int else None


@dataclass(frozen=True)
class LLMResult:
    tier: str
    model_id: str
    thinking: int
    text: str
    reasoning: str
    input_tokens: int
    output_tokens: int
    cost_usd: float
    cached: bool
    finish_reason: str | None
    cost_status: str = "confirmed"
    trailing_space: int = 0  # whitespace characters the raw reply ended with, before stripping

    def json(self) -> dict:
        """Parse the answer as a JSON object, tolerating a markdown fence around it.

        The answer as given is tried first: a string inside the object may itself hold a fence
        (an evidence excerpt quoting a README code block), and cutting at it breaks the object."""
        text = self.text.strip()
        candidates = [text]
        if fenced := JSON_FENCE.search(text):
            candidates.append(fenced.group(1).strip())
        error: ValueError | None = None
        for candidate in candidates:
            start, end = candidate.find("{"), candidate.rfind("}")
            if start == -1 or end == -1:
                continue
            try:
                return json.loads(candidate[start : end + 1])
            except ValueError as exc:
                error = exc
        raise error or ValueError(f"no JSON object in model output: {self.text[:200]!r}")


def stuck_in_whitespace(result: LLMResult) -> bool:
    """The reply hit max_tokens while emitting only whitespace at the end."""
    return result.finish_reason == "length" and result.trailing_space >= 100


def split_reasoning(message: dict) -> tuple[str, str]:
    """Return (answer, reasoning), handling both a separate field and inline <think> tags."""
    content = message.get("content") or ""
    reasoning = message.get("reasoning_content") or message.get("reasoning") or ""
    if not reasoning:
        blocks = THINK_BLOCK.findall(content)
        if blocks:
            reasoning = "\n".join(b.strip() for b in blocks)
            content = THINK_BLOCK.sub("", content)
        elif "</think>" in content:  # opening tag consumed by the chat template
            reasoning, content = content.split("</think>", 1)
    return content.strip(), reasoning.strip()


def thinking_fields(thinking: int) -> dict:
    """OpenRouter request fields that turn reasoning off (0) or on with a token budget."""
    return {"reasoning": {"max_tokens": thinking} if thinking > 0 else {"enabled": False}}


def retry_after_seconds(response: httpx.Response | None) -> float:
    """Seconds requested by a Retry-After header (numeric form only), capped."""
    if response is None:
        return 0.0
    try:
        value = float(response.headers.get("retry-after", "0"))
    except ValueError:
        return 0.0
    return min(max(value, 0.0), MAX_RETRY_AFTER_S) if math.isfinite(value) else 0.0


def estimate_tokens(messages: list[dict]) -> int:
    """Conservative bound for supported text requests to byte-level tokenizers.

    One token per UTF-8 byte, plus framing/special-token headroom. Multimodal payloads
    have no defensible text bound and are refused. Provider rates and tokenizer/chat
    template assumptions still require verification; over-bound usage blocks the client.
    """
    if any(not isinstance(m.get("content", ""), str) for m in messages):
        raise ValueError("only text messages have a supported reservation bound")
    return len(json.dumps(messages, ensure_ascii=False).encode("utf-8")) + 1024 * len(messages) + 256


class NemotronClient:
    def __init__(
        self,
        settings: Settings | None = None,
        budget: Budget | None = None,
        cache: ResponseCache | None = None,
        models: dict[str, ModelSpec] | None = None,
        http: httpx.AsyncClient | None = None,
        max_retries: int = 4,
    ):
        self.settings = settings or Settings.from_env()
        self.budget = budget or Budget(self.settings.budget_usd)
        self.cache = cache or ResponseCache(self.settings.cache_path)
        self.models = models or MODELS
        self.http = http or httpx.AsyncClient(timeout=httpx.Timeout(300.0, connect=15.0))
        self.max_retries = max_retries
        self._limits = {tier: asyncio.Semaphore(s.max_concurrency) for tier, s in self.models.items()}

    async def chat(self, tier: str, messages: list[dict], *, json_mode: bool = False, **options) -> LLMResult:
        """`variant` lets callers draw distinct samples that are still cached on re-runs.

        JSON-constrained decoding sometimes loops on whitespace after the model leaves a string open,
        until max_tokens (2 to 7 replies in every evaluation run). Such a reply is asked once more without
        the constraint; LLMResult.json() still finds the object in free text."""
        result = await self._chat(tier, messages, json_mode=json_mode, **options)
        if json_mode and stuck_in_whitespace(result):
            result = await self._chat(tier, messages, json_mode=False, **options)
        return result

    async def _chat(
        self,
        tier: str,
        messages: list[dict],
        *,
        stage: str,
        thinking: int = 0,
        max_tokens: int = 2048,
        temperature: float = 0.2,
        json_mode: bool = False,
        variant: int = 0,
        namespace: str = "",
        retry_limit: int | None = None,
    ) -> LLMResult:
        spec = self.models[tier]
        retries = self.max_retries if retry_limit is None else retry_limit
        if type(retries) is not int or not 0 <= retries <= self.max_retries:
            raise ValueError("retry_limit may only reduce the client's retry ceiling")
        body: dict = {
            "model": spec.model_id,
            "messages": messages,
            "max_tokens": max_tokens + thinking,
            "temperature": temperature,
            **thinking_fields(thinking),
        }
        if json_mode:
            body["response_format"] = {"type": "json_object"}

        key = cache_key({"base_url": spec.base_url, "body": body, "variant": variant, "namespace": namespace})
        if (hit := self.cache.get(key)) is not None:
            return self._result(spec, thinking, hit, cached=True)

        if thinking < 0 or max_tokens <= 0:
            raise ValueError("token limits must be positive (thinking may be zero)")
        input_bound = estimate_tokens(messages)
        if input_bound + body["max_tokens"] > spec.context_tokens:
            raise ValueError("request's conservative token bound exceeds the model context")
        worst_case = cost_usd(spec, input_bound, body["max_tokens"])
        for retry in range(retries + 1):
            wait_s = 0.0
            async with self._limits[tier]:
                reservation = self.budget.reserve(worst_case)
                attempt = self.budget.submitted(reservation, tier, stage)
                attempt.update(model_id=spec.model_id, base_url=spec.base_url,
                               max_tokens=body["max_tokens"], input_bound=input_bound,
                               requested_controls=thinking_fields(thinking))
                try:
                    data = await self._post(spec, body)
                    # Parsing is part of the accounting guard: a malformed 200 response
                    # can still be billable and must become an explicit pending charge.
                    result = self._result(spec, thinking, data, cached=False)
                    usage = data.get("usage") or {}
                    known = all(k in usage for k in ("prompt_tokens", "completion_tokens"))
                    if not known:
                        self.budget.mark_pending(attempt, "successful response omitted complete usage")
                        result = replace(result, cost_usd=reservation, cost_status="pending")
                    else:
                        attempt.update(input_tokens=result.input_tokens, output_tokens=result.output_tokens,
                                       reported_usd=result.cost_usd)
                        if result.input_tokens > input_bound or result.output_tokens > body["max_tokens"]:
                            if not spec.is_free:
                                self.budget.blocked_reason = "provider token usage exceeded the request bound"
                                raise BudgetExceeded(self.budget.blocked_reason)
                            # A $0 model cannot overspend; keep the receipt instead of halting the run.
                            attempt["warning"] = "provider token usage exceeded the request bound"
                        self.budget.settle(reservation, result.cost_usd, tier=tier, stage=stage)
                        attempt.update(status="settled", cost_usd=result.cost_usd)
                except (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout):
                    self.budget.release(reservation)
                    attempt["status"] = "not_submitted"
                    if retry == retries:
                        raise
                except httpx.HTTPStatusError as exc:
                    status = exc.response.status_code
                    if status == 408 or status >= 500:
                        self.budget.mark_pending(attempt, f"ambiguous HTTP {status}")
                    else:
                        self.budget.release(reservation)
                        attempt["status"] = "rejected"
                    if status == 429:
                        detail = _provider_message(exc.response)
                        daily = "per-day" in detail.lower() or "per day" in detail.lower()
                        if daily or retry == retries:
                            resets = _reset_time(exc.response)
                            hint = f" Resets at {resets}." if resets else ""
                            if spec.provider == "openrouter" and daily and "credit" not in detail.lower():
                                hint += " Add credits on OpenRouter for a higher allowance, or set NIGHTSHIFT_MODEL_PROFILE=paid."
                            elif spec.provider == "nvidia":
                                hint += (" NVIDIA's free endpoints are rate limited per account (about 40 requests/minute"
                                         " is commonly reported); wait and retry, or use another profile.")
                            raise RateLimited(f"{spec.provider_name} rate limit (HTTP 429): "
                                              f"{detail or 'no detail'}.{hint}") from exc
                    if status not in RETRYABLE_STATUS or retry == retries:
                        raise
                    wait_s = retry_after_seconds(exc.response) or (min(15 * 2**retry, 60) if status == 429 else 0)
                except ProviderError as exc:
                    # The request reached a provider; whether it was billed is unknown.
                    self.budget.mark_pending(attempt, str(exc)[:300])
                    if (exc.code is not None and exc.code not in RETRYABLE_STATUS) or retry == retries:
                        raise
                except httpx.TransportError as exc:
                    self.budget.mark_pending(attempt, f"ambiguous transport: {type(exc).__name__}")
                    if retry == retries:
                        raise
                except BaseException as exc:
                    if attempt["status"] == "submitted":
                        self.budget.mark_pending(attempt, f"unreconciled response: {type(exc).__name__}")
                    raise
                else:
                    self.cache.put(key, data)
                    return result
            await asyncio.sleep(max(min(2**retry, 30), wait_s))
        raise AssertionError("unreachable")

    async def _post(self, spec: ModelSpec, body: dict) -> dict:
        url = spec.base_url.rstrip("/") + "/chat/completions"
        headers = {"Authorization": f"Bearer {self.settings.api_key}", "X-Title": "Nightshift"}
        try:
            resp = await asyncio.wait_for(self.http.post(url, json=body, headers=headers), REQUEST_DEADLINE_S)
        except asyncio.TimeoutError as exc:  # a transport failure: whether it was billed is unknown, so retried
            raise httpx.ReadTimeout(f"no complete response within {REQUEST_DEADLINE_S:.0f} s") from exc
        resp.raise_for_status()
        data = resp.json()
        if isinstance(data, dict) and not data.get("choices") and isinstance(data.get("error"), dict):
            error = data["error"]
            raise ProviderError(error.get("code"), str(error.get("message", "unknown error"))[:500])
        return data

    def _result(self, spec: ModelSpec, thinking: int, data: dict, cached: bool) -> LLMResult:
        choice = data["choices"][0]
        text, reasoning = split_reasoning(choice["message"])
        usage = data.get("usage") or {}
        input_tokens = usage.get("prompt_tokens", 0)
        output_tokens = usage.get("completion_tokens", 0)
        if any(type(n) is not int or n < 0 for n in (input_tokens, output_tokens)):
            raise ValueError("provider token usage must contain nonnegative integers")
        # OpenRouter reports the billed amount as usage.cost (USD); prefer it to our price table.
        reported = usage.get("cost")
        if type(reported) in (int, float) and math.isfinite(reported) and reported >= 0:
            billed = float(reported)
        else:
            billed = cost_usd(spec, input_tokens, output_tokens)
        return LLMResult(
            tier=spec.tier,
            model_id=spec.model_id,
            thinking=thinking,
            text=text,
            reasoning=reasoning,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cost_usd=0.0 if cached else billed,
            cached=cached,
            finish_reason=choice.get("finish_reason"),
            trailing_space=len(raw := str(choice["message"].get("content") or "")) - len(raw.rstrip()),
        )

    async def aclose(self) -> None:
        await self.http.aclose()
        self.cache.close()
