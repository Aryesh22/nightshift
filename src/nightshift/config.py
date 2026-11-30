"""Model registry and runtime settings.

Nightshift calls NVIDIA Nemotron models through OpenRouter's OpenAI-compatible API.
Pick a profile with NIGHTSHIFT_MODEL_PROFILE:

- "free" (default): OpenRouter's `:free` Nemotron variants. They cost $0 but are rate
  limited (OpenRouter documents a per-minute limit and a daily request cap that depends
  on the account's credit balance), so a full campaign can stop on HTTP 429.
- "paid": the same model families at OpenRouter's per-token prices. The hard budget
  cap (NIGHTSHIFT_BUDGET_USD) is enforced before every request.

Prices are USD per 1M tokens, copied from https://openrouter.ai/api/v1/models on
2026-11-30. `uv run python scripts/check_models.py` compares them with live pricing.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()

API_KEY_ENV = "OPENROUTER_API_KEY"
BASE_URL = os.getenv("NIGHTSHIFT_BASE_URL", "https://openrouter.ai/api/v1/")
PROFILE = (os.getenv("NIGHTSHIFT_MODEL_PROFILE") or "free").strip().lower()
if PROFILE not in ("free", "paid"):
    raise ValueError(f"NIGHTSHIFT_MODEL_PROFILE must be free or paid, not {PROFILE!r}")


@dataclass(frozen=True)
class ModelSpec:
    tier: str
    model_id: str
    base_url: str
    input_price: float  # USD per 1M input tokens
    output_price: float  # USD per 1M output tokens
    context_tokens: int
    max_concurrency: int

    @property
    def is_free(self) -> bool:
        return self.input_price == 0 and self.output_price == 0


# model id -> (input $/1M, output $/1M, context tokens)
KNOWN_MODELS: dict[str, tuple[float, float, int]] = {
    "nvidia/nemotron-3.5-lightning": (0.07, 0.20, 1_048_576),
    "nvidia/nemotron-3-super-120b-a12b": (0.075, 0.40, 262_144),
    "nvidia/nemotron-3.5-super-vl": (0.15, 0.45, 1_048_576),
    "nvidia/nemotron-3-ultra-550b-a55b": (0.50, 2.15, 262_144),
    "nvidia/nemotron-3.5-lightning:free": (0.0, 0.0, 1_000_000),
    "nvidia/nemotron-3.5-super-vl:free": (0.0, 0.0, 1_000_000),
    "nvidia/nemotron-3-ultra-550b-a55b:free": (0.0, 0.0, 1_000_000),
}

# Roles: lightning writes contracts and harnesses; super reviews adapters and runs the
# refutation investigator; ultra is the optional survivor review.
# OpenRouter withdrew the free variant of Nemotron 3 Super, so the free profile uses the
# free Nemotron 3.5 Super VL (it accepts text-only requests).
PROFILES: dict[str, dict[str, tuple[str, int]]] = {
    "free": {
        "lightning": ("nvidia/nemotron-3.5-lightning:free", 2),
        "super": ("nvidia/nemotron-3.5-super-vl:free", 2),
        "ultra": ("nvidia/nemotron-3-ultra-550b-a55b:free", 1),
    },
    "paid": {
        "lightning": ("nvidia/nemotron-3.5-lightning", 8),
        "super": ("nvidia/nemotron-3-super-120b-a12b", 4),
        "ultra": ("nvidia/nemotron-3-ultra-550b-a55b", 2),
    },
}


def _prices(tier: str, model_id: str) -> tuple[float, float, int]:
    """Known prices, or explicit NIGHTSHIFT_<TIER>_PRICES="in,out[,context]" for other models."""
    override = os.getenv(f"NIGHTSHIFT_{tier.upper()}_PRICES", "").strip()
    if override:
        parts = [p.strip() for p in override.split(",")]
        if len(parts) not in (2, 3):
            raise ValueError(f"NIGHTSHIFT_{tier.upper()}_PRICES must be 'input,output[,context]'")
        context = int(parts[2]) if len(parts) == 3 else 128_000
        return float(parts[0]), float(parts[1]), context
    if model_id in KNOWN_MODELS:
        return KNOWN_MODELS[model_id]
    if model_id.endswith(":free"):
        return 0.0, 0.0, 128_000
    raise ValueError(
        f"unknown price for {model_id!r}; set NIGHTSHIFT_{tier.upper()}_PRICES='input,output' (USD per 1M tokens) "
        "so the budget cap stays meaningful"
    )


def build_models(profile: str = PROFILE, base_url: str = BASE_URL) -> dict[str, ModelSpec]:
    models = {}
    for tier, (default_id, concurrency) in PROFILES[profile].items():
        model_id = os.getenv(f"NIGHTSHIFT_{tier.upper()}_MODEL", default_id)
        input_price, output_price, context = _prices(tier, model_id)
        models[tier] = ModelSpec(tier, model_id, base_url, input_price, output_price, context, concurrency)
    return models


MODELS: dict[str, ModelSpec] = build_models()


@dataclass(frozen=True)
class Settings:
    api_key: str
    budget_usd: float
    cache_path: Path
    runs_dir: Path

    @classmethod
    def from_env(cls) -> Settings:
        return cls(
            api_key=os.getenv(API_KEY_ENV, ""),
            budget_usd=float(os.getenv("NIGHTSHIFT_BUDGET_USD") or "2.00"),
            cache_path=Path(os.getenv("NIGHTSHIFT_CACHE", ".nightshift/llm_cache.sqlite3")),
            runs_dir=Path(os.getenv("NIGHTSHIFT_RUNS_DIR", "runs")),
        )
