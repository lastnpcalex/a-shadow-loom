"""Shared fixtures for Loom test suite."""

import os
import asyncio
import tempfile
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
import httpx

from exo.core import database as db

# The loopback/Tailscale gate and paired-browser requirement are exercised by
# tests/test_loom_auth.py; everywhere else test clients act as the paired user.
# setdefault so a subprocess server inherits the same choice.
os.environ.setdefault("LOOM_AUTH", "off")
os.environ.setdefault("LOOM_NETWORK_GATE", "off")

# database.DB_PATH starts as config.json's db_path, i.e. the LIVE database.
# Point it at a throwaway file before any test runs, so code that reaches the
# database outside the per-test fixture (a leaked task, a background thread,
# a fixture teardown race) can never open or lock the real one.
_LIVE_DB_PATH = str(db.DB_PATH)
_LIVE_HOST_PORTS = {3000, 3002, int(os.environ.get('LOOM_PORT') or 3000),
                    int(os.environ.get('ADMIN_PORT') or 3002)}
_GUARD_DB_DIR = Path(tempfile.gettempdir()) / "loom-pytest-guard"
_GUARD_DB_DIR.mkdir(parents=True, exist_ok=True)
db.DB_PATH = str(_GUARD_DB_DIR / f"outside-fixture-{os.getpid()}.db")


@pytest.fixture(autouse=True)
def protect_live_host_http(monkeypatch):
    """A forgotten transport mock must fail before reaching the host servers."""
    async_send, sync_send = httpx.AsyncClient.send, httpx.Client.send

    def check(client, request):
        # ASGI and mock transports are in-process fixtures even when their
        # synthetic URL intentionally uses a production-looking hostname.
        if isinstance(client._transport, (httpx.ASGITransport, httpx.MockTransport)):
            return
        if request.url.host in {'localhost', '127.0.0.1', '::1'} and request.url.port in _LIVE_HOST_PORTS:
            raise AssertionError('test attempted network access to an active Loom host port')

    async def guarded_async_send(client, request, *args, **kwargs):
        check(client, request)
        return await async_send(client, request, *args, **kwargs)

    def guarded_sync_send(client, request, *args, **kwargs):
        check(client, request)
        return sync_send(client, request, *args, **kwargs)

    monkeypatch.setattr(httpx.AsyncClient, 'send', guarded_async_send)
    monkeypatch.setattr(httpx.Client, 'send', guarded_sync_send)


@pytest.fixture(autouse=True)
def isolated_runtime_locks(monkeypatch):
    # Pytest creates a new event loop per case. A contended asyncio.Lock keeps
    # its owning loop; production's process-wide locks cannot cross those
    # isolated server lifetimes. Keep the real locking behavior within a case.
    import server
    for name in ('_generation_admission_lock', '_queued_generation_dispatch_lock',
                 '_ALL_ENGINES_REFRESH_LOCK'):
        monkeypatch.setattr(server, name, asyncio.Lock())


def pytest_configure(config):
    # pytest's default basetemp root (%TEMP%/pytest-of-<user>) can be created
    # with an unreadable owner SID on Windows (e.g. by a sandboxed run); once
    # that happens every tmp_path fixture dies in PermissionError after a long
    # retry loop. Redirect to a private root unless the caller passed one.
    # Outside the repo on purpose: a OneDrive-synced basetemp invites sync
    # locks on test SQLite files.
    if config.option.basetemp is None:
        # pytest clears an explicit basetemp on startup. A shared fixed name
        # lets concurrent agents delete each other's still-open SQLite files.
        base = Path(tempfile.mkdtemp(prefix=f"loom-pytest-{os.getpid()}-"))
        try:
            base.mkdir(parents=True, exist_ok=True)
            # Try creating a temporary test file in it to verify write permissions
            test_file = base / ".pytest_write_test"
            test_file.write_text("ok", encoding="utf-8")
            test_file.unlink()
        except OSError:
            import getpass
            username = getpass.getuser()
            base = Path(tempfile.mkdtemp(prefix=f"loom-pytest-{username}-{os.getpid()}-"))
        config.option.basetemp = base

    # Register the live-Dream marker used by the Phase 0.5 tool-call probe.
    config.addinivalue_line(
        "markers", "live_dream: requires the live Dream sidecar at :8787"
    )


@pytest.fixture(autouse=True)
async def tmp_database(tmp_path):
    """Override DB_PATH to a temp file for every test, run migrations, clean up after."""
    db_file = str(tmp_path / "test_loom.db")
    original = db.DB_PATH
    assert Path(original).resolve() != Path(_LIVE_DB_PATH).resolve(), "tests must never use the live DB"
    db.DB_PATH = db_file
    await db.init_db()
    yield db_file
    await db.close_db()
    db.DB_PATH = original


@pytest.fixture(autouse=True)
def default_permission_policy(monkeypatch, tmp_path):
    """Tests assert Loom's shipped permission default, not this machine's choice.

    config.json is user-editable and may set default_permission_profile (e.g.
    trust_review); new conversations inherit it, so tests must not see it.
    Tests that exercise the setting still monkeypatch it explicitly.
    """
    from exo.core import config as config_module
    from exo.core.config import Config, config
    monkeypatch.setattr(config, "default_permission_profile",
                        Config.__dataclass_fields__["default_permission_profile"].default)
    # /api/config reloads from disk during browser startup. Keep both reads
    # and saves off the operator's config.json, including after hot reload.
    fixture_config = tmp_path / 'fixture-config.json'
    fixture_config.write_text('{"default_permission_profile":"trusted"}', encoding='utf-8')
    monkeypatch.setattr(config_module, 'config_path', lambda: str(fixture_config))


@pytest.fixture(autouse=True)
def isolated_admin_route_tests(request, monkeypatch, tmp_path):
    """Old Admin route fixtures are HTTP-only and have no browser login.

    Keep their existing network/origin gate while testing route behavior.
    The real new Admin gate is exercised in test_admin_auth/test_loom_auth,
    including actual Chromium enrollment, Tailscale login and WS revocation.
    """
    name = Path(str(request.node.fspath)).name
    if (name.startswith('test_admin_') and name != 'test_admin_auth.py') or name == 'test_openrouter_admin_and_dream_gating.py':
        from exo.web import admin_auth
        from exo.web import loom_auth
        monkeypatch.setenv('EXO_STATE_DIR', str(tmp_path / 'admin-fixture-state'))
        async def fixture_gate(self, scope, receive, send):
            await loom_auth.LoomAccessMiddleware(self.app)(scope, receive, send)
        monkeypatch.setattr(admin_auth.AdminGate, '__call__', fixture_gate)


@pytest.fixture
def isolate_model_discovery(monkeypatch):
    """Opt-in controlled probes for browser fixtures; native fixtures opt out."""
    def install():
        import server
        from exo.providers import llama_client
        from exo.providers import dream_client
        from exo.providers import provider_usage

        async def health():
            return {
                "status": "mock", "models": [], "model_meta": {},
                "model_name_map": {}, "local_models": [],
                "model_available": False, "mock_mode": True,
            }

        monkeypatch.setattr(server, "health_check", health)
        monkeypatch.setattr(llama_client, "health_check", health)
        monkeypatch.setattr(dream_client, "health", AsyncMock(return_value=None))
        monkeypatch.setattr(provider_usage.monitor, "snapshot", AsyncMock(return_value={"providers": []}))

    return install


@pytest.fixture
async def client():
    """Async HTTP test client using httpx + ASGITransport.

    Mocks local_summary.preload so we never load Gemma in tests.
    Mocks llama health_check to avoid real network calls.
    """
    with patch('exo.roleplay.local_summary.preload', new_callable=AsyncMock) as mock_preload, \
         patch("server.local_summary.preload", new_callable=AsyncMock):
        from server import app
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as ac:
            yield ac


@pytest.fixture
def mock_llama():
    """Patch llama_client functions to avoid real network calls."""
    health_result = {
        "status": "ok",
        "models": ["Qwen3.6-27B-NVFP4.gguf"],
        "target_model": "Qwen3.6-27B-NVFP4.gguf",
        "model_available": True,
        "mock_mode": False,
    }

    async def fake_stream(*args, **kwargs):
        for token in ["Hello", " from", " mock", " Llama", "!"]:
            yield token

    with patch("server.health_check", new_callable=AsyncMock, return_value=health_result) as mock_hc, \
         patch("server.stream_chat", side_effect=fake_stream) as mock_sc:
        yield {"health_check": mock_hc, "stream_chat": mock_sc}
