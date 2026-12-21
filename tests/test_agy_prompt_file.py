"""agy oversize prompts: one file per launch, stale leftovers swept."""

import json
import os
import time

from exo.providers import gemini_client


def test_sweep_removes_only_day_old_prompt_files(tmp_path):
    now = time.time()
    old = tmp_path / "loom_prompt_7_aaaaaaaaaaaa.md"
    fresh = tmp_path / "loom_prompt_7_bbbbbbbbbbbb.md"
    legacy = tmp_path / "loom_prompt_7.md"
    other = tmp_path / "mcp_config.json"
    for path in (old, fresh, legacy, other):
        path.write_text("x", encoding="utf-8")
    two_days_ago = now - 2 * 24 * 60 * 60
    for path in (old, legacy, other):
        os.utime(path, (two_days_ago, two_days_ago))

    gemini_client._sweep_stale_prompt_files(tmp_path, now=now)

    assert not old.exists() and not legacy.exists()
    assert fresh.exists()  # a running turn's file is never removed
    assert other.exists()  # only prompt files are touched


def test_prompt_file_name_is_unique_per_launch():
    """ACP sends prompts via stdin JSON-RPC rather than a shared per-conv temp file."""
    source = open(gemini_client.__file__, encoding="utf-8").read()
    assert 'f"loom_prompt_{conv_id}.md"' not in source
    oversize = "X" * 60000
    blocks = gemini_client._agy_prompt_blocks(oversize)
    assert blocks == [{"type": "text", "text": oversize}]


def test_run_gemini_does_not_shadow_module_imports():
    """A function-level `import uuid` makes uuid local to the whole function,
    so the prompt-file path raised UnboundLocalError unless a fork ran first."""
    import symtable
    source = open(gemini_client.__file__, encoding="utf-8").read()
    table = symtable.symtable(source, gemini_client.__file__, "exec")
    run = next(child for child in table.get_children() if child.get_name() == "run_gemini")
    fork = next(child for child in table.get_children() if child.get_name() == "_fork_agy_session_sync")
    assert "uuid" in fork.get_identifiers()
    for tbl in (run, fork):
        for name in ("uuid", "time", "shutil", "sqlite3"):
            if name in tbl.get_identifiers():
                assert not tbl.lookup(name).is_local(), f"{name} is shadowed inside {tbl.get_name()}"


def test_agy_config_exposes_local_image_tool(tmp_path, monkeypatch):
    from exo.providers import gemini_client

    monkeypatch.setattr(gemini_client, "_ensure_hook_trusted", lambda *a, **k: None)
    monkeypatch.setattr(gemini_client, "_agy_workspace_root", lambda path: path)
    monkeypatch.setattr("exo.providers.codex_client._agent_control_mcp_config", lambda *a, **k: {})

    class _Registry:
        def mcp_servers(self, **kwargs):
            return {}

    monkeypatch.setattr("exo.extensions.managed_extensions.ExtensionRegistry", lambda: _Registry())
    gemini_client._configure_permission_hook(str(tmp_path), server_port=3000, conv_id=7)

    config = json.loads((tmp_path / ".agents" / "mcp_config.json").read_text(encoding="utf-8"))
    entry = config["mcpServers"]["loom-image-tools"]
    assert entry["args"][0].endswith("mcp_image_tools.py")
    assert entry["env"]["LOOM_WORKSPACE_ROOT"] == str(tmp_path)
    assert entry["env"]["LOOM_CONV_ID"] == "7"
    assert entry["env"]["LOOM_API_URL"].endswith(":3000")


def test_image_tool_resolves_workspace_and_calls_api(tmp_path, monkeypatch):
    from exo.mcp import mcp_image_tools

    monkeypatch.setenv("LOOM_WORKSPACE_ROOT", str(tmp_path))
    monkeypatch.setenv("LOOM_PORT", "3000")
    monkeypatch.setenv("LOOM_CONV_ID", "7")
    image = tmp_path / "pic.png"
    image.write_bytes(b"fixture")

    seen = {}

    def fake_post(port, endpoint, payload, timeout=None):
        seen.update({"port": port, "endpoint": endpoint, **payload})
        return {"description": "a red square"}

    monkeypatch.setattr(mcp_image_tools, "_post_json", fake_post)
    assert mcp_image_tools.describe_image("pic.png") == "a red square"
    assert seen["endpoint"] == "/api/local/describe-image"
    assert seen["image_path"] == str(image.resolve())
