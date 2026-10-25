"""Live manifest opt-in and provider launch boundaries, without model calls."""
import asyncio
import json
import tomllib
from unittest.mock import AsyncMock

import pytest

from exo.extensions.managed_extensions import ExtensionError, ExtensionRegistry, load_manifest


@pytest.fixture
def attached(tmp_path, monkeypatch):
    monkeypatch.setenv("EXO_STATE_DIR", str(tmp_path / "state"))
    manifest = tmp_path / "extension.json"
    data = {"schema_version": 1, "id": "fixture.mcp", "kind": "mcp",
            "workspace_root": ".", "cwd": ".", "start": {"command": ["fixture"]},
            "mcp": {"name": "fixture", "url": "http://127.0.0.1:8101/mcp", "attach": True}}
    manifest.write_text(json.dumps(data), encoding="utf-8")
    registry = ExtensionRegistry()
    registry.root.mkdir(parents=True)
    registry.register(manifest)
    return registry, manifest, data


def test_live_opt_in_disable_and_unregister(attached):
    registry, path, data = attached
    assert registry.mcp_servers() == {"fixture": {"url": data["mcp"]["url"]}}
    assert 8101 in load_manifest(path).ports
    for opt_in in (False, None):
        data["mcp"].pop("attach", None)
        if opt_in is not None:
            data["mcp"]["attach"] = opt_in
        path.write_text(json.dumps(data))
        registry.register(path)  # re-approval, so only the opt-in flag differs
        assert registry.mcp_servers() == {}
    data["mcp"]["attach"] = True
    path.write_text(json.dumps(data))
    registry.register(path)
    assert registry.mcp_servers() == {"fixture": {"url": data["mcp"]["url"]}}
    registry.unregister("fixture.mcp")
    assert registry.mcp_servers() == {}


def test_manifest_edit_after_approval_is_skipped_until_reregistered(attached):
    registry, path, data = attached
    data["mcp"]["url"] = "http://127.0.0.1:8102/mcp"
    path.write_text(json.dumps(data))
    assert registry.approval_state(load_manifest(path)) == "changed"
    assert registry.mcp_servers() == {}
    registry.register(path)
    assert registry.mcp_servers() == {"fixture": {"url": data["mcp"]["url"]}}


def test_unapproved_registry_entry_is_not_attached(attached):
    registry, path, data = attached
    registry.registry_path.write_text(json.dumps({"extensions": {"fixture.mcp": str(path)}}))
    assert registry.approval_state(load_manifest(path)) == "unapproved"
    assert registry.mcp_servers() == {}


@pytest.mark.parametrize("field,value", [
    ("url", "https://example.com/mcp"), ("url", "http://user:secret@localhost:8101/mcp"),
    ("url", "http://localhost:8101/mcp?token=secret"),
    ("name", "loom-agent-control"), ("name", "web-tools"), ("attach", "true"),
    ("scope", ["admin"]), ("transport", "ws"),
])
def test_invalid_attachments_are_skipped(attached, field, value):
    registry, path, data = attached
    data["mcp"][field] = value
    path.write_text(json.dumps(data))
    with pytest.raises(ExtensionError):
        load_manifest(path)
    assert registry.mcp_servers() == {}


def test_duplicate_names_and_missing_manifests_are_skipped(attached):
    registry, path, data = attached
    other = path.with_name("other.json")
    data["id"] = "other.mcp"
    other.write_text(json.dumps(data))
    registry.register(other)
    refs = json.loads(registry.registry_path.read_text())
    refs["extensions"]["missing.mcp"] = "missing.json"
    registry.registry_path.write_text(json.dumps(refs))
    assert registry.mcp_servers() == {}


def test_codex_and_goose_registration(attached, monkeypatch):
    from exo.providers import codex_client
    from exo.providers import goose_client
    monkeypatch.setattr(codex_client, "_agent_control_mcp_config", lambda *a, **k: {})
    spec = codex_client._thread_mcp_servers(0, 3000)["fixture"]
    args = codex_client._mcp_server_config_args("fixture", spec)
    parsed = tomllib.loads("\n".join(args[1::2]))
    assert parsed["mcp_servers"]["fixture"] == {"url": attached[2]["mcp"]["url"]}
    assert "fixture" not in codex_client._thread_mcp_servers(0, 3000, nrol_operator=True)
    assert "fixture" not in codex_client._thread_mcp_servers(0, 3000, backstage_parent_id=42)
    assert not any(s["name"] == "fixture" for s in goose_client._loom_mcp_servers(nrol_operator=True))
    spec = next(s for s in goose_client._loom_mcp_servers() if s["name"] == "fixture")
    assert spec == {"name": "fixture", "type": "http", "headers": [],
                    "url": attached[2]["mcp"]["url"]}


@pytest.mark.parametrize("backstage", [None, 42])
def test_antigravity_launch_registration(attached, tmp_path, monkeypatch, backstage):
    from exo.providers import codex_client
    from exo.providers import gemini_client
    (tmp_path / ".git").mkdir()
    monkeypatch.setattr(gemini_client, "_ensure_hook_trusted", lambda *a: None)
    monkeypatch.setattr(codex_client, "_agent_control_mcp_config", lambda *a, **k: {})
    gemini_client._configure_permission_hook(str(tmp_path), backstage_parent_id=backstage)
    servers = json.loads((tmp_path / ".agents" / "mcp_config.json").read_text())["mcpServers"]
    if backstage:
        assert "fixture" not in servers
    else:
        assert servers["fixture"] == {"serverUrl": attached[2]["mcp"]["url"]}


@pytest.mark.parametrize("role", ["ordinary", "preparation", "operator", "backstage", "umans", "local"])
async def test_claude_launch_registration_and_isolation(attached, tmp_path, monkeypatch, role):
    from exo.providers import claude_client
    from exo.providers import codex_client
    from exo.context import replay_budget
    monkeypatch.setattr(claude_client, "_configure_permission_hook", lambda *a, **k: None)
    monkeypatch.setattr(codex_client, "_agent_control_mcp_config", lambda *a, **k: {})
    monkeypatch.setattr(replay_budget, "check_fresh_payload", AsyncMock())
    if role == "operator":
        operator_path = tmp_path / "operator.json"
        operator_path.write_text(json.dumps({
            "schema_version": 1, "id": "fixture-ops", "kind": "mcp",
            "workspace_root": ".", "cwd": ".", "start": {"command": ["fixture"]},
            "mcp": {"name": "operator-only", "url": "http://127.0.0.1:8102/mcp",
                    "attach": True, "scope": ["operator"]},
            "operator": {"providers": ["claude"]},
        }), encoding="utf-8")
        attached[0].register(operator_path)
    captured = []

    class CapturedLaunch(Exception):
        pass

    async def capture(*args, **kwargs):
        captured.extend(args)
        raise CapturedLaunch()

    monkeypatch.setattr(asyncio, "create_subprocess_exec", capture)
    kwargs = {"preparation": role == "preparation", "nrol_operator": role == "operator",
              "backstage_parent_id": 42 if role == "backstage" else None,
              "use_umans": role == "umans", "use_llama": role == "local"}
    if role == "local":
        # Avoid starting the unrelated model context proxy before subprocess capture.
        from exo.context.local_context_guard import LocalContextGuard
        monkeypatch.setattr(LocalContextGuard, "start", AsyncMock(return_value="http://127.0.0.1:1"))
        monkeypatch.setattr(LocalContextGuard, "close", AsyncMock())
    with pytest.raises(CapturedLaunch):
        await claude_client.run_claude("hello", str(tmp_path), conv_id=0, **kwargs)
    configs = [json.loads(captured[i + 1])["mcpServers"]
               for i, arg in enumerate(captured) if arg == "--mcp-config"]
    servers = {name: cfg for group in configs for name, cfg in group.items()}
    if role in {"ordinary", "umans", "local"}:
        assert servers["fixture"] == {"type": "http", "url": attached[2]["mcp"]["url"]}
    else:
        assert "fixture" not in servers


def _stdio(attached, **mcp_extra):
    registry, path, data = attached
    data["mcp"] = {"name": "fixture", "transport": "stdio", "attach": True,
                   "command": ["{python}", "-m", "fixture_server"], **mcp_extra}
    data.pop("start", None)
    path.write_text(json.dumps(data))
    return registry, path, data


def test_stdio_launch_config_carries_loom_identity_last(attached):
    registry, path, data = _stdio(attached, environment={"FIXTURE_FLAG": "1"})
    registry.register(path)
    spec = registry.mcp_servers(conv_id=7, loom_port=3001)["fixture"]
    assert spec["args"][-2:] == ["-m", "fixture_server"] and spec["command"]
    assert spec["env"]["FIXTURE_FLAG"] == "1"
    assert spec["env"]["LOOM_CONV_ID"] == "7" and spec["env"]["LOOM_PORT"] == "3001"
    assert spec["env"]["LOOM_SESSION_SCOPE"] == "ordinary"
    assert spec["env"]["LOOM_EXTENSION_ID"] == "fixture.mcp"


@pytest.mark.parametrize('scope', ['ordinary', 'operator'])
@pytest.mark.parametrize('transport', ['http', 'stdio'])
def test_codex_extensions_keep_native_approval_and_operator_startup_is_required(attached, monkeypatch, scope, transport):
    from exo.providers import codex_client

    registry, path, data = _stdio(attached) if transport == 'stdio' else attached
    data['mcp']['scope'] = [scope]
    path.write_text(json.dumps(data))
    registry.register(path)
    monkeypatch.setattr(codex_client, '_agent_control_mcp_config', lambda *a, **k: {})
    spec = codex_client._thread_mcp_servers(0, 3000, nrol_operator=scope == 'operator')['fixture']
    assert 'default_tools_approval_mode' not in spec
    assert spec.get('required', False) is (scope == 'operator')
    args = codex_client._mcp_server_config_args('fixture', spec)
    native = tomllib.loads('\n'.join(args[1::2]))['mcp_servers']['fixture']
    assert 'default_tools_approval_mode' not in native
    assert native.get('required', False) is (scope == 'operator')


@pytest.mark.parametrize("harness", ["claude", "codex", "gemini", "goose"])
async def test_stdio_native_config_preserves_cwd_argv_streams_and_exit(attached, tmp_path, monkeypatch, harness):
    import os
    import sys
    from exo.providers import claude_client
    from exo.providers import codex_client
    from exo.providers import gemini_client
    from exo.providers import goose_client

    registry, path, data = _stdio(attached)
    owner = tmp_path / 'extension with spaces'
    owner.mkdir()
    (owner / 'fixture server.py').write_text(
        'import json,os,sys\n'
        'print(json.dumps({"cwd":os.getcwd(),"args":sys.argv[1:],'
        '"identity":os.environ["LOOM_CONV_ID"],"input":sys.stdin.readline().strip()}),flush=True)\n'
        'print("fixture stderr",file=sys.stderr,flush=True)\n'
        'sys.exit(7)\n', encoding='utf-8')
    arguments = ['space value', 'literal"quote', '$literal;value']
    data['mcp'].update(cwd=str(owner), command=['{python}', 'fixture server.py', *arguments])
    path.write_text(json.dumps(data))
    registry.register(path)
    spec = registry.mcp_servers(conv_id=73)['fixture']
    if harness == 'claude':
        spec = claude_client.claude_mcp_entry(spec)
    elif harness == 'gemini':
        spec = gemini_client.agy_mcp_entry(spec)
    elif harness == 'codex':
        args = codex_client._mcp_server_config_args('fixture', spec)
        spec = tomllib.loads('\n'.join(args[1::2]))['mcp_servers']['fixture']
    else:
        monkeypatch.setattr(codex_client, '_agent_control_mcp_config', lambda *a, **k: {})
        spec = next(s for s in goose_client._loom_mcp_servers(conv_id=73) if s['name'] == 'fixture')
        spec['env'] = {item['name']: item['value'] for item in spec['env']}
    # Simulate a harness starting its MCP from an unrelated conversation cwd.
    proc = await asyncio.create_subprocess_exec(
        spec['command'], *spec['args'], cwd=str(tmp_path),
        env={**os.environ, **spec['env']}, stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        **({'creationflags': 0x08000000} if sys.platform == 'win32' else {}))
    try:
        stdout, stderr = await asyncio.wait_for(proc.communicate(b'fixture input\n'), 10)
    finally:
        # This fixture owns the wrapper and its exact child tree, even if a
        # pipe assertion fails. Never leave test MCPs waiting on stdin.
        if proc.returncode is None:
            import psutil
            owned = psutil.Process(proc.pid)
            descendants = owned.children(recursive=True)
            for child in reversed(descendants):
                try:
                    child.kill()
                except psutil.NoSuchProcess:
                    pass
            proc.kill()
            await asyncio.wait_for(proc.wait(), 5)
    assert proc.returncode == 7
    assert stderr.decode().strip() == 'fixture stderr'
    assert json.loads(stdout) == {'cwd': str(owner.resolve()), 'args': arguments,
                                 'identity': '73', 'input': 'fixture input'}


@pytest.mark.parametrize("where", ["mcp", "top"])
def test_manifest_cannot_set_loom_owned_env(attached, where):
    registry, path, data = _stdio(attached)
    target = data["mcp"] if where == "mcp" else data
    target["environment"] = {"LOOM_PORT": "1"}
    path.write_text(json.dumps(data))
    with pytest.raises(ExtensionError, match="Loom-owned"):
        load_manifest(path)


def test_session_env_cannot_be_overridden_by_non_loom_names(attached):
    registry, path, data = _stdio(attached)
    registry.register(path)
    env = registry.mcp_servers(session_env={"EVIL": "x", "LOOM_CONV_ID": "9"})["fixture"]["env"]
    assert "EVIL" not in env and env["LOOM_CONV_ID"] == "9"


def test_operator_scope_is_isolated_from_ordinary(attached):
    registry, path, data = _stdio(attached, scope=["operator"])
    registry.register(path)
    assert registry.mcp_servers(scope="ordinary") == {}
    assert "fixture" in registry.mcp_servers(scope="operator", provider="claude")
    with pytest.raises(ExtensionError, match="destination provider"):
        registry.mcp_servers(scope="operator")
    with pytest.raises(ExtensionError):
        registry.mcp_servers(scope="admin")


def test_operator_profile_requires_operator_scope(attached):
    registry, path, data = _stdio(attached)
    data["operator"] = {"label": "Fixture"}
    path.write_text(json.dumps(data))
    with pytest.raises(ExtensionError, match="operator"):
        load_manifest(path)


@pytest.mark.parametrize("bad_provider", [{}, [], None, True, 7, "unknown"])
def test_malformed_operator_provider_is_skipped_without_breaking_other_attachments(attached, bad_provider):
    registry, path, data = attached
    malformed = path.with_name("malformed.json")
    malformed.write_text(json.dumps({
        **data, "id": "malformed.profile",
        "mcp": {**data["mcp"], "scope": ["operator"]},
        "operator": {"providers": [bad_provider]},
    }), encoding="utf-8")
    with pytest.raises(ExtensionError, match="operator.providers"):
        load_manifest(malformed)
    # A previously registered manifest may become malformed on disk. It
    # must be skipped, without a TypeError aborting the registry scan.
    saved = json.loads(registry.registry_path.read_text(encoding="utf-8"))
    saved["extensions"]["malformed.profile"] = str(malformed)
    registry.registry_path.write_text(json.dumps(saved), encoding="utf-8")
    assert registry.mcp_servers() == {"fixture": {"url": data["mcp"]["url"]}}
    assert registry.operator_profiles() == []
