/* Instance-owned identity; activity icons return to this image when idle. */
(() => {
    'use strict';
    const status = document.getElementById('workspace-favicon-status');
    const input = document.getElementById('workspace-favicon-file');
    async function save(value) {
        try {
            const response = await fetch('/api/config', {
                method: 'PUT', headers: {'Content-Type': 'application/json'},
                body: JSON.stringify({workspace_favicon: value})
            });
            if (!response.ok) throw new Error('Could not save tab icon');
            const config = await response.json();
            if (State.config) State.config.workspace_favicon = config.workspace_favicon;
            _renderBrowserTabState();
            status.textContent = value ? 'Workspace tab icon saved.' : 'Default tab icon restored.';
        } catch (error) {
            status.textContent = error.message;
        }
    }
    input?.addEventListener('change', async () => {
        const file = input.files[0];
        if (!file) return;
        if (file.size > 256 * 1024 || !['image/png', 'image/jpeg', 'image/webp', 'image/x-icon', 'image/vnd.microsoft.icon'].includes(file.type)) {
            status.textContent = 'Choose a PNG, JPEG, WebP or ICO image up to 256 KB.';
            input.value = '';
            return;
        }
        const reader = new FileReader();
        reader.onload = () => void save(reader.result);
        reader.onerror = () => { status.textContent = 'Could not read image.'; };
        reader.readAsDataURL(file);
    });
    document.getElementById('workspace-favicon-reset')?.addEventListener('click', () => {
        input.value = '';
        void save('');
    });
})();
