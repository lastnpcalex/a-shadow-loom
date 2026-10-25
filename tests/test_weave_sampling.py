"""Verify sampler presets on actual outbound local completion payloads."""

import json

import httpx
import pytest

from exo.providers import llama_client
from exo.core.config import Config


@pytest.mark.parametrize("think", [None, True, False])
@pytest.mark.parametrize("stream", [False, True])
async def test_local_sampling_reaches_both_transports(monkeypatch, think, stream):
    cfg = Config()
    monkeypatch.setattr(llama_client, "config", cfg)
    monkeypatch.setattr(llama_client, "_mock_mode", False)
    captured = []

    def handle(request):
        captured.append(json.loads(request.content))
        if stream:
            return httpx.Response(200, text=(
                'data: {"choices":[{"delta":{"content":"Hello."}}]}\n\n'
                'data: [DONE]\n\n'
            ), headers={"content-type": "text/event-stream"})
        return httpx.Response(200, json={
            "choices": [{"message": {"content": "Hello."}}],
        })

    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
        monkeypatch.setattr(llama_client, "_client", lambda: client)
        args = dict(model="Qwen3.8-27B.gguf", think=think)
        messages = [{"role": "user", "content": "Hi."}]
        if stream:
            output = [part async for part in llama_client.stream_chat(messages, **args)]
            assert "Hello." in output
        else:
            assert await llama_client.sync_chat(messages, **args) == "Hello."

    payload, = captured
    assert payload["temperature"] == (0.7 if think is False else 1.0)
    assert payload["top_p"] == (0.8 if think is False else 0.95)
    assert payload["presence_penalty"] == (1.5 if think is False else 0.0)
    assert payload["top_k"] == 20
    assert payload["min_p"] == 0.0
    assert payload["repeat_penalty"] == 1.0
    if think is None:
        assert "chat_template_kwargs" not in payload
    else:
        assert payload["chat_template_kwargs"]["enable_thinking"] is think


def test_sampling_overrides_and_config_roundtrip(monkeypatch):
    cfg = Config()
    monkeypatch.setattr(cfg, "save", lambda: None)
    cfg.update_from_dict({"top_k": 35, "min_p": 0.05,
                          "nonthinking_presence_penalty": 0.4})
    monkeypatch.setattr(llama_client, "config", cfg)
    options = llama_client._local_sampling_options(
        think=False, temperature=0, top_p=0.6, repeat_penalty=1.02,
    )
    assert options == {"temperature": 0, "top_p": 0.6, "top_k": 35,
                       "min_p": 0.05, "presence_penalty": 0.4,
                       "repeat_penalty": 1.02}
    saved = cfg.to_dict()
    restored = Config()
    monkeypatch.setattr(restored, "save", lambda: None)
    restored.update_from_dict(saved)
    for key in ("temperature", "top_p", "repeat_penalty", "top_k", "min_p",
                "presence_penalty", "nonthinking_temperature",
                "nonthinking_top_p", "nonthinking_presence_penalty"):
        assert restored.to_dict()[key] == saved[key]
