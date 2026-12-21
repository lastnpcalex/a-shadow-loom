"""Admin status router: identity, instance polling, acceptance and generation relay."""

import asyncio

import httpx
import pytest
from fastapi import FastAPI

from exo.web.admin_status import create_status_router


class _Resp:
    def __init__(self, status_code=200, payload=None):
        self.status_code = status_code
        self._payload = payload

    def json(self):
        return self._payload


def _build(**overrides):
    instances = overrides.pop("instances", {})
    calls = {"get": [], "sync": 0}

    async def get_instance(port, path, *, timeout=2.0):
        calls["get"].append((port, path))
        raise RuntimeError("unreachable")

    async def check_instance(name, info):
        return {"name": name, "port": info["port"], "status": "online"}

    kwargs = dict(
        admin_identity=lambda: {"admin_port": 3002, "admin_pid": 42,
                                "admin_restart": {"requested": False}},
        list_instances=lambda: instances,
        check_instance=check_instance,
        get_instance=get_instance,
        source_identity=lambda: {"commit": "abc"},
        read_published_report=lambda: {"report": True},
        evaluate_acceptance=lambda report, checkout, runtime: {
            "report": report, "checkout": checkout, "runtime": runtime},
    )
    kwargs.update(overrides)
    app = FastAPI()
    app.include_router(create_status_router(**kwargs))
    return app, instances, calls


async def _get(app, path):
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        return await client.get(path)


def _run(coro):
    return asyncio.run(coro)


def test_admin_status_shape_and_cache_header():
    app, _, _ = _build()
    response = _run(_get(app, "/api/admin-status"))
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert response.json() == {"admin_port": 3002, "admin_pid": 42,
                               "admin_restart": {"requested": False}}


def test_status_polls_live_instances_in_order():
    syncs = []
    app, instances, _ = _build(
        instances={"main": {"port": 3000}, "test": {"port": 3001}},
        sync_instances=lambda: syncs.append(1))
    data = _run(_get(app, "/api/status")).json()
    assert [row["name"] for row in data["instances"]] == ["main", "test"]
    assert data["instances"][0]["status"] == "online"
    assert data["admin_port"] == 3002 and data["admin_pid"] == 42
    assert data["admin_restart"] == {"requested": False}
    assert syncs == [1]

    instances["late"] = {"port": 3003}  # mutation after mounting is visible
    names = [row["name"] for row in _run(_get(app, "/api/status")).json()["instances"]]
    assert names == ["main", "test", "late"]
    assert syncs == [1, 1]


def test_status_does_not_invent_an_error_row_for_a_failing_probe():
    """A raising probe still fails the poll, as it did before the extraction."""
    async def check(name, info):
        raise RuntimeError("probe blew up")

    app, _, _ = _build(instances={"main": {"port": 3000}}, check_instance=check)
    with pytest.raises(RuntimeError):
        _run(_get(app, "/api/status"))


def test_generations_proxy_falls_through_in_order_then_empty():
    seen = []

    async def get_instance(port, path, *, timeout=2.0):
        seen.append((port, path))
        if port == 1:
            raise RuntimeError("down")
        if port == 2:
            return _Resp(503)
        return _Resp(200, [{"id": "g1"}])

    app, instances, _ = _build(
        instances={"a": {"port": 1}, "b": {"port": 2}, "c": {"port": 3}, "d": {"port": 4}},
        get_instance=get_instance)
    response = _run(_get(app, "/api/generations-proxy"))
    assert response.status_code == 200 and response.json() == [{"id": "g1"}]
    assert seen == [(1, "/api/generations"), (2, "/api/generations"), (3, "/api/generations")]

    app, _, calls = _build(instances={"a": {"port": 1}, "b": {"port": 2}})
    response = _run(_get(app, "/api/generations-proxy"))
    assert response.status_code == 200 and response.json() == []
    assert [port for port, _ in calls["get"]] == [1, 2]


def test_acceptance_with_published_report_and_runtime():
    async def get_instance(port, path, *, timeout=2.0):
        assert (port, path) == (3000, "/api/build-identity")
        return _Resp(200, {"source": {"commit": "runtime"}})

    app, _, _ = _build(instances={"main": {"port": 3000}}, get_instance=get_instance)
    response = _run(_get(app, "/api/acceptance"))
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert response.json() == {"report": {"report": True}, "checkout": {"commit": "abc"},
                               "runtime": {"commit": "runtime"}}


@pytest.mark.parametrize("main_present, status", [(False, 200), (True, 500), (True, 200)])
def test_acceptance_omits_runtime_and_swallows_errors(main_present, status):
    def broken_checkout():
        raise OSError("no checkout")

    async def get_instance(port, path, *, timeout=2.0):
        if status == 500:
            return _Resp(500)
        return _Resp(200, {"source": "not-a-dict"})

    app, _, calls = _build(
        instances={"main": {"port": 3000}} if main_present else {},
        source_identity=broken_checkout, get_instance=get_instance)
    response = _run(_get(app, "/api/acceptance"))
    assert response.status_code == 200
    assert response.json()["checkout"] is None
    assert response.json()["runtime"] is None
    assert calls["get"] == []  # fake default get_instance untouched when overridden


def test_acceptance_swallows_runtime_exception():
    app, _, calls = _build(instances={"main": {"port": 3000}})
    response = _run(_get(app, "/api/acceptance"))
    assert response.status_code == 200 and response.json()["runtime"] is None
    assert calls["get"] == [(3000, "/api/build-identity")]
