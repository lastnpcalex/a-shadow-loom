import json

import httpx
import pytest

from exo.core import database as db
from exo.providers import llama_client
from exo.roleplay import weave_settings
from exo.roleplay import weave_store
from exo.context.continuity_engine import BranchSnapshot
from exo.roleplay.prompt_engine import assemble_prompt
from exo.roleplay.weave_runtime import WeaveRun


async def story(settings=None):
    conv = await db.create_conversation("RP", mode="weave")
    await db.update_conversation_fields(conv["id"], local_model="Qwen3.8-27B.gguf",
                                        weave_settings=json.dumps(settings or {}))
    root = await db.add_message(conv["id"], "user", "Mara pockets the letter. Ellis waits.")
    conv = await db.get_conversation(conv["id"])
    return conv, root


def stream_event(delta=None, finish=None, usage=None):
    value = {"choices": [{"delta": delta or {}, "finish_reason": finish}]}
    if usage:
        value["usage"] = usage
    return "data: " + json.dumps(value) + "\n\n"


def transport(completion, calls, *, thinking=True):
    async def handle(request):
        payload = json.loads(request.content) if request.content else {}
        path = request.url.path
        calls.append((path, payload))
        if path == "/props":
            return httpx.Response(200, json={"default_generation_settings": {"n_ctx": 16000},
                "chat_template": "tools enable_thinking reasoning_effort" if thinking else "tools",
                "chat_template_caps": {"supports_tool_calls": True}})
        if path == "/apply-template":
            return httpx.Response(200, json={"prompt": json.dumps(payload["messages"])})
        if path == "/tokenize":
            return httpx.Response(200, json={"tokens": list(range(len(payload["content"]) // 4))})
        if path == "/v1/chat/completions":
            value = completion(payload)
            if isinstance(value, dict):
                return httpx.Response(200, json=value)
            return httpx.Response(200, text=value + "data: [DONE]\n\n",
                                  headers={"content-type": "text/event-stream"})
        raise AssertionError(path)
    return httpx.MockTransport(handle)


async def run_for(conv, leaf, request=None, world=False):
    branch = await db.get_branch_to_root(leaf["id"])
    messages = assemble_prompt("Write fiction", conversation_messages=branch)
    return WeaveRun(conv, branch, messages, request, world=world)


async def test_minimal_one_call_and_split_thinking_no_chunk_token_limit(monkeypatch):
    conv, root = await story()
    requests = []
    def complete(payload):
        return (stream_event({"content": "<thi"}) + stream_event({"content": "nk>private"}) +
                stream_event({"content": "</think>"}) +
                "".join(stream_event({"content": "a"}) for _ in range(100)) +
                stream_event(finish="stop", usage={"prompt_tokens": 25, "completion_tokens": 30}))
    async with httpx.AsyncClient(transport=transport(complete, requests)) as client:
        monkeypatch.setattr(llama_client, "_client", lambda: client)
        run = await run_for(conv, root, {"max_tokens": 64})
        output = [p async for p in run.events()]
    assert "".join(p for p in output if isinstance(p, str)) == "a" * 100
    assert any(isinstance(p, dict) and p.get("text") == "private" for p in output)
    assert len([p for path, p in requests if path.endswith("completions")]) == 1
    assert run.metadata["output_tokens"] == 30
    assert run.metadata["finish_reason"] == "stop"


async def test_world_reads_before_prose_and_atomic_memory(monkeypatch):
    conv, root = await story({"thinking": "off"})
    requests, step = [], 0
    def complete(payload):
        nonlocal step
        step += 1
        if step == 1:
            return stream_event({"tool_calls": [{"index": 0, "id": "inspect-1", "function": {
                "name": "inspect_scene", "arguments": "{}"}}]}, "tool_calls")
        if step == 2:
            inspected = json.loads(payload["messages"][-1]["content"])
            assert "revision" in inspected
            args = {"expected_revision": inspected["revision"], "changes": [{
                "entity_id": "mara", "name": "Mara", "category": "facts", "field": "inventory",
                "value": "letter", "source_ids": [root["id"]], "evidence": "Mara pockets the letter."}]}
            return stream_event({"tool_calls": [{"index": 0, "id": "record-1", "function": {
                "name": "record_changes", "arguments": json.dumps(args)}}]}, "tool_calls")
        return stream_event({"content": "Mara pats her pocket."}, "stop")
    async with httpx.AsyncClient(transport=transport(complete, requests)) as client:
        monkeypatch.setattr(llama_client, "_client", lambda: client)
        run = await run_for(conv, root, world=True)
        output = [p async for p in run.events()]
    prose = "".join(p for p in output if isinstance(p, str))
    assert prose == "Mara pats her pocket."
    assert run.pending[0]["value"] == "letter"
    assert not (await weave_store.state(run.snapshot))["entities"]
    draft = await db.add_message(conv["id"], "assistant", "", parent_id=root["id"])
    await weave_store.finalize(run.snapshot, run.world["revision"], draft["id"], prose,
                               run.pending, run.settings, run.metadata)
    final = BranchSnapshot.from_messages(await db.get_branch_to_root(draft["id"]))
    assert (await weave_store.state(final))["entities"]["mara"]["facts"]["inventory"]["value"] == "letter"
    with pytest.raises(ValueError, match="already committed"):
        await weave_store.finalize(run.snapshot, run.world["revision"], draft["id"], prose,
                                  run.pending, run.settings, run.metadata)


async def test_truncation_discards_staged_changes(monkeypatch):
    conv, root = await story()
    requests = []
    async with httpx.AsyncClient(transport=transport(lambda p: stream_event({"content": "unfinished"}, "length"), requests)) as client:
        monkeypatch.setattr(llama_client, "_client", lambda: client)
        run = await run_for(conv, root, world=True)
        run.pending = [{"invalid": "would fail if committed"}]
        output = [p async for p in run.events()]
    assert run.pending == []
    assert run.metadata["finish_reason"] == "length"
    assert any(isinstance(p, dict) and p.get("type") == "status" and "may be incomplete" in p.get("text", "")
               for p in output)


async def test_stale_prefix_and_memory_correction_reject_commit():
    conv, root = await story()
    run = await run_for(conv, root)
    world = await weave_store.state(run.snapshot)
    draft = await db.add_message(conv["id"], "assistant", "", parent_id=root["id"])
    await db.update_message_content(root["id"], content="Edited")
    with pytest.raises(ValueError, match="Story changed"):
        await weave_store.finalize(run.snapshot, world["revision"], draft["id"], "prose", [], run.settings, {})
    assert (await db.get_message(draft["id"]))["content"] == ""
    live = BranchSnapshot.from_messages(await db.get_branch_to_root(root["id"]))
    world = await weave_store.state(live)
    await weave_store.correct(live, world["revision"], [{"entity_id": "scene", "name": "Scene",
        "category": "facts", "field": "location", "value": "kitchen", "source_ids": [root["id"]]}], {})
    with pytest.raises(ValueError, match="Memory changed"):
        await weave_store.finalize(live, world["revision"], draft["id"], "prose", [], run.settings, {})


async def test_forks_pins_and_edits_invalidate_source_memory():
    conv, root = await story({"response_length": "long"})
    snapshot = BranchSnapshot.from_messages(await db.get_branch_to_root(root["id"]))
    world = await weave_store.state(snapshot)
    change = {"entity_id": "mara", "name": "Mara", "category": "facts", "field": "location",
              "value": "kitchen", "source_ids": [root["id"]]}
    await weave_store.correct(snapshot, world["revision"], [change], {})
    sibling = await db.add_message(conv["id"], "user", "Independent root")
    sibling_state = await weave_store.state(BranchSnapshot.from_messages(await db.get_branch_to_root(sibling["id"])))
    assert not sibling_state["entities"]
    fork = await db.fork_conversation(conv["id"], root["id"])
    assert json.loads(fork["weave_settings"])["response_length"] == "long"
    fork_branch = await db.get_active_branch(fork["id"])
    copied = await weave_store.state(BranchSnapshot.from_messages(fork_branch))
    record = copied["entities"]["mara"]["facts"]["location"]
    assert record["source_ids"] == [fork_branch[0]["id"]]
    assert record["pinned"]
    await db.update_message_content(root["id"], content="Changed the story")
    assert not (await weave_store.state(BranchSnapshot.from_messages(await db.get_branch_to_root(root["id"]))))["entities"]


@pytest.mark.parametrize("minimal", [False, True])
async def test_compaction_same_model_cache_and_failure_preserves_history(monkeypatch, minimal):
    conv, root = await story({"context_tokens": 6000, "max_tokens": 512})
    if minimal:
        await db.update_conversation_fields(conv["id"], system_only=1)
        conv = await db.get_conversation(conv["id"])
    current = root
    for i in range(10):
        current = await db.add_message(conv["id"], "assistant" if i % 2 == 0 else "user",
                                      ("old event %d " % i) * 400, parent_id=current["id"])
    requests, summaries = [], []
    def complete(payload):
        if not payload.get("stream"):
            summaries.append(payload)
            return {"model": "Qwen3.8-27B.gguf", "choices": [{"finish_reason": "stop", "message": {"content": "Mara kept the letter."}}]}
        return stream_event({"content": "Mara waits."}, "stop")
    from exo.core.config import config
    monkeypatch.setattr(config, "verbatim_window", 2)
    async with httpx.AsyncClient(transport=transport(complete, requests)) as client:
        monkeypatch.setattr(llama_client, "_client", lambda: client)
        run = await run_for(conv, current)
        result = [p async for p in run.events()]
        assert run.metadata["compactions"] == 1
        assert [p for p in result if isinstance(p, dict) and p.get("type") == "compact_boundary"] == [
            {"type": "compact_boundary", "harness": "weave"}]
        assert summaries and all(p["model"] == run.model for p in summaries)
        summary_prompt = summaries[0]["messages"][0]["content"]
        assert ("fiction record" in summary_prompt) is not minimal
        if minimal:
            assert "decisions" in summary_prompt and "tool outcomes" in summary_prompt
        before = len(summaries)
        again = await run_for(conv, current)
        _ = [p async for p in again.events()]
        assert len(summaries) == before
        # A different summary policy must never reuse the previous mode's checkpoint.
        await db.update_conversation_fields(conv["id"], system_only=int(not minimal))
        switched = await run_for(await db.get_conversation(conv["id"]), current)
        _ = [p async for p in switched.events()]
        assert len(summaries) > before
    assert len(await db.get_branch_to_root(current["id"])) == 11


@pytest.mark.parametrize("saved,override,supported,expected", [
    ({}, None, True, False), ({}, None, False, None),
    ({"thinking": "on"}, None, True, True),
    ({"thinking": "auto"}, None, True, None),
    ({"thinking": "off"}, {"thinking": "on"}, True, True),
    ({"reasoning_effort": "low"}, None, True, None),
])
async def test_minimal_thinking_default_respects_capabilities_and_explicit_choices(
    monkeypatch, saved, override, supported, expected,
):
    conv, root = await story(saved)
    await db.update_conversation_fields(conv["id"], system_only=1)
    conv = await db.get_conversation(conv["id"])
    requests = []
    async with httpx.AsyncClient(transport=transport(
        lambda p: stream_event({"content": "Answer."}, "stop"), requests, thinking=supported,
    )) as client:
        monkeypatch.setattr(llama_client, "_client", lambda: client)
        run = await run_for(conv, root, override)
        _ = [part async for part in run.events()]
    payload = next(p for path, p in requests if path.endswith("completions"))
    if expected is None:
        assert "chat_template_kwargs" not in payload
    else:
        assert payload["chat_template_kwargs"]["enable_thinking"] is expected
    if expected is False:
        assert run.settings["thinking"] == "off"
        assert run.settings["top_p"] == .8


async def test_thinking_exhaustion_explains_recovery_without_retry(monkeypatch):
    conv, root = await story({"thinking": "on", "max_tokens": 64})
    requests = []
    async with httpx.AsyncClient(transport=transport(
        lambda p: stream_event({"reasoning_content": "Still considering"}, "length"), requests,
    )) as client:
        monkeypatch.setattr(llama_client, "_client", lambda: client)
        run = await run_for(conv, root)
        with pytest.raises(ValueError, match="generation ceiling.*Thinking.*off"):
            _ = [part async for part in run.events()]
    assert len([p for path, p in requests if path.endswith("completions")]) == 1


@pytest.mark.parametrize("field,value", [("system_only", 1), ("minimal_ooda_enabled", 0)])
async def test_minimal_mode_changes_invalidate_an_inflight_response(field, value):
    conv, root = await story()
    run = await run_for(conv, root)
    await db.update_conversation_fields(conv["id"], **{field: value})
    with pytest.raises(ValueError, match="settings changed"):
        await run.assert_current()


def test_minimal_writing_preferences_are_explicit_and_do_not_impose_roleplay():
    settings = weave_settings.resolve({})
    assert weave_settings.writing_contract(settings, minimal=True, explicit=set()) == ""
    contract = weave_settings.writing_contract(settings, minimal=True, explicit={"response_length"})
    assert "100-180" in contract and "human-controlled" not in contract
    assert "system message" in contract


def test_ownership_private_knowledge_and_invalid_settings():
    settings = {"cast": [{"id": "ellis", "name": "Ellis", "controller": "human"}]}
    world = {"entities": {}, "source_ids": [1]}
    change = {"entity_id": "ellis", "category": "facts", "field": "mood", "value": "happy", "source_ids": [1]}
    with pytest.raises(ValueError, match="human"):
        weave_store.validate_changes([change], world, settings, {1})
    world = {"revision": "r", "entities": {"mara": {"id": "mara", "name": "Mara",
        "facts": {"secret": {"value": "hidden", "known_by": ["mara"]}}, "beliefs": {}, "intentions": {}, "attempts": {}}}}
    assert not weave_store.visible(world, "ellis")["entities"][0]["facts"]
    assert weave_store.visible(world, "mara")["entities"][0]["facts"]
    for value in ({"seed": 1.5}, {"top_k": True}, {"temperature": float("nan")}, {"nope": 1}):
        with pytest.raises(ValueError): weave_settings.validate(value)
    conv = {"local_model": "Qwen3.8-27B.gguf", "weave_settings": '{"temperature":0.4}'}
    assert weave_settings.resolve(conv, {"temperature": 0})["temperature"] == 0
    assert weave_settings.resolve(conv, {"thinking": "off"})["top_p"] == .8
