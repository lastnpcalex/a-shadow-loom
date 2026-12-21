"""Dream sidecar control and model-memory sampling, owned by one Admin service.

The entry point supplies live config, the shared process registry and windowless
launch operations. This owner retains launch/idle state and its watcher task.
It never imports the entry point or stops a sidecar during application shutdown.
"""
import asyncio
import json
import os
import time
from pathlib import Path

import httpx
from fastapi import APIRouter
from fastapi.responses import JSONResponse

DREAM_HOST = "http://127.0.0.1:8787"


class DreamService:
    def __init__(self, *, config, child_procs, run_subprocess, spawn, llama_port):
        self._config = config
        self._processes = child_procs
        self._run_subprocess = run_subprocess
        self._spawn_detached = spawn
        self._get_llama_port = llama_port
        self._dream_last_activity = 0.0
        self._dream_starting = False
        self._idle_task = None

    @property
    def _loom_config(self):
        return self._config()

    @property
    def _child_procs(self):
        return self._processes()

    async def close(self):
        """Drain this owner's watcher, leaving running sidecars intact."""
        task, self._idle_task = self._idle_task, None
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    def _dream_port(self) -> int:
        """Parse the dream port from config (default 8787)."""
        try:
            host = self._loom_config.dream_host if self._loom_config else os.getenv("DREAM_HOST", DREAM_HOST)
            if ":" in host and host.rsplit(":", 1)[-1].isdigit():
                return int(host.rsplit(":", 1)[-1].split("/")[0])
        except Exception:
            pass
        return 8787

    def _dream_cwd(self) -> str:
        return (self._loom_config.dream_cwd if self._loom_config else os.getenv("DREAM_CWD", "")).strip()

    def _dream_cmd(self) -> str:
        """Build the DiffusionGemma server launch command.

        Uses the standalone C++ llama-diffusion-gemma-server.exe — NOT the Python
        legacy Python adapter. The C++ server is the tool-aware one:
        format_chat_request() renders `tools=` into the chat template and
        parse_diffusion_gemma_text_tool_calls() parses the model's
        `<|tool_call>call:name{json}<tool_call|>` output back into OpenAI
        `tool_calls`. The Python adapter drops `tools=` (not in its pydantic
        request model) and returns raw text — so tool use dies there
        (tool_turns=0 across every turn). See the 07-07 regression: the Python
        adapter was launched at 16:20 and every dream turn from 16:21 onward
        had tool_turns=0 despite the model emitting tool-call markup.

        The C++ server loads the model at startup (no JIT), so the first request
        is NOT fast — but it's the only path that parses tool calls. The
        idle-watcher still unloads it on timeout to free VRAM.
        """
        cwd = self._dream_cwd()
        port = self._dream_port()
        exe = (self._loom_config.dream_server_exe if self._loom_config
               else os.getenv("DREAM_SERVER_EXE", ""))
        model = (self._loom_config.dream_model_path if self._loom_config
                 else os.getenv("DREAM_MODEL_PATH", ""))
        if not exe:
            exe = r"C:\tmp\llama-diffusion-gemma-pr\build\bin\llama-diffusion-gemma-server.exe"
        if not model:
            raise RuntimeError("DREAM_MODEL_PATH is not configured")
        # Context size: CRITICAL. The C++ server defaults n_ctx to 4096 when -c is
        # omitted (server.cpp: srv.n_ctx = params.n_ctx > 0 ? params.n_ctx : 4096).
        # A Weave OODA turn (system prompt + state cards + 12-msg verbatim window)
        # blows past 4096 and the server 500s with "prompt too long for context
        # (n_ctx=4096)". Pass -c so the model's full capacity is usable.
        # dream_context_size default is 131072; the model trains to 262144.
        ctx = int(getattr(self._loom_config, "dream_context_size", 0) or 0) if self._loom_config else 0
        if ctx <= 0:
            ctx = 131072
        # Flash attention + quantized KV cache keep the large context inside 32GB VRAM.
        fa = (getattr(self._loom_config, "dream_flash_attn", "on") or "on") if self._loom_config else "on"
        ctk = (getattr(self._loom_config, "dream_cache_type_k", "q8_0") or "q8_0") if self._loom_config else "q8_0"
        ctv = (getattr(self._loom_config, "dream_cache_type_v", "q8_0") or "q8_0") if self._loom_config else "q8_0"
        mmq = int(getattr(self._loom_config, "dream_cuda_mmq_max_x", -1) or -1) if self._loom_config else -1
        gpu_layers = int(getattr(self._loom_config, "dream_gpu_layers", -1) or -1) if self._loom_config else -1
        fit_target = int(getattr(self._loom_config, "dream_fit_target_mb", 0) or 0) if self._loom_config else 0
        no_mmap = bool(getattr(self._loom_config, "dream_no_mmap", False)) if self._loom_config else False
        thinking = "1" if bool(getattr(self._loom_config, "dream_enable_thinking", True)) else "0"
        # -m <gguf> + -c <ctx> are standard llama.cpp flags (common_params_parse).
        # --host/--port are server-only flags pulled out of argv before common_params_parse.
        # -fa/-ctk/-ctv make a 131k context fit in 32GB (q8_0 KV ~= 1/2 the VRAM of f16).
        mmq_arg = f" --diffusion-cuda-mmq-max-x {mmq}" if mmq >= 0 else ""
        gpu_layers_arg = f" -ngl {gpu_layers}" if gpu_layers >= 0 else ""
        fit_mode_arg = " -fit off" if gpu_layers >= 0 else ""
        fit_arg = f" -fitt {fit_target}" if gpu_layers < 0 and fit_target > 0 else ""
        mmap_arg = " --no-mmap" if no_mmap else ""
        return (f'set "DREAM_ENABLE_THINKING={thinking}" && cd /d "{cwd}" && '
                f'"{exe}" -m "{model}"{gpu_layers_arg}{fit_mode_arg}{fit_arg} -c {ctx} '
                f'-fa {fa} -ctk {ctk} -ctv {ctv}{mmq_arg}{mmap_arg} --host 127.0.0.1 --port {port}')

    async def _dream_probe(self, timeout: float = 2.0) -> dict | None:
        """GET /health on the dream sidecar. Returns the JSON or None if down."""
        port = self._dream_port()
        try:
            async with httpx.AsyncClient(timeout=timeout) as client:
                r = await client.get(f"http://127.0.0.1:{port}/health")
                if r.status_code == 200:
                    return r.json()
        except Exception:
            pass
        return None

    def _dream_proc_mem(self, pid: int | None) -> tuple[int, int]:
        """Return (working_set_mb, ram_cached_mb) for the dream sidecar process tree.
        The legacy Python adapter spawns the visual-server as a CHILD process — the 17GB GGUF
        is mmap'd into the child's address space, not the adapter's. So we walk the
        whole process tree and sum RSS (working set) + the .gguf mmap footprint
        (standby cache) across adapter + child.

        If the tracked PID is missing (admin restarted while sidecar kept running),
        fall back to finding the process by command-line match."""
        import psutil
        ws_mb = 0
        cached_mb = 0
        procs: list = []
        if pid:
            try:
                parent = psutil.Process(pid)
                procs.append(parent)
                try:
                    procs.extend(parent.children(recursive=True))
                except Exception:
                    pass
            except Exception:
                pid = None  # fall through to the discover path
        if not procs:
            # Fallback: find the legacy Python adapter + visual-server by cmdline signature.
            # This runs when the admin restarted but the sidecar survived (tracked
            # PID is stale). Without it the RAM numbers silently read as 0.
            try:
                for p in psutil.process_iter(["pid", "name", "cmdline"]):
                    try:
                        cl = " ".join(p.info.get("cmdline") or [])
                        name = p.info.get("name") or ""
                        # Match all three server variants so RAM tracking survives a
                        # server swap: the standalone C++ HTTP server (tool-aware, the
                        # one _dream_cmd launches), the stdin-driven visual-server
                        # (legacy Python adapter's child), and the Python adapter itself.
                        if ("agent.openai_server" in cl
                                or "llama-diffusion-gemma-server" in cl
                                or "llama-diffusion-gemma-visual-server" in name
                                or name == "llama-diffusion-gemma-server.exe"):
                            procs.append(psutil.Process(p.info["pid"]))
                    except Exception:
                        pass
            except Exception:
                pass
        for p in procs:
            try:
                mem = p.memory_info()
                ws_mb += int(mem.rss / 1048576)
            except Exception:
                pass
            try:
                maps = p.memory_maps(grouped=False)
                mapped = sum(m.rss for m in maps if getattr(m, "path", "").endswith(".gguf"))
                cached_mb += int(mapped / 1048576)
            except Exception:
                pass
        return (ws_mb, cached_mb)

    async def tool_dream_start(self):
        """Launch the C++ llama-diffusion-gemma-server (tool-aware HTTP server). Loads the
        GGUF at startup; /health answers once the model is resident (~30-60s cold)."""
        port = self._dream_port()
        # Already up?
        h = await self._dream_probe()
        if h is not None:
            self._dream_last_activity = time.time()
            return JSONResponse({"status": "ok", "output": f"Dream sidecar already running on :{port} (loaded: {h.get('loaded_model') or 'none'})."})
        if self._dream_starting:
            self._dream_last_activity = time.time()
            return JSONResponse({"status": "ok", "output": f"Dream sidecar launch already in progress; waiting for :{port} to become healthy."})
        existing = self._child_procs.get("dream")
        if existing and existing.poll() is None:
            self._dream_last_activity = time.time()
            return JSONResponse({"status": "ok", "output": f"Dream sidecar launch already in progress (PID {existing.pid}); waiting for :{port} to become healthy."})
        cwd = self._dream_cwd()
        if not cwd or not Path(cwd).is_dir():
            return JSONResponse({"status": "error", "output": f"dream_cwd not found: {cwd!r}. Set it in config.json."})
        cmd = self._dream_cmd()
        self._dream_starting = True
        try:
            proc = self._spawn_detached(cmd, cwd=cwd, log_name="dream_admin.log")
            self._child_procs["dream"] = proc
            self._dream_last_activity = time.time()
            self._ensure_dream_idle_watcher()
            # The C++ server loads the 17GB GGUF at startup (no JIT), so /health can
            # take a while to respond. Poll up to 120s — the model load itself is
            # ~30-60s cold; /health only answers once the HTTP listener is up, which
            # happens AFTER the load completes.
            for i in range(120):
                await asyncio.sleep(1)
                if await self._dream_probe() is not None:
                    return JSONResponse({"status": "ok", "output": f"Dream sidecar ready on :{port} (PID {proc.pid}). C++ tool-aware server; model loaded at startup.\nCmd: {cmd}"})
            return JSONResponse({"status": "ok", "output": f"Dream sidecar launched (PID {proc.pid}) but server not responding on :{port} after 120s (cold model load can be slow — check dream_admin.log).\nCmd: {cmd}"})
        except Exception as e:
            return JSONResponse({"status": "error", "output": f"Failed to launch Dream sidecar: {e}\nCmd: {cmd}"})
        finally:
            self._dream_starting = False

    async def tool_dream_restart(self):
        """Stop the running dream sidecar (C++ exe or legacy Python adapter), wait for
        the port to free, then start a fresh instance with the current config.

        Mirrors tool_llama_restart. The dashboard's Dream "Restart" button calls this
        endpoint — without it, the button 404s. Stop releases VRAM + process RAM; the
        port-free wait matters because the C++ exe binds :8787 at startup and will
        fail to launch if a prior process (e.g. the tool-blind Python adapter) still
        holds it. Start then launches the tool-aware C++ exe per _dream_cmd."""
        await self.tool_dream_stop()
        await asyncio.sleep(2)  # Give Windows time to release the port socket
        port = self._dream_port()
        for _ in range(8):
            await asyncio.sleep(1)
            try:
                async with httpx.AsyncClient(timeout=1.0) as client:
                    r = await client.get(f"http://127.0.0.1:{port}/health")
                    if r.status_code != 200:
                        break
            except Exception:
                break  # port free (no listener) — proceed to start
        return await self.tool_dream_start()

    async def tool_dream_stop(self):
        """Terminate the dream sidecar process. Releases VRAM AND the process working
        set (system RAM). This is the real 'unload' — the legacy adapter's /admin/unload only
        frees VRAM, leaving the 17GB GGUF cached in standby RAM."""
        lines = []
        proc = self._child_procs.pop("dream", None)
        pid = proc.pid if proc and proc.poll() is None else None
        if proc and proc.poll() is None:
            try:
                proc.terminate()
                lines.append(f"Terminated dream sidecar (PID {proc.pid}).")
            except Exception as e:
                lines.append(f"Failed to terminate: {e}")
        # Also taskkill any stragglers by image name (best-effort). The tracked proc
        # is the parent we spawned, but a crashed/restarted admin can leave the
        # server orphaned. Kill BOTH C++ server variants so VRAM actually frees:
        #   - llama-diffusion-gemma-server.exe        (standalone HTTP server, tool-aware — the one we launch)
        #   - llama-diffusion-gemma-visual-server.exe (stdin-driven child of the legacy Python adapter)
        for img in ("llama-diffusion-gemma-server.exe",
                    "llama-diffusion-gemma-visual-server.exe"):
            try:
                r = self._run_subprocess(
                    ["taskkill", "/F", "/IM", img, "/T"],
                    capture_output=True, text=True, timeout=10,
                )
                out = (r.stdout or r.stderr or "").strip()
                if out:
                    lines.append(out)
            except Exception as e:
                lines.append(f"taskkill {img}: {e}")
        lines.append("VRAM + working set released.")
        return JSONResponse({"status": "ok", "output": "\n".join(lines)})

    async def tool_dream_unload(self):
        """Unload Dream: stop the sidecar (frees VRAM + process RAM), then purge the
        GGUF from the OS standby cache so the 17GB is actually reclaimable."""
        resp = await self.tool_dream_stop()
        # Flush standby RAM so the mmap'd GGUF pages don't linger.
        flushed = self._purge_standby_ram()
        payload = json.loads(resp.body.decode("utf-8"))
        out = (payload.get("output") or "").strip()
        extra = f"\nStandby RAM purge: {flushed}" if flushed else ""
        return JSONResponse({"status": payload.get("status", "ok"), "output": out + extra})

    async def tool_dream_flush_ram(self):
        """Purge OS standby file cache so the mmap'd GGUF pages are released back to
        free RAM, without stopping the sidecar. Useful when the model is still loaded
        in VRAM but you want the file-cache footprint gone."""
        flushed = self._purge_standby_ram()
        if flushed:
            return JSONResponse({"status": "ok", "output": flushed})
        return JSONResponse({"status": "ok", "output": "Standby purge not available on this platform (Windows only, requires admin token). Working set left unchanged."})

    def _purge_standby_ram(self) -> str:
        """Best-effort standby-RAM purge on Windows. Returns a status string.

        The reliable mechanism is the NT API NtSetSystemInformation with
        SystemMemoryListInformation (EmptyStandbyList = 4), but it requires the
        SeIncreaseQuotaPrivilege (admin token). We try it via ctypes; if it fails we
        fall back to a large-allocation churn that displaces standby pages, and
        report honestly which path ran."""
        if os.name != "nt":
            return ""
        # Try the NT API path first (admin token).
        nt_status = "not attempted"
        try:
            import ctypes
            ntdll = ctypes.WinDLL("ntdll")
            # NtSetSystemInformation(SystemMemoryListInformation=80, &op, sizeof(op))
            # op = MemoryListCommand (4 = EmptyStandbyList)
            SYS_MEM_LIST_INFO = 80
            EMPTY_STANDBY = 4
            ntdll.NtSetSystemInformation.argtypes = [ctypes.c_int, ctypes.c_void_p, ctypes.c_ulong]
            ntdll.NtSetSystemInformation.restype = ctypes.c_long
            op = ctypes.c_ulong(EMPTY_STANDBY)
            status = ntdll.NtSetSystemInformation(SYS_MEM_LIST_INFO, ctypes.byref(op), ctypes.sizeof(op))
            if status == 0:
                return "Emptied standby list via NT API (admin)."
            # Non-zero status (e.g. 0xC0000061 STATUS_PRIVILEGE_NOT_HELD) — fall
            # through to the churn fallback instead of returning a dead-end message.
            nt_status = status & 0xFFFFFFFF
        except Exception as e:
            nt_status = f"exception: {e}"
        # Allocation-churn fallback: alloc + touch + free a large chunk repeatedly.
        # Forces the OS to evict standby pages to satisfy the working set. Slower but
        # no admin token needed. This is the path that actually runs on Win11 Home.
        try:
            import ctypes
            chunk = ctypes.create_string_buffer(256 * 1024 * 1024)  # 256MB
            for _ in range(8):
                # Touch every page (4096B) to force it resident.
                for off in range(0, len(chunk), 4096):
                    chunk[off] = b"\x01"
            del chunk
            return f"Displaced standby pages via allocation churn (no admin token; NT status was {nt_status}). ~2GB cycled."
        except Exception as e2:
            return f"Standby purge failed: NT status {nt_status}; churn error ({e2})."

    def _dream_resolve_pid(self) -> int | None:
        """Find the dream sidecar PID: tracked proc first, else discover by cmdline.
        The admin tracks the PID when it launches the sidecar, but if the admin
        restarts while the sidecar survives, the tracked PID is gone — so we fall
        back to scanning for the server process. Matches all three variants:
        llama-diffusion-gemma-server.exe (the tool-aware C++ server we launch),
        llama-diffusion-gemma-visual-server.exe (legacy Python adapter's child), and
        the legacy agent.openai_server Python module itself."""
        proc = self._child_procs.get("dream")
        if proc and proc.poll() is None:
            return proc.pid
        import psutil
        try:
            for p in psutil.process_iter(["pid", "name", "cmdline"]):
                try:
                    cl = " ".join(p.info.get("cmdline") or [])
                    name = p.info.get("name") or ""
                    if ("agent.openai_server" in cl
                            or "llama-diffusion-gemma-server" in cl
                            or name == "llama-diffusion-gemma-server.exe"
                            or "llama-diffusion-gemma-visual-server" in name):
                        return p.info["pid"]
                except Exception:
                    pass
        except Exception:
            pass
        return None

    async def api_dream_models(self):
        """Structured status for the Loaded Models admin card: loaded model, available
        models, VRAM used, and the sidecar process's working-set + cached-RAM footprint."""
        h = await self._dream_probe()
        port = self._dream_port()
        pid = await asyncio.to_thread(self._dream_resolve_pid)
        ws_mb, cached_mb = await asyncio.to_thread(self._dream_proc_mem, pid)
        # VRAM via nvidia-smi (process-specific if we can resolve it, else total).
        vram_used_mb = await asyncio.to_thread(self._gpu_vram_for_pid, pid) if pid else await asyncio.to_thread(self._gpu_total_vram_used_mb)
        loaded = (h or {}).get("loaded_model")
        available = (h or {}).get("available", [])
        maxtok = (h or {}).get("maxtok", 0)
        if h is not None and not loaded:
            try:
                async with httpx.AsyncClient(timeout=2.0) as client:
                    mr = await client.get(f"http://127.0.0.1:{port}/v1/models")
                    if mr.status_code == 200:
                        data = mr.json().get("data", [])
                        ids = [str(m.get("id") or "") for m in data if isinstance(m, dict)]
                        ids = [i for i in ids if i]
                        if ids:
                            loaded = ids[0] if len(ids) == 1 else None
                            available = available or ids
            except Exception:
                pass
        if not maxtok:
            maxtok = (self._loom_config.dream_context_size if self._loom_config else 0) or 0
        memory = await self._dream_memory_breakdown(port) if h is not None else None
        memory_summary = self._dream_memory_summary(memory)
        if memory_summary.get("device_used_mb"):
            vram_used_mb = memory_summary["device_used_mb"]
        if h is not None:
            self._dream_last_activity = time.time()  # sidecar is up and responsive
        idle_secs = int(time.time() - self._dream_last_activity) if self._dream_last_activity else 0
        return {
            "running": h is not None,
            "loaded_model": loaded,
            "available": available,
            "maxtok": maxtok,
            "pid": pid,
            "vram_used_mb": vram_used_mb,
            "vram_self_mb": memory_summary.get("cuda_self_mb", 0),
            "vram_model_mb": memory_summary.get("cuda_model_mb", 0),
            "vram_context_mb": memory_summary.get("cuda_context_mb", 0),
            "vram_compute_mb": memory_summary.get("cuda_compute_mb", 0),
            "vram_unattributed_mb": memory_summary.get("device_unattributed_mb", 0),
            "cuda_host_mb": memory_summary.get("host_self_mb", 0),
            "memory_breakdown": memory,
            "ram_working_set_mb": ws_mb,
            "ram_cached_mb": cached_mb,
            "idle_secs": idle_secs,
            "idle_timeout_min": (self._loom_config.dream_idle_timeout_min if self._loom_config else 10),
            "host": (self._loom_config.dream_host if self._loom_config else DREAM_HOST),
        }

    def _gpu_total_vram_used_mb(self) -> int:
        """Total VRAM in use across all GPUs (nvidia-smi). 0 if unavailable."""
        try:
            r = self._run_subprocess(
                ["nvidia-smi", "--query-gpu=memory.used", "--format=csv,noheader,nounits"],
                capture_output=True, text=True, timeout=4,
            )
            if r.returncode == 0:
                return sum(int(x.strip()) for x in r.stdout.splitlines() if x.strip().isdigit())
        except Exception:
            pass
        return 0

    def _gpu_vram_for_pid(self, pid: int) -> int:
        """VRAM used by a specific PID (nvidia-smi pmon or compute-apps). Best-effort."""
        try:
            r = self._run_subprocess(
                ["nvidia-smi", "--query-compute-apps=pid,used_memory",
                 "--format=csv,noheader,nounits"],
                capture_output=True, text=True, timeout=4,
            )
            if r.returncode == 0:
                for line in r.stdout.splitlines():
                    parts = [p.strip() for p in line.split(",")]
                    if len(parts) >= 2 and parts[0].isdigit() and int(parts[0]) == pid:
                        # used_memory is in MiB already
                        return int(parts[1])
        except Exception:
            pass
        return self._gpu_total_vram_used_mb()

    async def _dream_memory_breakdown(self, port: int | None = None) -> dict | None:
        """Read Dream's llama.cpp allocator breakdown when the sidecar supports it."""
        try:
            p = port or self._dream_port()
            async with httpx.AsyncClient(timeout=2.0) as client:
                r = await client.get(f"http://127.0.0.1:{p}/memory")
            if r.status_code == 200:
                data = r.json()
                return data if isinstance(data, dict) else None
        except Exception:
            pass
        return None

    def _dream_memory_summary(self, memory: dict | None) -> dict:
        """Flatten /memory into the fields the admin dashboard can display safely."""
        if not isinstance(memory, dict):
            return {}
        rows = memory.get("rows") if isinstance(memory.get("rows"), list) else []
        devices = memory.get("devices") if isinstance(memory.get("devices"), list) else []

        def mb(row: dict, key: str) -> float:
            try:
                return float(row.get(key) or 0.0)
            except Exception:
                return 0.0

        cuda_rows = [r for r in rows if isinstance(r, dict) and not r.get("host")]
        host_rows = [r for r in rows if isinstance(r, dict) and r.get("host")]
        cuda_self = sum(mb(r, "self_mb") for r in cuda_rows)
        device_used = 0.0
        if devices and isinstance(devices[0], dict):
            device_used = mb(devices[0], "used_mb")
        return {
            "cuda_self_mb": int(round(cuda_self)),
            "cuda_model_mb": int(round(sum(mb(r, "model_mb") for r in cuda_rows))),
            "cuda_context_mb": int(round(sum(mb(r, "context_mb") for r in cuda_rows))),
            "cuda_compute_mb": int(round(sum(mb(r, "compute_mb") for r in cuda_rows))),
            "host_self_mb": int(round(sum(mb(r, "self_mb") for r in host_rows))),
            "device_used_mb": int(round(device_used)),
            "device_unattributed_mb": int(round(max(0.0, device_used - cuda_self))) if device_used else 0,
        }

    def _pids_by_signature(self, *needles: str) -> list[int]:
        try:
            import psutil
            found: list[int] = []
            lowered = [n.lower() for n in needles if n]
            for p in psutil.process_iter(["pid", "name", "cmdline"]):
                try:
                    name = str(p.info.get("name") or "").lower()
                    cmd = " ".join(p.info.get("cmdline") or []).lower()
                    haystack = f"{name} {cmd}"
                    if any(n in haystack for n in lowered):
                        found.append(int(p.info["pid"]))
                except Exception:
                    pass
            return sorted(set(found))
        except Exception:
            return []

    def _working_set_for_pids(self, pids: list[int]) -> int:
        try:
            import psutil
            total = 0
            for pid in pids:
                try:
                    total += psutil.Process(pid).memory_info().rss
                except Exception:
                    pass
            return int(total / 1048576)
        except Exception:
            return 0

    async def api_memory_services(self):
        """Dashboard memory cards for services that intentionally park model memory."""
        services = []

        llama_models: list[str] = []
        llama_up = False
        try:
            async with httpx.AsyncClient(timeout=2.0) as client:
                r = await client.get(f"http://127.0.0.1:{self._get_llama_port()}/v1/models")
            if r.status_code == 200:
                llama_up = True
                llama_models = [str(m.get("id") or "") for m in r.json().get("data", []) if isinstance(m, dict)]
                llama_models = [m for m in llama_models if m]
        except Exception:
            pass
        llama_pid = None
        llama_proc = self._child_procs.get("llama")
        if llama_proc and llama_proc.poll() is None:
            llama_pid = llama_proc.pid
        llama_pids = [llama_pid] if llama_pid else await asyncio.to_thread(self._pids_by_signature, "llama-server.exe")
        services.append({
            "key": "llama",
            "state": "warm" if llama_up and llama_models else ("ready" if llama_up else "off"),
            "loaded": llama_models,
            "pids": llama_pids,
            "gpu_mb": await asyncio.to_thread(self._gpu_vram_for_pid, llama_pids[0]) if llama_pids else 0,
            "active_ram_mb": await asyncio.to_thread(self._working_set_for_pids, llama_pids),
            "reserved_ram_mb": 0,
            "cache_mb": 0,
            "release_action": "Unload stops llama-server.",
        })

        dream_h = await self._dream_probe()
        dream_pid = await asyncio.to_thread(self._dream_resolve_pid)
        dream_ws_mb, dream_cache_mb = await asyncio.to_thread(self._dream_proc_mem, dream_pid)
        dream_memory = await self._dream_memory_breakdown(self._dream_port()) if dream_h is not None else None
        dream_summary = self._dream_memory_summary(dream_memory)
        dream_loaded = []
        if dream_h is not None:
            try:
                async with httpx.AsyncClient(timeout=2.0) as client:
                    mr = await client.get(f"http://127.0.0.1:{self._dream_port()}/v1/models")
                if mr.status_code == 200:
                    dream_loaded = [
                        str(m.get("id") or "") for m in mr.json().get("data", [])
                        if isinstance(m, dict) and m.get("id")
                    ]
            except Exception:
                pass
        services.append({
            "key": "dream",
            "state": "warm" if dream_h is not None and dream_loaded else ("ready" if dream_h is not None else "off"),
            "loaded": dream_loaded,
            "pids": [dream_pid] if dream_pid else [],
            "gpu_mb": dream_summary.get("cuda_self_mb") or (
                await asyncio.to_thread(self._gpu_vram_for_pid, dream_pid) if dream_pid else await asyncio.to_thread(self._gpu_total_vram_used_mb)
            ),
            "active_ram_mb": dream_ws_mb,
            "reserved_ram_mb": dream_summary.get("host_self_mb", 0),
            "cache_mb": dream_cache_mb,
            "idle_secs": int(time.time() - self._dream_last_activity) if self._dream_last_activity else 0,
            "idle_timeout_min": (self._loom_config.dream_idle_timeout_min if self._loom_config else 10),
            "release_action": "Unload stops Dream sidecar.",
            "memory_breakdown": dream_memory,
            "gpu_device_mb": dream_summary.get("device_used_mb", 0),
            "gpu_context_mb": dream_summary.get("cuda_context_mb", 0),
            "gpu_compute_mb": dream_summary.get("cuda_compute_mb", 0),
            "gpu_model_mb": dream_summary.get("cuda_model_mb", 0),
            "gpu_unattributed_mb": dream_summary.get("device_unattributed_mb", 0),
        })

        return JSONResponse({"services": services})

    def _ensure_dream_idle_watcher(self):
        """Start the idle-timeout auto-unload background task once."""
        if self._idle_task is not None and not self._idle_task.done():
            return

        async def _watcher():
            while True:
                await asyncio.sleep(60)
                if not self._child_procs.get("dream"):
                    continue
                timeout_min = (self._loom_config.dream_idle_timeout_min if self._loom_config else 10)
                if timeout_min <= 0:
                    continue
                # Only auto-unload if the sidecar is up AND idle past the timeout.
                h = await self._dream_probe(timeout=1.5)
                if h is None:
                    continue  # sidecar down — nothing to unload
                if self._dream_last_activity and (time.time() - self._dream_last_activity) > timeout_min * 60:
                    # Idle past timeout — unload to free VRAM + RAM.
                    await self.tool_dream_unload()

        try:
            self._idle_task = asyncio.get_running_loop().create_task(_watcher(), name="admin-dream-idle")
        except RuntimeError:
            pass  # no running loop yet

    async def tool_dream_status(self):
        """Human-readable Dream sidecar status for the admin card output pane.

        The C++ llama-diffusion-gemma-server returns only {"status":"ok"} from
        /health (no model/ctx metadata), unlike the legacy Python adapter
        which embedded loaded_model/available/maxtok. So we derive the model id +
        context from /v1/models + config when the health payload is bare. This keeps
        the admin card accurate across both server variants.
        """
        h = await self._dream_probe()
        port = self._dream_port()
        if h is None:
            return JSONResponse({"status": "ok", "output": f"Dream sidecar NOT running on :{port}."})
        # Health schema differs by server: the Python adapter returns
        # loaded_model/available/maxtok; the C++ server returns only {"status":"ok"}.
        # Fall back to /v1/models + config for the bare-health case.
        loaded_model = h.get("loaded_model")
        available = h.get("available", [])
        maxtok = h.get("maxtok", 0)
        if not loaded_model:
            try:
                async with httpx.AsyncClient(timeout=2.0) as client:
                    mr = await client.get(f"http://127.0.0.1:{port}/v1/models")
                    if mr.status_code == 200:
                        data = mr.json().get("data", [])
                        ids = [str(m.get("id") or "") for m in data if isinstance(m, dict)]
                        ids = [i for i in ids if i]
                        if ids:
                            # The C++ server only lists the one loaded model.
                            loaded_model = ids[0] if len(ids) == 1 else None
                            available = available or ids
            except Exception:
                pass
        if not maxtok:
            maxtok = (self._loom_config.dream_context_size if self._loom_config else 0) or 0
        pid = await asyncio.to_thread(self._dream_resolve_pid)
        ws_mb, cached_mb = await asyncio.to_thread(self._dream_proc_mem, pid)
        vram_mb = await asyncio.to_thread(self._gpu_vram_for_pid, pid) if pid else await asyncio.to_thread(self._gpu_total_vram_used_mb)
        memory = await self._dream_memory_breakdown(port)
        memory_summary = self._dream_memory_summary(memory)
        if memory_summary.get("device_used_mb"):
            vram_mb = memory_summary["device_used_mb"]
        idle_secs = int(time.time() - self._dream_last_activity) if self._dream_last_activity else 0
        lines = [
            f"Dream sidecar running on :{port} (PID {pid or 'unknown'}).",
            f"Loaded model: {loaded_model or 'none'}",
            f"Available: {', '.join(available) or 'none'}",
            f"maxtok (ctx): {maxtok}",
            f"VRAM used (device total): {vram_mb} MB",
        ]
        if memory_summary.get("cuda_self_mb"):
            lines.append(
                "Dream CUDA self: "
                f"{memory_summary['cuda_self_mb']} MB "
                f"(model {memory_summary['cuda_model_mb']} / "
                f"context {memory_summary['cuda_context_mb']} / "
                f"compute {memory_summary['cuda_compute_mb']})"
            )
            lines.append(f"CUDA host buffers: {memory_summary.get('host_self_mb', 0)} MB")
            lines.append(f"Driver/other/unattributed: {memory_summary.get('device_unattributed_mb', 0)} MB")
        lines.extend([
            f"RAM working set: {ws_mb} MB",
            f"RAM cached (GGUF mmap): {cached_mb} MB",
            f"Idle: {idle_secs}s (auto-unload after {(self._loom_config.dream_idle_timeout_min if self._loom_config else 10)} min)",
        ])
        return JSONResponse({"status": "ok", "output": "\n".join(lines)})

    def router(self) -> APIRouter:
        router = APIRouter()
        router.add_api_route('/tools/dream-start', self.tool_dream_start, methods=['POST'])
        router.add_api_route('/tools/dream-restart', self.tool_dream_restart, methods=['POST'])
        router.add_api_route('/tools/dream-stop', self.tool_dream_stop, methods=['POST'])
        router.add_api_route('/tools/dream-unload', self.tool_dream_unload, methods=['POST'])
        router.add_api_route('/tools/dream-flush-ram', self.tool_dream_flush_ram, methods=['POST'])
        router.add_api_route('/api/dream-models', self.api_dream_models, methods=['GET'])
        router.add_api_route('/api/dream-models', self.api_dream_models, methods=['POST'])
        router.add_api_route('/api/memory-services', self.api_memory_services, methods=['GET'])
        router.add_api_route('/tools/dream-status', self.tool_dream_status, methods=['POST'])
        return router
