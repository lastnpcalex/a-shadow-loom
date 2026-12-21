/* Decorative canvases retain the original accessible heading text and actions. */
(function () {
    'use strict';
    let queued = false;
    const cache = new WeakMap();
    const observer = new ResizeObserver(schedule);
    function schedule() {
        if (queued) return;
        queued = true;
        requestAnimationFrame(() => { queued = false; refresh(); });
    }
    function refresh() {
        if (document.documentElement.dataset.loomTheme !== 'exoloom' || !window.EXOLettering) return;
        const headings = [...document.querySelectorAll('#btn-home, .modal h2, #view-home h1')];
        // Write every wrapper before the first measurement. A rect read between
        // writes forces a full-document layout, once per heading.
        for (const heading of headings) {
            heading.classList.add('exo-lettering');
            for (const node of [...heading.childNodes]) {
                if (node.nodeType !== Node.TEXT_NODE || !node.textContent.trim()) continue;
                const span = document.createElement('span'); span.className = 'exo-lettering-text';
                heading.insertBefore(span, node); span.appendChild(node);
                const canvas = document.createElement('canvas'); canvas.setAttribute('aria-hidden','true');
                span.appendChild(canvas); observer.observe(span);
            }
        }
        // The wrappers above are our own writes, not content changes. Drop their
        // records so the body observer does not schedule another refresh for them.
        mutations.takeRecords();
        const spans = headings.flatMap(heading => [...heading.querySelectorAll(':scope > .exo-lettering-text')]);
        // One measurement pass after all writes: a single layout for the whole batch.
        const rects = spans.map(span => span.getBoundingClientRect());
        spans.forEach((span, index) => {
            const canvas = span.querySelector('canvas');
            const rect = rects[index];
            if (!canvas || !rect.width || !rect.height) return;
            const text = [...span.childNodes].filter(n => n.nodeType === Node.TEXT_NODE).map(n => n.textContent).join('').trim();
            const dpr = Math.min(devicePixelRatio, 2), font = parseFloat(getComputedStyle(span).fontSize);
            // The line box is smaller than the chrome ink and its glow.
            // Keep layout unchanged, but give the raster room on all sides.
            const padding = font * .35;
            const width = rect.width + padding * 2, height = rect.height + padding * 2;
            const signature = `${text}/${rect.width}/${rect.height}/${font}/${dpr}/${document.fonts.status}`;
            if (cache.get(canvas) === signature) return;
            EXOLettering.draw(canvas, text, Math.ceil(width*dpr), Math.ceil(height*dpr),
                {size:font/height*100, width:rect.width/width*(span.parentElement.id === 'btn-home' ? 100 : 96)});
            cache.set(canvas, signature);
        });
        for (const heading of headings) heading.classList.add('exo-lettering-rendered');
    }
    window.EXOBranding = {refresh:schedule};
    // Only heading text matters here. Every other DOM change in the app (the boot
    // renders, the conversation list, ...) would otherwise schedule a refresh and
    // with it a forced layout.
    const headingSelector = '#btn-home, .modal h2, #view-home h1';
    const mutations = new MutationObserver(records => {
        if (records.some(record => (record.target.nodeType === Node.ELEMENT_NODE ? record.target : record.target.parentElement)?.closest(headingSelector))) schedule();
    });
    mutations.observe(document.body, {childList:true,subtree:true,characterData:true});
    document.fonts.load('900 24px Orbitron').then(() => { cache.delete(document.querySelector('#btn-home canvas')); schedule(); });
    schedule();
})();
