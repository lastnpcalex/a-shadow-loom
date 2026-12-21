import Lean

namespace ParetoOptimization

/--
A candidate LLM model configuration evaluated on two primary axes:
- `cost`: scaled integer cost per 1M tokens (e.g., 1/10000 USD)
- `ability`: scaled integer composite ability score (e.g., basis points 0..10000)
-/
structure Model where
  id : String
  cost : Int
  ability : Int
  deriving Repr, DecidableEq, BEq

/--
Formula 1: Blended token cost (3:1 input-to-output ratio in scaled units).
If `costIn` and `costOut` are given per 1M tokens, `blendedCostScaled = 3 * costIn + 1 * costOut`
(representing `4 * C_blend`, preserving exact integer arithmetic).
-/
def blendedCostScaled (costIn costOut : Int) : Int :=
  3 * costIn + costOut

theorem blendedCost_monotone
    (in1 out1 in2 out2 : Int)
    (hin : in1 ≤ in2) (hout : out1 ≤ out2) :
    blendedCostScaled in1 out1 ≤ blendedCostScaled in2 out2 := by
  unfold blendedCostScaled
  omega

/--
Formula 2: Clamped Elo normalization bounds.
`clampElo elo minElo maxElo` clamps `elo` to `[minElo, maxElo]`.
-/
def clampElo (elo minElo maxElo : Int) : Int :=
  max minElo (min maxElo elo)

theorem clampElo_bounds (elo minElo maxElo : Int) (h : minElo ≤ maxElo) :
    minElo ≤ clampElo elo minElo maxElo ∧ clampElo elo minElo maxElo ≤ maxElo := by
  unfold clampElo
  omega

/--
Formula 3: Capability floor feasibility predicate.
`satisfiesFloor m floor` holds iff `m.ability >= floor`.
-/
def satisfiesFloorProp (m : Model) (floor : Int) : Prop :=
  floor ≤ m.ability

def satisfiesFloor (m : Model) (floor : Int) : Bool :=
  decide (floor ≤ m.ability)

/--
Formula 4: Strict Pareto Dominance (`a ≻ b`).
Model `a` strictly dominates `b` iff `a` is no more expensive (`a.cost <= b.cost`),
at least as capable (`b.ability <= a.ability`), and strictly better on at least one axis.
-/
def strictlyDominatesProp (a b : Model) : Prop :=
  (a.cost ≤ b.cost ∧ b.ability ≤ a.ability) ∧ (a.cost < b.cost ∨ b.ability < a.ability)

def strictlyDominates (a b : Model) : Bool :=
  decide (a.cost ≤ b.cost ∧ b.ability ≤ a.ability) &&
  decide (a.cost < b.cost ∨ b.ability < a.ability)

theorem strictlyDominates_iff (a b : Model) :
    strictlyDominates a b = true ↔ strictlyDominatesProp a b := by
  unfold strictlyDominates strictlyDominatesProp
  simp [Bool.and_eq_true, decide_eq_true_eq]

/-- Theorem 1: Irreflexivity of Strict Pareto Dominance (`¬ (m ≻ m)`). -/
theorem strictlyDominates_irrefl (m : Model) : ¬ strictlyDominatesProp m m := by
  unfold strictlyDominatesProp
  omega

/-- Theorem 2: Asymmetry of Strict Pareto Dominance (`a ≻ b → ¬ (b ≻ a)`). -/
theorem strictlyDominates_asymm (a b : Model) :
    strictlyDominatesProp a b → ¬ strictlyDominatesProp b a := by
  unfold strictlyDominatesProp
  omega

/--
Theorem 3: Transitivity of Strict Pareto Dominance (`a ≻ b → b ≻ c → a ≻ c`).
Proves that strict Pareto dominance forms a strict partial order, guaranteeing that
iterative dominance pruning is order-independent and never leaves a dominated model unpruned.
-/
theorem strictlyDominates_trans (a b c : Model) :
    strictlyDominatesProp a b → strictlyDominatesProp b c → strictlyDominatesProp a c := by
  unfold strictlyDominatesProp
  omega

/--
Theorem 4: Dominance Preserves Capability Floor Feasibility.
If `b` satisfies the capability floor and `a ≻ b`, then `a` automatically satisfies the floor.
Consequently, pruning sub-floor models BEFORE running Pareto dominance checks commutes
with running Pareto dominance across the full universe first.
-/
theorem dominance_preserves_floor (a b : Model) (floor : Int) :
    satisfiesFloorProp b floor → strictlyDominatesProp a b → satisfiesFloorProp a floor := by
  unfold satisfiesFloorProp strictlyDominatesProp
  omega

/--
Corollary of Theorem 4: Sub-floor models can never strictly dominate a floor-feasible model.
-/
theorem subfloor_cannot_dominate_feasible (a b : Model) (floor : Int)
    (hSub : ¬ satisfiesFloorProp a floor) (hFeas : satisfiesFloorProp b floor) :
    ¬ strictlyDominatesProp a b := by
  intro hDom
  exact hSub (dominance_preserves_floor a b floor hFeas hDom)

/--
Theorem 5: Primal & Dual Scalarized Optimality Soundness.
- Primal problem: minimize `cost` subject to `ability >= targetAbility`.
- Dual problem: maximize `ability` subject to `cost <= budget` and `ability >= floor`.
If `a ≻ b`, then `a` is feasible for every primal/dual problem where `b` is feasible,
and strictly improves at least one objective.
-/
theorem primal_dual_dominance_improvement (a b : Model) (targetAbility budget : Int)
    (hDom : strictlyDominatesProp a b)
    (hPrimalB : targetAbility ≤ b.ability)
    (hDualB : b.cost ≤ budget) :
    targetAbility ≤ a.ability ∧ a.cost ≤ budget ∧ (a.cost < b.cost ∨ b.ability < a.ability) := by
  unfold strictlyDominatesProp at hDom
  omega

/--
Formula 5: Upper Convex Hull (Supported vs. Unsupported Pareto Frontier).
Given three frontier models sorted by strictly increasing cost (`p1.cost < p2.cost < p3.cost`),
`p2` lies in a non-convex (concave) dent iff the marginal ROI slope from `p1` to `p2`
is less than or equal to the marginal ROI slope from `p2` to `p3`:
  `(p2.ability - p1.ability) / (p2.cost - p1.cost) <= (p3.ability - p2.ability) / (p3.cost - p2.cost)`
Cross-multiplying by positive cost deltas `(p3.cost - p2.cost) > 0` and `(p2.cost - p1.cost) > 0`
yields an exact division-free predicate.
-/
def isConcaveDentProp (p1 p2 p3 : Model) : Prop :=
  (p2.ability - p1.ability) * (p3.cost - p2.cost) ≤ (p3.ability - p2.ability) * (p2.cost - p1.cost)

def isStrictConcaveDentProp (p1 p2 p3 : Model) : Prop :=
  (p2.ability - p1.ability) * (p3.cost - p2.cost) < (p3.ability - p2.ability) * (p2.cost - p1.cost)

def isConcaveDent (p1 p2 p3 : Model) : Bool :=
  decide ((p2.ability - p1.ability) * (p3.cost - p2.cost) ≤ (p3.ability - p2.ability) * (p2.cost - p1.cost))

/--
Theorem 6a (Router Blend Budget Identity):
For any three models `p1, p2, p3`, routing weight `(p3.cost - p2.cost)` to `p1`
and weight `(p2.cost - p1.cost)` to `p3` (over total weight `p3.cost - p1.cost`)
yields an expected cost identically equal to `p2.cost`.
-/
theorem router_blend_cost_identity (c1 c2 c3 : Int) :
    (c3 - c2) * c1 + (c2 - c1) * c3 = (c3 - c1) * c2 := by
  have h1 : (c3 - c2) * c1 = c3 * c1 - c2 * c1 := Int.sub_mul c3 c2 c1
  have h2 : (c2 - c1) * c3 = c2 * c3 - c1 * c3 := Int.sub_mul c2 c1 c3
  have h3 : (c3 - c1) * c2 = c3 * c2 - c1 * c2 := Int.sub_mul c3 c1 c2
  have h4 : c2 * c3 = c3 * c2 := Int.mul_comm c2 c3
  have h5 : c1 * c3 = c3 * c1 := Int.mul_comm c1 c3
  have h6 : c1 * c2 = c2 * c1 := Int.mul_comm c1 c2
  omega

/--
Key Algebraic Identity connecting slope cross-multiplication to router blend ability:
`(a3 - a2) * (c2 - c1) - (a2 - a1) * (c3 - c2) = ((c3 - c2) * a1 + (c2 - c1) * a3) - (c3 - c1) * a2`
-/
theorem slope_diff_eq_router_surplus (a1 a2 a3 c1 c2 c3 : Int) :
    (a3 - a2) * (c2 - c1) - (a2 - a1) * (c3 - c2) =
    ((c3 - c2) * a1 + (c2 - c1) * a3) - (c3 - c1) * a2 := by
  have h1 : (a3 - a2) * (c2 - c1) = a3 * (c2 - c1) - a2 * (c2 - c1) := Int.sub_mul a3 a2 (c2 - c1)
  have h2 : (a2 - a1) * (c3 - c2) = a2 * (c3 - c2) - a1 * (c3 - c2) := Int.sub_mul a2 a1 (c3 - c2)
  have h3 : a2 * (c2 - c1) + a2 * (c3 - c2) = a2 * (c3 - c1) := by
    rw [← Int.mul_add]
    have hc : (c2 - c1) + (c3 - c2) = c3 - c1 := by omega
    rw [hc]
  have h4 : a3 * (c2 - c1) = (c2 - c1) * a3 := Int.mul_comm a3 (c2 - c1)
  have h5 : a1 * (c3 - c2) = (c3 - c2) * a1 := Int.mul_comm a1 (c3 - c2)
  have h6 : a2 * (c3 - c1) = (c3 - c1) * a2 := Int.mul_comm a2 (c3 - c1)
  omega

/--
Theorem 6b (Router Blend Strictly Dominates Concave Dent):
When `p2` lies in a strict concave dent (`isStrictConcaveDentProp p1 p2 p3`),
the probabilistic router blend of `p1` and `p3` at `p2`'s exact cost achieves
strictly greater expected ability than `p2`:
  `(p3.cost - p1.cost) * p2.ability < (p3.cost - p2.cost) * p1.ability + (p2.cost - p1.cost) * p3.ability`
-/
theorem router_blend_strictly_beats_dent (p1 p2 p3 : Model) :
    isStrictConcaveDentProp p1 p2 p3 ↔
    (p3.cost - p1.cost) * p2.ability <
      (p3.cost - p2.cost) * p1.ability + (p2.cost - p1.cost) * p3.ability := by
  unfold isStrictConcaveDentProp
  have hId := slope_diff_eq_router_surplus p1.ability p2.ability p3.ability p1.cost p2.cost p3.cost
  omega

/--
Theorem 7 (Dent ROI Inflation Theorem):
If `p2` is in a strict concave dent between `p1` and `p3`, then computing the marginal ROI
of `p3` relative to the unsupported vertex `p2` (`(a3 - a2) / (c3 - c2)`) strictly overstates
the true Upper Convex Hull marginal ROI relative to the supported vertex `p1` (`(a3 - a1) / (c3 - c1)`):
  `(a3 - a1) * (c3 - c2) < (a3 - a2) * (c3 - c1)`
This proves that supported convex hull vertices MUST compute their hull marginal ROI against
the preceding `FRONTIER_SUPPORTED` vertex, not against an intervening `FRONTIER_UNSUPPORTED` dent.
-/
theorem dent_inflates_marginal_roi (p1 p2 p3 : Model)
    (hDent : isStrictConcaveDentProp p1 p2 p3) :
    (p3.ability - p1.ability) * (p3.cost - p2.cost) <
      (p3.ability - p2.ability) * (p3.cost - p1.cost) := by
  unfold isStrictConcaveDentProp at hDent
  have hSplit1 : (p3.ability - p1.ability) * (p3.cost - p2.cost) =
      (p3.ability - p2.ability) * (p3.cost - p2.cost) + (p2.ability - p1.ability) * (p3.cost - p2.cost) := by
    have ha : p3.ability - p1.ability = (p3.ability - p2.ability) + (p2.ability - p1.ability) := by omega
    rw [ha, Int.add_mul]
  have hSplit2 : (p3.ability - p2.ability) * (p3.cost - p1.cost) =
      (p3.ability - p2.ability) * (p3.cost - p2.cost) + (p3.ability - p2.ability) * (p2.cost - p1.cost) := by
    have hc : p3.cost - p1.cost = (p3.cost - p2.cost) + (p2.cost - p1.cost) := by omega
    rw [hc, Int.mul_add]
  omega

end ParetoOptimization

open ParetoOptimization

def modelToJson (m : Model) (floor : Int) (status : String) : Lean.Json :=
  Lean.Json.mkObj [
    ("id", Lean.toJson m.id),
    ("cost_scaled", Lean.toJson m.cost),
    ("ability_scaled", Lean.toJson m.ability),
    ("satisfies_floor", Lean.toJson (satisfiesFloor m floor)),
    ("status", Lean.toJson status)
  ]

def main (args : List String) : IO Unit := do
  -- Reference scaled test cases (cost in $0.0001/M units, ability in 0.01 pt units)
  let floor : Int := 6730
  let glmFlash   : Model := { id := "glm-5.3-flash",       cost := 150,   ability := 7423 }
  let haiku55    : Model := { id := "claude-haiku-5.5",    cost := 2000,  ability := 7636 }
  let luna6      : Model := { id := "gpt-6-luna",          cost := 2000,  ability := 7307 }
  let mimoPro    : Model := { id := "mimo-v2.6-pro",       cost := 5475,  ability := 8265 }
  let grok47     : Model := { id := "grok-4.7",            cost := 30000, ability := 8563 }
  let sol61      : Model := { id := "gpt-6.1-sol",         cost := 40000, ability := 8607 }
  let sonnet55   : Model := { id := "claude-sonnet-5.5",   cost := 40000, ability := 8872 }
  let argonLow   : Model := { id := "gemini-4-argon-low",  cost := 80000, ability := 7618 }
  let argonMed   : Model := { id := "gemini-4-argon-med",  cost := 80000, ability := 8518 }
  let argonHigh  : Model := { id := "gemini-4-argon-high", cost := 80000, ability := 9435 }
  let compact8b  : Model := { id := "compact-compact-8b",  cost := 875,   ability := 5215 }

  let payload := Lean.Json.mkObj [
    ("theorems_verified", Lean.toJson [
      "blendedCost_monotone",
      "clampElo_bounds",
      "strictlyDominates_irrefl",
      "strictlyDominates_asymm",
      "strictlyDominates_trans",
      "dominance_preserves_floor",
      "subfloor_cannot_dominate_feasible",
      "primal_dual_dominance_improvement",
      "router_blend_cost_identity",
      "router_blend_strictly_beats_dent",
      "dent_inflates_marginal_roi"
    ]),
    ("checks", Lean.Json.mkObj [
      ("sonnet_dominates_sol", Lean.toJson (strictlyDominates sonnet55 sol61)),
      ("argon_high_dominates_med", Lean.toJson (strictlyDominates argonHigh argonMed)),
      ("argon_high_dominates_low", Lean.toJson (strictlyDominates argonHigh argonLow)),
      ("glm_flash_dominates_luna", Lean.toJson (strictlyDominates glmFlash luna6)),
      ("haiku_is_concave_dent", Lean.toJson (isConcaveDent glmFlash haiku55 mimoPro)),
      ("grok47_is_concave_dent", Lean.toJson (isConcaveDent mimoPro grok47 sonnet55)),
      ("sol_would_be_concave_dent_under_argon", Lean.toJson (isConcaveDent mimoPro sol61 argonHigh)),
      ("sonnet_survives_argon_hull", Lean.toJson (!isConcaveDent mimoPro sonnet55 argonHigh)),
      ("compact8b_satisfies_floor", Lean.toJson (satisfiesFloor compact8b floor))
    ])
  ]
  let outPath := args.headD "cases.json"
  IO.FS.writeFile outPath (payload.pretty ++ "\n")
