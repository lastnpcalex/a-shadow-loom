/**
 * Loom — Markdown, LaTeX and system-tag formatting
 *
 * Extracted verbatim from static/chat.js (formerly lines 7479-7612); classic script, globals preserved.
 * Responsibilities: Sanitizer config, KaTeX substitution and formatContent().
 * Depends on: marked, DOMPurify, katex (CDN globals)
 */

const MARKDOWN_SANITIZE_CONFIG = {
    ADD_TAGS: ['button'],
    ADD_ATTR: ['data-code-action', 'aria-hidden'],
};

function sanitizeMarkdownHtml(raw) {
    return typeof DOMPurify !== 'undefined'
        ? DOMPurify.sanitize(raw, MARKDOWN_SANITIZE_CONFIG)
        : raw;
}

function renderLatexExpression(source, latex, displayMode) {
    if (typeof katex === 'undefined') return escapeHtml(source);
    try {
        return katex.renderToString(latex.trim(), {
            displayMode,
            throwOnError: false,
            strict: 'ignore',
            output: 'html',
        });
    } catch {
        return escapeHtml(source);
    }
}

function replaceLatexInTextSegment(segment, renderedMath) {
    const mathPattern = /(\$\$([\s\S]+?)\$\$|\\\[([\s\S]+?)\\\]|\\\(([\s\S]+?)\\\)|(^|[^\w\\])\$((?:\\.|[^\n$\\])+?)\$(?![\w]))/g;
    return segment.replace(mathPattern, (match, _all, dollarDisplay, bracketDisplay, parenInline, dollarPrefix, dollarInline) => {
        const displayLatex = dollarDisplay !== undefined ? dollarDisplay : bracketDisplay;
        const inlineLatex = parenInline !== undefined ? parenInline : dollarInline;
        const displayMode = displayLatex !== undefined;
        const latex = displayMode ? displayLatex : inlineLatex;
        if (!latex || !latex.trim()) return match;

        const prefix = dollarInline !== undefined ? dollarPrefix : '';
        const source = dollarInline !== undefined ? '$' + dollarInline + '$' : match;
        const token = 'LOOMMATHPLACEHOLDER' + renderedMath.length + 'END';
        renderedMath.push(renderLatexExpression(source, latex, displayMode));
        return prefix + token;
    });
}

function prepareMarkdownLatex(text, renderedMath) {
    const codePattern = /(```[\s\S]*?```|~~~[\s\S]*?~~~|`[^`\n]*(?:`|$))/g;
    let out = '';
    let last = 0;
    text.replace(codePattern, (match, _unused, offset) => {
        out += replaceLatexInTextSegment(text.slice(last, offset), renderedMath);
        out += match;
        last = offset + match.length;
        return match;
    });
    out += replaceLatexInTextSegment(text.slice(last), renderedMath);
    return out;
}

function parseMarkdownWithLatex(text) {
    const renderedMath = [];
    const prepared = prepareMarkdownLatex(text, renderedMath);
    let raw = marked.parse(prepared);
    renderedMath.forEach((html, i) => {
        raw = raw.replaceAll('LOOMMATHPLACEHOLDER' + i + 'END', html);
    });
    return sanitizeMarkdownHtml(raw);
}

function formatSystemMessageTags(text) {
    if (!text) return '';

    if (!text.includes('<SYSTEM_MESSAGE>') && !text.includes('[Tool Output]:')) {
        return text;
    }

    let processed = text;

    // Replace [Tool Output]: prefix followed by system message explanation
    processed = processed.replace(/\[Tool Output\]:\s*The following is a <SYSTEM_MESSAGE>[\s\S]*?pay attention to\.?/gi, '');

    // Replace standalone [Tool Output]: with a styled label/header
    processed = processed.replace(/\[Tool Output\]:/gi, '<strong class="tool-output-label">Tool Output:</strong>');

    // Replace <SYSTEM_MESSAGE>... </SYSTEM_MESSAGE> blocks
    const regex = /<SYSTEM_MESSAGE>([\s\S]*?)<\/SYSTEM_MESSAGE>/g;
    processed = processed.replace(regex, (match, inner) => {
        const msgMatch = inner.match(/\[Message\]\s+timestamp=([^\s]+)\s+sender=([^\s]+)\s+priority=([^\s]+)\s+content=([\s\S]*)/i);
        if (msgMatch) {
            const timestamp = msgMatch[1];
            const sender = msgMatch[2].toUpperCase();
            const priority = msgMatch[3];
            const content = msgMatch[4].trim();

            const cleanPriority = priority.replace(/^MESSAGE_PRIORITY_/i, '');
            const priorityClass = cleanPriority.toLowerCase();
            const cleanTime = timestamp.replace('T', ' ').replace('Z', ' UTC');

            let icon = 'ℹ️';
            if (priorityClass === 'high') icon = '🚨';
            else if (priorityClass === 'medium') icon = '⚠️';
            else if (sender === 'SYSTEM') icon = '⚙️';

            return `<div class="system-message-tag-block priority-${priorityClass}">
                <div class="system-message-tag-header">
                    <span class="system-message-tag-icon">${icon}</span>
                    <span class="system-message-tag-sender">${sender} NOTICE</span>
                    <span class="system-message-tag-priority ${priorityClass}">${cleanPriority}</span>
                    <span class="system-message-tag-time">${cleanTime}</span>
                </div>
                <div class="system-message-tag-content">${formatContent(content)}</div>
            </div>`;
        }

        return `<div class="system-message-tag-block">
            <div class="system-message-tag-content">${formatContent(inner.trim())}</div>
        </div>`;
    });

    return processed;
}

function formatContent(text) {
    if (!text) return '';
    text = formatSystemMessageTags(text);
    if (typeof marked !== 'undefined') {
        return parseMarkdownWithLatex(text);
    }
    // Fallback if marked not loaded
    let html = escapeHtml(text);
    html = html.replace(/\*\*(.+?)\*\*/g, '<strong>$1</strong>');
    html = html.replace(/(?<!\*)\*(?!\*)(.+?)(?<!\*)\*(?!\*)/g, '<em>$1</em>');
    const paras = html.split(/\n\n+/).filter(p => p.trim());
    if (paras.length === 0) return '';
    return paras.map(p => '<p>' + p.replace(/\n/g, '<br>') + '</p>').join('');
}
