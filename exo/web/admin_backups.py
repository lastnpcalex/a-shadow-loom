"""Admin Backups: install, supervise and schedule the optional Backrest component.

Admin is machine-level, so one coordinator serves every Loom instance. State
lives beside Backrest's own files (never in a checkout): settings, generated
secrets, the folder catalog and decisions, and the exact PID/create-time of
the Backrest process Admin started.

Folders: Admin merges every reachable instance's workspace catalog with named
instances' workspace roots (see ``exo.backup.folders``). Defaults are applied
once, after the candidates' sizes are measured; folders seen later stay "new"
until the owner opts in or out.

Loom owns timing. Plans carry no schedule; this service triggers a backup when
a folder is due, skipping it while any Loom instance reports a running agent
turn there (a ``.git`` copied mid-operation may not restore), and refusing when
the repository has reached its storage cap. Restores happen in Backrest's own
dashboard, which always requires a login.
"""
from __future__ import annotations

import asyncio
import json
import os
import secrets
import subprocess
import tempfile
import time
from collections.abc import Awaitable, Callable, Mapping
from pathlib import Path
from typing import Any

import httpx
import psutil
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from exo.backup import backrest, folders

GIB = 1024 ** 3
_DEFAULTS = {
    "enabled": False,
    "repository": None,
    "workspaces": [],
    "plan_excludes": {},
    "interval_minutes": 30,
    "cap_gb": 20,
    "host": "127.0.0.1",
    "port": backrest.DEFAULT_PORT,
    "catalog": {},
    "decisions": {},
    "reasons": {},
    "sizes": {},
    "defaults_applied": False,
    "catalog_at": 0,
}
_HIGH_WATERMARK = 0.85   # make room before a backup once the repo reaches this share of the cap
_LOW_WATERMARK = 0.70    # ...and keep removing old snapshots until it is below this
_TASK_TIMEOUT_SECONDS = 4 * 3600
_TERMINAL = {"STATUS_SUCCESS", "STATUS_WARNING", "STATUS_ERROR",
             "STATUS_USER_CANCELLED", "STATUS_SYSTEM_CANCELLED"}
_TICK_SECONDS = 60
_CATALOG_SECONDS = 600
_RESTART_BACKOFF_SECONDS = 300
_BACKUP_TIMEOUT_SECONDS = 6 * 3600


def _fetch(url: str) -> bytes:
    response = httpx.get(url, follow_redirects=True, timeout=300)
    response.raise_for_status()
    return response.content


def _overlaps(a: str | Path, b: str | Path) -> bool:
    a, b = folders.norm(a), folders.norm(b)
    return a == b or folders.inside(a, b) or folders.inside(b, a)


class BackupService:
    def __init__(self, *, list_instances: Callable[[], Mapping[str, dict]],
                 get_instance: Callable[..., Awaitable[httpx.Response]],
                 root: Path | None = None, key: str | None = None,
                 fetch: Callable[[str], bytes] = _fetch,
                 clock: Callable[[], float] = time.time,
                 exists: Callable[[str], bool] = os.path.isdir,
                 environ: Mapping[str, str] | None = None):
        self._list_instances = list_instances
        self._get_instance = get_instance
        self._fetch = fetch
        self._clock = clock
        self._exists = exists
        self._environ = environ
        try:
            self.key = key or backrest.platform_key()
            self.unsupported = None
        except backrest.BackrestError as exc:
            self.key, self.unsupported = "linux-x86_64", str(exc)
        self.inst = backrest.installation(root, self.key)
        self.state_path = self.inst.root / "loom-backups.json"
        self.log_path = self.inst.root / "backrest.log"
        # Lifecycle (install/start/stop), backups and state writes are separate:
        # a multi-hour backup must not block saving settings.
        self._lock = asyncio.Lock()
        self._backup_lock = asyncio.Lock()
        self._state_lock = asyncio.Lock()
        self._proc: subprocess.Popen | None = None
        self._loop_task: asyncio.Task | None = None
        self._measure_task: asyncio.Task | None = None
        self._active_plan: str | None = None
        self._last_start_failure = 0.0
        self._installing = False
        self.poll_seconds = 2.0  # Backrest operation polling interval

    # ── state ──────────────────────────────────────────────────────────
    def load_state(self) -> dict:
        try:
            stored = json.loads(self.state_path.read_text(encoding="utf-8"))
        except (FileNotFoundError, json.JSONDecodeError):
            stored = {}
        state = {**json.loads(json.dumps(_DEFAULTS)), "last_triggered": {}, "results": {}, **stored}
        state["repository"] = state.get("repository") or str(backrest.default_repository())
        # Folders saved before the catalog existed become manual, switched-on entries.
        for path in state.get("workspaces") or []:
            key = folders.norm(path)
            if key not in state["catalog"]:
                state["catalog"][key] = self._manual_entry(path)
                state["decisions"].setdefault(key, "on")
        return state

    def save_state(self, state: dict) -> None:
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=self.state_path.parent, prefix=".loom-backups.")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(state, handle, indent=2)
            os.replace(tmp, self.state_path)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise

    async def _update(self, change: Callable[[dict], Any]) -> dict:
        async with self._state_lock:
            state = self.load_state()
            change(state)
            self.save_state(state)
            return state

    def _record(self, state: dict, workspace: str, status: str, message: str = "") -> None:
        state.setdefault("results", {})[backrest.plan_id(workspace)] = {
            "status": status, "at": self._clock(), "message": message}

    @staticmethod
    def _manual_entry(path: str) -> dict:
        return {"path": str(path), "sources": ["manual"], "conversations": 0, "messages": 0,
                "updated_at": 0.0, "instance_root": False}

    @staticmethod
    def _ensure_secrets(state: dict) -> None:
        # The repository password is irrecoverable if lost; it is kept here and
        # in Backrest's config, and can be revealed from the Backups page.
        state.setdefault("repo_password", backrest.new_repository_password())
        if not state.get("login_password") or not state.get("login_hash"):
            state["login_password"] = secrets.token_urlsafe(18)
            state["login_hash"] = backrest.bcrypt_field(state["login_password"])

    def _derive(self, state: dict) -> None:
        roots, excludes = folders.plans(state["catalog"], state["decisions"], exists=self._exists)
        for root in roots:
            if _overlaps(root, state["repository"]):
                raise ValueError(f"The repository must not be inside {root}, or contain it")
        state["workspaces"], state["plan_excludes"] = roots, excludes

    def validate_settings(self, payload: dict, state: dict) -> dict:
        updated = json.loads(json.dumps(state))
        if "enabled" in payload:
            updated["enabled"] = bool(payload["enabled"])
        if "interval_minutes" in payload:
            updated["interval_minutes"] = max(5, min(24 * 60, int(payload["interval_minutes"])))
        if "cap_gb" in payload:
            updated["cap_gb"] = max(1, min(100_000, int(payload["cap_gb"])))
        if "port" in payload:
            updated["port"] = int(payload["port"])
        if "host" in payload:
            updated["host"] = str(payload["host"]).strip()
        backrest.bind_address(updated["host"], updated["port"])  # raises on unsafe values
        if "repository" in payload:
            repository = Path(str(payload["repository"]).strip())
            if not repository.is_absolute():
                raise ValueError("The repository path must be absolute")
            updated["repository"] = str(repository)
        added = [*(payload.get("add_folders") or []), *(payload.get("workspaces") or [])]
        for raw in added:
            path = Path(str(raw).strip())
            if not path.is_absolute() or not self._exists(str(path)):
                raise ValueError(f"Not an existing folder: {raw}")
            path = str(path.resolve())
            key = folders.norm(path)
            updated["catalog"].setdefault(key, self._manual_entry(path))
            updated["decisions"][key] = "on"
        for raw, decision in (payload.get("decisions") or {}).items():
            key = folders.norm(str(raw))
            if key not in updated["catalog"]:
                raise ValueError(f"Unknown folder: {raw}")
            if decision not in ("on", "off"):
                raise ValueError(f"Choose on or off for {raw}")
            updated["decisions"][key] = decision
        self._derive(updated)
        return updated

    # ── folder catalog ─────────────────────────────────────────────────
    async def refresh_catalog(self, *, force: bool = False) -> dict:
        state = self.load_state()
        if not force and self._clock() - float(state.get("catalog_at") or 0) < _CATALOG_SECONDS:
            return state
        sources: dict[str, dict] = {}
        for name, info in list(self._list_instances().items()):
            entry = {"rows": [], "workspace_root": info.get("workspace_root")}
            try:
                response = await self._get_instance(info["port"], "/api/search-space/workspaces", timeout=4.0)
                if response.status_code == 200 and isinstance(response.json(), list):
                    entry["rows"] = response.json()
            except Exception:
                pass  # an offline instance keeps its previously seen folders
            sources[name] = entry
        merged = folders.merge_catalogs(sources)

        def change(s: dict) -> None:
            catalog = {}
            for key, item in s["catalog"].items():
                # Keep manual folders, chosen folders and anything seen before;
                # a deleted conversation must not silently drop a protected folder.
                catalog[key] = item
            for key, item in merged.items():
                previous = catalog.get(key, {})
                catalog[key] = {**item, "sources": sorted(set(item["sources"]) | (
                    {"manual"} if "manual" in previous.get("sources", []) else set()))}
            s["catalog"], s["catalog_at"] = catalog, self._clock()
            if s["defaults_applied"]:
                self._derive(s)

        state = await self._update(change)
        self._kick_measurement()
        return state

    def _kick_measurement(self) -> None:
        if self._measure_task is None or self._measure_task.done():
            try:
                self._measure_task = asyncio.get_running_loop().create_task(self._measure_pending())
            except RuntimeError:
                pass

    async def _measure_pending(self) -> None:
        while True:
            state = self.load_state()
            pending = list(folders.candidates_to_measure(
                state["catalog"], state["decisions"], state["sizes"], now=self._clock(),
                exists=self._exists, environ=self._environ))
            if not pending:
                break
            key = pending[0]
            result = await asyncio.to_thread(folders.measure, state["catalog"][key]["path"])
            result["measured_at"] = self._clock()
            await self._update(lambda s: s["sizes"].__setitem__(key, result))
        await self._apply_defaults_if_ready()

    async def _apply_defaults_if_ready(self) -> None:
        state = self.load_state()
        if state["defaults_applied"] or not state["catalog"]:
            return
        pending = list(folders.candidates_to_measure(
            state["catalog"], state["decisions"], state["sizes"], now=self._clock(),
            exists=self._exists, environ=self._environ))
        if pending:
            return

        def change(s: dict) -> None:
            result = folders.apply_defaults(s["catalog"], s["sizes"], s["decisions"],
                                            s["cap_gb"] * GIB, exists=self._exists,
                                            environ=self._environ)
            s["decisions"], s["reasons"] = result["decisions"], {**s["reasons"], **result["reasons"]}
            s["defaults_applied"] = True
            self._derive(s)

        await self._update(change)

    # ── Backrest process ───────────────────────────────────────────────
    def _owned_process(self, state: dict) -> psutil.Process | None:
        pid, created = state.get("pid"), state.get("pid_create_time")
        if not pid or created is None:
            return None
        try:
            process = psutil.Process(int(pid))
            if abs(process.create_time() - float(created)) < 1 and process.is_running():
                return process
        except (psutil.Error, ValueError):
            pass
        return None

    def is_running(self, state: dict | None = None) -> bool:
        if self._proc is not None and self._proc.poll() is None:
            return True
        return self._owned_process(state or self.load_state()) is not None

    def _base_url(self, state: dict) -> str:
        host = state["host"]
        return f"http://[{host}]:{state['port']}" if ":" in host else f"http://{host}:{state['port']}"

    async def rpc(self, state: dict, method: str, body: dict, *, timeout: float = 10) -> Any:
        async with httpx.AsyncClient(timeout=timeout) as client:
            response = await client.post(
                f"{self._base_url(state)}/v1.Backrest/{method}", json=body,
                auth=(backrest.LOGIN_USER, state.get("login_password") or ""))
        if response.status_code >= 400:
            # Backrest explains failures in a JSON body; keep its words.
            try:
                detail = response.json().get("message") or response.text
            except ValueError:
                detail = response.text
            raise httpx.HTTPStatusError(
                f"Backrest {method} failed ({response.status_code}): {detail[:300]}",
                request=response.request, response=response)
        return response.json() if response.content else {}

    def _write_config(self, state: dict) -> None:
        config = backrest.build_config(
            instance="loom", repository=state["repository"], password=state["repo_password"],
            workspaces=state["workspaces"], login_hash=state["login_hash"],
            plan_excludes=state.get("plan_excludes") or {},
            existing=backrest.read_config(self.inst))
        backrest.write_config(self.inst, config)

    async def _start_locked(self, state: dict) -> None:
        if self.unsupported:
            raise RuntimeError(self.unsupported)
        if not backrest.is_installed(self.inst):
            raise RuntimeError("Backrest is not installed")
        if not state["workspaces"]:
            raise RuntimeError("Choose at least one folder to protect first")
        if self.is_running(state):
            return
        self._ensure_secrets(state)
        Path(state["repository"]).parent.mkdir(parents=True, exist_ok=True)
        self._write_config(state)
        self.inst.data_dir.mkdir(parents=True, exist_ok=True)
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        with open(self.log_path, "a", encoding="utf-8", errors="replace") as log:
            self._proc = subprocess.Popen(
                backrest.command(self.inst, port=state["port"], host=state["host"], key=self.key),
                cwd=str(self.inst.root), stdin=subprocess.DEVNULL, stdout=log,
                stderr=subprocess.STDOUT, creationflags=flags)
        pid, created = self._proc.pid, psutil.Process(self._proc.pid).create_time()

        def remember(s: dict) -> None:
            s["pid"], s["pid_create_time"] = pid, created
            for field in ("repo_password", "login_password", "login_hash"):
                s[field] = state[field]

        await self._update(remember)
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            if self._proc.poll() is not None:
                raise RuntimeError(f"Backrest exited during startup (code {self._proc.returncode}); see {self.log_path}")
            try:
                # A missing selector is rejected as "empty selector".
                await self.rpc(state, "GetOperations", {"selector": {}, "lastN": "1"}, timeout=2)
                return
            except (httpx.HTTPError, ValueError):
                await asyncio.sleep(0.5)
        raise RuntimeError(f"Backrest did not become ready; see {self.log_path}")

    async def _stop_locked(self, state: dict) -> None:
        if self._active_plan:
            raise RuntimeError("A backup is running; stop it after it finishes")
        process = self._owned_process(state)
        if process is None and self._proc is not None and self._proc.poll() is None:
            process = psutil.Process(self._proc.pid)
        if process is not None:
            # No verified graceful shutdown on Windows; only stopped while idle.
            process.terminate()
            try:
                await asyncio.to_thread(process.wait, 10)
            except psutil.TimeoutExpired:
                process.kill()
        self._proc = None
        await self._update(lambda s: s.update(pid=None, pid_create_time=None))

    # ── backups ────────────────────────────────────────────────────────
    async def busy_workspaces(self) -> set[str]:
        """Folders with a running agent turn on any reachable instance."""
        busy: set[str] = set()
        for _name, info in list(self._list_instances().items()):
            try:
                response = await self._get_instance(info["port"], "/api/generations", timeout=2.0)
            except Exception:
                continue
            if response.status_code != 200:
                continue
            for row in response.json() or []:
                if row.get("project_dir"):
                    busy.add(row["project_dir"])
        return busy

    # ── storage cap ────────────────────────────────────────────────────
    # Backrest's documented-stable API covers Backup/GetOperations only; these
    # calls (DoRepoTask, ListSnapshots, Forget) are pinned to 1.14.1's proto.
    async def _wait_operation(self, state: dict, op_id: Any) -> str:
        if not op_id or str(op_id) == "0":
            return "STATUS_SUCCESS"  # nothing was scheduled
        deadline = time.monotonic() + _TASK_TIMEOUT_SECONDS
        missing = 0
        while time.monotonic() < deadline:
            ops = await self.rpc(state, "GetOperations", {"selector": {"ids": [str(op_id)]}}, timeout=10)
            listed = ops.get("operations", [])
            for op in listed:
                if op.get("status") in _TERMINAL:
                    return op["status"]
            # Backrest deletes a finished snapshot-forget's own record along
            # with the snapshot. Callers verify the effect instead.
            missing = missing + 1 if not listed else 0
            if missing >= 3:
                return "STATUS_GONE"
            await asyncio.sleep(self.poll_seconds)
        raise TimeoutError(f"Backrest operation {op_id} did not finish")

    async def _repo_task(self, state: dict, task: str) -> str:
        response = await self.rpc(state, "DoRepoTask", {"repoId": "loom", "task": task}, timeout=30)
        return await self._wait_operation(state, response.get("operationId"))

    async def _forgettable(self, state: dict) -> list[tuple[int, str, str]]:
        """(time, plan, snapshot) for every snapshot except each folder's newest."""
        candidates = []
        for workspace in state["workspaces"]:
            plan = backrest.plan_id(workspace)
            listing = await self.rpc(state, "ListSnapshots", {"repoId": "loom", "planId": plan}, timeout=60)
            snaps = sorted(listing.get("snapshots", []), key=lambda s: int(s.get("unixTimeMs") or 0))
            candidates += [(int(s.get("unixTimeMs") or 0), plan, s["id"]) for s in snaps[:-1]]
        return sorted(candidates)

    async def make_room(self, state: dict) -> tuple[bool, str]:
        """Free space before a backup. Never removes a folder's newest snapshot."""
        cap = state["cap_gb"] * GIB
        measure = lambda: asyncio.to_thread(backrest.repository_bytes, state["repository"])
        before = used = await measure()
        if used < cap * _HIGH_WATERMARK:
            return True, ""
        removed = 0
        # Backrest applies each plan's retention after its backups; TASK_FORGET
        # is repo-level and refuses without a repo policy. Reclaim what retention
        # already forgot, then drop the oldest snapshots in batches.
        await self._repo_task(state, "TASK_PRUNE")
        used = await measure()
        while used >= cap * _LOW_WATERMARK:
            candidates = await self._forgettable(state)
            if not candidates:
                break
            batch = candidates[:max(1, len(candidates) // 4)]
            for _when, plan, snapshot in batch:
                response = await self.rpc(state, "Forget", {"repoId": "loom", "planId": plan,
                                                            "snapshotId": snapshot}, timeout=60)
                status = await self._wait_operation(state, response.get("operationId"))
                if status in ("STATUS_ERROR", "STATUS_USER_CANCELLED", "STATUS_SYSTEM_CANCELLED"):
                    raise RuntimeError(f"Backrest could not forget snapshot {snapshot[:8]} ({status})")
            remaining = {snap for _w, _p, snap in await self._forgettable(state)}
            stuck = [snap for _w, _p, snap in batch if snap in remaining]
            if stuck:
                raise RuntimeError(f"{len(stuck)} snapshot(s) were not removed; stopping cleanup")
            removed += len(batch)
            await self._repo_task(state, "TASK_PRUNE")
            used = await measure()
        message = (f"Freed {(before - used) / GIB:.1f} GiB (removed {removed} older snapshots); "
                   f"now {used / GIB:.1f} of {state['cap_gb']} GiB")
        await self._update(lambda s: s.__setitem__("maintenance", {"at": self._clock(), "message": message}))
        if used >= cap:
            return False, (f"Storage cap reached even after removing older backups: the newest backup of "
                           f"each folder needs {used / GIB:.1f} of {state['cap_gb']} GiB. "
                           f"Raise the cap or uncheck a folder.")
        return True, message

    async def backup(self, workspace: str, *, reason: str) -> dict:
        plan = backrest.plan_id(workspace)

        async def finish(status: str, message: str) -> dict:
            state = await self._update(lambda s: self._record(s, workspace, status, message))
            return state["results"][plan]

        async with self._backup_lock:
            state = self.load_state()
            if folders.norm(workspace) not in {folders.norm(w) for w in state["workspaces"]}:
                raise ValueError("That folder is not protected")
            if not self.is_running(state):
                return await finish("error", "Backrest is not running")
            busy = await self.busy_workspaces()
            if any(_overlaps(workspace, active) for active in busy):
                return await finish("skipped", "An agent turn is running in this folder")
            self._active_plan = "freeing space"  # Stop refuses while this is set
            try:
                fits, why = await self.make_room(state)
            except Exception as exc:
                fits, why = False, f"Could not free space: {exc}"
            finally:
                self._active_plan = None
            if not fits:
                return await finish("not_backed_up", why)
            await self._update(lambda s: s.setdefault("last_triggered", {}).__setitem__(plan, self._clock()))
            self._active_plan = plan
            try:
                await self.rpc(state, "Backup", {"value": plan}, timeout=_BACKUP_TIMEOUT_SECONDS)
                status, message = "ok", f"Backed up ({reason})"
            except Exception as exc:
                status, message = "error", f"Backup failed: {exc}"
            finally:
                self._active_plan = None
            return await finish(status, message)

    async def tick(self) -> None:
        try:
            await self.refresh_catalog()
        except Exception as exc:
            print(f"[BACKUPS] folder discovery failed: {exc!r}")
        state = self.load_state()
        if not state["enabled"] or self.unsupported or not backrest.is_installed(self.inst):
            return
        if not state["workspaces"]:
            return
        if not self.is_running(state):
            if self._clock() - self._last_start_failure < _RESTART_BACKOFF_SECONDS:
                return
            async with self._lock:
                try:
                    await self._start_locked(self.load_state())
                except Exception as exc:
                    self._last_start_failure = self._clock()
                    print(f"[BACKUPS] Backrest start failed: {exc}")
                    return
        now = self._clock()
        for workspace in self.load_state()["workspaces"]:
            last = self.load_state().get("last_triggered", {}).get(backrest.plan_id(workspace), 0)
            if now - last >= state["interval_minutes"] * 60:
                await self.backup(workspace, reason="scheduled")

    async def _loop(self) -> None:
        while True:
            try:
                await self.tick()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                print(f"[BACKUPS] scheduler error: {exc!r}")
            await asyncio.sleep(_TICK_SECONDS)

    def start_scheduler(self) -> None:
        if self._loop_task is None or self._loop_task.done():
            self._loop_task = asyncio.create_task(self._loop())

    async def close(self) -> None:
        """Stop scheduling and measuring. Backrest keeps running, like other sidecars."""
        for task in (self._loop_task, self._measure_task):
            if task is not None:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
        self._loop_task = self._measure_task = None

    # ── status ─────────────────────────────────────────────────────────
    def summary(self, state: dict | None = None) -> dict:
        state = state or self.load_state()
        new = folders.new_folders(state["catalog"], state["decisions"]) if state["defaults_applied"] else []
        return {"new_count": len(new), "enabled": state["enabled"],
                "running": self.is_running(state), "defaults_applied": state["defaults_applied"]}

    async def status(self) -> dict:
        try:
            await self.refresh_catalog()
        except Exception as exc:
            print(f"[BACKUPS] folder discovery failed: {exc!r}")
        await self._apply_defaults_if_ready()
        state = self.load_state()
        running = self.is_running(state)
        used = None
        if Path(state["repository"]).exists():
            used = await asyncio.to_thread(backrest.repository_bytes, state["repository"])
        rows = folders.describe(state["catalog"], state["decisions"], state["sizes"], state["reasons"],
                                exists=self._exists, environ=self._environ)
        plan_status = {}
        for workspace in state["workspaces"]:
            plan = backrest.plan_id(workspace)
            item = {"last_triggered": state.get("last_triggered", {}).get(plan),
                    "result": state.get("results", {}).get(plan), "backrest": None}
            if running:
                try:
                    ops = await self.rpc(state, "GetOperations",
                                         {"selector": {"planId": plan}, "lastN": "50"}, timeout=5)
                    item["backrest"] = backrest.summarize_operations(ops.get("operations", []))
                except Exception as exc:
                    item["backrest_error"] = str(exc)
            plan_status[folders.norm(workspace)] = item
        selected = sum((state["sizes"].get(folders.norm(w)) or {}).get("bytes", 0) for w in state["workspaces"])
        for row in rows:
            row.update(plan_status.get(row["key"], {}))
        return {
            "supported": self.unsupported is None, "unsupported_reason": self.unsupported,
            "installed": backrest.is_installed(self.inst), "installing": self._installing,
            "backrest_version": backrest.BACKREST_VERSION, "restic_version": backrest.RESTIC_VERSION,
            "running": running, "active_plan": self._active_plan,
            "enabled": state["enabled"], "repository": state["repository"],
            "interval_minutes": state["interval_minutes"], "cap_gb": state["cap_gb"],
            "used_bytes": used, "selected_bytes": selected, "host": state["host"], "port": state["port"],
            "dashboard_url": self._base_url(state) + "/", "login_user": backrest.LOGIN_USER,
            "folders": rows, "workspaces": state["workspaces"],
            "maintenance": state.get("maintenance"),
            "measuring": self._measure_task is not None and not self._measure_task.done(),
            **self.summary(state), "root": str(self.inst.root),
        }

    # ── routes ─────────────────────────────────────────────────────────
    def router(self) -> APIRouter:
        router = APIRouter()

        def _error(exc: Exception, code: int = 400) -> JSONResponse:
            return JSONResponse({"error": str(exc)}, status_code=code)

        @router.get("/api/backups/status")
        async def api_status():
            return JSONResponse(await self.status(), headers={"Cache-Control": "no-store"})

        @router.get("/api/backups/summary")
        async def api_summary():
            """Cheap badge data from the cached catalog; no discovery or Backrest calls."""
            return JSONResponse(self.summary(), headers={"Cache-Control": "no-store"})

        @router.post("/api/backups/install")
        async def api_install():
            if self.unsupported:
                return _error(RuntimeError(self.unsupported))
            async with self._lock:
                self._installing = True
                try:
                    await asyncio.to_thread(backrest.install, self.inst, fetch=self._fetch, key=self.key)
                except Exception as exc:
                    return _error(exc, 502)
                finally:
                    self._installing = False
            return JSONResponse(await self.status())

        @router.post("/api/backups/settings")
        async def api_settings(request: Request):
            payload = await request.json()
            async with self._lock:
                async with self._state_lock:
                    try:
                        state = self.validate_settings(payload, self.load_state())
                    except (ValueError, TypeError, backrest.BackrestError) as exc:
                        return _error(exc)
                    self._ensure_secrets(state)
                    self.save_state(state)
                restart_note = None
                if self.is_running(state):
                    if self._active_plan:
                        restart_note = "Saved; Backrest picks up the change after the running backup"
                    else:
                        try:
                            await self._stop_locked(state)
                            if state["enabled"] and state["workspaces"]:
                                await self._start_locked(self.load_state())
                        except Exception as exc:
                            return _error(exc, 500)
            self._kick_measurement()
            body = await self.status()
            if restart_note:
                body["note"] = restart_note
            return JSONResponse(body)

        @router.post("/api/backups/rescan")
        async def api_rescan():
            await self.refresh_catalog(force=True)
            return JSONResponse(await self.status())

        @router.post("/api/backups/start")
        async def api_start():
            async with self._lock:
                try:
                    await self._start_locked(self.load_state())
                except Exception as exc:
                    return _error(exc, 500)
            return JSONResponse(await self.status())

        @router.post("/api/backups/stop")
        async def api_stop():
            async with self._lock:
                try:
                    await self._stop_locked(self.load_state())
                except Exception as exc:
                    return _error(exc, 409)
            return JSONResponse(await self.status())

        @router.post("/api/backups/run")
        async def api_run(request: Request):
            payload = await request.json()
            try:
                result = await self.backup(str(payload.get("workspace") or ""), reason="manual")
            except ValueError as exc:
                return _error(exc)
            return JSONResponse({"result": result, **(await self.status())})

        @router.post("/api/backups/secrets")
        async def api_secrets():
            """Explicit reveal for the owner: dashboard login and repository password."""
            async with self._state_lock:
                state = self.load_state()
                self._ensure_secrets(state)
                self.save_state(state)
            return JSONResponse({"login_user": backrest.LOGIN_USER,
                                 "login_password": state["login_password"],
                                 "repository_password": state["repo_password"]},
                                headers={"Cache-Control": "no-store"})

        return router
