/**
 * Loom — Streaming chunk, finalize and tool-block rendering
 *
 * Extracted verbatim from static/chat.js (formerly lines 7997-8377); classic script, globals preserved.
 * Responsibilities: Waiting spinner ticker, chunk buffer flush, finalize/remove streaming message, tool and thinking blocks.
 * Depends on: streamingDiv and timers declared in chat.js; formatContent (chat/markdown.js)
 */

let _streamWaitingTicker = null;
let _streamWaitingFrame = 0;
const _CLOTHO_SPINNER_INTERVAL_MS = 115;
const _CLOTHO_SPINNER_FRAMES = [
    '·           ·',
    ' ·         · ',
    '  ⠐       ⠂  ',
    '   ⠒     ⠚   ',
    '    ⠒⠤ ⠚⠤    ',
    '   ⠤⢎   ⡰⠤   ',
    '  ──⢎   ⡰──  ',
    '  ──⤹   ⤸──  ',
    ' ━━━⤹ ◈ ⤸━━━ ',
    ' ━━━⠤ ◈ ⠤━━━ ',
    ' ═════ ◈ ═════ ',
    ' ═════ ✦ ═════ ',
    ' ═════ ✧ ═════ ',
    ' ━━━⠤ ◈ ⤤━━━ ',
    ' ━━━⤸ ◈ ⤹━━━ ',
    '  ──⤸   ⤹──  ',
    '  ──⡰   ⢎──  ',
    '   ⠤⡰   ⢎⠤   ',
    '    ⠒⠤ ⠚⠤    ',
    '   ⠒     ⠚   ',
    '  ⠐       ⠂  ',
    ' ·         · ',
    '·           ·',
    '             ',
];
window.LoomActivityFrames = Object.freeze({loom: _loomFrames, clotho: _CLOTHO_SPINNER_FRAMES});

function _startStreamWaitingTicker() {
    if (_streamWaitingTicker) clearInterval(_streamWaitingTicker);
    _streamWaitingFrame = 0;
    const start = Date.now();
    const paint = () => {
        if (!streamingDiv) { _stopStreamWaitingTicker(); return; }
        const animEl = streamingDiv.querySelector('.stream-waiting-anim');
        const textEl = streamingDiv.querySelector('.stream-waiting-text');
        if (!animEl || !textEl) { _stopStreamWaitingTicker(); return; }
        animEl.textContent = _CLOTHO_SPINNER_FRAMES[_streamWaitingFrame];
        _streamWaitingFrame = (_streamWaitingFrame + 1) % _CLOTHO_SPINNER_FRAMES.length;
        const status = textEl.dataset.statusText || 'Waiting for first token…';
        // The elapsed clock belongs to .gen-timer. This line carries observed
        // facts only: a second, reconnect-local clock read as a different
        // duration beside the turn timer.
        const context = typeof State !== 'undefined' ? Number(State?._lastContextInfo?.total_tokens || 0) : 0;
        const started = typeof _streamStartTime === 'number' && _streamStartTime
            ? _streamStartTime : start;
        const elapsed = Math.floor((Date.now() - started) / 1000);
        const detail = [];
        if (context) detail.push(`${Math.round(context / 1000)}k ctx`);
        if (elapsed > 4 && /waiting for first token/i.test(status)) detail.push('no provider ETA');
        textEl.textContent = detail.length ? `${status} · ${detail.join(' · ')}` : status;
    };
    paint();
    _streamWaitingTicker = setInterval(paint, _CLOTHO_SPINNER_INTERVAL_MS);
}
function _stopStreamWaitingTicker() {
    if (_streamWaitingTicker) { clearInterval(_streamWaitingTicker); _streamWaitingTicker = null; }
}
function _removeStreamWaiting() {
    _stopStreamWaitingTicker();
    if (!streamingDiv) return;
    const el = streamingDiv.querySelector('.stream-waiting');
    if (el) el.remove();
    streamingDiv.querySelector('.stream-waiting-anim')?.remove();
    streamingDiv.querySelector('.looming-phase')?.classList.remove('hidden');
}

let _streamBuffer = '';
let _streamFlushTimer = null;

function appendStreamChunk(content) {
    // If the streamingDiv got detached (e.g. by a mid-stream renderMessages
    // that happens when loadMessages or reconstruct races with chunks),
    // drop the stale ref and ask the server for a snapshot so we can rebuild
    // without forcing the user to refresh the page.
    if (streamingDiv && !streamingDiv.isConnected) {
        streamingDiv = null;
    }
    if (!streamingDiv) {
        // Drop this chunk (server snapshot already contains it) and ask for
        // a fresh snapshot so the reconstruction path can rebuild the UI.
        // BUT: if reconstruction is already in flight (post-reconnect rebuild
        // from a prior generation_active), don't request another snapshot —
        // the in-flight loadMessages + _reconstructFromSnapshot will rebuild
        // the streamingDiv momentarily, and re-requesting now triggers a
        // generation_active → loadMessages → renderMessages loop that wipes
        // the streamingDiv before it can render anything.
        _droppedChunkCount++;
        if (State.isStreaming && State._streamIsOurBranch !== false && !State._reconstructing) {
            _requestSnapshotIfStreaming();
        }
        _streamBuffer = '';
        return;
    }
    _streamBuffer += content;
    // Throttle DOM updates to max every 50ms
    if (!_streamFlushTimer) {
        _streamFlushTimer = setTimeout(_flushStreamBuffer, 50);
    }
}

// Throttle scroll during streaming so rapid chunk flushes don't thrash layout.
let _lastStreamScrollAt = 0;
function _scrollDuringStream() {
    const now = Date.now();
    if (now - _lastStreamScrollAt < 250) return;
    _lastStreamScrollAt = now;
    scrollToBottom();
}

function _flushStreamBuffer() {
    _streamFlushTimer = null;
    if (streamingDiv && !streamingDiv.isConnected) {
        streamingDiv = null;
        if (State.isStreaming && State._streamIsOurBranch !== false && !State._reconstructing) {
            _requestSnapshotIfStreaming();
        }
        _streamBuffer = '';
        return;
    }
    if (!streamingDiv || !_streamBuffer) return;
    _removeStreamWaiting();
    const contentEl = streamingDiv.querySelector('.message-content');
    // Append text to the trailing streaming-text span. If the most recent
    // child is a tool block (or anything else), start a new span after it
    // so text that arrives after a tool call renders below the tool —
    // chronological order, no sentence-split-then-reassemble.
    let textSpan = null;
    for (let i = contentEl.children.length - 1; i >= 0; i--) {
        const child = contentEl.children[i];
        if (child.classList && child.classList.contains('streaming-text')) {
            textSpan = child;
            break;
        }
        if (child.classList && (child.classList.contains('tool-block') || child.classList.contains('cc-thinking'))) {
            break;
        }
    }
    if (!textSpan) {
        textSpan = document.createElement('span');
        textSpan.className = 'streaming-text';
        contentEl.appendChild(textSpan);
    }
    // Append-only: just tack on a text node with the new delta. O(1) per flush
    // regardless of total message size. We accept raw markdown chars visible
    // during the stream (no `**bold**` formatting until finalize) in exchange
    // for flushes that don't re-parse the entire message every 50ms.
    const delta = _streamBuffer;
    _streamBuffer = '';
    const prev = textSpan.dataset.rawContent || '';
    textSpan.dataset.rawContent = prev + delta;
    textSpan.appendChild(document.createTextNode(delta));
    // Keep cursor at the end
    const cursor = contentEl.querySelector('.typing-cursor');
    if (cursor && cursor !== contentEl.lastChild) contentEl.appendChild(cursor);
    _scrollDuringStream();
}

// Flush any buffered text deltas synchronously. Call this before appending a
// tool/thinking block: stream_chunk text is throttled through a 50ms timer,
// but tool_start fires immediately — without this, a tool block jumps ahead of
// text that arrived before it, splitting a sentence (even mid-word) around it.
function _flushStreamBufferNow() {
    if (_streamFlushTimer) {
        clearTimeout(_streamFlushTimer);
        _streamFlushTimer = null;
    }
    _flushStreamBuffer();
}

function finalizeStreamingMessage(msg, cost, {preserveViewport = false} = {}) {
    if (!streamingDiv) return;
    _stopGenTimer();
    _stopStreamWaitingTicker();

    // Cancel any pending incremental flush — we're about to do a full markdown
    // render in one pass, so a trailing setTimeout would just waste work.
    if (_streamFlushTimer) {
        clearTimeout(_streamFlushTimer);
        _streamFlushTimer = null;
    }
    _streamBuffer = '';

    // Replace the streaming div (which holds append-only raw text) with a
    // fully rendered message element. This is the ONE markdown parse pass per
    // turn — O(N) instead of O(N²) from per-chunk reparsing.
    const existingIdx = State.messages.findIndex(m => m.id === msg.id);
    if (existingIdx >= 0) State.messages[existingIdx] = msg;
    else State.messages.push(msg);
    const elapsed = _streamStartTime ? Math.round((Date.now() - _streamStartTime) / 1000) : 0;
    const newEl = createMessageElement(msg, cost, elapsed);
    const scroller = document.getElementById('messages-container');
    const scrollTop = scroller?.scrollTop;
    streamingDiv.replaceWith(newEl);
    streamingDiv = null;
    State._liveStreamDraft = null;
    if (preserveViewport) {
        if (scroller) scroller.scrollTop = scrollTop;
    } else scrollToBottom();
}

function removeStreamingMessage() {
    _stopGenTimer();
    _stopStreamWaitingTicker();
    if (streamingDiv) {
        streamingDiv.remove();
        streamingDiv = null;
    }
    _pendingLaunch = null;
    // Remove any draft messages remaining in the DOM
    document.querySelectorAll('.message-generating').forEach(el => {
        const msgId = el.dataset?.msgId;
        if (msgId && State.messages?.some(m =>
            String(m.id) === String(msgId) &&
            (m.content?.trim() || (Array.isArray(m.content_blocks) ? m.content_blocks.length : m.content_blocks) || m.turn_lifecycle_state)
        )) {
            el.classList.remove('message-generating');
            return;
        }
        el.remove();
    });
}

function _streamingMessageHasContent() {
    if (!streamingDiv) return false;
    _flushStreamBufferNow();
    const contentEl = streamingDiv.querySelector('.message-content');
    if (!contentEl) return false;
    const clone = contentEl.cloneNode(true);
    clone.querySelectorAll('.stream-waiting, .stream-waiting-anim, .typing-cursor')
        .forEach(el => el.remove());
    return clone.textContent.trim().length > 0
        || !!clone.querySelector('.tool-block, .cc-thinking, .ask-question-block')
        || !!streamingDiv.querySelector('.permission-prompt');
}

function markStreamingMessageInterrupted(errorMsg) {
    if (!streamingDiv) return false;
    if (!_streamingMessageHasContent()) return false;

    _stopGenTimer();
    _stopStreamWaitingTicker();
    _removeStreamWaiting();
    streamingDiv.classList.add('stream-interrupted');
    streamingDiv.querySelectorAll('.typing-cursor').forEach(el => el.remove());
    const footer = streamingDiv.querySelector('.stream-thinking-footer');
    if (footer) {
        footer.textContent = errorMsg ? `Interrupted: ${errorMsg}` : 'Interrupted';
    }
    return true;
}

// ── Claude Code: Tool + Thinking Blocks ──

function appendToolBlock(name, toolId, isOoda) {
    if (!streamingDiv) return;
    _flushStreamBufferNow();  // land any pending text before this block
    _removeStreamWaiting();
    // Add show-ooda class on first OODA block so they're visible during streaming
    if (isOoda && !streamingDiv.classList.contains('show-ooda')) {
        streamingDiv.classList.add('show-ooda');
    }
    const contentEl = streamingDiv.querySelector('.message-content');
    const block = document.createElement('div');
    block.className = 'tool-block expanded' + (isOoda ? ' ooda-block' : '');
    block.dataset.toolId = toolId;
    block.innerHTML = '<div class="tool-block-header">' +
        '<span class="tool-name">' + escapeHtml(name) + '</span>' +
        '<span class="tool-toggle">&#9662;</span>' +
        '</div>' +
        '<div class="tool-block-body">' +
        '<div class="tool-block-input"></div>' +
        '<div class="tool-block-result"></div>' +
        '</div>';
    block.querySelector('.tool-block-header').addEventListener('click', () => {
        block.classList.toggle('expanded');
        block.querySelector('.tool-toggle').textContent = block.classList.contains('expanded') ? '▾' : '▸';
    });
    contentEl.appendChild(block);
    scrollToBottom();
}

function appendToolInput(json, toolId) {
    if (!streamingDiv) return;
    const block = streamingDiv.querySelector(`.tool-block[data-tool-id="${toolId}"]`)
                || streamingDiv.querySelector('.tool-block:last-child');
    if (!block) return;
    const inputEl = block.querySelector('.tool-block-input');
    // Cap displayed input to prevent DOM overload
    if (inputEl.textContent.length < 3000) {
        inputEl.textContent += json;
    }
}

function finalizeToolBlock(result, toolId, imageUrl, isError) {
    if (!streamingDiv) return;
    const block = streamingDiv.querySelector(`.tool-block[data-tool-id="${toolId}"]`)
                || streamingDiv.querySelector('.tool-block:last-child');
    if (!block) return;
    const resultEl = block.querySelector('.tool-block-result');
    // Truncate long results for display
    const display = result.length > 2000 ? result.substring(0, 2000) + '\n... (truncated)' : result;
    const toolName = block.querySelector('.tool-name')?.textContent || '';
    const inputText = block.querySelector('.tool-block-input')?.textContent || '';
    const diffHtml = toolName === 'Edit' ? renderEditDiff(inputText, result) : null;
    if (diffHtml) {
        const inputEl = block.querySelector('.tool-block-input');
        if (inputEl) inputEl.textContent = '';
        resultEl.innerHTML = diffHtml;
    } else {
        resultEl.textContent = display;
    }

    // Show success/error indicator on the header
    const header = block.querySelector('.tool-block-header');
    if (header && !header.querySelector('.tool-status')) {
        const indicator = document.createElement('span');
        indicator.className = isError ? 'tool-status tool-error' : 'tool-status tool-success';
        indicator.textContent = isError ? '✗' : '✓';
        indicator.title = isError ? 'Failed' : 'Success';
        header.appendChild(indicator);
    }
    if (isError) block.classList.add('tool-errored');

    // If this tool produced an image, display it inline
    if (imageUrl) {
        const filename = decodeURIComponent(imageUrl.split('path=').pop() || '').split(/[/\\]/).pop() || 'image';
        const imgContainer = document.createElement('div');
        imgContainer.className = 'tool-image-result';
        const figure = document.createElement('figure');
        figure.className = 'detected-image-figure';
        const img = document.createElement('img');
        img.src = imageUrl;
        img.alt = filename;
        img.className = 'generated-image';
        img.addEventListener('click', () => {
            openImagePreviewModal(imageUrl, filename);
        });
        const caption = document.createElement('figcaption');
        caption.textContent = filename;
        figure.appendChild(img);
        figure.appendChild(caption);
        imgContainer.appendChild(figure);
        block.querySelector('.tool-block-body').appendChild(imgContainer);
        // Reading an existing image is looking, not producing: keep that
        // step collapsed. Screenshots and other tool-made images open.
        if (toolName !== 'Read') {
            block.classList.add('expanded');
            scrollToBottom();
            return;
        }
    }
    // Auto-collapse after result arrives
    block.classList.remove('expanded');
    block.querySelector('.tool-toggle').textContent = '▸';
    scrollToBottom();
}

function appendThinkingChunk(text) {
    if (!streamingDiv) return;
    _flushStreamBufferNow();  // land any pending text before this block
    _removeStreamWaiting();
    const contentEl = streamingDiv.querySelector('.message-content');
    // Find the LAST thinking block (if multiple exist) or create one if the last element isn't a thinking block
    let thinkingEl = contentEl.lastElementChild;
    if (!thinkingEl || !thinkingEl.classList.contains('cc-thinking')) {
        thinkingEl = document.createElement('div');
        thinkingEl.className = 'cc-thinking';
        thinkingEl.innerHTML = '<div class="cc-thinking-toggle">Thinking...</div>' +
            '<div class="cc-thinking-content"></div>';
        thinkingEl.querySelector('.cc-thinking-toggle').addEventListener('click', () => {
            const content = thinkingEl.querySelector('.cc-thinking-content');
            content.style.display = content.style.display === 'none' ? 'block' : 'none';
        });
        contentEl.appendChild(thinkingEl);
    }
    const thinkingContent = thinkingEl.querySelector('.cc-thinking-content');
    thinkingContent.textContent += text;
    scrollToBottom();
}
