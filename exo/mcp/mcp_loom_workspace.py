"""MCP workspace tools that route Codex actions through Loom permissions.

Codex's native shell and edit tools may run inside a host sandbox that blocks
operations before Loom can ask the user. This server provides one explicit,
workspace-scoped permission bridge for file edits, local commands, and sensitive
reads. Every mutating or sensitive operation asks Loom first.
"""

# Keep registered MCPs and helpers executable by their script paths.
if __name__ == "__main__" and not __package__:
    import sys as _sys
    from pathlib import Path as _Path
    _sys.path.insert(0, str(_Path(__file__).resolve().parents[2]))
from exo.paths import ROOT


import os
import shutil
import ssl
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path

import httpx
from mcp.server.fastmcp import FastMCP
from exo.workspace.workspace_integrity import checked_path, live_version, patch_mutations

mcp = FastMCP("loom-workspace")

_MAX_TIMEOUT_SEC = 600
_DEFAULT_OUTPUT_CHARS = 40000
_MAX_OUTPUT_CHARS = 200000


def _cfg() -> tuple[Path, str, str] | str:
    root = os.environ.get("LOOM_WORKSPACE_ROOT") or os.getcwd()
    port = os.environ.get("LOOM_PORT", "3000")
    conv_id = os.environ.get("LOOM_CONV_ID", "")
    if not conv_id:
        return "Loom conversation id missing; refusing to access workspace."
    try:
        root_path = Path(root).resolve()
    except Exception as e:
        return f"Invalid LOOM_WORKSPACE_ROOT: {e}"
    return root_path, port, conv_id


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
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE  # pqc-allow: loopback self-signed local relay
    last_error = ""
    for proto in protocols:
        url = f"{proto}://127.0.0.1:{port}{endpoint}"
        try:
            with httpx.Client(verify=False, timeout=timeout) as client:  # pqc-allow: loopback self-signed local relay
                response = client.post(url, json=payload)
                response.raise_for_status()
                return response.json() if response.content else {}
        except Exception as e:
            last_error = f"{proto}: {e}"
    raise RuntimeError(last_error)


def _ask_permission(tool_name: str, tool_input: dict) -> str | None:
    cfg = _cfg()
    if isinstance(cfg, str):
        return cfg
    _root, port, conv_id = cfg
    tool_id = f"loom-workspace-{uuid.uuid4().hex[:12]}"
    payload = {
        "loom_conv_id": conv_id,
        "tool_name": tool_name,
        "tool_id": tool_id,
        "tool_input": tool_input,
    }
    # Preserve the provider's exact run identity through the permission
    # bridge.  A conversation can have several windows and child agents; the
    # conversation id alone is not an ownership key.
    for env_name, payload_name in (
        ("LOOM_PERMISSION_SCOPE", "permission_scope"),
        ("LOOM_AGENT_RUN_ID", "agent_run_id"),
        ("LOOM_PARENT_RUN_ID", "parent_run_id"),
        ("LOOM_CLIENT_INSTANCE_ID", "client_instance_id"),
    ):
        value = os.environ.get(env_name, "").strip()
        if value:
            payload[payload_name] = value
    try:
        _post_json(port, "/api/cc-tool-start", payload, timeout=3)
    except Exception:
        pass
    try:
        response = _post_json(port, "/api/cc-permission", payload, timeout=None)
    except Exception as e:
        return f"Loom permission request failed: {e}"
    if not response.get("allow"):
        return response.get("message") or "Loom did not authorize this request; no user decision was identified."
    return None


def _limit_text(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    omitted = len(text) - limit
    return text[:limit] + f"\n\n[truncated {omitted} chars]"


def _output_limit(max_chars: int) -> int:
    try:
        return max(1000, min(int(max_chars), _MAX_OUTPUT_CHARS))
    except Exception:
        return _DEFAULT_OUTPUT_CHARS


def _write_if_current(root: Path, target: Path, expected: str | None, content: str):
    """Recheck after approval; exclusive creation and atomic publication.

    The last comparison/publication is not an OS-wide compare-and-swap against
    arbitrary third-party writers. Never advertise it as such.
    """
    target = checked_path(root, str(target))
    actual, _ = live_version(target)
    if actual != expected:
        raise ValueError("File changed while approval was pending; read it again before editing")
    target.parent.mkdir(parents=True, exist_ok=True)
    if expected is None:
        with target.open("xb") as handle:
            handle.write(content.encode("utf-8"))
        return
    temp = None
    try:
        with tempfile.NamedTemporaryFile("wb", dir=target.parent, prefix=".loom-edit-", delete=False) as handle:
            temp = Path(handle.name)
            handle.write(content.encode("utf-8"))
            handle.flush()
            os.fsync(handle.fileno())
        target = checked_path(root, str(target))
        if live_version(target)[0] != expected:
            raise ValueError("File changed before publication; read it again before editing")
        shutil.copymode(target, temp, follow_symlinks=False)
        os.replace(temp, target)
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)


@mcp.tool()
def write_file(file_path: str, content: str) -> str:
    """Create or replace a UTF-8 text file after Loom approval.

    file_path must be inside the current Loom workspace. Use this instead of
    shell redirection, apply_patch, or direct filesystem writes.
    """
    cfg = _cfg()
    if isinstance(cfg, str):
        return cfg
    root, _port, _conv_id = cfg
    try:
        target = checked_path(root, file_path)
        expected, _ = live_version(target)
    except Exception as e:
        return f"Error: {e}"

    denied = _ask_permission("Write", {"file_path": str(target), "content": content})
    if denied:
        return f"Denied: {denied}"
    try:
        _write_if_current(root, target, expected, content)
        return f"Wrote {target}"
    except Exception as e:
        return f"Error writing {target}: {e}"


@mcp.tool()
def replace_in_file(file_path: str, old_string: str, new_string: str) -> str:
    """Replace exactly one UTF-8 text occurrence after Loom approval."""
    cfg = _cfg()
    if isinstance(cfg, str):
        return cfg
    root, _port, _conv_id = cfg
    try:
        target = checked_path(root, file_path)
        expected, raw = live_version(target)
        text = raw.decode("utf-8")
    except Exception as e:
        return f"Error: {e}"
    count = text.count(old_string)
    if count != 1:
        return f"Error: expected exactly one match, found {count}"

    denied = _ask_permission(
        "Edit",
        {"file_path": str(target), "old_string": old_string, "new_string": new_string},
    )
    if denied:
        return f"Denied: {denied}"
    try:
        _write_if_current(root, target, expected, text.replace(old_string, new_string))
        return f"Updated {target}"
    except Exception as e:
        return f"Error writing {target}: {e}"


@mcp.tool()
def apply_unified_patch(patch: str) -> str:
    """Apply a unified diff after Loom approval.

    The patch must only touch files under the current Loom workspace.
    """
    cfg = _cfg()
    if isinstance(cfg, str):
        return cfg
    root, _port, _conv_id = cfg
    try:
        targets = patch_mutations(patch)
        if not targets:
            return "Error: patch has no supported file headers; no write was authorized."
        versions = {checked_path(root, mutation.path): None for mutation in targets}
        versions = {path: live_version(path)[0] for path in versions}
    except (ValueError, OSError) as exc:
        return f"Error inspecting patch targets: {exc}"
    denied = _ask_permission("apply_patch", {"command": patch})
    if denied:
        return f"Denied: {denied}"

    try:
        for path, expected in versions.items():
            path = checked_path(root, str(path))
            if live_version(path)[0] != expected:
                return "Error: patch target changed while approval was pending; read it again."
        with tempfile.NamedTemporaryFile("w", delete=False, encoding="utf-8", suffix=".patch") as f:
            f.write(patch)
            patch_path = f.name
        try:
            proc = subprocess.run(
                ["git", "apply", "--whitespace=nowarn", patch_path],
                cwd=str(root),
                text=True,
                capture_output=True,
                timeout=30,
                creationflags=0x08000000 if sys.platform == "win32" else 0,
            )
        finally:
            Path(patch_path).unlink(missing_ok=True)
    except Exception as e:
        return f"Error applying patch: {e}"
    if proc.returncode != 0:
        return f"Patch failed:\n{proc.stderr or proc.stdout}"
    return "Patch applied"


@mcp.tool()
def run_command(command: str, cwd: str = ".", timeout_sec: int = 60, max_output_chars: int = _DEFAULT_OUTPUT_CHARS) -> str:
    """Run a local shell command after Loom approval.

    The working directory must stay inside LOOM_WORKSPACE_ROOT. Use this for
    commands that need real user approval, such as git, deploy checks, package
    managers, or commands that source local environment files.
    """
    cfg = _cfg()
    if isinstance(cfg, str):
        return cfg
    root, _port, _conv_id = cfg
    try:
        workdir = _resolve_inside(root, cwd)
    except Exception as e:
        return f"Error: {e}"
    if not workdir.exists() or not workdir.is_dir():
        return f"Error: cwd is not a directory: {workdir}"

    try:
        timeout = max(1, min(int(timeout_sec), _MAX_TIMEOUT_SEC))
    except Exception:
        timeout = 60
    output_limit = _output_limit(max_output_chars)

    denied = _ask_permission(
        "Bash",
        {"command": command, "cwd": str(workdir), "timeout_sec": timeout},
    )
    if denied:
        return f"Denied: {denied}"

    if sys.platform == "win32":
        argv = [
            "powershell.exe",
            "-NoLogo",
            "-NoProfile",
            "-NonInteractive",
            "-ExecutionPolicy",
            "Bypass",
            "-Command",
            command,
        ]
    else:
        argv = ["bash", "-lc", command]

    try:
        proc = subprocess.run(
            argv,
            cwd=str(workdir),
            text=True,
            encoding="utf-8",
            errors="replace",
            capture_output=True,
            timeout=timeout,
            creationflags=0x08000000 if sys.platform == "win32" else 0,
        )
    except subprocess.TimeoutExpired as e:
        stdout = e.stdout or ""
        stderr = e.stderr or ""
        return (
            f"Command timed out after {timeout}s\n"
            f"stdout:\n{_limit_text(stdout, output_limit)}\n\n"
            f"stderr:\n{_limit_text(stderr, output_limit)}"
        )
    except Exception as e:
        return f"Error running command: {e}"

    stdout = _limit_text(proc.stdout or "", output_limit)
    stderr = _limit_text(proc.stderr or "", output_limit)
    return f"exit_code: {proc.returncode}\nstdout:\n{stdout}\n\nstderr:\n{stderr}"


@mcp.tool()
def read_text_file(file_path: str, max_chars: int = _DEFAULT_OUTPUT_CHARS, offset_chars: int = 0) -> str:
    """Read a UTF-8 text file after explicit Loom approval.

    Use this only when normal read tools are blocked or the file is sensitive.
    The path must stay inside LOOM_WORKSPACE_ROOT. offset_chars skips that many
    Unicode characters for paging; max_chars bounds the returned excerpt.
    """
    cfg = _cfg()
    if isinstance(cfg, str):
        return cfg
    root, _port, _conv_id = cfg
    try:
        target = _resolve_inside(root, file_path)
    except Exception as e:
        return f"Error: {e}"
    denied = _ask_permission("SensitiveRead", {"file_path": str(target)})
    if denied:
        return f"Denied: {denied}"

    output_limit = _output_limit(max_chars)
    try:
        if offset_chars < 0:
            return "Error: offset_chars must be nonnegative"
        if not target.exists() or not target.is_file():
            return f"Error: not a file: {target}"
        text = target.read_text(encoding="utf-8", errors="replace")
    except Exception as e:
        return f"Error reading {target}: {e}"
    return _limit_text(text[offset_chars:], output_limit)


@mcp.tool()
def describe_image(image_path: str, context: str = None) -> str:
    """Describe an image using the local vision model (Llama server).

    Use this when you need to inspect or look at an image file in the repository.
    image_path must be a path inside the current Loom workspace.
    """
    cfg = _cfg()
    if isinstance(cfg, str):
        return cfg
    root, port, _conv_id = cfg
    try:
        target = _resolve_inside(root, image_path)
    except Exception as e:
        return f"Error: {e}"

    if not target.exists() or not target.is_file():
        return f"Error: image file not found: {target}"

    payload = {
        "image_path": str(target),
        "context": context,
    }

    try:
        res = _post_json(port, "/api/local/describe-image", payload, timeout=120)
        return res.get("description") or "Failed to get image description."
    except Exception as e:
        return f"Error describing image: {e}"


if sys.platform == "win32":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")


if __name__ == "__main__":
    mcp.run(transport="stdio")
