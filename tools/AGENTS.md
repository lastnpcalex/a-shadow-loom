# Development tools: agent map

`check.py` owns audit, syntax, maintained suites, pinned proofs and acceptance. `permission_preflight.py` and `lifecycle_preflight.py` use isolated state and counted evidence. `adversarial_review.py` provides [isolated code/writing review](../docs/features/ADVERSARIAL_REVIEW.md) with verified input delivery; it is optional model review, not deterministic acceptance. Other scripts are focused probes or asset exporters; read their arguments before running. Never run host lifecycle helpers as tests.

`turn_start_report.py` reads `[GENERATION-TIMING]` records from a Main log
into per-run milestone gaps and medians; it is read-only.

`pytest_diagnostics.py` records case/phase progress and stall stacks for the
maintained test runner. `check.py test` retains reports and streams output;
optional case deadlines stop only that check's owned subprocess tree.

`media_fixture.py --synthetic-only` starts an isolated HTTP fixture for exploratory media-job verification with synthetic providers; it never runs Main/Admin lifecycle or live provider generation. Read its arguments and inspect available ports first.

Read [root rules](../AGENTS.md) and [development checks](../docs/development.md).
