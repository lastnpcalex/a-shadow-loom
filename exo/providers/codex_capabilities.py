"""Bounded, thread-scoped advertisement check for Codex's required reader.

This checks native MCP inventory before turn/start. Advertisement is not tool
execution, permission approval, or proof that a model will choose the tool.
"""
from __future__ import annotations

import asyncio

WORKSPACE_READER_TIMEOUT = 20.0
_MAX_PAGES = 8
_SERVER = "loom-workspace"
_READER = "read_text_file"


async def workspace_reader_inventory(request, thread_id: str, configured_servers: list[str]) -> dict:
    report = {
        "type": "tool_capabilities", "status": "unavailable",
        "source": "codex_mcpServerStatus_list", "thread_id": thread_id,
        "configured_servers": sorted(configured_servers),
        "required_tools": {_SERVER: [_READER]}, "advertised_tools": {},
        "execution_verified": False, "reason": "inventory_unavailable",
    }

    async def discover():
        while True:
            cursor, seen = None, set()
            target = None
            for _ in range(_MAX_PAGES):
                params = {"threadId": thread_id, "serverName": _SERVER,
                          "detail": "toolsAndAuthOnly", "limit": 100}
                if cursor is not None:
                    params["cursor"] = cursor
                response = await request("mcpServerStatus/list", params)
                result = response.get("result") if isinstance(response, dict) and not response.get("error") else None
                if not isinstance(result, dict) or not isinstance(result.get("data"), list):
                    report["reason"] = "invalid_inventory"
                    return
                for row in result["data"]:
                    if isinstance(row, dict) and row.get("name") == _SERVER:
                        if target is not None:
                            report["reason"] = "ambiguous_inventory"
                            return
                        target = row
                cursor = result.get("nextCursor")
                if cursor is None:
                    break
                if not isinstance(cursor, str) or not cursor or cursor in seen:
                    report["reason"] = "invalid_pagination"
                    return
                seen.add(cursor)
            else:
                report["reason"] = "inventory_page_limit"
                return
            if target is None:
                report["reason"] = "server_missing"
                return
            runtime = target.get("runtimeStatus")
            # Current installed schemas expose the thread's connection state.
            # Do not turn a global cached catalog into a readiness claim.
            if runtime in {"notStarted", "starting"}:
                await asyncio.sleep(0.1)
                continue
            if runtime != "connected" or target.get("toolsError"):
                report["reason"] = "server_not_connected" if runtime != "connected" else "tool_discovery_failed"
                return
            tools = target.get("tools")
            if not isinstance(tools, dict):
                report["reason"] = "invalid_inventory"
                return
            names = sorted({tool["name"] for tool in tools.values()
                            if isinstance(tool, dict) and isinstance(tool.get("name"), str)})
            # Only the required surface is returned; schemas, descriptions,
            # resource paths and provider diagnostics are not persisted here.
            report["advertised_tools"] = {_SERVER: [name for name in names if name == _READER]}
            if _READER not in names:
                report["reason"] = "reader_missing"
                return
            report.update(status="advertised", reason="")
            return

    try:
        async with asyncio.timeout(WORKSPACE_READER_TIMEOUT):
            await discover()
    except TimeoutError:
        report["reason"] = "inventory_timeout"
    except Exception:
        # Config or transport errors may contain private paths/credentials.
        # Keep diagnostics in their existing provider channel, not this report.
        report["reason"] = "inventory_unavailable"
    return report
