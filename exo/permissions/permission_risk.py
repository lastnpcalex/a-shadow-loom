"""Recognize explicit destructive operations, not the intent of arbitrary programs.

No commands are executed. Quoted descriptions, file contents, recursive reads,
and opaque scripts are not evidence. A missing match is NOT a safety verdict.
"""
import shlex


SHELL_WRAPPER_FLAGS = {
    "powershell": frozenset({"-command", "-c"}),
    "pwsh": frozenset({"-command", "-c"}),
    "cmd": frozenset({"/c", "/k"}),
    "bash": frozenset({"-c", "-lc"}),
    "sh": frozenset({"-c", "-lc"}),
    "zsh": frozenset({"-c", "-lc"}),
}


def _name(token):
    return token.strip("\"'").replace("\\", "/").rsplit("/", 1)[-1].lower().removesuffix(".exe")


def scan_shell_tokens(text):
    """Scan shell tokens until EOF or an unclosed quote, keeping well-formed prefix tokens."""
    # Retain quotes until AFTER splitting shell operators: echo ';' is not a
    # command separator, and echo 'git reset --hard' is not a Git invocation.
    lexer = shlex.shlex(text, posix=False, punctuation_chars=";&|\r\n")
    lexer.whitespace = " \t"
    lexer.whitespace_split = True
    lexer.commenters = "#"
    lexer.escape = ""
    tokens = []
    try:
        while True:
            token = lexer.get_token()
            if not token:
                break
            tokens.append(token)
        return tokens, False, ""
    except ValueError:
        return tokens, True, lexer.token or ""


def split_shell_segments(tokens):
    """Split lexed tokens into `(group, preceding_operator)` segments plus trailing-separator state."""
    segments = []
    current_group = []
    current_sep = None
    ended_with_sep = False
    for token in tokens:
        if token and all(c in ";&|\r\n" for c in token):
            if current_group:
                segments.append((current_group, current_sep))
                current_group = []
            current_sep = token
            ended_with_sep = True
        else:
            current_group.append(token)
            ended_with_sep = False
    if current_group:
        segments.append((current_group, current_sep))
    return segments, ended_with_sep


def strip_outer_quotes(token, *, allow_unclosed=False):
    """Strip matching outer quotes, and optionally an unmatched leading quote from a broken tail."""
    if len(token) >= 2 and token[0] in "\"'" and token[-1] == token[0]:
        return token[1:-1]
    if allow_unclosed and token and token[0] in "\"'":
        return token[1:]
    return token


def _unquote(token):
    return strip_outer_quotes(token)


_DELETE_VERBS = frozenset({
    "rm", "rmdir", "rd", "del", "erase", "unlink", "remove-item", "ri", "clear-content",
})
_ERASE_VERBS = frozenset({"format", "format.com", "diskpart", "mkfs", "wipefs", "shred"})
_LOOP_VERBS = frozenset({"for", "foreach", "foreach-object", "%"})
_CONTROL_PREFIXES = frozenset({"do", "then", "else"})
_XARGS_VALUE_FLAGS = frozenset({
    "-a", "--arg-file", "-d", "--delimiter", "-e", "--eof",
    "-i", "--replace", "-l", "--max-lines", "-n", "--max-args",
    "-p", "--max-procs", "-s", "--max-chars",
})


def _xargs_target(args):
    i = 0
    while i < len(args):
        low = args[i].lower()
        if low == "--":
            return args[i + 1:]
        if low in {"--help", "-h", "--version"}:
            return []
        if low.startswith("--") and "=" in low:
            i += 1
            continue
        if low in _XARGS_VALUE_FLAGS:
            i += 2
            continue
        if low.startswith("-") and len(low) > 2 and low[:2] in {"-a", "-d", "-e", "-i", "-l", "-n", "-p", "-s"}:
            i += 1
            continue
        if low.startswith("-"):
            i += 1
            continue
        return args[i:]
    return []


def _find_destructive(args, *, _depth=0):
    lower = [a.lower() for a in args]
    if any(a in {"--help", "-h", "-?", "/?"} for a in lower):
        return ""
    if "-delete" in lower:
        return "Explicit find-driven deletion requires one-time review."
    for index, flag in enumerate(lower):
        if flag not in {"-exec", "-execdir", "-ok", "-okdir"} or index + 1 >= len(args):
            continue
        end = next((j for j in range(index + 1, len(args)) if args[j] in {";", "+"}), len(args))
        segment = args[index + 1:end]
        if segment and destructive_command_reason(None, segment, _depth=_depth + 1):
            return "Explicit find-driven deletion requires one-time review."
    return ""


def _loop_destructive(tokens):
    body = tokens[1:]
    lower = [t.lower() for t in body]
    if "do" in lower and not any(t.startswith("{") for t in body[:lower.index("do")]):
        body = body[lower.index("do") + 1:]
    else:
        brace = next((i for i, t in enumerate(body) if t.startswith("{")), None)
        if brace is None:
            return ""
        body = body[brace:]
    for token in body:
        verb = _name(token.strip("{}()"))
        if verb in _DELETE_VERBS or verb in _ERASE_VERBS or verb.startswith("mkfs."):
            return "Explicit loop-driven deletion requires one-time review."
    return ""


def _operation(tokens, *, _depth=0):
    if not tokens:
        return ""
    name, args = _name(tokens[0]), tokens[1:]
    lower = [a.lower() for a in args]
    options = lower[:lower.index("--")] if "--" in lower else lower
    if any(a in {"--help", "-h", "-?", "/?"} for a in options):
        return ""
    if name in _DELETE_VERBS and args:
        if "-whatif" in lower:
            return ""
        return "Explicit file or directory deletion/clearing requires one-time review."
    if name in _ERASE_VERBS or name.startswith("mkfs."):
        return "Explicit disk formatting or data erasure requires one-time review."
    if name in {"copy-item", "move-item"} and "-force" in lower and "-whatif" not in lower:
        return "Forced copy/move may overwrite destination data; one-time review required."
    if name == "robocopy" and any(a in {"/mir", "/purge"} for a in lower) and "/l" not in lower:
        return "Robocopy mirror/purge can delete destination files; one-time review required."
    if name == "find":
        return _find_destructive(args, _depth=_depth)
    if name == "xargs":
        target = _xargs_target(args)
        if not target:
            return ""
        bare_delete = _name(target[0]) in _DELETE_VERBS and not any(
            a.lower() in {"--help", "-h", "-?", "/?", "-whatif"} for a in target[1:]
        )
        if bare_delete or destructive_command_reason(None, target, _depth=_depth + 1):
            return "Explicit xargs-driven deletion requires one-time review."
        return ""
    if name in _LOOP_VERBS:
        return _loop_destructive(tokens)
    if name != "git":
        return ""
    # Skip only known global options. Never search arbitrary arguments for a
    # subcommand (git commit -m 'reset --hard' must remain an ordinary commit).
    while args and args[0].startswith("-"):
        if args[0] in {"-C", "-c", "--git-dir", "--work-tree"} and len(args) >= 2:
            args = args[2:]
        elif args[0] in {"--no-pager", "--literal-pathspecs"} or args[0].startswith(("--git-dir=", "--work-tree=")):
            args = args[1:]
        else:
            return ""
    if not args:
        return ""
    verb, rest = args[0], args[1:]
    options = rest[:rest.index("--")] if "--" in rest else rest
    short = lambda flag: any(a.startswith("-") and not a.startswith("--") and flag in a[1:] for a in options)
    destructive = (
        (verb == "reset" and "--hard" in options)
        or verb == "restore"
        or (verb == "clean" and (short("f") or "--force" in options) and not (short("n") or "--dry-run" in options))
        or (verb == "checkout" and "--" in rest)
        or (verb in {"checkout", "switch"} and (short("f") or any(a in {"--force", "--discard-changes"} for a in options)))
        or (verb == "stash" and rest[:1] in (["drop"], ["clear"]))
        or (verb == "branch" and (short("D") or short("d") or "--delete" in options))
        or (verb == "push" and not (short("n") or "--dry-run" in options) and (
            short("f") or short("d") or any(a == "--delete" or a == "--force" or a.startswith("--force-with-lease") for a in options)
            or any(a.startswith(("+", ":")) for a in rest)))
    )
    return "Explicit Git discard, deletion, or forced history update requires one-time review." if destructive else ""


def destructive_command_reason(command, argv=None, *, _depth=0):
    """Bounded shell/wrapper recognition; unsupported programs remain unmatched."""
    if _depth > 4:
        return ""
    try:
        broken_fragment = ""
        if argv is not None:
            if not isinstance(argv, list) or not argv or not all(isinstance(a, str) for a in argv):
                return ""
            segments_meta = [(argv, False)]  # native argv has argument boundaries, not shell operators
        elif isinstance(command, str) and len(command) <= 65536:
            raw_tokens, truncated, broken_fragment = scan_shell_tokens(command)
            raw_segments, ended_with_sep = split_shell_segments(raw_tokens)
            segments_meta = [
                ([_unquote(t) for t in group], truncated and not ended_with_sep and i == len(raw_segments) - 1)
                for i, (group, _) in enumerate(raw_segments)
            ]
        else:
            return ""
        for tokens, is_broken in segments_meta:
            if not tokens or len(tokens) > 4096:
                continue
            while len(tokens) > 1 and _name(tokens[0]) in _CONTROL_PREFIXES:
                tokens = tokens[1:]
            name = _name(tokens[0])
            flags = SHELL_WRAPPER_FLAGS.get(name)
            if flags:
                index = next((i for i, t in enumerate(tokens[1:], 1) if t.lower() in flags), None)
                if index is not None and not is_broken and len(tokens) == index + 2:
                    reason = destructive_command_reason(tokens[-1], _depth=_depth + 1)
                elif index is not None and name in {"cmd", "powershell", "pwsh"} and (
                    len(tokens) > index + 2 or (is_broken and len(tokens) == index + 2)
                ):
                    tail = tokens[index + 1:] + (
                        [strip_outer_quotes(broken_fragment, allow_unclosed=True)]
                        if is_broken and broken_fragment else []
                    )
                    reason = destructive_command_reason(None, tail, _depth=_depth + 1)
                elif index is not None and is_broken and len(tokens) == index + 1 and broken_fragment:
                    reason = destructive_command_reason(
                        strip_outer_quotes(broken_fragment, allow_unclosed=True),
                        _depth=_depth + 1,
                    )
                else:
                    reason = ""  # profiles, encoded code and arbitrary wrappers aren't interpreted
            else:
                eval_tokens = tokens + ([broken_fragment] if is_broken and broken_fragment else [])
                reason = _operation(eval_tokens, _depth=_depth)
            if reason:
                return reason
    except (ValueError, TypeError):
        pass
    return ""
