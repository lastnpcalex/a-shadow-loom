# How to verify that a thing works

"Close the loop" is not an instruction a verifier can act on. This page says what it
means, because three green regimes in this repo — lint, unit suites, Lean models — can
all pass while a user-facing flow is broken. They check that the code agrees with
itself. None of them checks that it agrees with the world.

## The ladder

| Level | What you do | Catches | Misses |
| --- | --- | --- | --- |
| 0 static | `tools/check.py audit --syntax` | syntax, imports, dead names | everything else |
| 1 unit | call a function, assert a return | logic errors inside one boundary | wiring, lifetimes, ordering |
| 2 integration | call a route / spawn a component | contract errors across one seam | what a *user* does with it |
| 3 formal | `tools/check.py formal PROJECT` | inconsistency in a policy model | whether the axioms are true |
| 4 exploratory | an agent drives the real system the way a user would, and reports what it observed | wrong premises, wrong lifetimes, unusable flows | rare timing/interleaving |
| 5 failure-first | make it break on purpose, watch it break, then watch the fix work | tests that cannot fail | — |

**Most verification in this repo stops at level 2.** That is the level at which the
chat-item 403 was invisible: the route was correct, the capability check was correct,
the tests were correct, and a user could not attach a file.

## The rule that was missing

> A check that has never been observed failing is not evidence that it passes.

Before trusting any check, invert it: revert the fix, disable the guard, feed the bad
token — and confirm the check goes red for the reason you expect. If you cannot make
it fail, you have not verified anything; you have added a test that will stay green
forever, including after the feature rots.

Level 5 is the only level that proves a level-4 check is real.

## Level 4 is mandatory, and it means an exploratory subagent

Levels 0-3 are never sufficient on their own for a change to a user-facing flow.
After them, and before handoff, spawn an **exploratory subagent** whose only job is to
drive the real, running system the way a user would, and to describe what actually
happened.

How to brief it:

- **Give it the user's goal, not the diff.** "Attach a picture to a chat from inside a
  long agent turn" — not "confirm the capability lifetime fix". A verifier told what
  changed will find the change and stop. A verifier told what a user wants has to make
  the thing happen.
- **Give it the running instance and the authority to drive it** (a real conversation, a
  real file, a real turn). Read-only access to source is not level 4.
- **Require observations, not verdicts.** What it did, in order; what it saw at each
  step; where behaviour differed from what a person would expect; what it could not
  reach. Include logs, rows, screenshots, file cards.
- **Forbid it from grading evidence it did not produce.** "Tests pass, therefore the
  flow works" is a level-2 statement and must be labelled as one.

Every surprise a level-4 pass turns up becomes a level-5 check: reproduce it, watch it
fail, then watch it pass. An exploratory pass that finds nothing either proves the flow
works or proves the brief was too narrow — say which you believe, and why.

Level 4 is what would have caught the chat-item 403 in its first week. Nothing at levels
0-3 could have, no matter how many suites were added.

## What every verification report must contain

1. **The user-observable action performed.** "Attached a file on a later turn from the
   conversation's project dir" — not "the route returned 200".
2. **The artifact.** A file card, a screenshot, a database row, a sha256. Something a
   human can inspect hours later.
3. **What broken looks like.** The exact failure text or state observed before the fix,
   quoted. If you never saw it, say so and mark the check unproven.
4. **What remains unproven.** In words. Silence here is how a guess gets promoted to
   evidence.

If a verifier cannot perform the observable action at all, the answer is **`unverified`**
— never "passing". A verifier that cannot reach the action and reports green is worse
than no verifier, because it launders an assumption into a green light.

## Aim at the expectation, not the diff

A verification task must start from *"a user wants X to happen"* and require the
verifier to find the way to make X happen. A task that starts from *"here is what I
changed, confirm it"* can only ever return the implementer's own model, in more detail.
When the implementation and the verification come from one mental model, agreement
between them is not evidence.

## Worked example: the chat-item 403

- Level 1–3: all green — scope tests, presentation tests, policy proofs.
- Level 4: attach a file to conv 219 on a later turn of a long goose session. Failed
  100% of the time, for weeks.
- Level 5: `_loom_mcp_servers` mints the capability inside the turn's event stream; the
  local context guard advances that stream with `asyncio.create_task(anext(stream))`,
  so a throwaway task owned the capability and revocation killed it milliseconds later.
  A test asserting "a run capability outlives the task that minted it" fails on the old
  code and passes on the new one. That is the shape every row in
  [RUNTIME_CONTRACTS.md](../architecture/RUNTIME_CONTRACTS.md) should have.
