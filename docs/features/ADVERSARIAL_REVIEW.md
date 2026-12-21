# Adversarial code and writing reviews

`tools/adversarial_review.py` freezes selected current files and a Git diff,
then uses an isolated non-sensitive Sonnet 5.5 medium child. It does not apply
patches, publish a review, use the production database or control active hosts.
This is an opt-in paid native review; ordinary offline checks do not launch it.

```powershell
C:\Python314\python.exe tools/adversarial_review.py --base HEAD~1 --path exo/example.py --path tests/test_example.py
C:\Python314\python.exe tools/adversarial_review.py --base HEAD~1 --kind writing --path docs/example.md --criteria "Challenge unsupported claims, internal consistency and clarity for a new reader"
```

Paths must be explicit ordinary UTF-8 code/document files inside the workspace;
configuration, hidden and outside paths are excluded. TXT and RST are supported
alongside Markdown and existing code formats. The baseline must resolve to a
commit, and there must be a nonempty diff. Select small coherent packages:
full selected-file and full-diff reads must fit within 22 pages of 220 lines,
leaving two of the 24 tool calls for inspection follow-up. Oversized selections
are rejected before inference. Unknown Read output formats remain incomplete.

The optional new `--output-dir` preserves inputs, logs and the report at a chosen
new directory. Otherwise artifacts live in a new OS-temporary directory. Only
explicitly selected non-sensitive material is sent to the reviewer.

## Evidence and results

- The host joins tool starts, arguments and terminal outcomes by tool ID.
  Provisional, failed, unfinished or ambiguous calls cannot establish coverage.
- Numbered returned Read lines must exactly match the frozen UTF-8 content.
  Requested offsets/limits and model coverage claims alone prove nothing.
  Split and overlapping reads can cover a file; a missing/truncated line cannot.
- The report includes source hashes, verified ranges and incomplete inputs.
  Finding citations must fall on observed lines. Findings with unread citations
  are marked `unverified_findings` and cannot pass.
- A clean pass requires full selected-source/diff coverage, the expected model
  attestation, native terminal/exit, no unresolved limitations, unchanged live
  selected files, unchanged frozen files/diff/manifest, and a successful worker.
- `findings`, `unverified_findings`, `incomplete_review`, invalid identity/schema,
  changed inputs or worker failure all return nonzero. Preserve these outcomes;
  triage findings against the source and a reproducer before editing.

All review-owned subprocess launches suppress Windows consoles. This does not
establish desktop focus behavior for every third-party GUI descendant.
Trace coverage establishes delivery of the selected bytes, not understanding,
truthfulness or the absence of defects. Writing reviews do not independently
verify external facts; provide necessary sources as explicit review inputs.

## Validation and calibration

Offline regressions belong to `test_adversarial_review.py` (interface suite)
and `test_background_process_windows.py` (contracts suite):

```powershell
C:\Python314\python.exe tools/check.py test --suite interface --suite contracts --case-timeout 90 --timeout 240 -- -k "adversarial_review or background_process_windows" --tb=short
```

The native calibration uses an isolated fixture repository, actual installed
Claude, the real permission bridge and recorded tool results. Two cases supply
one planted defect and a benign changed control file. They require content-verified
full coverage, a cited finding in the defective file, no finding in the control,
verified model identity and confirmed worker exit. Code plants an always-allow
access regression; writing plants a numerical claim contradicted by its own
stated evidence. A third case supplies only a benign title change and must reach
an actual clean pass. These controls are a smoke calibration, not a measured
general defect-recall or false-positive rate; prompt tuning on this corpus
means it is not held-out accuracy evidence.

```powershell
$env:LOOM_RUN_ADVERSARIAL_REVIEW='1'
$env:LOOM_RUN_ADVERSARIAL_CALIBRATION='1'
C:\Python314\python.exe tools/check.py test --suite native --native --case-timeout 660 --timeout 1500 -- -k native_review_calibration --tb=short
```

The runner retains XML properties with each calibration's run ID, attestation,
verified ranges and findings. The normal review CLI selects only its worker
case; it does not launch calibration implicitly. Unrun/skipped native cases
are not native validation.

## 2026-10-28 recorded validation

- Offline review tests: 51 passed, 386 deselected, no skips, 18.53s; 17 Node
  checks passed. Evidence: `%TEMP%/loom-check-evidence-m483uhpl`.
- Complete contracts suite: 113 passed, no skips, two dependency deprecation
  warnings, 54.84s. Evidence: `%TEMP%/loom-check-evidence-ct6_pnmg`. An earlier
  sandbox run had 112 passes and one descendant-cleanup failure with taskkill
  access denied; it is not a pass. The affected test PID was later observed
  absent, and the complete suite passed with process permissions enabled.
- Final installed-reviewer calibration: three passed, 33 deselected, no skips,
  two dependency deprecation warnings, 52.03s. Evidence:
  `%TEMP%/loom-check-evidence-zliewg0e`. All runs have provider-response-level
  attestation for `claude-sonnet-5-5` and content-verified source/diff ranges.
- The first code/writing run had one pass and one writing false-positive failure
  (`tpoh1e0d`). The stronger finding criteria passed both unchanged controls
  (`zsm6c0hz`). After final parser changes and adding the clean case, a run
  (`gqcex_qs`) exposed a blocked ReportFindings tool and a clean answer placing
  outside-scope caveats in limitations. Both were rejected. The final fixture
  explicitly disallows that reporting tool; scope_notes separates ordinary
  caveats while host coverage/forbidden-tool gates remain strict. No assertions
  or planted/control documents were relaxed to accept these failures.

Independent source review `27d535cf-0a5c-493c-afdf-f8c2ab0be4c0` found the
synthetic-hash negative-control weakness and inconsistent Unicode line splitting.
The final tests use real hashes, prove the same inputs pass under full delivery,
and preserve embedded Unicode separators plus byte-only line-ending changes.
Missing tool IDs, normalized duplicate paths and stale final statuses were
also corrected. The reviewer ran no checks and disclosed omitted tests/producers.
Audit and syntax passed. This tooling package changes no production coordination,
permission policy or access grant; full lifecycle/device acceptance was not rerun
or implied. Active hosts and unrelated changes were preserved.
