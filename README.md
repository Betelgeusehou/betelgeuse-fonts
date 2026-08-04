# betelgeuse-fonts

Betelgeuse brand assets and the PrimeCost **outcome ledger**.

- `Mondeur.woff/woff2`, `Palmdale.woff/woff2` — the brand faces, used by the
  ledger dashboard and any other generated page.
- `outcome_ledger/` — the ledger itself (below).

---

# Outcome Ledger (v0)

One shared table every PrimeCost agent writes to when an outcome is known.
It is the product's memory, the renewal argument, and the tuning signal, all one
record:

> finding → recommended action → **did it happen** → **what did it actually save**

An agent that finds problems but never records whether the fix happened, and what
it saved, is a fancier alert. This is the closed loop.

## Quick start

```bash
python3 -m outcome_ledger import --allow-missing        # load the durable copy
python3 -m outcome_ledger types                         # the canonical finding types
python3 -m outcome_ledger report --org-id betelgeuse    # the five read queries
python3 -m unittest discover -s tests                   # 55 tests
```

No dependencies — python3 stdlib only.

## Where the data lives

| | |
|---|---|
| Working database | `$OUTCOME_LEDGER_DB`, else `~/PrimeCost/outcome_ledger.sqlite3` |
| **Durable record** | `data/outcome_ledger.jsonl`, committed to git |
| Canonical Postgres schema | `migrations/0001_outcome_ledger.postgres.sql` |

SQLite is the v0 engine because the agents are Claude skills with no backend to
talk to, and a ledger nobody can write to is worth nothing. The JSONL export is
what actually persists: containers are ephemeral, and git history doubles as the
ledger's audit trail — the cheapest possible proof that a row was written when
the outcome was known rather than quietly backfilled later.

`tests/test_outcome_ledger.py` fails if the SQLite and Postgres schemas drift
apart, so the migration stays honest until PrimeCost has a real database.

## The write path

```python
from outcome_ledger import connect, record_finding, resolve

conn = connect()
result = record_finding(
    conn,
    org_id="betelgeuse", restaurant_id="montrose",
    agent="payroll_guard", finding_type="missed_clockout",
    finding_summary="Melany clocked in 4:02pm and never clocked out.",
    recommended_action="Correct the out-time in Toast to 11:15pm.",
    source_ref="toast_punch:montrose:melany:2026-07-22:open",
    finding_detail={"leaked_minutes": 63,
                    "estimate_basis": "F-PG1: 63 min / 60 * $7.11/hr"},
    estimated_impact_cents=746,
)

resolve(conn, result.id, "applied", resolved_by="chris",
        realized_impact_cents=400,
        outcome_reason="she actually left at 10:40, not 11:15")
```

`record_finding` is idempotent on **`(org_id, restaurant_id, finding_type,
source_ref)`**. Agents re-run on trailing windows, so the same missed clock-out
surfaced two nights running updates one row and never creates a second. It
returns an `action`:

- `inserted` — new finding
- `updated` — same finding, seen again (dedup working)
- `noop_resolved` — already resolved, left untouched. **This is success. Do not
  retry it** — retrying it is how a settled finding gets recorded twice.

## The read path

Five queries, all tenant-scoped, all windowed half-open on `resolved_at` — when
the outcome became *known*, not when the finding was surfaced.

| # | Query | Answers |
|---|---|---|
| 1 | `savings_to_date` | The renewal sentence and the guarantee measurement |
| 2 | `estimate_accuracy` | Which findings looked good and weren't |
| 3 | `top_fix_types` | The 80/20, ranked empirically instead of guessed |
| 4 | `load_removed` | The §4a weight-removed metric, finally measurable |
| 5 | `dismissal_reasons` | The tuning backlog |

All five also exist as SQL views (`v_savings_to_date`, …) for all-time,
all-tenant reads. The parameterized versions in `queries.py` are what you want
for anything you would quote to a client.

## What keeps the numbers honest

The guardrails are constraints and triggers, not conventions. Prose in a design
doc is not a guardrail — every rule below has a test that proves it fails closed.

- **Realized is never an estimate.** `realized_*` exists only on `applied`, and
  no argument, flag, or fallback anywhere copies an estimate across. When the
  real number isn't known, the row says so in `outcome_reason` and the query
  reports the total as a **floor**.
- **Estimates must be recomputable.** Any estimate requires
  `finding_detail.estimate_basis` naming the formula and its inputs.
- **Every row traces to raw data.** `source_ref` is `NOT NULL` (the brief allows
  null; a nullable source_ref both defeats the dedup index — `NULL <> NULL`, so
  every such row is distinct — and makes the audit guarantee aspirational).
- **Money and minutes cannot mix.** `impact_kind` is written from the constants
  file and gates which columns may ever be non-null, so prospect projections and
  closed-week retrospectives cannot reach the savings number, and a payroll leak
  cannot be reported as "load removed".
- **Resolutions are final.** Terminal rows are frozen; re-dating one would put
  already-reported dollars into a second reporting window. A correction is a new
  row.
- **Multi-tenant from day one.** `org_id` is in the dedup key, so two customers
  who both slug a location `montrose` cannot collide. A `tenants` foreign key
  catches the typo'd id that would otherwise create an orphan row that vanishes
  from every query with no error at all.
- **Dismissals carry a code and prose.** Free text does not `GROUP BY`; "owner
  said it was fine" and "chris ok'd it" are one reason and two strings.

## Wired agents

| Agent | Skill | Writes |
|---|---|---|
| `payroll_guard` | `skills/labor-leak` | missed clock-outs, long shifts, schedule variances — 10 types |
| `reputation` | `skills/betelgeuse-reputation` | drafted replies, escalations, ops complaints — 6 types |
| `digest` | labor-budget | the Thursday gate and Monday report — 3 types |
| `prospect_scout` | prospect-scout | pipeline rows, impact-free by design — 6 types |
| `manual` | — | a human logging what no agent found |

`concierge` is reserved; no such skill exists. `ops_comp_spike` and
`invoice_price_drift` from the original brief are **reserved, not shipped** —
nothing ingests comps or invoices yet, and a finding type nothing writes is a
category that reads as zero forever. See `RESERVED_FINDING_TYPES` in
`constants.py` for the shapes to use when they land.

Install the skills by copying `skills/*` into `~/.claude/skills/`.

## Dashboard

```bash
python3 -m outcome_ledger dashboard --org-id betelgeuse \
    --title "Betelgeuse Betelgeuse" --out ledger.html
```

A single self-contained page (brand fonts embedded, light and dark) showing all
five queries.

Live: <https://claude.ai/code/artifact/66756570-9355-4144-9148-0ff4f0fc07cf>

Re-publish to **that URL** after any run that resolved something, so the link
Chris has keeps working.

## Not in v0

No UI beyond that page. No auto-write of realized outcomes from external
systems — `applied` is set by the approval flow or a human confirmation, in
keeping with the read-only + approval-tier posture. Auto-confirming realized
impact is a separately qualified capability.
