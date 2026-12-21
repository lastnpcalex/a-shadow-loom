"""Configuration for RP Harness (Loom)."""

from exo.core import subagent_order
from exo.core.instance_config import OPENROUTER_NUMERIC_KEYS
from exo.paths import ROOT


from dataclasses import dataclass, field
import os
import json
import math
import threading


def config_path():
    return os.path.join(os.environ.get("LOOM_DATA_ROOT") or str(ROOT), "config.json")


# config.json is written by this process (the settings API and Admin relays)
# and by Admin's file fallback for a Loom that is stopped. A refresh must be
# safe from request handlers and background threads at the same time.
_CONFIG_LOCK = threading.RLock()


def _envbool(name: str, default: bool) -> bool:
    """Parse a truthy env var. bool('False') is True in Python — don't use it."""
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on", "t", "y")


def _env_nonneg_float(name: str, default: float) -> float:
    """Parse a non-negative finite float env var, falling back safely on bad input."""
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    try:
        val = float(raw.strip())
    except ValueError:
        print(f"[CONFIG] Ignoring invalid {name}; using default {default}")
        return default
    if not math.isfinite(val) or val < 0:
        print(f"[CONFIG] Ignoring out-of-range {name}; using default {default}")
        return default
    return val


# Keys persisted to config.json. Centralized so to_dict / update_from_dict /
# load all stay in sync without three places to edit.
_PERSISTED_KEYS = (
    "workspace_favicon",
    "default_permission_profile",
    "llama_host", "llama_model", "llama_server_exe", "llama_models_dir",
    "llama_chat_template_file",
    "vision_model",
    "umans_model", "enable_umans_models",
    "goose_model", "goose_mode", "goose_builtins", "enable_goose",
    # Ordered selectors returned by list_subagent_models; first is recommended.
    "subagent_model_order",
    "subagent_disabled_models",
    "subagent_disabled_harnesses",
    "subagent_disfavored_harnesses",
    # Child/swarm leaf admission cap (0 = default 8; LOOM_AGENT_MAX_CONCURRENT
    # overrides; clamped to 1..32; refreshed while the supervisor dispatches).
    "agent_max_concurrent",
    # Default gate command for swarm(action="land"); empty = no gate.
    "swarm_land_gate",
    "openrouter_base_url", "openrouter_weekly_limit_usd",
    "openrouter_monthly_limit_usd", "openrouter_media_weekly_limit_usd",
    "openrouter_media_monthly_limit_usd", "openrouter_max_prompt_price_per_mtok",
    "openrouter_max_completion_price_per_mtok",
    "max_context_tokens", "verbatim_window", "context_preparation_max_calls", "context_preparation_timeout_seconds",
    "workspace_snapshot_timeout_seconds", "turn_start_snapshot",
    "temperature", "top_p", "max_tokens", "weave_max_tokens", "repeat_penalty",
    "top_k", "min_p", "presence_penalty",
    "nonthinking_temperature", "nonthinking_top_p", "nonthinking_presence_penalty",
    "db_path",
    # Dream — DiffusionGemma GPU sidecar, shared by Claude Code/Goose/Weave.
    # dream_host is the OpenAI-compatible endpoint; dream_cwd is the sidecar repo dir
    # (holds config.json + models/ + .temp/). dream_idle_timeout_min is disabled
    # by default; manual unload is safer than killing long cold-start jobs.
    "dream_host", "dream_model", "dream_cwd", "dream_server_exe",
    "dream_model_path", "dream_context_size", "dream_min_output_tokens", "dream_diffusion_steps",
    "dream_cuda_mmq_max_x", "dream_gpu_layers", "dream_fit_target_mb", "dream_no_mmap", "dream_flash_attn", "dream_cache_type_k",
    "dream_cache_type_v", "dream_swa_full", "dream_idle_timeout_min",
)
_HOST_KEYS = ("llama_host", "dream_host")


def _normalize_host(val: str) -> str:
    """http:// prefix + pin localhost → 127.0.0.1.

    Windows resolves "localhost" IPv6-first and both local model servers
    (llama-server and the Dream sidecar) bind IPv4-only, so every fresh TCP
    connect via "localhost" eats a ~2s ::1 fallback before reaching them.
    """
    if val and not val.startswith(("http://", "https://")):
        val = f"http://{val}"
    return val.replace("//localhost", "//127.0.0.1") if val else val


@dataclass
class Config:
    workspace_favicon: str = ""
    # Which file the last successful load came from and what it looked like,
    # so a refresh can tell whether another writer changed it.
    _source_path: str = field(default="", repr=False, compare=False)
    _source_signature: tuple[int, int] | None = field(
        default=None, repr=False, compare=False
    )
    default_permission_profile: str = "trusted"
    # Llama Server connection
    llama_host: str = os.getenv("LLAMA_HOST", "http://localhost:8000")
    llama_model: str = os.getenv("LLAMA_MODEL", "Qwen3.6-27B-NVFP4.gguf")
    vision_model: str = os.getenv("VISION_MODEL", "")  # for image description; empty = use llama_model

    # Deprecated Umans AI connection (remote, Anthropic/OpenAI-compatible endpoint).
    # Kept for existing conversations; hidden from new model pickers unless this
    # compatibility switch is enabled.
    umans_model: str = os.getenv("UMANS_MODEL", "umans-coder")
    enable_umans_models: bool = _envbool("LOOM_ENABLE_UMANS", False)

    # Goose ACP integration. The executable path is install-specific and stays
    # env-only; these persisted values are the Loom-visible defaults/knobs.
    goose_exe: str = os.getenv("GOOSE_EXE", "")
    goose_model: str = os.getenv("GOOSE_MODEL_LOOM", "goose:openrouter:z-ai/glm-5.2")
    goose_mode: str = os.getenv("LOOM_GOOSE_MODE", "approve")
    goose_builtins: str = os.getenv("LOOM_GOOSE_BUILTINS", "developer")
    # Presentation order for child model lists; empty means catalog order.
    subagent_model_order: list[str] = field(default_factory=list)
    # Selectors hidden from child model lists and refused at launch.
    subagent_disabled_models: list[str] = field(default_factory=list)
    # Harnesses hidden from child launches; disfavored harnesses stay usable
    # but sort after favored ones.
    subagent_disabled_harnesses: list[str] = field(default_factory=list)
    subagent_disfavored_harnesses: list[str] = field(default_factory=list)
    # Bound silent ACP/model stalls without imposing a wall-clock limit on a
    # turn that is still emitting thinking, text, or tool events. Set to 0 to
    # disable. Kept env-only because this is a host integration safeguard.
    goose_progress_timeout_seconds: int = int(
        os.getenv("LOOM_GOOSE_PROGRESS_TIMEOUT_SECONDS", "900")
    )
    enable_goose: bool = _envbool("LOOM_ENABLE_GOOSE", True)

    # OpenRouter connection. API keys are deliberately env/.env-only:
    # OPENROUTER_API_KEY for LLM inference, OPENROUTER_MEDIA_API_KEY for
    # OpenRouter media generation, and OPENROUTER_MANAGEMENT_KEY for account
    # monitoring/provisioning. The values below are non-secret UI/config knobs.
    openrouter_base_url: str = os.getenv(
        "OPENROUTER_BASE_URL", "https://openrouter.ai/api/v1"
    )
    openrouter_weekly_limit_usd: float = _env_nonneg_float("OPENROUTER_WEEKLY_LIMIT_USD", 12.5)
    openrouter_monthly_limit_usd: float = _env_nonneg_float("OPENROUTER_MONTHLY_LIMIT_USD", 50.0)
    openrouter_media_weekly_limit_usd: float = _env_nonneg_float("OPENROUTER_MEDIA_WEEKLY_LIMIT_USD", 12.5)
    openrouter_media_monthly_limit_usd: float = _env_nonneg_float("OPENROUTER_MEDIA_MONTHLY_LIMIT_USD", 50.0)
    openrouter_max_prompt_price_per_mtok: float = _env_nonneg_float("OPENROUTER_MAX_PROMPT_PRICE_PER_MTOK", 1.0)
    openrouter_max_completion_price_per_mtok: float = _env_nonneg_float("OPENROUTER_MAX_COMPLETION_PRICE_PER_MTOK", 4.0)

    # Llama Server binary and models directory
    llama_server_exe: str = os.getenv(
        "LLAMA_SERVER_EXE",
        "llama-server",
    )
    llama_models_dir: str = os.getenv("LLAMA_MODELS_DIR", r"C:\LlamaServer\models")
    llama_chat_template_file: str = os.getenv(
        "LLAMA_CHAT_TEMPLATE_FILE",
        os.path.join(
            str(ROOT),
            "templates",
            "qwen3.6-froggeric-v20-chat_template.jinja",
        ),
    )

    # Context budget
    max_context_tokens: int = 32768
    agent_max_concurrent: int = 0
    swarm_land_gate: str = ""
    context_preparation_max_calls: int = 32
    context_preparation_timeout_seconds: int = 120
    # Pre-turn recovery snapshot. Off by default since 2026-11-02: it walked the
    # workspace before every launch (seconds to minutes on large folders) and
    # never covered ignored files or .git. Whole-workspace protection moves to
    # an Admin-supervised backup engine; structured-write preimages and
    # pre-delete captures still run. The timeout also bounds Canvas preparation.
    # On expiry the agent launches with partial (or no) recovery coverage; it
    # never consumes the history budget above.
    turn_start_snapshot: bool = False
    workspace_snapshot_timeout_seconds: int = 60
    verbatim_window: int = 6  # last N turns kept verbatim
    summary_target_tokens: int = 800
    summary_temperature: float = 0.3

    # Style nudge rotation
    nudge_rotation_interval: int = 3  # turns between style changes

    # Repetition detection thresholds
    ngram_repeat_threshold: int = 2  # appearances across last N messages
    ngram_lookback: int = 6  # how many assistant messages to scan
    overused_word_multiplier: float = 3.0

    # Server
    host: str = "0.0.0.0"
    port: int = int(os.getenv("LOOM_PORT", "3000"))

    # SSL
    ssl_certfile: str = os.getenv("LOOM_SSL_CERT", "certs/cert.pem")
    ssl_keyfile: str = os.getenv("LOOM_SSL_KEY", "certs/key.pem")

    # Paths
    db_path: str = os.getenv("LOOM_DB", "loom.db")
    upload_dir: str = "uploads"
    characters_dir: str = "characters"

    # Generation defaults
    # Qwen3.8 baseline; explicit request values override these defaults.
    temperature: float = 1.0
    top_p: float = 0.95
    top_k: int = 20
    min_p: float = 0.0
    presence_penalty: float = 0.0
    nonthinking_temperature: float = 0.7
    nonthinking_top_p: float = 0.8
    nonthinking_presence_penalty: float = 1.5
    max_tokens: int = 16384
    weave_max_tokens: int = int(os.getenv("WEAVE_MAX_TOKENS", "2048"))
    repeat_penalty: float = 1.0

    # --- Dream (DiffusionGemma GPU sidecar) ---
    # Runs the legacy Python OpenAI adapter on a diffusion-capable
    # llama.cpp fork (PR #24423). The sidecar JIT-loads the NVFP4 GGUF into VRAM on
    # first request. enable_dream is env-only. Automatic idle
    # unload is disabled by default because it can surprise chat generations.
    # Default 127.0.0.1 (IPv4) + 8787 (the live sidecar port). The legacy
    # "http://localhost:18081" default was wrong on both axes: 18081 is a dead
    # port, and "localhost" resolves IPv6-first on Windows while the sidecar
    # listens on IPv4 only — each request ate a ~2s ::1 connect fallback.
    # See _chat_host_for_model (llama_client.py) + _dream_openai_base_url
    # (server.py) which both rewrite localhost->127.0.0.1 as a belt-and-braces
    # measure, but the source default should be correct too.
    dream_host: str = os.getenv("DREAM_HOST", "http://127.0.0.1:8787")
    dream_model: str = os.getenv("DREAM_MODEL", "diffusiongemma-26b-a4b-it-nvfp4")
    dream_cwd: str = os.getenv(
        "DREAM_CWD",
        r"C:\tmp\llama-diffusion-gemma-pr",
    )
    dream_server_exe: str = os.getenv(
        "DREAM_SERVER_EXE",
        r"C:\tmp\llama-diffusion-gemma-pr\build\bin\llama-diffusion-gemma-server.exe",
    )
    dream_model_path: str = os.getenv(
        "DREAM_MODEL_PATH",
        "",
    )
    dream_context_size: int = int(os.getenv("DREAM_CONTEXT_SIZE", "131072"))
    dream_min_output_tokens: int = int(os.getenv("DREAM_MIN_OUTPUT_TOKENS", "2048"))
    dream_diffusion_steps: int = int(os.getenv("DREAM_DIFFUSION_STEPS", "48"))
    dream_cuda_mmq_max_x: int = int(os.getenv("DREAM_CUDA_MMQ_MAX_X", "64"))
    dream_gpu_layers: int = int(os.getenv("DREAM_GPU_LAYERS", "-1"))
    dream_fit_target_mb: int = int(os.getenv("DREAM_FIT_TARGET_MB", "0"))
    dream_no_mmap: bool = _envbool("DREAM_NO_MMAP", False)
    dream_flash_attn: str = os.getenv("DREAM_FLASH_ATTN", "on")
    dream_cache_type_k: str = os.getenv("DREAM_CACHE_TYPE_K", "q8_0")
    dream_cache_type_v: str = os.getenv("DREAM_CACHE_TYPE_V", "q8_0")
    dream_swa_full: bool = _envbool("DREAM_SWA_FULL", False)
    dream_enable_thinking: bool = _envbool("DREAM_ENABLE_THINKING", True)
    dream_thinking_min_tokens: int = int(os.getenv("DREAM_THINKING_MIN_TOKENS", "4096"))
    dream_idle_timeout_min: int = int(os.getenv("DREAM_IDLE_TIMEOUT_MIN", "0"))
    enable_dream: bool = _envbool("LOOM_ENABLE_DREAM", False)

    def llama_host_url(self) -> str:
        """Return the Llama Server host URL with http:// prefix."""
        return _normalize_host(self.llama_host)

    def to_dict(self) -> dict:
        return {k: getattr(self, k) for k in _PERSISTED_KEYS}

    def update_from_dict(self, d: dict):
        if "default_permission_profile" in d:
            from exo.permissions.permission_policy import PermissionProfile
            PermissionProfile(d["default_permission_profile"])
        for key, normalizer in subagent_order.NORMALIZERS.items():
            if key in d:
                setattr(self, key, normalizer(d[key]))
        for key in _PERSISTED_KEYS:
            if key in subagent_order.NORMALIZERS:
                continue
            if key in d:
                cur = getattr(self, key)
                if key in OPENROUTER_NUMERIC_KEYS:
                    raw = d[key]
                    if isinstance(raw, bool) or raw is None:
                        raise ValueError(f"{key} must be a non-negative number")
                    try:
                        val = float(raw)
                    except (TypeError, ValueError) as exc:
                        raise ValueError(f"{key} must be a non-negative number") from exc
                    if not math.isfinite(val) or val < 0:
                        raise ValueError(f"{key} must be a non-negative number")
                # Booleans need explicit handling — bool('False') == True.
                elif isinstance(cur, bool):
                    val = d[key]
                    if isinstance(val, str):
                        val = val.strip().lower() in ("1", "true", "yes", "on", "t", "y")
                    else:
                        val = bool(val)
                else:
                    val = type(cur)(d[key])
                if key in _HOST_KEYS:
                    val = _normalize_host(val)
                setattr(self, key, val)
        self.save()

    def save(self):
        """Persist user-editable settings to config.json."""
        path = config_path()
        temporary = f"{path}.{os.getpid()}.{threading.get_ident()}.tmp"
        try:
            # Replace atomically: a Loom reading this file while Admin saves
            # must never see a half-written object.
            with open(temporary, "w", encoding="utf-8") as f:
                json.dump(self.to_dict(), f, indent=2)
            os.replace(temporary, path)
            self._remember_source(path)
        except Exception as e:
            print(f"[CONFIG] Failed to save config.json: {e}")
        finally:
            try:
                os.unlink(temporary)
            except OSError:
                pass

    def _remember_source(self, path: str) -> None:
        """Record which file this object matches, so refresh() can compare."""
        try:
            stat = os.stat(path)
        except OSError:
            self._source_path, self._source_signature = path, None
            return
        self._source_path = path
        self._source_signature = (stat.st_mtime_ns, stat.st_size)

    def refresh(self) -> bool:
        """Reload saved values when config.json changed on disk.

        Each Loom enforces machine-wide values (the OpenRouter budget, base
        URL and price caps) from its own config.json, which Admin and the
        instance's settings API both write. Re-reading a changed file keeps a
        running Loom from enforcing a stale guardrail until its next restart.
        A file that did not change leaves in-memory edits alone.
        """
        path = config_path()
        with _CONFIG_LOCK:
            if path == self._source_path:
                try:
                    stat = os.stat(path)
                except OSError:
                    return False
                if self._source_signature == (stat.st_mtime_ns, stat.st_size):
                    return False
            return self.load(quiet=True)

    def load(self, *, quiet: bool = False) -> bool:
        """Load saved settings from config.json if it exists.

        Returns True when saved values were applied. ``quiet`` keeps the refresh
        path from logging on every OpenRouter admission check.
        """
        path = config_path()
        loaded = False
        with _CONFIG_LOCK:
            try:
                with open(path, "r", encoding="utf-8") as f:
                    saved = json.load(f)
                for key in _PERSISTED_KEYS:
                    if key == "db_path" and os.environ.get("LOOM_DB"):
                        continue  # instance database identity is fixed by Admin
                    if key not in saved:
                        continue
                    if key in subagent_order.NORMALIZERS:
                        try:
                            setattr(self, key,
                                    subagent_order.NORMALIZERS[key](saved[key]))
                        except ValueError:
                            continue
                        continue
                    if key == "default_permission_profile":
                        from exo.permissions.permission_policy import PermissionProfile
                        try:
                            PermissionProfile(saved[key])
                        except (ValueError, TypeError):
                            continue
                    cur = getattr(self, key)
                    if key in OPENROUTER_NUMERIC_KEYS:
                        raw = saved[key]
                        if isinstance(raw, bool) or raw is None:
                            continue
                        try:
                            val = float(raw)
                        except (TypeError, ValueError):
                            continue
                        if not math.isfinite(val) or val < 0:
                            continue
                    elif isinstance(cur, bool):
                        val = saved[key]
                        if isinstance(val, str):
                            val = val.strip().lower() in ("1", "true", "yes", "on", "t", "y")
                        else:
                            val = bool(val)
                    else:
                        val = type(cur)(saved[key])
                    if key in _HOST_KEYS:
                        val = _normalize_host(val)
                    setattr(self, key, val)
                self._remember_source(path)
                loaded = True
                if not quiet:
                    print("[CONFIG] Loaded settings from config.json")
            except FileNotFoundError:
                pass  # No saved config yet, use defaults
            except Exception as e:
                print(f"[CONFIG] Failed to load config.json: {e}")

        if os.environ.get("LOOM_DB"):
            self.db_path = os.environ["LOOM_DB"]
        return loaded


config = Config()
config.load()
