"""Windowless detached sidecar launch with checkout-rooted logs."""
import os
import subprocess
from contextlib import ExitStack
from pathlib import Path

from exo.paths import ROOT


class SidecarLauncher:
    def __init__(self, *, reload_config, root=ROOT):
        self._reload_config = reload_config
        self.root = Path(root)

    def spawn(self, cmd: str, cwd: str | None = None, log_name: str | None = None) -> subprocess.Popen:
        """Spawn a long-running command in a detached process group on Windows.
        Routes stdout/stderr to a per-service log file so crashes are debuggable."""
        self._reload_config()
        env = os.environ.copy()
        if log_name is None:
            if "llama-server" in cmd.lower():
                log_name = "llama_admin.log"

        # Run services without allocating a console window.
        flags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        flags |= getattr(subprocess, "CREATE_NO_WINDOW", 0)
        with ExitStack() as handles:
            if log_name:
                stdout_target = handles.enter_context(open(
                    self.root / log_name, "w", encoding="utf-8", errors="replace"))
                stderr_target = subprocess.STDOUT
            else:
                stdout_target = subprocess.DEVNULL
                stderr_target = subprocess.DEVNULL
            return subprocess.Popen(
                cmd, shell=True, cwd=cwd,
                stdout=stdout_target, stderr=stderr_target,
                env=env, creationflags=flags,
            )
