# Workspace-owned EXO extensions

EXO can manage local services without adding a bespoke card or lifecycle route
to the EXO repository. The admin dashboard's **Extensions** tab stores a
reference to a manifest; the manifest and implementation remain in the Git
workspace that owns them.

The external registry defaults to:

- Windows: `%LOCALAPPDATA%\A Shadow Loom\extensions`
- Linux: `$XDG_STATE_HOME/a-shadow-loom/extensions`
- Override: `EXO_STATE_DIR`

No manifest, command, log, PID record, or extension checkout is copied into the
EXO Git tree.

## Manifest

```json
{
  "schema_version": 1,
  "id": "example.service",
  "name": "Example Service",
  "kind": "service",
  "workspace_root": ".",
  "cwd": ".",
  "start": {"command": ["python", "server.py", "--host", "0.0.0.0", "--port", "8122"]},
  "dashboard": {
    "url": "http://127.0.0.1:8123/",
    "label": "Open Dashboard",
    "command": ["python", "dashboard.py", "--host", "0.0.0.0", "--port", "8123"],
    "cwd": "."
  },
  "health": {"url": "http://127.0.0.1:8122/health"},
  "update": {"command": ["git", "pull", "--ff-only"]},
  "environment": {"EXAMPLE_MODE": "production"}
}
```

Paths are resolved relative to the manifest. `cwd` (and optional `dashboard.cwd`)
must remain inside `workspace_root`. Commands must be argument arrays, not shell
strings. Health and dashboard URLs are restricted to loopback HTTP(S), preventing
the admin endpoint from becoming an arbitrary network probe.

If `dashboard` is declared, the **Extensions** board renders a direct link to
`dashboard.url` (rewriting loopback hostnames to the browser's hostname so links
work over Tailscale/LAN). If `dashboard.command` is omitted, the link points to
the UI served by `start.command`; if `dashboard.command` is provided, EXO tracks
a separate verified dashboard process identity (`start-dashboard` /
`stop-dashboard`), useful for `kind: "mcp"` extensions whose MCP server runs on
demand over stdio while their companion dashboard runs as an HTTP server.

### Listener binding and tailnet access

`health.url` and `dashboard.url` describe local probe/link addresses. They do not
set the web server's bind address. To serve a dashboard directly over Tailscale
or LAN, configure its listener to bind to `0.0.0.0` or another reachable interface
with a working local probe. Keep the manifest URLs on loopback. The example
assumes the scripts support `--host` and `--port`; use the actual application's
supported arguments, environment variables, or configuration instead. The main
service and separate dashboard in this example use distinct ports.

A listener bound only to `127.0.0.1` or `::1` accepts local connections only.
Rewriting its link to the browser's hostname does not make it remotely reachable.
EXO links directly to the extension and does not proxy its traffic or configure
its listeners, firewall rules, authentication, or Tailscale Serve. A successful
local health check proves local responsiveness, not tailnet access. Verify remote
access from another device before reporting it as tested. Wildcard binding also
listens on other host interfaces; retain the application's intended access controls.

Start, Stop, Start/Stop Dashboard, Update, and Unregister are explicit user
actions. EXO persists the PID and process creation time outside the repo, so an
admin reload cannot mistake PID reuse for the registered process. Stop terminates
the verified process tree; Update and Unregister are refused while either the
main process or the dashboard process is running.

### MCP attachment

A registered `kind: "mcp"` extension can explicitly attach a loopback Streamable
HTTP endpoint to ordinary Loom agent sessions by adding this manifest block:

```json
"mcp": {
  "name": "example-mcp",
  "url": "http://127.0.0.1:8122/mcp",
  "attach": true
}
```

Claude Code (including its local, Dream, Umans, and OpenRouter routes), Codex,
Antigravity, and Goose ACP receive the endpoint in their native launch/session
configuration. Weave's OODA prose path has no native MCP tool surface.
Backstage, operator, and tool-free preparation surfaces do not receive
these ordinary-session attachments. Native user/global MCP settings still follow
each harness's own rules; this attachment mechanism does not remove them.

Attachment defaults to false. Names must be unique and cannot replace built-in
Loom servers. Invalid registrations and duplicate MCP names are skipped with a
server log warning. URLs cannot contain credentials, query parameters, or
fragments; keep authentication in the owning extension's local relay. The MCP
URL's port is included in the extension's port claims.

Registration approves a digest of the MCP launch configuration, environment,
and operator profile (including instruction contents). Changes to those inputs
leave the MCP detached until the user registers the same manifest again in
Admin. Existing sessions may retain their loaded tools. Unregistration removes
future attachments. HTTP attachment does not start a service; start it
separately in Admin.

### Per-session stdio MCPs and operator profiles

A stdio extension launches once per native session and needs no long-running
`start.command`. For example:

```json
"mcp": {
  "name": "example-mcp",
  "transport": "stdio",
  "command": ["{python}", "-m", "example_mcp"],
  "cwd": ".",
  "environment": {"PYTHONPATH": "{workspace_root}"},
  "attach": true,
  "scope": ["ordinary"]
}
```

`{python}`, `{workspace_root}`, and `{cwd}` expand in command arguments and
environment values. `mcp.cwd` must stay inside the extension workspace. A small
stdio launcher preserves that directory, argument boundaries, standard streams,
and exit status across Claude Code, Codex, Antigravity, and Goose ACP.

Loom injects per-session conversation and server identity after extension
environment values. Manifests cannot set `LOOM_*` variables. This lets a stdio
extension request approval through the existing permission bridge without a
shared server guessing which conversation owns a request.

`mcp.scope` defaults to `["ordinary"]`. An extension may instead declare
`["operator"]` and an `operator` object containing only `label`, an instruction
file path inside the workspace, and `providers`. Supported operator providers
are `claude`, `codex`, `gemini`, and `umans`; Goose has no operator lockdown port.
These fields select instructions and routes. Core code retains tool restrictions
and sandbox policy. A manifest cannot grant tool auto-approval or write access.
Each profile's MCP and instructions attach only to providers in its own list.
MCP names must remain unique across operator profiles, even with disjoint
provider lists; ambiguous names are skipped by both the guard and the adapters.
The instruction file is optional for every supported provider. An instructionless
profile clears a role file only when Loom previously wrote it and its contents
are unchanged. Other existing or edited role files are preserved and a conflicting
launch is refused; use a dedicated operator workspace. An identical unmarked
legacy role can be reused without claiming ownership of the file.
Without an approved profile covering the selected provider, operator creation
and generation fail before launching it. The stored `nrol_operator` column and
legacy request key remain compatible; the UI and new API name are `operator_mode`.

### Migrating the former built-in integrations

Optional standalone operator packages keep their own MCP,
engine adapter, instructions, tests, and synthetic fixtures outside core. Copy it
to its owning workspace and register its manifest there. Existing engine and
activity paths stay unchanged. Old operator conversations retain their identity
and require an approved extension profile before their next launch.

For ComfyUI, copy [the service template](../../extensions/comfyui/exo-extension.template.json)
into the ComfyUI workspace and register that manifest. Core no longer owns its
start/stop, dependency repair, status, or dashboard routes. Registry Stop acts
only on verified processes it launched; it does not adopt or sweep a ComfyUI
process started by the former controller. Stop an old process through its owner
before starting the registered service. GPU sharing remains an operator decision.

### Bundled example extensions

Reference extensions shipped under `extensions/*/exo-extension.json` (such as
[Pareto Frontier & Router Explorer](../../extensions/pareto-frontier/README.md),
`exo.pareto-frontier`) appear automatically in Admin's **Bundled example extensions**
card. Toggling an example **On** registers its manifest and starts its service;
toggling it **Off** stops any running processes and records the extension id in the
registry's `disabled` list so integrations (such as `★ Pareto` and
`/api/model-benchmarks`) deactivate cleanly without erasing user registrations or
manifest configuration.

## Port verification

Health and dashboard URL ports (including HTTP/HTTPS defaults) are inferred.
Declare listeners absent from those URLs using `"ports": [8123]` inside `start`
or `dashboard`. All declarations are TCP ports, conservatively treated as claims
on the entire local port across IPv4 and IPv6. Stopped extensions retain claims.
Separate main and dashboard processes must use separate ports.

Registration and listing include `port_verification` and the Admin card displays
conflicts. Start and Start Dashboard recheck the relevant ports before launch
and refuse conflicts with other registered extensions or unrelated processes.
An already running verified process tree may own its declared listener; an HTTP
response alone never proves port ownership. Registration retains conflicting
manifests for diagnosis rather than launching or stopping anything.

All harnesses using `loom-agent-control` can call `inspect_extension_ports`, with
an optional array of up to 128 candidate ports. The default is 8100–8131 plus
registered ports. It returns bind states, extension/component claims, registry
errors, and `available_ports` excluding claimed ports. Availability is a snapshot,
not a reservation; launch can still race another process. Missing/invalid
registered manifests prevent a complete verification and suppress suggestions.
Services must still handle bind failures themselves. Undeclared listeners
cannot be inferred from arbitrary command arguments.

## Integration boundary and discovery

The registry manages service processes; only explicit `mcp.attach: true` opts a
registered endpoint into ordinary CLI agent sessions. Keep application
UI, document workflows, and setup logic in the owning workspace, on its own
service origin. Companion files such as `exo.portal.json` are not loaded by EXO.

Inspect the running instance's `/docs` and `/openapi.json` before integrating.
Existing conversation APIs and `/api/conversations/{conv_id}/agent-runs` provide
conversation and durable-agent workflows; these are not an extension-scoped
authorization boundary. An integration must explicitly implement its permitted
models, workspace scope, permissions, cancellation, and result handling. Do not
introduce a separate in-host task runner or edit the EXO checkout as an implicit
part of an extension task; host changes require their own user-authorized scope.
