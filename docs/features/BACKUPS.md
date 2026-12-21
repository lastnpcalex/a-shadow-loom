# Workspace backups (Backrest)

Whole-folder protection, including ignored files and `.git`, comes from an
existing backup engine rather than Loom: [Backrest](https://github.com/garethgeorge/backrest)
driving [restic](https://restic.net). Admin installs, starts and schedules it;
Backrest's own dashboard is where you browse and restore snapshots.

This replaced the per-turn recovery snapshot, which walked the workspace before
every launch and never covered ignored files or `.git`. That snapshot is now
opt-in (`turn_start_snapshot` in `config.json`, default off). Structured-write
preimages and pre-delete captures still run for every turn.

## Using it

Admin → **Backups**:

1. **Install Backrest.** Downloads Backrest 1.14.1 and restic 0.19.1 and checks
   both against SHA-256 digests pinned in `exo/backup/backrest.py`. Nothing is
   written unless the checksum matches. Windows Backrest never downloads restic
   itself, so Admin installs both.
2. **Settings.** Set the repository folder (default `C:\LoomBackups\repo`), which
   must not be inside a protected folder. Also set the interval (default 30 minutes),
   the storage cap (default 20 GiB) and the listen address. Tick **Backups enabled**
   and save.
3. **Folders.** Admin lists every folder your Looms' conversations have used,
   plus each named Loom's workspace folder. Check or uncheck folders, then save.
   You can also add a folder by path.
4. **Show login & repository password.** Keep the repository password somewhere
   off this machine; without it the backups cannot be read.
5. **Open Backrest** to browse snapshots and restore. Log in as `loom`.

## Which folders

`exo/backup/folders.py` decides. Admin reads each reachable Loom's workspace
catalog (`/api/search-space/workspaces`) every 10 minutes and adds named
instances' workspace roots. Folders stay listed after their conversations are
deleted.

- **Defaults, applied once** (after measuring candidate sizes): candidates are
  named Loom workspaces and folders with at least 500 conversation messages that
  are **not** synced by OneDrive, exist and can be measured quickly. They are
  taken in priority order (Loom workspaces first, then most messages) while
  their combined size stays within the cap. A folder inside a chosen one is
  covered rather than counted twice. Everything else is listed unchecked with
  the reason shown, such as "Would exceed the cap".
- **New folders** that appear later stay unchecked and marked *New* (with a count
  on the Backups tab) until you decide.
- **Nested folders** inside a checked folder are *covered by parent* by default.
  Unchecking one leaves it out of the parent's backup (an absolute exclude).
- Sizes skip the default excludes and are re-measured weekly, capped at 200,000
  files or 90 s per folder (shown with a `+` when capped).

## Behaviour

- One coordinator per machine (Admin), shared by every Loom instance.
- Backrest plans have no schedule of their own. Admin backs up a folder when it
  is due and **skips** it while any reachable Loom instance reports an agent turn
  running in it (a `.git` copied mid-operation may not restore). Before a backup,
  once the repository reaches 85% of the storage cap, Admin runs Backrest's prune
  and then forgets the oldest snapshots — never a folder's newest — until usage is
  below 70%. It **refuses** with "NOT BACKED UP" only if the newest backup of every
  folder still does not fit; the message names the cap to raise.
- Default excludes: `node_modules`, `__pycache__`, `.pytest_cache`, `.mypy_cache`,
  `.ruff_cache`, `.venv`, `venv`, `.tox`, `scratch`, `.tmp*`, `pytest-of-*`.
- Backrest's login is always on. It listens on `127.0.0.1` by default; to open it
  from another device, set the listen address to this machine's Tailscale IP.
  Admin refuses `0.0.0.0` and host names.
- Admin restarts Backrest after a crash (at most once every 5 minutes). Restarting
  Admin does not stop Backrest. Admin tracks the exact process (PID and creation time)
  that it started.
- State lives in `%LOCALAPPDATA%\A Shadow Loom\backrest` (`LOOM_BACKREST_DIR`
  overrides it): binaries, Backrest config/data, `loom-backups.json` (settings
  and secrets) and `backrest.log`.

## Not yet done

- Volume Shadow Copy for locked files (VSS needs restic to run elevated on each
  backup; planned as a one-time elevated scheduled task).
- A first-run "Components" step that offers Backrest and llama-server at install.
- Child-agent runs are not yet part of the "turn running" check; only top-level
  generations are.

## Verification

`tests/test_backrest.py` and `tests/test_admin_backups.py` (permissions suite)
cover install verification, config ownership, unsafe settings, skip/cap/error
decisions, cleanup ordering and routes, with fake downloads only. A manual
isolated drill (real pinned binaries, temporary root, spare port) backed up a Git
workspace including an ignored file, refused unauthenticated requests, and after
deleting the folder restored it with `git fsck --full` clean. A second drill made
four snapshots against real Backrest 1.14.1 and confirmed cleanup removed the
oldest, kept each folder's newest, and shrank the repository from 8.4 MB to
6.3 MB.
