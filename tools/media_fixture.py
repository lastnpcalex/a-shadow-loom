r"""Opt-in synthetic HTTP fixture for media exploration; never uses provider auth.

    C:\Python314\python.exe tools/media_fixture.py --synthetic-only --port 8129 --receipt tmp/media-fixture.json

Runs the production Main media routes, run-capability resolver, permission
policy, WAL storage and existing supervisor on a separate loopback listener.
Only providers and native execution are synthetic. No production host lifecycle
or generation endpoint is started. The receipt contains fixture-only tokens.
"""
from __future__ import annotations

import argparse
import asyncio
import base64
from contextlib import asynccontextmanager
from io import BytesIO
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--synthetic-only", action="store_true", required=True)
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--receipt", type=Path, required=True)
    args = parser.parse_args()
    if args.port in {3000, 3002, int(os.environ.get("LOOM_PORT", "3000")), int(os.environ.get("ADMIN_PORT", "3002"))}:
        raise SystemExit("Active host ports are forbidden")
    state = Path(tempfile.mkdtemp(prefix="loom-media-exploration-"))
    os.environ.update(LOOM_DB=str(state / "fixture.db"), EXO_STATE_DIR=str(state / "exo-state"),
                      LOOM_AUTH="off", LOOM_NETWORK_GATE="off", LOOM_PORT=str(args.port))
    # Imports follow isolated environment setup. Saved secrets are never read.
    import httpx
    from PIL import Image
    import uvicorn
    from fastapi import FastAPI
    from exo.core import database as db
    from exo.runtime import media_service as media
    from exo.runtime import image_generation
    from exo.providers import media_openrouter as provider
    from exo.runtime.agent_supervisor import AgentSupervisor
    from exo.web.media_routes import create_media_router
    from search_space.scopes import issue_scope, revoke_scope
    import server

    db.DB_PATH = str(state / "fixture.db")
    provider.auth.media_api_key = lambda: "synthetic-fixture-key"
    provider.auth.request_headers = lambda key=None: {"Authorization": "Bearer synthetic-fixture-key"}
    provider.auth.base_url = lambda: "https://synthetic.media.invalid/api/v1"
    provider.auth.budget_limits = lambda: {"weekly_limit_usd": 10, "monthly_limit_usd": 10}
    provider.auth.media_budget_limits = lambda: {"weekly_limit_usd": 10, "monthly_limit_usd": 10}

    async def key_status(**kwargs):
        return {"usage_weekly": 0, "usage_monthly": 0, "limit": 10, "limit_remaining": 10}
    provider.auth.current_key_status = key_status
    buffer = BytesIO()
    Image.new("RGBA", (24, 16), (80, 30, 140, 150)).save(buffer, format="PNG")
    raster = buffer.getvalue()
    (state / "source.png").write_bytes(raster)
    (state / "reference2.png").write_bytes(raster)
    calls = []
    video_polls = {}

    def handle(req):
        body = json.loads(req.content) if req.content else None
        calls.append({"method": req.method, "path": req.url.path,
                      "input_count": len(body.get("input_references") or body.get("frame_images") or []) if isinstance(body, dict) else 0,
                      "provider_only": ((body.get("provider") or {}).get("only") if isinstance(body, dict) else None)})
        path = req.url.path
        if req.method == "GET" and path.endswith("/key"):
            return httpx.Response(200, json={"data": {"usage_weekly": 0, "usage_monthly": 0, "limit": 10, "limit_remaining": 10}})
        if req.method == "GET" and path.endswith("/images/models"):
            return httpx.Response(200, json={"data": [
                {"id": "fixture/image", "supported_parameters": {
                    "quality": {"type": "enum", "values": ["low", "high"]},
                    "input_references": {"type": "boolean"},
                    "output_format": {"type": "enum", "values": ["png"]}}},
                {"id": "fixture/multi-image", "supported_parameters": {
                    "quality": {"type": "enum", "values": ["low", "high"]},
                    "input_references": {"type": "range", "min": 0, "max": 4},
                    "output_format": {"type": "enum", "values": ["png"]}}},
            ]})
        if req.method == "GET" and path.endswith("/endpoints"):
            if "multi-image" in path:
                return httpx.Response(200, json={"id": "fixture/multi-image", "endpoints": [
                    {"provider_tag": "single-only",
                     "supported_parameters": {"quality": {"type": "enum", "values": ["low", "high"]},
                         "input_references": {"type": "boolean"}, "output_format": {"type": "enum", "values": ["png"]}},
                     "pricing": [{"billable": "output_image", "unit": "image", "cost_usd": "0.001"}]},
                    {"provider_tag": "multi-four",
                     "supported_parameters": {"quality": {"type": "enum", "values": ["low", "high"]},
                         "input_references": {"type": "range", "min": 0, "max": 4}, "output_format": {"type": "enum", "values": ["png"]}},
                     "pricing": [{"billable": "output_image", "unit": "image", "cost_usd": "0.002"}]},
                ]})
            return httpx.Response(200, json={"id": "fixture/image", "endpoints": [{"provider_tag": "synthetic",
                "supported_parameters": {"quality": {"type": "enum", "values": ["low", "high"]},
                    "input_references": {"type": "boolean"}, "output_format": {"type": "enum", "values": ["png"]}},
                "pricing": [{"billable": "output_image", "unit": "image", "cost_usd": "0.001"}]}]})
        if req.method == "GET" and path.endswith("/videos/models"):
            return httpx.Response(200, json={"data": [{"id": "fixture/video", "supported_durations": [1],
                "supported_resolutions": ["32p"], "supports_image_to_video": True,
                "supported_frame_images": ["first_frame", "last_frame"]}]})
        if req.method == "GET" and path.endswith("/models"):
            if req.url.params.get("output_modalities") == "audio":
                return httpx.Response(200, json={"data": [{"id": "google/lyria-3-clip-preview", "architecture": {"output_modalities": ["text", "audio"]}}]})
            return httpx.Response(200, json={"data": [{"id": "fixture/speech"}]})
        if req.method == "POST" and path.endswith("/images"):
            if (body or {}).get("prompt") == "fixture: reject with HTTP 400":
                return httpx.Response(400, json={"error": {"message": "Synthetic image submission rejection"}})
            if (body or {}).get("prompt") == "fixture: rate limit with HTTP 429":
                return httpx.Response(429, json={"error": {"message": "Synthetic image rate limit"}})
            return httpx.Response(200, json={"data": [{"b64_json": base64.b64encode(raster).decode(), "media_type": "image/png"}],
                                           "usage": {"cost": "0.001"}})
        if req.method == "POST" and path.endswith("/audio/speech"):
            return httpx.Response(200, content=(state / "tone.mp3").read_bytes(), headers={"content-type": "audio/mpeg"})
        if req.method == "POST" and path.endswith("/chat/completions"):
            import wave
            audio = BytesIO()
            with wave.open(audio, "wb") as wav:
                wav.setnchannels(1)
                wav.setsampwidth(2)
                wav.setframerate(8000)
                wav.writeframes(b"\0\0" * 8000)
            encoded = base64.b64encode(audio.getvalue()).decode()
            packets = [{"choices": [{"index": 0, "delta": {"audio": {"data": encoded[i:i+101]}}}]} for i in range(0, len(encoded), 101)]
            packets.append({"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}], "usage": {"cost": "0.003"}})
            stream = "".join("data: " + json.dumps(p) + "\n\n" for p in packets) + "data: [DONE]\n\n"
            return httpx.Response(200, content=stream.encode(), headers={"content-type": "text/event-stream"})
        if req.method == "POST" and path.endswith("/videos"):
            key = "synthetic-" + str(len(video_polls) + 1)
            video_polls[key] = 0
            return httpx.Response(202, json={"id": key, "status": "pending"})
        if path.endswith("/content"):
            return httpx.Response(200, content=(state / "clip.mp4").read_bytes(), headers={"content-type": "video/mp4"})
        key = path.rsplit("/", 1)[-1]
        if key in video_polls:
            video_polls[key] += 1
            return httpx.Response(200, json={"id": key, "status": "completed" if video_polls[key] >= 2 else "in_progress", "usage": {"cost": "0.002"}})
        return httpx.Response(404, json={})

    adapter = provider.OpenRouterMedia(lambda: httpx.AsyncClient(transport=httpx.MockTransport(handle)))

    async def native_launcher(run, emit):
        request = run["image_request"]
        target = Path(run["project_dir"]) / request["output_path"]
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("xb") as stream:
            stream.write(raster)
        return {"artifacts": [image_generation.image_artifact(run["project_dir"], request, run["conversation_id"])],
                "fixture": "synthetic native execution; no account quota used"}

    tasks = server._application_state.tasks
    service = server._media_service
    service.adapter = adapter
    supervisor = AgentSupervisor(launcher=native_launcher, maintenance=lambda: service.tick(tasks))
    server._application_state.agent_supervisor = supervisor
    owner_tasks, owner_keys, tokens = [], [], []
    active = {}

    async def turn():
        if owner_tasks:
            owner_tasks[-1].cancel()
            await asyncio.gather(owner_tasks[-1], return_exceptions=True)
        message = await db.add_message(active["conv"], "assistant", "Synthetic turn for media exploration",
                                       parent_id=active.get("anchor"))
        active["anchor"] = message["id"]
        number = 7000 + len(owner_tasks)
        key = (active["conv"], message.get("parent_id"), number)
        task = asyncio.create_task(asyncio.Event().wait())
        owner_tasks.append(task)
        owner_keys.append(key)
        server._active_generations[key] = task
        server._generation_snapshots[key] = {"draft_msg_id": message["id"], "project_dir": str(state)}
        token = issue_scope(active["conv"], str(state), run_id=f"gen:{number}")
        tokens.append(token)
        return {"token": token, "conversation_id": active["conv"], "workspace": str(state), "run_id": f"gen:{number}"}

    @asynccontextmanager
    async def lifespan(app):
        tasks.start()
        try:
            await db.init_db()
            conv = await db.create_conversation("Synthetic media exploration", mode="codex", project_dir=str(state))
            await db.update_conversation_fields(conv["id"], permission_profile="trust_review")
            active["conv"] = conv["id"]
            for name, extra in (("tone.mp3", ["-f", "lavfi", "-i", "sine=frequency=400:duration=1"]),
                                ("clip.mp4", ["-f", "lavfi", "-i", "color=c=purple:s=32x32:d=1", "-pix_fmt", "yuv420p"])):
                subprocess.run(["ffmpeg", "-v", "error", *extra, str(state / name)], check=True, timeout=20,
                               stdin=subprocess.DEVNULL, capture_output=True,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            await supervisor.start()
            first = await turn()
            args.receipt.parent.mkdir(parents=True, exist_ok=True)
            args.receipt.write_text(json.dumps({"url": f"http://127.0.0.1:{args.port}", "pid": os.getpid(), "synthetic_only": True, **first}, indent=2))
            print("Synthetic media fixture ready; receipt: " + str(args.receipt), flush=True)
            yield
        finally:
            await supervisor.stop()
            await tasks.drain()
            for token in tokens:
                revoke_scope(token)
            for task in owner_tasks:
                task.cancel()
            await asyncio.gather(*owner_tasks, return_exceptions=True)
            for key in owner_keys:
                server._active_generations.pop(key, None)
                server._generation_snapshots.pop(key, None)
            await db.close_db()

    app = FastAPI(lifespan=lifespan)
    app.include_router(create_media_router(service=service, owner=server._hook_item_router._chat_presentation_owner,
                                          source_id=server._search_source_id))
    # Mount the real artifact and attachment routes for independent byte checks.
    from exo.web.router_support import endpoint_for
    from exo.web.workspace_routes import create_workspace_router
    from exo.web import loom_instances
    workspace_router = create_workspace_router(database=db, instances=loom_instances)
    for path, method, router in (
        ("/api/conversations/{conv_id}/file", "GET", workspace_router),
        ("/api/conversations/{conv_id}/chat-items", "POST", server._hook_item_router),
        ("/api/chat-items/{item_id}/file", "GET", server._hook_item_router),
    ):
        app.add_api_route(path, endpoint_for(router, path, method=method), methods=[method])

    @app.get("/fixture")
    async def info():
        return {"synthetic_only": True, "media_endpoint": "/api/media/{action}", "calls": calls,
                "turn_endpoint": "/fixture/next-turn", "workspace": str(state)}

    @app.post("/fixture/next-turn")
    async def next_turn():
        return await turn()

    uvicorn.run(app, host="127.0.0.1", port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
