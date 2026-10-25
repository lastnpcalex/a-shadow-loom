"""Launch a registered stdio MCP in its declared cwd across native harnesses.

Some harness schemas have no per-server cwd. Keep argv and all three standard
streams intact instead of relying on the conversation's working directory.
The provider owns this wrapper and its child as one MCP process tree.
"""
from __future__ import annotations

# Keep registered MCPs and helpers executable by their script paths.
if __name__ == "__main__" and not __package__:
    import sys as _sys
    from pathlib import Path as _Path
    _sys.path.insert(0, str(_Path(__file__).resolve().parents[2]))


import os
import subprocess
import sys


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if len(args) < 2:
        raise SystemExit("usage: extension_stdio.py CWD COMMAND [ARG ...]")
    result = subprocess.run(
        args[1:], cwd=args[0], check=False,
        stdin=sys.stdin, stdout=sys.stdout, stderr=sys.stderr,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0,
    )
    return result.returncode if result.returncode >= 0 else 128 - result.returncode


if __name__ == "__main__":
    raise SystemExit(main())
