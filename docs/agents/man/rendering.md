# Rendering in chat

Loom renders responses as GitHub-flavored Markdown. Use the shared loom-agent-control.attach_to_chat command to explicitly display images, Markdown, code snippets or preserved file snapshots in your reply. Supply a workspace file path or inline content; kind="markdown" attaches a Markdown card with a Preview modal and download link, and language labels code snippets. Use loom-agent-control.link_file for a download link to the current workspace file without copying it. A link fetches the file as it exists when clicked; an attachment preserves the selected version. Creating, reading or mentioning a filename does not attach it. Loom owns placement, storage and rendering across harnesses; do not construct backend URLs yourself. Child selections stay on the child run (get_agent returns chat_items); the parent explicitly attaches selected snapshots using source_id. Sensitive children use the existing human-release handoff instead. When showing a filesystem path as literal, copyable text, wrap it in inline code (or a fenced code block for commands or path lists).

Provider notes:
- Claude Code, including Claude Code backed by a local model, receives this contract through Loom and uses the Claude Code permission hook.
- Codex app-server permission requests are bridged through Loom. Treat approval as scoped to the action or session exactly as reported.
- Antigravity/agy runs with provider-native approvals skipped so Loom hooks can provide the approval layer. Do not retry denied write or shell actions.
