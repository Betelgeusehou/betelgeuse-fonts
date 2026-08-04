---
name: outcome-ledger
description: The PrimeCost outcome ledger — records what each agent found, whether the fix actually happened, and what it really saved. Use when the user says "log this to the ledger", "record the outcome", "mark that as applied/dismissed", "what have we saved", "savings to date", "how accurate are the estimates", "what got dismissed", or asks for the ledger dashboard. Other agent skills call it directly at the end of a run.
---

# Outcome Ledger

One shared table every PrimeCost agent writes to when an outcome is known. It is
the product's memory, the renewal argument, and the tuning signal, all one
record: **finding → recommended action → did it happen → what did it actually
save.**

An agent that finds problems but never records whether the fix happened is a
fancier alert. This is the closed loop.

## Where it lives

- Code: `outcome_ledger/` in the `betelgeuse-fonts` repo. Run every command from
  the repository root.
- Working database: `$OUTCOME_LEDGER_DB`, else `~/PrimeCost/outcome_ledger.sqlite3`.
- **Durable copy: `data/outcome_ledger.jsonl`, committed to git.** The SQLite
  file is a working artifact; the JSONL is the record. Git history doubles as the
  ledger's audit trail.

Every session that touches the ledger does this:

```bash
python3 -m outcome_ledger import --allow-missing     # load the durable copy
# ... record / resolve ...
python3 -m outcome_ledger export                     # write it back
git add data/outcome_ledger.jsonl && git commit -m "ledger: <what happened>"
```

Skipping the export loses the run. Skipping the commit loses the container.

## The four rules that make the number worth quoting

1. **Log when the outcome is KNOWN, never backfilled.** A row is created when a
   finding is surfaced and resolved when the outcome actually happens. A
   backfilled ledger is fiction and the tuning signal dies with it.
2. **`realized_*` only ever comes from a confirmed outcome.** Never copy an
   estimate into it. If the number isn't known, say so in `outcome_reason` and
   leave it null — the query reports the total as a floor, which is honest.
3. **Every row traces to raw data** through `source_ref`, and the shape is fixed
   per finding type (`python3 -m outcome_ledger types`). Same incident,
   re-derived tomorrow, must produce a byte-identical string — that string is
   the dedup key.
4. **`org_id` and `restaurant_id` on every row.** Betelgeuse is `betelgeuse`,
   with restaurants `montrose` and `washington` (and the sentinel `brand` for
   things that belong to neither store).

## Recording a finding

```bash
python3 -m outcome_ledger record --json '{
  "org_id": "betelgeuse",
  "restaurant_id": "montrose",
  "agent": "payroll_guard",
  "finding_type": "missed_clockout",
  "finding_summary": "Melany clocked in 4:02pm Tue and never clocked out.",
  "recommended_action": "Correct the out-time in Toast to 11:15pm.",
  "source_ref": "toast_punch:montrose:melany:2026-07-22:open",
  "finding_detail": {"leaked_minutes": 63, "hourly_rate_cents": 711,
                     "estimate_basis": "F-PG1: 63 min / 60 * $7.11/hr"},
  "estimated_impact_cents": 746,
  "surfaced_at": "2026-07-23T13:05:00.000Z"
}'
```

It prints `{"id": ..., "action": ...}`. **All three actions are success:**

| action | meaning | what to do |
|---|---|---|
| `inserted` | new finding | nothing |
| `updated` | same finding, seen again | nothing — this is dedup working |
| `noop_resolved` | already resolved; left untouched | nothing. **Do not retry.** |

Retrying a `noop_resolved` as though it failed is how a settled finding gets
recorded twice and the savings total inflates.

Omit `estimated_impact_cents` entirely when there is no wage basis or formula —
a plausible-sounding constant is an invented number, and estimate-accuracy will
score it as if it meant something. Any estimate requires
`finding_detail.estimate_basis` naming the formula and its inputs.

### Before recording a second finding about one incident

A forgotten clock-out is `missed_clockout` on the night, and `long_shift` the
next morning once a manager closes it with a guess. Two types, two source_refs,
one incident, one set of dollars. Check first:

```bash
python3 -m outcome_ledger lookup --org-id betelgeuse --restaurant-id montrose \
  --prefix "toast_punch:montrose:melany:2026-07-22"
```

Any hit → skip the secondary finding. Same for `unscheduled_clockin` paired with
a `scheduled_no_show`.

## Resolving a finding

```bash
python3 -m outcome_ledger resolve --id <id> --status applied --resolved-by chris \
  --realized-impact-cents 400 \
  --outcome-reason "she actually left at 10:40, not 11:15"
```

- `approved` — a human okayed a drafted action (approval tier). No numbers yet.
- `applied` — **the money moment.** The action is confirmed to have happened.
  Needs either a confirmed figure, or an `--outcome-reason` saying why there
  isn't one ("posted; drafting time not measured").
- `dismissed` — needs BOTH `--outcome-reason` (prose, the tuning gold) and
  `--dismissal-code` (one of: `not_a_problem`, `already_handled`,
  `known_exception`, `bad_data`, `duplicate`, `not_worth_it`,
  `policy_decision`, `other`).
- `expired` — the window passed with no action (a correction missed before
  payroll ran).

`--outcome-reason` is required whenever the realized number differs from the
estimate. That field is the single most valuable thing this table collects:
*why* was the estimate wrong.

Resolved findings are **final**. A correction is a new row, never a re-dated
resolution — re-dating moves already-reported money into a second reporting
window.

## Reading it

```bash
python3 -m outcome_ledger report --org-id betelgeuse
python3 -m outcome_ledger report --org-id betelgeuse --since 2026-08-01T00:00:00.000Z
python3 -m outcome_ledger report --org-id betelgeuse --json
```

Five answers, in order:

1. **Savings to date, per restaurant** — realized, applied, money-kind only.
   The renewal sentence and the guarantee measurement.
2. **Estimate accuracy** — realized vs estimated. Catches confident garbage.
3. **Top fix types by realized dollars** — the 80/20, ranked empirically.
4. **Load removed** — auto + approval-tier resolutions and operator minutes.
5. **Dismissal reasons** — the tuning backlog.

Windows are on `resolved_at` (when the outcome became known), half-open
`[since, until)`.

If a savings row shows `unmeasured` findings, say so when quoting the number:
those were confirmed applied without a confirmed figure, so the total is a
**floor**, not the whole story. Never round that away.

## The dashboard (how Chris sees it on his phone)

```bash
python3 -m outcome_ledger dashboard --org-id betelgeuse \
  --title "Betelgeuse Betelgeuse" --out /tmp/ledger.html
```

Then publish it with the Artifact tool. It is a static snapshot, so regenerate
and republish after any run that resolved something.

**The live link is
`https://claude.ai/code/artifact/66756570-9355-4144-9148-0ff4f0fc07cf`.**
Pass that as the Artifact tool's `url` so the page updates in place — Chris has
this link; publishing without it mints a new one and his bookmark goes stale.

## Hard limits

- Never write a realized figure the user has not confirmed.
- Never invent an estimate to fill a null.
- Never record a finding for a tenant that is not registered
  (`python3 -m outcome_ledger tenant`) — the foreign key will refuse it, and
  that refusal is the point: an orphan row vanishes from every read query with
  no error at all.
- A ledger failure must never block or alter the report an owner is waiting on.
  Deliver the report, then say the ledger write failed.
