"""The subagent usage block is compact, cached and credential-free."""
from exo.runtime.subagent_usage import format_snapshot


def test_usage_reports_windows_budget_and_warnings():
    providers = {"providers": [
        {"provider": "claude", "label": "Claude Code", "status": "ok", "observed_at": 10.0,
         "windows": [
             {"label": "5-hour", "used_percent": 100, "resets_at": 20.0, "window_minutes": 300},
             {"label": "Weekly", "used_percent": 6},
         ]},
        {"provider": "codex", "label": "Codex", "status": "ok",
         "windows": [{"label": "Weekly", "used_percent": 47}]},
    ]}
    openrouter = {
        "api_key_configured": True,
        "limits": {"weekly_limit_usd": 40, "monthly_limit_usd": 40},
        "current_key": {"usage_daily": 8.1, "usage_weekly": 17.28, "usage_monthly": 22.86,
                        "limit": 50, "limit_remaining": 27.14},
    }
    result = format_snapshot(providers, openrouter, now=100.0)
    assert result["checked_at"] == 100.0
    assert result["account_wide"] is True
    assert result["providers"][0]["windows"][0]["used_percent"] == 100.0
    assert result["openrouter"]["weekly_remaining_usd"] == 22.72
    assert result["openrouter"]["monthly_remaining_usd"] == 17.14
    assert any("Claude Code 5-hour" in warning for warning in result["warnings"])
    assert "secrets" not in result
    assert "api_key" not in result


def test_openrouter_missing_is_unavailable_not_zero():
    result = format_snapshot({"providers": []}, None)
    assert result["openrouter"]["status"] == "unavailable"
    assert result["providers"] == []


def test_openrouter_near_its_limit_warns():
    openrouter = {
        "api_key_configured": True,
        "limits": {"weekly_limit_usd": 40, "monthly_limit_usd": 40},
        "current_key": {"usage_weekly": 38, "usage_monthly": 10},
    }
    result = format_snapshot({"providers": []}, openrouter)
    assert any("OpenRouter weekly" in warning for warning in result["warnings"])


def test_invalid_window_percentages_are_ignored():
    providers = {"providers": [
        {"provider": "x", "label": "X", "windows": [
            {"label": "bad", "used_percent": 101},
            {"label": "missing"},
        ]},
    ]}
    result = format_snapshot(providers, None)
    assert result["providers"][0]["windows"] == []
