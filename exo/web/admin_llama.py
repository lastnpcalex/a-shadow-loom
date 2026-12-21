"""Admin llama-server discovery, launch planning and lifecycle controls.

One service owns model paths/config resolution and the existing control routes.
The shared process registry and live config are supplied by Admin composition.
This module never imports the entry point; moving it does not move machine data.
"""
import asyncio
import json
import os
import re
import shutil
from pathlib import Path

import httpx
from fastapi import APIRouter
from fastapi.responses import JSONResponse

from exo.paths import ROOT


class LlamaService:
    def __init__(self, *, config, child_procs, run_subprocess, spawn, root=ROOT):
        self._config = config
        self._processes = child_procs
        self._run_subprocess = run_subprocess
        self._spawn = spawn
        self.root = Path(root)
        self.model_config_path = self.root / "models_config.json"
        self.server_exe = os.getenv("LLAMA_SERVER_EXE", "llama-server")
        self.default_models_dir = os.getenv("LLAMA_MODELS_DIR", r"C:\LlamaServer\models")

    @property
    def config(self):
        return self._config()

    @property
    def processes(self):
        return self._processes()

    def configured_model(self):
        return ((self.config.llama_model or "").strip() if self.config is not None else "")

    def reload_config(self):
        """Re-read config.json so admin always sees the operator's latest tuning,
        even if the main server wrote it after admin started."""
        if self.config is not None:
            try:
                self.config.load()
            except Exception as e:
                print(f"[ADMIN] config reload failed: {e}")


    def port(self) -> int:
        """Get the llama-server port dynamically from config, falling back to 8000."""
        self.reload_config()
        if self.config is not None and getattr(self.config, "llama_host", None):
            try:
                from urllib.parse import urlparse
                url = self.config.llama_host_url()
                parsed = urlparse(url)
                if parsed.port:
                    return parsed.port
            except Exception as e:
                print(f"[ADMIN] Failed to parse llama_host port: {e}")
        # Fallback to env or 8000
        host = os.getenv("LLAMA_HOST", "http://localhost:8000")
        try:
            from urllib.parse import urlparse
            if not host.startswith(("http://", "https://")):
                host = f"http://{host}"
            parsed = urlparse(host)
            if parsed.port:
                return parsed.port
        except Exception:
            pass
        return 8000


    def models_dir(self) -> Path:
        self.reload_config()
        configured = (self.config.llama_models_dir or "").strip() if self.config else ""
        return Path(configured or self.default_models_dir)


    def _load_model_configs(self) -> dict:
        if self.model_config_path.exists():
            try:
                with open(self.model_config_path, "r") as f:
                    return json.load(f)
            except Exception:
                pass
        return {}


    def _get_model_config(self, model_name: str) -> dict:
        """Get config for a model, auto-creating with defaults if missing."""
        import re
        cfg = self._load_model_configs()
        if model_name not in cfg:
            m = re.search(r'(\d+)b', model_name, re.IGNORECASE)
            if m:
                size = int(m.group(1))
                if size <= 3: ctx_size = 200000
                elif size <= 8: ctx_size = 150000
                elif size <= 14: ctx_size = 100000
                elif size <= 27: ctx_size = 80000
                elif size <= 70: ctx_size = 40000
                else: ctx_size = 20000
            else:
                ctx_size = 150000
            cfg[model_name] = {
                "ctx_size": ctx_size,
                "ngl": 999,
                "flash_attn": True,
                "kv_quant": "none",
                "threads": None,
                "batch": None,
                "ubatch": None,
                "mlock": False,
                "mmproj": None,
                "extra_args": "",
            }
        return cfg[model_name]


    def _resolve_llama_chat_template_file(self) -> str:
        """Return a launchable chat template path, or empty string to disable.

        The default is a repo-pinned Qwen 3.6 template. Operators can set
        LLAMA_CHAT_TEMPLATE_FILE or config.json's llama_chat_template_file to an
        absolute/relative path, or to an empty string to fall back to the GGUF
        embedded template.
        """
        raw = (
            getattr(self.config, "llama_chat_template_file", "")
            if self.config else
            os.getenv("LLAMA_CHAT_TEMPLATE_FILE", "")
        )
        raw = (raw or "").strip()
        if not raw:
            return ""
        p = Path(raw).expanduser()
        if not p.is_absolute():
            p = self.root / p
        return str(p)


    def _resolve_llama_server_exe(self, raw: str, models_dir: str) -> str:
        """Resolve the configured llama-server executable before launching it."""
        raw = (raw or "").strip().strip('"')
        if not raw:
            raw = "llama-server"

        p = Path(raw).expanduser()
        candidates: list[Path] = []

        if p.is_absolute():
            candidates.append(p)
        else:
            found = shutil.which(raw)
            if found:
                return found
            candidates.append(self.root / p)

            if raw.lower() in {"llama-server", "llama-server.exe"}:
                model_root = Path(models_dir).expanduser()
                candidates.extend([
                    model_root.parent / "bin" / "llama-server.exe",
                    model_root.parent / "llama-server.exe",
                    Path.home() / "OneDrive" / "Documents" / "LS" / "bin" / "llama-server.exe",
                    Path.home() / "Documents" / "LS" / "bin" / "llama-server.exe",
                    Path(r"C:\LlamaServer\bin\llama-server.exe"),
                    Path(r"C:\LlamaServer\llama-server.exe"),
                ])

        for candidate in candidates:
            if candidate.is_file():
                return str(candidate)

        searched = ", ".join(str(c) for c in candidates)
        raise FileNotFoundError(
            f"Configured llama_server_exe '{raw}' was not found. "
            f"Set Llama Server Path to a full llama-server.exe path. "
            f"Searched PATH and: {searched}"
        )


    def build_command(self, model_name: str | None = None) -> str:
        """Build the llama-server launch command from per-model config."""
        override = os.getenv("LLAMA_LAUNCH_CMD")
        if override:
            return override
        self.reload_config()
        model = (model_name or
                 (os.getenv("LLAMA_MODEL") or
                  (self.config.llama_model if self.config else "Qwen3.6-27B-NVFP4.gguf"))).strip()
        exe = (self.config.llama_server_exe if self.config else self.server_exe).strip()
        models_dir = (self.config.llama_models_dir if self.config else self.default_models_dir).strip()
        exe = self._resolve_llama_server_exe(exe, models_dir)
        import os.path as _osp
        model_path = model if _osp.isabs(model) else _osp.join(models_dir, model)

        # Read per-model config
        mc = self._get_model_config(model)
        port = self.port()
        parts = [
            f'"{exe}"',
            f' -m "{model_path}"',
            f' --port {port}',
            f' --ctx-size {mc["ctx_size"]}',
            f' --parallel 1',
        ]
        parts.append(f' -ngl {mc["ngl"]}')
        parts.append(f' --flash-attn on' if mc["flash_attn"] else '')
        if mc.get("kv_quant") and mc["kv_quant"] != "none":
            kv_val = mc["kv_quant"].lower().replace("k", "q")
            parts.append(f' --cache-type-k {kv_val} --cache-type-v {kv_val}')
        if mc.get("threads"):
            parts.append(f' --threads {mc["threads"]}')
        if mc.get("batch"):
            parts.append(f' --batch {mc["batch"]}')
        if mc.get("ubatch"):
            parts.append(f' --ubatch {mc["ubatch"]}')
        if mc["mlock"]:
            parts.append(' --mlock')
        if mc.get("mmproj"):
            mmproj_path = mc["mmproj"] if _osp.isabs(mc["mmproj"]) else _osp.join(models_dir, mc["mmproj"])
            parts.append(f' --mmproj "{mmproj_path}"')
        extra_args = str(mc.get("extra_args") or "")
        chat_template_file = self._resolve_llama_chat_template_file()
        has_template_override = "--chat-template" in extra_args or "--chat-template-file" in extra_args
        if chat_template_file and not has_template_override:
            if Path(chat_template_file).is_file():
                parts.append(f' --jinja --chat-template-file "{chat_template_file}"')
            else:
                print(f"[ADMIN] llama_chat_template_file not found; using embedded template: {chat_template_file}")
        if mc.get("extra_args"):
            parts.append(f' {extra_args}')
        return ''.join(parts)


    async def tool_clear_vram(self):
        """Stop llama-server to clear all VRAM."""
        lines = []
        resolved = self.port()
        try:
            async with httpx.AsyncClient(timeout=2.0) as client:
                response = await client.get(f"http://127.0.0.1:{resolved}/v1/models")
                if response.status_code == 200:
                    lines.append("Llama Server is running — stopping to free VRAM...")
                else:
                    lines.append("Llama Server not responding (already stopped?).")
        except Exception:
            lines.append("Llama Server not reachable (already stopped).")
        try:
            result = self._run_subprocess(
                ["taskkill", "/F", "/IM", "llama-server.exe", "/T"],
                capture_output=True, text=True, timeout=10,
            )
            out = (result.stdout or result.stderr or "").strip()
            lines.append(out or "llama-server.exe terminated.")
        except Exception as exc:
            lines.append(f"taskkill failed: {exc}")
        self._processes().pop("llama", None)
        lines.append("VRAM freed.")
        return JSONResponse({"status": "ok", "output": "\n".join(lines)})


    async def tool_llama_status(self):
        """Check if llama-server is running and show loaded model info."""
        resolved = self.port()
        try:
            async with httpx.AsyncClient(timeout=3.0) as client:
                response = await client.get(f"http://127.0.0.1:{resolved}/v1/models")
                if response.status_code == 200:
                    data = response.json()
                    models = [model["id"] for model in data.get("data", [])]
                    return JSONResponse({
                        "status": "ok",
                        "output": f"Llama Server running on :{resolved}\nLoaded: {', '.join(models) or '(none)'}",
                    })
                return JSONResponse({"status": "ok", "output": f"Llama Server responded {response.status_code}"})
        except Exception:
            return JSONResponse({"status": "ok", "output": f"Llama Server is NOT running on :{resolved}"})


    async def tool_llama_models(self):
        """List available .gguf model files from the models directory."""
        directory = Path(self.models_dir())
        try:
            if not directory.exists():
                return JSONResponse({"status": "error", "output": f"Models dir not found: {directory}"})
            models = sorted(path.name for path in directory.glob("*.gguf"))
            return JSONResponse({
                "status": "ok",
                "output": "\n".join(models) if models else "(no .gguf files found)",
            })
        except Exception as exc:
            return JSONResponse({"status": "error", "output": str(exc)})


    async def api_llama_models(self):
        """Structured model list for the dashboard's switch-model control."""
        directory = Path(self.models_dir())
        models = []
        if directory.exists():
            models = sorted(
                path.name for path in directory.glob("*.gguf")
                if not path.name.lower().startswith("mmproj")  # vision projectors aren't standalone models
            )
        loaded = []
        try:
            async with httpx.AsyncClient(timeout=2.0) as client:
                response = await client.get(f"http://127.0.0.1:{self.port()}/v1/models")
                if response.status_code == 200:
                    loaded = [model["id"] for model in response.json().get("data", [])]
        except Exception:
            pass
        return JSONResponse({"models": models, "configured": self.configured_model(), "loaded": loaded})


    async def tool_llama_start(self, model: str | None = None):
        """Launch llama-server.exe with the currently configured model.
        Pass ?model=<filename.gguf> to override the model for this run."""
        port = self.port()
        try:
            async with httpx.AsyncClient(timeout=2.0) as client:
                r = await client.get(f"http://127.0.0.1:{port}/v1/models")
                if r.status_code == 200:
                    return JSONResponse({"status": "ok", "output": f"Llama Server is already running on :{port}"})
        except Exception:
            pass
        existing = self.processes.get("llama")
        if existing is not None and existing.poll() is None:
            return JSONResponse({"status": "ok", "output": f"Llama Server launch already in progress (PID {existing.pid}); waiting for :{port} to become healthy."})
        cmd = ""
        try:
            self.reload_config()
            cmd = self.build_command(model)
            proc = self._spawn(cmd)
            self.processes["llama"] = proc
            # llama-server loads the model into VRAM before accepting requests
            for i in range(90):
                await asyncio.sleep(1)
                try:
                    async with httpx.AsyncClient(timeout=2.0) as client:
                        r = await client.get(f"http://127.0.0.1:{port}/v1/models")
                        if r.status_code == 200:
                            return JSONResponse({
                                "status": "ok",
                                "output": f"Llama Server ready after {i+1}s (PID {proc.pid}).\nCmd: {cmd}",
                            })
                except Exception:
                    continue
            return JSONResponse({
                "status": "ok",
                "output": f"Llama Server launched (PID {proc.pid}) but not responding after 90s. Large models may need more time.\nCmd: {cmd}",
            })
        except Exception as e:
            suffix = f"\nCmd: {cmd}" if cmd else ""
            return JSONResponse({"status": "error", "output": f"Failed to launch Llama Server: {e}{suffix}"})


    async def tool_llama_stop(self):
        """Terminate tracked llama-server proc and kill any remaining llama-server.exe processes."""
        lines = []
        proc = self.processes.pop("llama", None)
        if proc and proc.poll() is None:
            try:
                proc.terminate()
                lines.append(f"Terminated tracked Llama Server proc (PID {proc.pid}).")
            except Exception as e:
                lines.append(f"Failed to terminate tracked proc: {e}")
        try:
            r = self._run_subprocess(
                ["taskkill", "/F", "/IM", "llama-server.exe", "/T"],
                capture_output=True, text=True, timeout=10,
            )
            out = (r.stdout or r.stderr or "").strip()
            lines.append(out or f"taskkill exit {r.returncode}")
        except Exception as e:
            lines.append(f"taskkill failed: {e}")
        return JSONResponse({"status": "ok", "output": "\n".join(lines) or "No Llama Server processes found."})


    async def tool_llama_restart(self, model: str | None = None):
        """Stop the running llama-server (if any), wait for port to free, then
        start a fresh instance with the current config (or the provided model)."""
        await self.tool_llama_stop()
        await asyncio.sleep(2)  # Give Windows OS time to release the port socket
        port = self.port()
        for _ in range(8):
            await asyncio.sleep(1)
            try:
                async with httpx.AsyncClient(timeout=1.0) as client:
                    r = await client.get(f"http://127.0.0.1:{port}/v1/models")
                    if r.status_code != 200:
                        break
            except Exception:
                break
        return await self.tool_llama_start(model=model)


    async def tool_llama_unload(self):
        """Unload llama weights from VRAM by stopping llama-server.

        llama-server loads the GGUF at process startup, so the reliable unload path
        is to terminate the process. This endpoint exists as a clearer dashboard
        action for temporarily handing the GPU to another workload.
        """
        response = await self.tool_llama_stop()
        payload = json.loads(response.body.decode("utf-8"))
        output = (payload.get("output") or "").strip()
        lines = ["Llama model unloaded by stopping llama-server."]
        if output:
            lines.append("")
            lines.append(output)
        return JSONResponse({"status": payload.get("status", "ok"), "output": "\n".join(lines)})


    async def tool_llama_reload(self, model: str | None = None):
        """Reload llama-server with the selected model, or the configured default."""
        return await self.tool_llama_start(model=model)


    def router(self) -> APIRouter:
        router = APIRouter()
        router.add_api_route('/tools/clear-vram', self.tool_clear_vram, methods=['POST'])
        router.add_api_route('/tools/llama-status', self.tool_llama_status, methods=['POST'])
        router.add_api_route('/tools/llama-models', self.tool_llama_models, methods=['POST'])
        router.add_api_route('/api/llama-models', self.api_llama_models, methods=['GET'])
        router.add_api_route('/tools/llama-start', self.tool_llama_start, methods=['POST'])
        router.add_api_route('/tools/llama-stop', self.tool_llama_stop, methods=['POST'])
        router.add_api_route('/tools/llama-restart', self.tool_llama_restart, methods=['POST'])
        router.add_api_route('/tools/llama-unload', self.tool_llama_unload, methods=['POST'])
        router.add_api_route('/tools/llama-reload', self.tool_llama_reload, methods=['POST'])
        return router
