"""
Conformance, invariant, manifest, and HTTP tests for bundled example extension `exo.pareto-frontier`.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from fastapi.testclient import TestClient
import pytest

EXT_DIR = Path(__file__).resolve().parents[1]
LOOM_ROOT = EXT_DIR.parents[1]
if str(EXT_DIR) not in sys.path:
    sys.path.insert(0, str(EXT_DIR))
if str(LOOM_ROOT) not in sys.path:
    sys.path.insert(0, str(LOOM_ROOT))

from exo.extensions import managed_extensions
import extension_server
from pareto_analyzer import ParetoAnalysis, is_concave_dent, is_strictly_dominated


def test_lean_oracle_vectors_and_parity() -> None:
    """Verify Python predicates match every Lean 4 theorem fixture check in formal/Main.lean."""
    cases_path = EXT_DIR / "formal" / "cases.json"
    assert cases_path.exists(), "Lean 4 oracle cases.json must exist"
    oracle = json.loads(cases_path.read_text(encoding="utf-8"))

    assert len(oracle["theorems_verified"]) == 11
    checks = oracle["checks"]
    # Exact scaled vectors from formal/Main.lean (cost in $0.0001/M, ability in 0.01 pt)
    floor = 6730
    glm_flash = (150, 7423)
    haiku55 = (2000, 7636)
    luna6 = (2000, 7307)
    mimo_pro = (5475, 8265)
    grok47 = (30000, 8563)
    sol61 = (40000, 8607)
    sonnet55 = (40000, 8872)
    argon_low = (80000, 7618)
    argon_med = (80000, 8518)
    argon_high = (80000, 9435)
    compact8b = (875, 5215)

    assert is_strictly_dominated(*sonnet55, *sol61) is checks["sonnet_dominates_sol"]
    assert is_strictly_dominated(*argon_high, *argon_med) is checks["argon_high_dominates_med"]
    assert is_strictly_dominated(*argon_high, *argon_low) is checks["argon_high_dominates_low"]
    assert is_strictly_dominated(*glm_flash, *luna6) is checks["glm_flash_dominates_luna"]
    assert is_concave_dent(*glm_flash, *haiku55, *mimo_pro) is checks["haiku_is_concave_dent"]
    assert is_concave_dent(*mimo_pro, *grok47, *sonnet55) is checks["grok47_is_concave_dent"]
    assert is_concave_dent(*mimo_pro, *sol61, *argon_high) is checks["sol_would_be_concave_dent_under_argon"]
    assert (not is_concave_dent(*mimo_pro, *sonnet55, *argon_high)) is checks["sonnet_survives_argon_hull"]
    assert (compact8b[1] >= floor) is checks["compact8b_satisfies_floor"]


def test_pareto_invariants_hold_on_shipped_dataset() -> None:
    """Verify solver mathematical invariants (strict dominance, hull concavity, ROI monotonicity)."""
    analysis = ParetoAnalysis(EXT_DIR / "pareto_models.json")
    frontier, dominated, sub_floor = analysis.solve()
    assert frontier, "Frontier must contain at least one model"
    feasible = [m for m in analysis.models if m.status != "SUB_FLOOR"]

    for fm in frontier:
        assert not any(
            other.id != fm.id
            and is_strictly_dominated(
                other.blended_cost, other.ability_score, fm.blended_cost, fm.ability_score
            )
            for other in feasible
        ), f"Frontier vertex {fm.id} is strictly dominated"

    supported = [m for m in frontier if m.status == "FRONTIER_SUPPORTED"]
    assert len(supported) >= 2
    assert supported[0].marginal_roi is None

    rois = [m.marginal_roi for m in supported[1:] if m.marginal_roi is not None]
    assert len(rois) == len(supported) - 1
    for i in range(len(rois) - 1):
        assert rois[i] > rois[i + 1], (
            f"Upper Convex Hull marginal ROI must strictly decrease: {rois}"
        )

    for dm in dominated:
        assert dm.status == "DOMINATED" and dm.dominated_by
    for sm in sub_floor:
        assert sm.status == "SUB_FLOOR" and sm.ability_score < analysis.floor_ability
    for dent in [m for m in frontier if m.status == "FRONTIER_UNSUPPORTED"]:
        assert dent.router_blend_ability is not None
        assert dent.router_blend_ability >= dent.ability_score - 1e-2


def test_cost_tie_division_free_safety() -> None:
    assert is_concave_dent(1.0, 80.0, 1.0, 80.0, 2.0, 90.0) is True


def test_exo_extension_manifest_valid() -> None:
    manifest_path = EXT_DIR / "exo-extension.json"
    loaded = managed_extensions.load_manifest(manifest_path)
    assert loaded.id == "exo.pareto-frontier"
    assert loaded.kind == "service"
    assert loaded.version == "1.0.0"
    assert loaded.description
    assert loaded.command[0] == sys.executable
    assert 8775 in loaded.ports
    assert loaded.dashboard_url == "http://127.0.0.1:8775/"
    assert loaded.health_url == "http://127.0.0.1:8775/health"
    assert loaded.update_command is not None and loaded.update_command[0] == sys.executable


def test_candidate_evaluation() -> None:
    analysis = ParetoAnalysis(EXT_DIR / "pareto_models.json")
    res = analysis.evaluate_candidate(
        {
            "name": "Hypothetical Ultra",
            "cost_in_per_m": 1.0,
            "cost_out_per_m": 1.0,
            "scores": {
                "artificial_analysis_quality": 93.0,
                "lmsys_elo": 1460.0,
                "deepswe_or_swebench": 91.0,
                "livecodebench": 92.0,
            },
        }
    )
    assert res["status"] == "FRONTIER_MEMBER"
    assert res["hull_status"] == "FRONTIER_SUPPORTED"


def test_extension_server_endpoints(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(extension_server, "STATE_DIR", tmp_path)
    monkeypatch.setattr(extension_server, "SNAPSHOT_PATH", tmp_path / "openrouter_snapshot.json")
    client = TestClient(extension_server.app)

    health = client.get("/health")
    assert health.status_code == 200
    assert health.json()["extension_id"] == "exo.pareto-frontier"
    assert health.json()["db_exists"] is True

    board = client.get("/api/leaderboard")
    assert board.status_code == 200
    assert len(board.json()["rows"]) > 0

    analysis = client.get("/api/analysis")
    assert analysis.status_code == 200
    assert len(analysis.json()["supported_hull"]) >= 2

    eval_resp = client.post("/api/evaluate", json={
        "name": "Fixture Candidate",
        "cost_in_per_m": 1.0,
        "cost_out_per_m": 1.0,
        "ability_score": 93.0,
    })
    assert eval_resp.status_code == 200
    assert eval_resp.json()["status"] == "FRONTIER_MEMBER"
