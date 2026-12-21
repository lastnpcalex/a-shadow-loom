# Subscription quota monitoring

The admin Quotas tab shows account quota windows. The main UI shows a banner
at 80% and 90% consumed. These are informational warnings: they do not block
generation, switch providers, or infer that a provider will accept a request.
OpenRouter spend remains in its existing budget monitor.

In Main’s Usage panel and Admin’s Quotas tab, each 5-hour bar has five hourly
segments (20% each). Each weekly bar has seven daily segments (about 14.3%
each). The fill shows total usage so far, including partial segments.

OpenRouter's EXO weekly/monthly budgets are admission checks: direct API
requests and Claude Code/Goose launches (including children, resumes, and
preparation) fetch fresh key usage before proceeding. Missing required counters
fail closed. A key's reported spending cap is also checked. These checks do not
reserve spend across concurrent requests or stop a running CLI's later tool
cycles. Use an OpenRouter-managed key limit for a provider-enforced ceiling;
changing EXO budget settings does not modify the key's separate limit.

The budgets are machine-wide, because one API key and one account-wide spend
counter serve every Loom here. Admin writes them to Main and to every other
registered Loom: a running instance through its own config API, a stopped one
into its config file, which it reads at start. Each admission check also re-reads
a config.json that changed since the last load, so a Loom that received the value
only on disk enforces it without a restart. A newly created Loom starts from
Main's saved values, and starting a stopped Loom copies them again. Admin's
OpenRouter tab lists each Loom's saved values, so an instance that somehow still
enforces an older guardrail is reported as drift instead of failing silently.

Codex is queried through `initialize` / `initialized` /
`account/rateLimits/read`, using the host's installed CLI and existing login.
The probe never starts a thread or turn. A Main-owned lock coalesces browser
requests, with independent schedules for each provider. Successful checks are
cached for five minutes. Codex transient failures retry after one minute;
native Claude failures wait five minutes without repolling healthy providers.
Typed throttle failures honor the provider's cooldown, with a five-minute
minimum and exponential backoff up to one hour; a longer cooldown always wins.
The legacy HTTP diagnostics also parse `Retry-After` seconds or HTTP dates.
Native CLIs own their HTTP/auth retry behavior. A successful read resets the
monitor's backoff. Cooldowns are in memory and reset when Main reloads.
Refresh buttons obey those schedules. Codex and AGY probes have 15-second
deadlines; Claude has a 20-second deadline. Processes are cleaned up on exit.
Window labels use the returned duration; a primary window is not assumed to
be five hours. Raw RPC errors, account identifiers, and credentials are omitted.

Claude uses the installed CLI's native `claude -p /usage --output-format json`
command. Claude owns login renewal and quota fetching; Loom does not read or
rotate credentials in the active collector. A fresh (under five minutes),
account-bound `cachedUsageUtilization` observation in the CLI's `.claude.json`
is reused before launching anything. `CLAUDE_CONFIG_DIR` is respected. This
shares observations with normal Claude sessions and avoids redundant HTTP
requests and short-lived CLI launches while the native usage cache is fresh.

Before sending `/usage`, the collector checks for Claude Code 2.1.301 or newer,
the release verified locally to implement this command without inference.
The result must identify `local_command: "usage"`, succeed, and report zero
turns, cost, input/output/cache tokens and model usage. Hooks, project settings
and MCP servers are disabled for the probe; session persistence is disabled.
Stdout is capped at 1 MiB, stderr is discarded, the total deadline is 20 seconds,
and process cleanup runs on success, failure, timeout and cancellation. The
account-bound native cache must then contain a fresh quota observation. Raw
CLI output, surrounding configuration and account identifiers never reach the UI.

The UI retains the observation's original timestamp; reading cached data does
not make it newer. The next check is due when that observation reaches five
minutes old. Failures retain historical values and retry automatically, so
ordinary access-token expiry requires no manual refresh or relaunch. Provider
outages or a genuinely revoked login can still prevent a current observation;
the monitor reports uncertainty rather than showing old figures as current.

Live diagnosis on October 21, 2026 found a token about nine hours past its
recorded expiry and a throttled direct OAuth quota request. Native `/usage`
renewed that login and returned fresh five-hour/weekly quota with zero turns,
zero token usage and zero cost. Expiry alone did not establish the cause of
the direct endpoint's throttling. The native path resolves credential ownership
without using model quota to inspect quota.

Antigravity uses the installed CLI's native `agy -p /usage --output-format json`
command. The collector first checks `agy --version` and requires 1.4.0 or newer:
older versions must never receive a /usage prompt that might invoke a model.
The structured result must identify the native `usage` command, report success,
zero turns and zero token usage, and contain typed quota groups. Each process
is bounded, its stdout is capped at 1 MiB, stderr is discarded, and its process
tree is cleaned up on success, failure, timeout or cancellation. The CLI owns
authentication; the active collector does not read AGY credentials.

A live comparison on October 16, 2026 found the previous Cloud Code HTTP
collector omitted Argon and reported different Gemini percentages and reset
times from the native CLI. The earlier endpoint-priority repair was incomplete.
Those legacy helpers remain for compatibility and isolated diagnostics, but
are not a fallback for the active monitor: a native failure marks the last
observation stale rather than silently substituting different allowances.

Gemini and third-party pools retain their independent five-hour and weekly
windows. Additional groups use the provider's group label and explicit window.
The live Pro response includes a separate `gemini-argon-wtu-weekly` bucket for
Gemini 4 Argon. It appears as its own card and warning, with no invented
five-hour window. Disabled, missing and invalid buckets are omitted, never
converted to zero usage. Allowances are not summed or inferred from reset
countdowns. Browser tests cover the extra pool and weekly-only warning.

Claude's earlier direct OAuth helper remains for isolated diagnostics and tests,
alongside the legacy AGY helpers. Neither is an active fallback. The monitor
does not rewrite credential files.

Claude's earlier passive exporter remains available as a standalone diagnostic;
the monitor no longer substitutes it for a failed native account observation.
To configure this exporter in an interactive Claude Code session's
`statusLine` setting (use your checkout's actual absolute path):

```json
{
  "statusLine": {
    "type": "command",
    "command": "python <path-to-checkout>/tools/claude_usage_statusline.py"
  }
}
```

This is an optional configuration example; installation is not automatic.
If you have a status-line command already, preserve it and call this exporter
with the same stdin from your existing script. The exporter prints a compact
quota status and atomically saves only percentages, resets, and observation
time to `provider-usage/claude.json` under EXO's external machine-state root
(`%LOCALAPPDATA%/A Shadow Loom` on Windows, or `EXO_STATE_DIR` when set).
The interactive CLI and Main must share this root. The sample command replaces
the displayed status line if configured directly.

Run `C:/Python314/python.exe tools/claude_quota_probe.py` for the active native
collector's normalized quota windows and original observation time. This probe
uses the same version, zero-turn, bounded-output and freshness checks as Main.

Claude quota fields can be independently absent and are reported only after
an ordinary response in eligible sessions. The exporter itself makes no network
or model calls. This account may differ from the account used by Loom; quota
data is host-wide, not conversation-specific. No per-model weekly allowance
is invented when the status line only reports the shared weekly window.
Antigravity quota collection does not depend on Stop hooks or generated responses.

Observations older than 15 minutes, failed refreshes, and passed reset times
are displayed as historical data. They never imply a restored quota or trigger
a current high-usage warning. Unknown data is not represented as zero usage.
The main banner names only providers with uncertain quota data; their failure
does not invalidate another provider's current observation or usage warning.
Detailed source diagnostics remain in Admin Quotas.
Visible pages check once a minute; hidden pages pause requests. All tabs share
Main's quota cache. No monitoring daemon runs while browsers are closed.

Run the final integrated zero-turn acceptance probe with:

```powershell
C:/Python314/python.exe tools/provider_quota_probe.py
```

It prints only normalized monitor data and exits nonzero if any provider fails
to return current quota windows. Automated tests mock all provider traffic.

`C:/Python314/python.exe tools/antigravity_quota_probe.py` prints the native
AGY collector's normalized windows. It starts no model turn and exposes no
credential or raw response.

Sources:

- [Codex app-server account quota RPC](https://developers.openai.com/codex/app-server)
- [Claude Code status-line quota fields](https://code.claude.com/docs/en/statusline)
- [Antigravity Stop hook schema](https://www.antigravity.google/docs/hooks)
- [Antigravity headless native commands](https://www.antigravity.google/docs/cli/headless/)
- The installed Claude and AGY binaries, their credential JSON schemas, and
  live native quota reports and quota-only HTTP responses were inspected.

After updating server code, Main and Admin need a human-controlled reload
through the admin UI. Agents must not restart their own Loom host.
