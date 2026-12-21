# Pareto Frontier & Router Explorer (`exo.pareto-frontier`)

Bundled reference **service extension** shipped with EX umbra Omnia.

It demonstrates how a Loom extension lives in its own workspace package with an
`exo-extension.json` manifest, exposes `/health` and a custom ExoLoom dashboard,
integrates cleanly with Main through optional proxied endpoints (`/api/model-benchmarks`),
and carries Lean 4 formal proofs alongside Python conformance tests.

## Quick start (Admin → Extensions)

1. Open **Admin** (`https://127.0.0.1:3002`) → **Extensions**.
2. Under **Bundled example extensions**, flip the **Pareto Frontier & Router Explorer**
   toggle **On** to register `extensions/pareto-frontier/exo-extension.json` and start the service on port `8775`.
3. Click **Open Pareto Explorer** (`http://127.0.0.1:8775/`) to inspect the efficiency frontier, test candidate models, or pull live OpenRouter pricing.
4. Flip the toggle **Off** at any time to stop the service and hide `★ Pareto` / benchmark ranking from Loom's model pickers without touching your saved curation or models.

## Package layout

- `exo-extension.json` — Portable manifest using `{python}` expansion and port `8775` declaration.
- `extension_server.py` — FastAPI service exposing `/`, `/health`, `/api/leaderboard`, `/api/analysis`, `/api/evaluate`, `/api/sync-openrouter`, and `/plots/{dark,paper}.png`.
- `pareto_analyzer.py` — Constrained Pareto dominance + Upper Convex Hull solver (`is_strictly_dominated`, `is_concave_dent`, `ParetoAnalysis`).
- `pareto_plot.py` — Optional matplotlib plot generator (lazy-loaded so API routes run even without `matplotlib`).
- `pareto_models.json` — Model ability and token-cost dataset.
- `formal/` — Lean 4 (`v4.33.1`) proofs (`Main.lean`, 11 verified theorems) and oracle fixture (`cases.json`).
- `tests/test_pareto.py` — Conformance, mathematical invariant, manifest, and FastAPI endpoint tests.

## Using this as an extension template

Copy `extensions/pareto-frontier/` as a starting point for your own Loom extension:
keep `exo-extension.json` inside your project workspace, choose an unused port via
`inspect_extension_ports`, and register your manifest path in **Admin → Extensions**.
