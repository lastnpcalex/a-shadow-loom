import json
from pathlib import Path
import sys
import time
import socket

import pytest

from exo.extensions.managed_extensions import ExtensionError, ExtensionRegistry, load_manifest


def write_manifest(path: Path, *, extension_id="fixture.service", cwd=".", command=None, **extra):
    data = {
        "schema_version": 1,
        "id": extension_id,
        "name": "Fixture service",
        "kind": "service",
        "workspace_root": ".",
        "cwd": cwd,
        "start": {"command": command or [sys.executable, "-c", "import time; time.sleep(60)"]},
        **extra,
    }
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def test_registry_references_live_workspace_manifest_instead_of_copying_it(tmp_path):
    owner = tmp_path / "owner"
    owner.mkdir()
    manifest_path = write_manifest(owner / "exo-extension.json")
    registry = ExtensionRegistry(tmp_path / "external-state")
    registered = registry.register(manifest_path)
    assert registered["manifest_path"] == str(manifest_path.resolve())
    assert json.loads(registry.registry_path.read_text())["extensions"] == {
        "fixture.service": str(manifest_path.resolve())
    }
    data = json.loads(manifest_path.read_text())
    data["name"] = "Renamed by owner"
    manifest_path.write_text(json.dumps(data), encoding="utf-8")
    assert registry.describe("fixture.service")["name"] == "Renamed by owner"


def test_manifest_requires_array_commands_scoped_cwd_and_loopback_health(tmp_path):
    owner = tmp_path / "owner"
    owner.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    path = write_manifest(owner / "exo-extension.json", cwd=str(outside))
    with pytest.raises(ExtensionError, match="inside workspace_root"):
        load_manifest(path)
    write_manifest(path, health={"url": "https://example.com/status"})
    with pytest.raises(ExtensionError, match="loopback"):
        load_manifest(path)
    write_manifest(path, command="python service.py")
    with pytest.raises(ExtensionError, match="string array"):
        load_manifest(path)


@pytest.mark.parametrize("status,state", [(200, "healthy"), (302, "healthy"), (401, "unhealthy"),
                                          (404, "unhealthy"), (503, "unhealthy")])
def test_health_requires_success_status(tmp_path, monkeypatch, status, state):
    import httpx
    from exo.extensions import managed_extensions
    owner = tmp_path / "owner"
    owner.mkdir()
    registry = ExtensionRegistry(tmp_path / "state")
    registry.register(write_manifest(owner / "exo-extension.json", health={"url": "http://127.0.0.1:9/health"}))
    monkeypatch.setattr(managed_extensions.httpx, "get", lambda *a, **k: httpx.Response(status))
    assert registry.describe("fixture.service")["health"]["state"] == state


def test_duplicate_ids_cannot_silently_change_owner(tmp_path):
    first = tmp_path / "first"; second = tmp_path / "second"
    first.mkdir(); second.mkdir()
    registry = ExtensionRegistry(tmp_path / "state")
    registry.register(write_manifest(first / "exo-extension.json"))
    with pytest.raises(ExtensionError, match="already registered"):
        registry.register(write_manifest(second / "exo-extension.json"))


def test_process_identity_survives_registry_reconstruction_and_stop(tmp_path):
    owner = tmp_path / "owner"
    owner.mkdir()
    registry = ExtensionRegistry(tmp_path / "state")
    registry.register(write_manifest(owner / "exo-extension.json"))
    started = registry.start("fixture.service")
    assert started["pid"] and started["health"]["state"] == "running"
    rebuilt = ExtensionRegistry(tmp_path / "state")
    assert rebuilt.describe("fixture.service")["pid"] == started["pid"]
    stopped = rebuilt.stop("fixture.service")
    assert stopped["pid"] is None
    time.sleep(0.05)
    assert rebuilt.describe("fixture.service")["health"]["state"] == "stopped"


def test_owner_portal_descriptor_does_not_install_host_features(tmp_path, monkeypatch):
    """Legacy companion data must not change generic service launch behavior."""
    from exo.extensions import managed_extensions

    owner = tmp_path / "owner"
    owner.mkdir()
    (owner / "exo.portal.json").write_text("not a host configuration", encoding="utf-8")
    registry = ExtensionRegistry(tmp_path / "state")
    registry.register(write_manifest(owner / "exo-extension.json"))
    for key in ("EXO_EXTENSION_STATE_DIR", "EXO_EXTENSION_CONTROL_TOKEN"):
        monkeypatch.delenv(key, raising=False)
    original_popen = managed_extensions.subprocess.Popen
    launches = []

    def record_launch(*args, **kwargs):
        launches.append(kwargs)
        return original_popen(*args, **kwargs)

    monkeypatch.setattr(managed_extensions.subprocess, "Popen", record_launch)
    try:
        started = registry.start("fixture.service")
        assert started["pid"]
        assert "setup_path" not in started
        assert "EXO_EXTENSION_STATE_DIR" not in launches[0]["env"]
        assert "EXO_EXTENSION_CONTROL_TOKEN" not in launches[0]["env"]
        assert not (registry.root / "connections").exists()
    finally:
        registry.stop("fixture.service")


def test_dashboard_manifest_validation_and_url_only_mode(tmp_path, monkeypatch):
    import httpx
    from exo.extensions import managed_extensions

    owner = tmp_path / "owner"
    owner.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    path = owner / "exo-extension.json"

    write_manifest(path, dashboard="http://127.0.0.1:8124")
    with pytest.raises(ExtensionError, match="JSON object"):
        load_manifest(path)

    write_manifest(path, dashboard={})
    with pytest.raises(ExtensionError, match="dashboard.url is required"):
        load_manifest(path)

    write_manifest(path, dashboard={"url": "https://example.com/ui"})
    with pytest.raises(ExtensionError, match="loopback"):
        load_manifest(path)

    write_manifest(path, dashboard={"url": "http://127.0.0.1:8124", "command": "python ui.py"})
    with pytest.raises(ExtensionError, match="string array"):
        load_manifest(path)

    write_manifest(
        path,
        dashboard={
            "url": "http://127.0.0.1:8124",
            "command": [sys.executable, "-c", "pass"],
            "cwd": str(outside),
        },
    )
    with pytest.raises(ExtensionError, match="inside workspace_root"):
        load_manifest(path)

    registry = ExtensionRegistry(tmp_path / "state")
    registry.register(
        write_manifest(
            path,
            dashboard={"url": "http://127.0.0.1:8124/ui", "label": "Console"},
        )
    )
    desc = registry.describe("fixture.service")
    assert desc["dashboard_url"] == "http://127.0.0.1:8124/ui"
    assert desc["dashboard_label"] == "Console"
    assert desc["has_dashboard_process"] is False
    assert desc["dashboard"]["url"] == "http://127.0.0.1:8124/ui"
    assert desc["dashboard"]["label"] == "Console"
    assert desc["dashboard"]["has_process"] is False
    assert desc["dashboard"]["health"]["state"] == "stopped"

    monkeypatch.setattr(managed_extensions.httpx, "get", lambda *a, **k: httpx.Response(200))
    assert registry.describe("fixture.service")["dashboard"]["health"]["state"] == "healthy"


def test_dashboard_process_lifecycle_and_guards(tmp_path):
    owner = tmp_path / "owner"
    owner.mkdir()
    sub = owner / "ui"
    sub.mkdir()
    registry = ExtensionRegistry(tmp_path / "state")
    registry.register(
        write_manifest(
            owner / "exo-extension.json",
            extension_id="fixture.mcp",
            kind="mcp",
            dashboard={
                "url": "http://127.0.0.1:9/dashboard",
                "label": "MCP Dashboard",
                "command": [sys.executable, "-c", "import time; time.sleep(60)"],
                "cwd": "ui",
            },
            update={"command": [sys.executable, "-c", "print('updated')"]},
        )
    )
    started = registry.start_dashboard("fixture.mcp")
    dash_pid = started["dashboard"]["pid"]
    assert dash_pid
    assert started["pid"] is None

    rebuilt = ExtensionRegistry(tmp_path / "state")
    assert rebuilt.describe("fixture.mcp")["dashboard"]["pid"] == dash_pid

    with pytest.raises(ExtensionError, match="Stop the extension before updating"):
        rebuilt.update("fixture.mcp")
    with pytest.raises(ExtensionError, match="Stop the extension before unregistering"):
        rebuilt.unregister("fixture.mcp")

    stopped = rebuilt.stop_dashboard("fixture.mcp")
    assert stopped["dashboard"]["pid"] is None
    rebuilt.unregister("fixture.mcp")


def test_occupied_port_is_reported_and_launch_refused(tmp_path, monkeypatch):
    from exo.extensions import managed_extensions

    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        port = listener.getsockname()[1]
        registry = ExtensionRegistry(tmp_path / "state")
        path = write_manifest(tmp_path / "exo-extension.json", health={"url": f"http://127.0.0.1:{port}/"})
        monkeypatch.setattr(managed_extensions.httpx, "get", lambda *a, **k: __import__("httpx").Response(200))
        item = registry.register(path)
        # A different process answering HTTP does not establish ownership.
        assert item["health"]["state"] == "healthy"
        assert not item["port_verification"]["ok"]
        assert registry.inspect_ports([port])["available_ports"] == []
        monkeypatch.setattr(registry, "_spawn_process", lambda *a, **k: pytest.fail("must not launch"))
        with pytest.raises(ExtensionError, match="port conflict"):
            registry.start("fixture.service")


def test_stopped_claim_and_live_manifest_edit(tmp_path):
    registry = ExtensionRegistry(tmp_path / "state")
    first = tmp_path / "first.json"
    second = tmp_path / "second.json"
    registry.register(write_manifest(first, extension_id="first.service", start={"command": [sys.executable], "ports": [19431]}))
    registry.register(write_manifest(second, extension_id="second.service", start={"command": [sys.executable], "ports": [19431]}))
    verification = registry.describe("second.service")["port_verification"]
    assert not verification["ok"]
    assert verification["conflicts"][0]["other_claims"] == [{"extension_id": "first.service", "component": "main"}]
    assert 19431 not in registry.inspect_ports([19431])["available_ports"]
    write_manifest(second, extension_id="second.service")
    assert registry.describe("second.service")["port_verification"]["ok"]


@pytest.mark.parametrize("value", [[True], [0], [65536], ["8123"], "8123"])
def test_invalid_port_declarations(tmp_path, value):
    path = write_manifest(tmp_path / "exo-extension.json", start={"command": [sys.executable], "ports": value})
    with pytest.raises(ExtensionError, match="TCP ports"):
        load_manifest(path)


def test_dashboard_ports_are_independent_and_internal_overlap_is_rejected(tmp_path):
    path = write_manifest(tmp_path / "exo-extension.json",
                          health={"url": "http://localhost:19432/"},
                          dashboard={"url": "http://localhost:19432/", "command": [sys.executable]})
    registry = ExtensionRegistry(tmp_path / "state")
    item = registry.register(path)
    assert item["port_verification"]["conflicts"][0]["internal_conflict"]
    with pytest.raises(ExtensionError, match="port conflict"):
        registry.start_dashboard("fixture.service")


def test_available_port_and_bounded_probe(tmp_path):
    registry = ExtensionRegistry(tmp_path / "state")
    with socket.socket() as probe:
        probe.bind(("0.0.0.0", 0))
        port = probe.getsockname()[1]
    assert registry.inspect_ports([port])["available_ports"] == [port]
    with pytest.raises(ExtensionError, match="128"):
        registry.inspect_ports(list(range(10000, 10129)))
    assert not registry.root.exists()


def test_owned_listener_is_not_a_conflict(tmp_path):
    import os
    import psutil

    registry = ExtensionRegistry(tmp_path / "state")
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        port = listener.getsockname()[1]
        registry.register(write_manifest(tmp_path / "exo-extension.json", start={"command": [sys.executable], "ports": [port]}))
        registry._save_identity("fixture.service", psutil.Process(os.getpid()))
        assert registry.describe("fixture.service")["port_verification"]["ok"]


async def test_shared_mcp_exposes_read_only_port_inspection(tmp_path, monkeypatch):
    from exo.extensions import managed_extensions
    from exo.mcp import mcp_loom_agents

    registry = ExtensionRegistry(tmp_path / "state")
    monkeypatch.setattr(managed_extensions, "ExtensionRegistry", lambda: registry)
    names = {tool.name for tool in await mcp_loom_agents.mcp.list_tools()}
    assert "inspect_extension_ports" in names
    report = json.loads(mcp_loom_agents.inspect_extension_ports([]))
    assert report == {"ports": [], "available_ports": [], "registry_errors": [], "point_in_time": True}
    assert "error" in json.loads(mcp_loom_agents.inspect_extension_ports([0]))
    assert not registry.root.exists()


def test_ipv6_listener_is_not_suggested(tmp_path):
    try:
        listener = socket.socket(socket.AF_INET6, socket.SOCK_STREAM)
        listener.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
        listener.bind(("::1", 0))
    except OSError:
        pytest.skip("IPv6 loopback unavailable")
    with listener:
        listener.listen()
        port = listener.getsockname()[1]
        registry = ExtensionRegistry(tmp_path / "state")
        assert not registry.inspect_ports([port])["available_ports"]


def test_missing_registered_manifest_prevents_incomplete_suggestions(tmp_path):
    registry = ExtensionRegistry(tmp_path / "state")
    path = write_manifest(tmp_path / "exo-extension.json")
    registry.register(path)
    # Simulate the owning workspace becoming unavailable without deleting data.
    registry._write(registry.registry_path, {"extensions": {"fixture.service": str(tmp_path / "missing.json")}})
    report = registry.inspect_ports([19433])
    assert report["registry_errors"]
    assert not report["available_ports"]

