"""Model registry and runtime settings.

Nightshift calls NVIDIA Nemotron models through an OpenAI-compatible API.
Pick a profile with NIGHTSHIFT_MODEL_PROFILE:

- "free" (default): OpenRouter's `:free` Nemotron variants. They cost $0 but are rate
  limited (OpenRouter documents a per-minute limit and a daily request cap that depends
  on the account's credit balance), so a full campaign can stop on HTTP 429.
- "paid": the same model families at OpenRouter's per-token prices. The hard budget
  cap (NIGHTSHIFT_BUDGET_USD) is enforced before every request.
- "nvidia": the same Nemotron models hosted by NVIDIA (build.nvidia.com), using
  NVIDIA_API_KEY. The hosted trial API has no per-token price; NVIDIA rate limits it
  instead (about 40 requests/minute is commonly reported; NVIDIA does not publish a
  figure) and its trial terms allow internal testing and evaluation, not production.

OpenRouter prices are USD per 1M tokens, copied from https://openrouter.ai/api/v1/models
on 2026-11-30. `uv run python scripts/check_models.py` compares them with live pricing.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()

# provider -> (display name, default base URL, API key environment variable)
PROVIDERS: dict[str, tuple[str, str, str]] = {
    "openrouter": ("OpenRouter", "https://openrouter.ai/api/v1/", "OPENROUTER_API_KEY"),
    "nvidia": ("NVIDIA", "https://integrate.api.nvidia.com/v1/", "NVIDIA_API_KEY"),
}


@dataclass(frozen=True)
class ModelSpec:
    tier: str
    model_id: str
    base_url: str
    input_price: float  # USD per 1M input tokens
    output_price: float  # USD per 1M output tokens
    context_tokens: int
    max_concurrency: int
    provider: str = "openrouter"

    @property
    def is_free(self) -> bool:
        return self.input_price == 0 and self.output_price == 0

    @property
    def provider_name(self) -> str:
        return PROVIDERS[self.provider][0] if self.provider in PROVIDERS else self.provider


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

# NVIDIA's hosted endpoints do not publish their context limits; this conservative figure
# makes the client refuse an oversized request instead of sending it.
NVIDIA_CONTEXT_TOKENS = 131_072

# Roles: lightning writes contracts and harnesses; super reviews adapters and runs the
# refutation investigator; ultra is the optional survivor review.
# OpenRouter withdrew the free variant of Nemotron 3 Super, so the free profile uses the
# free Nemotron 3.5 Super VL (it accepts text-only requests). NVIDIA does not host plain
# Nemotron 3 Super either, so the nvidia profile uses the same Super VL model.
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
    "nvidia": {
        "lightning": ("nvidia/nemotron-3.5-lightning-30b-a3b", 2),
        "super": ("nvidia/nemotron-3.5-super-vl-120b-a12b", 2),
        "ultra": ("nvidia/nemotron-3-ultra-550b-a55b", 1),
    },
}
PROFILE_PROVIDER = {"free": "openrouter", "paid": "openrouter", "nvidia": "nvidia"}

PROFILE = (os.getenv("NIGHTSHIFT_MODEL_PROFILE") or "free").strip().lower()
if PROFILE not in PROFILES:
    raise ValueError(f"NIGHTSHIFT_MODEL_PROFILE must be one of {', '.join(PROFILES)}, not {PROFILE!r}")
PROVIDER = PROFILE_PROVIDER[PROFILE]
PROVIDER_NAME, _DEFAULT_BASE_URL, API_KEY_ENV = PROVIDERS[PROVIDER]
BASE_URL = os.getenv("NIGHTSHIFT_BASE_URL", _DEFAULT_BASE_URL)


def _prices(tier: str, model_id: str, provider: str = "openrouter") -> tuple[float, float, int]:
    """Known prices, or explicit NIGHTSHIFT_<TIER>_PRICES="in,out[,context]" for other models."""
    override = os.getenv(f"NIGHTSHIFT_{tier.upper()}_PRICES", "").strip()
    if override:
        parts = [p.strip() for p in override.split(",")]
        if len(parts) not in (2, 3):
            raise ValueError(f"NIGHTSHIFT_{tier.upper()}_PRICES must be 'input,output[,context]'")
        context = int(parts[2]) if len(parts) == 3 else 128_000
        return float(parts[0]), float(parts[1]), context
    if provider == "nvidia":
        return 0.0, 0.0, NVIDIA_CONTEXT_TOKENS  # trial API: rate limited, no per-token price
    if model_id in KNOWN_MODELS:
        return KNOWN_MODELS[model_id]
    if model_id.endswith(":free"):
        return 0.0, 0.0, 128_000
    raise ValueError(
        f"unknown price for {model_id!r}; set NIGHTSHIFT_{tier.upper()}_PRICES='input,output' (USD per 1M tokens) "
        "so the budget cap stays meaningful"
    )


def build_models(profile: str = PROFILE, base_url: str | None = None) -> dict[str, ModelSpec]:
    provider = PROFILE_PROVIDER[profile]
    if base_url is None:
        base_url = BASE_URL if provider == PROVIDER else PROVIDERS[provider][1]
    models = {}
    for tier, (default_id, concurrency) in PROFILES[profile].items():
        model_id = os.getenv(f"NIGHTSHIFT_{tier.upper()}_MODEL", default_id)
        input_price, output_price, context = _prices(tier, model_id, provider)
        models[tier] = ModelSpec(tier, model_id, base_url, input_price, output_price, context, concurrency, provider)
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
