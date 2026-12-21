"""Compaction boundaries must be visible in the transcript for every harness.

Claude Code persists its own marker. Goose records compaction only in its own
``usage_ledger``; this module turns that into the same durable marker the
transcript already knows how to render.
"""

import pathlib
import sqlite3
import json

import pytest

from exo.generation import compaction_markers as cm
from exo.core import database as real_db


def test_marker_text_is_harness_invariant():
    assert cm.marker_text("goose", tokens=184_322) == "[context compacted — 184,322 tokens]"
    assert cm.marker_text("codex") == "[context compacted]"
    assert cm.marker_text("goose", tokens=5000, detail="summarize") == (
        "[context compacted — 5,000 tokens · summarize]"
    )
    # The harness never reaches the reader: one boundary shape for all of them.
    for harness in ("goose", "codex", "local", "claude", "weave", ""):
        text = cm.marker_text(harness, tokens=1)
        assert text == "[context compacted — 1 tokens]"
        if harness:
            assert harness not in text
        assert "(" not in text


def test_renderer_normalises_the_historical_labels():
    """Old rows keep their label on disk; the browser must still show one shape."""
    source = (pathlib.Path(__file__).resolve().parent.parent / "static" / "chat.js").read_text(
        encoding="utf-8")
    assert "function normalizeCompactHeader" in source
    assert "const header = normalizeCompactHeader(rawHeader);" in source
    # The three shapes a transcript can contain, and the single look each gets.
    assert r".replace(/^\[CC context compactified/, '[context compacted')" in source
    assert r"[context compacted)" in source


def _goose_db(path, rows):
    conn = sqlite3.connect(path)
    conn.execute(
        "CREATE TABLE usage_ledger (id INTEGER PRIMARY KEY, session_id TEXT,"
        " created_timestamp INTEGER, model TEXT, input_tokens INTEGER,"
        " output_tokens INTEGER, total_tokens INTEGER, cache_read_tokens INTEGER,"
        " cache_write_tokens INTEGER, cost REAL, cost_source TEXT, is_compaction INTEGER)"
    )
    conn.executemany(
        "INSERT INTO usage_ledger (session_id, created_timestamp, input_tokens,"
        " output_tokens, is_compaction) VALUES (?,?,?,?,?)",
        rows,
    )
    conn.commit()
    conn.close()


def test_only_compaction_calls_from_this_turn_are_returned(tmp_path):
    db_path = tmp_path / "sessions.db"
    _goose_db(
        db_path,
        [
            ("20261104_1", 100, 90_000, 200, 0),
            ("20261104_1", 200, 184_322, 900, 1),
            ("20261104_1", 300, 12_000, 40, 1),
            ("20261104_2", 250, 999_999, 1, 1),  # other session
            ("20261104_1", 50, 5_000, 1, 1),      # before this turn
        ],
    )
    assert cm.goose_compaction_calls("20261104_1", 150, db_path=db_path) == [184_322, 12_000]
    assert cm.goose_compaction_calls("20261104_1", 400, db_path=db_path) == []


def test_unreadable_ledger_is_not_fatal(tmp_path):
    assert cm.goose_compaction_calls("20261104_1", 0, db_path=tmp_path / "missing.db") == []
    assert cm.goose_compaction_calls("", 0, db_path=tmp_path / "missing.db") == []


class _FakeDb:
    def __init__(self):
        self.messages = {}
        self.active_branch = None
        self.reparented = []
        self._conn = self

    async def add_message(self, conv_id, role, content, **kwargs):
        msg_id = len(self.messages) + 1
        self.messages[msg_id] = {"id": msg_id, "role": role, "content": content, **kwargs}
        return self.messages[msg_id]

    async def get_db(self):
        return self._conn

    async def execute(self, sql, params):
        self.reparented.append(params)

    async def commit(self):
        return None

    async def set_active_branch(self, conv_id, msg_id):
        self.active_branch = msg_id


class _Deps:
    def __init__(self):
        self.sent = []

    async def send(self, conv_id, payload):
        self.sent.append(payload)


@pytest.mark.asyncio
async def test_marker_is_placed_before_the_reply_and_announced():
    db, deps = real_db, _Deps()
    conv = await db.create_conversation("Marker placement")
    parent = await db.add_message(conv["id"], "user", "Request")
    reply = await db.add_message(conv["id"], "assistant", "Partial", parent_id=parent["id"])
    marker = await cm.insert_marker(
        db, conv["id"], cm.marker_text("goose", tokens=184_322),
        parent_id=parent["id"], anchor_message_id=reply["id"], deps=deps,
    )
    assert marker["role"] == "system"
    assert (await db.get_message(reply["id"]))["parent_id"] == marker["id"]
    assert (await db.get_active_leaf(conv["id"]))["id"] == reply["id"]
    assert deps.sent[0]["type"] == "compact_boundary"
    assert deps.sent[0]["text"] == cm.marker_text("goose", tokens=184_322)


@pytest.mark.asyncio
async def test_no_marker_when_nothing_compacted(tmp_path, monkeypatch):
    db_path = tmp_path / "sessions.db"
    _goose_db(db_path, [("s1", 100, 90_000, 200, 0)])
    monkeypatch.setattr(cm, "goose_compaction_calls", lambda *a, **k: [])
    db = _FakeDb()
    assert await cm.record_goose_compaction(
        db, 7, session_id="s1", since_ts=0, assistant_message_id=42, parent_id=11,
    ) is None
    assert db.messages == {}


def test_every_producer_uses_the_shared_text():
    """No harness may invent its own label: the reader sees one shape."""
    root = pathlib.Path(__file__).resolve().parent.parent / "exo" / "generation"
    for name in ("claude_turn.py", "compaction.py"):
        source = (root / name).read_text(encoding="utf-8")
        assert "compaction_markers.marker_text(" in source, name
        # The old Claude-only wording must not be written any more; it survives
        # only in readers that still have to understand historical rows.
        assert '"[CC context compactified' not in source, name
        assert "f\"[CC context compactified" not in source, name
    assert "LEGACY_CLAUDE_PREFIX" in (
        root / "compaction_markers.py").read_text(encoding="utf-8")


@pytest.mark.parametrize("producer", ["shared", "goose"])
async def test_real_marker_chain_survives_reopen_and_transfer(client, monkeypatch, producer):
    conv = await real_db.create_conversation("Compaction round trip", mode="codex")
    user = await real_db.add_message(conv["id"], "user", "Keep the original history")
    reply = await real_db.add_message(conv["id"], "assistant", "Already streaming", parent_id=user["id"])
    blocks = json.dumps([{"type": "text", "text": "Already streaming"}])
    await real_db.update_message_content(reply["id"], cc_session_mode="codex", cc_model_used="fixture-model",
                                        cc_session_id="do-not-resume-imported-session", content_blocks=blocks)
    sibling = await real_db.add_message(conv["id"], "assistant", "Other branch", parent_id=user["id"], is_active=False)
    deps = _Deps()
    if producer == "goose":
        monkeypatch.setattr(cm, "goose_compaction_calls", lambda *a: [1000, 2000])
        await cm.record_goose_compaction(real_db, conv["id"], session_id="fixture",
            since_ts=0, assistant_message_id=reply["id"], parent_id=user["id"], deps=deps)
    else:
        for tokens in [1000, 2000]:
            await cm.insert_marker(real_db, conv["id"], cm.marker_text("codex", tokens=tokens),
                parent_id=user["id"], anchor_message_id=reply["id"], deps=deps)
    await real_db.close_db()
    branch = await real_db.get_active_branch(conv["id"])
    assert [m["role"] for m in branch] == ["user", "system", "system", "assistant"]
    assert branch[-1]["id"] == reply["id"]
    assert (await real_db.get_message(sibling["id"]))["parent_id"] == user["id"]
    assert all(e["draft_msg_id"] == reply["id"] for e in deps.sent)
    response = await client.get(f'/api/conversations/{conv["id"]}/export')
    assert response.status_code == 200
    exported = response.json()
    # Older exports are in creation order, and arbitrary input ordering must
    # not detach a reply whose newer marker is its parent.
    exported["messages"].reverse()
    response = await client.post('/api/conversations/import', files={
        "file": ("compacted.json", json.dumps(exported), "application/json")})
    assert response.status_code == 200
    imported = await real_db.get_active_branch(response.json()["id"])
    assert [m["content"] for m in imported] == [m["content"] for m in branch]
    assert response.json()["mode"] == "codex"
    assert imported[-1]["cc_session_mode"] == "codex"
    assert imported[-1]["cc_model_used"] == "fixture-model"
    assert imported[-1]["content_blocks"] == blocks
    assert imported[-1]["cc_session_id"] is None


def test_notification_without_summary_cannot_erase_replayed_history():
    from exo.generation.turn_prompts import _build_claude_history_prompt
    branch = [{"role": "user", "content": "Secret continuity fact ORCHID-17"},
              {"role": "system", "content": cm.marker_text("codex")},
              {"role": "user", "content": "Continue"}]
    assert "ORCHID-17" in _build_claude_history_prompt(branch)


async def test_guard_drain_keeps_final_boundary():
    from exo.context.local_context_guard import LocalContextGuard
    guard = LocalContextGuard("http://unused")
    async def stream():
        yield {"type": "result"}
        guard.events.put_nowait({"type": "compact_boundary", "harness": "local"})
        guard.events.put_nowait({"type": "status", "text": "done"})
    output = [e async for e in guard.wrap_stream(stream())]
    assert [e["type"] for e in output] == ["result", "compact_boundary", "status"]


@pytest.mark.parametrize("harness", ["claude", "codex", "local", "goose"])
async def test_child_compaction_stays_in_child_history(tmp_path, monkeypatch, harness):
    from unittest.mock import AsyncMock
    import server
    from exo.context import child_context
    from exo.runtime.agent_supervisor import AgentSupervisor
    conv = await real_db.create_conversation("Child boundary", mode=harness, project_dir=str(tmp_path))
    parent = await real_db.add_message(conv["id"], "user", "Parent context stays intact")
    run = await real_db.create_agent_run("compaction-child", conv["id"], "Inspect input",
        project_dir=str(tmp_path), requested_harness=harness,
        access={"read": ["."], "write": [], "sensitive": False})
    async def launch(*a, **kw):
        async def events():
            yield {"type": "session_info", "session_id": "child-session"}
            if harness != "goose":
                yield {"type": "compact_boundary", "harness": harness}
            yield {"type": "result", "result_text": "Done"}
        return None, events()
    for adapter, method in [(server.claude_client, "run_claude"), (server.codex_client, "run_codex"),
                            (server.goose_client, "run_goose")]:
        monkeypatch.setattr(adapter, method, launch)
    monkeypatch.setattr(child_context, "prepare", AsyncMock(side_effect=lambda row, prompt, **kw: prompt))
    monkeypatch.setattr(cm, "goose_compaction_calls", lambda *a: [123] if harness == "goose" else [])
    await AgentSupervisor(server._launch_agent_run)._run_one(run)
    stored = await real_db.get_agent_run(run["run_id"])
    assert stored["status"] == "completed", stored["error"]
    events = await real_db.list_agent_events(run["run_id"])
    boundaries = [e for e in events if e["event_kind"] == "compact_boundary"]
    assert len(boundaries) == 1
    assert boundaries[0]["payload"]["text"] == "[context compacted]"
    assert [m["id"] for m in await real_db.get_active_branch(conv["id"])] == [parent["id"]]


@pytest.mark.parametrize("failed", [False, True])
async def test_codex_recovery_records_boundary_even_if_turn_fails(tmp_path, monkeypatch, failed):
    from tests.test_continuity_launch_matrix import setup, run
    import server
    conv, current, calls = await setup(monkeypatch, tmp_path, "codex", "codex")
    original = server.codex_client.run_codex
    async def launch(*args, **kwargs):
        proc, _ = await original(*args, **kwargs)
        attempt = len(calls)
        async def events():
            yield {"type": "session_info", "session_id": f"attempt-{attempt}", "model_confirmed": False}
            yield {"type": "text_delta", "text": "Recorded partial output"}
            if attempt == 1:
                yield {"type": "tool_start", "name": "Read", "tool_id": "read-1"}
                yield {"type": "tool_result", "tool_id": "read-1", "content": "saved-once", "outcome_recorded": True}
            else:
                yield {"type": "compact_boundary", "session_id": "attempt-2", "item_id": "compact-1"}
            error = attempt == 1 or failed
            yield {"type": "result", "session_id": f"attempt-{attempt}", "is_error": error,
                   "terminal_confirmed": True, "error": "context window exceeded" if error else "",
                   "result_text": "context window exceeded" if error else "Continued"}
        return proc, events()
    monkeypatch.setattr(server.codex_client, "run_codex", launch)
    leaf = await run(conv, current["id"], "codex")
    assert len(calls) == 2
    branch = await real_db.get_branch_to_root(leaf["id"])
    assert branch[-2]["content"] == "[context compacted]"
    assert branch[-2]["parent_id"] == current["id"]
    assert leaf["cc_session_id"] == "attempt-2"
    assert leaf["id"] == (await real_db.get_active_leaf(conv["id"]))["id"]
    # The legacy conversation field stores every ordinary harness's latest
    # session; the message's cc_session_mode disambiguates its owner.
    assert (await real_db.get_conversation(conv["id"]))["claude_session_id"] == "attempt-2"
    assert leaf["cc_session_mode"] == "codex"
