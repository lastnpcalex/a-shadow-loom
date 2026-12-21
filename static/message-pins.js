/* Message pins reuse persisted bookmarks; branch pins retain their own scope. */
document.addEventListener('DOMContentLoaded', () => {
    const toggle = document.getElementById('workspace-toggle-pins');
    const pane = document.createElement('aside');
    pane.id = 'workspace-message-pins';
    pane.setAttribute('aria-label', 'Leaves: saved messages');
    pane.hidden = true;
    document.getElementById('workspace-right').before(pane);
    const STARRED_KEY = 'exo-starred-leaves-v1';
    const readStarred = () => {
        try {
            const raw = JSON.parse(localStorage.getItem(STARRED_KEY) || '[]');
            return new Set(Array.isArray(raw) ? raw.map(Number).filter(Number.isFinite) : []);
        } catch (_) { return new Set(); }
    };
    const writeStarred = set => {
        try { localStorage.setItem(STARRED_KEY, JSON.stringify([...set])); } catch (_) {}
    };
    let starredLeaves = readStarred();
    let selectedPinId = null;
    let epoch = 0;
    let busy = false;
    let rendered = '';
    const close = () => {
        pane.hidden = true;
        ++epoch;
        toggle.setAttribute('aria-expanded', 'false');
    };
    window.closeWorkspaceLeaves = close;
    async function render({ force = false } = {}) {
        if (pane.hidden || busy) return;
        busy = true;
        const request = ++epoch;
        try {
            const pins = await API.get('/api/bookmarks');
            const messages = await Promise.all(pins.map(pin => API.get(`/api/bookmarks/${pin.id}/message`).catch(() => null)));
            if (request !== epoch || pane.hidden) return;
            const entries = [];
            pins.forEach((pin, index) => {
                const msg = messages[index];
                if (msg) entries.push({ pin, msg });
            });
            if (selectedPinId != null && !entries.some(entry => Number(entry.pin.id) === Number(selectedPinId))) {
                selectedPinId = null;
            }
            const signature = JSON.stringify([
                State.currentConvId,
                selectedPinId,
                [...starredLeaves].sort((a, b) => a - b),
                pins,
                messages,
            ]);
            if (!force && signature === rendered) return;
            rendered = signature;

            const currentConvId = State.currentConvId != null ? Number(State.currentConvId) : null;
            const thisTree = entries
                .filter(entry => currentConvId != null && Number(entry.pin.conversation_id) === currentConvId)
                .sort((a, b) => Number(starredLeaves.has(Number(b.pin.id))) - Number(starredLeaves.has(Number(a.pin.id))));
            const otherEntries = entries.filter(entry => currentConvId == null || Number(entry.pin.conversation_id) !== currentConvId);
            const starredOther = otherEntries.filter(entry => starredLeaves.has(Number(entry.pin.id)));
            const restOther = otherEntries.filter(entry => !starredLeaves.has(Number(entry.pin.id)));

            // Tree View-style pane header + subbar (h3 keeps exact 'Leaves' text contract)
            const header = document.createElement('div');
            header.className = 'leaves-pane-header';
            const titleWrap = document.createElement('div');
            titleWrap.className = 'leaves-pane-title-wrap';
            const pill = document.createElement('span');
            pill.className = 'leaves-brand-pill';
            pill.innerHTML = '<svg class="ws-nav-icon" viewBox="0 0 16 16" aria-hidden="true"><path d="M8 1.75L13.4 4.85v6.3L8 14.25 2.6 11.15v-6.3z"/><path d="M8 5v6M5.5 7.5L8 9.2l2.5-1.7"/></svg><span>Saved</span>';
            pill.setAttribute('aria-hidden', 'true');
            const title = document.createElement('h3');
            title.textContent = 'Leaves';
            titleWrap.append(pill, title);
            const closeBtn = document.createElement('button');
            closeBtn.type = 'button';
            closeBtn.className = 'leaves-pane-close';
            closeBtn.title = 'Close Leaves';
            closeBtn.setAttribute('aria-label', 'Close Leaves');
            closeBtn.textContent = '\u00d7';
            closeBtn.onclick = close;
            header.append(titleWrap, closeBtn);

            const subbar = document.createElement('div');
            subbar.className = 'leaves-pane-subbar';
            const summaryParts = [`${entries.length} saved`];
            if (thisTree.length) summaryParts.unshift(`${thisTree.length} in this tree`);
            const totalStarred = entries.filter(entry => starredLeaves.has(Number(entry.pin.id))).length;
            if (totalStarred) summaryParts.push(`${totalStarred} pinned`);
            subbar.textContent = summaryParts.join(' \u00b7 ');

            const body = document.createElement('div');
            body.className = 'leaves-pane-body';

            const inspector = document.createElement('div');
            inspector.className = 'leaves-pane-inspector';
            inspector.setAttribute('aria-live', 'polite');

            const buildCard = ({ pin, msg }) => {
                // The common renderer supplies role styling, Markdown, images and tool blocks.
                const card = createMessageElement(msg);
                card.removeAttribute('data-msg-id');
                card.querySelectorAll('[id]').forEach(node => node.removeAttribute('id'));
                card.querySelectorAll('.branch-slot').forEach(node => node.remove());
                const actions = card.querySelector('.message-actions');
                if (actions) {
                    actions.replaceChildren();
                    const action = (name, callback) => {
                        const button = document.createElement('button');
                        const icons = {'Go to message': '\u2197', Branch: '\u2325', Copy: '\u29c9', Edit: '\u270e', Unpin: '\u00d7'};
                        button.textContent = icons[name] || name;
                        button.title = name; button.setAttribute('aria-label', name);
                        button.onclick = async () => {
                            button.disabled = true;
                            try { await callback(); }
                            catch (error) { showToast(error.detail || error.message || 'Action failed', 'error'); }
                            finally { button.disabled = false; }
                        };
                        actions.append(button);
                    };
                    const land = async () => {
                        close();
                        if (Number(State.currentConvId) !== Number(pin.conversation_id)) await loadConversation(pin.conversation_id);
                        State._skipLoadOnChat = true; switchView('chat');
                        await switchToBranch(msg.id, msg.id, {exact: true});
                    };
                    action('Go to message', land);
                    action('Branch', async () => { await land(); await forkFromMessage(msg.id); });
                    action('Copy', () => navigator.clipboard.writeText(msg.content || ''));
                    if (msg.role === 'user') action('Edit', async () => { await land(); editMessage(msg.id); });
                    action('Unpin', async () => {
                        await API.del(`/api/bookmarks/${pin.id}`);
                        starredLeaves.delete(Number(pin.id));
                        writeStarred(starredLeaves);
                        if (Number(selectedPinId) === Number(pin.id)) selectedPinId = null;
                        State.bookmarks = (State.bookmarks || []).filter(item => item.id !== pin.id);
                        renderMessages(); refreshOpenBookmarksPanels(); render({ force: true });
                    });
                }
                return card;
            };

            const appendSection = (headingText, sectionEntries, sectionClass) => {
                if (!sectionEntries.length) return;
                const section = document.createElement('section');
                section.className = `leaves-section ${sectionClass}`;
                const head = document.createElement('div');
                head.className = 'leaves-section-head';
                const h4 = document.createElement('h4');
                h4.textContent = headingText;
                const countBadge = document.createElement('span');
                countBadge.className = 'leaves-section-count';
                countBadge.textContent = String(sectionEntries.length);
                head.append(h4, countBadge);
                section.appendChild(head);

                for (const entry of sectionEntries) {
                    const { pin, msg } = entry;
                    const isStarred = starredLeaves.has(Number(pin.id));
                    const isSelected = Number(selectedPinId) === Number(pin.id);
                    const row = document.createElement('div');
                    row.className = `workspace-branch-row leaves-row${isSelected ? ' is-selected' : ''}`;
                    row.dataset.leafPinId = pin.id;

                    const open = document.createElement('button');
                    open.type = 'button';
                    open.className = 'workspace-item';
                    if (isSelected) open.setAttribute('aria-current', 'true');
                    open.textContent = (pin.description || '').trim()
                        || (msg.content || '').replace(/\s+/g, ' ').trim().slice(0, 100)
                        || 'Saved message';
                    const detail = document.createElement('small');
                    detail.className = 'workspace-item-sub';
                    if (currentConvId != null && Number(pin.conversation_id) === currentConvId) {
                        const tag = document.createElement('span');
                        tag.className = 'workspace-tag tag-this-tree';
                        tag.textContent = 'this tree';
                        detail.appendChild(tag);
                    }
                    if (isStarred) {
                        const tag = document.createElement('span');
                        tag.className = 'workspace-tag tag-pinned';
                        tag.textContent = 'pinned';
                        detail.appendChild(tag);
                    }
                    const meta = document.createElement('span');
                    meta.className = 'workspace-item-meta';
                    meta.textContent = `${pin.conversation_title || 'Tree'} \u00b7 ${msg.role === 'user' ? 'You' : 'Assistant'}`;
                    detail.appendChild(meta);
                    open.append(detail);
                    open.onclick = async () => {
                        try {
                            close();
                            if (Number(State.currentConvId) !== Number(pin.conversation_id)) await loadConversation(pin.conversation_id);
                            State._skipLoadOnChat = true; switchView('chat');
                            await switchToBranch(msg.id, msg.id, {exact: true});
                        } catch (error) { showToast(error.detail || 'Could not open leaf', 'error'); }
                    };

                    const starBtn = document.createElement('button');
                    starBtn.type = 'button';
                    starBtn.className = `workspace-row-pin leaves-star-btn${isStarred ? ' active' : ''}`;
                    starBtn.textContent = isStarred ? '\u2605' : '\u2606';
                    starBtn.title = isStarred ? 'Unstar leaf' : 'Pin leaf';
                    starBtn.setAttribute('aria-label', starBtn.title);
                    starBtn.setAttribute('aria-pressed', String(isStarred));
                    starBtn.onclick = event => {
                        event.stopPropagation();
                        const id = Number(pin.id);
                        if (starredLeaves.has(id)) starredLeaves.delete(id);
                        else starredLeaves.add(id);
                        writeStarred(starredLeaves);
                        render({ force: true });
                    };

                    const preview = document.createElement('button');
                    preview.type = 'button';
                    preview.className = 'workspace-row-pin leaves-preview-btn';
                    preview.innerHTML = '<svg class="ws-chevron" viewBox="0 0 16 16" aria-hidden="true"><path d="M4 6l4 4 4-4"/></svg>';
                    preview.title = 'Preview saved message';
                    preview.setAttribute('aria-label', preview.title);
                    preview.setAttribute('aria-expanded', String(isSelected));
                    preview.onclick = event => {
                        event.stopPropagation();
                        selectedPinId = isSelected ? null : pin.id;
                        render({ force: true });
                    };

                    row.append(open, starBtn, preview);
                    section.appendChild(row);
                }
                body.appendChild(section);
            };

            if (!entries.length) {
                const empty = document.createElement('p');
                empty.className = 'leaves-empty';
                empty.textContent = 'Pin a message to Leaves using its hexagon button.';
                body.appendChild(empty);
            } else {
                appendSection('This tree', thisTree, 'leaves-this-tree-shelf');
                appendSection('Pinned leaves', starredOther, 'leaves-pinned-shelf');
                appendSection(thisTree.length || starredOther.length ? 'Other trees' : 'Saved leaves', restOther, 'leaves-other-section');
            }

            if (selectedPinId != null) {
                const selectedEntry = entries.find(entry => Number(entry.pin.id) === Number(selectedPinId));
                if (selectedEntry) {
                    const cardHead = document.createElement('div');
                    cardHead.className = 'leaves-inspector-head';
                    const headLabel = document.createElement('span');
                    headLabel.textContent = `${selectedEntry.pin.conversation_title || 'Tree'} \u00b7 ${selectedEntry.msg.role === 'user' ? 'You' : 'Assistant'}`;
                    const closePreview = document.createElement('button');
                    closePreview.type = 'button';
                    closePreview.className = 'leaves-inspector-close';
                    closePreview.textContent = '\u00d7';
                    closePreview.title = 'Close preview';
                    closePreview.setAttribute('aria-label', 'Close preview');
                    closePreview.onclick = () => { selectedPinId = null; render({ force: true }); };
                    cardHead.append(headLabel, closePreview);
                    inspector.append(cardHead, buildCard(selectedEntry));
                }
            }

            pane.replaceChildren(header, subbar, body, inspector);
        } catch (error) { showToast(error.detail || 'Could not load pinned messages', 'error'); }
        finally { busy = false; }
    }
    toggle.onclick = () => {
        if (!pane.hidden) { close(); return; }
        pane.hidden = false;
        if (typeof workspaceSetOpen === 'function') {
            workspaceSetOpen('left', false, false);
            if (isMobileDevice() || window.innerWidth <= 1040) {
                workspaceSetOpen('right', false, false);
                if (typeof toggleBranchMapPane === 'function') toggleBranchMapPane(false);
                if (typeof toggleMycelialPane === 'function') toggleMycelialPane(false);
                _workspaceGoalsOpen = false;
                _closeAgentManager();
                syncWorkspaceLayout();
            }
        }
        toggle.setAttribute('aria-expanded', 'true');
        render();
    };
    document.addEventListener('keydown', event => { if (event.key === 'Escape') close(); });
    // Reflect pins and edits from this page and other devices while the panel is open.
    setInterval(async () => {
        if (document.hidden) return;
        if (State.currentView === 'chat') render();
        if (!(State.agentRuns || []).length) return;
        try {
            const saved = await API.get('/api/agent-notification-dismissals');
            for (const key of saved) _agentDismissals.add(key);
            renderAgentActivity();
        } catch (_) { /* Retry on the next refresh. */ }
    }, 5000);
});
