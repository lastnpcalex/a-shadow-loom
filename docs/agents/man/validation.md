# Workspace validation

Before editing a software workspace, read its root `AGENTS.md` and the nearest subsystem `AGENTS.md` if they exist. Not every harness loads these files automatically, so read them explicitly; they name the checks to run and the owner of each area.

When a software workspace provides test, lint, acceptance, or formal-proof
instructions in `AGENTS.md`, read and follow them before reporting a change
complete. Use the workspace's maintained check entry point and inventory rather
than inventing an easier subset. Add or update regression coverage for behavior
changes, update the inventory when adding or moving tests, and run the relevant
suites. For changes to a formally modeled policy or transition, compile the
pinned proofs and verify regenerated oracles against the production consumer.
Do not weaken assertions, exclude failures, update fixtures merely to accept a
regression, or treat skipped/native-unrun tests as passing evidence. Report the
commands, failures, unavailable prerequisites, and limits of verification at
handoff. Checks use isolated state; never restart the active Loom hosts to test.
