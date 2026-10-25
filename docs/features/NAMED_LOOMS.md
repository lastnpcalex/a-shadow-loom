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

Appearance preferences use each instance's browser origin (its own port).
The Admin theme is the initial default; browser appearance controls retain
their existing behavior. Renames and mode settings take effect after reloading
the Loom page; the server checks mode flags against the registry on each turn.
Provider logins and installed provider CLIs remain machine resources. Native
provider session files may still live in the provider's account directory;
instances do not import another instance's conversation/session references.

This is application separation, not an OS sandbox. Structured permission paths
cannot cross the instance workspace boundary. Main/Test also reject named Loom
storage/workspace paths. Arbitrary shell programs, network clients and provider
native tools that bypass the bridge need OS isolation for a hostile-process
guarantee. Admin remains an explicitly privileged control plane with visibility
into instance activity and approval requests.

After installing the change, the human must reload the Main and Admin server
processes to load the new Python code. Agents must not restart their Loom host.
Creating later instances through Admin does not require an Admin restart.
Port availability and extension claims are checked at creation and launch.
