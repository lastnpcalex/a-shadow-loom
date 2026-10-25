# Formal models and runtime checks

`projects.toml` is the maintained inventory used by `tools/check.py formal`.
Each project pins its compiler in `lean-toolchain`. Generated oracles are
reviewed source evidence; checks regenerate into temporary files and compare
exact bytes. Never overwrite an oracle merely to make runtime tests pass.

| Project | Modeled boundary | Runtime evidence |
| --- | --- | --- |
| [permission_policy](permission_policy/README.md) | Bridged permission decisions | `tests/test_permission_policy.py`, payload/enforcement tests |
| [coordination](coordination/README.md) | Run completion, exit, leases, queue/view ordering, recovery | `tests/test_coordination.py`, isolated lifecycle preflight |
| [agent_access](agent_access/README.md) | Child path reservations and disclosure | `tests/test_agent_access.py`, supervisor tests |
| [search_space](search_space/README.md) | Search disclosure and routing policy | `tests/test_search_policy.py`, search/browser tests |
| [portable_context](portable_context/README.md) | Context decision specification | `tests/test_portable_context_spec.py`; specification coverage is distinct from production conformance |

```powershell
C:\Python314\python.exe tools/check.py formal
C:\Python314\python.exe tools/check.py formal permission_policy coordination
```

Warnings fail builds, including unfinished proofs reported by Lean. A proof
establishes properties of its definitions under stated assumptions. Integration,
real browsers, native processes, and model semantics need separate evidence.
See [development checks](../docs/development.md) for the complete workflow.
