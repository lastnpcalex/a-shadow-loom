"""Canvas, index shell, health/server-status probes, and Bluesky proxy routes.

Extracted from server.py so Main composes these endpoints through a single
router while preserving root compatibility aliases and exact route order.
"""

import asyncio
from html import escape as _esc
import json
from pathlib import Path
import urllib.error
import urllib.parse
import urllib.request

from fastapi import APIRouter, Body, Header, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
import httpx

from exo.network.public_https import public_ssl_context
from exo.paths import ROOT
from exo.workspace.canvas_slug import (
    generate_canvas_slug,
    is_valid_slug,
)
from exo.workspace.canvas_workspace import (
    canvas_revision,
    canvas_root,
    ensure_canvas_workspace,
)

_CANVAS_BLOCKED_EXTENSIONS = frozenset({".pem", ".key", ".p12", ".pfx", ".kdbx"})


def _canvas_file_servable(relative: Path) -> bool:
    """Allow normal Canvas assets while blocking dotfiles and sensitive key/cert files."""
    parts = relative.parts
    if not parts:
        return False
    if any(
        part.startswith(".")
        or part.endswith((".", " "))
        or ":" in part
        for part in parts
    ):
        return False
    if relative.suffix.lower() in _CANVAS_BLOCKED_EXTENSIONS:
        return False
    return True

# ── Canvas CLAUDE.md template ──
CANVAS_CLAUDE_MD = """\
# Interactive Canvas

This directory is a live canvas rendered in the user's browser as an iframe.
Write the page to index.html; no separate app server is needed. While visible
inside Loom, the iframe checks for saved changes roughly every three seconds.
See CANVAS_GUIDE.md for refresh limits and SDK behavior.
Existing Canvas files are persistent shared user work, even when gitignored.
Read the existing entry page and imports before editing. Preserve tools and data;
put unrelated prototypes on separate pages rather than replacing index.html.

## Structure

- `index.html` — entry point, always loaded by the iframe
- `triggers/*.md` — prompt templates for SDK-driven interactions (see below)
- All other files (CSS, JS, images) use relative paths from index.html

## Canvas SDK

Include the SDK to let the canvas page trigger Loom actions:

```html
<script src="/static/canvas-sdk.js"></script>
```

### API

| Method | Description |
|--------|-------------|
| `Loom.send(prompt, opts?)` | Send a chat message and trigger AI generation. `opts`: `{imagePaths: [...], parentId: int}` |
| `Loom.upload(file)` | Upload a `File` object. Returns `{path, url, is_image}` |
| `Loom.uploadAndSend(file, prompt)` | Upload a file then send a message referencing it |
| `Loom.loadTrigger(name, vars?)` | Load `triggers/{name}.md`, interpolate `{{key}}` → value |
| `Loom.dropZone(el, opts?)` | Make an element a file drop target. `opts`: `{trigger: 'name'}` or `{prompt: '...'}` |
| `Loom.getConvId()` | Returns `{convId: int}` — the current conversation ID |
| `Loom.on(event, handler)` | Listen for Loom events |

### Trigger templates

Put prompt templates in `canvas/triggers/*.md`. They're plain text with `{{variable}}`
placeholders that get interpolated by `Loom.loadTrigger()`.

Example `triggers/analyze.md`:
```
Analyze the uploaded file "{{filename}}" and update the canvas with a visualization.
Read the current Canvas first. Add results in a scoped panel or separate page;
preserve the existing entry point, tools, data, and navigation.
```

### Drop zone pattern

```javascript
const dropArea = document.getElementById('drop-area');
Loom.dropZone(dropArea, { trigger: 'analyze' });
// When a file is dropped:
// 1. File is uploaded to Loom
// 2. triggers/analyze.md is loaded and {{filename}} is filled in
// 3. Message is sent, AI generates a response
// 4. AI writes to canvas/, iframe auto-refreshes
```

### Direct send pattern

```javascript
document.getElementById('run-btn').addEventListener('click', () => {
    const userInput = document.getElementById('custom-input').value;
    Loom.send(`Update the canvas dashboard: ${userInput}`);
});
```

## Guidelines

- The canvas runs inside a sandboxed iframe with `allow-scripts allow-same-origin`
- You have full access to the Loom REST API (same-origin) from canvas JS
- Keep index.html self-contained or use relative imports
- The user sees the canvas in tree view as a thumbnail and can click to fullview
- Build progressively — start simple, layer in interactivity
- SDK sends continue the current branch and use normal queue/permission rules; they do not implicitly request parallel work
- Open the conversation in Loom for SDK sends; the standalone slug is a viewer without a selected chat branch
"""

# Map of probe targets to (port, health_path). All run on localhost alongside
# main Loom; main Loom proxies them so the settings panel can probe over HTTPS
# without browser mixed-content blocking the direct HTTP request.
DEFAULT_STATUS_TARGETS = {
    "admin": (3002, "/api/status"),
}

BSKY_API = "https://bsky.social/xrpc"
BSKY_PUBLIC_API = "https://public.api.bsky.app/xrpc"

# Endpoints available on the read-only public API (no auth needed)
# Verified: 200 with real data on public.api.bsky.app
# getTimeline requires auth on both APIs — intentionally excluded
_BSKY_PUBLIC_ENDPOINTS = {
    "app.bsky.feed.getAuthorFeed",
    "app.bsky.actor.getProfile",
    "app.bsky.graph.getFollows",
}


async def _resolve_bsky_handle(handle: str) -> str | None:
    """Resolve a Bluesky handle to its DID via the public identity API.
    Returns the original string if it's already a DID, or the resolved DID.
    Returns None on failure."""
    # Already a DID — nothing to resolve
    if handle.startswith("did:"):
        return handle

    def _resolve():
        ctx = public_ssl_context()
        url = f"https://bsky.social/xrpc/com.atproto.identity.resolveHandle?handle={urllib.parse.quote(handle)}"
        req = urllib.request.Request(url, method="GET")
        try:
            resp = urllib.request.urlopen(req, timeout=5, context=ctx)
            data = json.loads(resp.read())
            return data.get("did")
        except Exception:
            return None

    return await asyncio.to_thread(_resolve)


async def _do_bsky_proxy(
    method: str,
    path: str,
    body: dict = None,
    query_params: dict = None,
    auth_header: str = None,
    *,
    bsky_api: str | None = None,
    bsky_public_api: str | None = None,
    public_endpoints: set[str] | None = None,
    resolve_handle_fn=None,
):
    """Core handler for the Bluesky XRPC proxy.
    Uses urllib (not httpx) because httpx gets blocked by bsky's AWS WAF while urllib works fine.
    Public read endpoints route to public.api.bsky.app, everything else goes to bsky.social.
    Auto-resolves handle values in actor/author query params to DIDs."""
    api_base = BSKY_API if bsky_api is None else bsky_api
    public_base = BSKY_PUBLIC_API if bsky_public_api is None else bsky_public_api
    pub_eps = _BSKY_PUBLIC_ENDPOINTS if public_endpoints is None else public_endpoints
    resolve_fn = _resolve_bsky_handle if resolve_handle_fn is None else resolve_handle_fn
    target = (
        public_base
        if method == "GET" and path in pub_eps
        else api_base
    )

    # Resolve any handle values in actor/author params to DIDs
    if query_params:
        for key in ("actor", "author"):
            val = query_params.get(key)
            if val and not val.startswith("did:"):
                resolved = await resolve_fn(val)
                if resolved:
                    query_params[key] = resolved
                    print(f"[BSKY] Resolved handle {val} -> {resolved}")

    url = f"{target}/{path}"
    if query_params:
        qs = urllib.parse.urlencode(query_params, doseq=True)
        url = f"{url}?{qs}"

    data = json.dumps(body).encode("utf-8") if body else None
    fwd_headers = {"Content-Type": "application/json"}
    if auth_header:
        fwd_headers["Authorization"] = auth_header

    print(
        f"[BSKY] {method} {path} target={target.split('//')[1].split('/')[0]} "
        f"params={query_params} auth={bool(auth_header)}"
    )

    def _fetch():
        ctx = public_ssl_context()
        req = urllib.request.Request(url, data=data, headers=fwd_headers, method=method)
        try:
            resp = urllib.request.urlopen(req, timeout=10, context=ctx)
            return resp.status, resp.read()
        except urllib.error.HTTPError as e:
            return e.code, e.read()

    status, raw = await asyncio.to_thread(_fetch)
    try:
        content = json.loads(raw)
        return JSONResponse(status_code=status, content=content)
    except (json.JSONDecodeError, ValueError):
        return JSONResponse(
            status_code=status,
            content={"_raw": raw.decode("utf-8", errors="replace")},
        )


def create_canvas_router(
    *,
    database,
    config,
    health_check_fn,
    status_targets: dict | None = None,
    static_root: Path | None = None,
    do_bsky_proxy_fn=None,
) -> APIRouter:
    """Compose Canvas, SPA index, health/server-status, and Bluesky proxy routes."""
    router = APIRouter()
    targets = status_targets if status_targets is not None else DEFAULT_STATUS_TARGETS
    static_dir = Path(static_root) if static_root is not None else (ROOT / "static")
    bsky_proxy = _do_bsky_proxy if do_bsky_proxy_fn is None else do_bsky_proxy_fn

    @router.post("/api/conversations/{conv_id}/canvas")
    async def toggle_canvas(conv_id: int, data: dict = None):
        """Enable or disable canvas for a conversation."""
        data = data or {}
        enabled = bool(data.get("enabled", True))
        conv = await database.get_conversation(conv_id)
        if not conv:
            return JSONResponse({"error": "Not found"}, status_code=404)

        project_dir = conv.get("project_dir") or ""
        if enabled and not project_dir:
            # Auto-create a workspace for conversations without a project_dir
            workspace = (Path("canvas_workspaces") / str(conv_id)).resolve()
            workspace.mkdir(parents=True, exist_ok=True)
            project_dir = str(workspace)
            await database.update_conversation_fields(conv_id, project_dir=project_dir)

        canvas_slug = conv.get("canvas_slug") or ""
        if enabled:
            try:
                await asyncio.to_thread(
                    ensure_canvas_workspace, project_dir, CANVAS_CLAUDE_MD
                )
            except (OSError, ValueError):
                return JSONResponse(
                    {"error": "Could not prepare Canvas inside the workspace"},
                    status_code=400,
                )

            # Mint a stable slug the first time canvas is enabled. Retry on the
            # off chance the unique index rejects the generated slug.
            if not canvas_slug:
                for _ in range(5):
                    candidate = generate_canvas_slug()
                    if not await database.get_conversation_by_canvas_slug(candidate):
                        canvas_slug = candidate
                        break
                if canvas_slug:
                    await database.update_conversation_fields(
                        conv_id, canvas_slug=canvas_slug
                    )

        await database.update_conversation_fields(
            conv_id, canvas_enabled=1 if enabled else 0
        )
        return {
            "ok": True,
            "enabled": enabled,
            "project_dir": project_dir,
            "canvas_slug": canvas_slug or None,
        }

    @router.get("/api/canvas/{conv_id}/share-link")
    async def canvas_share_link(conv_id: int, request: Request):
        from exo.workspace.canvas_links import canvas_tailnet_url

        conv = await database.get_conversation(conv_id)
        if (
            not conv
            or not conv.get("canvas_enabled")
            or not is_valid_slug(conv.get("canvas_slug") or "")
        ):
            return JSONResponse({"detail": "No enabled Canvas link"}, status_code=404)
        try:
            url = await asyncio.to_thread(
                canvas_tailnet_url,
                conv["canvas_slug"],
                request.url.scheme,
                request.url.port,
            )
        except ValueError as error:
            return JSONResponse({"detail": str(error)}, status_code=503)
        return {"url": url}

    @router.get("/api/canvas/{conv_id}")
    async def list_canvas_files(conv_id: int):
        """List files in a conversation's canvas directory."""
        conv = await database.get_conversation(conv_id)
        if not conv or not conv.get("project_dir"):
            return JSONResponse({"error": "No canvas"}, status_code=404)
        try:
            canvas_dir = canvas_root(conv["project_dir"])
        except (OSError, ValueError):
            return JSONResponse({"error": "Forbidden"}, status_code=403)
        if not canvas_dir.is_dir():
            return {"files": []}
        files = []
        for entry in canvas_dir.iterdir():
            try:
                resolved = entry.resolve()
            except OSError:
                continue
            if resolved == canvas_dir or not resolved.is_relative_to(canvas_dir):
                continue
            if not resolved.is_file():
                continue
            if not _canvas_file_servable(Path(entry.name)) or not _canvas_file_servable(
                resolved.relative_to(canvas_dir)
            ):
                continue
            files.append(entry.name)
        return {"files": sorted(files)}

    @router.get("/api/conversations/{conv_id}/canvas/revision")
    async def get_canvas_revision(conv_id: int):
        conv = await database.get_conversation(conv_id)
        if not conv or not conv.get("canvas_enabled") or not conv.get("project_dir"):
            return JSONResponse({"error": "No enabled canvas"}, status_code=404)
        try:
            result = await asyncio.to_thread(canvas_revision, conv["project_dir"])
        except (OSError, ValueError):
            result = {"revision": None, "complete": False}
        return JSONResponse(result, headers={"Cache-Control": "no-store"})

    def _canvas_missing_response(request: Request | None, message: str, detail: str):
        accept = (request.headers.get("accept") or "").lower() if request is not None else ""
        if "text/html" in accept:
            body = (
                '<!doctype html><meta charset="utf-8">'
                '<style>html,body{margin:0;height:100%;background:#0a0c16;color:#9da7b7;'
                'font:13px/1.5 "Space Grotesk",system-ui,-apple-system,sans-serif;'
                'display:grid;place-items:center;text-align:center;padding:16px;box-sizing:border-box}'
                '.box{max-width:300px;padding:14px 16px;border:1px solid rgba(148,163,184,.25);'
                'border-radius:10px;background:rgba(18,21,32,.85)}'
                'strong{display:block;color:#e2e8f0;margin-bottom:4px;font-size:13.5px}</style>'
                f'<div class="box"><strong>{_esc(message)}</strong><span>{_esc(detail)}</span></div>'
            )
            return HTMLResponse(body, status_code=404, headers={"Cache-Control": "no-store"})
        return JSONResponse({"error": message}, status_code=404)

    @router.get("/api/canvas/{conv_id}/{file_path:path}")
    async def serve_canvas_file(conv_id: int, file_path: str = "index.html", request: Request = None):
        """Serve a file from a conversation's canvas directory."""
        conv = await database.get_conversation(conv_id)
        if not conv or not conv.get("project_dir"):
            return _canvas_missing_response(request, "No canvas", "Select a workspace directory to enable Canvas.")
        if not file_path:
            file_path = "index.html"
        if "\x00" in file_path:
            return JSONResponse({"error": "Forbidden"}, status_code=403)
        raw_rel = Path(file_path)
        if (
            raw_rel.is_absolute()
            or bool(raw_rel.drive)
            or bool(raw_rel.anchor)
            or any(
                ":" in part
                or (
                    part not in (".", "..")
                    and (part.startswith(".") or part.endswith((".", " ")))
                )
                for part in raw_rel.parts
            )
        ):
            return JSONResponse({"error": "Forbidden"}, status_code=403)
        try:
            canvas_dir = canvas_root(conv["project_dir"])
            target = (canvas_dir / file_path).resolve()
        except (OSError, ValueError):
            return JSONResponse({"error": "Forbidden"}, status_code=403)
        if target == canvas_dir or not target.is_relative_to(canvas_dir):
            return JSONResponse({"error": "Forbidden"}, status_code=403)
        if not _canvas_file_servable(target.relative_to(canvas_dir)):
            return JSONResponse({"error": "Forbidden"}, status_code=403)
        if not target.is_file():
            return _canvas_missing_response(
                request,
                "Canvas ready",
                "Ask an agent to build canvas/index.html for this workspace.",
            )
        return FileResponse(str(target), headers={"Cache-Control": "no-cache"})

    @router.get("/search")
    @router.get("/")
    async def index():
        return FileResponse(
            str(static_dir / "index.html"),
            headers={"Cache-Control": "no-cache"},
        )

    @router.get("/{slug}")
    async def canvas_by_slug(slug: str):
        """Direct-access wrapper: serve a full-viewport iframe of a conversation's canvas
        when the URL path matches a canvas slug. Strict regex prevents collisions with
        any other top-level path."""
        if not is_valid_slug(slug):
            return JSONResponse({"error": "Not found"}, status_code=404)
        conv = await database.get_conversation_by_canvas_slug(slug)
        if not conv or not conv.get("canvas_enabled"):
            return JSONResponse({"error": "Not found"}, status_code=404)
        # Title is user-controlled — escape for HTML safety.
        title = _esc(conv.get("title") or slug)
        html = (
            '<!doctype html><meta charset="utf-8">'
            f"<title>{title}</title>"
            "<style>html,body{margin:0;height:100%;background:#000}"
            "iframe{border:0;width:100vw;height:100vh;display:block;background:#fff}</style>"
            '<iframe sandbox="allow-scripts allow-same-origin allow-modals allow-downloads" '
            f'data-canvas-conv="{conv["id"]}" src="/api/canvas/{conv["id"]}/index.html"></iframe>'
            '<script src="/static/canvas-viewer.js?v=1"></script>'
        )
        return HTMLResponse(html, headers={"Cache-Control": "no-cache"})

    @router.get("/api/health")
    async def api_health():
        llama_status = await health_check_fn()
        return llama_status

    @router.get("/api/server-status/{target}")
    async def api_server_status(target: str):
        """Server-side proxy of a co-located service's health endpoint.
        Browser probes from HTTPS are blocked as mixed content, so we probe from
        the server trying HTTPS first, then HTTP. Returns {up: bool}."""
        if target == "llama":
            from urllib.parse import urlparse

            try:
                url = config.llama_host_url()
                parsed = urlparse(url)
                port = parsed.port or 8000
            except Exception:
                port = 8000
            path = "/v1/models"
        else:
            spec = targets.get(target)
            if not spec:
                return {"up": False}
            port, path = spec
        try:
            async with httpx.AsyncClient(timeout=2.0) as client:
                for scheme in ("https", "http"):
                    try:
                        r = await client.get(f"{scheme}://127.0.0.1:{port}{path}")
                        if r.status_code == 200:
                            return {"up": True}
                    except Exception:
                        pass
        except Exception:
            pass
        return {"up": False}

    @router.post("/api/proxy/bsky/{path:path}")
    async def proxy_bsky_post(
        path: str,
        body: dict = Body(default={}),
        authorization: str = Header(None),
    ):
        """Proxy Bluesky ATProto XRPC POST calls so the browser isn't blocked by CORS."""
        return await bsky_proxy("POST", path, body, auth_header=authorization)

    @router.get("/api/proxy/bsky/{path:path}")
    async def proxy_bsky_get(
        request: Request,
        path: str,
        authorization: str = Header(None),
    ):
        """Proxy Bluesky ATProto XRPC GET calls."""
        qp = dict(request.query_params) if len(request.query_params) > 0 else None
        return await bsky_proxy(
            "GET", path, query_params=qp, auth_header=authorization
        )

    @router.get("/api/bluesky-token/{conv_id}")
    async def get_bsky_token(conv_id: int):
        """Return the stored Bluesky access token for a conversation."""
        conv = await database.get_conversation(conv_id)
        if not conv:
            return JSONResponse({"error": "not found"}, status_code=404)
        token = conv.get("bsky_token")
        if not token:
            return JSONResponse({"error": "no token stored"}, status_code=404)
        return {"token": token}

    @router.put("/api/bluesky-token/{conv_id}")
    async def set_bsky_token(conv_id: int, data: dict = Body(default={})):
        """Store a Bluesky access token for a conversation."""
        token = data.get("token")
        if not token:
            return JSONResponse({"error": "no token provided"}, status_code=400)
        await database.update_conversation_fields(conv_id, bsky_token=token)
        return {"ok": True}

    @router.delete("/api/bluesky-token/{conv_id}")
    async def delete_bsky_token(conv_id: int):
        """Clear the stored Bluesky access token for a conversation."""
        await database.update_conversation_fields(conv_id, bsky_token=None)
        return {"ok": True}

    @router.get("/api/admin-status")
    async def api_admin_status():
        """Back-compat alias for the unified server-status endpoint."""
        return await api_server_status("admin")

    return router
