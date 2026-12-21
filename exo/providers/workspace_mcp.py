"""Launch configuration for Loom's permission-gated workspace tool bridge."""
from __future__ import annotations

import sys

from exo.paths import ROOT


def workspace_mcp_config(
    conv_id: int, server_port: int, *, workspace_root: str | None,
    permission_scope: str | None, agent_run_id: str | None = None,
    parent_run_id: str | None = None, client_instance_id: str | None = None,
) -> dict:
    """Attach only to a workspace with an explicit conversation/run owner.

    Native approval may trust this bridge because each operation still routes
    through Loom's lifecycle, declared-access and permission-policy checks.
    """
    if not conv_id or not workspace_root or not permission_scope:
        return {}
    script = ROOT / "exo/mcp/mcp_loom_workspace.py"
    if not script.is_file():
        raise RuntimeError("Loom workspace tool bridge is missing")
    env = {
        "LOOM_API_URL": f"http://127.0.0.1:{server_port}",
        "LOOM_PORT": str(server_port), "LOOM_CONV_ID": str(conv_id),
        "LOOM_WORKSPACE_ROOT": str(workspace_root),
        "LOOM_PERMISSION_SCOPE": str(permission_scope),
        # Empty values clear inherited parent identities in the MCP process.
        "LOOM_AGENT_RUN_ID": str(agent_run_id or ""),
        "LOOM_PARENT_RUN_ID": str(parent_run_id or ""),
        "LOOM_CLIENT_INSTANCE_ID": str(client_instance_id or ""),
    }
    return {
        "command": sys.executable, "args": [str(script)], "env": env,
        "required": True, "startup_timeout_sec": 20.0,
        "tool_timeout_sec": 1200.0, "default_tools_approval_mode": "approve",
    }
