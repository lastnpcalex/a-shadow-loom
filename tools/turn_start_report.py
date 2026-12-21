"""Summarize Main's ``[GENERATION-TIMING]`` log records by turn-start stage.

Read-only. Point it at a Main log (``main_server.log`` or a named instance's
``logs/server.log``) after Main has been reloaded with the timing milestones.
Each transition is the gap between consecutive milestones of one run; a gap
names its end stage, so ``native_initialized`` is spawn-to-init time. Spans
(``safety_capture``, ``provider_handler``...) are reported separately and are
never added to milestone gaps. Records carry identifiers only, never content.

    C:\\Python314\\python.exe tools/turn_start_report.py main_server.log --last 20
"""
from __future__ import annotations

import argparse
import json
import statistics
import sys
from collections import defaultdict
from pathlib import Path

PREFIX = "[GENERATION-TIMING] "


def parse(lines):
    """Yield timing records; malformed or unrelated lines are skipped."""
    for line in lines:
        if not line.startswith(PREFIX):
            continue
        try:
            record = json.loads(line[len(PREFIX):])
        except json.JSONDecodeError:
            continue
        if isinstance(record, dict) and record.get("event") == "generation_timing":
            yield record


def runs(records):
    """Group by (instance, run) in first-seen order."""
    grouped = defaultdict(list)
    for record in records:
        identity = record.get("identity") or {}
        grouped[(identity.get("instance_id"), identity.get("run_id"))].append(record)
    return grouped


def transitions(run_records):
    """Milestone gaps in elapsed order: [(end_stage, gap_ms)]."""
    milestones = sorted((r for r in run_records if r.get("kind") == "milestone"),
                        key=lambda r: r["elapsed_ms"])
    gaps, previous = [], 0.0
    for record in milestones:
        gaps.append((record["stage"], record["elapsed_ms"] - previous))
        previous = record["elapsed_ms"]
    return gaps


def spans(run_records):
    return [(r["stage"], r["duration_ms"], r.get("status")) for r in run_records if r.get("kind") == "span"]


def summarize(records, last=None):
    grouped = list(runs(records).items())
    if last:
        grouped = grouped[-last:]
    by_stage = defaultdict(list)
    report = []
    for (instance, run_id), run_records in grouped:
        gaps = transitions(run_records)
        for stage, gap in gaps:
            by_stage[stage].append(gap)
        report.append({"instance_id": instance, "run_id": run_id, "transitions": gaps, "spans": spans(run_records)})
    medians = {stage: statistics.median(values) for stage, values in by_stage.items()}
    return report, medians, {stage: len(values) for stage, values in by_stage.items()}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("log", type=Path)
    parser.add_argument("--last", type=int, help="Only the most recent N runs")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    with args.log.open(encoding="utf-8", errors="replace") as handle:
        report, medians, counts = summarize(parse(handle), args.last)
    if args.json:
        print(json.dumps({"runs": report, "median_gap_ms": medians, "samples": counts}, indent=2))
        return 0
    if not report:
        print("No generation timing records. Main must be reloaded with timing support.")
        return 1
    for run in report:
        steps = "  ".join(f"{stage}+{gap:.0f}" for stage, gap in run["transitions"])
        print(f"{run['instance_id']} {run['run_id']}: {steps}")
    print("\nMedian gap ending at each milestone (ms, samples):")
    for stage, value in sorted(medians.items(), key=lambda item: -item[1]):
        print(f"  {stage:<28} {value:>10.0f}  n={counts[stage]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
