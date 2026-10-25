"""Per-turn identity labels under Chromium; no live provider calls."""
import pytest

from tests.test_agent_activity_browser import activity_browser, open_conversation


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
