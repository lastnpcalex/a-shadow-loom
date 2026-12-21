"""Pure shell, git and Goose permission recognition.

Classifies bridged tool payloads without evaluating them: destructive shell
and git commands, unbounded scans, and low-risk Goose housekeeping tools.
Nothing here reads configuration, state or the running server.
"""
import json
import re


_COMMAND_KEYS = {"command", "cmd", "shell_command", "script"}
_TOOL_NAME_KEYS = {"name", "title", "tool_name", "toolName", "kind"}
_SHELL_TOOL_HINTS = (
    "bash",
    "shell",
    "cmd",
    "powershell",
    "terminal",
    "execute",
    "run_command",
)
_GOOSE_AUTO_ALLOW_TOOL_NAMES = {"tree"}
_DESTRUCTIVE_COMMAND_PATTERNS: tuple[tuple[re.Pattern, str], ...] = (
    (
        re.compile(r"(?i)\brm\s+-[^\s;&|]*r[^\s;&|]*"),
        "recursive rm is blocked",
    ),
    (
        re.compile(r"(?i)\b(?:remove-item|ri)\b[^\r\n;&|]*-(?:recurse|r)\b"),
        "recursive Remove-Item is blocked",
    ),
    (
        re.compile(r"(?i)\brm\b[^\r\n;&|]*-(?:recurse|r)\b"),
        "recursive PowerShell rm is blocked",
    ),
    (
        re.compile(r"(?i)\b(?:rd|rmdir)\b[^\r\n;&|]*/s\b"),
        "recursive rmdir/rd is blocked",
    ),
    (
        re.compile(r"(?i)\b(?:del|erase)\b[^\r\n;&|]*/s\b"),
        "recursive del/erase is blocked",
    ),
    (
        re.compile(r"(?i)\brobocopy\b[^\r\n;&|]*/(?:mir|purge)\b"),
        "robocopy mirror/purge is blocked",
    ),
)
_DESTRUCTIVE_GIT_PATTERNS: tuple[tuple[re.Pattern, str], ...] = (
    (
        re.compile(r"(?i)\bgit\s+clean\b[^\r\n;&|]*-[^\r\n;&|]*f"),
        "git clean can permanently remove untracked workspace files",
    ),
    (
        re.compile(r"(?i)\bgit\s+reset\b[^\r\n;&|]*--hard\b"),
        "git reset --hard discards tracked workspace changes",
    ),
    (
        re.compile(r"(?i)\bgit\s+restore\b"),
        "git restore overwrites current workspace content",
    ),
    (
        re.compile(r"(?i)\bgit\s+checkout\b[^\r\n;&|]*\s--(?:\s|$)"),
        "git checkout -- overwrites current workspace content",
    ),
    (
        re.compile(r"(?i)\bgit\s+stash\s+(?:drop|clear)\b"),
        "dropping Git stashes can destroy recoverable work",
    ),
    (
        re.compile(r"(?i)\bgit\s+branch\b[^\r\n;&|]*\s-D(?:\s|$)"),
        "git branch -D deletes an unmerged branch",
    ),
    (
        re.compile(r"(?i)\bgit\s+(?:checkout|switch)\b[^\r\n;&|]*(?:\s-f(?:\s|$)|--force\b|--discard-changes\b)"),
        "forced Git branch switching can discard workspace changes",
    ),
    (
        re.compile(r"(?i)\bgit\s+push\b[^\r\n;&|]*(?:--force(?:-with-lease|-if-includes)?\b|\s-f(?:\s|$))"),
        "force-pushing rewrites remote branch history",
    ),
    (
        re.compile(r"(?i)\bgit\s+push\b[^\r\n;&|]*\s(?::[^\s;&|]+|--delete\b)"),
        "deleting a remote Git branch changes shared history",
    ),
)
_DESTRUCTIVE_VERB_RE = re.compile(r"(?i)\b(?:rm|remove-item|ri|rd|rmdir|del|erase)\b")
_BROAD_TARGET_RE = re.compile(
    r"(?i)(?:^|\s)(?:"
    r"[A-Z]:[\\/](?:\s|$)"
    r"|[\\/](?:\s|$)"
    r"|\.{1,2}(?:\s|$)"
    r"|\*"
    r"|%USERPROFILE%"
    r"|%HOMEPATH%"
    r"|\$HOME"
    r"|\$PWD"
    r")"
)


def _iter_permission_dicts(value, *, _depth: int = 0):
    if _depth > 8:
        return
    if isinstance(value, dict):
        yield value
        for item in value.values():
            yield from _iter_permission_dicts(item, _depth=_depth + 1)
    elif isinstance(value, list):
        for item in value:
            yield from _iter_permission_dicts(item, _depth=_depth + 1)


def _iter_permission_strings(value, *, _depth: int = 0):
    if _depth > 8:
        return
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for key, item in value.items():
            if isinstance(key, str):
                yield key
            yield from _iter_permission_strings(item, _depth=_depth + 1)
    elif isinstance(value, list):
        for item in value:
            yield from _iter_permission_strings(item, _depth=_depth + 1)


def _permission_tool_names(tool_name: str, tool_input) -> set[str]:
    names = {str(tool_name or "").strip().lower()}
    for obj in _iter_permission_dicts(tool_input):
        for key in _TOOL_NAME_KEYS:
            value = obj.get(key)
            if isinstance(value, str) and value.strip():
                names.add(value.strip().lower())
    return names


def _extract_permission_command(tool_name: str, tool_input) -> str:
    if isinstance(tool_input, str):
        return tool_input if any(h in str(tool_name or "").lower() for h in _SHELL_TOOL_HINTS) else ""
    for obj in _iter_permission_dicts(tool_input):
        for key in _COMMAND_KEYS:
            value = obj.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
        for key in ("arguments", "input", "args"):
            value = obj.get(key)
            if isinstance(value, str) and value.strip():
                try:
                    parsed = json.loads(value)
                except json.JSONDecodeError:
                    continue
                if isinstance(parsed, dict):
                    for command_key in _COMMAND_KEYS:
                        command = parsed.get(command_key)
                        if isinstance(command, str) and command.strip():
                            return command.strip()
    raw_tool = str(tool_name or "")
    shell_prefixes = tuple(f"{hint} {chr(0x00B7)}" for hint in _SHELL_TOOL_HINTS)
    lowered = raw_tool.lower()
    for prefix in shell_prefixes:
        if lowered.startswith(prefix):
            return raw_tool.split(chr(0x00B7), 1)[1].strip()
    return ""


def _looks_like_shell_permission(tool_name: str, tool_input, command: str) -> bool:
    if command:
        return True
    return any(
        hint in name
        for name in _permission_tool_names(tool_name, tool_input)
        for hint in _SHELL_TOOL_HINTS
    )


def shell_command_text(tool_name: str, tool_input) -> str:
    """Command text of a shell-like permission request, or "" when the request is not a shell command."""
    command = _extract_permission_command(tool_name, tool_input)
    return command if _looks_like_shell_permission(tool_name, tool_input, command) else ""


def _has_unclosed_quote(command: str) -> bool:
    quote = ""
    escaped = False
    for ch in command:
        if escaped:
            escaped = False
            continue
        if ch in ("\\", "^", "`"):
            escaped = True
            continue
        if ch in ("'", '"'):
            if not quote:
                quote = ch
            elif quote == ch:
                quote = ""
    return bool(quote)


def _read_shell_word(text: str, start: int = 0) -> tuple[str, int]:
    """Read one shell-ish word without treating quoted payload text as code."""
    size = len(text)
    index = start
    while index < size and text[index].isspace():
        index += 1
    if index >= size:
        return "", size
    quote = text[index] if text[index] in ("'", '"') else ""
    if quote:
        index += 1
        begin = index
        while index < size:
            if text[index] == quote and (index == begin or text[index - 1] not in ("\\", "`")):
                return text[begin:index], index + 1
            index += 1
        return text[begin:], size
    begin = index
    while index < size and not text[index].isspace():
        index += 1
    return text[begin:index], index


def _split_shell_segments(command: str) -> list[str]:
    """Split command operators while preserving separators inside quotes."""
    segments: list[str] = []
    begin = 0
    quote = ""
    escaped = False
    for index, char in enumerate(command):
        if escaped:
            escaped = False
            continue
        if char in ("^", "`"):
            escaped = True
            continue
        if char in ("'", '"'):
            if not quote:
                quote = char
            elif quote == char:
                quote = ""
            continue
        if not quote and char in ";|&\r\n":
            segment = command[begin:index].strip()
            if segment:
                segments.append(segment)
            begin = index + 1
    tail = command[begin:].strip()
    if tail:
        segments.append(tail)
    return segments


def _strip_outer_shell_quotes(value: str) -> str:
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
        return value[1:-1].strip()
    return value


def _shell_payload(arguments: str, flags: set[str]) -> str:
    index = 0
    while index < len(arguments):
        word, end = _read_shell_word(arguments, index)
        if not word:
            break
        if word.lower() in flags:
            return _strip_outer_shell_quotes(arguments[end:])
        index = end
    return ""


def _effective_shell_segments(command: str, *, _depth: int = 0) -> list[str]:
    """Return executable command segments, unwrapping common shell launchers.

    Permission payloads from Codex commonly contain a full PowerShell wrapper.
    Safety checks must inspect the wrapped command, but never words inside an
    unrelated quoted argument such as a Git commit message.
    """
    if _depth > 5:
        return [command.strip()] if command.strip() else []
    effective: list[str] = []
    for segment in _split_shell_segments(command):
        executable, end = _read_shell_word(segment)
        basename = executable.replace("/", "\\").rsplit("\\", 1)[-1].lower()
        arguments = segment[end:].strip()
        payload = ""
        if basename in {"powershell", "powershell.exe", "pwsh", "pwsh.exe"}:
            payload = _shell_payload(arguments, {"-command", "-c", "-commandwithargs"})
        elif basename in {"cmd", "cmd.exe"}:
            payload = _shell_payload(arguments, {"/c", "/k"})
        elif basename in {"bash", "bash.exe", "sh", "sh.exe", "zsh", "zsh.exe"}:
            payload = _shell_payload(arguments, {"-c", "-lc"})
        if payload:
            effective.extend(_effective_shell_segments(payload, _depth=_depth + 1))
        else:
            effective.append(segment)
    return effective


def _unbounded_scan_reason(command: str) -> str:
    """Classify actual scan executables, never matching quoted argument text."""
    for segment in _effective_shell_segments(command):
        executable, end = _read_shell_word(segment)
        basename = executable.replace("/", "\\").rsplit("\\", 1)[-1].lower()
        arguments = segment[end:]
        if basename in {"tree", "tree.com"}:
            return "unbounded tree scan is blocked"
        if basename == "dir" and re.search(r"(?i)(?:^|\s)/s(?:\s|$)", arguments):
            return "unbounded dir /s scan is blocked"
        if basename in {"get-childitem", "gci", "ls"} and re.search(
            r"(?i)(?:^|\s)-(?:recurse|r)(?:\s|$)", arguments
        ):
            return "unbounded recursive directory scan is blocked"
        if basename == "ls" and re.search(
            r"(?:^|\s)-[A-Za-z]*R[A-Za-z]*(?:\s|$)", arguments
        ):
            return "unbounded ls -R scan is blocked"
    return ""


def _dangerous_executable_reason(command: str) -> str:
    """Match destructive programs as executables, not words in arguments.

    Raw word-boundary matching classified PowerShell's harmless
    ``Format-List`` and ``Format-Table`` cmdlets as the disk formatter.  The
    shell parser already unwraps cmd/PowerShell/bash launchers, so inspect the
    executable token of each effective segment instead.
    """
    for segment in _effective_shell_segments(command):
        executable, _ = _read_shell_word(segment)
        basename = executable.replace("/", "\\").rsplit("\\", 1)[-1].lower()
        if basename in {"format", "format.com"}:
            return "disk format is blocked"
        if basename in {"diskpart", "diskpart.exe"}:
            return "diskpart is blocked"
    return ""


def _unsafe_shell_command_reason(tool_name: str, tool_input) -> str:
    command = _extract_permission_command(tool_name, tool_input)
    if not _looks_like_shell_permission(tool_name, tool_input, command):
        return ""
    if not command:
        return ""

    for pattern, reason in _DESTRUCTIVE_COMMAND_PATTERNS:
        if pattern.search(command):
            if _has_unclosed_quote(command):
                return f"{reason}; command also has unclosed quotes"
            return reason

    executable_reason = _dangerous_executable_reason(command)
    if executable_reason:
        return executable_reason

    if _DESTRUCTIVE_VERB_RE.search(command) and _BROAD_TARGET_RE.search(command):
        if _has_unclosed_quote(command):
            return "broad destructive command with unclosed quotes is blocked"
        return "broad destructive command target is blocked"

    if _has_unclosed_quote(command) and _DESTRUCTIVE_VERB_RE.search(command):
        return "destructive command with unclosed quotes is blocked"

    scan_reason = _unbounded_scan_reason(command)
    if scan_reason:
        return scan_reason

    return ""


def _destructive_git_command_reason(tool_name: str, tool_input) -> str:
    """Return a reason that requires explicit Loom approval, not an auto-deny."""
    command = _extract_permission_command(tool_name, tool_input)
    if not _looks_like_shell_permission(tool_name, tool_input, command) or not command:
        return ""
    for pattern, reason in _DESTRUCTIVE_GIT_PATTERNS:
        if pattern.search(command):
            if _has_unclosed_quote(command):
                return f"{reason}; command also has unclosed quotes"
            return reason

    return ""


def _looks_like_goose_permission(data: dict) -> bool:
    tool_input = data.get("tool_input")
    return (
        isinstance(tool_input, dict)
        and isinstance(tool_input.get("params"), dict)
        and (
            "toolCall" in tool_input
            or "tool_call" in tool_input
            or "toolCall" in tool_input.get("params", {})
            or "tool_call" in tool_input.get("params", {})
        )
    )


def _goose_auto_allow_reason(tool_name: str, tool_input) -> str:
    """Allow low-risk native Goose housekeeping tools without a Loom prompt."""
    command = _extract_permission_command(tool_name, tool_input)
    if command:
        return ""

    names = _permission_tool_names(tool_name, tool_input)
    if any(name in _GOOSE_AUTO_ALLOW_TOOL_NAMES or name.startswith("tree ") for name in names):
        return "Goose native tree tool"

    text = "\n".join(_iter_permission_strings(tool_input)).lower()
    if any("todo" in name for name in names):
        return "Goose todo bookkeeping"
    if ".goose" in text and "todo" in text:
        return "Goose todo bookkeeping"
    return ""


# Public names for callers outside this module.
extract_permission_command = _extract_permission_command
unsafe_shell_command_reason = _unsafe_shell_command_reason
destructive_git_command_reason = _destructive_git_command_reason
looks_like_goose_permission = _looks_like_goose_permission
goose_auto_allow_reason = _goose_auto_allow_reason
