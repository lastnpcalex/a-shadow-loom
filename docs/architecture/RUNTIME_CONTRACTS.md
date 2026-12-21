# Runtime contracts

Facts about how Loom and the harnesses actually behave, written as claims the code
relies on **and** the test that fails if a claim stops being true. A contract with no
test is a guess; an empty cell is a known hole, not a blank.

Written after the chat-item 403. The code, the tests and the feature doc all agreed
with each other and all three were wrong, because all three came from one mental
model. Only a claim stated apart from the implementation can catch that.

| Contract | Why it is true the hard way | Enforced by |
| --- | --- | --- |
| A run-bound capability outlives the task that minted it. | Goose mints it inside the turn's event stream, which the local context guard advances from a throwaway task per event; task-bound revocation killed it milliseconds after issue. | `tests/test_chat_presentations.py::test_run_capability_outlives_the_task_that_minted_it` |
| Publication authority is the live-run check, not the capability's age. | A finished run is refused before the capability is read, so a long-lived token grants no new power. | `tests/test_chat_presentations.py::test_revoked_or_wrong_capability_cannot_publish` |
| Goose ACP is spawned per turn and its MCP environment is frozen at spawn. | Every turn re-mints its capabilities; nothing may expect an env or token change to reach a harness already running. | *unwritten - needs a test* |
| Nothing inside a provider event stream may rely on `asyncio.current_task()` identity. | Local-backend turns advance the stream with `asyncio.create_task(anext(stream))`, so a new task owns each event. | *unwritten - needs a test* |
| Capabilities are scoped to database, conversation, workspace and run. | Switchable Loom databases share conversation numbering; the scope is what keeps them apart. | `tests/test_chat_presentations.py` (named-binding refusals) |

## Add a row when

A bug's root cause is a *lifetime, ownership or ordering* assumption rather than a
logic error. Logic errors get caught by ordinary tests. These get caught only by
writing the assumption down separately from the code that assumes it, and then trying
to break it.
