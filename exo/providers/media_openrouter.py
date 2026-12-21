"""OpenRouter media endpoint contracts, with no automatic submission retries.

Official contracts: /images, /audio/speech and /videos (2026-11-11).
Discovery is endpoint-specific; arbitrary provider URLs/options are not inputs.
"""
from __future__ import annotations

import base64
from decimal import Decimal
import json
import re
import time
from urllib.parse import quote

import httpx

from exo.core.media_contract import MediaError, validate_media_parameters, MEDIA_PARAMETER_CONSTRAINTS
from exo.providers import openrouter_client as auth
from exo.runtime import media_files

CATALOG_LIMIT = 8 * 1024 * 1024
MAX_IMAGE_INPUTS = 16
VIDEO_FRAME_ROLES = ("first_frame", "last_frame")
_PREFERRED_IMAGE_PROVIDERS = ("google-ai-studio",)
IMAGE_FIELDS = {"resolution": "string", "aspect_ratio": "string", "size": "string", "quality": "string",
                "output_format": "string", "background": "string", "seed": "integer",
                "output_compression": "integer"}


def _image_endpoint_priority(specific: dict) -> int:
    """Prefer Google AI Studio endpoints over Vertex when both satisfy a request."""
    tag = str(specific.get("provider_tag") or "").lower()
    base = tag.split("/", 1)[0]
    try:
        return _PREFERRED_IMAGE_PROVIDERS.index(base)
    except ValueError:
        return len(_PREFERRED_IMAGE_PROVIDERS)


def _parse_input_references(descriptor):
    if descriptor is True:
        return 0, 1
    if not isinstance(descriptor, dict):
        return 0, 0
    kind = descriptor.get("type")
    if kind == "boolean":
        return 0, 1
    if kind == "range":
        low = descriptor.get("min", 0)
        high = descriptor.get("max")
        if type(low) is not int or type(high) is not int or low < 0 or low > high or high < 1:
            return 0, 0
        clamped_high = min(high, MAX_IMAGE_INPUTS)
        if low > clamped_high:
            return 0, 0
        return low, clamped_high
    return 0, 0


def _parse_video_frame_roles(row, supported):
    advertised = row.get("supported_frame_images")
    if isinstance(advertised, list):
        roles = [r for r in VIDEO_FRAME_ROLES if r in advertised]
        return roles if "first_frame" in roles else []
    frame_desc = supported.get("frame_images")
    if isinstance(frame_desc, dict) and frame_desc.get("type") == "enum" and isinstance(frame_desc.get("values"), list):
        roles = [r for r in VIDEO_FRAME_ROLES if r in frame_desc["values"]]
        return roles if "first_frame" in roles else []
    if row.get("supports_image_to_video") is True or bool(frame_desc):
        return ["first_frame"]
    return []


CONFIRMED_REJECTION_STATUSES = frozenset({400, 401, 402, 403, 404, 413, 415, 422, 429})


def _status_category(status):
    return {401: "authentication", 403: "permission_denied", 402: "budget_exceeded",
            429: "rate_limited"}.get(status, "provider_rejected")


class OpenRouterSubmissionRejected(MediaError):
    """The submission POST received a definitive non-execution HTTP rejection."""

    def __init__(self, http_status=400):
        self.http_status = http_status
        # These redacted payloads also match durable evidence saved by earlier releases.
        super().__init__(
            _status_category(http_status),
            f"OpenRouter returned HTTP {http_status}; provider payload withheld",
            status=502,
            retryable=http_status == 429,
            duplicate_risk=False,
        )


def confirmed_rejection_evidences():
    """Return {http_status: public_error} for confirmed non-submission HTTP codes."""
    return {status: OpenRouterSubmissionRejected(status).public for status in sorted(CONFIRMED_REJECTION_STATUSES)}


def error_for_status(status, *, submitted=False):
    if submitted and status in CONFIRMED_REJECTION_STATUSES:
        return OpenRouterSubmissionRejected(status)
    return MediaError(
        _status_category(status),
        f"OpenRouter returned HTTP {status}; provider payload withheld",
        status=502,
        retryable=status == 429,
        duplicate_risk=submitted and (status >= 500 or status in {408, 499} or status < 400),
    )


class OpenRouterMedia:
    def __init__(self, client_factory=None, key=None):
        self.client_factory = client_factory or (lambda: httpx.AsyncClient(
            timeout=httpx.Timeout(600, connect=10), follow_redirects=False))
        self._key = key

    def for_key(self, key):
        return OpenRouterMedia(self.client_factory, key)

    async def read(self, method, path, *, payload=None, limit=CATALOG_LIMIT, json_body=True):
        if not path.startswith("/") or path.startswith("//"):
            raise MediaError("invalid_request", "Invalid provider endpoint")
        # Base URL and generation key are resolved only in this trusted adapter.
        async with self.client_factory() as client:
            key = self._key if self._key is not None else auth.media_api_key()
            headers = auth.request_headers(key)
            async with client.stream(method, auth.base_url() + path, headers=headers, json=payload) as response:
                if response.status_code >= 300:
                    raise error_for_status(response.status_code, submitted=method == "POST")
                chunks, size = [], 0
                async for chunk in response.aiter_bytes():
                    size += len(chunk)
                    if size > limit:
                        raise MediaError("collection_failed", "Provider response exceeds media size limit",
                                         duplicate_risk=method == "POST")
                    chunks.append(chunk)
                raw = b"".join(chunks)
                if not json_body:
                    return raw, response.headers.get("content-type", "")
                try:
                    value = json.loads(raw, parse_float=Decimal)
                    if not isinstance(value, dict):
                        raise ValueError()
                    return value
                except (ValueError, UnicodeError) as exc:
                    raise MediaError("submission_unknown" if method == "POST" else "collection_failed",
                                     "Provider returned an invalid response", duplicate_risk=method == "POST") from exc

    async def discover(self):
        documents, failures = [], []
        for family, path in (("image", "/images/models"), ("video", "/videos/models"),
                             ("speech", "/models?output_modalities=speech"),
                             ("audio", "/models?output_modalities=audio")):
            try:
                result = await self.read("GET", path)
                rows = result.get("data")
                if not isinstance(rows, list) or len(rows) > 2000:
                    raise MediaError("backend_unavailable", "Invalid media catalog")
                for row in rows:
                    if isinstance(row, dict) and isinstance(row.get("id"), str):
                        if family == "audio":
                            from exo.providers.media_audio import MUSIC_MODELS
                            if "audio" not in (row.get("architecture") or {}).get("output_modalities", []):
                                continue
                            if any(d["model"] == row["id"] for d in documents):
                                continue  # retain a dedicated endpoint's stronger contract
                            if row["id"] not in MUSIC_MODELS and "/api/v1/chat/completions" not in row.get("endpoints", []):
                                continue
                        documents.append(capability(row, family, path))
            except (MediaError, httpx.HTTPError, ValueError, TypeError):
                failures.append(family)
        return documents, failures

    async def details(self, document, parameters=None, operation=None, *, input_count=0):
        if document["family"] != "image":
            return document
        model = document["model"]
        if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.:-]+", model):
            return document
        path = "/images/models/" + quote(model, safe="/") + "/endpoints"
        data = await self.read("GET", path)
        endpoints = data.get("endpoints")
        if not isinstance(endpoints, list) or len(endpoints) > 100:
            raise MediaError("backend_unavailable", "Invalid image endpoint metadata")
        lines, providers = [], []
        for endpoint in endpoints:
            if isinstance(endpoint, dict):
                prices = normalize_prices(endpoint, path)
                for line in prices:
                    line["conditions"]["provider"] = endpoint.get("provider_tag")
                    lines.append(line)
                tag = endpoint.get("provider_tag")
                if isinstance(tag, str) and re.fullmatch(r"[A-Za-z0-9_.:/-]{1,120}", tag):
                    specific = capability({"id": model, "supported_parameters": endpoint.get("supported_parameters", {})}, "image", path)
                    providers.append({**specific, "provider_tag": tag, "price_lines": prices})
        providers.sort(key=_image_endpoint_priority)
        if parameters is not None:
            for specific in providers:
                if operation not in specific["operations"]:
                    continue
                if input_count is not None:
                    if input_count > specific["max_inputs"]:
                        continue
                    if operation == "image_edit" and input_count > 0 and input_count < specific.get("min_inputs", 0):
                        continue
                try:
                    validate_media_parameters(parameters, specific["parameter_schema"])
                except MediaError:
                    continue
                return {**specific, "pricing_stale": False, "price_source": auth.base_url() + path}
            raise MediaError("unsupported_operation", "No routable image endpoint advertises all requested parameters, roles, and input count")
        if providers:
            max_inputs = max(p["max_inputs"] for p in providers)
            edit_mins = [p.get("min_inputs", 0) for p in providers if "image_edit" in p["operations"]]
            min_inputs = min(edit_mins) if edit_mins else 0
            supports_edit = any("image_edit" in p["operations"] for p in providers)
            operations = list(dict.fromkeys([*document["operations"], "image_edit"])) if supports_edit else [
                op for op in document["operations"] if op != "image_edit"]
            roles = ["source"] if supports_edit else []
            return {**document, "operations": operations, "reference_roles": roles,
                    "min_inputs": min_inputs, "max_inputs": max_inputs,
                    "input_types": ["image/png", "image/jpeg", "image/webp"] if roles else [],
                    "price_lines": lines, "provider_endpoints": providers,
                    "pricing_stale": False, "price_source": auth.base_url() + path}
        return {**document, "price_lines": lines, "provider_endpoints": providers,
                "pricing_stale": False, "price_source": auth.base_url() + path}

    async def image(self, job, assets):
        request = job["effective_request"]
        body = {"model": job["selection"]["model"], "prompt": request["prompt"],
                **request["parameters"], "n": 1, "stream": False,
                "provider": {"allow_fallbacks": False}}
        if job.get("capability", {}).get("provider_tag"):
            body["provider"]["only"] = [job["capability"]["provider_tag"]]
        if assets:
            body["input_references"] = [image_reference(raw, asset["mime"]) for asset, raw in assets]
        data = await self.read("POST", "/images", payload=body, limit=media_files.MAX_BYTES * 2)
        images = data.get("data")
        if not isinstance(images, list) or len(images) != 1 or not isinstance(images[0], dict):
            raise MediaError("collection_failed", "Image provider did not return exactly one output", duplicate_risk=True)
        item = images[0]
        encoded = item.get("b64_json")
        if not isinstance(encoded, str) or len(encoded) > media_files.MAX_BYTES * 4 // 3 + 4:
            raise MediaError("collection_failed", "Image response is missing bounded inline bytes", duplicate_risk=True)
        try:
            raw = base64.b64decode(encoded, validate=True)
        except ValueError as exc:
            raise MediaError("collection_failed", "Invalid inline image encoding", duplicate_risk=True) from exc
        return raw, image_suffix(raw), actual_cost(data)

    async def speech(self, job):
        request = job["effective_request"]
        raw, mime = await self.read("POST", "/audio/speech", payload={
            "model": job["selection"]["model"], "input": request["prompt"],
            **request["parameters"], "response_format": "mp3"}, limit=media_files.MAX_BYTES, json_body=False)
        if mime.split(";")[0].strip() not in {"audio/mpeg", "audio/mp3", "application/octet-stream"}:
            raise MediaError("collection_failed", "Speech provider returned an unexpected encoding", duplicate_risk=True)
        return raw, ".mp3", None

    async def audio(self, job):
        from exo.providers.media_audio import generate_audio
        return await generate_audio(self, job)

    async def submit_video(self, job, assets):
        request = job["effective_request"]
        parameters = dict(request["parameters"])
        if "duration_seconds" in parameters:
            parameters["duration"] = parameters.pop("duration_seconds")
        body = {"model": job["selection"]["model"], "prompt": request["prompt"], **parameters}
        if assets:
            body["frame_images"] = [{**image_reference(raw, asset["mime"]), "frame_type": item["role"]}
                                    for item, (asset, raw) in zip(request["inputs"], assets)]
        result = await self.read("POST", "/videos", payload=body)
        provider_id = result.get("id")
        if not isinstance(provider_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,200}", provider_id):
            raise MediaError("submission_unknown", "Video response has no valid durable ID", duplicate_risk=True)
        # Ignore provider-returned polling URLs. Construct the trusted endpoint.
        return provider_id

    async def poll_video(self, provider_id):
        return await self.read("GET", "/videos/" + quote(provider_id, safe=""))

    async def video_content(self, provider_id):
        # Refuse redirects rather than forwarding Authorization to an output CDN.
        return (await self.read("GET", "/videos/" + quote(provider_id, safe="") + "/content?index=0",
                                limit=media_files.MAX_BYTES, json_body=False))[0]


def image_reference(raw, mime):
    return {"type": "image_url", "image_url": {"url": "data:" + mime + ";base64," + base64.b64encode(raw).decode("ascii")}}


def image_suffix(raw):
    if raw.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if raw.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
        return ".webp"
    raise MediaError("collection_failed", "Image result is not a supported raster encoding", duplicate_risk=True)


def actual_cost(payload):
    from decimal import Decimal, InvalidOperation
    from exo.core.media_contract import money
    value = (payload.get("usage") or {}).get("cost")
    if value is None or isinstance(value, bool):
        return None
    try:
        amount = Decimal(str(value))
        if not amount.is_finite() or amount < 0 or amount and not -12 <= amount.adjusted() <= 12:
            return None
        return str(money(format(amount, "f"), "actual_cost_usd"))
    except (InvalidOperation, MediaError):
        return None


def capability(row, family, endpoint):
    now = time.time()
    properties = {}
    supported = row.get("supported_parameters") or {}
    if not isinstance(supported, dict):
        supported = {}
    operations, roles, min_inputs, max_inputs = [], [], 0, 0
    if family == "image":
        operations = ["text_to_image"]
        for key, kind in IMAGE_FIELDS.items():
            descriptor = supported.get(key)
            if not isinstance(descriptor, dict):
                continue
            schema = {"type": kind}
            if descriptor.get("type") == "enum" and isinstance(descriptor.get("values"), list):
                values = descriptor["values"]
                if key == "output_format":
                    values = [v for v in values if v in {"png", "jpeg", "webp"}]
                if not values:
                    continue
                schema["enum"] = values
            elif descriptor.get("type") == "range" and kind == "integer":
                low, high = descriptor.get("min", 0), descriptor.get("max", 2**31 - 1)
                if type(low) is not int or type(high) is not int or low > high:
                    continue
                schema.update(minimum=low, maximum=high)
            elif descriptor.get("type") != "boolean" or kind != "integer":
                continue
            properties[key] = schema
        min_inputs, max_inputs = _parse_input_references(supported.get("input_references"))
        if max_inputs >= 1:
            operations.append("image_edit")
            roles = ["source"]
    elif family == "video":
        operations = ["text_to_video"]
        for field, source, kind in (("duration_seconds", "supported_durations", "integer"),
                                    ("resolution", "supported_resolutions", "string"),
                                    ("aspect_ratio", "supported_aspect_ratios", "string")):
            if isinstance(row.get(source), list) and row[source]:
                properties[field] = {"type": kind, "enum": row[source]}
        roles = _parse_video_frame_roles(row, supported)
        if roles:
            operations.append("image_to_video")
            min_inputs, max_inputs = 1, len(roles)
        if row.get("supports_audio") is True or supported.get("generate_audio"):
            properties["generate_audio"] = {"type": "boolean"}
    elif family == "speech":
        operations = ["speech_synthesis"]
        properties = {"voice": {"type": "string", "minLength": 1, "maxLength": 100}}
    else:
        from exo.providers.media_audio import MUSIC_MODELS
        music = row["id"] in MUSIC_MODELS
        operations = ["music_generation"] if music else ["audio_response"]
        properties = {"output_format": {"type": "string", "enum": ["wav"] if music else ["wav", "mp3"], "default": "wav"}}
        if not music:
            properties["voice"] = {"type": "string", "minLength": 1, "maxLength": 100}
    return {"schema_version": 1, "backend": "openrouter", "model": row["id"],
            "canonical_version": row.get("canonical_slug"), "endpoint": endpoint, "family": family,
            "operations": operations, "reference_roles": roles, "min_inputs": min_inputs, "max_inputs": max_inputs,
            "input_types": ["image/png", "image/jpeg", "image/webp"] if roles else [],
            "max_input_bytes": media_files.MAX_BYTES, "max_input_pixels": 40_000_000,
            "parameter_schema": {"type": "object", "properties": properties, "additionalProperties": False,
                                 "allOf": MEDIA_PARAMETER_CONSTRAINTS,
                                 "required": ["voice"] if family == "speech" or family == "audio" and "voice" in properties else []},
            "output_types": ["image/png", "image/jpeg", "image/webp"] if family == "image" else ["audio/mpeg"] if family == "speech" else ["audio/wav" if f == "wav" else "audio/mpeg" for f in properties["output_format"]["enum"]] if family == "audio" else ["video/mp4"],
            "max_output_bytes": media_files.MAX_BYTES,
            "output_count": 1, "streaming": False, "submission": True,
            "provider_streaming": family == "audio",
            "polling": family == "video", "cancellation": "unsupported_after_submission",
            "recovery": "poll_and_collect" if family == "video" else "no_submission_replay",
            "price_lines": normalize_prices(row, endpoint),
            "price_uncertainty": "estimate_only; no provider-enforced per-request ceiling",
            "currency": "USD", "price_source": auth.base_url() + endpoint,
            "fetched_at": now, "expires_at": now + 3600, "stale": False,
            "availability": "unknown", "availability_reason": "Catalog presence does not establish account access",
            "quota": {"state": "unknown", "source": "catalog", "observed_at": now}}


def normalize_prices(row, endpoint):
    from decimal import Decimal, InvalidOperation
    now, output = time.time(), []
    prices = row.get("pricing")
    if not isinstance(prices, list):
        prices = []
    skus = row.get("pricing_skus") or {}
    if not isinstance(skus, dict):
        skus = {}
    for sku, value in skus.items():
        if isinstance(sku, str) and sku.startswith("per-video-second"):
            prices = [*prices, {"billable": "video", "unit": "second", "cost_usd": value, "variant": sku}]
    for line in prices[:100]:
        if not isinstance(line, dict) or isinstance(line.get("cost_usd"), bool):
            continue
        try:
            amount = Decimal(str(line.get("cost_usd")))
            if not amount.is_finite() or amount < 0 or amount and not -12 <= amount.adjusted() <= 12:
                continue
        except InvalidOperation:
            continue
        output.append({"billable": line.get("billable"), "unit": line.get("unit"), "amount": format(amount, "f"),
                       "currency": "USD", "conditions": {"variant": line.get("variant")},
                       "source": auth.base_url() + endpoint, "fetched_at": now, "expires_at": now + 3600,
                       "uncertainty": "conditional provider price; not a hard cap"})
    return output
