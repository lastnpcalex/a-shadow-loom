/**
 * Loom — Live stream draft model
 *
 * Extracted verbatim from static/chat.js (formerly lines 1315-1457); classic script, globals preserved.
 * Responsibilities: Mirrors the in-flight streaming message into State (text, thinking and tool blocks) so reconnects and branch switches can rebuild it.
 * Depends on: State, helpers in chat.js (_isOurBranch consumers)
 */

function _draftBlocks(value) {
    if (Array.isArray(value)) return value;
    if (typeof value === 'string' && value) {
        try {
            const parsed = JSON.parse(value);
            if (Array.isArray(parsed)) return parsed;
        } catch {}
    }
    return [];
}

function _blockTextLength(blocks) {
    return _draftBlocks(blocks).reduce((total, block) => {
        return total + String(block?.text || '').length
            + String(block?.input || '').length
            + String(block?.result || '').length;
    }, 0);
}

function _mergeLiveStreamDraftIntoState() {
    const live = State._liveStreamDraft;
    if (!live || live.id == null) return null;
    const idx = (State.messages || []).findIndex(m => _sameMessageId(m.id, live.id));
    if (idx < 0) {
        const queuedIndex = (State.messages || []).findIndex(message =>
            message?.queued && _sameMessageId(message.queue_after_draft_id, live.id)
        );
        if (queuedIndex >= 0) State.messages.splice(queuedIndex, 0, live);
        else State.messages.push(live);
        return live;
    }
    const fetched = State.messages[idx];
    if (['completed', 'cancelled', 'interrupted', 'failed', 'partial_failed'].includes(fetched.turn_lifecycle_state)
        || fetched.generation_ms != null) return fetched;
    if (String(fetched.content || '').length > String(live.content || '').length) {
        live.content = fetched.content;
    }
    if (_blockTextLength(fetched.content_blocks) > _blockTextLength(live.content_blocks)) {
        live.content_blocks = _draftBlocks(fetched.content_blocks);
    }
    if (!live.model_attestation && fetched.model_attestation) {
        live.model_attestation = fetched.model_attestation;
    }
    const selections = new Map(parseChatItems(fetched.chat_items).map(item => [item.id, item]));
    for (const item of parseChatItems(live.chat_items)) selections.set(item.id, item);
    if (fetched.chat_items != null || live.chat_items != null) live.chat_items = JSON.stringify([...selections.values()]);
    State._liveStreamDraft = { ...fetched, ...live };
    State.messages[idx] = State._liveStreamDraft;
    return State._liveStreamDraft;
}

function _ensureLiveStreamDraft(data = {}) {
    const draftId = data.draft_msg_id ?? State._followingDraftMsgId;
    if (draftId == null) return null;
    if (State._liveStreamDraft && _sameMessageId(State._liveStreamDraft.id, draftId)) {
        return _mergeLiveStreamDraftIntoState();
    }
    const existing = (State.messages || []).find(m => _sameMessageId(m.id, draftId));
    State._liveStreamDraft = {
        ...(existing || {}),
        id: draftId,
        conversation_id: State.currentConvId,
        role: 'assistant',
        parent_id: data.parent_id ?? existing?.parent_id ?? null,
        loom_thread_id: data.loom_thread_id
            ?? existing?.loom_thread_id
            ?? State.loomCursor?.thread_id
            ?? null,
        content: existing?.content || '',
        content_blocks: _draftBlocks(existing?.content_blocks),
        chat_items: existing?.chat_items ?? '[]',
        cc_model_used: data.cc_model || data.local_model || existing?.cc_model_used || '',
        session_continuity: data.session_continuity
            ?? existing?.session_continuity
            ?? null,
    };
    return _mergeLiveStreamDraftIntoState();
}

function _appendLiveDraftText(text) {
    const draft = _ensureLiveStreamDraft();
    if (!draft || !text) return;
    draft.content = (draft.content || '') + text;
    const blocks = _draftBlocks(draft.content_blocks);
    const last = blocks[blocks.length - 1];
    if (last?.type === 'text') last.text = (last.text || '') + text;
    else blocks.push({ type: 'text', text });
    draft.content_blocks = blocks;
}

function _appendLiveDraftThinking(text) {
    const draft = _ensureLiveStreamDraft();
    if (!draft || !text) return;
    const blocks = _draftBlocks(draft.content_blocks);
    const last = blocks[blocks.length - 1];
    if (last?.type === 'thinking') last.text = (last.text || '') + text;
    else blocks.push({ type: 'thinking', text });
    draft.content_blocks = blocks;
}

function _startLiveDraftTool(data) {
    const draft = _ensureLiveStreamDraft(data);
    if (!draft) return;
    const blocks = _draftBlocks(draft.content_blocks);
    blocks.push({
        type: 'tool_use',
        name: data.name || 'Tool',
        tool_id: data.tool_id || '',
        input: '',
        result: '',
    });
    draft.content_blocks = blocks;
}

function _liveDraftTool(toolId) {
    const draft = _ensureLiveStreamDraft();
    if (!draft) return null;
    const blocks = _draftBlocks(draft.content_blocks);
    draft.content_blocks = blocks;
    for (let i = blocks.length - 1; i >= 0; i--) {
        if (blocks[i]?.type === 'tool_use' && (!toolId || _sameMessageId(blocks[i].tool_id, toolId))) {
            return blocks[i];
        }
    }
    return null;
}

function _syncLiveDraftFromSnapshot(snap) {
    const draft = _ensureLiveStreamDraft(snap || {});
    if (!draft || !snap) return draft;
    if (String(snap.full_text || '').length > String(draft.content || '').length) {
        draft.content = snap.full_text;
    }
    if (_blockTextLength(snap.content_blocks) > _blockTextLength(draft.content_blocks)) {
        draft.content_blocks = _draftBlocks(snap.content_blocks);
    }
    if (snap.model_attestation) {
        draft.model_attestation = JSON.stringify(_parseModelAttestation(snap.model_attestation));
    }
    if (snap.time_to_first_token_ms != null) draft.time_to_first_token_ms = snap.time_to_first_token_ms;
    return draft;
}
