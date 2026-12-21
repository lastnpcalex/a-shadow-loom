# Usage Activity

The Admin Usage tab is owned by `exo/metrics/usage_activity.py`, `exo/metrics/usage_activity_store.py`,
and `static/admin/admin-activity.js/css`. Main mounts its router and runs a
managed background refresh every five minutes. The read route serves the last
completed snapshot immediately; a bounded live read refreshes only today and
the last five hours. After a restart it reports `status: "warming"` until the
first snapshot completes, and the Admin tab polls. `?refresh=1` asks for an
early background refresh without blocking the response. Admin proxies these
endpoints:

- `GET /api/usage/activity`: periods, 60 calendar days, provider totals,
  activity averages, schedule, and the latest 31 saved daily reports.
- `POST /api/usage/snapshots/yesterday`: create or retrieve yesterday's report.
- `PUT /api/usage/settings`: timezone (IANA name), hour (0–23), enabled (boolean).
- `GET /api/usage/chart`: period (`max`, `year`, `month`, `week`, `day`, `custom`),
  custom start/end ISO dates, group (`harness` / `provider`), and selection
  (`all` or a category returned by the chart). Invalid ranges return HTTP 400.

The chart endpoint reuses the cached snapshot's request set; it does not trigger
a fresh native-log scan. Week/month chart builds are seconds, not tens of seconds.

Token history has period, breakdown, category, and color controls. Year means
the last twelve calendar months through now, month the last calendar month through now, week the last
seven calendar dates, and day today so far. Custom end dates are inclusive in
the selected reporting timezone. Max includes all retained history. Hourly
buckets show up to two dates, daily buckets up to 90, and monthly buckets longer
ranges. Empty buckets remain visible. Hover or focus bars for counts and category
details; the matching breakdown table covers the selected range. The original
period cards and all-time provider table remain independent of chart filters.

The dashboard, charts, Fleet total and new daily reports use machine-wide
request accounting (`machine-requests-v1`). Claude and Codex come from the
provider tally, Goose from its request ledger, and other harnesses from the
retained counters across registered Loom instances. Child requests already in
native logs are not added again from their saved child counters. CLI-only
sessions count too. Cached input is included in the submitted input total.

The chart's reported-source view uses native harness names when request logs
do not identify the backend. Fallback Loom counters retain their backend label;
unknown sources remain unlabeled. These are token counts, not billing prices.

Default schedule: 07:00 America/Los_Angeles. Main catches up missed dates,
seven per refresh, after downtime. On first installation it starts with the
latest due day rather than generating reports for the entire historical archive.
Timezone changes use a separate report identity; existing reports remain stored
in their original timezone. The current tab lists reports for the selected zone.

SQLite storage is additive and contains no prompts, responses, or tool content:

- `usage_activity_footer`: one row per assistant message, only its ID,
  creation timestamp, backend/provider label, harness label, and input/output counts. Refresh replaces
  counters by ID; it never adds cumulative values repeatedly. Conversation and
  branch deletion capture final counters in the same transaction before removal.
- `usage_activity_reports`: immutable JSON daily summaries including provider
  totals and their Markdown export. Dates and generation timestamps are separate.
- `usage_activity_settings`: a single schedule row.
- `usage_activity_schedule_cursor`: one row per reporting timezone. Manual
  reports do not advance it or cause missed automatic dates to be skipped.

Daily reports freeze this same request accounting for the selected calendar day.
Saved snapshots are never added to live totals. Existing reports keep their
original figures, timestamps and stored JSON; the API, picker, card and exports
label reports without the new accounting version as **old accounting**. They
remain Main reply/child snapshots rather than being silently converted into
machine-wide totals. Late usage updates do not rewrite either kind of report.

Rolling five hours means 18,000 elapsed seconds, independent of DST. Calendar
periods use timezone rules; comparisons use the equivalent local date/time in
the preceding period, clamping day numbers for shorter months and leap years.
Missing counters display as unavailable. Totals with partial coverage sum only
known counters. Empty calendar dates remain visible on the chart.

Native requests include intermediate tool cycles and compactions represented
in the provider sources. Other harnesses retain the limits of their available
Loom counters. The provider tally survives transcript pruning; missing telemetry
cannot be invented. All-time totals are bounded by available retained history.
Chart week/month/year ranges are trailing ranges, while the period cards and
Fleet tabs use calendar periods; compare matching ranges and timezones.

Validation uses isolated SQLite fixtures and headless Chromium with the real
Admin DOM and modular API, including Markdown/JSON downloads. No test restarts
or writes to a live Loom instance.
