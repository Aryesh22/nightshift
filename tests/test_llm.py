import asyncio
import json

import httpx
import pytest
import respx

from nightshift.config import Settings, build_models
from nightshift.llm import Budget, BudgetExceeded, NemotronClient, ResponseCache, cost_usd
from nightshift.llm.client import LLMResult, split_reasoning

# Budget behaviour only means something with real prices, so these tests use the paid profile.
MODELS = build_models("paid")
FREE = build_models("free")
LIGHTNING_URL = MODELS["lightning"].base_url.rstrip("/") + "/chat/completions"
ULTRA_URL = MODELS["ultra"].base_url.rstrip("/") + "/chat/completions"


def completion(content, prompt_tokens=1000, completion_tokens=500, **message):
    return {
        "choices": [{"message": {"role": "assistant", "content": content, **message}, "finish_reason": "stop"}],
        "usage": {"prompt_tokens": prompt_tokens, "completion_tokens": completion_tokens},
    }


@pytest.fixture
def client(tmp_path):
    settings = Settings(api_key="test", budget_usd=1.0, cache_path=tmp_path / "c.sqlite3", runs_dir=tmp_path)
    c = NemotronClient(settings, cache=ResponseCache(":memory:"), models=MODELS)
    yield c


@respx.mock
async def test_charges_real_usage_and_caches_repeat_calls(client):
    route = respx.post(LIGHTNING_URL).mock(return_value=httpx.Response(200, json=completion("42")))
    msgs = [{"role": "user", "content": "q"}]

    first = await client.chat("lightning", msgs, stage="propose")
    second = await client.chat("lightning", msgs, stage="propose")

    assert first.text == "42" and not first.cached
    assert first.cost_usd == pytest.approx(cost_usd(MODELS["lightning"], 1000, 500))
    assert second.cached and second.cost_usd == 0.0
    assert route.call_count == 1
    assert client.budget.spent_usd == pytest.approx(first.cost_usd)
    assert client.budget.by_stage["propose"] == pytest.approx(first.cost_usd)


@respx.mock
async def test_variant_draws_a_distinct_sample(client):
    route = respx.post(LIGHTNING_URL).mock(return_value=httpx.Response(200, json=completion("x")))
    msgs = [{"role": "user", "content": "q"}]
    await client.chat("lightning", msgs, stage="propose", variant=0)
    await client.chat("lightning", msgs, stage="propose", variant=1)
    assert route.call_count == 2


@respx.mock
async def test_ultra_sends_openrouter_reasoning_budget(client):
    route = respx.post(ULTRA_URL).mock(return_value=httpx.Response(200, json=completion("ok")))
    await client.chat("ultra", [{"role": "user", "content": "q"}], stage="confirm", thinking=2048, max_tokens=100)
    body = route.calls[0].request.read().replace(b" ", b"")
    assert b'"reasoning":{"max_tokens":2048}' in body
    assert b'"max_tokens":2148' in body
    assert route.calls[0].request.headers["X-Title"] == "Nightshift"


async def test_refuses_calls_that_could_exceed_the_cap(tmp_path):
    settings = Settings(api_key="t", budget_usd=0.001, cache_path=tmp_path / "c", runs_dir=tmp_path)
    client = NemotronClient(settings, cache=ResponseCache(":memory:"), models=MODELS)
    with pytest.raises(BudgetExceeded):
        await client.chat("ultra", [{"role": "user", "content": "q"}], stage="confirm", max_tokens=4096)
    assert client.budget.spent_usd == 0 and client.budget.reserved_usd == 0


@respx.mock
async def test_retries_rate_limits_and_releases_reservation_on_failure(client, monkeypatch):
    monkeypatch.setattr("nightshift.llm.client.asyncio.sleep", _no_sleep)
    respx.post(LIGHTNING_URL).mock(
        side_effect=[httpx.Response(429), httpx.Response(200, json=completion("done"))]
    )
    assert (await client.chat("lightning", [{"role": "user", "content": "a"}], stage="s")).text == "done"

    respx.post(LIGHTNING_URL).mock(return_value=httpx.Response(400, json={"error": "bad"}))
    with pytest.raises(httpx.HTTPStatusError):
        await client.chat("lightning", [{"role": "user", "content": "b"}], stage="s")
    assert client.budget.reserved_usd == pytest.approx(0.0)


def test_concurrent_reservations_cannot_overshoot():
    budget = Budget(1.0)
    budget.reserve(0.6)
    with pytest.raises(BudgetExceeded):
        budget.reserve(0.6)


@pytest.mark.parametrize(
    "message, expected",
    [
        ({"content": "<think>hmm</think>391"}, ("391", "hmm")),
        ({"content": "hmm</think>\n391"}, ("391", "hmm")),
        ({"content": "391", "reasoning_content": "hmm"}, ("391", "hmm")),
        ({"content": "391"}, ("391", "")),
    ],
)
def test_split_reasoning(message, expected):
    assert split_reasoning(message) == expected


def _answer(text):
    return LLMResult("lightning", "m", 0, text, "", 0, 0, 0.0, False, "stop")


@pytest.mark.parametrize(
    "text",
    [
        '{"a": 1}',
        '```json\n{"a": 1}\n```',
        'Here it is:\n```\n{"a": 1}\n```\nDone.',
        'Sure. {"a": 1}',
    ],
)
def test_json_answer_with_or_without_a_fence(text):
    assert _answer(text).json() == {"a": 1}


def test_json_answer_keeps_a_fence_quoted_inside_a_string():
    # An evidence excerpt quoting a README code block: cutting at its fence broke the object.
    excerpt = '```python\ndata = {"server": {"host": "example.org"}}\nassert loads_ini(dumps_ini(data)) == data\n```'
    payload = {"contracts": [{"contract_id": "c0", "evidence": [{"source": "README.md", "excerpt": excerpt}]}]}
    assert _answer(json.dumps(payload)).json() == payload
    assert _answer("```json\n" + json.dumps(payload) + "\n```").json() == payload


def test_json_answer_without_an_object_is_refused():
    with pytest.raises(ValueError):
        _answer("no object here").json()


async def _no_sleep(_):
    return None


def test_thinking_fields_use_openrouter_reasoning_controls():
    from nightshift.llm.client import thinking_fields

    assert thinking_fields(0) == {"reasoning": {"enabled": False}}
    assert thinking_fields(512) == {"reasoning": {"max_tokens": 512}}


def test_free_profile_uses_free_nemotron_variants():
    from nightshift.config import build_models

    models = build_models("free")
    assert set(models) == {"lightning", "super", "ultra"}
    for spec in models.values():
        assert spec.model_id.startswith("nvidia/nemotron") and spec.model_id.endswith(":free")
        assert spec.is_free


def test_paid_profile_has_real_prices_for_every_tier():
    from nightshift.config import build_models

    for spec in build_models("paid").values():
        assert spec.model_id.startswith("nvidia/nemotron") and not spec.model_id.endswith(":free")
        assert spec.input_price > 0 and spec.output_price > 0


def test_unknown_paid_model_requires_explicit_prices(monkeypatch):
    import pytest
    from nightshift.config import build_models

    monkeypatch.setenv("NIGHTSHIFT_SUPER_MODEL", "nvidia/some-future-model")
    with pytest.raises(ValueError, match="NIGHTSHIFT_SUPER_PRICES"):
        build_models("paid")
    monkeypatch.setenv("NIGHTSHIFT_SUPER_PRICES", "0.1,0.5")
    assert build_models("paid")["super"].output_price == 0.5


def test_nvidia_profile_uses_nvidias_endpoint_at_no_cost():
    models = build_models("nvidia")
    assert set(models) == {"lightning", "super", "ultra"}
    for spec in models.values():
        assert spec.provider == "nvidia" and spec.provider_name == "NVIDIA"
        assert spec.base_url.startswith("https://integrate.api.nvidia.com/v1")
        assert spec.model_id.startswith("nvidia/nemotron") and not spec.model_id.endswith(":free")
        assert spec.is_free
    # Same model ID as OpenRouter's paid Ultra, but priced by provider, not by ID.
    paid_ultra = build_models("paid")["ultra"]
    assert paid_ultra.model_id == models["ultra"].model_id and not paid_ultra.is_free
    assert paid_ultra.provider == "openrouter"


@respx.mock
async def test_nvidia_rate_limit_names_nvidia_without_openrouter_advice(tmp_path, monkeypatch):
    from nightshift.llm.client import RateLimited

    monkeypatch.setattr("nightshift.llm.client.asyncio.sleep", _no_sleep)
    nvidia = build_models("nvidia")
    settings = Settings(api_key="t", budget_usd=0.0, cache_path=tmp_path / "c", runs_dir=tmp_path)
    client = NemotronClient(settings, cache=ResponseCache(":memory:"), models=nvidia, max_retries=1)
    route = respx.post(nvidia["lightning"].base_url.rstrip("/") + "/chat/completions").mock(
        return_value=httpx.Response(429, json={"status": 429, "title": "Too Many Requests"}))
    with pytest.raises(RateLimited, match=r"^NVIDIA rate limit \(HTTP 429\).*40 requests/minute") as info:
        await client.chat("lightning", [{"role": "user", "content": "q"}], stage="s")
    assert "OpenRouter" not in str(info.value)
    assert route.call_count == 2


@respx.mock
async def test_prefers_openrouter_reported_cost(client):
    body = completion("ok")
    body["usage"]["cost"] = 0.000123
    respx.post(LIGHTNING_URL).mock(return_value=httpx.Response(200, json=body))
    result = await client.chat("lightning", [{"role": "user", "content": "q"}], stage="s")
    assert result.cost_usd == pytest.approx(0.000123)
    assert client.budget.spent_usd == pytest.approx(0.000123)


@respx.mock
async def test_error_object_in_a_200_response_is_retried_not_crashed(client, monkeypatch):
    monkeypatch.setattr("nightshift.llm.client.asyncio.sleep", _no_sleep)
    respx.post(LIGHTNING_URL).mock(side_effect=[
        httpx.Response(200, json={"error": {"code": 502, "message": "upstream provider failed"}}),
        httpx.Response(200, json=completion("recovered")),
    ])
    result = await client.chat("lightning", [{"role": "user", "content": "q"}], stage="s")
    assert result.text == "recovered"
    assert client.budget.pending and "upstream provider failed" in client.budget.pending[0]["reason"]


@respx.mock
async def test_non_retryable_provider_error_surfaces_clearly(client):
    from nightshift.llm.client import ProviderError

    respx.post(LIGHTNING_URL).mock(return_value=httpx.Response(
        200, json={"error": {"code": 400, "message": "model does not exist"}}))
    with pytest.raises(ProviderError, match="model does not exist"):
        await client.chat("lightning", [{"role": "user", "content": "q"}], stage="s")


@respx.mock
async def test_retry_after_header_sets_the_wait(client, monkeypatch):
    waits = []

    async def record(seconds):
        waits.append(seconds)

    monkeypatch.setattr("nightshift.llm.client.asyncio.sleep", record)
    respx.post(LIGHTNING_URL).mock(side_effect=[
        httpx.Response(429, headers={"Retry-After": "7"}), httpx.Response(200, json=completion("ok"))])
    await client.chat("lightning", [{"role": "user", "content": "q"}], stage="s")
    assert waits == [7.0]


@respx.mock
async def test_free_model_token_overrun_is_recorded_without_halting(tmp_path):
    settings = Settings(api_key="t", budget_usd=0.0, cache_path=tmp_path / "c", runs_dir=tmp_path)
    client = NemotronClient(settings, cache=ResponseCache(":memory:"), models=FREE)
    url = FREE["lightning"].base_url.rstrip("/") + "/chat/completions"
    respx.post(url).mock(return_value=httpx.Response(200, json=completion("ok", completion_tokens=10_000)))
    result = await client.chat("lightning", [{"role": "user", "content": "q"}], stage="s", max_tokens=10)
    assert result.text == "ok" and client.budget.blocked_reason is None
    assert client.budget.attempts[-1]["warning"]


@respx.mock
async def test_daily_free_quota_stops_at_once_with_openrouters_reason(client, monkeypatch):
    from nightshift.llm.client import RateLimited

    monkeypatch.setattr("nightshift.llm.client.asyncio.sleep", _no_sleep)
    route = respx.post(LIGHTNING_URL).mock(return_value=httpx.Response(
        429, headers={"X-RateLimit-Reset": "1796083200000"},
        json={"error": {"code": 429, "message": "Rate limit exceeded: free-models-per-day"}}))
    with pytest.raises(RateLimited, match="free-models-per-day.*Resets at 2026-12-01 00:00 UTC.*Add credits"):
        await client.chat("lightning", [{"role": "user", "content": "q"}], stage="s")
    assert route.call_count == 1


@respx.mock
async def test_per_minute_limit_waits_longer_then_reports_the_reason(client, monkeypatch):
    from nightshift.llm.client import RateLimited

    waits = []

    async def record(seconds):
        waits.append(seconds)

    monkeypatch.setattr("nightshift.llm.client.asyncio.sleep", record)
    respx.post(LIGHTNING_URL).mock(return_value=httpx.Response(
        429, json={"error": {"code": 429, "message": "Rate limit exceeded: free-models-per-min"}}))
    with pytest.raises(RateLimited, match="free-models-per-min"):
        await client.chat("lightning", [{"role": "user", "content": "q"}], stage="s")
    assert waits == [15, 30, 60, 60]


@respx.mock
async def test_a_json_reply_stuck_in_whitespace_is_asked_again_without_the_json_constraint(client):
    # Seen in every evaluation run: '{"rule": "all(k != \'=\' for k in x), ' then whitespace to max_tokens.
    stuck = completion('{"rule": "all(k != \'=\' for k in x), ' + " \n" * 300)
    stuck["choices"][0]["finish_reason"] = "length"
    route = respx.post(LIGHTNING_URL).mock(side_effect=[httpx.Response(200, json=stuck),
                                                        httpx.Response(200, json=completion('{"rule": null}'))])
    result = await client.chat("lightning", [{"role": "user", "content": "q"}], stage="domain", json_mode=True)
    assert result.json() == {"rule": None} and route.call_count == 2
    first, second = (json.loads(call.request.content) for call in route.calls)
    assert first["response_format"] == {"type": "json_object"} and "response_format" not in second


@respx.mock
async def test_an_ordinary_truncated_reply_is_not_asked_again(client):
    cut = completion('{"rule": "all(k != \'=\' for k in x' + "x" * 300, completion_tokens=100)
    cut["choices"][0]["finish_reason"] = "length"
    route = respx.post(LIGHTNING_URL).mock(return_value=httpx.Response(200, json=cut))
    await client.chat("lightning", [{"role": "user", "content": "q"}], stage="domain", json_mode=True)
    assert route.call_count == 1


@respx.mock
async def test_a_request_that_never_completes_is_abandoned_at_the_deadline_and_retried(client, monkeypatch):
    # An evaluation sat two hours on one call: httpx's read timeout bounds only the gap between bytes.
    monkeypatch.setattr("nightshift.llm.client.REQUEST_DEADLINE_S", 0.05)
    monkeypatch.setattr(asyncio, "sleep", _no_sleep)
    calls = []

    async def respond(request):
        calls.append(request)
        if len(calls) == 1:
            await asyncio.Event().wait()  # the provider never answers
        return httpx.Response(200, json=completion("ok"))

    respx.post(LIGHTNING_URL).mock(side_effect=respond)
    result = await client.chat("lightning", [{"role": "user", "content": "q"}], stage="t")
    assert result.text == "ok" and len(calls) == 2
