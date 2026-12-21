/**
 * Loom — Model attestation rendering
 *
 * Extracted verbatim from static/chat.js (formerly lines 7835-7996); classic script, globals preserved.
 * Responsibilities: Harness/model identity evidence labels and streaming badge updates.
 * Depends on: model-registry.js globals
 */

const _ATTESTATION_SOURCE_DEFAULTS = {
    codex_app_server_thread_response: ['Codex app-server', 'harness'],
    claude_code_system_init: ['Claude Code', 'harness'],
    anthropic_compatible_message_start: ['Claude Code', 'provider_response'],
    agy_cli_launch_arguments: ['Antigravity (agy)', 'launch'],
    antigravity_stream_init: ['Antigravity (agy)', 'harness'],
    goose_process_environment: ['Goose ACP', 'launch'],
    goose_acp_session_model_state: ['Goose ACP', 'harness'],
    hermes_acp_session_model_state: ['Hermes ACP', 'harness'],
    hermes_acp_set_model_ack: ['Hermes ACP', 'harness'],
    openrouter_request_accepted: ['OpenRouter API', 'launch'],
    openrouter_request_configuration: ['OpenRouter API', 'launch'],
    openrouter_stream_chunk: ['OpenRouter API', 'provider_response'],
    openrouter_completion_response: ['OpenRouter API', 'provider_response'],
    dream_request_configuration: ['Dream', 'launch'],
    llama_server_request_configuration: ['Llama Server', 'launch'],
};

function _harnessLabelForModel(model) {
    const kind = _agentKindForModel(model, null);
    if (kind === 'codex') return 'Codex app-server';
    if (kind === 'claude') return 'Claude Code';
    if (kind === 'gemini') return 'Antigravity (agy)';
    if (kind === 'goose') return 'Goose ACP';
    if (kind === 'hermes') return 'Hermes ACP';
    if (kind === 'openrouter') return 'OpenRouter API';
    if (kind === 'local') return 'Llama Server';
    if (kind === 'dream') return 'Dream';
    if (kind === 'umans') return 'Claude Code (Umans)';
    return '';
}

function _parseModelAttestation(value, modelFallback = '', sessionMode = '') {
    if (!value) return null;
    let parsed = value;
    if (typeof value === 'string') {
        try { parsed = JSON.parse(value); }
        catch { return null; }
    }
    if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) return null;

    // Attestations persisted before the cross-provider schema had source and
    // model evidence but no harness/verification fields. Recover those fields
    // from the evidence source so old verified Codex turns do not render as
    // "Unknown harness" (or inherit an unrelated current conversation mode).
    const att = { ...parsed };
    if (modelFallback && !att.requested_model && !att.launch_model && !att.effective_model) {
        att.requested_model = modelFallback;
    }
    const sourceDefaults = _ATTESTATION_SOURCE_DEFAULTS[att.source];
    const model = att.effective_model || att.launch_model || att.requested_model || '';
    const recoveryHarness = {goose: 'Goose ACP', codex: 'Codex app-server',
        claude: 'Claude Code', gemini: 'Antigravity (agy)',
        'openrouter-claude': 'Claude Code', 'dream-claude': 'Claude Code'
    }[att.session_recovery?.session_mode || sessionMode];
    if (!att.harness) {
        att.harness = sourceDefaults?.[0] || recoveryHarness
            || (model ? _harnessLabelForModel(model) : '') || 'Unknown harness';
    }
    if (!att.verification_level) {
        att.verification_level = sourceDefaults?.[1]
            || (att.status === 'verified' ? 'harness' : 'selection');
    }
    return att;
}

function _modelAttestationSourceLabel(source) {
    if (source === 'codex_app_server_thread_response') return 'Codex app-server thread response';
    if (source === 'claude_code_system_init') return 'Claude Code structured init';
    if (source === 'anthropic_compatible_message_start') return 'Anthropic-compatible response metadata';
    if (source === 'agy_cli_launch_arguments') return 'Antigravity launch arguments';
    if (source === 'antigravity_stream_init') return 'Antigravity structured init';
    if (source === 'goose_process_environment') return 'Goose process configuration';
    if (source === 'goose_acp_session_model_state') return 'Goose ACP session model state';
    if (source === 'hermes_acp_session_model_state') return 'Hermes ACP session model state';
    if (source === 'hermes_acp_set_model_ack') return 'Hermes ACP set-model acknowledgement';
    if (source === 'openrouter_request_accepted') return 'OpenRouter accepted request';
    if (source === 'openrouter_request_configuration') return 'OpenRouter request configuration';
    if (source === 'openrouter_stream_chunk') return 'OpenRouter response metadata';
    if (source === 'openrouter_completion_response') return 'OpenRouter completion response';
    if (source === 'openai_compatible_request_accepted') return 'OpenAI-compatible backend accepted request';
    if (source === 'dream_request_configuration') return 'Dream request configuration';
    if (source === 'llama_server_request_configuration') return 'llama-server request configuration';
    if (source === 'openai_compatible_stream_chunk') return 'OpenAI-compatible response metadata';
    if (source === 'openai_compatible_completion_response') return 'OpenAI-compatible completion response';
    if (source === 'local_mock_response') return 'Local mock response (no model proof)';
    if (source === 'loom_ui_selection') return 'Loom UI selection (not yet provider-confirmed)';
    return source || 'Unknown';
}

function _modelAttestationDisplayName(name) {
    if (!/\.gguf$/i.test(name)) return name;
    const filename = name.split(/[\\/]/).pop();
    return filename.replace(/-00001-of-\d{5}\.gguf$/i, '');
}

function _renderModelAttestation(value, modelFallback = '') {
    const att = _parseModelAttestation(value, modelFallback);
    if (!att) return '';
    const status = ['verified', 'mismatch', 'configured', 'unverified', 'requested'].includes(att.status)
        ? att.status : 'unverified';
    const model = att.effective_model || att.launch_model || att.requested_model || 'unknown model';
    const displayModel = _modelAttestationDisplayName(model);
    const harness = att.harness || 'Unknown harness';
    const continuity = att.session_continuity || '';
    const continuityReason = att.session_continuity_reason || '';
    // A branch with no prior assistant turn is not rebuilding anything: the
    // turn starts a new native session. `no_prior_session` is the older
    // spelling, kept for attestations already stored. Reasons that describe an
    // actual rebuild (failed turn, missing or foreign session) keep their
    // labels.
    const continuityLabel = continuityReason === 'no_prior_session' ? 'new session'
        : continuityReason === 'no_assistant_session' ? 'new session'
        : continuityReason === 'provider_boundary' ? 'harness handoff'
        : continuityReason === 'model_boundary' ? 'model handoff'
        : continuityReason === 'model_switch' ? 'model switched in session'
        : continuity === 'forked' ? 'native fork'
        : continuity === 'resumed' ? 'native resume'
        : continuity === 'rebuilt' ? 'history rebuild'
        : continuity;
    const preparation = att.preparation && typeof att.preparation === 'object'
        ? att.preparation : null;
    const preparationCalls = Array.isArray(preparation?.calls) ? preparation.calls : [];
    const preparationLabel = preparationCalls.length
        ? `${preparationCalls.length} call${preparationCalls.length === 1 ? '' : 's'} · ${preparation.status || 'unverified'}`
        : '';
    const mark = status === 'verified' ? '&#10003;'
        : status === 'mismatch' ? '&#10005;'
        : status === 'configured' ? '&#9671;'
        : status === 'requested' ? '&#8594;' : '?';
    const suffix = status === 'requested' ? ' requested'
        : status === 'mismatch' ? ' mismatch'
        : status === 'configured' ? ' configured'
        : status === 'unverified' ? ' unverified' : '';
    const rows = [
        ['Status', status],
        ['Harness', att.harness],
        ['UI selection', att.requested_model],
        ['Launch request', att.launch_model],
        ['Effective model', att.effective_model],
        ['Provider', att.model_provider],
        ['Verification', att.verification_level],
        ['Evidence', _modelAttestationSourceLabel(att.source)],
        ['Fallback', att.fallback_allowed === false ? 'disabled' : (att.fallback_allowed === true ? 'allowed' : '')],
        ['Thread', att.thread_id],
        ['Session continuity', continuityLabel],
        ['Continuity reason', att.session_continuity_reason],
        ['Source session', att.source_session_id],
        ['App server', att.app_server],
        ['Preparation', preparationLabel],
        ['Identity warning', att.identity_warning],
    ].filter(([, val]) => val !== undefined && val !== null && val !== '');
    const title = status === 'verified'
        ? `${model} was reported by ${harness}. Click for the full chain of custody.`
        : status === 'configured'
            ? `${harness} was configured for ${model}, but did not expose independent effective-model evidence.`
        : status === 'requested'
            ? `${model} was selected; provider identity has not been confirmed.`
            : `Model identity is ${status}. Click for details.`;
    const preparationRows = preparationCalls.map((call, index) => {
        const route = [call.harness, call.requested_model].filter(Boolean).join(' · ');
        const effective = call.effective_model ? ` → ${call.effective_model}` : '';
        return [`Preparation ${index + 1}`, `${route}${effective} · ${call.status || 'unverified'}`];
    });
    const panel = rows.concat(preparationRows).map(([key, val]) =>
        `<div><span>${escapeHtml(String(key))}</span><code>${escapeHtml(String(val))}</code></div>`
    ).join('');
    return `<details class="model-attestation model-attestation-${status}" title="${escapeHtml(title)}">` +
        `<summary><span class="model-attestation-full">${mark} ${escapeHtml(harness)} · ${escapeHtml(displayModel)}${escapeHtml(suffix)}` +
        `${continuityLabel ? ` · ${escapeHtml(continuityLabel)}` : ''}</span>` +
        `<span class="model-attestation-compact">${mark} ${escapeHtml(displayModel)}${escapeHtml(suffix)}</span></summary>` +
        `<div class="model-attestation-panel">${panel}</div>` +
        `</details>`;
}

function _updateStreamingModelAttestation(attestation, model = null) {
    if (!streamingDiv) return;
    const att = _parseModelAttestation(attestation, model || '');
    if (!att && !model) return;
    const role = streamingDiv.querySelector('.message-role');
    if (role) role.textContent = _assistantRoleLabelForModel(model, State.currentConv, att);
    const slot = streamingDiv.querySelector('.model-attestation-slot');
    if (slot && att) slot.innerHTML = _renderModelAttestation(att);
}
