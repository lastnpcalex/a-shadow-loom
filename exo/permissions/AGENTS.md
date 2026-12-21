# permissions: agent map

Permission policy, normalization, rules and command recognition. Read [the backend map](../AGENTS.md) and the relevant
entries below before editing. Root [development checks](../../docs/development.md)
and [workspace rules](../../AGENTS.md) apply.

| File | Responsibility |
| --- | --- |
| [permission_commands.py](permission_commands.py) | Literal command/PowerShell templates; preserves argument and wrapper boundaries without evaluating scripts |
| [permission_policy.py](permission_policy.py) | Authoritative bridged-permission algebra and structural normalization; Lean-conformant decisions |
| [permission_risk.py](permission_risk.py) | Bounded explicit destructive-operation recognition for opt-in Trust/review; not arbitrary program safety analysis |
| [destructive_targets.py](destructive_targets.py) | Pure resolver of the concrete paths a recognised destructive shell command would delete (cd chains, variables, git discards); reports what it cannot bound as unresolved |
| [shell_policy.py](shell_policy.py) | Pure shell, git and Goose permission recognition: destructive command/git patterns, unbounded scans and Goose auto-allow; never imports `server` or reads state |
| [permission_rules.py](permission_rules.py) | Session-local workspace/branch-descendant/action templates; preview, matching, and revocation |
| [acp_permissions.py](acp_permissions.py) | Per-run ACP tool identity/raw-input join; Goose ACP permission normalization, never display-title inference |
| [cc_hook.py](cc_hook.py) | Claude Code hook intake: normalizes a hook request, routes it to the UI, waits for the answer, then resolves or broadcasts it. Registries, routers and websocket state are injected by Main |
| [bridge.py](bridge.py) | Permission bridge state, scope recovery, first-response resolution, lifecycle resolution and socket replay; registries, routers and websockets are passed in, never imported from `server` |

Policy changes require the pinned permission_policy proof and its conformance tests.
Do not infer arbitrary program safety from bounded command recognition.

Validation: `C:\Python314\python.exe tools/check.py test --suite permissions`.
Run commands from the repository root. Tests use isolated state; never control
the active Main/Admin processes. Resource paths come from `exo.paths.ROOT`;
moving a module must not move configuration, databases or provider state.
