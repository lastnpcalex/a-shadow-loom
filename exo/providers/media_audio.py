"""Bounded OpenRouter chat-audio SSE collection, distinct from speech synthesis.

Music semantics are allowlisted from the official Lyria model documentation
(2026-11-11); discovery must still return the exact model. These are not seeded
preferences. Arbitrary audio-output models are not labeled music generators.
"""
import base64
from decimal import Decimal
import json

from exo.core.media_contract import MediaError
from exo.providers import openrouter_client as auth
from exo.runtime.media_files import MAX_BYTES

MUSIC_MODELS = frozenset({"google/lyria-3-pro-preview", "google/lyria-3-clip-preview"})


async def generate_audio(adapter, job):
    from exo.providers.media_openrouter import error_for_status
    request = job["effective_request"]
    parameters = request["parameters"]
    output_format = parameters.get("output_format", "wav")
    audio = {"format": output_format}
    if "voice" in parameters:
        audio["voice"] = parameters["voice"]
    body = {"model": job["selection"]["model"], "messages": [{"role": "user", "content": request["prompt"]}],
            "modalities": ["text", "audio"], "audio": audio, "stream": True,
            "provider": {"allow_fallbacks": False}}
    collector = AudioCollector()
    async with adapter.client_factory() as client:
        key = adapter._key if adapter._key is not None else auth.media_api_key()
        headers = auth.request_headers(key)
        async with client.stream("POST", auth.base_url() + "/chat/completions", json=body, headers=headers) as response:
            if response.status_code >= 300:
                raise error_for_status(response.status_code, submitted=True)
            if response.headers.get("content-type", "").split(";")[0].strip() != "text/event-stream":
                raise MediaError("collection_failed", "Audio provider did not return an SSE stream", duplicate_risk=True)
            buffer, event, total = b"", [], 0
            async for chunk in response.aiter_bytes():
                total += len(chunk)
                if total > MAX_BYTES * 2:
                    raise MediaError("collection_failed", "Audio event stream exceeds size limit", duplicate_risk=True)
                buffer += chunk
                while b"\n" in buffer:
                    line, buffer = buffer.split(b"\n", 1)
                    line = line.rstrip(b"\r")
                    if line.startswith(b"data:"):
                        event.append(line[5:].lstrip(b" "))
                    elif not line and event:
                        collector.observe(b"\n".join(event))
                        event = []
                if collector.done:
                    break
            if not collector.done and (buffer or event):
                raise MediaError("collection_failed", "Audio stream ended before its final event", duplicate_risk=True)
    raw, cost = collector.finish()
    return raw, ".wav" if output_format == "wav" else ".mp3", cost


class AudioCollector:
    def __init__(self):
        self.fragments = []
        self.encoded_bytes = 0
        self.events = 0
        self.done = False
        self.finish_reason = None
        self.audio_id = None
        self.cost = None

    def observe(self, raw):
        from exo.providers.media_openrouter import actual_cost
        if self.done:
            raise MediaError("collection_failed", "Unexpected audio data after stream completion", duplicate_risk=True)
        self.events += 1
        if self.events > 50000:
            raise MediaError("collection_failed", "Audio stream event limit exceeded", duplicate_risk=True)
        if raw == b"[DONE]":
            self.done = True
            return
        try:
            data = json.loads(raw, parse_float=Decimal)
            if not isinstance(data, dict) or data.get("error"):
                raise ValueError()
            cost = actual_cost(data)
            if cost is not None:
                self.cost = cost
            choices = data.get("choices", [])
            if not isinstance(choices, list) or len(choices) > 1:
                raise ValueError()
            for choice in choices:
                if choice.get("index", 0) != 0:
                    raise ValueError()
                if choice.get("finish_reason") is not None:
                    self.finish_reason = choice["finish_reason"]
                audio = (choice.get("delta") or {}).get("audio") or {}
                identifier = audio.get("id")
                if identifier:
                    if self.audio_id is not None and self.audio_id != identifier:
                        raise ValueError()
                    self.audio_id = identifier
                fragment = audio.get("data")
                if fragment is not None:
                    if not isinstance(fragment, str):
                        raise ValueError()
                    self.encoded_bytes += len(fragment)
                    if self.encoded_bytes > MAX_BYTES * 4 // 3 + 4:
                        raise ValueError()
                    self.fragments.append(fragment)
        except (ValueError, TypeError, AttributeError, UnicodeError) as exc:
            raise MediaError("collection_failed", "Invalid, mixed or oversized audio event stream", duplicate_risk=True) from exc

    def finish(self):
        if not self.done or self.finish_reason != "stop" or not self.fragments:
            raise MediaError("collection_failed", "Audio result is incomplete or text-only", duplicate_risk=True)
        try:
            # Fragments may split the same base64 unit. Decode ONCE after ordered
            # concatenation; independently decoding chunks corrupts audio.
            raw = base64.b64decode("".join(self.fragments), validate=True)
        except ValueError as exc:
            raise MediaError("collection_failed", "Invalid audio encoding", duplicate_risk=True) from exc
        if not 0 < len(raw) <= MAX_BYTES:
            raise MediaError("collection_failed", "Audio output exceeds size limit", duplicate_risk=True)
        return raw, self.cost
