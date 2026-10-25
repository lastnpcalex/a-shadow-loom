"""OpenRouter model-registration invariants.

Two bug classes are pinned here:

1. Cross-file drift — a model slug added to one registry (openrouter_client,
   server.CC_MODELS, model_context, static/*.js) but missed in another. Cheap,
   offline, always runs.
2. Invented slugs — a slug that looks plausible but does not exist upstream, so
   the model only fails at generation time with "It may not exist or you may not
   have access to it". Needs the network + a key, so it is opt-in.
"""

import os
import re
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent


def _registered_slugs() -> set[str]:
    from exo.providers import openrouter_client

    return {
        openrouter_client.model_slug(m["name"]) for m in openrouter_client.DEFAULT_MODELS
    }


def test_registered_slugs_are_recognized_everywhere():
    """Every curated slug must be classified as OpenRouter by both classifiers."""
    from exo.core import model_context
    from exo.providers import openrouter_client

    slugs = _registered_slugs()
    assert slugs, "no OpenRouter models registered"

    for slug in slugs:
        prefixed = f"{openrouter_client.MODEL_PREFIX}{slug}"
        assert openrouter_client.is_openrouter_model(prefixed), slug
        assert openrouter_client.is_openrouter_model(slug), slug
        assert model_context.is_openrouter(prefixed), slug
        assert model_context.is_openrouter(slug), slug
        # An OpenRouter model must never fall into the local-llama bucket, or it
        # would inherit the wrong handoff threshold.
        assert not model_context.is_local_llama(prefixed), slug


def test_registered_slugs_appear_in_cc_model_picker():
    import server

    groups = {g["group"]: g["models"] for g in server.CC_MODELS}
    assert "OpenRouter" in groups, "OpenRouter group missing from CC_MODELS"
    picker = {m["value"] for m in groups["OpenRouter"]}

    for slug in _registered_slugs():
        assert f"openrouter:{slug}" in picker, f"{slug} missing from CC_MODELS picker"


def test_registered_slugs_have_explicit_handoff_thresholds():
    """A slug with no threshold silently inherits the 200k Anthropic default."""
    from exo.core import model_context

    for slug in _registered_slugs():
        threshold = model_context.handoff_threshold(f"openrouter:{slug}")
        assert threshold != model_context.THRESHOLD_ANTHROPIC_STD, (
            f"{slug} has no explicit threshold in model_context.handoff_threshold"
        )


def test_glm_53_flash_routes_through_openrouter_and_goose():
    from exo.providers import goose_client
    import server

    slug = "z-ai/glm-5.3-flash"
    assert server._mode_for_cc_model(f"openrouter:{slug}") == "openrouter"
    assert server._goose_selector_for_model(f"openrouter:{slug}") == (
        f"goose:openrouter:{slug}"
    )
    assert goose_client.split_goose_model(f"goose:openrouter:{slug}") == (
        "openrouter",
        slug,
    )


@pytest.mark.parametrize("script", ["app.js", "chat.js"])
def test_frontend_knows_every_registered_slug(script):
    """Run the consumer, not a check demanding duplicated model lists in JS."""
    import json
    from tests.js_model_registry import evaluate
    slugs = sorted(_registered_slugs())
    function = "_isOpenRouterModel(m)" if script == "app.js" else "_agentKindForModel(m, {mode: 'goose'}) === 'openrouter'"
    assert evaluate(json.dumps(slugs) + ".map(m => " + function + ")") == [True] * len(slugs)


def test_openrouter_stream_sends_reasoning_on_the_thinking_channel(monkeypatch):
    """Reasoning deltas must not be yielded as bare strings.

    Weave/OODA concatenate every bare string into the visible message body, so a
    bare reasoning delta leaks chain-of-thought into chat for reasoning models
    (deepseek-v4-flash, glm-5.2, kimi-k2.7).
    """
    import asyncio

    from exo.providers import llama_client

    class FakeStreamResponse:
        status_code = 200

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

        async def aread(self):
            return b""

        async def aiter_lines(self):
            yield 'data: {"choices":[{"delta":{"reasoning":"secret plan"}}]}'
            yield 'data: {"choices":[{"delta":{"content":"visible answer"}}]}'
            yield "data: [DONE]"

    class FakeClient:
        def stream(self, method, url, json, headers, timeout):
            return FakeStreamResponse()

    monkeypatch.setattr(llama_client, "_client", lambda: FakeClient())
    monkeypatch.setattr(
        llama_client.openrouter_client, "ensure_budget_available", _noop_async
    )

    async def collect():
        out = []
        async for item in llama_client.stream_chat(
            [{"role": "user", "content": "hi"}],
            model="openrouter:deepseek/deepseek-v4-flash-0731",
        ):
            out.append(item)
        return out

    items = asyncio.run(collect())

    visible = "".join(i for i in items if isinstance(i, str))
    thinking = "".join(
        i["text"] for i in items if isinstance(i, dict) and i.get("type") == "thinking_delta"
    )

    assert visible == "visible answer"
    assert thinking == "secret plan"
    assert "secret plan" not in visible


async def test_openrouter_budget_preflight_requires_fresh_status(monkeypatch):
    from exo.providers import openrouter_client

    calls = 0

    class FakeResponse:
        status_code = 200

        def json(self):
            return {"data": {"usage_weekly": 1.0, "usage_monthly": 2.0}}

    class FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

        async def get(self, url, headers):
            nonlocal calls
            calls += 1
            return FakeResponse()

    openrouter_client._key_status_cache.update({
        "token": "",
        "fetched_at": 0.0,
        "status": None,
    })
    monkeypatch.setattr(openrouter_client, "api_key", lambda: "sk-or-test")
    monkeypatch.setattr(openrouter_client.httpx, "AsyncClient", FakeClient)

    await openrouter_client.ensure_budget_available(projected_cost_usd=0.01)
    await openrouter_client.ensure_budget_available(projected_cost_usd=0.01)

    assert calls == 2


async def _noop_async(*args, **kwargs):
    return None


@pytest.mark.parametrize('harness', ['goose', 'claude'])
@pytest.mark.parametrize('resume', [False, True])
@pytest.mark.parametrize('preparation', [False, True])
async def test_openrouter_agent_launch_blocks_over_budget_before_side_effects(monkeypatch, harness, resume, preparation):
    from unittest.mock import AsyncMock
    from exo.providers import claude_client
    from exo.providers import goose_client
    from exo.providers import openrouter_client as router

    monkeypatch.setattr(router.config, 'openrouter_weekly_limit_usd', 10)
    monkeypatch.setattr(router.config, 'openrouter_monthly_limit_usd', 40)
    status = AsyncMock(return_value={'usage_weekly': 12.18, 'usage_monthly': 16.17})
    monkeypatch.setattr(router, 'current_key_status', status)
    launch = AsyncMock(side_effect=AssertionError('Must not start a provider'))
    monkeypatch.setattr(claude_client.asyncio, 'create_subprocess_exec', launch)
    monkeypatch.setattr(claude_client, '_configure_permission_hook', lambda *args: pytest.fail('Must gate before file writes'))
    with pytest.raises(router.OpenRouterBudgetError, match='weekly budget reached'):
        if harness == 'claude':
            await claude_client.run_claude('fixture', '.', use_openrouter=True,
                resume_session_id='fixture' if resume else None, preparation=preparation)
        else:
            await goose_client.run_goose('fixture', model='goose:openrouter:z-ai/glm-5.3-flash',
                resume_session_id='fixture' if resume else None, preparation=preparation, agent_run_id='child')
    launch.assert_not_awaited()
    status.assert_awaited_once_with(use_cache=False)


@pytest.mark.parametrize('missing', [None, 'bad', float('nan'), float('inf'), True, -1])
async def test_openrouter_budget_unknown_usage_fails_closed(monkeypatch, missing):
    from exo.providers import openrouter_client as router
    monkeypatch.setattr(router.config, 'openrouter_weekly_limit_usd', 10)
    with pytest.raises(router.OpenRouterBudgetError, match='cannot be verified'):
        await router.ensure_budget_available(status={'usage_weekly': missing, 'usage_monthly': 0})


async def test_openrouter_monthly_and_provider_caps_and_under_budget(monkeypatch):
    from exo.providers import openrouter_client as router
    monkeypatch.setattr(router.config, 'openrouter_weekly_limit_usd', 10)
    monkeypatch.setattr(router.config, 'openrouter_monthly_limit_usd', 40)
    status = {'usage_weekly': 1, 'usage_monthly': 39.99}
    with pytest.raises(router.OpenRouterBudgetError, match='monthly budget reached'):
        await router.ensure_budget_available(status=status, projected_cost_usd=.02)
    status.update(usage_monthly=2, limit=50, limit_remaining=0)
    with pytest.raises(router.OpenRouterBudgetError, match='key spending limit reached'):
        await router.ensure_budget_available(status=status)
    status['limit_remaining'] = 10
    assert await router.ensure_budget_available(status=status, projected_cost_usd=.01) == status


@pytest.mark.skipif(
    not os.environ.get("LOOM_TEST_OPENROUTER_LIVE"),
    reason="set LOOM_TEST_OPENROUTER_LIVE=1 to validate slugs against the live catalog",
)
def test_registered_slugs_exist_upstream():
    """Catches invented/misremembered slugs before they fail at generation time."""
    import httpx

    from exo.providers import openrouter_client

    catalog = httpx.get("https://openrouter.ai/api/v1/models", timeout=60).json()
    available = {m["id"] for m in catalog.get("data", [])}
    missing = sorted(_registered_slugs() - available)
    assert not missing, f"slugs not present on OpenRouter: {missing}"
