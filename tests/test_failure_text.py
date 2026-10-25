"""Failure-text contract: no error ever renders as a bare class name.

Covers failure_text.describe_failure / is_timeout / ProviderTransportError
and the goose_client exception-text helper (LOOM_INVARIANTS_SPEC.md Part D).
"""

import asyncio

import httpx
import pytest

from exo.runtime.failure_text import ProviderTransportError, describe_failure, is_timeout

OPERATION = "OpenRouter chat completion"


@pytest.mark.parametrize(
    "exc",
    [
        httpx.ReadTimeout(""),
        httpx.ConnectTimeout(""),
        TimeoutError(),
        asyncio.TimeoutError(),
        ValueError(""),
        RuntimeError("boom"),
    ],
)
def test_describe_failure_never_bare_class_name(exc):
    text = describe_failure(exc, OPERATION)
    assert text.strip(), "describe_failure must never return an empty string"
    assert text.strip() != type(exc).__name__
    assert OPERATION in text


@pytest.mark.parametrize(
    "exc",
    [httpx.ReadTimeout(""), httpx.ConnectTimeout(""), TimeoutError(), asyncio.TimeoutError()],
)
def test_timeouts_say_timed_out(exc):
    assert is_timeout(exc) is True
    text = describe_failure(exc, OPERATION)
    assert "timed out" in text


@pytest.mark.parametrize(
    "exc",
    [ValueError(""), RuntimeError("boom"), OSError("connection reset")],
)
def test_non_timeouts_are_not_timeouts(exc):
    assert is_timeout(exc) is False


def test_timeout_with_known_limit_names_it():
    text = describe_failure(httpx.ReadTimeout(""), "OpenRouter key check", limit_s=8.0)
    assert "timed out after 8s" in text
    assert "OpenRouter key check" in text


def test_target_from_httpx_request_is_used_when_target_empty():
    request = httpx.Request("GET", "https://openrouter.ai/api/v1/key")
    exc = httpx.ReadTimeout("", request=request)
    text = describe_failure(exc, "OpenRouter key check")
    assert "GET https://openrouter.ai/api/v1/key" in text


def test_explicit_target_wins_over_request():
    request = httpx.Request("GET", "https://example.com/other")
    exc = httpx.ReadTimeout("", request=request)
    text = describe_failure(exc, OPERATION, target="POST https://openrouter.ai/api/v1/chat/completions")
    assert "POST https://openrouter.ai/api/v1/chat/completions" in text
    assert "example.com/other" not in text


def test_launched_clauses():
    not_launched = describe_failure(httpx.ReadTimeout(""), OPERATION, launched=False)
    started = describe_failure(httpx.ReadTimeout(""), OPERATION, launched=True)
    assert "provider was not launched" in not_launched
    assert "provider had started" in started
    unmarked = describe_failure(httpx.ReadTimeout(""), OPERATION)
    assert "provider was not launched" not in unmarked
    assert "provider had started" not in unmarked


def test_non_empty_message_is_kept_with_class_name():
    text = describe_failure(RuntimeError("boom"), OPERATION)
    assert "boom" in text
    assert "(RuntimeError)" in text


def test_provider_transport_error_str_is_describe_failure():
    cause = httpx.ReadTimeout("")
    err = ProviderTransportError(
        "OpenRouter key check", target="GET https://openrouter.ai/api/v1/key", limit_s=8.0, cause=cause
    )
    text = str(err)
    assert text.strip()
    assert "timed out after 8s" in text
    assert "GET https://openrouter.ai/api/v1/key" in text
    assert "OpenRouter key check" in text
    assert err.operation == "OpenRouter key check"
    assert err.cause is cause


def test_goose_exception_text_no_bare_read_timeout():
    from exo.providers.goose_client import _exception_text

    text = _exception_text(httpx.ReadTimeout(""))
    assert text.strip()
    assert text.strip() != "ReadTimeout"
    assert "timed out" in text.lower()


def test_goose_exception_text_keeps_non_empty_messages():
    from exo.providers.goose_client import _exception_text

    assert _exception_text(RuntimeError("boom details")) == "boom details"
    timed_out = _exception_text(asyncio.TimeoutError("goose initialize timed out after 60s"))
    assert "timed out" in timed_out


@pytest.mark.parametrize("error,mock_expected", [("read_timeout", False), ("connect_error", True)])
async def test_local_sync_chat_only_mocks_an_unreachable_server(monkeypatch, error, mock_expected):
    """A timeout from a running llama-server is a named failure, never canned output."""
    from exo.providers import llama_client
    request = httpx.Request("POST", "http://127.0.0.1:8080/v1/chat/completions")
    exc = (httpx.ReadTimeout("", request=request) if error == "read_timeout"
           else httpx.ConnectError("", request=request))

    class Client:
        async def post(self, *args, **kwargs):
            raise exc

    monkeypatch.setattr(llama_client, "_client", lambda: Client())
    monkeypatch.setattr(llama_client, "_mock_mode", False)
    monkeypatch.setattr(llama_client, "_is_dream_model", lambda _m: False)
    monkeypatch.setattr(llama_client.openrouter_client, "is_openrouter_model", lambda _m: False)
    messages = [{"role": "user", "content": "hi"}]
    if mock_expected:
        assert "Summary:" in await llama_client.sync_chat(messages, model="m.gguf")
        assert llama_client._mock_mode is True
    else:
        with pytest.raises(RuntimeError, match="llama-server chat completion timed out after 300s"):
            await llama_client.sync_chat(messages, model="m.gguf")
        assert llama_client._mock_mode is False


@pytest.mark.parametrize("exc", [httpx.ReadTimeout(""), TimeoutError(), ValueError(""), RuntimeError("")])
def test_server_turn_error_text_is_never_a_bare_class_name(exc):
    import server
    text = server._turn_error_text(exc)
    assert text and text != type(exc).__name__
    assert "Agent turn" in text
