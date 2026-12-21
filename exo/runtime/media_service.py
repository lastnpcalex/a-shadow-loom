"""Provider-neutral media service shared by HTTP and MCP.

Runs are admitted by a live authenticated capability. Accepted work is owned
by the application and uses immutable authorization/selection snapshots.
The existing child supervisor calls tick; there is no detached scheduler.
"""
from __future__ import annotations

import asyncio
from decimal import Decimal, InvalidOperation, ROUND_FLOOR
import hashlib
from pathlib import Path
import shutil
import sqlite3
import time
from urllib.parse import quote
import uuid

import httpx

from exo.core.media_budget import MediaBudget
from exo.core.media_contract import (MediaContext, MediaError, money, normalize_pin_name,
                                     relative_path, request_digest, resolve_selection, validate_media_parameters)
from exo.core.media_store import MediaStore
from exo.providers.media_openrouter import (OpenRouterMedia, OpenRouterSubmissionRejected,
                                          actual_cost, confirmed_rejection_evidences)
from exo.providers import openrouter_client
from exo.runtime import agent_access, image_generation, media_files
from exo.runtime.media_state import TERMINAL


def native_capabilities():
    from exo.providers import gemini_client
    agy = gemini_client._find_agy_exe()
    installed = Path(agy).is_file() or shutil.which(agy) is not None
    now = time.time()
    base = {"schema_version": 1, "model": "native-image", "canonical_version": None,
            "alias_status": "harness_selected_image_model; not an API model ID",
            "min_inputs": 0, "max_inputs": 4, "input_types": ["image/png", "image/jpeg", "image/webp"],
            "max_input_bytes": media_files.MAX_BYTES, "max_input_pixels": 40_000_000,
            "parameter_schema": {"type": "object", "properties": {}, "additionalProperties": False},
            "output_types": ["image/png"], "output_count": 1, "streaming": False,
            "price_lines": [], "currency": None, "price_uncertainty": "native quota; no dollar charge substituted",
            "fetched_at": now, "expires_at": now + 3600, "stale": False,
            "quota": {"state": "unknown", "source": "native harness", "observed_at": now},
            "polling": True, "cancellation": "owned_child_only; remote cancellation unconfirmed",
            "recovery": "existing_child_only; never resubmit generation"}
    return [
        {**base, "backend": "antigravity", "endpoint": "agy native image-generator / generate_image", "family": "native",
         "operations": ["text_to_image", "image_edit"] if installed else [],
         "reference_roles": ["source", "subject", "style"], "submission": installed,
         "availability": "unknown" if installed else "unavailable",
         "availability_reason": "Installed harness; job requires native execution evidence" if installed else "Antigravity executable missing"},
        {**base, "backend": "codex", "endpoint": "Codex app-server native tool", "family": "native",
         "operations": [], "reference_roles": [], "max_inputs": 0, "submission": False, "availability": "unavailable",
         "availability_reason": "Installed Loom Codex child adapter has no verified native image tool/file transfer contract; no paid fallback"},
    ]


def reservation_suggestion(room):
    """Largest cent-rounded ceiling that is strictly below the available room."""
    if room <= 0:
        return None
    suggested = room.quantize(Decimal("0.01"), rounding=ROUND_FLOOR)
    if suggested >= room:
        suggested -= Decimal("0.01")
    return suggested if suggested >= 0 else None


class MediaService:
    def __init__(self, database, *, adapter=None, budget=None, supervisor=None, authorize=None, notify=None, admit=None):
        self.db = database
        self.store = MediaStore(database)
        self.adapter = adapter or OpenRouterMedia()
        self.budget = budget or MediaBudget()
        self.supervisor = supervisor or (lambda: None)
        self.authorize = authorize
        self.notify = notify
        self.admit = admit
        self._workers = {}
        self._refresh_lock = asyncio.Lock()

    def _openrouter_adapter(self, key=None):
        """Return an OpenRouterMedia adapter bound to the dedicated media key."""
        adapter = self.adapter
        if isinstance(adapter, OpenRouterMedia):
            if key is not None:
                return adapter.for_key(key)
            if adapter._key is None:
                return adapter.for_key(openrouter_client.media_api_key())
        return adapter

    async def models(self, refresh=False):
        if refresh:
            async with self._refresh_lock:
                documents, failures = await self._openrouter_adapter().discover()
                found = {(d["backend"], d["model"]) for d in documents}
                previous = await self.store.capabilities()
                previous_index = {(d["backend"], d["model"]): d for d in previous}
                for old in previous:
                    if (old["backend"], old["model"]) not in found:
                        old.update(stale=True, availability="unknown" if old.get("family") in failures else "unavailable",
                                   availability_reason="Catalog refresh failed; prior evidence retained" if old.get("family") in failures else "Model missing from refreshed catalog")
                        await self.store.save_capability(old)
                for document in documents:
                    old = previous_index.get((document["backend"], document["model"]))
                    if old and not document["price_lines"] and old.get("price_lines"):
                        document = {**document, "price_lines": old["price_lines"], "pricing_stale": True}
                    await self.store.save_capability(document)
        return [*native_capabilities(), *[{**d, "stale": d.get("stale", False) or time.time() >= d["expires_at"]}
                                         for d in await self.store.capabilities()]]

    async def model(self, backend, model, *, refresh=False):
        for document in await self.models(refresh):
            if (document["backend"], document["model"]) == (backend, model):
                if refresh and backend == "openrouter":
                    try:
                        document = await self._openrouter_adapter().details(document)
                        await self.store.save_capability(document)
                    except (MediaError, httpx.HTTPError, TypeError, ValueError):
                        document = {**document, "pricing_stale": True}
                return document
        raise MediaError("backend_unavailable", "Model is not in the cached media catalog; refresh discovery", status=404)

    async def pin_list(self, ctx, include_shadowed=False):
        rows = await self.store.pins(ctx.workspace_key)
        workspace = {p["name"]: p for p in rows if p["scope"] == "workspace"}
        result = []
        for pin in rows:
            shadowed = pin["scope"] == "global" and pin["name"] in workspace
            if include_shadowed or not shadowed:
                result.append({**pin, "shadowed": shadowed})
        return sorted(result, key=lambda p: (p["name"], p["scope"]))

    async def pin_get(self, ctx, name, scope="effective"):
        name = normalize_pin_name(name)
        if scope not in {"global", "workspace", "effective"}:
            raise MediaError("invalid_request", "scope must be global, workspace or effective")
        for pin in await self.pin_list(ctx, include_shadowed=scope != "effective"):
            if pin["name"] == name and (scope == "effective" or pin["scope"] == scope):
                return pin
        raise MediaError("invalid_request", "Pin unavailable", status=404)

    async def pin_save(self, ctx, body, *, update=False):
        if ctx.child:
            raise MediaError("permission_denied", "Pin administration requires a top-level Loom run", status=403)
        name = normalize_pin_name(body.get("name"))
        scope = body.get("scope", "workspace")
        if scope not in {"global", "workspace"}:
            raise MediaError("invalid_request", "scope must be global or workspace")
        fields = {"backend", "model", "comment", "operations", "defaults", "max_cost_usd"}
        if update:
            patch = body.get("patch")
            if not isinstance(patch, dict) or set(patch) - fields:
                raise MediaError("invalid_request", "patch contains unsupported pin fields")
            revision = body.get("expected_revision")
            if type(revision) is not int or revision < 1:
                raise MediaError("invalid_request", "expected_revision must be a positive integer")
            previous = await self.pin_get(ctx, name, scope)
            record = {k: previous[k] for k in fields if k in previous}
            record.update(patch)  # explicit null is validated, never confused with unset
        else:
            revision = 0
            record = {k: body[k] for k in fields if k in body}
        selection = resolve_selection(record, {}, {})
        document = await self.model(selection["backend"], selection["model"])
        defaults = record.get("defaults", {})
        # Pin defaults may omit required job parameters (e.g. voice), but cannot
        # contain fields or values the selected adapter does not support.
        schema = {**document["parameter_schema"], "required": []}
        validate_media_parameters(defaults, schema, "defaults")
        operations = record.get("operations", document["operations"])
        if not isinstance(operations, list) or not operations or any(op not in document["operations"] for op in operations):
            raise MediaError("unsupported_operation", "Pin operations must be supported by the selected adapter")
        if (isinstance(self.adapter, OpenRouterMedia) and document.get("family") == "image"
                and (not update or set(patch) & {"backend", "model", "defaults", "operations"})):
            last_error = None
            for op in sorted(set(operations)):
                try:
                    await self._openrouter_adapter().details(document, defaults, op, input_count=None)
                    last_error = None
                    break
                except MediaError as exc:
                    last_error = exc
            if last_error is not None:
                raise last_error
        comment = record.get("comment", "")
        if not isinstance(comment, str) or len(comment) > 2000:
            raise MediaError("invalid_request", "comment must contain at most 2000 characters")
        ceiling = record.get("max_cost_usd")
        if ceiling is not None:
            ceiling = str(money(ceiling))
        normalized = {"backend": selection["backend"], "model": selection["model"], "comment": comment,
                      "defaults": defaults, "operations": sorted(set(operations)), "max_cost_usd": ceiling,
                      "creator": (previous if update else {}).get("creator", ctx.requester)}
        return await self.store.save_pin("global" if scope == "global" else ctx.workspace_key, name, normalized, revision)

    def check_path(self, ctx, value, *, write=False, directory=False):
        target = relative_path(ctx.workspace, value, directory=directory)
        if ctx.child:
            scopes = agent_access.scopes(ctx.child)[1 if write else 0]
            if not any(agent_access.contains(p, str(target)) for p in scopes):
                raise MediaError("permission_denied", "Media path is outside the current child grants", status=403)
        return target

    async def register_asset(self, ctx, path):
        target = self.check_path(ctx, path)
        metadata = await asyncio.to_thread(media_files.inspect, target)
        asset = {**metadata, "asset_id": "media_asset_" + uuid.uuid4().hex,
                 "path": target.relative_to(Path(ctx.workspace).resolve()).as_posix(),
                 "requester": ctx.requester, "created_at": time.time()}
        return await self.store.save_asset(ctx, asset)

    async def prepare(self, ctx, body):
        allowed = {"schema_version", "pin", "backend", "model", "operation", "prompt", "inputs", "parameters",
                   "output_directory", "idempotency_key", "max_cost_usd"}
        if not isinstance(body, dict) or set(body) - allowed or type(body.get("schema_version", 1)) is not int or body.get("schema_version", 1) != 1:
            raise MediaError("invalid_request", "Unsupported request fields or schema version")
        prompt = body.get("prompt")
        if not isinstance(prompt, str) or not 1 <= len(prompt.strip()) <= 12000:
            raise MediaError("invalid_request", "prompt must contain 1-12000 characters")
        pins = await self.store.pins(ctx.workspace_key)
        selection = resolve_selection(body, {p["name"]: p for p in pins if p["scope"] == "workspace"},
                                       {p["name"]: p for p in pins if p["scope"] == "global"})
        pin = next((p for p in pins if p["name"] == selection.get("pin") and p["scope"] == selection.get("pin_scope")), None)
        document = await self.model(selection["backend"], selection["model"])
        operation = body.get("operation")
        if operation not in document["operations"] or (pin and operation not in pin["operations"]):
            raise MediaError("unsupported_operation", document.get("availability_reason") or "Operation unsupported by this model")
        if document["stale"] or document["availability"] == "unavailable":
            raise MediaError("backend_unavailable", "Selected capability is stale or unavailable; refresh it", status=409)
        parameters = body.get("parameters", {})
        if not isinstance(parameters, dict):
            raise MediaError("invalid_request", "parameters must be an object")
        parameters = {**selection.get("defaults", {}), **parameters}
        if document["family"] == "audio":
            parameters = {"output_format": "wav", **parameters}
        inputs = body.get("inputs", [])
        if not isinstance(inputs, list):
            raise MediaError("invalid_request", "inputs must be a list")
        if operation in {"text_to_image", "text_to_video", "speech_synthesis"} and inputs:
            raise MediaError("invalid_request", "This operation does not accept references")
        if operation in {"image_edit", "image_to_video"} and not inputs:
            raise MediaError("invalid_request", "This operation requires a reference")
        for item in inputs:
            if not isinstance(item, dict) or set(item) != {"asset_id", "role"}:
                raise MediaError("invalid_request", "Each input needs an asset_id and a supported reference role")
        if operation == "image_to_video":
            if inputs[0]["role"] != "first_frame":
                raise MediaError("invalid_request", "image_to_video requires a first_frame reference")
            if len({item["role"] for item in inputs}) != len(inputs):
                raise MediaError("invalid_request", "image_to_video cannot repeat frame roles")
        if isinstance(self.adapter, OpenRouterMedia) and document.get("family") == "image":
            document = await self._openrouter_adapter().details(document, parameters, operation, input_count=len(inputs))
            selection["provider_endpoint"] = document["provider_tag"]
        validate_media_parameters(parameters, document["parameter_schema"])
        if len(inputs) > document["max_inputs"]:
            raise MediaError("invalid_request", "Input count exceeds selected capability")
        if operation == "image_edit" and len(inputs) < document.get("min_inputs", 0):
            raise MediaError("invalid_request", "Input count is below the selected capability minimum")
        assets, total_input_bytes = [], 0
        for item in inputs:
            if item["role"] not in document["reference_roles"]:
                raise MediaError("invalid_request", "Each input needs an asset_id and a supported reference role")
            asset = await self.store.asset(item["asset_id"], ctx)
            if not asset or (ctx.child and asset["requester"] != ctx.requester):
                raise MediaError("permission_denied", "Asset is unavailable in this run's scope", status=403)
            self.check_path(ctx, asset["path"])
            if asset["mime"] not in document["input_types"]:
                raise MediaError("invalid_request", "Asset encoding is unsupported for this operation")
            raw = await asyncio.to_thread(media_files.read_asset, ctx.workspace, asset)
            total_input_bytes += len(raw)
            if total_input_bytes > media_files.MAX_BYTES:
                raise MediaError("invalid_request", "Combined reference inputs exceed 32 MiB limit")
            assets.append(asset)
        output = body.get("output_directory", "media")
        self.check_path(ctx, output, write=True, directory=True)
        if document["family"] in {"speech", "video", "audio"} and not shutil.which("ffprobe"):
            raise MediaError("backend_unavailable", "ffprobe is required before audio/video admission", status=503)
        ceilings = [money(v) for v in (body.get("max_cost_usd"), (pin or {}).get("max_cost_usd")) if v is not None]
        ceiling = str(min(ceilings)) if ceilings else None
        if selection["backend"] == "openrouter":
            estimated = estimate_price(document, parameters, len(inputs))
            if ceiling is not None and estimated is not None and Decimal(estimated) > Decimal(ceiling):
                raise MediaError("budget_exceeded", "Conditional media estimate exceeds the effective per-job ceiling")
            estimate = {"currency": "USD", "amount": estimated, "certainty": "conditional" if estimated is not None else "unknown", "reservation_ceiling": ceiling,
                        "hard_cap_guaranteed": False,
                        "warning": "Provider pricing is conditional; max_cost_usd reserves Loom budget and is not a remote hard cap. Existing permission policy must authorize this uncertainty."}
        else:
            estimate = {"currency": None, "amount": None, "certainty": "native_quota", "quota_remaining": None,
                        "warning": "Native quota is unknown; no paid fallback"}
        effective = {"schema_version": 1, "operation": operation, "prompt": prompt.strip(), "parameters": parameters,
                     "inputs": inputs, "output_directory": output, "max_cost_usd": ceiling}
        return {"selection": selection, "pin_snapshot": pin, "capability": document,
                "effective_request": effective, "assets": assets, "estimate": estimate}

    async def submit(self, ctx, body):
        if ctx.child and ctx.child.get("image_request") is not None:
            raise MediaError("permission_denied", "Native image workers cannot recursively submit media jobs", status=403)
        key = body.get("idempotency_key") if isinstance(body, dict) else None
        if not isinstance(key, str) or not 1 <= len(key) <= 200:
            raise MediaError("invalid_request", "idempotency_key must contain 1-200 characters")
        digest = request_digest(body)
        existing = await self.store.duplicate(ctx, key)
        if existing:
            await self.require_job(ctx, existing)
            if existing["_input_digest"] != digest:
                raise MediaError("invalid_request", "Idempotency key was used for a different request", status=409)
            return await self.public(existing)
        prepared = await self.prepare(ctx, body)
        if self.authorize is None:
            raise MediaError("permission_denied", "Media admission permission service unavailable", status=503)
        if prepared["selection"]["backend"] == "openrouter" and prepared["effective_request"]["max_cost_usd"] is None:
            raise MediaError("price_unknown", "Paid jobs require an explicit decimal max_cost_usd and policy authorization")
        if not await self.authorize(ctx, prepared):
            raise MediaError("permission_denied", "Loom permission policy did not authorize this media job", status=403)
        # Authorization may have awaited human review. Recheck current grants
        # and capabilities in the router before calling this method's commit.
        job = {**prepared, "job_id": "media_job_" + uuid.uuid4().hex, "idempotency_key": key,
               "conversation_id": ctx.conversation_id, "workspace": ctx.workspace, "workspace_key": ctx.workspace_key,
               "requester": ctx.requester, "anchor_id": ctx.anchor_id, "client_id": ctx.client_id,
               "authorization": {"read": list(agent_access.scopes(ctx.child)[0]) if ctx.child else [ctx.workspace],
                                 "write": list(agent_access.scopes(ctx.child)[1]) if ctx.child else [ctx.workspace]},
               "request_digest": request_digest(prepared), "provider_id": None, "child_id": None,
               "submission_started": False, "artifacts": [], "partial_artifacts": [], "actual_cost_usd": None,
               "reserved_cost_usd": None, "cost_status": "not_reserved", "error": None,
               "cancellation": None}
        saved = await self.admit(ctx, job, digest) if self.admit else await self.store.admit(
            ctx, job, digest, lambda found: self.require_job(ctx, found))
        return await self.public(saved)

    async def require_job(self, ctx, job):
        if not job or (job["conversation_id"], job["workspace_key"]) != (ctx.conversation_id, ctx.workspace_key):
            raise MediaError("permission_denied", "Media job unavailable in current scope", status=404)
        if ctx.child and job["requester"] != ctx.requester:
            raise MediaError("permission_denied", "Media job unavailable in this child", status=404)
        if job["requester"] != ctx.requester and job.get("anchor_id") is not None:
            ancestors = await self.db.get_message_ancestor_ids(ctx.conversation_id, ctx.anchor_id)
            if job["anchor_id"] not in ancestors:
                raise MediaError("permission_denied", "Media job is outside this branch", status=404)
        for asset in job.get("assets", []):
            self.check_path(ctx, asset["path"])
        self.check_path(ctx, job["effective_request"]["output_directory"], directory=True)
        return job

    async def public(self, job, after=0):
        events = await self.store.events(job["job_id"], after)
        return {key: job.get(key) for key in ("job_id", "state", "selection", "effective_request", "estimate",
                  "reserved_cost_usd", "actual_cost_usd", "cost_status", "provider_id", "child_id", "artifacts", "partial_artifacts",
                  "error", "cancellation", "created_at", "updated_at")} | {
                      "events": events, "events_cursor": events[-1]["sequence"] if events else after}

    async def get(self, ctx, job_id, after=0):
        job = await self.require_job(ctx, await self.store.job(job_id))
        # Re-verify retained workspace outputs before advertising usable paths.
        for artifact in [*job["artifacts"], *job.get("partial_artifacts", [])]:
            path = self.check_path(ctx, artifact["path"])
            try:
                valid = await asyncio.to_thread(media_files.inspect, path)
                artifact["available"] = valid["sha256"] == artifact["sha256"]
            except (OSError, ValueError):
                artifact["available"] = False
        return await self.public(job, after)

    async def admission(self, ceiling=None):
        """Describe whether the requested paid reservation would fit right now."""
        key = openrouter_client.media_api_key()
        requested = Decimal(ceiling) if ceiling is not None else None
        if not key:
            return {"required": True, "status": "unknown",
                    "requested_ceiling_usd": format(requested, "f") if requested is not None else None,
                    "provider_headroom_usd": None, "outstanding_liabilities_usd": None,
                    "suggested_max_cost_usd": None,
                    "reason": "No OpenRouter media API key is configured.",
                    "note": "The worker will check admission before submission."}
        try:
            headroom = await paid_headroom(key)
            outstanding = await asyncio.to_thread(self.budget.outstanding, key)
        except (MediaError, httpx.HTTPError, OSError, RuntimeError, ValueError, sqlite3.Error):
            return {"required": True, "status": "unknown",
                    "requested_ceiling_usd": format(requested, "f") if requested is not None else None,
                    "provider_headroom_usd": None, "outstanding_liabilities_usd": None,
                    "suggested_max_cost_usd": None,
                    "reason": "Provider media budget is unavailable; the worker will check admission.",
                    "note": "The worker will check admission before submission."}
        room = Decimal(headroom) - Decimal(outstanding)
        suggested = reservation_suggestion(room)
        if requested is None:
            status = "ceiling_required"
            reason = ("Paid jobs require an explicit max_cost_usd; "
                      + (f"at most ${format(suggested, 'f')} fits now." if suggested is not None
                         else "no positive ceiling fits now."))
        elif room <= 0:
            status = "no_headroom"
            reason = (f"No positive reservation fits: ${outstanding} is outstanding against "
                      f"${headroom} of provider headroom; release or reconcile liabilities or raise the media weekly limit.")
        elif requested < room:
            status = "admitted"
            reason = f"The ${format(requested, 'f')} reservation fits."
        else:
            status = "ceiling_too_high"
            reason = (f"The ${format(requested, 'f')} reservation does not fit: ${outstanding} is "
                      f"outstanding against ${headroom} of provider headroom"
                      + (f"; at most ${format(suggested, 'f')} can be admitted now." if suggested is not None else ""))
        return {
            "required": True,
            "status": status,
            "requested_ceiling_usd": format(requested, "f") if requested is not None else None,
            "provider_headroom_usd": headroom,
            "outstanding_liabilities_usd": outstanding,
            "suggested_max_cost_usd": format(suggested, "f") if suggested is not None else None,
            "reason": reason,
            "note": "The reservation ceiling, not the estimated price, is what must fit. "
                    "Outstanding covers in-flight reservations and unknown-cost holds "
                    "until settled with a known cost or reconciled; "
                    "this snapshot can change before submission.",
        }

    async def call(self, ctx, action, args):
        if not isinstance(args, dict):
            raise MediaError("invalid_request", "arguments must be an object")
        fields = {
            "list_media_models": {"refresh", "backend", "operation", "query", "limit", "offset", "output_type"},
            "get_media_model": {"backend", "model", "refresh"},
            "register_media_asset": {"path"}, "estimate_media_job": {"request"}, "submit_media_job": {"request"},
            "get_media_job": {"job_id", "after_sequence"}, "wait_media_job": {"job_id", "after_sequence", "timeout_seconds"},
            "list_media_jobs": {"state", "limit", "offset"}, "cancel_media_job": {"job_id"},
            "create_media_pin": {"name", "scope", "backend", "model", "comment", "operations", "defaults", "max_cost_usd"},
            "update_media_pin": {"name", "scope", "patch", "expected_revision"},
            "delete_media_pin": {"name", "scope", "expected_revision"}, "get_media_pin": {"name", "scope"},
            "list_media_pins": {"include_shadowed", "limit", "offset"}, "refresh_media_pins": set(),
        }
        if action not in fields or set(args) - fields[action]:
            raise MediaError("invalid_request", "Unknown media action or arguments")
        limit, offset = args.get("limit", 30), args.get("offset", 0)
        if type(limit) is not int or not 1 <= limit <= 100 or type(offset) is not int or not 0 <= offset <= 10000:
            raise MediaError("invalid_request", "Pagination requires limit 1-100 and offset 0-10000")
        if "refresh" in args and type(args["refresh"]) is not bool:
            raise MediaError("invalid_request", "refresh must be Boolean")
        if action == "list_media_models":
            documents = await self.models(args.get("refresh", False))
            query = args.get("query", "")
            if not isinstance(query, str) or len(query) > 200:
                raise MediaError("invalid_request", "query must contain at most 200 characters")
            docs = [d for d in documents if (not args.get("backend") or d["backend"] == args["backend"])
                    and (not args.get("operation") or args["operation"] in d["operations"])
                    and (not args.get("output_type") or args["output_type"] in d["output_types"])
                    and query.lower() in d["model"].lower()]
            return {"items": [{k: d[k] for k in ("backend", "model", "operations", "availability", "availability_reason", "stale")}
                              for d in docs[offset:offset + limit]], "next_offset": offset + limit if len(docs) > offset + limit else None}
        if action == "get_media_model":
            return await self.model(args.get("backend"), args.get("model"), refresh=args.get("refresh", False))
        if action == "register_media_asset":
            return await self.register_asset(ctx, args.get("path"))
        if action == "estimate_media_job":
            result = await self.prepare(ctx, args.get("request"))
            ceiling = result["effective_request"]["max_cost_usd"]
            if result["selection"]["backend"] == "openrouter":
                admission = await self.admission(ceiling)
            else:
                admission = {"required": False, "status": "native_quota",
                             "requested_ceiling_usd": ceiling,
                             "reason": "Native quota; no Loom media reservation is required.",
                             "note": "Native quota availability is checked by the selected harness."}
            return {**{k: result[k] for k in ("selection", "effective_request", "estimate")},
                    "admission": admission}
        if action == "submit_media_job":
            return await self.submit(ctx, args.get("request"))
        if action in {"get_media_job", "wait_media_job"}:
            after = args.get("after_sequence", 0)
            timeout = args.get("timeout_seconds", 30) if action == "wait_media_job" else 0
            if type(after) is not int or after < 0 or type(timeout) not in {int, float} or not 0 <= timeout <= 60:
                raise MediaError("invalid_request", "Wait timeout must be 0-60 seconds; event cursor must be nonnegative")
            deadline = time.monotonic() + timeout
            while True:
                result = await self.get(ctx, args.get("job_id"), after)
                if result["state"] in TERMINAL or result["state"] == "submission_unknown" or result["events"] or time.monotonic() >= deadline:
                    return result
                await asyncio.sleep(min(0.25, max(0, deadline - time.monotonic())))
        if action == "list_media_jobs":
            items = []
            for job in await self.store.jobs(ctx, limit, offset):
                try:
                    await self.require_job(ctx, job)
                except MediaError:
                    continue
                if not args.get("state") or job["state"] == args["state"]:
                    items.append({k: job.get(k) for k in ("job_id", "state", "selection", "created_at", "updated_at",
                                                          "actual_cost_usd", "cost_status", "error")})
            return {"items": items, "next_offset": offset + limit if len(await self.store.jobs(ctx, 1, offset + limit)) else None}
        if action == "cancel_media_job":
            await self.require_job(ctx, await self.store.job(args.get("job_id")))
            return await self.public(await self.store.cancel(args["job_id"]))
        if action in {"create_media_pin", "update_media_pin"}:
            return await self.pin_save(ctx, args, update=action == "update_media_pin")
        if action == "get_media_pin":
            return await self.pin_get(ctx, args.get("name"), args.get("scope", "effective"))
        if action == "list_media_pins":
            pins = await self.pin_list(ctx, args.get("include_shadowed", False))
            return {"items": pins[offset:offset + limit], "next_offset": offset + limit if len(pins) > offset + limit else None}
        if action == "delete_media_pin":
            if ctx.child:
                raise MediaError("permission_denied", "Pin administration requires a top-level run", status=403)
            pin = await self.pin_get(ctx, args.get("name"), args.get("scope", "workspace"))
            revision = args.get("expected_revision")
            if type(revision) is not int or revision < 1:
                raise MediaError("invalid_request", "expected_revision must be a positive integer")
            return await self.store.delete_pin("global" if pin["scope"] == "global" else ctx.workspace_key, pin["name"], revision)
        if action == "refresh_media_pins":
            docs = await self.models(True)
            pins = await self.pin_list(ctx)
            for document in docs:
                if document["backend"] == "openrouter" and document["family"] == "image" and any(
                    (p["backend"], p["model"]) == (document["backend"], document["model"]) for p in pins):
                    try:
                        enriched = await self._openrouter_adapter().details(document)
                        await self.store.save_capability(enriched)
                    except (MediaError, httpx.HTTPError, TypeError, ValueError):
                        # Preserve the last cache, marking its freshness rather
                        # than replacing a preference or dropping old evidence.
                        await self.store.save_capability({**document, "pricing_stale": True})
            documents = {(d["backend"], d["model"]): d for d in await self.models()}
            return {"items": [{"name": p["name"], "scope": p["scope"], "revision": p["revision"],
                               "capability": documents.get((p["backend"], p["model"]), {"availability": "unavailable"})}
                              for p in await self.pin_list(ctx)]}
        raise MediaError("invalid_request", "Unsupported media action")

    async def tick(self, tasks):
        """Called by the existing supervisor; schedule at most two owned workers."""
        if tasks.stopping:
            return
        for job_id, state, http_status in await self.store.pending_rejections(confirmed_rejection_evidences()):
            await self.release_rejected(job_id, state, http_status)
        if len(self._workers) >= 2:
            return
        job = await self.store.claim()
        if job is None:
            return
        task = tasks.spawn(self.work(job), "media job " + job["job_id"])
        if task:
            self._workers[job["job_id"]] = task
            task.add_done_callback(lambda done, key=job["job_id"]: self._workers.pop(key, None))

    async def release_rejected(self, job_id, state, http_status=400):
        try:
            await asyncio.to_thread(self.budget.release_rejected, job_id, http_status=http_status)
            await self.store.finish_rejection(job_id, state)
        except sqlite3.Error:
            # The saved rejection stays eligible for the next supervisor tick.
            pass

    async def work(self, job):
        fence, job_id = job["fence"], job["job_id"]
        heartbeat = asyncio.create_task(self.heartbeat(job_id, fence))
        try:
            await self.execute(job)
        except asyncio.CancelledError:
            # Retain submission evidence and liabilities. A later claim may
            # poll a known ID, but never repeat an ambiguous submission.
            raise
        except OpenRouterSubmissionRejected as exc:
            current = await self.store.job(job_id)
            if current and current["fence"] == fence and current["state"] not in TERMINAL | {"submission_unknown"}:
                await self.store.change(job_id, fence, "failed", error=exc.public)
                await self.release_rejected(job_id, "failed", exc.http_status)
        except (MediaError, httpx.HTTPError, OSError, ValueError) as exc:
            current = await self.store.job(job_id)
            if current and current["fence"] == fence and current["state"] not in TERMINAL | {"submission_unknown"}:
                uncertain = current["state"] in {"submitting", "cancel_requested"} and current.get("submission_started") and not current.get("provider_id") and not current.get("child_id")
                error = exc.public if isinstance(exc, MediaError) else {"category": "submission_unknown" if uncertain else "collection_failed",
                    "message": "Media provider or filesystem operation failed; private diagnostics withheld", "retryable": False, "duplicate_risk": uncertain}
                partial = await asyncio.to_thread(self.partial_artifacts, current)
                await self.store.change(job_id, fence, "submission_unknown" if uncertain else "failed", error=error, partial_artifacts=partial)
                if not current.get("submission_started"):
                    await asyncio.to_thread(self.budget.settle, job_id, not_submitted=True)
        except Exception:
            current = await self.store.job(job_id)
            if current and current["state"] not in TERMINAL | {"submission_unknown"}:
                uncertain = current.get("submission_started") and not (current.get("provider_id") or current.get("child_id"))
                await self.store.change(job_id, fence, "submission_unknown" if uncertain else "failed", error={
                    "category": "internal_error", "message": "Media worker failed; no automatic resubmission", "retryable": False, "duplicate_risk": bool(uncertain)})
        finally:
            heartbeat.cancel()
            await asyncio.gather(heartbeat, return_exceptions=True)
            await self.store.release(job_id, fence)
            current = await self.store.job(job_id)
            if self.notify and current and current["state"] in TERMINAL | {"submission_unknown"}:
                try:
                    await self.notify(current)
                except Exception:
                    pass  # Durable events remain available by cursor.

    async def heartbeat(self, job_id, fence):
        while True:
            await asyncio.sleep(10)
            if not await self.store.renew(job_id, fence):
                return

    async def execute(self, job):
        job_id, fence = job["job_id"], job["fence"]
        current = await self.store.job(job_id)
        if current["state"] == "cancel_requested" and not current.get("submission_started"):
            await self.store.change(job_id, fence, "cancelled", cancellation="confirmed_not_submitted", cost_status="not_submitted")
            await asyncio.to_thread(self.budget.settle, job_id, not_submitted=True)
            return
        self.check_job_paths(job)
        adapter = self.adapter
        key = None
        if job["selection"]["backend"] == "openrouter":
            key = openrouter_client.media_api_key()
            if not key:
                raise MediaError("authentication", "OpenRouter media API key is not configured")
            fingerprint = hashlib.sha256(key.encode()).hexdigest()
            if job.get("key_fingerprint") and job["key_fingerprint"] != fingerprint:
                raise MediaError("authentication", "Generation key changed; existing provider job retained for reconciliation")
            adapter = self._openrouter_adapter(key)
        if job["state"] == "queued":
            assets = [(asset, await asyncio.to_thread(media_files.read_asset, job["workspace"], asset)) for asset in job["assets"]]
            if job["selection"]["backend"] == "openrouter":
                available = await paid_headroom(key, adapter=adapter)
                reservation = job["effective_request"]["max_cost_usd"]
                try:
                    await asyncio.to_thread(self.budget.reserve, job_id, key, reservation, available)
                except MediaError as exc:
                    if exc.public.get("category") != "budget_exceeded":
                        raise
                    try:
                        outstanding = await asyncio.to_thread(self.budget.outstanding, key)
                        room = Decimal(available) - Decimal(outstanding)
                    except (sqlite3.Error, ArithmeticError):
                        raise exc from None
                    suggested = reservation_suggestion(room)
                    guidance = (f"retry with max_cost_usd at most ${format(suggested, 'f')} "
                                "and a new idempotency_key"
                                if suggested is not None else
                                "no positive ceiling fits now; release or reconcile existing "
                                "liabilities or raise the media weekly limit")
                    raise MediaError(
                        "budget_exceeded",
                        f"Media budget cannot admit a ${reservation} reservation: ${outstanding} is "
                        f"already outstanding against ${available} of provider headroom; {guidance}.",
                        status=409) from None
                job = await self.store.change(job_id, fence, reserved_cost_usd=reservation, cost_status="reserved", key_fingerprint=fingerprint)
            # Persist the possible-submission boundary before any native/API call.
            job = await self.store.change(job_id, fence, "submitting", submission_started=True)
            if job["selection"]["backend"] == "antigravity":
                supervisor = self.supervisor()
                if supervisor is None:
                    raise MediaError("backend_unavailable", "Native child supervisor unavailable")
                output = job["effective_request"]["output_directory"] + "/" + job_id + "/result.png"
                request = image_generation.prepare_image_request(job["workspace"], {
                    "prompt": job["effective_request"]["prompt"] + "\nReference roles: " +
                              str([(i["role"], a["path"]) for i, a in zip(job["effective_request"]["inputs"], job["assets"])]),
                    "output_path": output, "reference_paths": [a["path"] for a in job["assets"]]})
                run = await supervisor.spawn(job["conversation_id"], image_generation.image_task(request),
                    harness="agy", model=image_generation.DEFAULT_AGENT_MODEL, project_dir=job["workspace"],
                    parent_message_id=job.get("anchor_id"), client_instance_id=job.get("client_id"),
                    path_scope=image_generation.image_scope(request), image_request=request,
                    access={"read": request["reference_paths"], "write": [str(Path(output).parent)], "sensitive": False})
                await self.store.change(job_id, fence, "running", child_id=run["run_id"])
                return
            family = job["capability"]["family"]
            if family == "video":
                provider_id = await adapter.submit_video(job, assets)
                await self.store.change(job_id, fence, "running", provider_id=provider_id)
                return
            raw, suffix, cost = await (adapter.image(job, assets) if family == "image" else adapter.audio(job) if family == "audio" else adapter.speech(job))
            await self.store.change(job_id, fence, "collecting", provider_execution="completed", actual_cost_usd=cost)
            await self.collect(job, raw, suffix, cost)
            return
        if job.get("child_id"):
            run = await self.db.get_agent_run(job["child_id"])
            if job["state"] == "cancel_requested" and run:
                await self.supervisor().cancel(job["child_id"])
                run = await self.db.get_agent_run(job["child_id"])
            if not run:
                raise MediaError("submission_unknown", "Owned native child is unavailable; no relaunch", duplicate_risk=True)
            if run["status"] == "completed" and not run.get("pid"):
                artifacts = (run.get("result") or {}).get("artifacts", [])
                if not artifacts:
                    raise MediaError("collection_failed", "Native child has no verified artifact evidence")
                artifact = artifacts[0]
                path = relative_path(job["workspace"], artifact["path"])
                verified = await asyncio.to_thread(media_files.inspect, path)
                if verified["sha256"] != artifact["sha256"]:
                    raise MediaError("collection_failed", "Native output changed after verification")
                await self.store.change(job_id, fence, "collecting", provider_execution="completed")
                await self.complete(job, [{**verified, "path": artifact["path"]}], None)
            elif run["status"] in {"failed", "paused", "cancelled"} and not run.get("pid"):
                target = "cancelled" if job["state"] == "cancel_requested" else "failed"
                await self.store.change(job_id, fence, target, cancellation="remote_outcome_unknown" if target == "cancelled" else None,
                    error={"category": "cancelled" if target == "cancelled" else "backend_unavailable",
                           "message": "Native worker stopped; inspect existing child evidence; no automatic retry",
                           "retryable": False, "duplicate_risk": True})
            return
        if job.get("provider_id"):
            try:
                report = await adapter.poll_video(job["provider_id"])
            except (httpx.HTTPError, MediaError):
                # Poll/collection failures do not release money or repeat generation.
                await self.store.change(job_id, fence, poll_failures=job.get("poll_failures", 0) + 1, error={"category": "collection_failed", "message": "Video polling unavailable; existing ID retained",
                                                             "retryable": True, "duplicate_risk": False})
                return
            status = report.get("status")
            if status == "completed":
                cost = actual_cost(report)
                await self.store.change(job_id, fence, "collecting", provider_execution="completed", actual_cost_usd=cost)
                try:
                    raw = await adapter.video_content(job["provider_id"])
                except (MediaError, httpx.HTTPError):
                    await self.store.change(job_id, fence, poll_failures=job.get("poll_failures", 0) + 1, error={
                        "category": "collection_failed", "message": "Video collection unavailable; existing provider ID retained for retry",
                        "retryable": True, "duplicate_risk": False})
                    return
                await self.collect(job, raw, ".mp4", cost)
            elif status in {"failed", "cancelled"}:
                target = "cancelled" if status == "cancelled" and job["state"] == "cancel_requested" else "failed"
                cost = actual_cost(report)
                await self.store.change(job_id, fence, target, provider_execution=status, actual_cost_usd=cost,
                    cancellation="confirmed" if status == "cancelled" else job.get("cancellation"),
                    error={"category": "provider_rejected", "message": "Provider video job ended without a usable output", "retryable": False, "duplicate_risk": False})
                await asyncio.to_thread(self.budget.settle, job_id, cost)
            elif job["state"] == "cancel_requested":
                await self.store.change(job_id, fence, cancellation="unsupported_after_submission")
            return
        # A lost synchronous result cannot be recreated without another charge.
        raise MediaError("submission_unknown", "No recoverable provider result; do not submit again", duplicate_risk=True)

    async def collect(self, job, raw, suffix, cost):
        self.check_job_paths(job)
        relative = job["effective_request"]["output_directory"] + "/" + job["job_id"] + "/result" + suffix
        artifact = await asyncio.to_thread(media_files.publish, job["workspace"], relative, raw)
        await self.complete(job, [artifact], cost)

    def check_job_paths(self, job):
        root = job["workspace"]
        output = relative_path(root, job["effective_request"]["output_directory"], directory=True)
        if not any(agent_access.contains(p, str(output)) for p in job["authorization"]["write"]):
            raise MediaError("permission_denied", "Output no longer fits admitted write grants", status=403)
        for asset in job["assets"]:
            path = relative_path(root, asset["path"])
            if not any(agent_access.contains(p, str(path)) for p in job["authorization"]["read"]):
                raise MediaError("permission_denied", "Reference no longer fits admitted read grants", status=403)

    def partial_artifacts(self, job):
        """Retain useful local bytes without treating them as generation proof."""
        result = []
        try:
            self.check_job_paths(job)
            directory = job["effective_request"]["output_directory"] + "/" + job["job_id"]
            for suffix in (".png", ".jpg", ".webp", ".mp3", ".mp4"):
                path = relative_path(job["workspace"], directory + "/result" + suffix)
                if path.is_file():
                    metadata = media_files.inspect(path)
                    result.append({**metadata, "artifact_id": "media_partial_" + uuid.uuid4().hex,
                                   "path": path.relative_to(Path(job["workspace"]).resolve()).as_posix(),
                                   "provenance": "local_bytes_only; generation evidence unconfirmed", "preview_available": False})
        except (OSError, ValueError):
            pass
        return result

    async def complete(self, job, artifacts, cost):
        for artifact in artifacts:
            preview = artifact.get("mime", "").startswith("image/")
            artifact.update(artifact_id="media_artifact_" + uuid.uuid4().hex, preview_available=preview,
                            url=f"/api/conversations/{job['conversation_id']}/file?path={quote(artifact['path'], safe='')}" if preview else None,
                            attach_hint="Use attach_to_chat(path=...) with the relative path to retain a downloadable attachment")
        current = await self.store.job(job["job_id"])
        cancellation = "too_late" if current.get("cancellation") else None
        await self.store.change(job["job_id"], job["fence"], "completed", artifacts=artifacts, actual_cost_usd=cost, cancellation=cancellation,
                                cost_status="known" if cost is not None else "native_quota" if job["selection"]["backend"] != "openrouter" else "unknown_liability_retained")
        if job["selection"]["backend"] == "openrouter":
            await asyncio.to_thread(self.budget.settle, job["job_id"], cost)


async def paid_headroom(key=None, *, adapter=None):
    """Use current media-key usage and dedicated media limits, in Decimal."""
    status = ((await adapter.read("GET", "/key")).get("data") or {}) if isinstance(adapter, OpenRouterMedia) else await openrouter_client.current_key_status(key=key, use_cache=False)
    if status.get("is_management_key") or status.get("disabled"):
        raise MediaError("authentication", "OpenRouter key is disabled or a management key")
    limits = openrouter_client.media_budget_limits()

    def amount(field, *, allow_negative=False):
        value = status.get(field)
        if type(value) not in {int, float, Decimal}:
            raise MediaError("budget_exceeded", "Provider budget observation is unavailable")
        try:
            parsed = Decimal(str(value))
        except (ValueError, InvalidOperation) as exc:
            raise MediaError("budget_exceeded", "Provider budget observation is invalid") from exc
        if not parsed.is_finite():
            raise MediaError("budget_exceeded", "Provider budget observation is invalid")
        if parsed < 0:
            if allow_negative:
                return Decimal(0)
            raise MediaError("budget_exceeded", "Provider budget observation is invalid")
        return parsed

    ceilings = []
    if limits["weekly_limit_usd"] > 0:
        ceilings.append(Decimal(str(limits["weekly_limit_usd"])) - min(amount("usage_weekly"), amount("usage_monthly")))
    if limits["monthly_limit_usd"] > 0:
        ceilings.append(Decimal(str(limits["monthly_limit_usd"])) - amount("usage_monthly"))
    if status.get("limit") is not None:
        ceilings.append(amount("limit_remaining", allow_negative=True))
    if not ceilings:
        raise MediaError("budget_exceeded", "At least one observable media budget limit is required (set Admin media limits or an OpenRouter media key cap)")
    return format(min(ceilings), "f")


def estimate_price(document, parameters, input_count):
    """Only compute units whose meaning is established; unknown stays unknown."""
    lines = document.get("price_lines") or []
    if not lines or document.get("pricing_stale"):
        return None
    groups = {}
    for line in lines:
        group, unit = line.get("billable"), line.get("unit")
        if group == "video" and unit == "second" and "duration_seconds" in parameters:
            quantity = Decimal(parameters["duration_seconds"])
        elif group == "output_image" and unit == "image":
            quantity = Decimal(1)
        elif group in {"input_image", "input_reference"} and unit == "image":
            quantity = Decimal(input_count)
        else:
            return None
        value = Decimal(line["amount"]) * quantity
        groups[group] = max(groups.get(group, Decimal(0)), value)
    return str(sum(groups.values(), Decimal(0)))
