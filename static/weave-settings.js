/* Conversation-local RP controls and exact-branch memory inspector. */
window.WeaveSettings = (() => {
    const numeric = {
        temperature: ['Temperature', 0, 2, .05], top_p: ['Top-p', .001, 1, .01],
        top_k: ['Top-k', 0, 1000, 1], min_p: ['Min-p', 0, 1, .01],
        repeat_penalty: ['Repetition penalty', .1, 2, .01],
        repeat_last_n: ['Repetition window (tokens; -1 = all)', -1, 262144, 1],
        presence_penalty: ['Presence penalty', -2, 2, .1],
        frequency_penalty: ['Frequency penalty', -2, 2, .1],
        seed: ['Seed (-1 = random)', -1, 2147483647, 1],
        reasoning_budget: ['Thinking budget (tokens)', 0, 32768, 1],
        context_tokens: ['Context budget (tokens)', 1024, 1000000, 1024],
    };
    const choices = {
        response_length: ['Response size', ['short', 'medium', 'long', 'free']],
        thinking: ['Thinking', ['auto', 'on', 'off']],
        reasoning_effort: ['Thinking effort (guidance)', ['low', 'medium', 'xhigh']],
        full_mode: ['Full Weave engine', ['world', 'legacy']],
    };
    let controls = {}, current = null, requestSerial = 0;
    const parse = value => typeof value === 'string' ? JSON.parse(value || '{}') : (value || {});
    function group(host, label, input) {
        const row = document.createElement('div'); row.className = 'form-group';
        const caption = document.createElement('label'); caption.textContent = label;
        caption.htmlFor = input.id; row.append(caption, input); host.append(row);
    }
    function build() {
        let host = document.getElementById('weave-controls');
        if (host) return host;
        host = document.createElement('div'); host.id = 'weave-controls';
        document.getElementById('cfg-overrides-weave').append(host);
        const note = document.createElement('p');
        note.id = 'weave-control-guidance';
        note.textContent = 'Blank controls inherit model defaults. Thinking and prose share the generation ceiling; response size is a writing preference.';
        host.append(note);
        const advanced = document.createElement('details');
        const summary = document.createElement('summary'); summary.textContent = 'Advanced sampling and cast'; advanced.append(summary);
        for (const [key, [label, options]] of Object.entries(choices)) {
            const input = document.createElement('select'); input.className = 'form-select'; input.id = `weave-${key}`;
            input.append(new Option('Inherit default', ''));
            for (const option of options) input.append(new Option(option, option));
            controls[key] = input;
            group(key === 'full_mode' ? advanced : host, label, input);
        }
        for (const [key, [label, min, max, step]] of Object.entries(numeric)) {
            const input = document.createElement('input'); input.type = 'number'; input.id = `weave-${key}`;
            input.min = min; input.max = max; input.step = step;
            controls[key] = input; group(key === 'temperature' ? host : advanced, label, input);
        }
        for (const [key, label] of [['cast', 'Optional cast (JSON: id, name, controller, pronouns, aliases)'],
                                    ['viewpoint', 'Viewpoint character id'], ['narration', 'Narration preference']]) {
            const input = document.createElement(key === 'cast' ? 'textarea' : 'input');
            input.id = `weave-${key}`;
            if (key === 'cast') { input.rows = 5; input.placeholder = '[{"id":"mara","name":"Mara","controller":"assistant","pronouns":"she/her"}]'; }
            controls[key] = input; group(advanced, label, input);
        }
        host.append(advanced);
        const reset = document.createElement('button'); reset.type = 'button'; reset.className = 'btn btn-secondary'; reset.textContent = 'Reset overrides';
        reset.onclick = () => {
            for (const input of Object.values(controls)) input.value = '';
            document.getElementById('cfg-weave-max-tokens').value = '';
            showToast('Defaults will apply when you save settings', 'info');
        };
        host.append(reset);
        const status = document.createElement('p'); status.id = 'weave-capabilities'; host.append(status);
        const verify = document.createElement('button'); verify.type = 'button'; verify.className = 'btn btn-secondary';
        verify.textContent = 'Verify thinking limit on local model';
        verify.title = 'Runs up to four small inference requests on the selected llama-server model.';
        verify.onclick = async () => {
            const conv = current; verify.disabled = true;
            try {
                await API.post(`/api/conversations/${conv.id}/weave/verify-budget`, {});
                if (current?.id === conv.id) { await load(conv); showToast('Thinking budget verified for this build and template', 'info'); }
            } catch (error) { showToast(error.message, 'error'); }
            finally { verify.disabled = false; }
        };
        host.append(verify);
        const memory = document.createElement('details');
        const memTitle = document.createElement('summary'); memTitle.textContent = 'Branch memory and generation details'; memory.append(memTitle);
        const refresh = document.createElement('button'); refresh.type = 'button'; refresh.className = 'btn btn-secondary'; refresh.textContent = 'Inspect selected branch';
        refresh.onclick = () => inspect(memory); memory.append(refresh);
        host.append(memory);
        return host;
    }
    async function load(conv) {
        if (!conv || conv.mode !== 'weave') return;
        build(); current = conv;
        const serial = ++requestSerial;
        const saved = parse(conv.weave_settings);
        const minimal = [true, 1, '1', 'true'].includes(conv.system_only);
        document.getElementById('weave-control-guidance').textContent = minimal
            ? 'Your system message controls style and length. Writing preferences below apply when compatible. Private OODA is optional continuity guidance; it does not enable model thinking. Thinking and the visible answer share the generation ceiling.'
            : 'Blank controls inherit model defaults. Thinking and prose share the generation ceiling; response size is a writing preference.';
        controls.response_length.options[0].textContent = minimal ? 'Inherit system message' : 'Inherit default';
        for (const [key, input] of Object.entries(controls)) {
            input.value = key === 'cast' ? (saved.cast ? JSON.stringify(saved.cast, null, 2) : '') : (saved[key] ?? '');
            input.disabled = false;
        }
        const ceiling = document.getElementById('cfg-weave-max-tokens');
        ceiling.value = saved.max_tokens ?? ''; ceiling.placeholder = State.config.weave_max_tokens ?? 2048;
        const status = document.getElementById('weave-capabilities'); status.textContent = 'Checking local model controls…';
        try {
            const data = await API.get(`/api/conversations/${conv.id}/weave/capabilities`);
            if (serial !== requestSerial) return;
            controls.thinking.options[0].textContent = minimal && data.capabilities?.thinking
                ? 'Inherit Minimal default' : 'Inherit model default';
            for (const [key, input] of Object.entries(controls)) {
                input.placeholder ||= String(data.effective?.[key] ?? '');
                if (!data.local || (['thinking', 'reasoning_effort', 'reasoning_budget'].includes(key) && !data.capabilities?.[key])) {
                    input.disabled = true;
                    input.title = 'Support has not been advertised by the loaded backend/template. Existing overrides are preserved until reset.';
                }
            }
            status.textContent = data.error ? `Could not verify controls: ${data.error}` :
                !data.local ? 'These controls require llama-server.' :
                `Local model: ${data.capabilities.tools ? 'world tools available' : 'world tools unverified; use legacy full Weave'}. Unsupported thinking controls are disabled.`;
            if (minimal && data.local && !data.error) {
                status.textContent = data.capabilities.thinking
                    ? `Effective thinking: ${data.effective?.thinking || 'auto'}. Minimal Weave defaults model thinking off unless you select a thinking control. On or auto can spend the generation ceiling before the visible answer; raise the ceiling if needed.`
                    : 'This backend does not advertise a thinking switch. Its reasoning may share the generation ceiling with the answer; raise the ceiling if the answer is cut short.';
            }
        } catch (error) { if (serial === requestSerial) status.textContent = `Could not verify controls: ${error.message}`; }
    }
    function read() {
        if (!current) return {};
        const saved = parse(current.weave_settings), result = {};
        for (const [key, input] of Object.entries(controls)) {
            const text = input.value.trim();
            // A disabled, pre-existing override is never silently removed.
            if (input.disabled && text && saved[key] !== undefined) { result[key] = saved[key]; continue; }
            if (!text) continue;
            if (!input.checkValidity()) throw new Error(`Invalid ${key}`);
            result[key] = key === 'cast' ? JSON.parse(text) : numeric[key] ? Number(text) : text;
        }
        const ceiling = document.getElementById('cfg-weave-max-tokens');
        if (ceiling.value.trim()) {
            if (!ceiling.checkValidity()) throw new Error('Invalid generation ceiling');
            result.max_tokens = Number(ceiling.value);
        }
        return result;
    }
    async function inspect(host) {
        host.querySelector('.weave-memory-content')?.remove();
        const body = document.createElement('div'); body.className = 'weave-memory-content'; host.append(body);
        const convId = current?.id;
        const leafId = State.loomCursor?.leaf_message_id;
        if (!leafId || State.currentConvId !== convId) { body.textContent = 'Select a story branch first.'; return; }
        try {
            const data = await API.get(`/api/conversations/${convId}/weave/memory?leaf_id=${leafId}`);
            if (current?.id !== convId || State.loomCursor?.leaf_message_id !== leafId) return;
            const note = document.createElement('p'); note.textContent = 'Corrections are pinned at this branch point. Existing cards remain editable in the state panel.'; body.append(note);
            for (const entity of Object.values(data.entities)) {
                const title = document.createElement('p'); title.textContent = `${entity.name} (${entity.id})`; body.append(title);
                for (const category of ['facts', 'beliefs', 'intentions', 'attempts']) {
                    for (const [field, record] of Object.entries(entity[category] || {})) {
                        const value = document.createElement('textarea'); value.rows = 2; value.value = typeof record.value === 'string' ? record.value : JSON.stringify(record.value);
                        const label = document.createElement('label'); label.textContent = `${category}: ${field}${record.pinned ? ' · pinned' : ''} · sources: ${(record.source_ids || []).join(', ') || 'base card'}`;
                        body.append(label, value);
                        const save = document.createElement('button'); save.type = 'button'; save.className = 'btn btn-secondary'; save.textContent = 'Save correction';
                        save.onclick = async () => {
                            save.disabled = true;
                            try {
                                if (State.currentConvId !== convId || State.loomCursor?.leaf_message_id !== leafId) throw new Error('Selected branch changed; inspect it again');
                                await API.put(`/api/conversations/${convId}/weave/memory`, {leaf_id: leafId, revision: data.revision,
                                    changes: [{entity_id: entity.id, name: entity.name, category, field, value: value.value,
                                               source_ids: [leafId], known_by: record.known_by || []}]});
                                await inspect(host);
                            } catch (error) { showToast(error.message, 'error'); save.disabled = false; }
                        };
                        body.append(save);
                    }
                }
            }
            if (!Object.keys(data.entities).length) body.append(document.createTextNode('No recorded memory yet.'));
            const message = State.messages?.find(m => m.id === leafId);
            if (message?.generation_metadata) {
                const pre = document.createElement('pre'); pre.textContent = JSON.stringify(parse(message.generation_metadata), null, 2); body.append(pre);
            }
        } catch (error) { body.textContent = error.message; }
    }
    return {load, read};
})();
