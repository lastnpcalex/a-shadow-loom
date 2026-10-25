# Search Space: agent map

`policy.py` controls disclosure/routing, `index.py` owns the external index, and `operator.py` owns scoped retrieval. Read [the feature guide](../docs/features/SEARCH_SPACE.md) and the files relevant to the change. Cloud/local/sensitive routing is explicit. Modeled changes require `tools/check.py formal search_space` plus the search suite and production conformance tests.

Read [root rules](../AGENTS.md) and [development checks](../docs/development.md).
