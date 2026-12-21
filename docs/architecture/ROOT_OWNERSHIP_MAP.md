# Main and Admin ownership map

Research date: 2026-10-27. This maps the live root servers before extraction;
tables below retain that pre-extraction baseline. Implemented extractions and
their current owners are tracked in the scope ledger's R4 section.
Use with [scope ledger](REFACTOR_SCOPE_LEDGER.md) and
[initial research](REFACTOR_RESEARCH.md).

Current application-task state is owned by `exo.runtime.background_tasks`.
Existing cron persistence/execution is owned by `exo.runtime.cron`, with HTTP
adapters in `exo.web.cron_routes`. Main composes these dependencies; none imports
Main. The baseline tables below intentionally retain the original names/ranges.

## Inventory boundary

AST enumeration assigned every top-level function, async function and class to
exactly one disjoint region: 400 definitions in 14,692 Main lines and 140 in
3,653 Admin lines. The script asserted coverage count equals one per definition.
It found 177 Main route decorators and 77 Admin route decorators, including one
WebSocket route per server. Nested helpers/methods, imported definitions and
module-level effects are not separate definitions in those totals. This is
complete structural enumeration, not a claim that every function body was
behaviorally audited.

The inspected live-file SHA-256 values were:

```text
server.py        e9461deed2780b167d78c89d4ced8f35bc4a026edc93f02e65f9aff8ab37f4f8
admin_server.py  7ec4d70d6318e58a21217e1055595b3a47b31a71456f15ab0ddda20219d4481d
```

These identify live bytes, including pre-existing Main edits. They are not a
claim that the files equal Git HEAD. Recompute ranges after implementation.

## Main: every region and intended owner

`web` means HTTP translation; it calls a subsystem service rather than owning
its state. Proposed names express responsibilities, not a requirement to make
one module for every row.

| Live lines | Definitions | Responsibility | Intended owner |
| --- | ---: | --- | --- |
| 1-306 | 5 | Imports, prompt helpers, workspace/instance constants | Root composition; prompt text in `exo.workspace`/`exo.roleplay` |
| 307-800 | 9 | Child target, inheritance, events, launch and teardown | `exo.runtime.child_runtime`, using existing supervisor/access/context services |
| 801-1207 | 14 | Lifespan, background tasks, orphan/draft cleanup | Application runtime composed at root; explicit startup/shutdown ordering |
| 1208-1478 | 22 | Cron store, validation, execution and scheduler | Cron service plus repository; injected task owner and unchanged DB path |
| 1479-1715 | 7 | App/auth installation, operational and Admin endpoints | Root app composition; operational router with explicit relay authority |
| 1716-2176 | 17 | Child context/control, private release, run diagnostics | Child/control router calling runtime and disclosure services |
| 2177-2232 | 6 | Cron HTTP | Cron router calling its service |
| 2233-2988 | 31 | Permission rules, normalization, shell parsing | `exo.permissions` services; keep transport waiters in permission runtime |
| 2989-3090 | 4 | Generation snapshot/cursor updates and input parsing | Stream-state service; attachment parsing in workspace helpers |
| 3091-3250 | 8 | Static/Canvas rendering and serving | Canvas router using existing workspace/presentation helpers |
| 3251-3439 | 10 | Health, service status and Bluesky proxy/token routes | Status/proxy routers; separate transport and credential ownership |
| 3440-3832 | 21 | Local/all-engine discovery, caches and model tuning | Discovery service and core model settings; no policy in rendering |
| 3833-4007 | 17 | Character/persona/lore CRUD | Resource router with existing workspace loader dependencies |
| 4008-4261 | 20 | Conversation listing, history and Search Space | Conversation reader and search routers; preserve search scope authority |
| 4262-4771 | 10 | Conversation creation/settings, goals, Weave state | Conversation and goal services; roleplay settings delegated to existing owners |
| 4772-5055 | 23 | Bookmarks, pins, notifications and state cards | Dedicated resource routers over scoped repository operations |
| 5056-5342 | 11 | Tree, branch edits and exact page/thread cursors | Conversation topology service; database CAS remains authoritative |
| 5343-5746 | 6 | Send admission, queue controls and regeneration | Submission service, separate from HTTP and socket transport |
| 5747-5968 | 10 | Redescribe, fork, import/export | Attachment/conversation transfer services; preserve legacy formats |
| 5969-6178 | 11 | Uploads, config, secrets, usage/provisioning | Separate upload, settings and usage routers; keep secret projections distinct |
| 6179-6797 | 26 | Catalog overlays, native discovery and picker refresh | Discovery/cache owner, pure picker projection, model routes |
| 6798-7107 | 9 | Directory/project browsing, chat items and files | Workspace/presentation routers; existing access and containment checks |
| 7108-7595 | 4 | Permission intake/wait and tool telemetry HTTP | Permission runtime; HTTP wrapper does not decide policy separately |
| 7596-7835 | 9 | Skills, modules and native diagnostics | Workspace capability services and diagnostic routers |
| 7836-8373 | 17 | Run events, stop, pending permissions and stream probes | Run registry/control plus existing event router |
| 8374-8528 | 1 | Snapshot/Canvas preparation and final reporting | Workspace turn-preparation service with explicit cancellation ownership |
| 8529-8797 | 7 | Subscription checks, active projections and socket admission | Socket transport, delegating exact run authority to runtime/topology |
| 8798-9472 | 12 | Drafts, leases, admission and queue dispatch | Generation service consuming existing coordination decisions/repositories |
| 9473-9922 | 2 | Socket commands and queue polling | Transport dispatcher and scheduler; no duplicate admission authority |
| 9923-10474 | 17 | Failure text, result reconciliation and compaction | Result persistence and existing context/recovery services |
| 10475-10966 | 21 | Route/operator checks, attestation and turn dispatch | Registry/access/context services; dispatcher composes them |
| 10967-12722 | 1 | Claude-family turn orchestration | Turn service calling Claude/Codex/AGY adapters; split by operation first |
| 12723-12954 | 6 | Handoff, replay and Goose attachment helpers | Existing context owner plus shared attachment materialization |
| 12955-13665 | 1 | Goose turn orchestration | Same turn/result contract, ACP transport remains in adapter |
| 13666-13824 | 3 | Local/Umans routing and supported Dream completion | Turn dispatch and appropriate adapters; retired modes stay retired |
| 13825-14281 | 1 | OODA turn orchestration | `exo.roleplay`, using shared persistence/event interfaces |
| 14282-14692 | 1 | Weave turn orchestration and launch entry | `exo.roleplay` turn service; root remains launch entry |

## Admin: every region and intended owner

| Live lines | Definitions | Responsibility | Intended owner |
| --- | ---: | --- | --- |
| 1-195 | 6 | Config, instance registry, relay, app construction | Root composition and instance-aware admin runtime |
| 196-588 | 15 | Process discovery/identity, verified stop and locks | Admin process supervisor; preserve PID/create-time and test-host guards |
| 589-689 | 2 | CORS/auth installation and instance health | App composition plus status service; preserve middleware order |
| 690-935 | 9 | OAuth and machine/model status | OAuth service owns login process; status routes are projections |
| 936-1156 | 6 | Llama config, executable/template resolution and spawn | Sidecar launch planning with injected checkout root/config/process launcher |
| 1157-1247 | 4 | Classroom services integration | Dedicated external-service controller; unchanged feature gates |
| 1248-1353 | 5 | Llama lifecycle endpoints | Router calling verified sidecar supervisor |
| 1354-2064 | 22 | Supported Dream lifecycle, idle watcher and memory | Dream sidecar supervisor plus read-only memory collector |
| 2065-2322 | 4 | Disk/PowerShell/system diagnostics | Diagnostic service with explicit bounded process runner |
| 2323-2508 | 7 | Terminal WebSocket and ttyd lifecycle | Terminal service preserving listener/auth settings and process identity |
| 2509-2566 | 4 | Extension registry and lifecycle actions | Generic extension router over existing `ExtensionRegistry` |
| 2567-2665 | 7 | Named instance definitions and port claims | Instance service; existing registry stays canonical |
| 2666-2690 | 2 | Dashboard and static assets | Root/static router with stable resource root |
| 2691-2739 | 2 | Database selection | Instance configuration service; no live database copy |
| 2740-2814 | 5 | Status, acceptance and generation relay | Read-only projections/relay; acceptance identity preserved |
| 2815-2953 | 7 | Usage proxies | Usage router with injected instance-aware HTTP transport |
| 2954-3177 | 10 | Appearance/machine/OpenRouter settings | Settings routers with Main-owned validation and correct target authority |
| 3178-3281 | 8 | Supervision, permissions and child controls | Supervision relay; human approval remains independently authorized |
| 3282-3330 | 4 | Generation and cron relay | Thin routers over the same instance transport |
| 3331-3378 | 4 | HTTP GET/POST/PUT/DELETE relay helpers | Shared relay service; distinguish read retry from uncertain mutation |
| 3379-3516 | 5 | Instance start/stop/restart/shutdown actions | Verified instance supervisor; root never restarts itself in tests |
| 3517-3653 | 2 | Admin restart and server entry | Root lifecycle handoff and server reference; tested in isolated subprocesses |

## Mutable state must travel with its owner

| Current Main state | Binding/lifetime | Proposed single owner and migration check |
| --- | --- | --- |
| `_active_generations`, `_gen_seq`, active provider maps, admission/dispatch locks | Process/application runtime | Generation registry. One lookup path for HTTP, WS, stop and queue; no copied dictionaries or locks. |
| `_generation_snapshots`, `_recent_generations`, `_stream_state` | Exact run plus bounded recent history | Stream-state/result service; preserve sequence and terminal reconciliation. |
| `_active_websockets`, `_event_router`, `_event_sequencer` | Application and connection/run subscription | Event service. A conversation socket never grants content access alone. |
| `_pending_hook_permissions`, `_auto_approve_permissions`, `_permission_rules` | Exact request/scope or session grant | Permission runtime with explicit waiter cleanup; normalization and pure policy remain separate. |
| `_agent_supervisor`, `_child_control_locks` | Application and durable child run | Child runtime uses existing supervisor; locks serialize release/resume/cancel. |
| `_background_tasks`, scheduler task handles, `_shutdown_requested`, `_server_ref` | Application/process lifespan | One app runtime. Shutdown closes admission, stops schedulers, drains children/tasks, then closes DB. |
| Cron DB path, `_cron_running` | Existing cwd-backed DB and process job exclusion | Cron service. Inject current path and task registrar; do not relocate storage accidentally. |
| Model caches, `CC_MODELS`, refresh lock and Dream probe | Application/cache refresh | Discovery/picker service. Define rebinds, revisions and loop ownership before moving consumers. |
| `_search_index`, casual workspace root, instance identity | Instance/repository policy | Existing search/instance services, passed explicitly to routers. |
| `_dream_shim_proc` | Owned sidecar process | Supported Dream supervisor; preserve authorized launch and exit observation. |

| Current Admin state | Proposed single owner and migration check |
| --- | --- |
| `INSTANCES`, `ADMIN_PORT`, config reload | Instance registry/config service. Snapshot target identity per action; ports and DB paths retain meaning. |
| `_child_procs`, lifecycle locks and exit deadlines | Process supervisor; all actions use exact process identity and retain failures. |
| `_server_ref`, Admin restart flags/helper | Root/app lifecycle. Helper acknowledgement and actual exit remain separate. |
| `_auth_login_proc` | OAuth service; process/pipe ownership and completion cannot be spread across routes. |
| `_extension_registry`, per-extension locks | Existing extension service plus one action serializer. |
| Dream starting/activity/idle-watch state | Dream supervisor; no duplicate idle watchers after reload. |
| CORS ContextVar, allowed ports, ttyd settings | Auth/app composition and terminal service; preserve security configuration rather than recalculate from labels. |
| Machine-settings lock, supervision schemes, classroom lock | Corresponding settings/relay/controller services; explicit lifespan and retry policy. |

## Existing coupling and extraction constraints

- `server.py:910` starts DB/cron, reaps old providers, cleans drafts, restores
  permissions, schedules model refresh and creates the child supervisor. Its
  teardown closes admission before drains and DB close. These dependencies
  are behavioral, not arbitrary source order.
- `admin_server.py:102` reads instance registration during import; `:157`
  invokes initial Main DB-path loading; Main installs its app/auth at `:1511`.
  An app factory is a possible composition tool, but it does not isolate state
  if repositories, config, locks or process maps remain module singletons.
- AST scanning `exo/` found two imports back into Main in
  `exo/context/context_preparation.py:155` and `:266`; no imports back into
  Admin were found there. Resolve teardown/provider dependencies explicitly.
- Imported provider modules already own transport behavior. Do not copy those
  implementations into new routers or make them fetch root-server globals.
- Root-relative resources use `exo.paths.ROOT`; existing cwd-relative cron and
  instance storage retain their current meanings until an explicit migration.
  Moving `Path(__file__).parent` code without changing its dependency breaks
  templates, config, binaries and static assets.
- Authentication, relay authorization, route order, error/status bodies and
  native MCP entry points are compatibility surfaces. Preserve them when
  mounting extracted routers; do not broadly expose existing agent-only APIs.
- Before moving a state family, identify consumers and patch targets. The
  initial research counted 82 test files patching recognizable root symbols;
  aliases/dynamic patches require additional inspection per extraction.

## Migration gates

1. Preserve/reproduce user workflows and source boundaries before extraction.
   Keep narrow verified repairs independent of structural moves.
2. Begin with bounded routers/read/format services: Main character/persona/lore
   resource HTTP and Admin read-only usage/status relay are candidates. Supply
   loader/repository/transport dependencies, preserve auth and resource paths,
   and demonstrate real HTTP contracts with isolated fixtures.
3. Give mutable runtime families explicit owners and application lifespans.
   Migrate all callers/patch targets together; do not alias old mutable globals
   to conceal two owners. Shared test fixtures must instantiate those owners.
4. Move turn stages (attachment preparation, context admission, provider call,
   event normalization, result persistence and teardown) behind explicit
   interfaces. Do not first cut the giant turn handler into arbitrary chunks.
5. Move topology/admission/queue/permission/child orchestration with existing
   reducers and formal conformance intact, plus isolated boundary acceptance.
6. Add picker curation over stable discovery/projection services as the single
   new feature. This is a parallel feature dependency, not the measure of
   completion of the system-wide program.

No region is considered complete because a destination name has been chosen.
Each extraction needs migrated state ownership, compatible routes, relevant
behavior/negative controls, appropriate suite/proof/acceptance evidence, and a
focused commit. System-wide failure-rate, latency and physical-device claims
still need the distinct evidence in the scope ledger.
