-- outcome_ledger — SQLite schema (python3 stdlib sqlite3, no extensions).
--
-- One row = one finding and its life. A row is CREATED when an agent surfaces a
-- finding and UPDATED when the outcome resolves. It is never duplicated, because
-- the savings total is a SUM and a duplicate row is a lie about money.
--
-- The canonical PostgreSQL expression of this same logical schema lives in
-- migrations/0001_outcome_ledger.postgres.sql. tests/test_outcome_ledger.py
-- asserts the two do not drift.

PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;

-- ---------------------------------------------------------------------------
-- Tenants. There is no orgs/restaurants service yet, so the ledger keeps its
-- own registry and points a foreign key at it. Without this, a typo'd
-- restaurant_id creates an orphan row that vanishes from every read query with
-- no error at all — a silent undercount, which is the worst failure mode this
-- table has.
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS tenants (
    org_id         TEXT    NOT NULL,
    restaurant_id  TEXT    NOT NULL,
    display_name   TEXT    NOT NULL,
    -- A sentinel is a bucket that is not a restaurant: brand-level DMs,
    -- prospects. Flagged so a per-store savings comparison can exclude them
    -- instead of rendering "prospects" as if it were a third location.
    is_sentinel    INTEGER NOT NULL DEFAULT 0,
    timezone       TEXT    NOT NULL DEFAULT 'America/Chicago',
    created_at     TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),

    PRIMARY KEY (org_id, restaurant_id),
    CONSTRAINT ck_tenants_org_slug CHECK (
        length(org_id) BETWEEN 2 AND 64 AND org_id NOT GLOB '*[^a-z0-9_-]*'
    ),
    CONSTRAINT ck_tenants_restaurant_slug CHECK (
        length(restaurant_id) BETWEEN 2 AND 64
        AND restaurant_id NOT GLOB '*[^a-z0-9_-]*'
    ),
    CONSTRAINT ck_tenants_display_name CHECK (length(trim(display_name)) > 0),
    CONSTRAINT ck_tenants_is_sentinel CHECK (is_sentinel IN (0, 1))
);

-- ---------------------------------------------------------------------------
-- Ingest log. The agents already emit their findings as daily email; the
-- ingester turns those into rows. This records which messages have been read so
-- a re-run does not re-read (and re-pay to parse) the same ones.
--
-- It is NOT the deduplication mechanism — that is the ledger's own dedup key,
-- which holds even if the same email is processed twice. This is a cost and
-- watermark optimisation, and a record of which message each row came from.
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS ingest_log (
    message_id     TEXT NOT NULL PRIMARY KEY,   -- the Gmail message id
    org_id         TEXT NOT NULL,
    source         TEXT NOT NULL,               -- e.g. 'gmail'
    subject        TEXT NOT NULL,
    message_date   TEXT NOT NULL,
    findings_found INTEGER NOT NULL DEFAULT 0,
    ingested_at    TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    note           TEXT,

    CONSTRAINT ck_ingest_findings_nonneg CHECK (findings_found >= 0)
);

CREATE INDEX IF NOT EXISTS idx_ingest_log_date
    ON ingest_log (org_id, message_date DESC);

-- ---------------------------------------------------------------------------
-- The ledger.
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS outcome_ledger (
    id                       TEXT    NOT NULL,

    -- tenancy: on every row, from day one.
    org_id                   TEXT    NOT NULL,
    restaurant_id            TEXT    NOT NULL,

    agent                    TEXT    NOT NULL,
    finding_type             TEXT    NOT NULL,

    -- Written from constants.py at insert, immutable after. This is what makes
    -- "prospect projections never count as savings" and "the Monday
    -- retrospective is informational" actual constraints instead of prose in a
    -- design doc. See ck_ol_impact_kind_money / _minutes below.
    impact_kind              TEXT    NOT NULL,

    finding_summary          TEXT    NOT NULL,
    finding_detail           TEXT    NOT NULL DEFAULT '{}',
    recommended_action       TEXT    NOT NULL,
    load_tier                TEXT    NOT NULL,

    estimated_impact_cents   INTEGER,
    estimated_minutes_saved  INTEGER,

    status                   TEXT    NOT NULL DEFAULT 'open',
    outcome_reason           TEXT,
    dismissal_code           TEXT,

    -- Realized figures. NULL until the outcome is CONFIRMED. Never a copy of
    -- the estimate — ledger.resolve() takes them as separate arguments and the
    -- CLI has no flag that could carry an estimate across.
    --
    -- Sign: POSITIVE = money the restaurant did not spend (a saving).
    --       NEGATIVE = money it did spend.
    -- Recurrence: CUMULATIVE across every confirmed occurrence this row
    --       absorbed (see occurrence_count) — not the last night's figure.
    realized_impact_cents    INTEGER,
    realized_minutes_saved   INTEGER,

    surfaced_at              TEXT    NOT NULL,
    last_surfaced_at         TEXT    NOT NULL,
    occurrence_count         INTEGER NOT NULL DEFAULT 1,

    resolved_at              TEXT,
    resolved_by              TEXT,
    -- load_tier frozen at the moment of resolution. Query 4 groups on this,
    -- not on the live column, so re-tiering an open finding cannot retroactively
    -- turn manual work into "load removed".
    resolved_load_tier       TEXT,

    -- Traceability (guardrail #5): every row points back at the raw record it
    -- came from. NOT NULL by decision — the brief allows NULL, but a nullable
    -- source_ref both defeats the dedup index (NULL <> NULL) and makes the
    -- audit guarantee aspirational. Every shipped finding type has a
    -- deterministic shape; manual entries use manual:<who>:<date>:<slug>.
    source_ref               TEXT    NOT NULL,

    created_at               TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    updated_at               TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),

    CONSTRAINT pk_outcome_ledger PRIMARY KEY (id),
    CONSTRAINT fk_outcome_ledger_tenant
        FOREIGN KEY (org_id, restaurant_id) REFERENCES tenants (org_id, restaurant_id),

    -- identity -------------------------------------------------------------
    CONSTRAINT ck_ol_id_uuid CHECK (
        length(id) = 36
        AND id NOT GLOB '*[^0-9a-f-]*'
        AND id GLOB '[0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f]-[0-9a-f][0-9a-f][0-9a-f][0-9a-f]-[0-9a-f][0-9a-f][0-9a-f][0-9a-f]-[0-9a-f][0-9a-f][0-9a-f][0-9a-f]-[0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f]'
    ),

    -- enum domains ----------------------------------------------------------
    CONSTRAINT ck_ol_agent CHECK (
        agent IN ('payroll_guard','digest','reputation','prospect_scout','concierge','manual')
    ),
    CONSTRAINT ck_ol_load_tier CHECK (load_tier IN ('auto','approval','manual')),
    CONSTRAINT ck_ol_resolved_load_tier CHECK (
        resolved_load_tier IS NULL OR resolved_load_tier IN ('auto','approval','manual')
    ),
    CONSTRAINT ck_ol_status CHECK (
        status IN ('open','approved','applied','dismissed','expired')
    ),
    CONSTRAINT ck_ol_impact_kind CHECK (
        impact_kind IN ('money','minutes','both','none')
    ),
    CONSTRAINT ck_ol_dismissal_code CHECK (
        dismissal_code IS NULL OR dismissal_code IN (
            'not_a_problem','already_handled','known_exception','bad_data',
            'duplicate','not_worth_it','policy_decision','other'
        )
    ),

    -- finding_type shape. The closed set lives in constants.py; the DB enforces
    -- the shape so prose and dotted namespaces can never enter the GROUP BY key
    -- that ranks fix types.
    --
    -- NOTE: `NOT GLOB '*[^a-z0-9_]*'` is the character-class exclusion. The
    -- intuitive `GLOB '[a-z][a-z0-9_]*'` does NOT work: in GLOB, `*` matches any
    -- characters at all, so 'labor_leak.open_punch' and 'missed clockout!!!'
    -- both pass it.
    CONSTRAINT ck_ol_finding_type_shape CHECK (
        length(finding_type) BETWEEN 3 AND 64
        AND finding_type NOT GLOB '*[^a-z0-9_]*'
        AND finding_type GLOB '[a-z]*'
    ),

    CONSTRAINT ck_ol_summary_nonempty CHECK (length(trim(finding_summary)) > 0),
    CONSTRAINT ck_ol_action_nonempty  CHECK (length(trim(recommended_action)) > 0),
    CONSTRAINT ck_ol_source_ref_nonblank CHECK (length(trim(source_ref)) > 0),

    CONSTRAINT ck_ol_detail_json CHECK (
        json_valid(finding_detail) AND json_type(finding_detail) = 'object'
    ),

    -- No invented numbers: an estimate must say where it came from. Without
    -- this, estimate-accuracy scores a figure nobody can recompute.
    CONSTRAINT ck_ol_estimate_has_basis CHECK (
        (estimated_impact_cents IS NULL AND estimated_minutes_saved IS NULL)
        OR json_extract(finding_detail, '$.estimate_basis') IS NOT NULL
    ),

    -- impact_kind gates which columns may ever be non-NULL ------------------
    CONSTRAINT ck_ol_impact_kind_money CHECK (
        impact_kind IN ('money','both')
        OR (estimated_impact_cents IS NULL AND realized_impact_cents IS NULL)
    ),
    CONSTRAINT ck_ol_impact_kind_minutes CHECK (
        impact_kind IN ('minutes','both')
        OR (estimated_minutes_saved IS NULL AND realized_minutes_saved IS NULL)
    ),

    CONSTRAINT ck_ol_est_minutes_nonneg CHECK (
        estimated_minutes_saved IS NULL OR estimated_minutes_saved >= 0
    ),
    CONSTRAINT ck_ol_real_minutes_nonneg CHECK (
        realized_minutes_saved IS NULL OR realized_minutes_saved >= 0
    ),
    CONSTRAINT ck_ol_occurrence_positive CHECK (occurrence_count >= 1),

    -- timestamps: fixed-width ISO-8601 UTC, millisecond precision, exactly
    -- 24 chars. Fixed width matters because these are compared LEXICALLY and
    -- '.' < 'Z', so '...T00:00:00.000Z' sorts BEFORE '...T00:00:00Z' — mixing
    -- the two formats lets a row at a window boundary land in both the window
    -- that ends there and the one that starts there.
    CONSTRAINT ck_ol_surfaced_at_iso CHECK (
        length(surfaced_at) = 24
        AND surfaced_at GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9].[0-9][0-9][0-9]Z'
        AND datetime(surfaced_at) IS NOT NULL
    ),
    CONSTRAINT ck_ol_last_surfaced_at_iso CHECK (
        length(last_surfaced_at) = 24
        AND last_surfaced_at GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9].[0-9][0-9][0-9]Z'
        AND last_surfaced_at >= surfaced_at
    ),
    CONSTRAINT ck_ol_resolved_at_iso CHECK (
        resolved_at IS NULL OR (
            length(resolved_at) = 24
            AND resolved_at GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9].[0-9][0-9][0-9]Z'
            AND datetime(resolved_at) IS NOT NULL
            AND resolved_at >= surfaced_at
        )
    ),

    -- lifecycle -------------------------------------------------------------
    -- Leaving 'open' requires a timestamp, a name, and a frozen tier.
    CONSTRAINT ck_ol_resolution_shape CHECK (
        (status =  'open' AND resolved_at IS NULL AND resolved_by IS NULL
                          AND resolved_load_tier IS NULL)
     OR (status <> 'open' AND resolved_at IS NOT NULL
                          AND length(trim(coalesce(resolved_by,''))) > 0
                          AND resolved_load_tier IS NOT NULL)
    ),

    -- Dismissal is tuning gold — it needs a code to group on AND prose to read.
    CONSTRAINT ck_ol_dismissed_reason CHECK (
        status <> 'dismissed'
        OR (length(trim(coalesce(outcome_reason,''))) > 0
            AND dismissal_code IS NOT NULL)
    ),
    CONSTRAINT ck_ol_dismissal_code_only_dismissed CHECK (
        dismissal_code IS NULL OR status = 'dismissed'
    ),

    -- Realized figures exist only on 'applied'. This is the single constraint
    -- that keeps an estimate from being read as money in the bank.
    CONSTRAINT ck_ol_realized_only_when_applied CHECK (
        status = 'applied'
        OR (realized_impact_cents IS NULL AND realized_minutes_saved IS NULL)
    ),

    -- An applied row either carries a confirmed number, or explains in prose
    -- why it does not. "Posted it, didn't time myself" is an honest outcome;
    -- silently copying the estimate to fill the hole is not, so there is no
    -- path that does it.
    CONSTRAINT ck_ol_applied_has_outcome CHECK (
        status <> 'applied'
        OR realized_impact_cents IS NOT NULL
        OR realized_minutes_saved IS NOT NULL
        OR length(trim(coalesce(outcome_reason,''))) > 0
    ),

    -- Realized differs from estimate => say why. ('IS' is SQLite's null-safe
    -- equality, i.e. IS NOT DISTINCT FROM.)
    CONSTRAINT ck_ol_variance_reason CHECK (
        status <> 'applied'
        OR (realized_impact_cents  IS estimated_impact_cents
            AND realized_minutes_saved IS estimated_minutes_saved)
        OR length(trim(coalesce(outcome_reason,''))) > 0
    ),

    CONSTRAINT ck_ol_outcome_reason_nonblank CHECK (
        outcome_reason IS NULL OR length(trim(outcome_reason)) > 0
    )
);

-- ---------------------------------------------------------------------------
-- The dedup key. THIS is what stops the savings totals inflating.
--
-- org_id is in the key deliberately. Without it, two PrimeCost customers who
-- both have a location slugged 'montrose' collide, and an ON CONFLICT upsert
-- from tenant B silently overwrites tenant A's row — a cross-tenant leak with
-- no error anywhere.
-- ---------------------------------------------------------------------------
CREATE UNIQUE INDEX IF NOT EXISTS ux_outcome_ledger_dedup
    ON outcome_ledger (org_id, restaurant_id, finding_type, source_ref);

-- Indexes named in the brief.
CREATE INDEX IF NOT EXISTS idx_outcome_ledger_restaurant_surfaced
    ON outcome_ledger (restaurant_id, surfaced_at DESC);
CREATE INDEX IF NOT EXISTS idx_outcome_ledger_agent_finding_type
    ON outcome_ledger (agent, finding_type);
CREATE INDEX IF NOT EXISTS idx_outcome_ledger_status
    ON outcome_ledger (status);
CREATE INDEX IF NOT EXISTS idx_outcome_ledger_restaurant_status
    ON outcome_ledger (restaurant_id, status);
-- Serves the windowed savings queries.
CREATE INDEX IF NOT EXISTS idx_outcome_ledger_applied_resolved
    ON outcome_ledger (org_id, restaurant_id, resolved_at)
    WHERE status = 'applied';
-- Serves the prefix lookup that suppresses the missed_clockout/long_shift
-- double count.
CREATE INDEX IF NOT EXISTS idx_outcome_ledger_source_ref
    ON outcome_ledger (org_id, restaurant_id, source_ref);

-- ---------------------------------------------------------------------------
-- Triggers. Every one of these exists because the alternative is a wrong
-- number that nobody can detect afterwards.
-- ---------------------------------------------------------------------------

-- Identity, tenancy and first-surfaced are immutable. If any of these could
-- change, a row could be moved between tenants or off its dedup key.
DROP TRIGGER IF EXISTS trg_outcome_ledger_immutable;
CREATE TRIGGER trg_outcome_ledger_immutable
BEFORE UPDATE ON outcome_ledger
FOR EACH ROW
WHEN NEW.id            IS NOT OLD.id
  OR NEW.org_id        IS NOT OLD.org_id
  OR NEW.restaurant_id IS NOT OLD.restaurant_id
  OR NEW.agent         IS NOT OLD.agent
  OR NEW.finding_type  IS NOT OLD.finding_type
  OR NEW.impact_kind   IS NOT OLD.impact_kind
  OR NEW.source_ref    IS NOT OLD.source_ref
  OR NEW.surfaced_at   IS NOT OLD.surfaced_at
  OR NEW.created_at    IS NOT OLD.created_at
BEGIN
    SELECT RAISE(ABORT, 'outcome_ledger: identity/tenancy/dedup columns are immutable');
END;

-- A terminal row is finished. Nothing about its outcome may be rewritten —
-- most importantly resolved_at, because every read query windows on it, and
-- re-dating a resolution puts the same dollars in two monthly reports.
-- A correction is a new amendment row, never a re-dated resolution.
DROP TRIGGER IF EXISTS trg_outcome_ledger_terminal_frozen;
CREATE TRIGGER trg_outcome_ledger_terminal_frozen
BEFORE UPDATE ON outcome_ledger
FOR EACH ROW
WHEN OLD.status IN ('applied','dismissed','expired')
 AND (NEW.status                  IS NOT OLD.status
   OR NEW.resolved_at             IS NOT OLD.resolved_at
   OR NEW.resolved_by             IS NOT OLD.resolved_by
   OR NEW.resolved_load_tier      IS NOT OLD.resolved_load_tier
   OR NEW.realized_impact_cents   IS NOT OLD.realized_impact_cents
   OR NEW.realized_minutes_saved  IS NOT OLD.realized_minutes_saved
   OR NEW.outcome_reason          IS NOT OLD.outcome_reason
   OR NEW.dismissal_code          IS NOT OLD.dismissal_code
   OR NEW.estimated_impact_cents  IS NOT OLD.estimated_impact_cents
   OR NEW.estimated_minutes_saved IS NOT OLD.estimated_minutes_saved)
BEGIN
    SELECT RAISE(ABORT, 'outcome_ledger: resolved findings are final — record a correction as a new row');
END;

-- Statuses only move forward: open -> approved -> {applied,dismissed,expired}.
DROP TRIGGER IF EXISTS trg_outcome_ledger_status_forward;
CREATE TRIGGER trg_outcome_ledger_status_forward
BEFORE UPDATE OF status ON outcome_ledger
FOR EACH ROW
WHEN NEW.status <> OLD.status
 AND NOT (OLD.status = 'open'
          AND NEW.status IN ('approved','applied','dismissed','expired'))
 AND NOT (OLD.status = 'approved'
          AND NEW.status IN ('applied','dismissed','expired'))
BEGIN
    SELECT RAISE(ABORT, 'outcome_ledger: illegal status transition');
END;

-- Log at the time the outcome is known, never backfilled and never post-dated.
DROP TRIGGER IF EXISTS trg_outcome_ledger_no_future_resolve;
CREATE TRIGGER trg_outcome_ledger_no_future_resolve
BEFORE UPDATE ON outcome_ledger
FOR EACH ROW
WHEN NEW.resolved_at IS NOT NULL
 AND datetime(NEW.resolved_at) > datetime('now','+5 minutes')
BEGIN
    SELECT RAISE(ABORT, 'outcome_ledger: resolved_at may not be in the future');
END;

-- ---------------------------------------------------------------------------
-- The five read views (all-time, all tenants). The windowed, tenant-scoped
-- versions live in queries.py — a view cannot take parameters, and every number
-- Chris quotes is scoped to an org and a window.
-- ---------------------------------------------------------------------------

-- 1. Savings to date. Realized only, applied only, money-kind only.
DROP VIEW IF EXISTS v_savings_to_date;
CREATE VIEW v_savings_to_date AS
SELECT l.org_id,
       l.restaurant_id,
       t.display_name,
       COUNT(*)                                  AS applied_findings,
       SUM(l.realized_impact_cents)              AS realized_cents,
       SUM(CASE WHEN l.realized_impact_cents IS NULL THEN 1 ELSE 0 END)
                                                 AS unmeasured_findings
  FROM outcome_ledger l
  JOIN tenants t ON t.org_id = l.org_id AND t.restaurant_id = l.restaurant_id
 WHERE l.status = 'applied'
   AND l.impact_kind IN ('money','both')
 GROUP BY l.org_id, l.restaurant_id, t.display_name;

-- 2. Estimate accuracy. Only rows where BOTH numbers exist are comparable —
--    scoring a confirmed outcome against a missing estimate is not accuracy.
DROP VIEW IF EXISTS v_estimate_accuracy;
CREATE VIEW v_estimate_accuracy AS
SELECT org_id,
       finding_type,
       COUNT(*)                          AS comparable_findings,
       SUM(estimated_impact_cents)       AS estimated_cents,
       SUM(realized_impact_cents)        AS realized_cents,
       SUM(realized_impact_cents) - SUM(estimated_impact_cents)
                                         AS variance_cents,
       MAX(CASE WHEN estimated_impact_cents > realized_impact_cents
                THEN estimated_impact_cents - realized_impact_cents END)
                                         AS worst_overestimate_cents,
       MAX(CASE WHEN realized_impact_cents > estimated_impact_cents
                THEN realized_impact_cents - estimated_impact_cents END)
                                         AS worst_underestimate_cents
  FROM outcome_ledger
 WHERE status = 'applied'
   AND impact_kind IN ('money','both')
   AND estimated_impact_cents IS NOT NULL
   AND realized_impact_cents  IS NOT NULL
 GROUP BY org_id, finding_type;

-- 3. Top fix types by cumulative realized dollars.
DROP VIEW IF EXISTS v_top_fix_types;
CREATE VIEW v_top_fix_types AS
SELECT org_id,
       finding_type,
       COUNT(*)                     AS applied_findings,
       SUM(occurrence_count)        AS occurrences,
       SUM(realized_impact_cents)   AS realized_cents
  FROM outcome_ledger
 WHERE status = 'applied'
   AND impact_kind IN ('money','both')
   AND realized_impact_cents IS NOT NULL
 GROUP BY org_id, finding_type;

-- 4. Load removed. Grouped on the tier FROZEN at resolution.
DROP VIEW IF EXISTS v_load_removed;
CREATE VIEW v_load_removed AS
SELECT org_id,
       resolved_load_tier,
       COUNT(*)                     AS resolutions,
       SUM(realized_minutes_saved)  AS realized_minutes,
       SUM(CASE WHEN realized_minutes_saved IS NULL THEN 1 ELSE 0 END)
                                    AS unmeasured_resolutions
  FROM outcome_ledger
 WHERE status = 'applied'
   AND resolved_load_tier IN ('auto','approval')
   AND impact_kind IN ('minutes','both')
 GROUP BY org_id, resolved_load_tier;

-- 5. Dismissal reasons — the tuning backlog. Grouped on the code; the prose
--    is what you actually read.
DROP VIEW IF EXISTS v_dismissal_reasons;
CREATE VIEW v_dismissal_reasons AS
SELECT org_id,
       finding_type,
       dismissal_code,
       COUNT(*)              AS dismissals,
       SUM(occurrence_count) AS occurrences
  FROM outcome_ledger
 WHERE status = 'dismissed'
 GROUP BY org_id, finding_type, dismissal_code;
