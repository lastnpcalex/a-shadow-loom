/**
 * Loom — Image attachments
 *
 * Extracted verbatim from static/app.js (formerly lines 4500-4647); classic script, globals preserved.
 * Responsibilities: Pending image previews and upload ownership.
 * Depends on: State, API, showToast
 */

// ── Image Upload (multi-image, max 5) ──
const MAX_PENDING_IMAGES = 5;

function clearPendingImages() {
    State.pendingImages = [];
    document.getElementById('file-input').value = '';
    const descInput = document.getElementById('describe-context');
    if (descInput) descInput.value = '';
    renderImagePreviews();
    saveComposerDraft();
}

function removePendingImage(index) {
    State.pendingImages.splice(index, 1);
    renderImagePreviews();
    saveComposerDraft();
}

function renderImagePreviews() {
    const container = document.getElementById('image-preview');
    const describeBar = document.getElementById('describe-context-bar');
    const hasImages = State.pendingImages.some(img => img.is_image);
    if (State.pendingImages.length === 0) {
        container.classList.add('hidden');
        container.innerHTML = '';
        if (describeBar) describeBar.classList.add('hidden');
        return;
    }
    container.classList.remove('hidden');
    // Show describe context bar only when images are attached
    if (describeBar) describeBar.classList.toggle('hidden', !hasImages);
    container.innerHTML = State.pendingImages.map((img, i) => `
        <div class="preview-thumb">
            ${img.is_image
                ? `<img src="${img.url}" alt="Preview ${i + 1}">`
                : `<div class="file-thumb" title="${escapeHtml(img.original_name || 'file')}">
                       <span class="file-thumb-icon">&#128196;</span>
                       <span class="file-thumb-name">${escapeHtml((img.original_name || 'file').slice(-20))}</span>
                   </div>`}
            <button class="btn-remove-thumb" data-idx="${i}" aria-label="Remove ${escapeHtml(img.original_name || 'attachment')}">&#x2715;</button>
        </div>
    `).join('') + `<span class="preview-count">${State.pendingImages.length}/${MAX_PENDING_IMAGES}</span>`;

    container.querySelectorAll('.btn-remove-thumb').forEach(btn => {
        btn.addEventListener('click', () => removePendingImage(parseInt(btn.dataset.idx)));
    });
}

let _attachmentUploads = 0;
const _attachmentUploadsByOwner = new Map();
function attachmentOwner() {
    return {key: State.currentConvId == null ? 'exo-casual-draft'
        : _composerDraftStorageKey(State.currentConvId, State.loomCursor),
        draftId: typeof _casualDraftId !== 'undefined' ? _casualDraftId : null};
}
function attachmentOwnerId(owner) { return `${owner.key}:${owner.key === 'exo-casual-draft' ? owner.draftId : ''}`; }
function pendingAttachmentUploads() { return _attachmentUploadsByOwner.get(attachmentOwnerId(attachmentOwner())) || 0; }
async function attachImage(file, owner = attachmentOwner()) {
    const ownerKey = owner.key, casualDraftId = owner.draftId;
    const current = attachmentOwner();
    const sameOwner = attachmentOwnerId(owner) === attachmentOwnerId(current);
    const savedDraft = JSON.parse(sessionStorage.getItem(ownerKey) || '{}');
    const completed = sameOwner ? State.pendingImages.length
        : (savedDraft[ownerKey === 'exo-casual-draft' ? 'images' : 'pendingImages'] || []).length;
    const ownerId = attachmentOwnerId(owner);
    if (completed + (_attachmentUploadsByOwner.get(ownerId) || 0) >= MAX_PENDING_IMAGES) {
        showToast(`Max ${MAX_PENDING_IMAGES} attachments allowed`, 'error');
        return;
    }
    // Show uploading placeholder
    if (sameOwner) saveComposerDraft();
    _attachmentUploads++;
    _attachmentUploadsByOwner.set(ownerId, (_attachmentUploadsByOwner.get(ownerId) || 0) + 1);
    const container = document.getElementById('image-preview');
    if (sameOwner) container.classList.remove('hidden');
    const placeholder = document.createElement('div');
    placeholder.className = 'preview-thumb upload-placeholder';
    placeholder.innerHTML = '<div class="upload-spinner"></div><span class="upload-label">Uploading…</span>';
    if (sameOwner) container.appendChild(placeholder);
    try {
        const result = await API.upload(file);
        const attachment = {
            path: result.path, url: result.url,
            is_image: result.is_image !== false,
            original_name: result.original_name || file.name,
        };
        const currentKey = State.currentConvId == null ? 'exo-casual-draft'
            : _composerDraftStorageKey(State.currentConvId, State.loomCursor);
        if (ownerKey === currentKey && (ownerKey !== 'exo-casual-draft'
            || State.currentView === 'chat' && casualDraftId === _casualDraftId)) {
            State.pendingImages.push(attachment);
            saveComposerDraft();
        } else {
            // A phone upload can finish after branch navigation. Keep it with
            // its original composer rather than attaching it to another chat.
            const saved = JSON.parse(sessionStorage.getItem(ownerKey) || '{}');
            const field = ownerKey === 'exo-casual-draft' ? 'images' : 'pendingImages';
            if (ownerKey !== 'exo-casual-draft' || casualDraftId === saved.draft_id) {
                saved[field] = [...(saved[field] || []), attachment];
                sessionStorage.setItem(ownerKey, JSON.stringify(saved));
                showToast('Upload saved with the original chat draft.', 'info');
            } else {
                showToast('The original draft was replaced. Attach the file again in this chat.', 'warning');
            }
        }
    } catch (err) {
        showToast('File upload failed', 'error');
    } finally {
        _attachmentUploads--;
        const remaining = (_attachmentUploadsByOwner.get(ownerId) || 1) - 1;
        if (remaining) _attachmentUploadsByOwner.set(ownerId, remaining);
        else _attachmentUploadsByOwner.delete(ownerId);
    }
    placeholder.remove();
    renderImagePreviews();
}

// Paste handler is registered in setupEventListeners via handleImagePaste

async function handleImageSelect(e) {
    const files = Array.from(e.target.files || []);
    if (files.length === 0) return;
    const owner = attachmentOwner();
    for (const file of files) {
        await attachImage(file, owner);
    }
    e.target.value = '';
}

async function handleImagePaste(e) {
    const items = e.clipboardData && e.clipboardData.items;
    if (!items) return;
    const files = [];
    for (const item of items) {
        if (item.type.startsWith('image/')) {
            const file = item.getAsFile();
            if (file) files.push(file);
        }
    }
    if (files.length > 0) {
        e.preventDefault();
        const owner = attachmentOwner();
        for (const file of files) {
            await attachImage(file, owner);
        }
    }
}
