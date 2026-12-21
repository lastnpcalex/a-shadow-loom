"""
Pareto Frontier Model Analyzer (Lean 4 Verified Edition)
Analyzes LLM cost vs capability, enforces capability floors,
identifies non-dominated Pareto frontier models, computes Upper Convex Hull
via exact cross-multiplication, and distinguishes Hull Marginal ROI from
Discrete Step Marginal ROI (per Theorem 7: `dent_inflates_marginal_roi`).
"""

from __future__ import annotations

import argparse
import json
from dataclasses import dataclass, asdict
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple


DB_PATH_DEFAULT = Path(__file__).resolve().parent / "pareto_models.json"

# Cost axis for the frontier. "task" is AA's weighted cost per Intelligence Index task (USD),
# "blended" is the 3:1 blended $/M price, and "openrouter" is OpenRouter's list price blended 3:1.
COST_UNITS = {"blended": "/M", "task": "/task", "openrouter": "/M", "openrouter_actual": "/M"}
DEFAULT_COST_BASIS = "blended"


@dataclass
class ModelMetric:
    id: str
    name: str
    provider: str
    cost_in_per_m: float
    cost_out_per_m: float
    context_window_k: int
    category: str
    scores: Dict[str, float]
    cost_cache_in_per_m: Optional[float] = None
    evidence_status: str = "estimate"
    blended_cost: float = 0.0
    ability_score: float = 0.0
    status: str = "PENDING"  # FRONTIER_SUPPORTED, FRONTIER_UNSUPPORTED, DOMINATED, SUB_FLOOR
    dominated_by: Optional[str] = None
    marginal_roi: Optional[float] = None       # Hull ROI for supported vertices; step ROI for unsupported
    step_marginal_roi: Optional[float] = None  # Discrete staircase Delta A / Delta C from frontier[i-1]
    router_blend_ability: Optional[float] = None  # For unsupported vertices: hull router ability at same cost


def compute_blended_cost(
    cost_in: float,
    cost_out: float,
    in_weight: float = 0.75,
    out_weight: float = 0.25,
    cost_cache_in: Optional[float] = None,
    cache_hit_rate: float = 0.0,
) -> float:
    """Computes blended price per 1M tokens with typical 3:1 in/out token ratio and optional prompt cache discount."""
    if cost_cache_in is not None and cache_hit_rate > 0.0:
        eff_in = ((1.0 - cache_hit_rate) * cost_in) + (cache_hit_rate * cost_cache_in)
    else:
        eff_in = cost_in
    return round((eff_in * in_weight) + (cost_out * out_weight), 4)


def basis_cost(rm: Dict[str, Any], basis: str, cache_hit_rate: float = 0.0) -> Optional[float]:
    """Cost on the requested axis, or None when the record has no price on that basis."""
    if basis == "task":
        task = rm.get("aa_cost_per_task") or {}
        return float(task["usd"]) if task.get("usd") is not None else None
    if basis == "openrouter_actual":
        actual = rm.get("openrouter_actual") or {}
        return float(actual["blended_per_m"]) if actual.get("blended_per_m") is not None else None
    if basis == "openrouter":
        listed = rm.get("openrouter") or {}
        return float(listed["blended_per_m"]) if listed.get("blended_per_m") is not None else None
    if rm.get("blended_cost") is not None:
        return float(rm["blended_cost"])
    if rm.get("cost_in_per_m") is None or rm.get("cost_out_per_m") is None:
        return None
    cache_in = rm.get("cost_cache_in_per_m")
    return compute_blended_cost(
        float(rm["cost_in_per_m"]),
        float(rm["cost_out_per_m"]),
        cost_cache_in=float(cache_in) if cache_in is not None else None,
        cache_hit_rate=cache_hit_rate,
    )


def normalize_elo(elo: float, min_elo: float = 1100.0, max_elo: float = 1500.0) -> float:
    """Normalizes Elo rating to a 0-100 scale (clamped per Lean `clampElo_bounds`)."""
    clamped = max(min_elo, min(max_elo, elo))
    return ((clamped - min_elo) / (max_elo - min_elo)) * 100.0


def compute_composite_ability(scores: Dict[str, float], weights: Dict[str, float]) -> float:
    """
    Computes weighted composite ability score on a 0-100 scale.
    Expects keys: artificial_analysis_quality, lmsys_elo, deepswe_or_swebench, livecodebench.
    """
    aa_q = scores.get("artificial_analysis_quality", 0.0)
    elo = scores.get("lmsys_elo", 1200.0)
    swe = scores.get("deepswe_or_swebench", 0.0)
    lcb = scores.get("livecodebench", 0.0)

    norm_elo = normalize_elo(elo)

    w_aa = weights.get("artificial_analysis_quality", 0.35)
    w_elo = weights.get("lmsys_elo", 0.30)
    w_swe = weights.get("deepswe_or_swebench", 0.20)
    w_lcb = weights.get("livecodebench", 0.15)

    total_w = w_aa + w_elo + w_swe + w_lcb
    if total_w <= 0:
        total_w = 1.0

    raw = (aa_q * w_aa) + (norm_elo * w_elo) + (swe * w_swe) + (lcb * w_lcb)
    return round(raw / total_w, 2)


def kmeans_1d(values: List[float], k: int = 3, max_iter: int = 200) -> Tuple[List[float], List[List[float]], int]:
    """Deterministic 1-D k-means: quantile-spaced seeds, then Lloyd updates.

    Returns (centers, clusters, iterations). Clusters are sorted lists of the input values.
    """
    vals = sorted(float(v) for v in values)
    if not vals or k <= 0:
        return [], [], 0
    lo, hi = vals[0], vals[-1]
    centers = [hi - (hi - lo) * (i + 0.5) / k for i in range(k)]
    clusters: List[List[float]] = [[] for _ in range(k)]
    for it in range(1, max_iter + 1):
        clusters = [[] for _ in range(k)]
        for v in vals:
            j = min(range(k), key=lambda i: abs(v - centers[i]))
            clusters[j].append(v)
        new = [sum(c) / len(c) if c else centers[i] for i, c in enumerate(clusters)]
        if all(abs(a - b) < 1e-9 for a, b in zip(new, centers)):
            return new, clusters, it
        centers = new
    return centers, clusters, max_iter


def kmeans_performance_bands(
    analysis: "ParetoAnalysis",
    k: int = 3,
    half_width: float = 0.5,
    top_model_id: Optional[str] = None,
    bottom_model_id: Optional[str] = None,
) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """Build k performance bands: top/bottom anchored to named models, middle from a k-means tier.

    The middle band is attached to the plotted model whose AA score is nearest the middle
    cluster's centroid, so the band names a concrete model rather than an abstract average.
    """
    scored = [m for m in analysis.models if m.ability_score is not None]
    if not scored:
        return [], {}
    centers, clusters, iters = kmeans_1d([m.ability_score for m in scored], k=k)
    order = sorted(range(k), key=lambda i: centers[i], reverse=True)
    by_score = sorted(scored, key=lambda m: m.ability_score, reverse=True)
    top_id = top_model_id or by_score[0].id
    bottom_id = bottom_model_id or by_score[-1].id
    mid_i = order[1] if k >= 3 else order[-1]
    mid_center = centers[mid_i]
    mid_cluster = clusters[mid_i]
    mid_model = min(scored, key=lambda m: abs(m.ability_score - mid_center))
    bands = [
        {
            "model_id": top_id,
            "role": "top",
            "half_width": half_width,
            "note": "Top performance band, anchored to the highest AA score in the model list.",
        },
        {
            "model_id": mid_model.id,
            "role": "middle",
            "half_width": half_width,
            "method": "kmeans",
            "k": k,
            "centroid": round(mid_center, 4),
            "cluster_min": min(mid_cluster),
            "cluster_max": max(mid_cluster),
            "cluster_size": len(mid_cluster),
            "note": (
                "Middle performance band: 1-D k-means tier over the plotted AA scores, "
                f"centroid {mid_center:.2f}; nearest model is {mid_model.name} at AA {mid_model.ability_score:g}."
            ),
        },
        {
            "model_id": bottom_id,
            "role": "bottom",
            "half_width": half_width,
            "note": "Bottom performance band, anchored to the lowest AA score in the model list.",
        },
    ]
    meta = {
        "k": k,
        "iterations": iters,
        "centers": [round(c, 4) for c in sorted(centers, reverse=True)],
        "clusters": [
            {
                "n": len(clusters[i]),
                "min": min(clusters[i]) if clusters[i] else None,
                "max": max(clusters[i]) if clusters[i] else None,
                "center": round(centers[i], 4),
            }
            for i in order
        ],
        "metric": "artificial_analysis_quality",
        "method": "1-D k-means (quantile seeds, Lloyd updates)",
    }
    return bands, meta


def is_strictly_dominated(cost_a: float, ability_a: float, cost_b: float, ability_b: float) -> bool:
    """
    Returns True if A strictly dominates B (A ≻ B):
    (cost_a <= cost_b and ability_a >= ability_b) and (cost_a < cost_b or ability_a > ability_b).
    Verified strict partial order in Lean 4 (`strictlyDominates_irrefl`, `asymm`, `trans`).
    """
    return (cost_a <= cost_b and ability_a >= ability_b) and (cost_a < cost_b or ability_a > ability_b)


def is_concave_dent(cost_1: float, ability_1: float, cost_2: float, ability_2: float, cost_3: float, ability_3: float) -> bool:
    """
    Division-free cross-multiplication check for whether p2 lies in a concave dent between p1 and p3
    (with cost_1 <= cost_2 <= cost_3).
    Matches Lean 4 `isConcaveDent`:
      (ability_2 - ability_1) * (cost_3 - cost_2) <= (ability_3 - ability_2) * (cost_2 - cost_1)
    """
    dc_12 = round(cost_2 - cost_1, 6)
    dc_23 = round(cost_3 - cost_2, 6)
    if dc_12 <= 0 or dc_23 <= 0:
        return True
    da_12 = round(ability_2 - ability_1, 4)
    da_23 = round(ability_3 - ability_2, 4)
    return (da_12 * dc_23) <= (da_23 * dc_12) + 1e-12


class ParetoAnalysis:
    def __init__(
        self,
        db_path: Optional[Path] = None,
        cache_hit_rate: float = 0.0,
        metric: Optional[str] = None,
        cost_basis: Optional[str] = None,
    ):
        self.db_path = Path(db_path) if db_path else DB_PATH_DEFAULT
        self.cache_hit_rate = cache_hit_rate
        self.config: Dict[str, Any] = {}
        self.models: List[ModelMetric] = []
        self.floor_model_id: str = "qwen3.8-27b"
        self.floor_ability: float = 0.0
        self.weights: Dict[str, float] = {}
        self.metric = metric
        self._requested_basis = cost_basis
        self.cost_basis: str = DEFAULT_COST_BASIS
        self.load_database()

    @property
    def cost_unit(self) -> str:
        return COST_UNITS[self.cost_basis]

    def load_database(self) -> None:
        if not self.db_path.exists():
            raise FileNotFoundError(f"Database file not found: {self.db_path}")

        with open(self.db_path, "r", encoding="utf-8") as f:
            self.config = json.load(f)

        requested = self._requested_basis
        if requested is None:
            # Only the AA view follows the database default; the composite metric stays on blended prices.
            requested = self.config.get("cost_basis", DEFAULT_COST_BASIS) if self.metric in (None, "aa") else DEFAULT_COST_BASIS
        if requested not in COST_UNITS:
            raise ValueError(f"Unknown cost basis: {requested!r}")
        self.cost_basis = requested

        self.floor_model_id = self.config.get("floor_model_id", "qwen3.8-27b")
        self.weights = self.config.get("scoring_weights", {
            "artificial_analysis_quality": 0.35,
            "lmsys_elo": 0.30,
            "deepswe_or_swebench": 0.20,
            "livecodebench": 0.15
        })

        if self.metric:
            self.weights = self.config["metric_weights"][self.metric]
        self.excluded: List[str] = []
        self.unscored: List[str] = []
        self.unpriced: List[str] = []
        raw_models = self.config.get("models", [])
        self.models = []
        for rm in raw_models:
            if self.metric and self.metric in rm.get("excluded_views", []):
                self.excluded.append(rm["id"])
                continue
            if rm.get("excluded"):
                self.excluded.append(rm["id"])
                continue
            if rm.get("scores", {}).get("artificial_analysis_quality") is None:
                self.unscored.append(rm["id"])
                continue
            cost = basis_cost(rm, self.cost_basis, self.cache_hit_rate)
            if cost is None:
                self.unpriced.append(rm["id"])
                continue
            m = ModelMetric(
                id=rm["id"],
                name=rm["name"],
                provider=rm["provider"],
                cost_in_per_m=float(rm["cost_in_per_m"]) if rm.get("cost_in_per_m") is not None else cost,
                cost_out_per_m=float(rm["cost_out_per_m"]) if rm.get("cost_out_per_m") is not None else cost,
                context_window_k=int(rm.get("context_window_k", 128)),
                category=rm.get("category", "general"),
                scores=rm.get("scores", {}),
                cost_cache_in_per_m=float(rm["cost_cache_in_per_m"]) if rm.get("cost_cache_in_per_m") is not None else None,
                evidence_status=rm.get("evidence_status", "estimate"),
            )
            m.blended_cost = cost
            m.ability_score = compute_composite_ability(m.scores, self.weights)
            self.models.append(m)

        floor_model = next((m for m in self.models if m.id == self.floor_model_id), None)
        if floor_model:
            self.floor_ability = floor_model.ability_score
        else:
            self.floor_ability = 70.0

    def solve(self) -> Tuple[List[ModelMetric], List[ModelMetric], List[ModelMetric]]:
        """
        Runs the constrained optimization and Pareto frontier determination.
        Returns: (frontier_models, dominated_models, sub_floor_models)
        """
        sub_floor: List[ModelMetric] = []
        feasible: List[ModelMetric] = []

        # 1. Enforce capability floor constraint A(m) >= A_floor
        # Soundness of filtering before dominance proven in Lean (`dominance_preserves_floor`).
        for m in self.models:
            if m.ability_score < self.floor_ability and m.id != self.floor_model_id:
                m.status = "SUB_FLOOR"
                m.dominated_by = f"Capability Floor ({self.floor_model_id} = {self.floor_ability})"
                sub_floor.append(m)
            else:
                feasible.append(m)

        # 2. Check Pareto dominance among feasible models
        frontier: List[ModelMetric] = []
        dominated: List[ModelMetric] = []

        for cand in feasible:
            dominator = None
            for other in feasible:
                if other.id == cand.id:
                    continue
                if is_strictly_dominated(other.blended_cost, other.ability_score, cand.blended_cost, cand.ability_score):
                    dominator = other
                    break

            if dominator:
                cand.status = "DOMINATED"
                cand.dominated_by = f"{dominator.name} (${dominator.blended_cost}/M, A={dominator.ability_score})"
                dominated.append(cand)
            else:
                cand.status = "FRONTIER"
                cand.dominated_by = None
                frontier.append(cand)

        # Sort frontier vertices by cost ascending, then ability descending (for cost ties)
        frontier.sort(key=lambda m: (m.blended_cost, -m.ability_score, m.id))

        # 3. Compute the Upper Convex Hull (Supported Pareto Frontier)
        # Uses exact cross-multiplication (`is_concave_dent`) verified in Lean 4.
        convex_hull: List[ModelMetric] = []
        if frontier:
            for pt in frontier:
                # Skip exact cost+ability duplicates on the hull after the first representative
                if convex_hull and abs(pt.blended_cost - convex_hull[-1].blended_cost) < 1e-9:
                    continue
                while len(convex_hull) >= 2:
                    p1 = convex_hull[-2]
                    p2 = convex_hull[-1]
                    if is_concave_dent(
                        p1.blended_cost, p1.ability_score,
                        p2.blended_cost, p2.ability_score,
                        pt.blended_cost, pt.ability_score
                    ):
                        convex_hull.pop()
                    else:
                        break
                convex_hull.append(pt)

        convex_ids = {m.id for m in convex_hull}
        for m in frontier:
            # An exact cost and ability tie with a hull vertex lies on the envelope, not beneath it.
            tied_with_hull = any(
                abs(m.blended_cost - h.blended_cost) < 1e-9 and abs(m.ability_score - h.ability_score) < 1e-9
                for h in convex_hull
            )
            if m.id in convex_ids or tied_with_hull:
                m.status = "FRONTIER_SUPPORTED"
            else:
                m.status = "FRONTIER_UNSUPPORTED"

        # 4a. Calculate Discrete Staircase Marginal ROI (relative to frontier[i-1])
        for i, m in enumerate(frontier):
            if i == 0:
                m.step_marginal_roi = None
            else:
                prev = frontier[i - 1]
                delta_c = m.blended_cost - prev.blended_cost
                delta_a = m.ability_score - prev.ability_score
                m.step_marginal_roi = round(delta_a / delta_c, 3) if delta_c > 0 else None

        # 4b. Calculate Hull Marginal ROI for FRONTIER_SUPPORTED vertices
        # Per Lean Theorem 7 (`dent_inflates_marginal_roi`), supported hull vertices must
        # compute their hull slope against the preceding supported hull vertex!
        for k, hm in enumerate(convex_hull):
            if k == 0:
                hm.marginal_roi = None
            else:
                prev_hull = convex_hull[k - 1]
                delta_c = hm.blended_cost - prev_hull.blended_cost
                delta_a = hm.ability_score - prev_hull.ability_score
                hm.marginal_roi = round(delta_a / delta_c, 3) if delta_c > 0 else None
            hm.router_blend_ability = hm.ability_score

        # 4c. For FRONTIER_UNSUPPORTED vertices, record step_marginal_roi and compute
        # the exact router blend ability from the bracketing hull vertices (Theorem 6).
        for m in frontier:
            if m.status == "FRONTIER_UNSUPPORTED":
                m.marginal_roi = m.step_marginal_roi
                left_hull = [h for h in convex_hull if h.blended_cost <= m.blended_cost]
                right_hull = [h for h in convex_hull if h.blended_cost >= m.blended_cost]
                if left_hull and right_hull:
                    p1 = left_hull[-1]
                    p3 = right_hull[0]
                    dc_13 = p3.blended_cost - p1.blended_cost
                    if dc_13 > 0:
                        dc_23 = p3.blended_cost - m.blended_cost
                        dc_12 = m.blended_cost - p1.blended_cost
                        blend_a = (dc_23 * p1.ability_score + dc_12 * p3.ability_score) / dc_13
                        m.router_blend_ability = round(blend_a, 2)

        return frontier, dominated, sub_floor

    def evaluate_candidate(self, candidate_data: Dict[str, Any]) -> Dict[str, Any]:
        """
        Evaluates a new future model candidate against the current Pareto frontier.
        Determines floor feasibility, dominance, hull support status, and router blend comparison.
        """
        cost_in = float(candidate_data.get("cost_in_per_m", 0.0))
        cost_out = float(candidate_data.get("cost_out_per_m", 0.0))
        cost_cache_in = float(candidate_data["cost_cache_in_per_m"]) if candidate_data.get("cost_cache_in_per_m") is not None else None
        scores = candidate_data.get("scores", {})
        if candidate_data.get("blended_cost") is not None:
            blended_cost = float(candidate_data["blended_cost"])
        else:
            blended_cost = compute_blended_cost(
                cost_in,
                cost_out,
                cost_cache_in=cost_cache_in,
                cache_hit_rate=self.cache_hit_rate,
            )
        ability_score = compute_composite_ability(scores, self.weights)
        name = candidate_data.get("name", "Candidate Model")

        result: Dict[str, Any] = {
            "name": name,
            "blended_cost": blended_cost,
            "ability_score": ability_score,
            "floor_ability": self.floor_ability,
            "satisfies_floor": ability_score >= self.floor_ability,
            "status": "UNKNOWN",
            "hull_status": None,
            "router_blend_ability": None,
            "dominating_models": [],
            "evicted_models": [],
            "decision": ""
        }

        if not result["satisfies_floor"]:
            result["status"] = "REJECTED_BELOW_FLOOR"
            result["decision"] = f"Rejected: Ability {ability_score} is below floor cutoff {self.floor_ability} ({self.floor_model_id})."
            return result

        frontier, _, _ = self.solve()
        supported = [m for m in frontier if m.status == "FRONTIER_SUPPORTED"]

        dominating = []
        for fm in frontier:
            if is_strictly_dominated(fm.blended_cost, fm.ability_score, blended_cost, ability_score):
                dominating.append(f"{fm.name} (Cost: ${fm.blended_cost}/M, Ability: {fm.ability_score})")

        if dominating:
            result["status"] = "DOMINATED"
            result["dominating_models"] = dominating
            result["decision"] = f"Dominated: Does not improve Pareto frontier. Strictly dominated by: {', '.join(dominating)}."
            return result

        evicted = []
        for fm in frontier:
            if is_strictly_dominated(blended_cost, ability_score, fm.blended_cost, fm.ability_score):
                evicted.append(f"{fm.name} (Cost: ${fm.blended_cost}/M, Ability: {fm.ability_score})")

        # Check if candidate sits on the Upper Convex Hull or in a concave dent
        left_hull = [h for h in supported if h.blended_cost < blended_cost and not is_strictly_dominated(blended_cost, ability_score, h.blended_cost, h.ability_score)]
        right_hull = [h for h in supported if h.blended_cost > blended_cost and not is_strictly_dominated(blended_cost, ability_score, h.blended_cost, h.ability_score)]
        in_dent = False
        if left_hull and right_hull:
            p1 = left_hull[-1]
            p3 = right_hull[0]
            if is_concave_dent(p1.blended_cost, p1.ability_score, blended_cost, ability_score, p3.blended_cost, p3.ability_score):
                in_dent = True
                dc_13 = p3.blended_cost - p1.blended_cost
                if dc_13 > 0:
                    blend_a = ((p3.blended_cost - blended_cost) * p1.ability_score + (blended_cost - p1.blended_cost) * p3.ability_score) / dc_13
                    result["router_blend_ability"] = round(blend_a, 2)

        result["status"] = "FRONTIER_MEMBER"
        result["hull_status"] = "FRONTIER_UNSUPPORTED" if in_dent else "FRONTIER_SUPPORTED"
        result["evicted_models"] = evicted
        hull_note = (
            f" (Note: Unsupported concave dent; router blend of {left_hull[-1].name} + {right_hull[0].name} achieves {result['router_blend_ability']} pts at same cost.)"
            if in_dent else " (Supported Upper Convex Hull vertex!)"
        )
        if evicted:
            result["decision"] = f"Frontier Expansion: Added to Pareto frontier! Displaces and evicts: {', '.join(evicted)}.{hull_note}"
        else:
            result["decision"] = f"Frontier Expansion: Added to Pareto frontier as a new non-dominated efficiency vertex!{hull_note}"

        return result

    def add_candidate(self, candidate_data: Dict[str, Any], save: bool = True) -> Dict[str, Any]:
        """Adds a candidate model to the database, persisting to JSON if save is True."""
        cand_id = candidate_data.get("id") or candidate_data.get("name", "candidate").lower().replace(" ", "-")
        candidate_data["id"] = cand_id

        existing = next((m for m in self.config.get("models", []) if m["id"] == cand_id), None)
        if existing:
            self.config["models"] = [m for m in self.config["models"] if m["id"] != cand_id]

        self.config["models"].append(candidate_data)
        if save:
            with open(self.db_path, "w", encoding="utf-8") as f:
                json.dump(self.config, f, indent=2)
            self.load_database()

        return self.evaluate_candidate(candidate_data)

    def format_markdown_report(self) -> str:
        frontier, dominated, sub_floor = self.solve()
        lines = []
        lines.append("# Pareto Frontier Optimization Report\n")
        lines.append(f"**Capability Floor:** `{self.floor_model_id}` ($A_{{\\text{{floor}}}} = {self.floor_ability}$ pts)\n")
        lines.append("## Active Pareto Frontier Vertices\n")
        lines.append("| Vertex | Model | Provider | Blended $/1M | Ability Index | Hull ROI (pts/$) | Step ROI (pts/$) | Hull Status | Evidence |")
        lines.append("| :--- | :--- | :--- | :---: | :---: | :---: | :---: | :--- | :--- |")
        for i, m in enumerate(frontier, 1):
            if m.status == "FRONTIER_SUPPORTED":
                hull_roi_str = f"+{m.marginal_roi:.2f}" if m.marginal_roi is not None else "Anchor"
                status_str = "Supported (Convex Hull)"
            else:
                hull_roi_str = f"— (Router: {m.router_blend_ability})" if m.router_blend_ability else "—"
                status_str = "Unsupported (Concave Dent)"
            step_roi_str = f"+{m.step_marginal_roi:.2f}" if m.step_marginal_roi is not None else "Anchor"
            ev_str = "Verified" if "verified" in m.evidence_status else "Estimate"
            lines.append(f"| **V{i}** | **{m.name}** | {m.provider} | **${m.blended_cost:.3f}** | **{m.ability_score}** | `{hull_roi_str}` | `{step_roi_str}` | {status_str} | `{ev_str}` |")

        if dominated:
            lines.append("\n## Strictly Dominated Models (Pruned Interior Points)\n")
            lines.append("| Model | Provider | Blended $/1M | Ability Index | Status | Dominated By |")
            lines.append("| :--- | :--- | :---: | :---: | :---: | :--- |")
            for m in dominated:
                lines.append(f"| {m.name} | {m.provider} | ${m.blended_cost:.2f} | {m.ability_score} | `{m.status}` | {m.dominated_by} |")

        if sub_floor:
            lines.append("\n## Disqualified Models (Below Capability Floor)\n")
            lines.append("| Model | Provider | Blended $/1M | Ability Index | Deficit vs Floor |")
            lines.append("| :--- | :--- | :---: | :---: | :---: |")
            for m in sub_floor:
                deficit = round(self.floor_ability - m.ability_score, 2)
                lines.append(f"| {m.name} | {m.provider} | ${m.blended_cost:.2f} | {m.ability_score} | -{deficit} pts |")

        return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description="LLM Pareto Frontier Analysis & Candidate Evaluator")
    parser.add_argument("--db", type=str, default=str(DB_PATH_DEFAULT), help="Path to models JSON database")
    parser.add_argument("--report", action="store_true", help="Print Markdown report")
    parser.add_argument("--json", action="store_true", help="Print JSON result")
    parser.add_argument("--eval-candidate", type=str, help="JSON string or file path of candidate model to evaluate")
    parser.add_argument("--add-candidate", type=str, help="JSON string or file path of candidate model to add to database and re-evaluate")
    parser.add_argument("--plot", action="store_true", help="Generate publication-grade PNG graph")
    parser.add_argument("--plot-theme", type=str, default="exoloom", choices=["exoloom", "paper"], help="Theme: exoloom (dark) or paper (light)")
    parser.add_argument("--output-png", type=str, default="pareto_frontier.png", help="Path to save graph PNG")
    parser.add_argument("--cache-hit-rate", type=float, default=0.0, help="Prompt cache hit rate (0.0 to 1.0)")

    args = parser.parse_args()
    analysis = ParetoAnalysis(Path(args.db), cache_hit_rate=args.cache_hit_rate)

    if args.add_candidate:
        cand_str = args.add_candidate
        if Path(cand_str).exists():
            with open(cand_str, "r", encoding="utf-8") as f:
                cand_data = json.load(f)
        else:
            cand_data = json.loads(cand_str)
        eval_result = analysis.add_candidate(cand_data, save=True)
        print("\n=== Added Candidate to Database ===")
        print(f"Candidate: {eval_result['name']}")
        print(f"Blended Cost: ${eval_result['blended_cost']:.2f}/1M tokens")
        print(f"Composite Ability: {eval_result['ability_score']} pts")
        print(f"Status: {eval_result['status']} ({eval_result.get('hull_status')})")
        print(f"Decision: {eval_result['decision']}\n")
        if args.plot:
            from pareto_plot import plot_pareto_frontier
            out_img = plot_pareto_frontier(analysis, Path(args.output_png), theme=args.plot_theme)
            print(f"Updated Pareto plot: {out_img}")
        return

    if args.eval_candidate:
        cand_str = args.eval_candidate
        if Path(cand_str).exists():
            with open(cand_str, "r", encoding="utf-8") as f:
                cand_data = json.load(f)
        else:
            cand_data = json.loads(cand_str)
        eval_result = analysis.evaluate_candidate(cand_data)
        if args.json:
            print(json.dumps(eval_result, indent=2))
        else:
            print("\n=== Candidate Model Evaluation ===")
            print(f"Candidate: {eval_result['name']}")
            print(f"Blended Cost: ${eval_result['blended_cost']:.2f}/1M tokens")
            print(f"Composite Ability: {eval_result['ability_score']} pts (Floor: {eval_result['floor_ability']} pts)")
            print(f"Status: {eval_result['status']} ({eval_result.get('hull_status')})")
            print(f"Decision: {eval_result['decision']}\n")
        return

    if args.json:
        frontier, dominated, sub_floor = analysis.solve()
        out = {
            "floor_model_id": analysis.floor_model_id,
            "floor_ability": analysis.floor_ability,
            "frontier": [asdict(m) for m in frontier],
            "dominated": [asdict(m) for m in dominated],
            "sub_floor": [asdict(m) for m in sub_floor],
        }
        print(json.dumps(out, indent=2))
    else:
        print(analysis.format_markdown_report())

    if args.plot:
        from pareto_plot import plot_pareto_frontier
        plot_pareto_frontier(analysis, Path(args.output_png), theme=args.plot_theme)


if __name__ == "__main__":
    main()
