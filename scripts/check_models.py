"""Check the configured models (OpenRouter or NVIDIA, per the profile) before spending anything.

Usage:
  uv run python scripts/check_models.py          # catalog check only (no key needed)
  uv run python scripts/check_models.py --ping   # also send one tiny request per model

The catalog check confirms every configured model ID still exists at the active provider
and, for OpenRouter, compares its live price with the table in nightshift/config.py, which
drives the budget cap (NVIDIA's catalog lists no prices; its trial API is free).
--ping sends one short prompt per model with reasoning off and on.
"""

from __future__ import annotations

import argparse
import asyncio
import sys

import httpx

from nightshift.config import API_KEY_ENV, MODELS, PROFILE, Settings
from nightshift.llm.client import split_reasoning, thinking_fields

PROMPT = [{"role": "user", "content": "What is 17 * 23? Answer with just the number."}]


async def catalog(http: httpx.AsyncClient, base_url: str) -> dict[str, dict]:
    response = await http.get(base_url.rstrip("/") + "/models")
    response.raise_for_status()
    return {m["id"]: m for m in response.json().get("data", [])}


async def probe(http: httpx.AsyncClient, base_url: str, key: str, model: str, thinking: int) -> str:
    body = {"model": model, "messages": PROMPT, "max_tokens": 64 + thinking, "temperature": 0,
            **thinking_fields(thinking)}
    response = await http.post(base_url.rstrip("/") + "/chat/completions", json=body,
                               headers={"Authorization": f"Bearer {key}", "X-Title": "Nightshift"})
    if response.status_code != 200:
        return f"HTTP {response.status_code}: {response.text[:160]}"
    data = response.json()
    if not data.get("choices"):
        return f"error: {str(data.get('error'))[:160]}"
    text, reasoning = split_reasoning(data["choices"][0]["message"])
    usage = data.get("usage", {})
    return (f"answer={text[:20]!r} reasoning_chars={len(reasoning)} "
            f"in={usage.get('prompt_tokens')} out={usage.get('completion_tokens')} cost={usage.get('cost')}")


async def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="check_models.py")
    parser.add_argument("--ping", action="store_true", help="send one tiny request per configured model")
    args = parser.parse_args(argv)
    problems = 0
    async with httpx.AsyncClient(timeout=120) as http:
        base_url = next(iter(MODELS.values())).base_url
        try:
            live = await catalog(http, base_url)
        except httpx.HTTPError as exc:
            print(f"could not read the model catalog at {base_url}: {exc}")
            return 1
        print(f"profile: {PROFILE}  endpoint: {base_url}")
        for spec in MODELS.values():
            entry = live.get(spec.model_id)
            if entry is None:
                problems += 1
                print(f"  [{spec.tier}] {spec.model_id}: MISSING from the catalog; pick another ID "
                      f"(NIGHTSHIFT_{spec.tier.upper()}_MODEL)")
                continue
            pricing = entry.get("pricing", {})
            live_in = float(pricing.get("prompt", 0)) * 1_000_000
            live_out = float(pricing.get("completion", 0)) * 1_000_000
            drift = abs(live_in - spec.input_price) > 1e-9 or abs(live_out - spec.output_price) > 1e-9
            problems += drift
            print(f"  [{spec.tier}] {spec.model_id}: ok, context {entry.get('context_length')}, "
                  f"${live_in:g}/${live_out:g} per 1M" + ("  <- PRICE DIFFERS from config" if drift else ""))
        nvidia = sorted(i for i in live if i.startswith("nvidia/"))
        print("\navailable NVIDIA models: " + ", ".join(nvidia))
        if args.ping:
            settings = Settings.from_env()
            if not settings.api_key:
                print(f"\n{API_KEY_ENV} is not set; skipping --ping.")
                return 1
            for spec in MODELS.values():
                print(f"\n[{spec.tier}] {spec.model_id}")
                for thinking in (0, 128):
                    print(f"  reasoning={thinking:<4} {await probe(http, base_url, settings.api_key, spec.model_id, thinking)}")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
