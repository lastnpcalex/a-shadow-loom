"""Admin instance and self-restart process lifetime, composed by admin_server.

Mutable registries and runtime handles are resolved through callbacks so a
caller can replace them without leaving this service with stale snapshots.
"""

import asyncio
from collections.abc import Awaitable, Callable, MutableMapping
from dataclasses import dataclass
import os
from pathlib import Path
import signal
import socket
import subprocess
import sys
import time
from typing import Any

from fastapi import APIRouter
from fastapi.responses import JSONResponse
import httpx

from exo.paths import ROOT
from exo.core import instance_config
from exo.network.tls import preferred_python_executable
from exo.web import loom_auth, loom_instances


class _ProcessInspectionError(RuntimeError):
    """The OS would not let Loom prove whether an exact process is alive."""


@dataclass(frozen=True)
class _InstanceProcessDiscovery:
    identities: tuple[tuple[int, float], ...]
    errors: tuple[str, ...] = ()

    @property
    def complete(self) -> bool:
        return not self.errors


class AdminProcessService:
    """Own lifecycle locks, exact process verification and Admin restart state.

    The first five callbacks resolve live state. Transport callbacks keep their
    existing HTTPS/HTTP retry behavior in the composing entry point; the status
    probe retains its own existing transport behavior below.
    """

    def __init__(
        self,
        *,
        instances: Callable[[], MutableMapping[str, dict]],
        child_procs: Callable[[], MutableMapping[str, subprocess.Popen]],
        server_ref: Callable[[], list],
        admin_port: Callable[[], int],
        extension_registry: Callable[[], Any],
        get_instance: Callable[..., Awaitable[httpx.Response]],
        post_instance: Callable[..., Awaitable[httpx.Response]],
        root: Path = ROOT,
    ) -> None:
        self.instances = instances
        self.child_procs = child_procs
        self.server_ref = server_ref
        self.admin_port = admin_port
        self.extension_registry = extension_registry
        self._get_instance = get_instance
        self._post_instance = post_instance
        self.root = Path(root)
        self._instance_lifecycle_locks: dict[str, asyncio.Lock] = {}
        # Keep the existing outer deadlines longer than Main's shutdown budget.
        self._INSTANCE_GRACEFUL_EXIT_TIMEOUT = float(
            os.getenv("LOOM_ADMIN_GRACEFUL_EXIT_TIMEOUT", "75")
        )
        self._INSTANCE_FORCE_EXIT_TIMEOUT = float(
            os.getenv("LOOM_ADMIN_FORCE_EXIT_TIMEOUT", "8")
        )
        self._ADMIN_SELF_GRACEFUL_EXIT_TIMEOUT = float(
            os.getenv("LOOM_ADMIN_SELF_GRACEFUL_EXIT_TIMEOUT", "15")
        )
        self._ADMIN_SELF_FORCE_EXIT_TIMEOUT = float(
            os.getenv("LOOM_ADMIN_SELF_FORCE_EXIT_TIMEOUT", "5")
        )
        self._admin_restart_requested = False
        self._admin_restart_helper = None
        self._admin_restart_requested_at: float | None = None

    def router(self) -> APIRouter:
        router = APIRouter()
        router.add_api_route("/action/{name}/shutdown", self.action_shutdown, methods=["POST"])
        router.add_api_route("/action/{name}/start", self.action_start, methods=["POST"])
        router.add_api_route("/action/{name}/restart", self.action_restart, methods=["POST"])
        router.add_api_route("/shutdown", self.admin_shutdown, methods=["POST"])
        router.add_api_route("/admin/restart", self.admin_restart, methods=["POST"])
        return router

    def _instance_lifecycle_lock(self, name: str) -> asyncio.Lock:
        """One lifecycle action at a time for an exact Loom instance."""
        lock = self._instance_lifecycle_locks.get(name)
        if lock is None:
            lock = asyncio.Lock()
            self._instance_lifecycle_locks[name] = lock
        return lock

    def _assert_safe_lifecycle_target(self, name: str) -> None:
        """Never let an in-process pytest call operate on the live main host.

        Route-unit tests import this module and call the handlers directly. A
        missing HTTP mock must fail locally rather than POSTing /shutdown to the
        Loom process carrying the test's own agent turn.
        """
        if os.environ.get("PYTEST_CURRENT_TEST") and name == "main":
            raise RuntimeError(
                "pytest lifecycle calls must use an isolated test instance, not main"
            )

    def _process_identity(
        self,
        pid: int | None, *, fail_closed: bool = False
    ) -> tuple[int, float] | None:
        """Return a PID plus create time so PID reuse cannot fool a restart."""
        if not pid:
            return None
        try:
            import psutil

            proc = psutil.Process(int(pid))
            if not proc.is_running() or proc.status() == psutil.STATUS_ZOMBIE:
                return None
            return (int(pid), float(proc.create_time()))
        except (psutil.NoSuchProcess, psutil.ZombieProcess):
            return None
        except Exception as exc:
            if fail_closed:
                raise _ProcessInspectionError(
                    f"could not inspect PID {pid}: {type(exc).__name__}: {exc}"
                ) from exc
            return None

    def _identity_alive(self, identity: tuple[int, float]) -> bool:
        pid, created_at = identity
        try:
            current = self._process_identity(pid, fail_closed=True)
        except _ProcessInspectionError:
            # Unknown is not dead. A restart may never treat lack of inspection
            # authority as permission to launch a replacement beside this PID.
            return True
        return bool(current and abs(current[1] - created_at) < 0.001)

    def _wait_for_identity_exit_blocking(
        self,
        identity: tuple[int, float], timeout: float
    ) -> bool:
        """Wait outside the admin event loop for an exact PID identity to exit."""
        deadline = time.monotonic() + max(0.0, timeout)
        while self._identity_alive(identity) and time.monotonic() < deadline:
            time.sleep(0.1)
        return not self._identity_alive(identity)

    def _terminate_exact_process(self, identity: tuple[int, float]) -> None:
        """Terminate only the old admin PID, never its detached Loom children."""
        if not self._identity_alive(identity):
            return
        import psutil

        process = psutil.Process(identity[0])
        # Recheck create time immediately before termination so PID reuse cannot
        # target an unrelated process.
        if abs(float(process.create_time()) - identity[1]) >= 0.001:
            return
        process.terminate()

    def _admin_port_is_free(self, port: int) -> bool:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            return probe.connect_ex(("127.0.0.1", int(port))) != 0

    def _run_admin_restart_helper(
        self,
        old_identity: tuple[int, float],
        *,
        port: int,
        admin_script: Path | None = None,
        admin_dir: Path | None = None,
        child_log: Path | None = None,
    ) -> int:
        """Wait for the old admin to die, then start exactly one replacement.

        This runs in a detached helper process. It must never start a replacement
        merely because the HTTP listener disappeared: the old PID itself must be
        gone, and the admin port must be free.
        """
        admin_script = (admin_script or (self.root / "admin_server.py")).resolve()
        admin_dir = (admin_dir or admin_script.parent).resolve()
        child_log = child_log or (admin_dir / "admin_server.log")

        if not self._wait_for_identity_exit_blocking(
            old_identity, self._ADMIN_SELF_GRACEFUL_EXIT_TIMEOUT
        ):
            try:
                self._terminate_exact_process(old_identity)
            except Exception as exc:
                print(
                    f"[ADMIN-RESTART] Could not terminate old admin PID "
                    f"{old_identity[0]}: {type(exc).__name__}: {exc}",
                    flush=True,
                )
            if not self._wait_for_identity_exit_blocking(
                old_identity, self._ADMIN_SELF_FORCE_EXIT_TIMEOUT
            ):
                print(
                    f"[ADMIN-RESTART] Refusing replacement: old admin PID "
                    f"{old_identity[0]} is still alive",
                    flush=True,
                )
                return 2

        port_deadline = time.monotonic() + self._ADMIN_SELF_FORCE_EXIT_TIMEOUT
        while not self._admin_port_is_free(port) and time.monotonic() < port_deadline:
            time.sleep(0.1)
        if not self._admin_port_is_free(port):
            print(
                f"[ADMIN-RESTART] Refusing replacement: port {port} is still in use",
                flush=True,
            )
            return 3

        log_handle = open(child_log, "a", encoding="utf-8")
        kwargs: dict = {
            "cwd": str(admin_dir),
            "env": os.environ.copy(),
            "stdout": log_handle,
            "stderr": log_handle,
        }
        if sys.platform == "win32":
            kwargs["creationflags"] = (
                getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
                | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
            )
        else:
            kwargs["start_new_session"] = True
        try:
            replacement = subprocess.Popen(
                [preferred_python_executable(admin_dir), str(admin_script)], **kwargs
            )
        finally:
            log_handle.close()
        print(
            f"[ADMIN-RESTART] Started replacement admin PID {replacement.pid} "
            f"on :{port}",
            flush=True,
        )
        return 0

    def _instance_db_path(self, name: str) -> Path:
        configured = Path(str(self.instances()[name]["db"]))
        if not configured.is_absolute():
            configured = self.root / configured
        return configured.resolve()

    def _collect_instance_processes(self, name: str) -> _InstanceProcessDiscovery:
        """Find the exact Loom processes that can still own an instance DB.

        The tracked Popen is primary. Listener ownership finds servers that were
        not launched by this admin process. Named runtimes are identified by
        their private cwd even after the listener closes; legacy servers still
        require open-file matching to find listenerless database owners.
        """
        identities: dict[int, tuple[int, float]] = {}
        errors: list[str] = []
        tracked = self.child_procs().get(name)
        try:
            tracked_identity = self._process_identity(
                getattr(tracked, "pid", None), fail_closed=True
            )
        except _ProcessInspectionError as exc:
            tracked_identity = None
            errors.append(str(exc))
        if tracked_identity:
            identities[tracked_identity[0]] = tracked_identity

        import psutil

        # Listener discovery and database-owner discovery are deliberately
        # independent. Failure of one must never skip the other.
        try:
            port = int(self.instances()[name]["port"])
            for conn in psutil.net_connections(kind="inet"):
                if (
                    conn.pid
                    and conn.status == psutil.CONN_LISTEN
                    and conn.laddr
                    and int(conn.laddr.port) == port
                ):
                    if self.instances()[name].get("data_root"):
                        listener = psutil.Process(conn.pid)
                        runtime = (self.root / "instance_runtime.py").resolve()
                        cwd = Path(listener.cwd()).resolve()
                        commands = {Path(part).resolve() for part in listener.cmdline()
                                    if str(part).endswith("instance_runtime.py")}
                        if runtime not in commands or cwd != Path(self.instances()[name]["data_root"]).resolve():
                            errors.append(f"port {port} belongs to a different service; lifecycle action refused")
                            continue
                    identity = self._process_identity(conn.pid, fail_closed=True)
                    if identity:
                        identities[identity[0]] = identity
        except Exception as exc:
            errors.append(
                f"could not enumerate port {self.instances()[name]['port']} listeners: "
                f"{type(exc).__name__}: {exc}"
            )

        try:
            target_db = os.path.normcase(str(self._instance_db_path(name)))
            server_py = os.path.normcase(str((self.root / ("instance_runtime.py" if self.instances()[name].get("data_root") else "server.py")).resolve()))
            for proc in psutil.process_iter(["pid", "cmdline", "cwd"]):
                try:
                    cwd = Path(proc.info.get("cwd") or self.root)
                    command_paths = set()
                    for part in proc.info.get("cmdline") or []:
                        if not str(part).lower().endswith(("server.py", "instance_runtime.py")):
                            continue
                        candidate = Path(str(part))
                        if not candidate.is_absolute():
                            candidate = cwd / candidate
                        command_paths.add(os.path.normcase(str(candidate.resolve())))
                    if server_py not in command_paths:
                        continue
                    if self.instances()[name].get("data_root"):
                        # The bootstrap changes cwd to this instance's private
                        # data root before loading server.py. Every named Loom
                        # shares the runtime script, so querying open files first
                        # lets an unrelated instance's AccessDenied block this
                        # one. Script + private cwd is also the listener check's
                        # ownership boundary and works without handle inspection.
                        if not proc.info.get("cwd"):
                            errors.append(
                                f"could not inspect working directory of possible {name} "
                                f"runtime PID {proc.info.get('pid')}"
                            )
                            continue
                        if cwd.resolve() != Path(self.instances()[name]["data_root"]).resolve():
                            continue
                        identity = self._process_identity(proc.info.get("pid"), fail_closed=True)
                        if identity:
                            identities[identity[0]] = identity
                        continue
                    open_paths = {
                        os.path.normcase(str(item.path))
                        for item in (proc.open_files() or [])
                    }
                    if not any(
                        path == target_db or path in {target_db + "-wal", target_db + "-shm"}
                        for path in open_paths
                    ):
                        continue
                    identity = self._process_identity(
                        proc.info.get("pid"), fail_closed=True
                    )
                    if identity:
                        identities[identity[0]] = identity
                except psutil.NoSuchProcess:
                    continue
                except (psutil.AccessDenied, OSError) as exc:
                    errors.append(
                        f"could not inspect possible {name} DB owner PID "
                        f"{proc.info.get('pid')}: {type(exc).__name__}: {exc}"
                    )
        except Exception as exc:
            errors.append(
                f"could not enumerate {name} database owners: "
                f"{type(exc).__name__}: {exc}"
            )

        return _InstanceProcessDiscovery(
            identities=tuple(identities.values()), errors=tuple(errors)
        )

    async def _wait_for_instance_exit(
        self,
        identities: list[tuple[int, float]], timeout: float
    ) -> list[tuple[int, float]]:
        deadline = asyncio.get_running_loop().time() + max(0.0, timeout)
        alive = [identity for identity in identities if self._identity_alive(identity)]
        while alive and asyncio.get_running_loop().time() < deadline:
            await asyncio.sleep(0.1)
            alive = [identity for identity in alive if self._identity_alive(identity)]
        return alive

    def _force_terminate_process_trees(self, identities: list[tuple[int, float]]) -> None:
        """Terminate only the captured process identities and their descendants."""
        import psutil

        processes: dict[int, psutil.Process] = {}
        for identity in identities:
            if not self._identity_alive(identity):
                continue
            try:
                parent = psutil.Process(identity[0])
                for child in parent.children(recursive=True):
                    processes[child.pid] = child
                processes[parent.pid] = parent
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue
        ordered = list(processes.values())
        for proc in ordered:
            try:
                proc.terminate()
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                pass
        _, survivors = psutil.wait_procs(ordered, timeout=2.0)
        for proc in survivors:
            try:
                proc.kill()
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                pass
        if survivors:
            psutil.wait_procs(survivors, timeout=2.0)

    async def _stop_instance_and_verify(self, name: str) -> dict:
        """Stop an instance and do not return success while an old PID survives."""
        self._assert_safe_lifecycle_target(name)
        port = int(self.instances()[name]["port"])
        captured_handle = self.child_procs().get(name)
        discovery = self._collect_instance_processes(name)
        if self.instances()[name].get("data_root") and not discovery.complete:
            raise RuntimeError("Named Loom ownership could not be verified: " + "; ".join(discovery.errors))
        identities = list(discovery.identities)
        reachable = False
        try:
            await self._get_instance(port, "/api/config")
            reachable = True
        except Exception:
            pass
        if reachable and not identities:
            raise RuntimeError(
                f"Could not identify the {name} server PID; refusing an unverifiable restart"
            )

        graceful_requested = False
        if reachable or identities:
            try:
                await self._post_instance(port, "/shutdown")
                graceful_requested = True
            except Exception:
                pass

        survivors = await self._wait_for_instance_exit(
            identities,
            self._INSTANCE_GRACEFUL_EXIT_TIMEOUT if graceful_requested else 0.0,
        )
        forced = False
        if survivors:
            forced = True
            await asyncio.to_thread(self._force_terminate_process_trees, survivors)
            survivors = await self._wait_for_instance_exit(
                survivors, self._INSTANCE_FORCE_EXIT_TIMEOUT
            )
        if survivors:
            pids = ", ".join(str(identity[0]) for identity in survivors)
            raise RuntimeError(
                f"{name} process PID(s) {pids} survived shutdown; replacement refused"
            )

        # If initial discovery was incomplete, only a clean second inspection can
        # prove that listenerless DB owners are gone. Never convert AccessDenied
        # into a successful restart.
        if not discovery.complete:
            final_discovery = self._collect_instance_processes(name)
            if not final_discovery.complete:
                raise RuntimeError(
                    f"Could not verify {name} process exit; replacement refused: "
                    + "; ".join(final_discovery.errors)
                )
            if final_discovery.identities:
                pids = ", ".join(str(identity[0]) for identity in final_discovery.identities)
                raise RuntimeError(
                    f"{name} process PID(s) {pids} still own the instance; replacement refused"
                )

        # Do not let an older stop action discard a newer process handle.
        if self.child_procs().get(name) is captured_handle:
            self.child_procs().pop(name, None)
        return {
            "pids": [identity[0] for identity in identities],
            "graceful_requested": graceful_requested,
            "forced": forced,
        }

    async def check_instance(self, name: str, info: dict) -> dict:
        """Probe an instance for liveness."""
        port = info["port"]
        result = {
            "name": name,
            "label": info["label"],
            "port": port,
            "db": info["db"],
            "status": "offline",
            "pid": None,
            **({key: info[key] for key in ("data_root", "workspace_root", "enable_braid", "enable_weave", "theme")} if info.get("data_root") else {}),
        }
        # Try HTTPS first (main server uses SSL), then HTTP
        for scheme in ("https", "http"):
            try:
                async with httpx.AsyncClient(timeout=2.0, verify=False,  # pqc-allow: loopback self-signed local relay
                                             headers=loom_auth.relay_headers()) as client:
                    resp = await client.get(f"{scheme}://localhost:{port}/api/config")
                    if resp.status_code == 200:
                        result["status"] = "online"
                        result["scheme"] = scheme
                        result["config"] = resp.json()
                        break
            except Exception:
                continue

        # A listenerless process may still own SQLite. Keep its identity visible
        # until the PID actually exits; an HTTP probe is not process authority.
        proc = self.child_procs().get(name)
        if proc:
            identity = self._process_identity(proc.pid)
            if not identity:
                self.child_procs().pop(name, None)
                result["managed"] = False
            else:
                result["pid"] = proc.pid
                result["managed"] = True
                if result["status"] == "offline":
                    result["status"] = "stopping"
        else:
            result["managed"] = False

        return result

    def _admin_restart_status(self) -> dict:
        """Read-only helper evidence; checking status never retries a restart."""
        helper = self._admin_restart_helper
        exit_code = helper.poll() if helper is not None else None
        return {"requested": self._admin_restart_requested,
                "requested_at": self._admin_restart_requested_at,
                "helper_pid": helper.pid if helper is not None else None,
                "helper_exit_code": exit_code}

    async def action_shutdown(self, name: str):
        if name not in self.instances():
            return JSONResponse({"error": f"Unknown instance: {name}"}, status_code=404)
        async with self._instance_lifecycle_lock(name):
            try:
                stopped = await self._stop_instance_and_verify(name)
                return JSONResponse({"status": f"{name} stopped", **stopped})
            except Exception as e:
                return JSONResponse({"error": str(e)}, status_code=409)

    def _sync_machine_settings(self, name: str, info: dict) -> None:
        """Copy Main's machine-wide OpenRouter and llama-server values into a named Loom.

        Those values belong to the machine, not to one instance: one API key and
        one account-wide spend counter serve every Loom, and so does one
        llama-server. Best effort, because a config problem must not stop a
        Loom from starting.
        """
        if not info.get("data_root"):
            return
        try:
            instance_config.sync_machine_settings(self.root, info["data_root"])
        except Exception as error:
            print(f"[ADMIN] Machine-wide settings not copied to {name}: {error}")

    async def _start_instance_locked(self, name: str) -> JSONResponse:
        """Start an instance while its per-instance lifecycle lock is held."""
        self._assert_safe_lifecycle_target(name)
        info = self.instances()[name]
        port = info["port"]

        # Clean up stale Popen handles (Windows DETACHED_PROCESS makes poll() unreliable)
        proc = self.child_procs().get(name)
        if proc:
            try:
                tracked_identity = self._process_identity(proc.pid, fail_closed=True)
            except _ProcessInspectionError as exc:
                return JSONResponse({"error": str(exc)}, status_code=409)
            if not tracked_identity and self.child_procs().get(name) is proc:
                self.child_procs().pop(name, None)
        discovery = self._collect_instance_processes(name)
        if not discovery.complete:
            return JSONResponse(
                {
                    "error": (
                        f"Refusing to start {name}: process ownership could not be verified: "
                        + "; ".join(discovery.errors)
                    )
                },
                status_code=409,
            )
        if discovery.identities:
            return JSONResponse(
                {
                    "error": (
                        f"Refusing to start {name}: prior process PID(s) "
                        + ", ".join(
                            str(identity[0]) for identity in discovery.identities
                        )
                        + " are still alive"
                    ),
                    "pids": [identity[0] for identity in discovery.identities],
                },
                status_code=409,
            )

        # Wait for port to be available (old process may still be releasing it)
        for attempt in range(10):
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
                if s.connect_ex(("127.0.0.1", port)) != 0:
                    break  # Port is free
            await asyncio.sleep(1)
        else:
            return JSONResponse(
                {"error": f"Port {port} still in use after 10s — old process may be stuck"},
                status_code=409,
            )

        env = os.environ.copy()
        env["LOOM_PORT"] = str(port)
        env["LOOM_DB"] = info["db"]
        if info.get("data_root"):
            # OpenRouter budgets are machine-wide and owned by Main. Copy Main's
            # saved values before this Loom boots, so a value saved in Admin
            # while it was stopped is enforced from its first request.
            await asyncio.to_thread(self._sync_machine_settings, name, info)
        if info.get("data_root"):
            claims = await asyncio.to_thread(self.extension_registry().inspect_ports, [port])
            if port not in claims["available_ports"]:
                return JSONResponse({"error": "Instance port is unavailable or claimed by an extension"}, status_code=409)
            env = loom_instances.launch_environment(name, info, env, relay_key=loom_auth.secret_file())

        # Determine the server.py path — for test, use worktree if available
        server_dir = self.root
        server_py = server_dir / "server.py"
        if info.get("data_root"):
            server_py = server_dir / "instance_runtime.py"

        log_file = server_dir / f"{name}_server.log"
        if info.get("data_root"):
            log_file = Path(info["data_root"]) / "logs" / "server.log"
        # The child inherits its own handle. Always close Admin's copy, including
        # when process creation fails.
        with open(log_file, "a") as log_handle:
            proc = subprocess.Popen(
                [preferred_python_executable(server_dir), str(server_py)],
                env=env,
                cwd=str(server_dir),
                stdout=log_handle,
                stderr=log_handle,
                creationflags=0x08000000 | 0x00000200, # CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP
            )
        self.child_procs()[name] = proc

        # Verify the process didn't crash immediately
        await asyncio.sleep(2)
        if proc.poll() is not None:
            return JSONResponse(
                {"error": f"{name} crashed on startup (exit code {proc.returncode}). Check {log_file.name}"},
                status_code=500,
            )

        return JSONResponse({"status": f"{name} starting on :{port}", "pid": proc.pid})

    async def action_start(self, name: str):
        if name not in self.instances():
            return JSONResponse({"error": f"Unknown instance: {name}"}, status_code=404)
        async with self._instance_lifecycle_lock(name):
            return await self._start_instance_locked(name)

    async def action_restart(self, name: str):
        if name not in self.instances():
            return JSONResponse({"error": f"Unknown instance: {name}"}, status_code=404)
        async with self._instance_lifecycle_lock(name):
            try:
                await self._stop_instance_and_verify(name)
            except Exception as exc:
                return JSONResponse({"error": str(exc)}, status_code=409)
            return await self._start_instance_locked(name)

    async def admin_shutdown(self):
        """Shut down the admin server itself."""
        if self.server_ref():
            self.server_ref()[0].should_exit = True
            return JSONResponse({"status": "admin shutting down"})
        os.kill(os.getpid(), signal.SIGINT)
        return JSONResponse({"status": "admin shutting down (signal)"})

    async def admin_restart(self):
        """Respawn admin only after the exact current PID has exited."""
        if os.environ.get("PYTEST_CURRENT_TEST"):
            return JSONResponse(
                {"error": "pytest may not invoke the live admin restart route"},
                status_code=409,
            )
        if self._admin_restart_requested:
            state = self._admin_restart_status()
            if state["helper_exit_code"] is not None:
                # This POST is a new, explicit user action. A failed helper must not
                # latch the dashboard in "already requested" forever. Status polling
                # never enters this path, and a still-live helper is never duplicated.
                print(f"[ADMIN-RESTART] Explicit retry after helper {state['helper_pid']} exited ({state['helper_exit_code']})", flush=True)
                self._admin_restart_requested = False
                self._admin_restart_helper = None
                self._admin_restart_requested_at = None
            else:
                return JSONResponse(
                    {"status": f"admin restart already requested on :{self.admin_port()}",
                     "old_pid": os.getpid(), **state},
                    status_code=202,
                )

        print(f"[ADMIN-RESTART] Request received for admin PID {os.getpid()}", flush=True)
        try:
            old_identity = self._process_identity(os.getpid(), fail_closed=True)
        except _ProcessInspectionError as exc:
            return JSONResponse({"error": str(exc)}, status_code=409)
        if not old_identity:
            return JSONResponse(
                {"error": "Cannot verify the current admin process identity"},
                status_code=409,
            )

        admin_dir = self.root
        child_log = admin_dir / "admin_server.log"
        helper_args = [
            preferred_python_executable(admin_dir),
            str((self.root / "admin_server.py").resolve()),
            "--restart-admin-after-pid",
            str(old_identity[0]),
            repr(old_identity[1]),
            str(self.admin_port()),
        ]
        try:
            helper_log = open(child_log, "a", encoding="utf-8")
        except OSError as exc:
            error = f"Could not open admin restart log: {exc}"
            print(f"[ADMIN-RESTART] {error}", flush=True)
            return JSONResponse({"error": error, "old_pid": old_identity[0]}, status_code=500)
        helper_kwargs: dict = {
            "env": os.environ.copy(),
            "cwd": str(admin_dir),
            "stdout": helper_log,
            "stderr": helper_log,
        }
        if sys.platform == "win32":
            helper_kwargs["creationflags"] = (
                getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
                | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
            )
        else:
            helper_kwargs["start_new_session"] = True
        try:
            helper = subprocess.Popen(helper_args, **helper_kwargs)
        except Exception as exc:
            helper_log.close()
            print(f"[ADMIN-RESTART] Helper launch failed: {exc}", flush=True)
            return JSONResponse(
                {"error": f"Could not start admin restart helper: {exc}", "old_pid": old_identity[0]},
                status_code=500,
            )
        helper_log.close()
        self._admin_restart_helper = helper
        self._admin_restart_requested_at = time.time()
        self._admin_restart_requested = True
        print(f"[ADMIN-RESTART] Accepted: old admin PID {old_identity[0]}, helper PID {helper.pid}", flush=True)

        async def _exit_soon():
            await asyncio.sleep(0.5)
            if self.server_ref():
                self.server_ref()[0].should_exit = True
            else:
                os.kill(os.getpid(), signal.SIGINT)

        asyncio.create_task(_exit_soon())
        return JSONResponse(
            {
                "status": f"admin restarting on :{self.admin_port()}",
                "old_pid": old_identity[0],
                "helper_pid": helper.pid,
            }
        )
