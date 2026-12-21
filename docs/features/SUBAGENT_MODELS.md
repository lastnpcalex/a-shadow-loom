# Subagent model order and usage

`list_subagent_models` is the model list a Loom child agent sees before it
launches. Admin can set the order once for every registered Loom.

## Set the order and visibility

Admin -> **OpenRouter** -> **Subagent model order** (Models & OR). Drag rows or
use **Top / ↑ / ↓ / End**, then **Save changes**. The first enabled model in
each harness is marked `recommended`. A moved row flashes, the rank updates,
and the status line names the new position.

The preferences are machine-wide: Admin writes them to Main and to every other
registered Loom, through the running instance's `/api/config` when it answers
and into its `config.json` when it is stopped. A running Loom re-reads the
changed file before serving the list.

- `subagent_model_order` - ordered selectors; first is recommended.
- `subagent_disabled_models` - selectors hidden from child agents and refused at
  launch. The model stays in the picker catalog; only subagent launch is
  disabled, and it can be re-enabled from the Disabled models block.
- `subagent_disabled_harnesses` - harnesses hidden from child agents and refused
  at launch.
- `subagent_disfavored_harnesses` - harnesses that stay usable but sort after
  favored harnesses and are flagged in the guidance returned with the list.

Disabled entries are kept in the saved record as dormant entries if their model
is no longer in the current catalog, so a returning selector stays hidden.
To remove a shipped OpenRouter model from the picker entirely, use **OpenRouter
model slugs** above. **Reset to defaults** saves empty order, disabled and
disfavored lists.

## Usage block

The tool response includes a compact, cached `usage` object:

- provider quota windows from the existing subscription monitor (Claude,
  Codex, Antigravity), including the reset time and percent used;
- OpenRouter daily/weekly/monthly spend and the remaining weekly/monthly budget;
- warnings for any window at 90% or more.

Usage is account-wide and shared with other apps. A provider at 100% will
refuse. The block contains no prompts, threads, credentials or raw provider
errors, and reading it never starts a model turn.

## Agent contract

Agents are told to call `list_subagent_models` before choosing a model, use the
first (`recommended`) entry unless the task needs otherwise, and check `usage`
before choosing a harness. The same guidance is returned with the names, so an
agent that does not know Loom's ordering rule still sees it.

## Validation

`tests/test_subagent_model_validation.py` covers ordering and recommendations;
`tests/test_subagent_order.py` covers config persistence and the Admin relay;
`tests/test_subagent_usage.py` covers the usage projection and warnings.
