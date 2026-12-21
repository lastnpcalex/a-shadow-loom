"""Claude OAuth tools and their service-owned interactive login process."""

import asyncio
from dataclasses import dataclass, field
from pathlib import Path
import re
import subprocess
import sys
import threading

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from exo.paths import ROOT


_URL_POLL_SECONDS = 0.5
_URL_POLL_ATTEMPTS = 16
_LOGIN_EXIT_SECONDS = 5
_READER_JOIN_SECONDS = 1


@dataclass
class _Login:
    process: subprocess.Popen
    captured: list[str] = field(default_factory=list)
    reader: threading.Thread | None = None


class ClaudeAuthService:
    """Own one OAuth login; the injected runner remains the Admin probe seam.

    Mount ``router()`` once and await ``close()`` from the app's lifespan.
    Closing this service never targets hosts, sidecars or processes by name.
    """

    def __init__(self, *, run_subprocess, root=ROOT):
        self._run_subprocess = run_subprocess
        self._root = Path(root)
        self._login: _Login | None = None
        self._lock = asyncio.Lock()
        self._closed = False
        self._probes: set[asyncio.Task] = set()
        self._probe_lock = asyncio.Lock()

    def router(self) -> APIRouter:
        router = APIRouter()
        router.add_api_route('/tools/auth-status', self.tool_auth_status, methods=['POST'])
        router.add_api_route('/tools/auth-refresh', self.tool_auth_refresh, methods=['POST'])
        router.add_api_route('/tools/auth-login-status', self.tool_auth_login_status, methods=['GET'])
        router.add_api_route('/tools/auth-submit-code', self.tool_auth_submit_code, methods=['POST'])
        return router

    async def _probe(self, prompt):
        if self._closed:
            raise RuntimeError('Auth service is closed.')
        worker_started = threading.Event()
        cancelled_before_start = threading.Event()
        start_lock = threading.Lock()
        def probe_worker():
            with start_lock:
                if cancelled_before_start.is_set():
                    return None
                worker_started.set()
            return self._run_subprocess(
                ['claude', '-p', prompt], capture_output=True, text=True,
                timeout=15, cwd=str(self._root),
            )
        async def run():
            async with self._probe_lock:
                if self._closed:
                    raise RuntimeError('Auth service is closed.')
                return await asyncio.to_thread(probe_worker)
        task = asyncio.create_task(run())
        self._probes.add(task)
        task.add_done_callback(self._probe_finished)
        # Cancelling the HTTP request cannot stop subprocess.run's worker.
        # Retain and join it at shutdown; its own subprocess deadline is 15s.
        try:
            return await asyncio.shield(task)
        except asyncio.CancelledError:
            with start_lock:
                if not worker_started.is_set():
                    cancelled_before_start.set()
                    task.cancel()  # A queued probe has no subprocess to drain.
            raise

    def _probe_finished(self, task):
        self._probes.discard(task)
        if not task.cancelled():
            task.exception()  # Retrieve a late error after request cancellation.

    async def tool_auth_status(self):
        """Check Claude auth without blocking the Admin event loop."""
        try:
            proc = await self._probe('respond with only: auth ok')
            output = (proc.stdout or '') + (proc.stderr or '')
            return JSONResponse({
                'status': 'ok' if proc.returncode == 0 else 'error',
                'output': output.strip() or '(no output)',
                'exit_code': proc.returncode,
            })
        except subprocess.TimeoutExpired:
            return JSONResponse({'status': 'error', 'output': 'Timed out after 15s'})
        except Exception as exc:
            return JSONResponse({'status': 'error', 'output': str(exc)})

    @staticmethod
    def _read_output(login):
        for line in login.process.stdout:
            login.captured.append(line.strip())

    async def _reap_login(self):
        """Kill if necessary, reap and drain only this service's login."""
        login = self._login
        if login is None:
            return
        proc = login.process
        if proc.poll() is None:
            try:
                proc.kill()
            except ProcessLookupError:
                pass  # Exit raced with the poll.
        await asyncio.to_thread(proc.wait, timeout=_LOGIN_EXIT_SECONDS)
        if login.reader is not None:
            await asyncio.to_thread(login.reader.join, _READER_JOIN_SECONDS)
            if login.reader.is_alive():
                # A shim descendant can keep the pipe open after its parent
                # exits. Retain ownership for retry, and don't block shutdown
                # or the executor indefinitely waiting for that EOF.
                raise RuntimeError('OAuth login output did not close after process exit; cleanup is incomplete.')
        for stream in (proc.stdin, proc.stdout):
            if stream is not None:
                stream.close()
        self._login = None

    async def tool_auth_refresh(self):
        """Start OAuth and return its clickable URL, replacing an older attempt."""
        async with self._lock:
            if self._closed:
                return JSONResponse({'status': 'error', 'output': 'Auth service is closed.'})
            try:
                await self._reap_login()
            except Exception as exc:
                return JSONResponse({'status': 'error', 'output': str(exc)})
            try:
                result = await self._probe('respond with only: ok')
                if result.returncode == 0 and (result.stdout or '').strip():
                    return JSONResponse({
                        'status': 'ok',
                        'output': f"Auth is already working. Claude responded: {(result.stdout or '').strip()[:100]}\n\nNo refresh needed.",
                    })
            except Exception:
                pass  # Broken auth proceeds to interactive login.

            kwargs = {
                'stdout': subprocess.PIPE, 'stderr': subprocess.STDOUT,
                'stdin': subprocess.PIPE, 'text': True,
            }
            if sys.platform == 'win32':
                kwargs['creationflags'] = getattr(subprocess, 'CREATE_NO_WINDOW', 0x08000000)
            try:
                proc = subprocess.Popen(['claude', 'auth', 'login'], **kwargs)
            except Exception as exc:
                return JSONResponse({'status': 'error', 'output': str(exc)})
            login = self._login = _Login(proc)
            login.reader = threading.Thread(target=self._read_output, args=(login,),
                name='claude-oauth-output', daemon=True)
            login.reader.start()

            for _ in range(_URL_POLL_ATTEMPTS):
                await asyncio.sleep(_URL_POLL_SECONDS)
                if len(login.captured) >= 2:
                    break

            url = None
            for line in login.captured:
                match = re.search(r'https://claude\.com/\S+', line)
                if match:
                    url = match.group(0)
                    break
            if not url:
                try:
                    await self._reap_login()
                except Exception as exc:
                    return JSONResponse({'status': 'error', 'output': str(exc)})
                return JSONResponse({
                    'status': 'error',
                    'output': 'Could not get login URL.\n\nOutput:\n' + '\n'.join(login.captured),
                })
            return JSONResponse({
                'status': 'login_started',
                'output': 'Login flow started. Tap the link below to authenticate:\n\n'
                          '(The process is waiting — once you complete login in the browser, it will finish automatically.)',
                'url': url,
            })

    async def tool_auth_login_status(self):
        async with self._lock:
            if self._login is None:
                return JSONResponse({'status': 'idle', 'output': 'No login in progress.'})
            rc = self._login.process.poll()
            if rc is None:
                return JSONResponse({'status': 'waiting', 'output': 'Still waiting for you to authenticate...'})
            try:
                await self._reap_login()
            except Exception as exc:
                return JSONResponse({'status': 'error', 'output': str(exc)})
            if rc == 0:
                return JSONResponse({'status': 'ok', 'output': 'Login successful!'})
            return JSONResponse({'status': 'error', 'output': f'Login failed (exit code {rc}).'})

    async def tool_auth_submit_code(self, request: Request):
        """Forward the pasted LAN/Tailscale callback code to login stdin."""
        async with self._lock:
            if self._login is None:
                return JSONResponse({'status': 'error', 'output': 'No login in progress.'})
            proc = self._login.process
            if proc.poll() is not None:
                try:
                    await self._reap_login()
                except Exception as exc:
                    return JSONResponse({'status': 'error', 'output': str(exc)})
                return JSONResponse({'status': 'error', 'output': 'Login process already exited.'})
            body = await request.json()
            code = (body.get('code') or '').strip()
            if not code:
                return JSONResponse({'status': 'error', 'output': 'No code provided.'})
            try:
                proc.stdin.write(code + '\n')
                proc.stdin.flush()
            except Exception as exc:
                return JSONResponse({'status': 'error', 'output': f'Stdin write failed: {exc}'})
            return JSONResponse({'status': 'ok', 'output': 'Code submitted — waiting for tokens…'})

    async def close(self):
        """Drain the owned OAuth reader and reap its process on app shutdown."""
        async with self._lock:
            self._closed = True
            try:
                await self._reap_login()
            finally:
                if self._probes:
                    await asyncio.shield(asyncio.gather(*self._probes, return_exceptions=True))
