"""Per-turn identity labels under Chromium; no live provider calls."""
import pytest

from tests.test_agent_activity_browser import activity_browser, open_conversation


async def test_local_gguf_pills_shorten_path_but_keep_identity_evidence(activity_browser):
    page, conv, _, assistant, _ = activity_browser
    await open_conversation(page, conv, assistant)
    model = r'C:\LlamaServer\models\Qwen4-35B-A3B-UD-Q4_K_XL-00001-of-00002.gguf'
    result = await page.evaluate('''({assistant, model}) => {
        const attestation = {status: 'mismatch', harness: 'Llama Server',
            launch_model: 'Qwen3.8-27B.gguf', effective_model: model};
        const message = createMessageElement({...assistant, cc_model_used: model,
            model_attestation: JSON.stringify(attestation)});
        return {
            tag: message.querySelector('.local-model-tag').textContent,
            badge: message.querySelector('.model-attestation summary').textContent,
            details: message.querySelector('.model-attestation-panel').textContent,
        };
    }''', dict(assistant=assistant, model=model))
    assert result['tag'] == '(Qwen4-35B-A3B-UD-Q4_K_XL)'
    assert 'Qwen4-35B-A3B-UD-Q4_K_XL mismatch' in result['badge']
    assert model not in result['badge']
    assert model in result['details'] and 'Qwen3.8-27B.gguf' in result['details']


@pytest.mark.parametrize("model,harness,label", [
    ("gemini-3.8-flash-high", "Antigravity (agy)", "Gemini"),
    ("gpt-6-astra", "Goose ACP", "Goose"),
    ("claude-sonnet-4-6", "Claude Code", "Claude"),
    ("gpt-6-astra", "OpenRouter API", "OpenRouter"),
    ("gpt-6-astra", "Codex app-server", "Codex"),
])
async def test_role_label_tracks_attestation_through_stream_and_repaint(
    activity_browser, model, harness, label,
):
    page, conv, user, assistant, _ = activity_browser
    await open_conversation(page, conv, assistant)
    attestation = dict(status="verified", harness=harness, effective_model=model)
    result = await page.evaluate("""({assistant, attestation}) => {
        State.currentConv.mode = 'codex';
        State.currentConv.cc_model = 'codex-gpt-6-sol';
        State.isStreaming = true;
        appendStreamingMessage('codex-gpt-6-sol');
        const role = () => streamingDiv.querySelector('.message-role').textContent;
        const before = role();
        _updateStreamingModelAttestation(null, 'gemini:gemini-3.8-flash-high');
        const admitted = role();
        _updateStreamingModelAttestation(attestation);
        const after = role();
        _updateStreamingModelAttestation(null);
        const afterEmptyUpdate = role();
        const pill = streamingDiv.querySelector('.model-attestation-slot').textContent;
        const rendered = createMessageElement({...assistant,
            cc_model_used: 'codex-gpt-6-sol',
            model_attestation: JSON.stringify(attestation)});
        const repainted = rendered.querySelector('.message-role').textContent;
        appendStreamingMessage('codex-gpt-6-sol', JSON.stringify(attestation), assistant.id);
        return {before, admitted, after, afterEmptyUpdate, pill, repainted, restored: role()};
    }""", dict(assistant=assistant, attestation=attestation))
    assert result["before"] == "Codex"
    assert result["admitted"] == "Gemini"
    assert result["after"] == label
    assert result["afterEmptyUpdate"] == label
    assert model in result["pill"]
    assert result["repainted"] == label
    assert result["restored"] == label


async def test_role_label_keeps_weave_character_and_claude_hosted_routes(activity_browser):
    page, conv, user, assistant, _ = activity_browser
    await open_conversation(page, conv, assistant)
    labels = await page.evaluate("""() => {
        const hosted = ['openrouter:anthropic/claude-sonnet-4.6', 'umans-minimax-m2.5', 'qwen.gguf']
            .map(model => _assistantRoleLabelForModel('codex-gpt-6-sol', {mode:'codex'}, {
                harness:'Claude Code', requested_model:model
            }));
        const character = getCharacterName();
        const weave = _assistantRoleLabelForModel('codex-gpt-6-sol', {mode:'weave'}, {
            harness:'Antigravity (agy)', effective_model:'gemini-3.8-flash-high'
        });
        return {hosted, character, weave};
    }""")
    assert labels["hosted"] == ["OpenRouter", "Umans", "Braid"]
    assert labels["weave"] == labels["character"]


async def test_legacy_failed_goose_does_not_inherit_current_claude_identity(activity_browser):
    page, conv, _, assistant, _ = activity_browser
    await open_conversation(page, conv, assistant)
    result = await page.evaluate('''assistant => {
        State.currentConv.mode = 'claude';
        State.currentConv.cc_model = 'sonnet';
        const model = 'goose:openrouter:z-ai/glm-5.2';
        const message = createMessageElement({...assistant, cc_model_used: model,
            cc_session_mode: 'goose', content: '[Error: OpenRouter monthly budget reached]',
            model_attestation: JSON.stringify({session_recovery: {session_mode: 'goose'}})});
        return {role: message.querySelector('.message-role').textContent,
            badge: message.querySelector('.model-attestation').textContent};
    }''', assistant)
    assert result['role'] == 'Goose'
    assert 'Goose ACP' in result['badge'] and 'goose:openrouter:z-ai/glm-5.2' in result['badge']
    assert 'Claude Code' not in result['badge']


async def test_legacy_failures_use_saved_route_or_unknown_after_selection_changes(activity_browser):
    page, conv, _, assistant, _ = activity_browser
    await open_conversation(page, conv, assistant)
    results = await page.evaluate('''assistant => {
        const cases = [
            ['codex', 'Codex app-server', 'Codex'],
            ['gemini', 'Antigravity (agy)', 'Gemini'],
            ['claude', 'Claude Code', 'Claude'],
            ['goose', 'Goose ACP', 'Goose'],
            ['openrouter-claude', 'Claude Code', 'Claude'],
            ['dream-claude', 'Claude Code', 'Claude'],
            ['', 'Unknown harness', 'Assistant'],
            ['local-model', 'Llama Server', 'Braid'],
        ];
        return cases.flatMap(([session, harness, role]) => [
            JSON.stringify({session_recovery: {session_mode: session}}), null, '{invalid'
        ].map(evidence => {
            State.currentConv.mode = 'claude';
            State.currentConv.cc_model = 'sonnet';
            State.currentConv.local_model = 'wrong-current.gguf';
            State.loadedModel = 'wrong-loaded.gguf';
            const model = session === 'local-model' ? 'saved-local.gguf' : null;
            const message = createMessageElement({...assistant, cc_model_used: model,
                cc_session_mode: session, content: '[Error: synthetic startup failure]',
                model_attestation: evidence});
            return {harness, role, model, tag: message.querySelector('.local-model-tag')?.textContent,
                actualRole: message.querySelector('.message-role').textContent,
                badge: message.querySelector('.model-attestation').textContent};
        }));
    }''', assistant)
    for result in results:
        assert result['actualRole'] == result['role']
        assert result['harness'] in result['badge']
        assert 'sonnet' not in result['badge']
        if result['model']:
            assert result['model'] in result['badge'] and result['model'] in result['tag']
            assert 'wrong-' not in result['tag']
        else:
            assert 'unknown model' in result['badge']
