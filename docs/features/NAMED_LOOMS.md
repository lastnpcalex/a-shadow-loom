# Named Loom instances

Admin → Overview → **Add Loom instance** creates a named Loom. Choose a new
storage folder, a new workspace folder, a free port, an initial appearance,
and whether Braid and Weave are available. Both local modes default to off.
Creation prepares folders; the new card's **Start** button launches the server.
The card also provides Open, Settings, Restart and Shutdown. Main and Test keep
their existing identities. All instances use the same installed application.

The workspace folder is the default working directory for new conversations.
The instance opens on its folders page. Its folder picker and workspace
selection are confined to that workspace tree. A workspace can be outside the
storage folder, or its `workspace` subfolder. Storage must not be inside a
workspace. Destinations must not overlap another named Loom or this checkout.

The optional copy source copies ordinary workspace files, including hidden
files, to the new destination. It does not change the source, import chats, or
copy Main's database. Links and junctions are refused rather than followed.
Use the actual Work Agents filesystem folder as the source if you want its
files. A folder of saved conversations is a different object; chat migration
is not implemented by this operation. A failed copy leaves its new files for
inspection and reports the error; creation never deletes an existing folder.

Each named instance owns its SQLite database, config, uploads, characters,
personas, lore, search index, visual preset state, recovery files and logs.
The registry lives in machine state under `instances/registry.json`; data
locations are independent of the application checkout. Admin controls the DB
identity, which an instance's Settings API cannot switch. Explicit `LOOM_DB`
also takes precedence over saved configuration for Main/Test launches.

OpenRouter budgets are the exception to per-instance ownership: one API key and
one account-wide spend counter serve the whole machine, so Admin's OpenRouter
tab writes a saved budget to every Loom. A running Loom takes it through its own
config API, a stopped one gets it in its config file, a newly created Loom starts
from Main's values, and starting a stopped Loom copies them again. A running Loom
also re-reads its config.json when that file changes, so a value written only to
disk is enforced without a restart. A vendor's own key limit stays separate and
is never changed by Loom.

Appearance preferences use each instance's browser origin (its own port).
The Admin theme is the initial default; browser appearance controls retain
their existing behavior. Renames and mode settings take effect after reloading
the Loom page; the server checks mode flags against the registry on each turn.
Provider logins and installed provider CLIs remain machine resources. Native
provider session files may still live in the provider's account directory;
instances do not import another instance's conversation/session references.

This is application separation, not an OS sandbox. Structured permission paths
cannot cross a named instance's workspace boundary. Main and Test reject named
Loom storage and workspace paths unless elevated maintenance access applies.
Only Main Loom workspaces at or inside the Loom checkout (`CODE_ROOT`),
including Main `ExoHome` when located there, qualify. Requests there still go
through Loom's permission policy and push warnings. Arbitrary shell programs,
network clients and provider-native tools that bypass the bridge need OS
isolation for a hostile-process guarantee. Admin remains an explicitly
privileged control plane with visibility into instance activity and approval
requests.

### External File Push Airlock

Named Looms and Main workspaces can push outputs to approved external folders
(such as OneDrive) via `loom-agent-control.push_files` and
`list_push_destinations`. Unapproved destinations always present a **File Push
Request** card (`Allow once`, `Allow always`, `Deny`), even under **Full Trust \***.
`Allow always` stores a workspace-persistent destination grant in that Loom's
SQLite database; named Looms still cannot push into `CODE_ROOT`, their own
`data_root`, or any other Loom instance.

After installing the change, the human must reload the Main and Admin server
processes to load the new Python code. Agents must not restart their Loom host.
Creating later instances through Admin does not require an Admin restart.
Port availability and extension claims are checked at creation and launch.
