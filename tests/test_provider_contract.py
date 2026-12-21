"""Cross-provider Loom user-contract invariants."""

from tests.frontend_source import read_frontend_source

import asyncio
import json
from pathlib import Path

import pytest


REPO = Path(__file__).resolve().parent.parent


def _assistant(message_id, mode, session_id, model="", content="reply"):
    return {
        "id": message_id,
        "role": "assistant",
        "content": content,
        "cc_session_id": session_id,
        "cc_session_mode": mode,
        "cc_model_used": model,
    }


async def _wait_until(predicate, *, timeout=3.0):
    deadline = asyncio.get_running_loop().time() + timeout
    while True:
        value = await predicate()
        if value:
            return value
        if asyncio.get_running_loop().time() >= deadline:
            raise AssertionError("condition was not satisfied before timeout")
        await asyncio.sleep(0.01)


@pytest.mark.parametrize("target_mode", ["claude", "codex", "gemini", "goose", "hermes", "dream"])
def test_session_contract_resumes_only_the_nearest_compatible_assistant(target_mode):
    from exo.context.provider_contract import select_resume_session

    decision = select_resume_session(
        [
            {"id": 1, "role": "user", "content": "first"},
            _assistant(2, target_mode, "session-nearest"),
            {"id": 3, "role": "user", "content": "next"},
        ],
        target_mode,
    )

    assert decision.can_resume
    assert decision.session_id == "session-nearest"
    assert decision.reason == "resume"


def test_continuity_notice_distinguishes_resume_and_harness_handoff():
    from exo.context.provider_contract import add_continuity_notice, select_resume_session

    resumed_branch = [
        _assistant(1, "goose", "goose-1", "goose:openrouter:z-ai/glm-5.3-flash"),
        {"id": 2, "role": "user", "content": "next"},
    ]
    resumed = select_resume_session(resumed_branch, "goose")
    resumed_prompt = add_continuity_notice(
        "next", resumed, resumed_branch, "goose"
    )
    assert '<loom_continuity kind="native_resume">' in resumed_prompt
    assert "prior Goose ACP native session" in resumed_prompt
    assert resumed_prompt.endswith("\n\nnext")

    handoff_branch = [
        _assistant(3, "codex", "codex-1", "gpt-5.6-sol"),
        {"id": 4, "role": "user", "content": "switch"},
    ]
    handoff = select_resume_session(handoff_branch, "goose")
    handoff_prompt = add_continuity_notice(
        "history", handoff, handoff_branch, "goose"
    )
    assert '<loom_handoff kind="harness">' in handoff_prompt
    assert "Codex to Goose ACP" in handoff_prompt
    assert "canonical branch history" in handoff_prompt


def test_continuity_notice_names_model_handoff():
    from exo.context.provider_contract import add_continuity_notice, select_resume_session

    branch = [
        _assistant(1, "goose", "goose-1", "goose:openrouter:z-ai/glm-5.2"),
        {"id": 2, "role": "user", "content": "switch model"},
    ]
    decision = select_resume_session(
        branch,
        "goose",
        target_model="goose:openrouter:z-ai/glm-5.3-flash",
        models_match=lambda recorded, target: recorded == target,
    )
    prompt = add_continuity_notice(
        "history",
        decision,
        branch,
        "goose",
        target_model="goose:openrouter:z-ai/glm-5.3-flash",
    )

    assert '<loom_handoff kind="model">' in prompt
    assert "glm-5.2" in prompt
    assert "glm-5.3-flash" in prompt


def test_permission_feedback_notice_is_branch_local_and_xml_safe():
    from exo.context.provider_contract import add_permission_feedback_notice

    prompt = add_permission_feedback_notice(
        "current task",
        [
            {
                "tool_name": "shell <copy>",
                "allowed": False,
                "feedback": "Use FA26 & refuse overwrite.",
            },
            {"tool_name": "Edit", "allowed": True, "feedback": ""},
        ],
    )

    assert (
        '<decision tool="shell &lt;copy&gt;" result="denied" source="user">'
        in prompt
    )
    assert "Use FA26 &amp; refuse overwrite." in prompt
    assert prompt.endswith("current task")


def test_partial_provider_failure_never_implicitly_resumes_native_session():
    from exo.context.provider_contract import select_resume_session

    branch = [
        {"id": 1, "role": "user", "content": "do the work"},
        {
            "id": 2,
            "role": "assistant",
            "content": "partial work\n\n[Goose turn failed: upstream timeout]",
            "content_blocks": '[{"type":"tool_use","result":"landed"}]',
            "cc_session_id": "failed-goose-session",
            "cc_session_mode": "goose",
            "cc_model_used": "goose:openrouter:z-ai/glm-5.3-flash",
            "turn_lifecycle_state": "partial_failed",
        },
    ]

    decision = select_resume_session(
        branch,
        "goose",
        target_model="goose:openrouter:z-ai/glm-5.3-flash",
        models_match=lambda recorded, target: recorded == target,
    )

    assert decision.session_id is None
    assert decision.reason == "assistant_failed"


async def test_acp_continuation_receives_feedback_from_its_immediate_parent_only(
    tmp_database,
):
    from exo.core import database as db
    import server

    conv = await db.create_conversation("ACP feedback", mode="goose")
    first_user = await db.add_message(conv["id"], "user", "first")
    first_assistant = await db.add_message(
        conv["id"], "assistant", "partial", parent_id=first_user["id"]
    )
    await db.save_permission_resolution(
        "goose-note",
        conv["id"],
        "shell",
        False,
        "Use the reviewed destination.",
        source="goose_acp",
        decision_source="loom_policy",
        draft_msg_id=first_assistant["id"],
    )
    second_user = await db.add_message(
        conv["id"], "user", "continue", parent_id=first_assistant["id"]
    )
    branch = await db.get_branch_to_root(second_user["id"])

    prompt = await server._append_prior_acp_permission_feedback("continue", branch)

    assert '<loom_permission_feedback>' in prompt
    assert 'result="blocked" source="loom_policy"' in prompt
    assert "Use the reviewed destination." in prompt
    assert prompt.endswith("continue")


@pytest.mark.parametrize("target_mode,foreign_mode", [
    ("claude", "codex"),
    ("codex", "gemini"),
    ("gemini", "claude"),
    ("goose", "codex"),
    ("hermes", "dream"),
    ("dream", "hermes"),
])
def test_session_contract_never_resurrects_a_session_across_a_to_b_to_a(
    target_mode, foreign_mode
):
    from exo.context.provider_contract import select_resume_session

    decision = select_resume_session(
        [
            _assistant(1, target_mode, "old-target-session"),
            {"id": 2, "role": "user", "content": "switch"},
            _assistant(3, foreign_mode, "intervening-session"),
            {"id": 4, "role": "user", "content": "switch back"},
        ],
        target_mode,
    )

    assert not decision.can_resume
    assert decision.reason == "provider_boundary"
    assert decision.message_id == 3


def test_session_contract_model_switch_and_legacy_rows_force_replay():
    from exo.context.provider_contract import select_resume_session

    model_switch = select_resume_session(
        [_assistant(1, "goose", "old", model="goose:openrouter:model-a")],
        "goose",
        target_model="goose:openrouter:model-b",
        models_match=lambda recorded, target: recorded == target,
    )
    legacy = select_resume_session(
        [_assistant(2, None, "unscoped")],
        "dream",
    )

    assert model_switch.reason == "model_boundary"
    assert not model_switch.can_resume
    assert legacy.reason == "legacy_unscoped_session"
    assert not legacy.can_resume


def test_goose_compaction_failure_is_recognized_as_context_exhaustion():
    """Goose's prose compaction limit must reach the rebuild path, not a dead turn."""
    from exo.context.provider_contract import context_exhausted

    assert context_exhausted(
        "Error: context limit exceeded even after removing all tool responses"
    )
    assert context_exhausted("This model's maximum context length is 200000 tokens")
    assert context_exhausted("Please reduce the length of the messages.")
    # Recognition stays narrow: a spend cap or rate limit is not an overflow.
    assert not context_exhausted("Provider request failed with status: 429")
    assert not context_exhausted("Your project has exceeded its monthly spending cap")


def test_session_contract_model_switch_keeps_the_session_when_retargeting_is_supported():
    """A same-backend change resumes and switches; nothing else may."""
    from exo.context.provider_contract import select_resume_session

    branch = [_assistant(1, "goose", "goose-session", model="goose:openrouter:model-a")]
    retargetable = lambda recorded, target: recorded.rsplit(":", 1)[0] == target.rsplit(":", 1)[0]

    switched = select_resume_session(
        branch, "goose", target_model="goose:openrouter:model-b",
        models_match=lambda recorded, target: recorded == target,
        model_switch=retargetable,
    )
    assert switched.can_resume
    assert switched.session_id == "goose-session"
    assert switched.reason == "model_switch"
    assert switched.message_id == 1

    # The boundary is still the nearest assistant turn: an unmatched switch
    # predicate must not turn a model change into a resume.
    refused = select_resume_session(
        branch, "goose", target_model="goose:openrouter:model-b",
        models_match=lambda recorded, target: recorded == target,
        model_switch=lambda recorded, target: False,
    )
    assert not refused.can_resume
    assert refused.reason == "model_boundary"

    # A provider change is not retargetable even when the predicate is generous.
    cross_provider = select_resume_session(
        branch, "goose", target_model="goose:llama:model-b",
        models_match=lambda recorded, target: recorded == target,
        model_switch=lambda recorded, target: False,
    )
    assert not cross_provider.can_resume
    assert cross_provider.reason == "model_boundary"


def test_session_contract_compact_and_invalid_assistant_turns_are_boundaries():
    from exo.context.provider_contract import select_resume_session

    compact = select_resume_session(
        [
            _assistant(1, "claude", "old"),
            {"id": 2, "role": "system", "content": "[CC context compactified (handoff)]"},
            {"id": 3, "role": "user", "content": "continue"},
        ],
        "claude",
    )
    errored = select_resume_session(
        [
            _assistant(1, "claude", "old"),
            _assistant(2, "claude", "bad", content="[Error: failed]"),
        ],
        "claude",
    )

    assert compact.reason == "compact_boundary"
    assert errored.reason == "assistant_error"
    assert not compact.can_resume
    assert not errored.can_resume


def test_agy_media_budget_exhaustion_and_legacy_executor_error_resume_boundaries():
    from exo.context.provider_contract import (
        context_exhausted,
        recovery_evidence,
        select_resume_session,
    )

    err = (
        "agent executor error: generating and executing: resolving message[302] media: "
        "mediaresolve: request inline media budget exceeded: request media exceeds limit 25165824"
    )
    assert context_exhausted(err)
    assert not recovery_evidence("agy-poisoned", "gemini", err, terminal_confirmed=True)["can_resume"]

    legacy_empty = select_resume_session(
        [_assistant(10, "gemini", "agy-poisoned", content=f"⚠ {err}")],
        "gemini",
    )
    assert legacy_empty.reason == "assistant_error"
    assert not legacy_empty.can_resume

    legacy_partial = select_resume_session(
        [_assistant(11, "gemini", "agy-poisoned", content=f"Investigated files.\n\n⚠ {err}")],
        "gemini",
    )
    assert legacy_partial.reason == "assistant_error"
    assert not legacy_partial.can_resume

    normal_prose = select_resume_session(
        [
            _assistant(
                12,
                "gemini",
                "agy-healthy",
                content=f"The error (`⚠ {err}`) comes from AGY.\n\nHere is the fix.",
            )
        ],
        "gemini",
    )
    assert normal_prose.can_resume
    assert normal_prose.session_id == "agy-healthy"


def test_automatic_handoff_only_compacts_a_nearest_native_claude_turn():
    import server

    codex_branch = [
        _assistant(1, "codex", "codex-session", "gpt-6-astra"),
        {"id": 2, "role": "user", "content": "continue"},
    ]
    codex_decision, codex_source = server._compactable_anthropic_source(codex_branch)

    assert codex_decision.reason == "provider_boundary"
    assert codex_source is None

    claude_branch = [
        _assistant(3, "claude", "claude-session", "claude-opus-4-7[1m]"),
        {"id": 4, "role": "user", "content": "switch provider"},
    ]
    claude_decision, claude_source = server._compactable_anthropic_source(
        claude_branch
    )

    assert claude_decision.session_id == "claude-session"
    assert claude_source["id"] == 3


def test_provider_handoff_replay_prefers_final_answer_over_large_tool_transcript():
    import json
    import server

    tool_payload = "TOOL_PAYLOAD_MUST_NOT_REPLAY_" * 20_000
    branch = [
        {"role": "user", "content": "Do the work", "image_path": None},
        {
            "role": "assistant",
            "content": "The work is complete; use artifact.md.",
            "content_blocks": json.dumps([
                {"type": "tool_use", "name": "Bash", "input": tool_payload, "result": tool_payload},
                {"type": "text", "text": "The work is complete; use artifact.md."},
            ]),
        },
        {"role": "user", "content": "Continue in parallel", "image_path": None},
    ]

    prompt = server._build_claude_history_prompt(branch)

    assert "The work is complete; use artifact.md." in prompt
    assert "TOOL_PAYLOAD_MUST_NOT_REPLAY_" not in prompt
    assert "Continue in parallel" in prompt


def test_provider_handoff_replay_keeps_tool_only_partial_turns():
    import json
    import server

    branch = [
        {"role": "user", "content": "Inspect it", "image_path": None},
        {
            "role": "assistant",
            "content": "",
            "content_blocks": json.dumps([
                {"type": "tool_use", "name": "Read", "input": "artifact.md", "result": "important evidence"},
            ]),
        },
        {"role": "user", "content": "What did you find?", "image_path": None},
    ]

    prompt = server._build_claude_history_prompt(branch)

    assert "[Used tool: Read]" in prompt
    assert "important evidence" in prompt


def test_model_picker_preserves_unlisted_selector_without_access_claim():
    import shutil
    import subprocess

    source = read_frontend_source(REPO / 'static' / 'app.js')

    assert "prev = 'sonnet'" not in source
    assert "(not in discovered list)" in source
    assert "(currently unavailable)" not in source

    node = shutil.which("node")
    if not node:
        pytest.skip("Node is required to verify _syncCascadeSlot picker fallback")
    cascade_js = (REPO / 'static' / 'ui' / 'model-cascade.js').read_text(encoding='utf-8')
    script = """
const vm = require('vm');
const makeSelect = () => ({
    tagName: 'SELECT',
    options: [],
    _selectedIndex: -1,
    dataset: {},
    style: {},
    disabled: false,
    replaceChildren() { this.options = []; this._selectedIndex = -1; },
    appendChild(child) {
        if (child.tagName === 'OPTGROUP') {
            for (const opt of child._children) {
                opt.index = this.options.length;
                this.options.push(opt);
            }
        } else {
            child.index = this.options.length;
            this.options.push(child);
        }
        if (this._selectedIndex < 0 && this.options.length) this._selectedIndex = 0;
    },
    get selectedIndex() { return this._selectedIndex; },
    set selectedIndex(idx) { this._selectedIndex = idx; },
    get selectedOptions() {
        const opt = this.options[this._selectedIndex];
        return opt ? [opt] : [];
    },
    get value() { return this.options[this._selectedIndex]?.value || ''; },
    set value(v) {
        const idx = this.options.findIndex(o => o.value === v);
        if (idx >= 0) this._selectedIndex = idx;
    },
});
const makeBtn = () => ({
    classList: { toggle() {} },
    setAttribute() {},
    textContent: '',
    disabled: false,
});
const elements = new Map([
    ['cc-harness-inline', makeSelect()],
    ['cc-model-inline', makeSelect()],
    ['cc-effort-inline', makeSelect()],
    ['cc-1m-inline', makeBtn()],
    ['cc-smart-inline', makeBtn()],
]);
const ctx = {
    Map, Set, Array, Object, String, JSON,
    localStorage: { getItem() { return null; }, setItem() {} },
    _modelOptionText: (m) => String(m?.label || m?.value || ''),
    _benchmarkOptionText: (m) => String(m?.label || m?.value || ''),
    _preferredModelEffort: () => '',
    document: {
        getElementById: (id) => elements.get(id) || null,
        createElement: (tag) => ({
            tagName: tag.toUpperCase(),
            value: '',
            textContent: '',
            dataset: {},
            _children: [],
            appendChild(c) { this._children.push(c); },
        }),
    },
};
vm.createContext(ctx);
vm.runInContext(require('fs').readFileSync(0, 'utf8'), ctx);

const buckets = ctx._buildCascadeBuckets([
    { group: 'Anthropic — Auto', models: [{ value: 'sonnet', label: 'Sonnet' }] },
]);
const unlisted = 'claude-retired-custom-9';
const fallbackBucket = {
    id: 'fallback:saved',
    label: 'Saved selection',
    isShowcase: false,
    order: 99,
    rawEntries: [],
    models: [{
        kind: 'single',
        value: unlisted,
        logicalKey: ctx._logicalModelKey(unlisted),
        subgroup: '',
        model: { value: unlisted, label: `${unlisted} (not in discovered list)` },
    }],
};

ctx._syncCascadeSlot('cc-model-inline', {
    buckets,
    selectedValue: unlisted,
    fallbackBucket,
    explicitSelection: true,
});
const unlistedResult = {
    harness: elements.get('cc-harness-inline').value,
    model: elements.get('cc-model-inline').value,
    label: elements.get('cc-model-inline').options[0].textContent,
};

ctx._syncCascadeSlot('cc-model-inline', {
    buckets,
    selectedValue: 'sonnet',
    fallbackBucket: null,
    explicitSelection: true,
});
const listedResult = {
    harness: elements.get('cc-harness-inline').value,
    model: elements.get('cc-model-inline').value,
};
process.stdout.write(JSON.stringify({ unlistedResult, listedResult }));
"""
    res = subprocess.run([node, "-e", script], input=cascade_js, capture_output=True, text=True, encoding="utf-8", timeout=15, check=True)
    out = json.loads(res.stdout)
    assert out["unlistedResult"]["harness"] == "fallback:saved"
    assert out["unlistedResult"]["model"] == "claude-retired-custom-9"
    assert out["unlistedResult"]["label"] == "claude-retired-custom-9 (not in discovered list)"
    assert "(currently unavailable)" not in out["unlistedResult"]["label"]
    assert out["listedResult"]["harness"] == "claude"
    assert out["listedResult"]["model"] == "sonnet"


def test_historical_harness_label_prefers_message_model_over_current_mode():
    from tests.js_model_registry import evaluate
    assert evaluate("[_agentKindForModel('goose:openrouter:z-ai/glm-5.2', {mode:'codex'}), _agentKindForModel('codex-gpt-5.6-sol', {mode:'goose'})]") == ["goose", "codex"]


def test_antigravity_only_accepts_provider_confirmed_model_identity():
    # The Claude generation lives in its own module; read every generation source.
    source = (REPO / "server.py").read_text(encoding="utf-8") + "".join(
        path.read_text(encoding="utf-8")
        for path in sorted((REPO / "exo" / "generation").glob("*.py"))
    )

    assert 'evt.get("model_confirmed", True)' in source
    assert '"stage": "model_confirmation"' in source
    assert "Antigravity model mismatch" in source


def test_unknown_selector_has_no_implicit_harness():
    import server

    assert server._mode_for_cc_model("not-a-provider-selector") is None
    assert server._mode_for_cc_model("claude-opus-4-6") == "claude"
    assert server._mode_for_cc_model("gemini:gemini-3.7-flash-high") == "gemini"
    assert server._mode_for_cc_model("codex-gpt-5.6-sol") == "codex"
    assert server._mode_for_cc_model("goose:openrouter:z-ai/glm-5.2") == "goose"


@pytest.mark.asyncio
async def test_conversation_update_rejects_unknown_selector(tmp_database):
    from exo.core import database as db
    import server

    conv = await db.create_conversation("Selector Contract", mode="claude")
    with pytest.raises(server.HTTPException) as exc:
        await server.api_update_conversation(
            conv["id"], {"cc_model": "not-a-provider-selector"}
        )

    assert exc.value.status_code == 400
    assert "Unknown model selector" in exc.value.detail
    saved = await db.get_conversation(conv["id"])
    assert saved["cc_model"] == "sonnet"


@pytest.mark.asyncio
async def test_shared_handler_switch_back_replays_intervening_codex_turn(
    monkeypatch, tmp_database, tmp_path
):
    from exo.core import database as db
    import server

    conv = await db.create_conversation(
        "Claude A-B-A",
        mode="claude",
        project_dir=str(tmp_path),
    )
    await db.update_conversation_fields(
        conv["id"], cc_model="claude-opus-4-6", parallel_agents_enabled=1
    )
    conv = await db.get_conversation(conv["id"])
    u1 = await db.add_message(conv["id"], "user", "first")
    a1 = await db.add_message(
        conv["id"], "assistant", "old claude reply", parent_id=u1["id"],
        cc_session_id="claude-old",
    )
    await db.update_message_content(
        a1["id"], cc_session_mode="claude", cc_model_used="claude-opus-4-6"
    )
    u2 = await db.add_message(
        conv["id"], "user", "ask codex", parent_id=a1["id"]
    )
    c1 = await db.add_message(
        conv["id"], "assistant", "intervening codex reply", parent_id=u2["id"],
        cc_session_id="codex-middle",
    )
    await db.update_message_content(
        c1["id"], cc_session_mode="codex", cc_model_used="gpt-5.6-sol"
    )
    u3 = await db.add_message(
        conv["id"], "user", "back to claude", parent_id=c1["id"]
    )

    captured = {}

    async def fake_run_claude(prompt, *args, **kwargs):
        captured["prompt"] = prompt
        captured["resume_session_id"] = kwargs.get("resume_session_id")

        class Proc:
            pid = 9123
            returncode = 0

            async def wait(self):
                return 0

        async def events():
            yield {
                "type": "session_info",
                "session_id": "claude-new",
                "model": "claude-opus-4-6",
            }
            yield {"type": "text_delta", "text": "replayed"}
            yield {
                "type": "result",
                "session_id": "claude-new",
                "is_error": False,
                "result_text": "replayed",
            }

        return Proc(), events()

    monkeypatch.setattr(server.claude_client, "run_claude", fake_run_claude)

    await server._handle_claude_generation(
        websocket=None,
        conv_id=conv["id"],
        conv=await db.get_conversation(conv["id"]),
        data={
            "action": "generate",
            "parent_id": u3["id"],
            "cc_model": "claude-opus-4-6",
        },
    )

    assert captured["resume_session_id"] is None
    assert "old claude reply" in captured["prompt"]
    assert "intervening codex reply" in captured["prompt"]
    assert "back to claude" in captured["prompt"]


@pytest.mark.asyncio
async def test_same_codex_native_continuation_neither_replays_nor_runs_handoff_gate(
    monkeypatch, tmp_database, tmp_path
):
    from exo.core import database as db
    import server

    conv = await db.create_conversation(
        "Codex native continuation",
        mode="codex",
        project_dir=str(tmp_path),
    )
    await db.update_conversation_fields(
        conv["id"], cc_model="gpt-6-astra", parallel_agents_enabled=1
    )
    conv = await db.get_conversation(conv["id"])
    u1 = await db.add_message(conv["id"], "user", "first request")
    a1 = await db.add_message(
        conv["id"],
        "assistant",
        "old codex reply",
        parent_id=u1["id"],
        cc_session_id="codex-native",
    )
    await db.update_message_content(
        a1["id"], cc_session_mode="codex", cc_model_used="gpt-6-astra"
    )
    u2 = await db.add_message(
        conv["id"], "user", "continue natively", parent_id=a1["id"]
    )
    captured = {}

    async def fail_sum_branch_tokens(*args, **kwargs):
        raise AssertionError("native Codex continuation must not run the replay gate")

    async def fake_run_codex(prompt, *args, **kwargs):
        captured["prompt"] = prompt
        captured["resume_session_id"] = kwargs.get("resume_session_id")

        class Proc:
            pid = 9124
            returncode = 0

            async def wait(self):
                return 0

        async def events():
            yield {
                "type": "session_info",
                "session_id": "codex-next",
                "model": "gpt-6-astra",
                "model_confirmed": True,
            }
            yield {"type": "text_delta", "text": "continued"}
            yield {
                "type": "result",
                "session_id": "codex-next",
                "is_error": False,
                "result_text": "continued",
            }

        return Proc(), events()

    monkeypatch.setattr(db, "sum_branch_tokens", fail_sum_branch_tokens)
    monkeypatch.setattr(server.codex_client, "run_codex", fake_run_codex)

    await server._handle_claude_generation(
        websocket=None,
        conv_id=conv["id"],
        conv=conv,
        data={
            "action": "generate",
            "parent_id": u2["id"],
            "cc_model": "gpt-6-astra",
        },
    )

    assert captured["resume_session_id"] == "codex-native"
    assert "first request" not in captured["prompt"]
    assert "old codex reply" not in captured["prompt"]
    assert captured["prompt"].endswith("continue natively")


@pytest.mark.asyncio
async def test_compact_handoff_does_not_search_past_provider_boundary(
    monkeypatch, tmp_database, tmp_path
):
    from exo.core import database as db
    import server

    conv = await db.create_conversation(
        "Compact A-B-A", mode="claude", project_dir=str(tmp_path)
    )
    u1 = await db.add_message(conv["id"], "user", "first")
    a1 = await db.add_message(
        conv["id"], "assistant", "old claude", parent_id=u1["id"],
        cc_session_id="claude-old",
    )
    await db.update_message_content(
        a1["id"], cc_session_mode="claude", cc_model_used="claude-opus-4-6"
    )
    u2 = await db.add_message(conv["id"], "user", "switch", parent_id=a1["id"])
    c1 = await db.add_message(
        conv["id"], "assistant", "codex middle", parent_id=u2["id"],
        cc_session_id="codex-middle",
    )
    await db.update_message_content(
        c1["id"], cc_session_mode="codex", cc_model_used="gpt-5.6-sol"
    )
    u3 = await db.add_message(conv["id"], "user", "continue", parent_id=c1["id"])

    async def fail_run_claude(*args, **kwargs):
        raise AssertionError("compaction must not resurrect the old Claude session")

    monkeypatch.setattr(server.claude_client, "run_claude", fail_run_claude)

    result = await server._run_compact_handoff(
        conv["id"],
        await db.get_conversation(conv["id"]),
        u3["id"],
        "claude-opus-4-6",
        "high",
        str(tmp_path),
    )

    assert result == (None, None, None)


@pytest.mark.asyncio
@pytest.mark.parametrize("disposition", ["cancel", "interrupt"])
async def test_stop_before_first_token_preserves_queue_with_distinct_context_semantics(
    monkeypatch, tmp_database, tmp_path, disposition
):
    """Both stops preserve topology; only Interrupt preserves native context."""
    from exo.core import database as db
    import server

    conv = await db.create_conversation(
        "Cancel before token",
        mode="codex",
        project_dir=str(tmp_path),
    )
    await db.update_conversation_fields(
        conv["id"], cc_model="gpt-5.6-sol", parallel_agents_enabled=1
    )
    conv = await db.get_conversation(conv["id"])
    prompt = await db.add_message(conv["id"], "user", "slow first turn")
    stream_block = asyncio.Event()

    class Proc:
        pid = 0
        returncode = None

    async def fake_run_codex(*args, **kwargs):
        async def events():
            yield {
                "type": "session_info",
                "session_id": "codex-cancelled-session",
                "model": "gpt-5.6-sol",
                "model_confirmed": True,
                "model_attestation": {
                    "status": "verified",
                    "harness": "Codex app-server",
                    "requested_model": "gpt-5.6-sol",
                    "launch_model": "gpt-5.6-sol",
                    "effective_model": "gpt-5.6-sol",
                    "model_provider": "openai",
                    "source": "codex_app_server_thread_response",
                    "verification_level": "harness",
                },
            }
            await stream_block.wait()

        return Proc(), events()

    async def fake_cancel(_proc):
        _proc.returncode = -1

    async def no_ws(*args, **kwargs):
        return None

    monkeypatch.setattr(server.codex_client, "run_codex", fake_run_codex)
    monkeypatch.setattr(server.codex_client, "cancel_codex", fake_cancel)
    monkeypatch.setattr(server, "_ws_send", no_ws)

    task = asyncio.create_task(
        server._handle_claude_generation(
            None,
            conv["id"],
            conv,
            {"action": "generate", "parent_id": prompt["id"], "cc_model": "gpt-5.6-sol"},
        )
    )

    async def find_draft():
        children = await db.get_children(prompt["id"])
        return next(
            (message for message in children if message["role"] == "assistant"),
            None,
        )

    draft = await _wait_until(find_draft)

    async def session_is_recorded():
        message = await db.get_message(draft["id"])
        return message if message and message.get("model_attestation") else None

    # A draft is created before the provider process starts. This test covers
    # stopping after native session establishment but before model output, so
    # wait for the session event rather than racing the launch boundary.
    await _wait_until(session_is_recorded)
    queued = await db.add_message(
        conv["id"], "user", "queued after cancel", parent_id=draft["id"]
    )
    await db.enqueue_generation(
        queued["id"], conv["id"], draft["id"], settings={"cc_model": "gpt-5.6-sol"}
    )

    server._request_generation_stop(task, disposition)
    await asyncio.gather(task, return_exceptions=True)

    saved_draft = await db.get_message(draft["id"])
    saved_queue = await db.get_message(queued["id"])
    queue_rows = await db.list_queued_generations(conv["id"])
    assert saved_draft is not None
    if disposition == "interrupt":
        assert saved_draft["content"] == "[Turn interrupted before response]"
        assert saved_draft["cc_session_id"] == "codex-cancelled-session"
        assert saved_draft["cc_session_mode"] == "codex"
        assert saved_draft["turn_lifecycle_state"] == "interrupted"
    else:
        assert saved_draft["content"] == "[Turn cancelled; partial response discarded]"
        assert saved_draft["cc_session_id"] is None
        assert saved_draft["cc_session_mode"] is None
        assert saved_draft["content_blocks"] is None
        assert saved_draft["turn_lifecycle_state"] == "cancelled"
    attestation = json.loads(saved_draft["model_attestation"])
    assert attestation["session_continuity"] == "rebuilt"
    assert attestation["session_continuity_reason"] == "no_assistant_session"
    assert saved_queue is not None
    assert saved_queue["parent_id"] == draft["id"]
    assert [row["user_msg_id"] for row in queue_rows] == [queued["id"]]


@pytest.mark.asyncio
async def test_interrupt_retains_partial_tools_for_native_resume_while_cancel_discards_them(
    tmp_database,
):
    from exo.core import database as db
    import server
    from exo.context.provider_contract import select_resume_session

    conv = await db.create_conversation("Stop semantics", mode="codex")
    blocks = [
        {
            "type": "tool_use",
            "name": "Read",
            "tool_id": "tool-1",
            "input": '{"path":"notes.txt"}',
            "result": "retained tool result",
        }
    ]

    async def finalize(disposition: str, draft_id: int):
        task = asyncio.current_task()
        task._stop_disposition = disposition
        await server._finalize_user_stopped_generation(
            conv["id"],
            draft_id,
            partial_text="partial reasoning made visible",
            content_blocks=blocks,
            session_id=f"{disposition}-session",
            session_mode="codex",
            model_used="gpt-5.6-sol",
        )

    user_interrupt = await db.add_message(conv["id"], "user", "interrupt")
    interrupted = await db.add_message(
        conv["id"], "assistant", "draft", parent_id=user_interrupt["id"]
    )
    interrupt_task = asyncio.create_task(finalize("interrupt", interrupted["id"]))
    await interrupt_task
    interrupted = await db.get_message(interrupted["id"])
    assert interrupted["content"] == "partial reasoning made visible"
    assert "retained tool result" in interrupted["content_blocks"]
    assert interrupted["cc_session_id"] == "interrupt-session"
    assert select_resume_session(
        [user_interrupt, interrupted], "codex"
    ).session_id == "interrupt-session"

    user_cancel = await db.add_message(conv["id"], "user", "cancel")
    cancelled = await db.add_message(
        conv["id"], "assistant", "draft", parent_id=user_cancel["id"]
    )
    cancel_task = asyncio.create_task(finalize("cancel", cancelled["id"]))
    await cancel_task
    cancelled = await db.get_message(cancelled["id"])
    assert cancelled["content"] == "[Turn cancelled; partial response discarded]"
    assert cancelled["content_blocks"] is None
    assert cancelled["cc_session_id"] is None
    decision = select_resume_session([user_cancel, cancelled], "codex")
    assert decision.session_id is None
    assert decision.reason == "no_assistant_session"


def test_cancelled_no_work_placeholder_is_transparent_to_same_harness_resume():
    from exo.context.provider_contract import select_resume_session

    branch = [
        {"id": 1, "role": "user", "content": "first"},
        {"id": 2, "role": "assistant", "content": "completed",
         "cc_session_id": "goose-native", "cc_session_mode": "goose",
         "cc_model_used": "goose:openrouter:z-ai/glm-5.3-flash",
         "turn_lifecycle_state": "completed"},
        {"id": 3, "role": "user", "content": "cancel this"},
        {"id": 4, "role": "assistant",
         "content": "[Turn cancelled; partial response discarded]",
         "cc_session_id": None, "cc_session_mode": None,
         "content_blocks": None, "turn_lifecycle_state": "cancelled"},
        {"id": 5, "role": "user", "content": "continue after cancellation"},
    ]
    decision = select_resume_session(
        branch, "goose", target_model="goose:openrouter:z-ai/glm-5.3-flash",
        models_match=lambda recorded, target: recorded == target,
    )
    assert decision.session_id == "goose-native"
    assert decision.reason == "resume"
    assert decision.message_id == 2


def test_resume_rejected_recognizes_stream_limits_and_rollout_errors():
    from exo.context.provider_contract import resume_rejected

    assert resume_rejected('Codex app-server launch failed: Codex app-server stdout failed: Separator is not found, and chunk exceed the limit')
    assert resume_rejected('no rollout found for thread id 01a0df8c-4247-7662-99b3-0d9c3c8b3216')
    assert resume_rejected('Codex app-server stdout line exceeded buffer limit: ValueError: Separator is not found, and chunk exceed the limit')
    assert resume_rejected('session not found')
    assert resume_rejected('trajectory not found')
    assert resume_rejected('conversation not found')
    assert not resume_rejected('rate limit exceeded')
    assert not resume_rejected('invalid tool arguments')


@pytest.mark.parametrize('error,allowed', [
    ('quota exceeded', True), ('too many requests', True),
    ('usage limit exceeded', True), ('API error (attempt 1): request failed: stream idle timeout (5m0s): context deadline exceeded', True), ('quota exceeded: context window exceeded', False),
    ('quota exceeded: session not found', False),
])
def test_quota_resume_requires_terminal_evidence_and_valid_session(error, allowed):
    from exo.context.provider_contract import recovery_evidence
    assert not recovery_evidence('session', 'codex', error)['can_resume']
    assert recovery_evidence('session', 'codex', error, terminal_confirmed=True)['can_resume'] is allowed


def test_codex_thread_request_sets_exclude_turns_on_resume_and_fork():
    from exo.providers.codex_client import _codex_thread_request

    # Fresh session: thread/start does not set excludeTurns
    method, params = _codex_thread_request(
        cwd='/workspace',
        codex_model='o3',
        approval_policy='on-request',
        sandbox_mode='workspace-write',
    )
    assert method == 'thread/start'
    assert 'excludeTurns' not in params

    # Resumed session: thread/resume sets excludeTurns: True
    method, params = _codex_thread_request(
        cwd='/workspace',
        codex_model='o3',
        approval_policy='on-request',
        sandbox_mode='workspace-write',
        resume_session_id='sess-123',
    )
    assert method == 'thread/resume'
    assert params['excludeTurns'] is True
    assert params['threadId'] == 'sess-123'

    # Forked session: thread/fork sets excludeTurns: True
    method, params = _codex_thread_request(
        cwd='/workspace',
        codex_model='o3',
        approval_policy='on-request',
        sandbox_mode='workspace-write',
        resume_session_id='sess-123',
        fork_session=True,
    )
    assert method == 'thread/fork'
    assert params['excludeTurns'] is True
    assert params['threadId'] == 'sess-123'


def test_interrupted_foreign_turn_reports_the_harness_handoff_not_a_failure():
    """A usage-limited turn on another harness is a boundary, not a parse bug.

    The row's lifecycle used to win the ordering, so an interrupted Antigravity
    turn that followed Claude Code was stored as ``assistant_failed``. Nothing
    could have resumed it: the harness changed.
    """
    from exo.context.provider_contract import add_continuity_notice, select_resume_session

    branch = [
        {"id": 1, "role": "user", "content": "start"},
        _assistant(2, "claude", "claude-session", "claude-opus-5-5"),
        {"id": 3, "role": "user", "content": "keep going"},
        {
            "id": 4,
            "role": "assistant",
            "content": "partial\n\n[Turn interrupted: usage limit]",
            "cc_session_id": "agy-session",
            "cc_session_mode": "gemini",
            "cc_model_used": "gemini:claude-sonnet-5-5-high",
            "turn_lifecycle_state": "partial_failed",
        },
    ]

    decision = select_resume_session(branch, "claude")

    assert decision.session_id is None
    assert decision.reason == "provider_boundary"
    assert decision.message_id == 4
    notice = add_continuity_notice(
        "current task", decision, branch, "claude", target_model="claude-opus-5-5"
    )
    assert '<loom_handoff kind="harness">' in notice
    assert "Antigravity" in notice and "Claude Code" in notice


def test_session_mode_for_a_selector_matches_the_stored_launch_vocabulary():
    from exo.runtime.model_routing import session_mode_for_cc_model

    assert session_mode_for_cc_model("claude-opus-5-5") == "claude"
    assert session_mode_for_cc_model("sonnet") == "claude"
    assert session_mode_for_cc_model("gemini:gemini-3.7-flash-high") == "gemini"
    assert session_mode_for_cc_model("gpt-6-astra") == "codex"
    assert session_mode_for_cc_model("goose:openrouter:z-ai/glm-5.3-flash") == "goose"
    assert session_mode_for_cc_model("openrouter:anthropic/claude-sonnet-5.5") == "openrouter-claude"
    assert session_mode_for_cc_model("dream:claude-opus-5-5") == "dream-claude"
    # Umans and local llama launch through the Claude Code harness, so they keep
    # its session namespace exactly as the turn does.
    assert session_mode_for_cc_model("umans-coder") == "claude"


def test_continuity_preview_reports_fresh_resume_and_handoff():
    from exo.context.continuity_preview import preview_continuity

    fresh = preview_continuity([], "sonnet")
    assert fresh["kind"] == "fresh"
    assert fresh["reason"] == "no_assistant_session"
    # Every harness starts fresh the same way: the pill stays quiet for all of
    # them, not just the Claude Code route.
    for selector in ("gpt-6-astra", "gemini:gemini-3.7-flash-high",
                     "goose:openrouter:z-ai/glm-5.3-flash"):
        assert preview_continuity([], selector)["kind"] == "fresh"

    branch = [
        {"id": 1, "role": "user", "content": "start"},
        _assistant(2, "claude", "claude-session", "claude-opus-5-5"),
    ]
    resumed = preview_continuity(branch, "claude-opus-5-5")
    assert resumed["kind"] == "resume"
    assert resumed["reason"] == "resume"

    handoff = preview_continuity(branch, "gemini:claude-sonnet-5-5-high")
    assert handoff["kind"] == "rebuild"
    assert handoff["reason"] == "provider_boundary"
    assert handoff["source_harness"] == "Claude Code"
    assert handoff["target_harness"] == "Antigravity"


@pytest.mark.usefixtures("shipped_model_registry")
def test_continuity_preview_compares_goose_labels_like_the_turn_does():
    from exo.context.continuity_preview import preview_continuity

    branch = [
        {"id": 1, "role": "user", "content": "start"},
        _assistant(2, "goose", "goose-session", "goose:openrouter:z-ai/glm-5.3-flash"),
    ]

    same = preview_continuity(branch, "goose:openrouter:z-ai/glm-5.3-flash")
    assert same["kind"] == "resume"

    # Same backend and a non-shrinking window: Goose retargets the loaded session
    # with an ACP config option, so the composer must not promise a rebuild the
    # turn will not perform.
    upshifting = [
        {"id": 1, "role": "user", "content": "start"},
        _assistant(2, "goose", "goose-session", "goose:openrouter:z-ai/glm-5.2"),
    ]
    grew = preview_continuity(upshifting, "goose:openrouter:z-ai/glm-5.3-flash")
    assert grew["kind"] == "resume"
    assert grew["reason"] == "model_switch"

    # A smaller window cannot be proven to fit a native transcript, so the switch
    # takes the preparation path instead.
    shrank = preview_continuity(branch, "goose:openrouter:z-ai/glm-5.2")
    assert shrank["kind"] == "rebuild"
    assert shrank["reason"] == "model_boundary"

    # A backend change cannot be retargeted in place: it still rebuilds.
    cross_backend = preview_continuity(branch, "goose:llama:Qwen4-35B-A3B-UD-Q4_K_XL-00001-of-00002.gguf")
    assert cross_backend["kind"] == "rebuild"
    assert cross_backend["reason"] == "model_boundary"


def test_continuity_preview_judges_the_settled_turn_not_the_streaming_draft():
    from exo.context.continuity_preview import preview_continuity

    model = "goose:openrouter:z-ai/glm-5.3-flash"
    settled = {
        "id": 2, "role": "assistant", "content": "Done.", "turn_lifecycle_state": "completed",
        "cc_session_id": "goose-session", "cc_session_mode": "goose", "cc_model_used": model,
        "model_attestation": {"requested_model": model},
    }
    question = {"id": 3, "role": "user", "content": "next"}
    # The row a running Goose turn writes before its first output: no lifecycle yet.
    streaming_draft = {"id": 4, "role": "assistant", "content": "", "turn_lifecycle_state": None}
    # A turn that finished without producing anything still refuses to resume.
    finished_empty = {"id": 4, "role": "assistant", "content": "", "turn_lifecycle_state": "completed"}

    during_stream = preview_continuity([settled, question, streaming_draft], model)
    assert during_stream["kind"] == "resume"
    assert during_stream["boundary_message_id"] == 2

    empty = preview_continuity([settled, question, finished_empty], model)
    assert empty["kind"] == "rebuild"
    assert empty["reason"] == "assistant_empty"


def test_continuity_preview_skips_a_live_draft_that_already_streamed_text():
    from exo.context.continuity_preview import preview_continuity

    model = "goose:openrouter:z-ai/glm-5.3-flash"
    settled = {
        "id": 2, "role": "assistant", "content": "Done.", "turn_lifecycle_state": "completed",
        "cc_session_id": "goose-session", "cc_session_mode": "goose", "cc_model_used": model,
        "model_attestation": {"requested_model": model},
    }
    question = {"id": 3, "role": "user", "content": "next"}
    # Text is streaming, but the provider has not reported its session yet.
    streaming = {"id": 4, "role": "assistant", "content": "Partial answer", "turn_lifecycle_state": None}

    during = preview_continuity([settled, question, streaming], model, in_flight_ids={4})
    assert during["kind"] == "resume"
    assert during["boundary_message_id"] == 2

    # Without the registry, the same row is an unfinished turn with no session.
    unknown = preview_continuity([settled, question, streaming], model)
    assert unknown["kind"] == "rebuild"
    assert unknown["reason"] == "assistant_without_session"


def test_agy_continuity_notice_only_reassures_when_turn_boundary_verified_clean():
    from exo.context.provider_contract import add_continuity_notice, select_resume_session

    clean_meta = json.dumps({
        "turn_boundary": {
            "version": 1,
            "harness": "gemini",
            "verified": True,
            "killed_tasks": [],
            "interrupted_background_work": False,
        },
    })
    clean_branch = [
        {
            **_assistant(1, "gemini", "agy-1", "gemini-3.8-flash-high"),
            "generation_metadata": clean_meta,
        },
        {"id": 2, "role": "user", "content": "follow up"},
    ]
    clean_decision = select_resume_session(clean_branch, "gemini")
    clean_prompt = add_continuity_notice("follow up", clean_decision, clean_branch, "gemini")
    assert "no background tasks or child processes remained active at teardown" in clean_prompt
    assert "no prior tasks need checking or restarting" in clean_prompt
    assert "ignore" not in clean_prompt.lower()

    # Non-AGY harnesses must not receive the AGY server-restart notice explanation.
    codex_branch = [
        {
            **_assistant(1, "codex", "codex-1", "gpt-5.6-sol"),
            "generation_metadata": clean_meta,
        },
        {"id": 2, "role": "user", "content": "follow up"},
    ]
    codex_prompt = add_continuity_notice(
        "follow up", select_resume_session(codex_branch, "codex"), codex_branch, "codex"
    )
    assert "server-restart or stopped-tasks notice" not in codex_prompt

    # Unverified or missing metadata must stay neutral and make no false claim.
    unverified_branch = [
        {
            **_assistant(1, "gemini", "agy-unv", "gemini-3.8-flash-high"),
            "generation_metadata": json.dumps({
                "turn_boundary": {
                    "version": 1,
                    "harness": "gemini",
                    "verified": False,
                    "killed_tasks": [],
                    "interrupted_background_work": False,
                },
            }),
        },
        {"id": 2, "role": "user", "content": "follow up"},
    ]
    unverified_prompt = add_continuity_notice(
        "follow up", select_resume_session(unverified_branch, "gemini"), unverified_branch, "gemini"
    )
    assert "no prior tasks need checking" not in unverified_prompt

    # Killed background work at the boundary must be disclosed honestly on resume.
    killed_branch = [
        {
            **_assistant(1, "gemini", "agy-killed", "gemini-3.8-flash-high"),
            "generation_metadata": json.dumps({
                "turn_boundary": {
                    "version": 1,
                    "harness": "gemini",
                    "verified": True,
                    "killed_tasks": [
                        {"kind": "background_task", "id": "task-9", "command": "python dev_server.py"},
                    ],
                    "interrupted_background_work": True,
                },
            }),
        },
        {"id": 2, "role": "user", "content": "follow up"},
    ]
    killed_prompt = add_continuity_notice(
        "follow up", select_resume_session(killed_branch, "gemini"), killed_branch, "gemini"
    )
    assert "no prior tasks need checking" not in killed_prompt
    assert "terminated background work" in killed_prompt
    assert "task-9 (python dev_server.py)" in killed_prompt


@pytest.mark.asyncio
@pytest.mark.parametrize("interrupted", [False, True], ids=["clean-boundary", "killed-background"])
async def test_agy_turn_boundary_persists_generation_metadata_and_warns_user(
    monkeypatch, tmp_database, tmp_path, interrupted
):
    from unittest.mock import AsyncMock
    from exo.core import database as db
    from exo.context.provider_contract import add_continuity_notice, select_resume_session
    import server

    conv = await db.create_conversation("AGY turn boundary persistence", mode="gemini", project_dir=str(tmp_path))
    await db.update_conversation_fields(conv["id"], cc_model="gemini-3.8-flash-high", parallel_agents_enabled=1)
    user_1 = await db.add_message(conv["id"], "user", "run work")

    boundary = {
        "version": 1,
        "harness": "gemini",
        "verified": True,
        "killed_tasks": (
            [{"kind": "process", "pid": 4242, "name": "python.exe", "command": "python server.py"}]
            if interrupted else []
        ),
        "interrupted_background_work": interrupted,
    }
    captured_prompts = []
    ws_events = []

    class _FakeProc:
        pid = 999_990
        returncode = 0
        _loom_turn_boundary = boundary

        async def wait(self):
            return 0

    async def fake_run_gemini(prompt, *args, **kwargs):
        captured_prompts.append(prompt)

        async def events():
            yield {"type": "session_info", "session_id": "agy-s1", "model": "gemini-3.8-flash-high", "model_confirmed": True}
            yield {"type": "text_delta", "text": "Finished step."}
            yield {"type": "result", "is_error": False, "result_text": "Finished step.", "session_id": "agy-s1", "terminal_confirmed": True}

        return _FakeProc(), events()

    async def fake_ws_send(_cid, payload):
        ws_events.append(payload)

    monkeypatch.setattr(server.gemini_client, "run_gemini", fake_run_gemini)
    monkeypatch.setattr(server, "_ws_send", fake_ws_send)
    monkeypatch.setattr(server, "_ws_broadcast_all", AsyncMock())

    await server._handle_claude_generation(
        None,
        conv["id"],
        await db.get_conversation(conv["id"]),
        {"action": "generate", "parent_id": user_1["id"]},
    )

    leaf = await db.get_active_leaf(conv["id"])
    assert leaf["content"] == "Finished step."
    meta = json.loads(leaf["generation_metadata"])
    assert meta["turn_boundary"] == boundary

    warnings = [evt for evt in ws_events if evt.get("type") == "warning" and "background work" in (evt.get("text") or "")]
    if interrupted:
        assert len(warnings) == 1
        assert "python server.py" in warnings[0]["text"]
    else:
        assert warnings == []

    # Turn 2 continuity resolution reads persisted generation_metadata from DB branch.
    user_2 = await db.add_message(conv["id"], "user", "next turn", parent_id=leaf["id"])
    branch = await db.get_branch_to_root(user_2["id"])
    decision = select_resume_session(branch, "gemini")
    prompt_2 = add_continuity_notice("next turn", decision, branch, "gemini")
    if interrupted:
        assert "terminated background work" in prompt_2
        assert "python server.py" in prompt_2
    else:
        assert "no background tasks or child processes remained active at teardown" in prompt_2
