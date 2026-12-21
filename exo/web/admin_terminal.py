"""Admin's existing socket terminal and ttyd controls; shared process registry injected."""
import asyncio
import os
import socket
import subprocess
from pathlib import Path

from fastapi import APIRouter, Body, WebSocket
from fastapi.responses import JSONResponse

from exo.paths import ROOT

TTYD_PORT = int(os.getenv("TTYD_PORT", "7681"))
TTYD_HOST = os.getenv("TTYD_HOST", "127.0.0.1")
TTYD_CRED = os.getenv("TTYD_CRED", "")
_TTYD_SHELLS = {
    "powershell": ["powershell.exe", "-NoLogo"],
    "cmd": ["cmd.exe"],
    "claude": ["claude"],
}


class TerminalService:
    def __init__(self, *, child_procs, run_subprocess, root=ROOT,
                 port=TTYD_PORT, host=TTYD_HOST, credential=TTYD_CRED):
        self._processes = child_procs
        self._run_subprocess = run_subprocess
        self.root = Path(root)
        self.port = port
        self.host = host
        self.credential = credential

    @property
    def _child_procs(self):
        return self._processes()

    async def terminal_ws(self, websocket: WebSocket):
        """Interactive terminal — launches Claude Code and streams output."""
        await websocket.accept()

        cwd = self.root
        proc = subprocess.Popen(
            ["claude"],
            cwd=str(cwd),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            stdin=subprocess.PIPE,
            bufsize=0,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        self._child_procs["claude_term"] = proc

        # Read output and forward input
        try:
            while proc.poll() is None:
                # Read output
                data = proc.stdout.read(4096)
                if data:
                    try:
                        await websocket.send_text(data.decode("utf-8", errors="replace"))
                    except Exception:
                        break

                # Forward input from client
                try:
                    msg = await websocket.receive_text()
                    if proc.stdin:
                        proc.stdin.write(msg.encode("utf-8"))
                        proc.stdin.flush()
                except Exception:
                    break

                await asyncio.sleep(0.01)
        except Exception as e:
            pass
        finally:
            proc.terminate()
            proc.wait()
            self._child_procs.pop("claude_term", None)

    def _find_ttyd_exe(self) -> str:
        env_exe = os.getenv("TTYD_EXE", "")
        if env_exe and Path(env_exe).exists():
            return env_exe
        local = self.root / "bin" / "ttyd.exe"
        if local.exists():
            return str(local)
        import shutil
        return shutil.which("ttyd") or ""

    def _ttyd_ssl_files(self) -> tuple[str, str]:
        base = self.root
        cert = os.getenv("LOOM_SSL_CERT", str(base / "certs" / "cert.pem"))
        key = os.getenv("LOOM_SSL_KEY", str(base / "certs" / "key.pem"))
        if os.path.exists(cert) and os.path.exists(key):
            return cert, key
        return "", ""

    def _port_in_use(self, port: int) -> bool:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.settimeout(0.5)
            return s.connect_ex(("127.0.0.1", port)) == 0

    async def api_ttyd_status(self):
        proc = self._child_procs.get("ttyd")
        if proc and proc.poll() is not None:
            self._child_procs.pop("ttyd", None)
            proc = None
        running = self._port_in_use(self.port)
        cert, _key = self._ttyd_ssl_files()
        return JSONResponse({
            "running": running,
            "pid": proc.pid if proc and running else None,
            "port": self.port,
            "host": self.host,
            "ssl": bool(cert),
            "auth": bool(self.credential),
            "exe": self._find_ttyd_exe(),
            "shells": list(_TTYD_SHELLS.keys()),
        })

    async def tool_ttyd_start(self, body: dict = Body(default={})):
        """Launch ttyd serving an interactive shell over the web."""
        exe = self._find_ttyd_exe()
        if not exe:
            return JSONResponse({
                "status": "error",
                "output": "ttyd.exe not found — put it at bin/ttyd.exe, set TTYD_EXE, "
                          "or add it to PATH (https://github.com/tsl0922/ttyd/releases)",
            })
        if self._port_in_use(self.port):
            return JSONResponse({"status": "ok", "output": f"ttyd already running on :{self.port}"})

        shell_key = (body or {}).get("shell", "powershell")
        shell_cmd = _TTYD_SHELLS.get(shell_key, _TTYD_SHELLS["powershell"])
        if shell_key == "claude":
            import shutil
            resolved = shutil.which("claude")
            if not resolved:
                return JSONResponse({"status": "error", "output": "claude CLI not found on PATH"})
            shell_cmd = [resolved]

        cmd = [exe, "-p", str(self.port), "-i", self.host, "-W"]
        if self.credential:
            cmd += ["-c", self.credential]
        cert, key = self._ttyd_ssl_files()
        if cert:
            # Same self-signed certs as the dashboard — if the page is https an
            # http iframe would be blocked as mixed content.
            cmd += ["-S", "-C", cert, "-K", key]
        cmd += shell_cmd

        log_path = self.root / "ttyd.log"
        try:
            with open(log_path, "a") as log:
                proc = subprocess.Popen(
                    cmd, cwd=str(self.root),
                    stdout=log, stderr=log,
                    creationflags=0x08000000 | 0x00000200,  # CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP
                )
            self._child_procs["ttyd"] = proc
            await asyncio.sleep(1.0)
            if proc.poll() is not None:
                return JSONResponse({
                    "status": "error",
                    "output": f"ttyd exited immediately (code {proc.returncode}) — see ttyd.log",
                })
            scheme = "https" if cert else "http"
            return JSONResponse({
                "status": "ok",
                "output": f"ttyd running ({shell_key}) on {scheme}://{self.host}:{self.port} (PID {proc.pid})",
            })
        except Exception as e:
            return JSONResponse({"status": "error", "output": f"Failed to launch ttyd: {e}"})

    async def tool_ttyd_stop(self):
        """Stop the tracked ttyd process (and any stray ttyd.exe)."""
        lines = []
        proc = self._child_procs.pop("ttyd", None)
        if proc and proc.poll() is None:
            proc.kill()
            lines.append(f"Killed tracked ttyd (PID {proc.pid}).")
        try:
            r = self._run_subprocess(
                ["taskkill", "/F", "/IM", "ttyd.exe", "/T"],
                capture_output=True, text=True, timeout=10,
            )
            out = (r.stdout or r.stderr or "").strip()
            if out:
                lines.append(out)
        except Exception as e:
            lines.append(f"taskkill: {e}")
        return JSONResponse({"status": "ok", "output": "\n".join(lines) or "ttyd was not running."})

    def router(self) -> APIRouter:
        router = APIRouter()
        router.add_api_websocket_route('/ws/terminal', self.terminal_ws)
        router.add_api_route('/api/ttyd-status', self.api_ttyd_status, methods=['GET'])
        router.add_api_route('/tools/ttyd-start', self.tool_ttyd_start, methods=['POST'])
        router.add_api_route('/tools/ttyd-stop', self.tool_ttyd_stop, methods=['POST'])
        return router
