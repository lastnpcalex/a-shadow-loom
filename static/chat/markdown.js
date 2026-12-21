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

// Formatting tags that Markdown authors/assistants may legitimately emit inline.
// Rawtext/RCDATA/form/unknown tags (e.g. <Title>, <script>, <style>, <textarea>,
// <input>, <TITLE_ID>) are excluded so DOMPurify never swallows or drops prose.
const ALLOWED_MARKDOWN_HTML_TAGS = new Set([
    'a', 'abbr', 'b', 'blockquote', 'br', 'caption', 'code', 'dd', 'del',
    'details', 'div', 'dl', 'dt', 'em', 'figcaption', 'figure',
    'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'hr', 'i', 'img', 'ins', 'kbd',
    'li', 'mark', 'ol', 'p', 'pre', 'q', 'rp', 'rt', 'ruby', 's', 'samp',
    'small', 'span', 'strong', 'sub', 'summary', 'sup', 'table', 'tbody',
    'td', 'tfoot', 'th', 'thead', 'tr', 'u', 'ul', 'wbr',
]);

function _escapeMarkdownHtmlText(str) {
    return String(str)
        .replace(/&/g, '&amp;')
        .replace(/</g, '&lt;')
        .replace(/>/g, '&gt;')
        .replace(/"/g, '&quot;');
}

function _isMarkdownAutolink(rawTag) {
    return /^<[a-zA-Z][a-zA-Z0-9+.-]{1,31}:[^\s<>]*>$/.test(rawTag)
        || /^<[^\s<>@]+@[^\s<>@]+\.[^\s<>@]+>$/.test(rawTag);
}

function _isAllowedMarkdownHtmlTag(rawTag, allowHtml) {
    if (_isMarkdownAutolink(rawTag)) return true;
    if (!allowHtml) return false;
    if (rawTag.startsWith('<!--')) return true;
    const m = rawTag.match(/^<\/?([a-zA-Z][a-zA-Z0-9-]*)(?=[\s/>]|$)/);
    return !!(m && ALLOWED_MARKDOWN_HTML_TAGS.has(m[1].toLowerCase()));
}

function _escapeDisallowedHtmlTagsInSegment(segment, allowHtml) {
    const tagPattern = /<!--[\s\S]*?(?:-->|$)|<\?[\s\S]*?(?:\?>|$)|<!\[CDATA\[[\s\S]*?(?:\]\]>|$)|<![A-Za-z][^>]*>|<\/?[a-zA-Z][a-zA-Z0-9-]*(?:\s+(?:[^>"']|"[^"]*"|'[^']*')*)?\s*\/?>/g;
    const out = segment.replace(tagPattern, (match) => (
        _isAllowedMarkdownHtmlTag(match, allowHtml) ? match : _escapeMarkdownHtmlText(match)
    ));
    const unclosedPattern = allowHtml
        ? /<(?=(?:title|textarea|style|script|xmp|iframe|noembed|noframes|noscript|plaintext)\b)/gi
        : /<(?=[a-zA-Z/!?])/g;
    return out.replace(unclosedPattern, '&lt;');
}

function _mapOutsideMarkdownCode(text, transform) {
    const codePattern = /(```[\s\S]*?```|~~~[\s\S]*?~~~|`[^`\n]*(?:`|$))/g;
    let out = '';
    let last = 0;
    text.replace(codePattern, (match, _unused, offset) => {
        out += transform(text.slice(last, offset));
        out += match;
        last = offset + match.length;
        return match;
    });
    out += transform(text.slice(last));
    return out;
}

function _escapeDisallowedHtmlInBlock(raw, allowHtml) {
    return _mapOutsideMarkdownCode(raw, (segment) => _escapeDisallowedHtmlTagsInSegment(segment, allowHtml));
}

// Escape disallowed block-opening tags (e.g. `<script>`, `<Title>` at line start)
// before lexing so Type-1 HTML blocks cannot swallow later code fences or spans.
function _escapeDisallowedBlockOpeners(text, allowHtml) {
    return _mapOutsideMarkdownCode(text, (segment) => segment.replace(
        /^( {0,3}(?:(?:>|[*+-]|\d+[.)])[ \t]+)*)(<!--[\s\S]*?(?:-->|$)|<\?[\s\S]*?(?:\?>|$)|<![A-Za-z][^>]*>|<\/?[a-zA-Z][a-zA-Z0-9-]*(?:\s+(?:[^>"'\n]|"[^"]*"|'[^']*')*)?\s*\/?>|<(?=(?:title|textarea|style|script|xmp|iframe|noembed|noframes|noscript|plaintext)\b))/gim,
        (full, prefix, opener) => (
            _isAllowedMarkdownHtmlTag(opener, allowHtml)
                ? full
                : prefix + _escapeMarkdownHtmlText(opener)
        )
    ));
}

function _sanitizeMarkdownHtmlTokens(tokens, allowHtml, rootLinks, depth = 0) {
    if (!Array.isArray(tokens)) return;
    for (let i = 0; i < tokens.length; i++) {
        const token = tokens[i];
        if (!token || typeof token !== 'object') continue;
        if (token.type === 'html') {
            if (token.block) {
                const src = token.raw ?? token.text ?? '';
                const escaped = _escapeDisallowedHtmlInBlock(src, allowHtml);
                if (escaped !== src && depth < 1) {
                    const relexed = marked.lexer(escaped);
                    if (Array.isArray(relexed)) {
                        if (rootLinks && relexed.links) Object.assign(rootLinks, relexed.links);
                        _sanitizeMarkdownHtmlTokens(relexed, allowHtml, rootLinks, depth + 1);
                        tokens.splice(i, 1, ...relexed);
                        i += relexed.length - 1;
                        continue;
                    }
                }
                if (escaped !== (token.text ?? '')) {
                    token.text = escaped;
                    if (token.raw != null) token.raw = escaped;
                }
            } else {
                const text = token.text ?? '';
                if (!_isAllowedMarkdownHtmlTag(text.trim(), allowHtml)) {
                    const escaped = _escapeMarkdownHtmlText(text);
                    token.text = escaped;
                    if (token.raw != null) token.raw = escaped;
                }
            }
            continue;
        }
        if (Array.isArray(token.tokens)) {
            _sanitizeMarkdownHtmlTokens(token.tokens, allowHtml, rootLinks, depth);
        }
        if (Array.isArray(token.items)) {
            for (const item of token.items) {
                if (item && Array.isArray(item.tokens)) {
                    _sanitizeMarkdownHtmlTokens(item.tokens, allowHtml, rootLinks, depth);
                }
            }
        }
        if (Array.isArray(token.header)) {
            for (const cell of token.header) {
                if (cell && Array.isArray(cell.tokens)) {
                    _sanitizeMarkdownHtmlTokens(cell.tokens, allowHtml, rootLinks, depth);
                }
            }
        }
        if (Array.isArray(token.rows)) {
            for (const row of token.rows) {
                if (!Array.isArray(row)) continue;
                for (const cell of row) {
                    if (cell && Array.isArray(cell.tokens)) {
                        _sanitizeMarkdownHtmlTokens(cell.tokens, allowHtml, rootLinks, depth);
                    }
                }
            }
        }
    }
}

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
    return _mapOutsideMarkdownCode(text, (segment) => replaceLatexInTextSegment(segment, renderedMath));
}

function parseMarkdownWithLatex(text, { allowHtml = true } = {}) {
    const renderedMath = [];
    const prepared = _escapeDisallowedBlockOpeners(prepareMarkdownLatex(text, renderedMath), allowHtml);
    let raw;
    if (typeof marked.lexer === 'function' && typeof marked.parser === 'function') {
        const tokens = marked.lexer(prepared);
        if (Array.isArray(tokens)) {
            _sanitizeMarkdownHtmlTokens(tokens, allowHtml, tokens.links, 0);
            raw = marked.parser(tokens);
        } else {
            raw = marked.parse(prepared);
        }
    } else {
        raw = marked.parse(prepared);
    }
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

function formatContent(text, options = {}) {
    if (!text) return '';
    const allowHtml = options.allowHtml !== false;
    if (allowHtml) {
        text = formatSystemMessageTags(text);
    }
    if (typeof marked !== 'undefined') {
        return parseMarkdownWithLatex(text, { allowHtml });
    }
    // Fallback if marked not loaded
    let html = escapeHtml(text);
    html = html.replace(/\*\*(.+?)\*\*/g, '<strong>$1</strong>');
    html = html.replace(/(?<!\*)\*(?!\*)(.+?)(?<!\*)\*(?!\*)/g, '<em>$1</em>');
    const paras = html.split(/\n\n+/).filter(p => p.trim());
    if (paras.length === 0) return '';
    return paras.map(p => '<p>' + p.replace(/\n/g, '<br>') + '</p>').join('');
}
