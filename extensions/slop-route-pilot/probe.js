const route = document.querySelector('#route');
const button = document.querySelector('#ping');
const result = document.querySelector('#result');
const apiUrl = new URL('./api/ping', window.location.href);

route.textContent = `Script loaded at ${window.location.pathname}`;
button.disabled = false;
button.addEventListener('click', async () => {
    button.disabled = true;
    result.textContent = `Checking ${apiUrl.pathname}…`;
    try {
        const response = await fetch(apiUrl);
        if (!response.ok) throw new Error(`HTTP ${response.status}`);
        const reply = await response.json();
        if (!reply.ok || reply.service !== 'slop-route-probe') {
            throw new Error('Unexpected service response');
        }
        result.textContent = `API check passed via ${apiUrl.pathname}`;
    } catch (error) {
        result.textContent = `API check failed: ${error.message}`;
    } finally {
        button.disabled = false;
    }
});
