"""A child model must come from the live catalog, not from the model's memory.

Rule-only registry matches are family guesses ("gpt-4o looks like Codex"), not
evidence that the harness accepts the name, so they must not authorize a launch.
"""
from exo.runtime import subagent_models

GROUPS = [
    {"group": "Anthropic (CC)", "models": [
        {"value": "sonnet", "label": "Sonnet"},
        {"value": "claude-haiku-5-5", "label": "Claude Haiku 5.5"},
    ]},
    {"group": "ChatGPT Codex (codex)", "models": [
        {"value": "codex-gpt-5.7", "label": "Codex GPT 5.7"},
    ]},
    {"group": "Antigravity (agy)", "models": [
        {"value": "gemini:gemini-3.7-flash", "label": "Gemini 3.7 Flash"},
    ]},
    {"group": "Local models", "models": [
        {"value": "qwen3.5-coder-32b.gguf", "label": "Qwen 3.5 Coder"},
    ]},
]


def test_catalog_maps_picker_groups_to_child_harnesses():
    by_harness = subagent_models.catalog(GROUPS)
    assert by_harness["claude"] == ["sonnet", "claude-haiku-5-5"]
    assert by_harness["codex"] == ["codex-gpt-5.7"]
    assert by_harness["gemini"] == ["gemini:gemini-3.7-flash"]
    assert by_harness["local"] == ["qwen3.5-coder-32b.gguf"]


def test_current_names_pass_for_every_harness():
    by_harness = subagent_models.catalog(GROUPS)
    for harness, model in [
        ("claude", "sonnet"),
        ("claude", "claude-haiku-5-5"),
        ("cc", "sonnet"),
        ("codex", "codex-gpt-5.7"),
        ("codex", "gpt-5.7"),
        ("agy", "gemini:gemini-3.7-flash"),
        ("agy", "gemini-3.7-flash"),
        ("local", "qwen3.5-coder-32b.gguf"),
    ]:
        assert subagent_models.check(harness, model, by_harness) is None, (harness, model)


def test_invented_claude_name_is_refused_and_names_current_models():
    by_harness = subagent_models.catalog(GROUPS)
    refusal = subagent_models.check("claude", "claude-3-5-sonnet-20241022", by_harness)
    assert refusal, "an invented Claude name must not launch"
    assert "not a current claude model" in refusal
    assert "sonnet" in refusal
    assert "list_subagent_models" in refusal


def test_rule_classified_codex_name_is_still_refused():
    # gpt-4o resolves to the codex harness by family rule, which is exactly how a
    # child used to be launched into "'gpt-4o' is not supported" seconds later.
    by_harness = subagent_models.catalog(GROUPS)
    refusal = subagent_models.check("codex", "gpt-4o", by_harness)
    assert refusal, "a family rule must not authorize a launch"
    assert "codex-gpt-5.7" in refusal


def test_openrouter_selector_is_usable_from_the_claude_harness():
    groups = GROUPS + [{"group": "OpenRouter", "models": [
        {"value": "openrouter:z-ai/glm-5.3-flash", "label": "GLM 5.3 Flash"},
    ]}]
    by_harness = subagent_models.catalog(groups)
    assert subagent_models.check("claude", "openrouter:z-ai/glm-5.3-flash", by_harness) is None


def test_historical_catalog_slug_stays_launchable():
    # A concrete catalog model (not a rule) remains valid even when curation
    # hides it from the picker, so saved conversations keep working.
    by_harness = subagent_models.catalog(GROUPS)
    assert subagent_models.check("claude", "claude-haiku-5-5", by_harness) is None


def test_missing_catalog_fails_open():
    assert subagent_models.check("claude", "claude-3-5-sonnet-20241022", {}) is None


def test_empty_model_keeps_inheritance_and_defaults():
    by_harness = subagent_models.catalog(GROUPS)
    assert subagent_models.check("claude", "", by_harness) is None


def test_describe_shapes_one_harness_or_all():
    by_harness = subagent_models.catalog(GROUPS)
    assert subagent_models.describe(by_harness, "cc") == {
        "harness": "claude",
        "models": ["sonnet", "claude-haiku-5-5"],
        "recommended": "sonnet",
        "guidance": subagent_models.GUIDANCE,
    }
    described = subagent_models.describe(by_harness)
    assert described["harnesses"]["claude"] == ["sonnet", "claude-haiku-5-5"]
    assert described["recommended"]["claude"] == "sonnet"


def test_describe_steers_away_from_remembered_models():
    """Guidance must be explicit: newest-first, no remembered or older names."""
    guidance = subagent_models.describe(subagent_models.catalog(GROUPS), "codex")["guidance"]
    assert "newest-first" in guidance
    assert "recommended (first)" in guidance
    assert "never launch a model from memory" in guidance.lower()
    assert "older generation" in guidance
    assert subagent_models.describe(subagent_models.catalog(GROUPS), "codex")["recommended"] == "codex-gpt-5.7"


def test_suggestions_follow_catalog_order_not_string_similarity():
    """Curated order is newest-first; a similar older name must not lead."""
    groups = [{"group": "ChatGPT Codex (codex)", "models": [
        {"value": "codex-gpt-6.1-sol"},
        {"value": "codex-gpt-6-astra"},
        {"value": "codex-gpt-6-sol"},
        {"value": "codex-gpt-5.6-sol"},
    ]}]
    refusal = subagent_models.check("codex", "gpt-4o", subagent_models.catalog(groups))
    assert refusal
    assert refusal.index("codex-gpt-6.1-sol") < refusal.index("codex-gpt-5.6-sol")
    assert refusal.index("codex-gpt-6.1-sol") < refusal.index("codex-gpt-6-sol")


def test_saved_order_wins_and_recommended_follows_it():
    groups = [{"group": "OpenRouter", "models": [
        {"value": "openrouter:z-ai/glm-5.2"},
        {"value": "openrouter:z-ai/glm-5.3-flash"},
        {"value": "openrouter:moonshotai/kimi-k3.1-pro"},
    ]}]
    by_harness = subagent_models.catalog(groups)
    described = subagent_models.describe(by_harness, "openrouter", order=[
        "openrouter:z-ai/glm-5.3-flash",
        "openrouter:moonshotai/kimi-k3.1-pro",
    ])
    assert described["models"][0] == "openrouter:z-ai/glm-5.3-flash"
    assert described["recommended"] == "openrouter:z-ai/glm-5.3-flash"
    assert described["models"][-1] == "openrouter:z-ai/glm-5.2"


def test_order_ignores_other_harnesses_and_keeps_unordered_models_stable():
    groups = [
        {"group": "Anthropic (CC)", "models": [
            {"value": "sonnet"}, {"value": "opus"},
        ]},
        {"group": "ChatGPT Codex", "models": [
            {"value": "codex-gpt-6.1-sol"},
        ]},
    ]
    by_harness = subagent_models.catalog(groups)
    assert subagent_models.describe(by_harness, "claude")["models"] == ["sonnet", "opus"]
    described = subagent_models.describe(by_harness, "claude", order=[
        "codex-gpt-6.1-sol", "opus",
    ])
    assert described["models"] == ["opus", "sonnet"]
    assert described["recommended"] == "opus"


def test_all_harness_recommended_uses_the_saved_order():
    groups = [
        {"group": "Anthropic (CC)", "models": [
            {"value": "sonnet"}, {"value": "opus"},
        ]},
        {"group": "ChatGPT Codex", "models": [
            {"value": "codex-gpt-6.1-sol"},
        ]},
    ]
    by_harness = subagent_models.catalog(groups)
    described = subagent_models.describe(by_harness, order=["opus", "codex-gpt-6.1-sol"])
    assert described["recommended"]["claude"] == "opus"
    assert described["recommended"]["codex"] == "codex-gpt-6.1-sol"


def test_guidance_tells_agents_to_check_usage():
    guidance = subagent_models.describe(subagent_models.catalog(GROUPS), "claude")["guidance"]
    assert "usage block" in guidance
    assert "100%" in guidance
    assert "saved order" in guidance


def test_describe_excludes_unavailable_and_exhausted_harnesses():
    groups = GROUPS + [{"group": "OpenRouter", "models": [
        {"value": "openrouter:z-ai/glm-5.3-flash", "label": "GLM 5.3 Flash"},
    ]}]
    by_harness = subagent_models.catalog(groups)
    usage = {
        "providers": [
            {"provider": "claude", "status": "unavailable", "windows": []},
            {"provider": "codex", "status": "ok", "windows": [{"label": "5-hour", "used_percent": 100.0}]},
            {"provider": "antigravity", "status": "ok", "windows": [{"label": "Daily", "used_percent": 15.0}]},
        ],
        "openrouter": {"status": "unavailable", "reason": "OpenRouter API key is not configured."},
    }
    described = subagent_models.describe(by_harness, usage=usage)
    assert set(described["harnesses"]) == {"gemini", "local"}
    assert set(described["recommended"]) == {"gemini", "local"}
    assert described["excluded_harnesses"] == {
        "claude": "unavailable",
        "codex": "exhausted",
        "openrouter": "unavailable",
    }

    claude_only = subagent_models.describe(by_harness, "claude", usage=usage)
    assert claude_only["models"] == []
    assert claude_only["recommended"] is None
    assert claude_only["excluded_reason"] == "unavailable"


def test_describe_keeps_all_names_when_usage_probe_itself_errored():
    by_harness = subagent_models.catalog(GROUPS)
    described = subagent_models.describe(by_harness, usage={"status": "unavailable", "error": "timeout"})
    assert set(described["harnesses"]) == {"claude", "codex", "gemini", "local"}
    assert described["recommended"]["claude"] == "sonnet"
    assert "excluded_harnesses" not in described


async def test_agent_models_route_excludes_unavailable_only_when_usage_requested(monkeypatch):
    from httpx import ASGITransport, AsyncClient
    import server
    from exo.runtime import subagent_usage

    async def _fake_catalog():
        return GROUPS

    async def _fake_usage():
        return {
            "providers": [
                {"provider": "claude", "status": "unavailable", "windows": []},
                {"provider": "codex", "status": "ok", "windows": [{"label": "5h", "used_percent": 20.0}]},
            ],
            "openrouter": {"status": "ok"},
        }

    monkeypatch.setattr(server, "_canonical_picker_catalog", _fake_catalog)
    monkeypatch.setattr(server, "_subagent_model_order", lambda: [])
    monkeypatch.setattr(subagent_usage, "snapshot", _fake_usage)

    transport = ASGITransport(app=server.app)
    async with AsyncClient(transport=transport, base_url="http://127.0.0.1:3000") as client:
        # Admin ordering route (no usage=1) retains all harnesses.
        plain = await client.get("/api/agent-models")
        assert plain.status_code == 200
        assert "claude" in plain.json()["harnesses"]
        assert "claude" in plain.json()["recommended"]

        # Agent recommendation route (usage=1) excludes unavailable claude.
        with_usage = await client.get("/api/agent-models?usage=1")
        assert with_usage.status_code == 200
        body = with_usage.json()
        assert "claude" not in body["harnesses"]
        assert "claude" not in body["recommended"]
        assert body["recommended"]["codex"] == "codex-gpt-5.7"
        assert body["excluded_harnesses"] == {"claude": "unavailable"}


def test_antigravity_exogoo_exhaustion_keeps_gemini_models_available():
    groups = [{"group": "Antigravity (agy)", "models": [
        {"value": "gemini:gemini-4-hydrogen-medium", "label": "Gemini 4 Hydrogen (Medium)"},
        {"value": "gemini:claude-sonnet-5-5-low", "label": "Claude Sonnet 5.5 (Low)"},
        {"value": "gemini:gpt-oss-120b-medium", "label": "GPT-OSS 120B (Medium)"},
    ]}]
    by_harness = subagent_models.catalog(groups)
    usage = {
        "providers": [
            {"provider": "antigravity", "status": "ok", "windows": [
                {"label": "Gemini Models: 5-hour", "used_percent": 28.0},
                {"label": "Gemini Models: Weekly", "used_percent": 9.0},
                {"label": "Claude and GPT models: Weekly", "used_percent": 100.0},
            ]},
        ],
    }
    described = subagent_models.describe(by_harness, "gemini", usage=usage)
    assert described["models"] == ["gemini:gemini-4-hydrogen-medium"]
    assert described["recommended"] == "gemini:gemini-4-hydrogen-medium"
    assert "excluded_reason" not in described
    all_described = subagent_models.describe(by_harness, usage=usage)
    assert all_described["harnesses"]["gemini"] == ["gemini:gemini-4-hydrogen-medium"]
    assert "excluded_harnesses" not in all_described


def test_antigravity_gemini_exhaustion_keeps_exogoo_models_available():
    groups = [{"group": "Antigravity (agy)", "models": [
        {"value": "gemini:gemini-4-hydrogen-medium", "label": "Gemini 4 Hydrogen (Medium)"},
        {"value": "gemini:claude-sonnet-5-5-low", "label": "Claude Sonnet 5.5 (Low)"},
    ]}]
    by_harness = subagent_models.catalog(groups)
    usage = {
        "providers": [
            {"provider": "antigravity", "status": "ok", "windows": [
                {"label": "Gemini Models: 5-hour", "used_percent": 100.0},
                {"label": "Claude and GPT models: Weekly", "used_percent": 20.0},
            ]},
        ],
    }
    described = subagent_models.describe(by_harness, "gemini", usage=usage)
    assert described["models"] == ["gemini:claude-sonnet-5-5-low"]
    assert described["recommended"] == "gemini:claude-sonnet-5-5-low"


def test_antigravity_both_pools_exhausted_excludes_gemini_harness():
    groups = [{"group": "Antigravity (agy)", "models": [
        {"value": "gemini:gemini-4-hydrogen-medium", "label": "Gemini 4 Hydrogen (Medium)"},
        {"value": "gemini:claude-sonnet-5-5-low", "label": "Claude Sonnet 5.5 (Low)"},
    ]}]
    by_harness = subagent_models.catalog(groups)
    usage = {
        "providers": [
            {"provider": "antigravity", "status": "ok", "windows": [
                {"label": "Gemini Models: 5-hour", "used_percent": 100.0},
                {"label": "Claude and GPT models: Weekly", "used_percent": 100.0},
            ]},
        ],
    }
    described = subagent_models.describe(by_harness, usage=usage)
    assert "gemini" not in described["harnesses"]
    assert described["excluded_harnesses"] == {"gemini": "exhausted"}


def test_describe_hides_disabled_models_and_harnesses_and_sorts_disfavored_last():
    by_harness = subagent_models.catalog(GROUPS)
    described = subagent_models.describe(
        by_harness,
        disabled_models=["sonnet", "qwen3.5-coder-32b.gguf"],
        disabled_harnesses=["gemini"],
        disfavored_harnesses=["codex"],
    )
    assert described["harnesses"] == {
        "claude": ["claude-haiku-5-5"],
        "codex": ["codex-gpt-5.7"],
    }
    assert described["recommended"] == {
        "claude": "claude-haiku-5-5",
        "codex": "codex-gpt-5.7",
    }
    assert described["excluded_harnesses"] == {
        "gemini": "disabled",
        "local": "disabled",
    }
    assert "disfavored" in described["guidance"].lower()
    assert "codex" in described["guidance"]
    assert "sonnet" not in described["harnesses"]["claude"]

    specific = subagent_models.describe(
        by_harness, "claude", disabled_models=["sonnet"])
    assert specific["models"] == ["claude-haiku-5-5"]
    assert specific["recommended"] == "claude-haiku-5-5"
    disabled = subagent_models.describe(by_harness, "gemini", disabled_harnesses=["gemini"])
    assert disabled["models"] == []
    assert disabled["excluded_reason"] == "disabled"


def test_describe_include_disabled_returns_full_catalog_for_admin():
    by_harness = subagent_models.catalog(GROUPS)
    described = subagent_models.describe(
        by_harness,
        order=["claude-haiku-5-5", "sonnet"],
        disabled_models=["sonnet"],
        disabled_harnesses=["codex"],
        disfavored_harnesses=["gemini"],
        include_disabled=True,
    )
    assert described["harnesses"]["claude"] == ["claude-haiku-5-5", "sonnet"]
    assert described["harnesses"]["codex"] == ["codex-gpt-5.7"]
    assert described["disabled_models"] == ["sonnet"]
    assert described["disabled_harnesses"] == ["codex"]
    assert described["disfavored_harnesses"] == ["gemini"]
    assert described["recommended"]["claude"] == "claude-haiku-5-5"
    assert "codex" not in described["recommended"]
    assert list(described["harnesses"])[-1] == "gemini"


def test_preference_refusal_rejects_disabled_harness_and_model_forms():
    assert subagent_models.preference_refusal("cc", "sonnet") is None
    assert subagent_models.preference_refusal(
        "claude", "sonnet", disabled_models=["sonnet"])
    assert subagent_models.preference_refusal(
        "codex", "gpt-5.7", disabled_models=["codex-gpt-5.7"])
    assert subagent_models.preference_refusal(
        "gemini", "gemini-3.7-flash",
        disabled_models=["gemini:gemini-3.7-flash"])
    assert subagent_models.preference_refusal(
        "agy", "gemini:gemini-3.7-flash", disabled_harnesses=["gemini"])


async def test_agent_models_route_honors_saved_preferences(monkeypatch):
    from httpx import ASGITransport, AsyncClient
    import server

    async def _fake_catalog():
        return GROUPS

    monkeypatch.setattr(server, "_canonical_picker_catalog", _fake_catalog)
    monkeypatch.setattr(server, "_subagent_model_order", lambda: [])
    monkeypatch.setattr(server, "_subagent_model_preferences", lambda: {
        "disabled_models": ["sonnet"],
        "disabled_harnesses": ["gemini"],
        "disfavored_harnesses": ["codex"],
    })

    transport = ASGITransport(app=server.app)
    async with AsyncClient(transport=transport, base_url="http://127.0.0.1:3000") as client:
        plain = (await client.get("/api/agent-models")).json()
        assert plain["harnesses"]["claude"] == ["claude-haiku-5-5"]
        assert "gemini" not in plain["harnesses"]
        assert plain["recommended"]["claude"] == "claude-haiku-5-5"
        assert "disfavored" in plain["guidance"].lower()

        admin_view = (await client.get("/api/agent-models?include_disabled=1")).json()
        assert admin_view["harnesses"]["claude"] == ["sonnet", "claude-haiku-5-5"]
        assert admin_view["harnesses"]["gemini"] == ["gemini:gemini-3.7-flash"]
        assert admin_view["disabled_models"] == ["sonnet"]
        assert admin_view["disabled_harnesses"] == ["gemini"]
        assert admin_view["disfavored_harnesses"] == ["codex"]
