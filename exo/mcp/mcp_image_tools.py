"""Narrow MCP image surface for harnesses without native image input.

agy's print-mode transport accepts text blocks only, so it cannot receive an
Anthropic image block. This server gives it one deliberate tool instead of a
vague `attached_files/` pointer. The actual vision call stays in Main and uses
the configured local llama-server vision model.
"""

# Keep registered MCPs and helpers executable by their script paths.
if __name__ == "__main__" and not __package__:
    import sys as _sys
    from pathlib import Path as _Path
    _sys.path.insert(0, str(_Path(__file__).resolve().parents[2]))

import os
import sys
from pathlib import Path

import httpx
from mcp.server.fastmcp import FastMCP

mcp = FastMCP("loom-image-tools")


def _cfg() -> tuple[Path, str] | str:
    root = os.environ.get("LOOM_WORKSPACE_ROOT") or os.getcwd()
    port = os.environ.get("LOOM_PORT", "3000")
    conv_id = os.environ.get("LOOM_CONV_ID", "").strip()
    if not conv_id:
        return "Loom conversation id missing; refusing to access workspace."
    try:
        return Path(root).resolve(), port
    except Exception as exc:
        return f"Invalid LOOM_WORKSPACE_ROOT: {exc}"


def _resolve_inside(root: Path, path: str | None) -> Path:
    candidate = Path(path or ".")
    if not candidate.is_absolute():
        candidate = root / candidate
    resolved = candidate.resolve()
    if resolved != root and root not in resolved.parents:
        raise ValueError(f"Refusing to access outside workspace: {path}")
    return resolved


def _post_json(port: str, endpoint: str, payload: dict, timeout: float | None = None) -> dict:
    protocols = ("http", "https")
    last_error = ""
    for proto in protocols:
        url = f"{proto}://127.0.0.1:{port}{endpoint}"
        try:
            with httpx.Client(verify=False, timeout=timeout) as client:  # pqc-allow: loopback self-signed local relay
                response = client.post(url, json=payload)
                response.raise_for_status()
                return response.json() if response.content else {}
        except Exception as exc:
            last_error = f"{proto}: {exc}"
    raise RuntimeError(last_error)


@mcp.tool()
def describe_image(image_path: str, context: str = None) -> str:
    """Describe an image with the local vision model.

    Use this before answering about an attached image. `image_path` is a path
    inside the current Loom workspace; relative paths are resolved there.
    `context` can name the detail you need, such as text transcription, UI
    layout, code, or a diagram.
    """
    cfg = _cfg()
    if isinstance(cfg, str):
        return cfg
    root, port = cfg
    try:
        target = _resolve_inside(root, image_path)
    except Exception as exc:
        return f"Error: {exc}"

    if not target.exists() or not target.is_file():
        return f"Error: image file not found: {target}"

    payload = {"image_path": str(target), "context": context}
    try:
        response = _post_json(port, "/api/local/describe-image", payload, timeout=120)
        return response.get("description") or "Failed to get image description."
    except Exception as exc:
        return f"Error describing image: {exc}"


if sys.platform == "win32":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")


if __name__ == "__main__":
    mcp.run(transport="stdio")
