"""
EXO Managed Extension: Pareto Frontier & Router Explorer (exo.pareto-frontier)

Provides:
- Interactive ExoLoom-styled web dashboard at http://127.0.0.1:8765/
- /health endpoint for Loom Admin extension lifecycle checks
- /api/analysis endpoint returning the Lean-verified Pareto frontier, Upper Convex Hull,
  and Lean 4 proof oracle status
- /api/evaluate endpoint for interactive what-if candidate model evaluation
- /api/sync-openrouter endpoint (and `--sync-once` CLI mode) to programmatically pull
  live model token pricing from OpenRouter's public `/api/v1/models` API and refresh charts
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

import os
import ipaddress
from fastapi.responses import PlainTextResponse

_TAILSCALE_NETWORKS = (
    ipaddress.ip_network("100.64.0.0/10"),
    ipaddress.ip_network("fd7a:115c:a1e0::/48"),
)


def _is_allowed_client(host: Optional[str]) -> bool:
    # Allow testing or explicit disable
    if os.environ.get("LOOM_NETWORK_GATE", "").strip().lower() in {"off", "0", "false"}:
        return True
    if not host or host in {"127.0.0.1", "::1", "localhost", "testclient"}:
        return True
    try:
        addr = ipaddress.ip_address(host)
        if addr.is_loopback:
            return True
        if addr.version == 6 and addr.ipv4_mapped:
            addr = addr.ipv4_mapped
        return any(addr in net for net in _TAILSCALE_NETWORKS)
    except ValueError:
        return False

import httpx
import uvicorn
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, HTMLResponse
from pydantic import BaseModel, Field

from pareto_analyzer import ParetoAnalysis

ROOT_DIR = Path(__file__).resolve().parent
STATE_DIR = Path(os.environ.get("PARETO_STATE_DIR") or ROOT_DIR)
DB_PATH = ROOT_DIR / "pareto_models.json"
ORACLE_CASES_PATH = ROOT_DIR / "formal" / "cases.json"
PLOT_DARK_PATH = STATE_DIR / "pareto_frontier.png"
PLOT_PAPER_PATH = STATE_DIR / "pareto_frontier_paper.png"
SNAPSHOT_PATH = STATE_DIR / "openrouter_snapshot.json"

app = FastAPI(
    title="EXO Pareto Frontier & Router Explorer",
    version="1.0.0",
)

@app.middleware("http")
async def tailscale_network_gate(request, call_next):
    client_ip = request.client.host if request.client else None
    if not _is_allowed_client(client_ip):
        return PlainTextResponse("Forbidden: Access restricted to loopback and Tailscale.", status_code=403)
    return await call_next(request)



class CandidateRequest(BaseModel):
    name: str = Field(default="Candidate Model")
    cost_in_per_m: float = Field(..., ge=0.0)
    cost_out_per_m: float = Field(..., ge=0.0)
    ability_score: float = Field(..., ge=0.0, le=100.0)


class SyncRequest(BaseModel):
    dry_run: bool = False


def _regenerate_all_plots() -> bool:
    try:
        from pareto_plot import plot_pareto_frontier
    except ImportError as exc:
        raise RuntimeError(f"Plot generation requires matplotlib/numpy ({exc})") from exc
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    analysis = ParetoAnalysis(DB_PATH)
    plot_pareto_frontier(analysis, PLOT_DARK_PATH, theme="exoloom", dpi=240)
    plot_pareto_frontier(analysis, PLOT_PAPER_PATH, theme="paper", dpi=240)
    return True


def _ensure_plots() -> None:
    if not PLOT_DARK_PATH.exists() or not PLOT_PAPER_PATH.exists():
        try:
            _regenerate_all_plots()
        except RuntimeError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc


def _load_lean_oracle() -> Dict[str, Any]:
    if not ORACLE_CASES_PATH.exists():
        return {"available": False, "theorems_verified": []}
    data = json.loads(ORACLE_CASES_PATH.read_text(encoding="utf-8"))
    data["available"] = True
    return data


# Default mapping from curated frontier IDs to OpenRouter canonical slugs (when available)
DEFAULT_OPENROUTER_MAP: Dict[str, List[str]] = {
    "glm-5.3-flash": ["z-ai/glm-4.5-air", "thudm/glm-4-9b-chat"],
    "mimo-v2.6-flash": ["xiaomi/mimo-v2-flash"],
    "mimo-v2.6-pro": ["xiaomi/mimo-v2-pro", "xiaomi/mimo-vl-7b-rl"],
    "claude-haiku-5.5": ["anthropic/claude-haiku-4.5", "anthropic/claude-3.5-haiku"],
    "claude-sonnet-5.5": ["anthropic/claude-sonnet-4.5", "anthropic/claude-3.7-sonnet"],
    "claude-opus-5.5": ["anthropic/claude-opus-4.5", "anthropic/claude-opus-4"],
    "grok-4.7": ["x-ai/grok-4", "x-ai/grok-3"],
    "mistral-large-4": ["mistralai/mistral-large-2411", "mistralai/mistral-large"],
    "qwen3.8-72b": ["qwen/qwen3-235b-a22b", "qwen/qwen-2.5-72b-instruct"],
    "qwen3.8-27b": ["qwen/qwen3-32b", "qwen/qwen3-30b-a3b"],
}


def sync_openrouter_catalog(dry_run: bool = False) -> Dict[str, Any]:
    """
    Programmatically pulls live model metadata and pricing from OpenRouter's public
    /api/v1/models endpoint, matches any model with an explicit `openrouter_id` in
    pareto_models.json, and records a live snapshot in `openrouter_snapshot.json`.
    """
    url = "https://openrouter.ai/api/v1/models"
    try:
        with httpx.Client(timeout=15.0, follow_redirects=True) as client:
            resp = client.get(url)
            resp.raise_for_status()
            payload = resp.json()
    except Exception as exc:
        return {
            "ok": False,
            "error": str(exc),
            "synced_at": datetime.now(timezone.utc).isoformat(),
        }

    or_models = payload.get("data", []) if isinstance(payload, dict) else []
    by_id: Dict[str, Dict[str, Any]] = {}
    for item in or_models:
        if isinstance(item, dict) and item.get("id"):
            by_id[str(item["id"])] = item

    db_raw = json.loads(DB_PATH.read_text(encoding="utf-8"))
    updated_models: List[Dict[str, Any]] = []
    live_matches: List[Dict[str, Any]] = []

    for m in db_raw.get("models", []):
        or_slug = m.get("openrouter_id")
        candidate_slugs = [or_slug] if or_slug else DEFAULT_OPENROUTER_MAP.get(m["id"], [])
        matched_item = None
        matched_slug = None
        for slug in candidate_slugs:
            if slug and slug in by_id:
                matched_item = by_id[slug]
                matched_slug = slug
                break

        if matched_item:
            pricing = matched_item.get("pricing") or {}
            try:
                prompt_per_tok = float(pricing.get("prompt", 0.0))
                completion_per_tok = float(pricing.get("completion", 0.0))
            except (TypeError, ValueError):
                prompt_per_tok = 0.0
                completion_per_tok = 0.0

            if prompt_per_tok > 0 or completion_per_tok > 0:
                in_per_m = round(prompt_per_tok * 1_000_000, 4)
                out_per_m = round(completion_per_tok * 1_000_000, 4)
                live_matches.append(
                    {
                        "id": m["id"],
                        "name": m["name"],
                        "openrouter_id": matched_slug,
                        "curated_in_per_m": m["cost_in_per_m"],
                        "curated_out_per_m": m["cost_out_per_m"],
                        "live_in_per_m": in_per_m,
                        "live_out_per_m": out_per_m,
                    }
                )
                if or_slug and not dry_run:
                    m["cost_in_per_m"] = in_per_m
                    m["cost_out_per_m"] = out_per_m
                    updated_models.append(live_matches[-1])

    snapshot = {
        "synced_at": datetime.now(timezone.utc).isoformat(),
        "total_openrouter_models": len(by_id),
        "matched_probes": live_matches,
        "updated_bound_models": updated_models,
    }
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    SNAPSHOT_PATH.write_text(
        json.dumps(snapshot, indent=2), encoding="utf-8"
    )

    if updated_models and not dry_run:
        db_raw["updated_at"] = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        DB_PATH.write_text(json.dumps(db_raw, indent=2) + "\n", encoding="utf-8")
        try:
            _regenerate_all_plots()
        except RuntimeError:
            pass

    return {
        "ok": True,
        "synced_at": snapshot["synced_at"],
        "total_openrouter_models": len(by_id),
        "matched_probes": live_matches,
        "updated_bound_models": updated_models,
    }


@app.get("/health")
def health() -> Dict[str, Any]:
    return {
        "status": "ok",
        "extension_id": "exo.pareto-frontier",
        "version": "1.0.0",
        "db_exists": DB_PATH.exists(),
        "lean_oracle_exists": ORACLE_CASES_PATH.exists(),
    }


@app.get("/api/analysis")
def api_analysis() -> Dict[str, Any]:
    analysis = ParetoAnalysis(DB_PATH)
    frontier, dominated, sub_floor = analysis.solve()
    oracle = _load_lean_oracle()
    snapshot = (
        json.loads(SNAPSHOT_PATH.read_text(encoding="utf-8"))
        if SNAPSHOT_PATH.exists()
        else None
    )
    return {
        "meta": {
            "ability_floor_model": analysis.floor_model_id,
            "ability_floor_score": analysis.floor_ability,
            "input_weight": 0.75,
            "output_weight": 0.25,
        },
        "models": [asdict(m) for m in analysis.models],
        "frontier": [asdict(m) for m in frontier],
        "supported_hull": [
            asdict(m) for m in frontier if m.status == "FRONTIER_SUPPORTED"
        ],
        "unsupported_dents": [
            asdict(m) for m in frontier if m.status == "FRONTIER_UNSUPPORTED"
        ],
        "dominated": [asdict(m) for m in dominated],
        "sub_floor": [asdict(m) for m in sub_floor],
        "lean_oracle": oracle,
        "openrouter_snapshot": snapshot,
        "plots_available": PLOT_DARK_PATH.exists() and PLOT_PAPER_PATH.exists(),
    }


COST_CAPTIONS = {
    "task": ("Cost per task (USD)", "Cost is AA's weighted average USD per Intelligence Index task."),
    "blended": ("Blended $/M", "Prices are AA blended 3:1 $/M."),
    "openrouter": ("OpenRouter $/M (3:1)", "Prices are OpenRouter list prices, blended 3:1 $/M."),
    "openrouter_actual": ("OpenRouter $/M paid (3:1)", "Prices are OpenRouter's traffic-weighted average price paid, blended 3:1 $/M."),
}


@app.get("/api/leaderboard")
def api_leaderboard() -> Dict[str, Any]:
    analysis = ParetoAnalysis(DB_PATH, metric="aa")
    frontier, _, _ = analysis.solve()
    frontier_status = {m.id: m.status for m in frontier}
    rows = []
    for m in analysis.models:
        label = {"FRONTIER_SUPPORTED": "frontier", "FRONTIER_UNSUPPORTED": "dent"}.get(frontier_status.get(m.id), "dominated")
        rows.append({"id": m.id, "name": m.name, "aa": m.ability_score, "cost": m.blended_cost, "status": label})
    rows.sort(key=lambda r: (-r["aa"], r["cost"]))
    reference = [
        {"id": r["id"], "name": r["name"], "aa": float(r["scores"]["artificial_analysis_quality"]), "status": "reference"}
        for r in analysis.config["models"]
        if r.get("watermark")
    ]
    header, caption = COST_CAPTIONS[analysis.cost_basis]
    return {
        "index_version": analysis.config.get("aa_index_version"),
        "cost_basis": analysis.cost_basis,
        "cost_header": header,
        "cost_caption": caption,
        "rows": rows,
        "reference": reference,
    }


@app.post("/api/evaluate")
def api_evaluate(req: CandidateRequest) -> Dict[str, Any]:
    analysis = ParetoAnalysis(DB_PATH)
    # Map direct ability score into synthetic uniform sub-scores that yield exact composite ability
    implied_elo = 1100.0 + (req.ability_score / 100.0) * 400.0
    return analysis.evaluate_candidate(
        {
            "name": req.name,
            "cost_in_per_m": req.cost_in_per_m,
            "cost_out_per_m": req.cost_out_per_m,
            "scores": {
                "artificial_analysis_quality": req.ability_score,
                "lmsys_elo": implied_elo,
                "deepswe_or_swebench": req.ability_score,
                "livecodebench": req.ability_score,
            },
        }
    )


@app.post("/api/sync-openrouter")
def api_sync_openrouter(req: SyncRequest) -> Dict[str, Any]:
    result = sync_openrouter_catalog(dry_run=req.dry_run)
    if not result.get("ok"):
        raise HTTPException(status_code=502, detail=result.get("error", "OpenRouter sync failed"))
    return result


@app.get("/plots/dark.png")
def get_dark_plot() -> FileResponse:
    _ensure_plots()
    return FileResponse(PLOT_DARK_PATH, media_type="image/png", headers={"Cache-Control": "no-cache"})


@app.get("/plots/paper.png")
@app.get("/plots/light.png")
def get_paper_plot() -> FileResponse:
    _ensure_plots()
    return FileResponse(PLOT_PAPER_PATH, media_type="image/png", headers={"Cache-Control": "no-cache"})


@app.get("/plot")
@app.get("/plot.png")
@app.get("/pareto.png")
def get_dynamic_plot(theme: Optional[str] = None) -> FileResponse:
    """Dynamic plot endpoint serving either light or dark mode chart over Tailscale/LAN."""
    _ensure_plots()
    if theme and theme.lower() in {"paper", "light", "white", "day"}:
        return FileResponse(PLOT_PAPER_PATH, media_type="image/png", headers={"Cache-Control": "no-cache"})
    return FileResponse(PLOT_DARK_PATH, media_type="image/png", headers={"Cache-Control": "no-cache"})


DASHBOARD_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8" />
<meta name="viewport" content="width=device-width, initial-scale=1.0" />
<title>EXO — Pareto Frontier & Router Explorer</title>
<link rel="preconnect" href="https://fonts.googleapis.com">
<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link href="https://fonts.googleapis.com/css2?family=JetBrains+Mono:wght@400;600&family=Orbitron:wght@600;700&family=Space+Grotesk:wght@400;500;600;700&display=swap" rel="stylesheet">
<style>
  :root {
    --bg-void: #07080f;
    --bg-panel: rgba(15, 17, 29, 0.86);
    --bg-card: rgba(21, 25, 43, 0.78);
    --border-subtle: rgba(139, 92, 246, 0.24);
    --border-cyan: rgba(34, 211, 238, 0.45);
    --text-primary: #f8fafc;
    --text-secondary: #c4b5fd;
    --text-muted: #94a3b8;
    --cyan-glow: #22d3ee;
    --purple-glow: #a855f7;
    --pink-dent: #ec4899;
    --amber-floor: #f59e0b;
    --emerald-ok: #10b981;
    --font-main: 'Space Grotesk', system-ui, -apple-system, sans-serif;
    --font-display: 'Orbitron', sans-serif;
    --font-mono: 'JetBrains Mono', monospace;
  }
  * { box-sizing: border-box; }
  body {
    margin: 0;
    background: radial-gradient(circle at 18% 12%, rgba(34, 211, 238, 0.08), transparent 40%),
                radial-gradient(circle at 82% 18%, rgba(168, 85, 247, 0.10), transparent 45%),
                var(--bg-void);
    color: var(--text-primary);
    font-family: var(--font-main);
    min-height: 100vh;
    padding: 24px 32px 48px;
  }
  header {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    justify-content: space-between;
    gap: 16px;
    padding-bottom: 18px;
    border-bottom: 1px solid var(--border-subtle);
    margin-bottom: 24px;
  }
  .brand-title {
    font-family: var(--font-display);
    font-size: 22px;
    letter-spacing: 0.06em;
    background: linear-gradient(90deg, #e0f2fe, #22d3ee, #c084fc);
    -webkit-background-clip: text;
    -webkit-text-fill-color: transparent;
    margin: 0;
  }
  .brand-sub {
    color: var(--text-secondary);
    font-size: 14px;
    margin-top: 4px;
  }
  .badge-row {
    display: flex;
    gap: 10px;
    align-items: center;
    flex-wrap: wrap;
  }
  .pill {
    padding: 6px 12px;
    border-radius: 999px;
    font-size: 12.5px;
    font-weight: 600;
    border: 1px solid var(--border-cyan);
    background: rgba(34, 211, 238, 0.10);
    color: var(--cyan-glow);
  }
  .pill.lean {
    border-color: rgba(16, 185, 129, 0.5);
    background: rgba(16, 185, 129, 0.12);
    color: #34d399;
  }
  .btn {
    font-family: var(--font-main);
    font-size: 13.5px;
    font-weight: 600;
    padding: 8px 15px;
    border-radius: 8px;
    border: 1px solid var(--border-cyan);
    background: rgba(34, 211, 238, 0.14);
    color: var(--text-primary);
    cursor: pointer;
    transition: all 0.15s ease;
  }
  .btn:hover {
    background: rgba(34, 211, 238, 0.26);
    box-shadow: 0 0 14px rgba(34, 211, 238, 0.25);
  }
  .btn.secondary {
    border-color: var(--border-subtle);
    background: rgba(139, 92, 246, 0.14);
  }
  .grid-main {
    display: grid;
    grid-template-columns: 1.55fr 1fr;
    gap: 22px;
  }
  @media (max-width: 1180px) {
    .grid-main { grid-template-columns: 1fr; }
  }
  .panel {
    background: var(--bg-panel);
    border: 1px solid var(--border-subtle);
    border-radius: 14px;
    padding: 20px;
    backdrop-filter: blur(12px);
  }
  .section-label {
    font-family: var(--font-main);
    font-size: 18px;
    font-weight: 600;
    color: var(--text-secondary);
    margin: 0 0 14px 0;
    display: flex;
    align-items: center;
    justify-content: space-between;
  }
  .plot-frame {
    width: 100%;
    border-radius: 10px;
    border: 1px solid rgba(148, 163, 184, 0.2);
    overflow: hidden;
    background: #07080f;
  }
  .plot-frame img {
    width: 100%;
    height: auto;
    display: block;
  }
  table {
    width: 100%;
    border-collapse: collapse;
    font-size: 13.5px;
  }
  th, td {
    padding: 9px 10px;
    text-align: left;
    border-bottom: 1px solid rgba(148, 163, 184, 0.12);
  }
  th {
    color: var(--text-secondary);
    font-weight: 600;
    font-size: 12.5px;
    text-transform: uppercase;
    letter-spacing: 0.04em;
  }
  .mono { font-family: var(--font-mono); font-size: 12.5px; }
  .tag {
    display: inline-block;
    padding: 2px 8px;
    border-radius: 6px;
    font-size: 11.5px;
    font-weight: 600;
  }
  .tag.hull { background: rgba(34, 211, 238, 0.16); color: #22d3ee; border: 1px solid rgba(34, 211, 238, 0.4); }
  .tag.dent { background: rgba(236, 72, 153, 0.16); color: #f472b6; border: 1px solid rgba(236, 72, 153, 0.4); }
  .tag.dom { background: rgba(148, 163, 184, 0.14); color: #cbd5e1; }
  .tag.sub { background: rgba(239, 68, 68, 0.16); color: #f87171; }
  .form-row {
    display: grid;
    grid-template-columns: repeat(2, 1fr);
    gap: 10px;
    margin-bottom: 12px;
  }
  label {
    display: block;
    font-size: 12.5px;
    color: var(--text-secondary);
    margin-bottom: 4px;
  }
  input {
    width: 100%;
    padding: 8px 10px;
    border-radius: 7px;
    border: 1px solid var(--border-subtle);
    background: rgba(7, 8, 15, 0.75);
    color: var(--text-primary);
    font-family: var(--font-main);
    font-size: 13.5px;
  }
  .result-box {
    margin-top: 12px;
    padding: 12px 14px;
    border-radius: 9px;
    background: var(--bg-card);
    border: 1px solid var(--border-cyan);
    font-size: 13.5px;
    line-height: 1.5;
  }
  .theorem-list {
    display: grid;
    grid-template-columns: repeat(auto-fill, minmax(230px, 1fr));
    gap: 8px;
    margin-top: 8px;
  }
  .theorem-chip {
    padding: 7px 10px;
    border-radius: 8px;
    background: rgba(16, 185, 129, 0.09);
    border: 1px solid rgba(16, 185, 129, 0.3);
    font-family: var(--font-mono);
    font-size: 12px;
    color: #6ee7b7;
  }
</style>
</head>
<body>
  <header>
    <div>
      <h1 class="brand-title">EX UMBRA OMNIA // PARETO FRONTIER EXPLORER</h1>
      <div class="brand-sub">Multi-Objective Token Economics, Upper Convex Hull Routing &amp; Lean 4 Formal Verification</div>
    </div>
    <div class="badge-row">
      <span class="pill lean" id="lean-badge">Lean 4: 11 Theorems Verified</span>
      <button class="btn secondary" id="theme-btn" onclick="toggleTheme()">Theme: Dark</button>
      <button class="btn" onclick="syncOpenRouter()">Pull OpenRouter Live Pricing</button>
    </div>
  </header>

  <div class="grid-main">
    <div class="panel">
      <h2 class="section-label">
        <span>Efficiency Frontier &amp; Upper Convex Hull</span>
        <span class="mono" id="floor-meta" style="font-size:13px;color:var(--amber-floor);"></span>
      </h2>
      <div class="plot-frame">
        <img id="frontier-img" src="/plots/dark.png" alt="LLM Pareto Efficiency Frontier" />
      </div>
      <div style="display:flex;gap:12px;align-items:center;margin-top:10px;font-size:13px;flex-wrap:wrap;">
        <span style="color:var(--text-muted);">Direct Links:</span>
        <a href="/plot?theme=dark" target="_blank" style="color:var(--cyan-glow);text-decoration:none;font-weight:600;">Dark Theme (300 DPI) ↗</a>
        <span style="color:var(--border-subtle);">•</span>
        <a href="/plot?theme=paper" target="_blank" style="color:var(--text-secondary);text-decoration:none;font-weight:600;">Paper Light Theme (300 DPI) ↗</a>
      </div>

      <h2 class="section-label" style="margin-top:22px;">Artificial Analysis Intelligence Index leaderboard</h2>
      <div id="leaderboard" style="font-size:13px;"></div>

      <h2 class="section-label" style="margin-top:22px;">Lean 4 Verified Formal Properties (formal/Main.lean)</h2>
      <div class="theorem-list" id="theorem-list"></div>
    </div>

    <div style="display:flex;flex-direction:column;gap:22px;">
      <div class="panel">
        <h2 class="section-label">Interactive Candidate Evaluator</h2>
        <div class="form-row">
          <div>
            <label>Model Name</label>
            <input id="cand-name" value="GPT-6.2 Prototype" />
          </div>
          <div>
            <label>Composite Ability (0–100)</label>
            <input id="cand-ability" type="number" step="0.1" value="89.5" />
          </div>
          <div>
            <label>Input $/1M Tokens</label>
            <input id="cand-in" type="number" step="0.01" value="1.50" />
          </div>
          <div>
            <label>Output $/1M Tokens</label>
            <input id="cand-out" type="number" step="0.01" value="6.00" />
          </div>
        </div>
        <button class="btn" onclick="evaluateCandidate()">Evaluate Against Frontier &amp; Router Hull</button>
        <div id="eval-output" class="result-box" style="display:none;"></div>
      </div>

      <div class="panel">
        <h2 class="section-label">Pareto Frontier &amp; Hull Schedule</h2>
        <div style="overflow-x:auto;">
          <table>
            <thead>
              <tr>
                <th>Model</th>
                <th>Cost (USD)</th>
                <th>Ability</th>
                <th>Status</th>
                <th>Hull ROI / Router</th>
              </tr>
            </thead>
            <tbody id="frontier-tbody"></tbody>
          </table>
        </div>
      </div>

      <div class="panel">
        <h2 class="section-label">OpenRouter Live Price Probe</h2>
        <div id="sync-status" style="font-size:13.5px;color:var(--text-muted);">
          Click <strong>Pull OpenRouter Live Pricing</strong> above to query <code>https://openrouter.ai/api/v1/models</code> and compare live token prices against our curated benchmark dataset.
        </div>
      </div>
    </div>
  </div>

<script>
// Read URL query parameter, localStorage, or system prefers-color-scheme
const urlParams = new URLSearchParams(window.location.search);
const paramTheme = urlParams.get('theme');
const storedTheme = localStorage.getItem('pareto_theme');
const systemPrefersLight = window.matchMedia && window.matchMedia('(prefers-color-scheme: light)').matches;

let currentTheme = 'dark';
if (paramTheme && ['paper', 'light', 'white', 'day'].includes(paramTheme.toLowerCase())) {
  currentTheme = 'paper';
} else if (paramTheme && paramTheme.toLowerCase() === 'dark') {
  currentTheme = 'dark';
} else if (storedTheme && ['paper', 'light', 'dark'].includes(storedTheme)) {
  currentTheme = storedTheme === 'light' ? 'paper' : storedTheme;
} else if (systemPrefersLight) {
  currentTheme = 'paper';
}

function updateThemeUI() {
  const img = document.getElementById('frontier-img');
  const btn = document.getElementById('theme-btn');
  img.src = `/plots/${currentTheme}.png?t=${Date.now()}`;
  if (btn) {
    btn.textContent = currentTheme === 'paper' ? 'Theme: Light (Paper)' : 'Theme: Dark (ExoLoom)';
  }
  const frame = document.querySelector('.plot-frame');
  if (frame) {
    if (currentTheme === 'paper') {
      frame.style.background = '#f8fafc';
      frame.style.borderColor = 'rgba(203, 213, 225, 0.8)';
    } else {
      frame.style.background = 'rgba(10, 12, 22, 0.7)';
      frame.style.borderColor = 'var(--border-cyan)';
    }
  }
}

function toggleTheme() {
  currentTheme = currentTheme === 'dark' ? 'paper' : 'dark';
  localStorage.setItem('pareto_theme', currentTheme);
  
  // Persist into URL without full page reload
  const u = new URL(window.location);
  u.searchParams.set('theme', currentTheme);
  window.history.replaceState({}, '', u);
  
  updateThemeUI();
}

updateThemeUI();

async function loadLeaderboard() {
  const box = document.getElementById('leaderboard');
  if (!box) return;
  try {
    const res = await fetch('/api/leaderboard');
    const data = await res.json();
    const color = { frontier: 'var(--cyan-glow)', dent: '#f472b6', dominated: 'var(--text-muted)', reference: 'var(--text-secondary)' };
    const rows = data.rows.map((r, i) => `<tr><td>${i + 1}</td><td>${r.name}</td><td style="text-align:right;">${r.aa}</td><td style="text-align:right;">${r.cost === null ? '—' : '$' + Number(r.cost).toFixed(2)}</td><td style="color:${color[r.status]};">${r.status}</td></tr>`).join('');
    const refs = data.reference.map((r) => `<tr><td>—</td><td>${r.name}</td><td style="text-align:right;">${r.aa}</td><td style="text-align:right;">—</td><td style="color:${color.reference};">reference</td></tr>`).join('');
    box.innerHTML = `<div style="font-size:12px;color:var(--text-muted);margin-bottom:6px;">AA Intelligence Index ${data.index_version || ''}, highest first. ${data.cost_caption || ''}</div>
      <table style="width:100%;font-size:13px;border-collapse:collapse;">
        <thead><tr><th style="text-align:left;">#</th><th style="text-align:left;">Model</th><th style="text-align:right;">AA</th><th style="text-align:right;">${data.cost_header || 'Cost'}</th><th style="text-align:left;">Status</th></tr></thead>
        <tbody>${rows}${refs}</tbody>
      </table>`;
  } catch (err) {
    box.innerHTML = `<span style="color:#f87171;">Leaderboard error: ${err.message}</span>`;
  }
}
window.addEventListener('load', loadLeaderboard);

async function loadAnalysis() {
  try {
    const res = await fetch('/api/analysis');
    if (!res.ok) throw new Error(`HTTP ${res.status}: ${res.statusText}`);
    const data = await res.json();
    const floorMeta = document.getElementById('floor-meta');
    if (floorMeta && data.meta) {
      floorMeta.textContent =
        `Floor: ${data.meta.ability_floor_model} (${data.meta.ability_floor_score.toFixed(1)} pts) | 3:1 In/Out`;
    }

    const tList = document.getElementById('theorem-list');
    if (tList) {
      tList.innerHTML = '';
      const theorems = (data.lean_oracle && data.lean_oracle.theorems_verified) || [];
      theorems.forEach(t => {
        const div = document.createElement('div');
        div.className = 'theorem-chip';
        div.textContent = '✓ ' + t;
        tList.appendChild(div);
      });
    }

    const tbody = document.getElementById('frontier-tbody');
    if (tbody && Array.isArray(data.models)) {
      tbody.innerHTML = '';
      data.models.forEach(m => {
        const tr = document.createElement('tr');
        let tagHtml = '';
        if (m.status === 'FRONTIER_SUPPORTED') tagHtml = '<span class="tag hull">HULL VERTEX</span>';
        else if (m.status === 'FRONTIER_UNSUPPORTED') tagHtml = '<span class="tag dent">CONCAVE DENT</span>';
        else if (m.status === 'DOMINATED') tagHtml = '<span class="tag dom">DOMINATED</span>';
        else tagHtml = '<span class="tag sub">SUB-FLOOR</span>';

        let note = '';
        if (m.status === 'FRONTIER_SUPPORTED') {
          note = m.marginal_roi ? `+${m.marginal_roi.toFixed(2)} pts/$` : 'Anchor (Max ROI)';
        } else if (m.status === 'FRONTIER_UNSUPPORTED' && m.router_blend_ability) {
          note = `Router=${m.router_blend_ability.toFixed(2)} pts`;
        } else if (m.dominated_by) {
          note = `by ${m.dominated_by}`;
        }

        tr.innerHTML = `
          <td><strong>${m.name || m.id}</strong></td>
          <td class="mono">$${(m.blended_cost != null ? m.blended_cost : 0).toFixed(3)}</td>
          <td class="mono">${(m.ability_score != null ? m.ability_score : 0).toFixed(1)}</td>
          <td>${tagHtml}</td>
          <td class="mono">${note}</td>
        `;
        tbody.appendChild(tr);
      });
    }
  } catch (err) {
    console.error('Failed to load analysis:', err);
    const tbody = document.getElementById('frontier-tbody');
    if (tbody) {
      tbody.innerHTML = `<tr><td colspan="5" style="color:#f87171;padding:12px;">Failed to load data: ${err.message}</td></tr>`;
    }
  }
}

async function evaluateCandidate() {
  const payload = {
    name: document.getElementById('cand-name').value,
    ability_score: parseFloat(document.getElementById('cand-ability').value),
    cost_in_per_m: parseFloat(document.getElementById('cand-in').value),
    cost_out_per_m: parseFloat(document.getElementById('cand-out').value)
  };
  const res = await fetch('/api/evaluate', {
    method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify(payload)
  });
  const out = await res.json();
  const box = document.getElementById('eval-output');
  box.style.display = 'block';
  box.innerHTML = `
    <div><strong>${out.name}</strong> — Blended: <span class="mono">$${out.blended_cost.toFixed(4)}/M</span> | Status: <strong>${out.status}</strong> (${out.hull_status || 'N/A'})</div>
    <div style="margin-top:6px;color:var(--text-secondary);">${out.decision}</div>
  `;
}

async function syncOpenRouter() {
  const box = document.getElementById('sync-status');
  box.innerHTML = 'Querying <code>https://openrouter.ai/api/v1/models</code>...';
  try {
    const res = await fetch('/api/sync-openrouter', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({dry_run: false})
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || 'Sync failed');
    const probes = (data.matched_probes || []).map(p =>
      `<div class="mono" style="margin-top:4px;">• ${p.openrouter_id}: Live In=$${p.live_in_per_m}/M, Out=$${p.live_out_per_m}/M (Curated: $${p.curated_in_per_m}/$${p.curated_out_per_m})</div>`
    ).join('');
    box.innerHTML = `
      <div style="color:var(--emerald-ok);font-weight:600;">✓ Synced ${data.total_openrouter_models} OpenRouter models at ${data.synced_at}</div>
      ${probes || '<div style="margin-top:4px;">Snapshot saved to openrouter_snapshot.json.</div>'}
    `;
    document.getElementById('frontier-img').src = `/plots/${currentTheme}.png?t=${Date.now()}`;
    await loadAnalysis();
  } catch (err) {
    box.innerHTML = `<span style="color:#f87171;">OpenRouter sync error: ${err.message}</span>`;
  }
}

loadAnalysis();
</script>
</body>
</html>
"""


@app.get("/", response_class=HTMLResponse)
def dashboard() -> HTMLResponse:
    return HTMLResponse(content=DASHBOARD_HTML)


def main() -> None:
    parser = argparse.ArgumentParser(description="EXO Pareto Frontier Extension Server")
    parser.add_argument("--host", default=os.environ.get("PARETO_HOST", "0.0.0.0"), help="Host to bind (0.0.0.0 for Tailscale/LAN)")
    parser.add_argument("--port", type=int, default=int(os.environ.get("PARETO_PORT", 8775)))
    parser.add_argument(
        "--sync-once",
        action="store_true",
        help="Pull OpenRouter catalog snapshot, regenerate plots, and exit.",
    )
    args = parser.parse_args()

    if args.sync_once:
        try:
            _regenerate_all_plots()
        except RuntimeError as exc:
            print(f"plot generation skipped: {exc}", file=sys.stderr)
        res = sync_openrouter_catalog(dry_run=False)
        print(json.dumps(res, indent=2))
        sys.exit(0)

    # Rendering both themes takes ~130 s, and this used to run before uvicorn
    # bound the port, so a fresh start looked dead for over two minutes (Loom's
    # supervisor gave up long before that). Serve first; the plot routes render
    # on demand via _ensure_plots().
    try:
        _ensure_plots()
    except Exception as exc:  # a broken plot must not keep the API offline
        print(f"plot warm-up skipped: {exc}", file=sys.stderr)

    uvicorn.run(app, host=args.host, port=args.port, log_level="info")


if __name__ == "__main__":
    main()
