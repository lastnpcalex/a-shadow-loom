# Documentation: agent map

| Guide or folder | Use it for |
| --- | --- |
| [development.md](development.md) | Required suites, proofs, acceptance and enduring invariants |
| [TEST_COVERAGE_AUDIT.md](TEST_COVERAGE_AUDIT.md) | Audited test boundaries and gaps for stop/resume, mobile, picker, goals and startup |
| [frontend.md](frontend.md) | Frontend ownership, script order and event tracing |
| [architecture/](architecture/AGENTS.md) | System model and run/branch invariants |
| [operations/](operations/AGENTS.md) | Installation, administration, provider operations and acceptance |
| [features/](features/AGENTS.md) | Maintained feature and subsystem guides |
| [agents/](agents/AGENTS.md) | Shared agent contract and Backstage role instructions |
| [archive/](archive/AGENTS.md) | Historical plans, reviews, bug reports and acceptance records |

[README](../README.md) owns setup and shipped behavior. [Root index](../INDEX.md)
owns navigation. Historical plans are isolated under `archive/`; they are not
authority to change behavior or claim completed work. Bundled runtime agent
instructions live under `agents/` and are loaded explicitly by the backend.
