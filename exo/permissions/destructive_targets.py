"""Pure destructive target resolution for shell commands.

Parses command chains, tracks working directory, expands variables, and bounds
concrete deletion targets without filesystem or network access.
"""
from collections.abc import Mapping
from dataclasses import dataclass
import os
import re

from exo.permissions.permission_risk import (
    SHELL_WRAPPER_FLAGS,
    _name,
    scan_shell_tokens,
    split_shell_segments,
    strip_outer_quotes,
)


@dataclass(frozen=True)
class ResolvedTarget:
    path: str
    recursive: bool
    pattern: bool


@dataclass(frozen=True)
class DestructiveTargets:
    targets: tuple[ResolvedTarget, ...] = ()
    git_operations: tuple[str, ...] = ()
    unresolved: tuple[str, ...] = ()


def _expand_vars(token: str, env_lookup: Mapping[str, str]) -> tuple[str | None, str | None]:
    t = strip_outer_quotes(token)
    if t == "~" or t.startswith("~/") or t.startswith("~\\"):
        home = env_lookup.get("USERPROFILE") or env_lookup.get("HOME")
        if home:
            t = home + t[1:]
        else:
            return None, "unknown variable '~'"

    def repl_ps(m):
        var = m.group(1).upper()
        if var in env_lookup:
            return env_lookup[var]
        raise KeyError(f"$env:{m.group(1)}")

    try:
        t = re.sub(r"(?i)\$env:([A-Za-z0-9_]+)", repl_ps, t)
    except KeyError as e:
        return None, f"unknown variable {e.args[0]}"

    def repl_posix_brace(m):
        var = m.group(1).upper()
        if var in env_lookup:
            return env_lookup[var]
        raise KeyError(f"${{{m.group(1)}}}")

    try:
        t = re.sub(r"\$\{([A-Za-z0-9_]+)\}", repl_posix_brace, t)
    except KeyError as e:
        return None, f"unknown variable {e.args[0]}"

    def repl_posix(m):
        var = m.group(1).upper()
        if var in env_lookup:
            return env_lookup[var]
        raise KeyError(f"${m.group(1)}")

    try:
        t = re.sub(r"\$([A-Za-z0-9_]+)", repl_posix, t)
    except KeyError as e:
        return None, f"unknown variable {e.args[0]}"

    def repl_cmd(m):
        var = m.group(1).upper()
        if var in env_lookup:
            return env_lookup[var]
        raise KeyError(f"%{m.group(1)}%")

    try:
        t = re.sub(r"%([A-Za-z0-9_()]+)%", repl_cmd, t)
    except KeyError as e:
        return None, f"unknown variable {e.args[0]}"

    return t, None


def _filter_redirects(tokens: list[str]) -> list[str]:
    clean = []
    skip_next = False
    for t in tokens:
        if skip_next:
            skip_next = False
            continue
        if t in {">", ">>", "<", ">&", "1>", "2>", "1>>", "2>>", "<&"}:
            skip_next = True
            continue
        if any(t.startswith(prefix) for prefix in (">", "<", "1>", "2>", "1>>", "2>>")):
            continue
        clean.append(t)
    return clean


def resolve_destructive_targets(
    command: str,
    cwd: str,
    *,
    env: Mapping[str, str] | None = None,
    _depth: int = 0,
) -> DestructiveTargets:
    """Resolve concrete destructive targets without executing commands or accessing disk."""
    try:
        if _depth > 4:
            return DestructiveTargets()
        if not isinstance(command, str) or not isinstance(cwd, str):
            return DestructiveTargets(unresolved=("unparseable command",))
        if env is None:
            env = os.environ
        env_lookup = {k.upper(): v for k, v in env.items()}

        try:
            raw_tokens, truncated, broken_fragment = scan_shell_tokens(command)
        except Exception:
            return DestructiveTargets(unresolved=("unparseable command",))

        if not raw_tokens:
            return DestructiveTargets()

        lower_tokens = [_name(t) for t in raw_tokens]
        if any(t in {"for", "foreach"} for t in lower_tokens):
            destructive_verbs = {"del", "erase", "rd", "rmdir", "remove-item", "ri", "rm", "unlink"}
            if any(t in destructive_verbs for t in lower_tokens):
                return DestructiveTargets(unresolved=("loop-driven deletion",))

        segments, ended_with_sep = split_shell_segments(raw_tokens)

        current_cwd = os.path.normpath(cwd)
        dir_stack: list[str] = []
        cwd_unbounded = False
        cwd_err: str | None = None

        targets_out: list[ResolvedTarget] = []
        git_ops_out: list[str] = []
        unresolved_out: list[str] = []

        for idx, (group, prev_sep) in enumerate(segments):
            is_last_truncated = truncated and (not ended_with_sep) and idx == len(segments) - 1
            group = _filter_redirects(group)
            if not group:
                continue

            verb = _name(group[0])

            # Shell wrappers (cmd.exe /c, powershell -command, bash -c)
            if verb in SHELL_WRAPPER_FLAGS:
                flags = SHELL_WRAPPER_FLAGS[verb]
                flag_idx = next((i for i, t in enumerate(group[1:], 1) if t.lower() in flags), None)
                if flag_idx is not None and (len(group) > flag_idx + 1 or (is_last_truncated and broken_fragment)):
                    inner_parts = list(group[flag_idx + 1:])
                    if is_last_truncated and broken_fragment:
                        inner_parts.append(broken_fragment)
                    inner_cmd = strip_outer_quotes(" ".join(inner_parts), allow_unclosed=is_last_truncated)
                    sub_res = resolve_destructive_targets(
                        inner_cmd, current_cwd, env=env, _depth=_depth + 1
                    )
                    targets_out.extend(sub_res.targets)
                    git_ops_out.extend(sub_res.git_operations)
                    unresolved_out.extend(sub_res.unresolved)
                continue

            if verb in {"popd", "pop-location"}:
                if dir_stack:
                    current_cwd = dir_stack.pop()
                    cwd_unbounded = False
                    cwd_err = None
                else:
                    cwd_unbounded = True
                    cwd_err = None
                continue

            if verb in {"pushd", "push-location"}:
                args = group[1:]
                if not args:
                    cwd_unbounded = True
                elif cwd_unbounded:
                    pass
                else:
                    dir_stack.append(current_cwd)
                    target_dir, err = _expand_vars(args[0], env_lookup)
                    if err:
                        cwd_unbounded = True
                        cwd_err = cwd_err or err
                    else:
                        current_cwd = os.path.normpath(os.path.join(current_cwd, target_dir))
                continue

            is_cd = verb in {"cd", "chdir", "set-location", "sl"}
            if not is_cd and (
                group[0].lower().startswith("cd..")
                or group[0].lower().startswith("cd\\")
                or group[0].lower().startswith("cd/")
            ):
                is_cd = True

            if is_cd:
                args = group[1:]
                if group[0].lower().startswith("cd.."):
                    args = [".." + group[0][4:]] + args
                elif group[0].lower().startswith("cd\\"):
                    args = ["\\" + group[0][3:]] + args
                elif group[0].lower().startswith("cd/"):
                    args = ["/" + group[0][3:]] + args

                if not args:
                    cwd_unbounded = True
                    continue
                if args[0] == "-":
                    cwd_unbounded = True
                    continue
                if args[0].lower() in {"/d", "-d"}:
                    args = args[1:]
                    if not args:
                        cwd_unbounded = True
                        continue
                if args and args[0].lower() in {"-path", "-literalpath"}:
                    args = args[1:]
                    if not args:
                        cwd_unbounded = True
                        continue
                target_dir, err = _expand_vars(args[0], env_lookup)
                if err:
                    cwd_unbounded = True
                    cwd_err = cwd_err or err
                else:
                    current_cwd = os.path.normpath(os.path.join(current_cwd, target_dir))
                continue

            if verb == "find":
                args_lower = [a.lower() for a in group[1:]]
                if "-delete" in args_lower:
                    unresolved_out.append("find-driven deletion")
                    continue
                if "-exec" in args_lower:
                    exec_idx = args_lower.index("-exec")
                    if exec_idx + 1 < len(args_lower) and _name(args_lower[exec_idx + 1]) == "rm":
                        unresolved_out.append("find-driven deletion")
                        continue
                continue

            if verb == "xargs":
                args_lower = [_name(a) for a in group[1:]]
                if is_last_truncated and broken_fragment:
                    args_lower.append(_name(broken_fragment))
                if any(a in {"rm", "remove-item", "del", "erase", "rd", "rmdir", "unlink"} for a in args_lower):
                    unresolved_out.append("xargs-driven deletion")
                    continue
                continue

            if verb == "robocopy":
                flags = [a.lower() for a in group[1:] if a.startswith("/")]
                if any(f in {"/mir", "/purge"} for f in flags):
                    positional = [a for a in group[1:] if not a.startswith("/")]
                    if len(positional) >= 2:
                        dst = positional[1]
                        expanded_dst, err = _expand_vars(dst, env_lookup)
                        if err:
                            unresolved_out.append(err)
                        elif cwd_unbounded:
                            unresolved_out.append(cwd_err or "unbounded working directory")
                        else:
                            p = os.path.normpath(os.path.join(current_cwd, expanded_dst))
                            targets_out.append(ResolvedTarget(path=p, recursive=True, pattern=False))
                        if is_last_truncated:
                            unresolved_out.append("unparseable command")
                    else:
                        unresolved_out.append("unparseable command" if is_last_truncated else "no explicit target")
                continue

            if verb == "git":
                args = group[1:]
                while args and args[0].startswith("-"):
                    if args[0] in {"-C", "-c", "--git-dir", "--work-tree"} and len(args) >= 2:
                        args = args[2:]
                    elif args[0] in {"--no-pager", "--literal-pathspecs"} or args[0].startswith(
                        ("--git-dir=", "--work-tree=")
                    ):
                        args = args[1:]
                    else:
                        break
                if args:
                    subcommand = args[0].lower()
                    rest = args[1:]
                    rest_lower = [a.lower() for a in rest]
                    op = " ".join(group)
                    if subcommand == "clean":
                        clean_opts = rest_lower[:rest_lower.index("--")] if "--" in rest_lower else rest_lower
                        if "--dry-run" not in clean_opts and not any(
                            a.startswith("-") and not a.startswith("--") and "n" in a[1:]
                            for a in clean_opts
                        ):
                            git_ops_out.append(op)
                    elif subcommand == "reset" and "--hard" in rest_lower:
                        git_ops_out.append(op)
                    elif subcommand == "checkout" and "--" in rest:
                        git_ops_out.append(op)
                    elif subcommand == "restore" and not any(a in {"--staged", "-s"} for a in rest_lower):
                        git_ops_out.append(op)
                continue

            destructive_verbs = {"del", "erase", "rd", "rmdir", "remove-item", "ri", "rm", "unlink"}
            if verb in destructive_verbs:
                if prev_sep == "|":
                    unresolved_out.append("piped input")
                    continue

                is_recursive = False
                filter_unresolved = False
                targets_raw: list[str] = []
                args = group[1:]
                i = 0
                while i < len(args):
                    arg = args[i]
                    arg_lower = arg.lower()

                    if arg_lower in {"-include", "-exclude", "-filter"}:
                        filter_unresolved = True
                        break

                    if arg_lower in {"-path", "-literalpath"}:
                        i += 1
                        if i < len(args):
                            targets_raw.append(args[i])
                        i += 1
                        continue

                    if arg_lower in {"-erroraction", "-ea", "-warningaction", "-wa", "-informationaction"}:
                        i += 2
                        continue

                    if arg_lower.startswith(("-erroraction:", "-ea:", "-warningaction:", "-wa:")):
                        i += 1
                        continue

                    if arg == "--":
                        i += 1
                        while i < len(args):
                            targets_raw.append(args[i])
                            i += 1
                        break

                    if arg_lower == "/s":
                        is_recursive = True
                        i += 1
                        continue
                    if arg.startswith("/"):
                        i += 1
                        continue

                    if arg_lower in {"-recurse", "-r", "--recursive"}:
                        is_recursive = True
                        i += 1
                        continue

                    if arg.startswith("-") and not arg.startswith("--"):
                        # PowerShell switches such as -Force or -Confirm:$false contain letters like r, so match them by name first.
                        if arg_lower.split(":", 1)[0] in {"-force", "-confirm", "-whatif", "-verbose", "-debug"}:
                            i += 1
                            continue
                        if any(c in "rR" for c in arg[1:]):
                            is_recursive = True
                            i += 1
                            continue
                        if all(c in "fFqQvViIdDpP" for c in arg[1:]):
                            i += 1
                            continue

                    targets_raw.append(arg)
                    i += 1

                if filter_unresolved:
                    unresolved_out.append("filter-based target")
                    continue

                if not targets_raw:
                    unresolved_out.append("unparseable command" if is_last_truncated else "no explicit target")
                    continue

                if is_last_truncated:
                    unresolved_out.append("unparseable command")

                for t_raw in targets_raw:
                    if cwd_unbounded:
                        unresolved_out.append(cwd_err or "unbounded working directory")
                        continue
                    expanded, err = _expand_vars(t_raw, env_lookup)
                    if err:
                        unresolved_out.append(err)
                        continue
                    norm_p = os.path.normpath(os.path.join(current_cwd, expanded))
                    last_comp = os.path.basename(norm_p)
                    is_pat = any(c in "*?" for c in last_comp)
                    targets_out.append(ResolvedTarget(path=norm_p, recursive=is_recursive, pattern=is_pat))
                continue

            continue

        return DestructiveTargets(
            targets=tuple(targets_out),
            git_operations=tuple(git_ops_out),
            unresolved=tuple(unresolved_out),
        )
    except Exception:
        return DestructiveTargets(unresolved=("unparseable command",))
