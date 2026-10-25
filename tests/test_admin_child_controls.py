"""Focused mocked transport tests for Admin child controls."""
import asyncio
import json
from unittest.mock import AsyncMock
import httpx
import pytest

import admin_server as admin
from exo.web import loom_auth


@pytest.fixture(autouse=True)
def isolated_runtime(monkeypatch):
    monkeypatch.setattr(admin, "INSTANCES", {
        "fixture_a": {"port": 61011, "label": "Fixture A"},
        "fixture_b": {"port": 61012, "label": "Fixture B"},
    })
    monkeypatch.setattr(admin, "_supervision_schemes", {
        "fixture_a": "http",
        "fixture_b": "http",
    })


async def test_admin_child_action_exact_routing_cancel_and_resume(monkeypatch):
    requests = []
    real_client = httpx.AsyncClient

    def mock_transport(request: httpx.Request):
        requests.append(request)
        assert request.url.port in {61011, 61012}
        assert request.headers[loom_auth.RELAY_HEADER] == loom_auth.machine_secret()
        assert request.headers["content-type"] == "application/json"
        if request.url.path.endswith("/cancel"):
            return httpx.Response(200, json={
                "run_id": "agent:test-uuid-1", "conv_id": 42, "status": "cancelling", "kind": "child"
            })
        elif request.url.path.endswith("/resume"):
            return httpx.Response(200, json={
                "run_id": "agent:test-uuid-2", "conv_id": 99, "status": "launching", "kind": "child"
            })
        return httpx.Response(404, json={"detail": "not found"})

    monkeypatch.setattr(admin.httpx, "AsyncClient", lambda **kwargs: real_client(
        transport=httpx.MockTransport(mock_transport),
        **{k: v for k, v in kwargs.items() if k != "transport"}
    ))

    async with real_client(transport=httpx.ASGITransport(app=admin.app), base_url="http://admin.fixture") as client:
        # 1. Test cancel on fixture_b
        res_cancel = await client.post(
            "/api/supervision/fixture_b/agent-runs/agent:test-uuid-1/cancel",
            json={"conv_id": 42},
            headers={"X-Loom-Admin": "1", "Origin": "http://admin.fixture"}
        )
        assert res_cancel.status_code == 200
        data_cancel = res_cancel.json()
        assert data_cancel["status"] == "cancelling"
        assert len(requests) == 1
        req1 = requests[0]
        assert req1.url.port == 61012
        assert req1.url.path == "/api/admin/agent-runs/test-uuid-1/cancel"
        assert json.loads(req1.read()) == {"conv_id": 42}

        # 2. Test resume on fixture_a
        requests.clear()
        res_resume = await client.post(
            "/api/supervision/fixture_a/agent-runs/agent:test-uuid-2/resume",
            json={"conv_id": 99},
            headers={"X-Loom-Admin": "1", "Origin": "http://admin.fixture"}
        )
        assert res_resume.status_code == 200
        data_resume = res_resume.json()
        assert data_resume["status"] == "launching"
        assert len(requests) == 1
        req2 = requests[0]
        assert req2.url.port == 61011
        assert req2.url.path == "/api/admin/agent-runs/test-uuid-2/resume"
        assert json.loads(req2.read()) == {"conv_id": 99}


async def test_admin_child_action_cross_origin_and_uncredentialed_rejection(monkeypatch):
    requests = []
    real_client = httpx.AsyncClient

    def mock_transport(request: httpx.Request):
        requests.append(request)
        return httpx.Response(200, json={})

    monkeypatch.setattr(admin.httpx, "AsyncClient", lambda **kwargs: real_client(
        transport=httpx.MockTransport(mock_transport),
        **{k: v for k, v in kwargs.items() if k != "transport"}
    ))

    async with real_client(transport=httpx.ASGITransport(app=admin.app), base_url="http://admin.fixture") as client:
        path = "/api/supervision/fixture_a/agent-runs/agent:test-uuid-1/cancel"

        # Missing X-Loom-Admin
        r1 = await client.post(path, json={"conv_id": 42})
        assert r1.status_code == 403
        assert "Same-origin" in r1.json().get("detail", "") or "Same-origin" in r1.json().get("error", "")

        # Cross-origin with X-Loom-Admin
        r2 = await client.post(
            path,
            json={"conv_id": 42},
            headers={"X-Loom-Admin": "1", "Origin": "http://untrusted.invalid"}
        )
        assert r2.status_code == 403
        assert "Same-origin" in r2.json().get("detail", "") or "Same-origin" in r2.json().get("error", "")

        # Unknown instance
        r3 = await client.post(
            "/api/supervision/unknown_inst/agent-runs/agent:test-uuid-1/cancel",
            json={"conv_id": 42},
            headers={"X-Loom-Admin": "1", "Origin": "http://admin.fixture"}
        )
        assert r3.status_code == 404
        assert r3.json()["detail"] == "Unknown instance"

        # Verify no instance was ever contacted
        assert len(requests) == 0


async def test_admin_child_action_invalid_action_rejected(monkeypatch):
    requests = []
    real_client = httpx.AsyncClient

    def mock_transport(request: httpx.Request):
        requests.append(request)
        return httpx.Response(200, json={})

    monkeypatch.setattr(admin.httpx, "AsyncClient", lambda **kwargs: real_client(
        transport=httpx.MockTransport(mock_transport),
        **{k: v for k, v in kwargs.items() if k != "transport"}
    ))

    async with real_client(transport=httpx.ASGITransport(app=admin.app), base_url="http://admin.fixture") as client:
        for invalid in ("restart", "kill", "delete", "status", "pause"):
            res = await client.post(
                f"/api/supervision/fixture_a/agent-runs/agent:test-uuid-1/{invalid}",
                json={"conv_id": 42},
                headers={"X-Loom-Admin": "1", "Origin": "http://admin.fixture"}
            )
            assert res.status_code == 400
            assert f"Invalid action: {invalid}" in res.json()["detail"]

        # Target transport never contacted
        assert len(requests) == 0


async def test_admin_child_action_timeout_not_replayed(monkeypatch):
    requests = []
    real_client = httpx.AsyncClient

    def mock_transport(request: httpx.Request):
        requests.append(request)
        assert request.url.port == 61012
        raise httpx.ReadTimeout("simulated timeout communicating with instance", request=request)

    monkeypatch.setattr(admin.httpx, "AsyncClient", lambda **kwargs: real_client(
        transport=httpx.MockTransport(mock_transport),
        **{k: v for k, v in kwargs.items() if k != "transport"}
    ))

    async with real_client(transport=httpx.ASGITransport(app=admin.app), base_url="http://admin.fixture") as client:
        res = await client.post(
            "/api/supervision/fixture_b/agent-runs/agent:test-uuid-1/cancel",
            json={"conv_id": 42},
            headers={"X-Loom-Admin": "1", "Origin": "http://admin.fixture"}
        )
        assert res.status_code == 502
        assert "refresh to check whether the action completed" in res.json()["detail"]

        # Exactly one POST made, no retry
        assert len(requests) == 1
        assert requests[0].method == "POST"


async def test_admin_child_history_snapshot_passthrough(monkeypatch):
    real_client = httpx.AsyncClient

    def mock_transport(request: httpx.Request):
        assert request.method == "GET"
        if request.url.port == 61011:
            return httpx.Response(200, json={
                "generations": [],
                "permissions": [],
                "child_history": [
                    {
                        "conv_id": 10,
                        "run_id": "agent:hist-1",
                        "kind": "child",
                        "status": "completed",
                        "recovery_allowed": False,
                    }
                ],
                "landed": [],
            })
        else:
            # Older main without child_history field
            return httpx.Response(200, json={
                "generations": [],
                "permissions": [],
                "landed": [],
            })

    monkeypatch.setattr(admin.httpx, "AsyncClient", lambda **kwargs: real_client(
        transport=httpx.MockTransport(mock_transport),
        **{k: v for k, v in kwargs.items() if k != "transport"}
    ))

    async with real_client(transport=httpx.ASGITransport(app=admin.app), base_url="http://admin.fixture") as client:
        res = await client.get("/api/supervision")
        assert res.status_code == 200
        instances = {inst["instance"]: inst for inst in res.json()["instances"]}

        # Fixture A has child_history
        assert instances["fixture_a"]["available"] is True
        assert len(instances["fixture_a"]["child_history"]) == 1
        assert instances["fixture_a"]["child_history"][0]["run_id"] == "agent:hist-1"

        # Fixture B has None for child_history (older server)
        assert instances["fixture_b"]["available"] is True
        assert instances["fixture_b"]["child_history"] is None
