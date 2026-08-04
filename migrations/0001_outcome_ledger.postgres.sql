-- outcome_ledger — canonical PostgreSQL schema (PG 13+).
--
-- The shipped v0 engine is SQLite (outcome_ledger/schema.sql): agents run inside
-- Claude sessions with no backend to talk to, and a ledger nobody can write to
-- is worth nothing. This file is the same logical schema for the day PrimeCost
-- has a real database, and it is kept honest by tests/test_outcome_ledger.py,
-- which fails if the two column sets drift apart.
--
-- Deliberate choices worth knowing before you change them:
--
--   * org_id / restaurant_id are TEXT slugs, not uuids. There is no tenant
--     registry service to mint uuids against, and the ledger's own `tenants`
--     table plus a foreign key catches the failure that actually happens — a
--     typo'd id producing an orphan row that silently vanishes from every read
--     query. Slugs also keep the SQLite and Postgres schemas genuinely
--     interchangeable rather than nominally so.
--
--   * source_ref is NOT NULL. The brief allows NULL; a nullable source_ref both
--     defeats the dedup index (NULL <> NULL, so every such row is distinct) and
--     makes guardrail #5 aspirational. Every shipped finding type has a
--     deterministic shape.
--
--   * The dedup unique index includes org_id. Without it two customers who both
--     slug a location 'montrose' collide, and an upsert from one silently
--     overwrites the other's row.

BEGIN;

CREATE EXTENSION IF NOT EXISTS pgcrypto;   -- gen_random_uuid()

CREATE TABLE IF NOT EXISTS tenants (
    org_id         text        NOT NULL,
    restaurant_id  text        NOT NULL,
    display_name   text        NOT NULL,
    is_sentinel    boolean     NOT NULL DEFAULT false,
    timezone       text        NOT NULL DEFAULT 'America/Chicago',
    created_at     timestamptz NOT NULL DEFAULT now(),

    CONSTRAINT pk_tenants PRIMARY KEY (org_id, restaurant_id),
    CONSTRAINT ck_tenants_org_slug        CHECK (org_id ~ '^[a-z0-9_-]{2,64}$'),
    CONSTRAINT ck_tenants_restaurant_slug CHECK (restaurant_id ~ '^[a-z0-9_-]{2,64}$'),
    CONSTRAINT ck_tenants_display_name    CHECK (btrim(display_name) <> '')
);

CREATE TABLE IF NOT EXISTS outcome_ledger (
    id                       uuid        NOT NULL DEFAULT gen_random_uuid(),
    org_id                   text        NOT NULL,
    restaurant_id            text        NOT NULL,
    agent                    text        NOT NULL,
    finding_type             text        NOT NULL,
    impact_kind              text        NOT NULL,
    finding_summary          text        NOT NULL,
    finding_detail           jsonb       NOT NULL DEFAULT '{}'::jsonb,
    recommended_action       text        NOT NULL,
    load_tier                text        NOT NULL,
    estimated_impact_cents   integer,
    estimated_minutes_saved  integer,
    status                   text        NOT NULL DEFAULT 'open',
    outcome_reason           text,
    dismissal_code           text,
    realized_impact_cents    integer,
    realized_minutes_saved   integer,
    surfaced_at              timestamptz NOT NULL,
    last_surfaced_at         timestamptz NOT NULL,
    occurrence_count         integer     NOT NULL DEFAULT 1,
    resolved_at              timestamptz,
    resolved_by              text,
    resolved_load_tier       text,
    source_ref               text        NOT NULL,
    created_at               timestamptz NOT NULL DEFAULT now(),
    updated_at               timestamptz NOT NULL DEFAULT now(),

    CONSTRAINT pk_outcome_ledger PRIMARY KEY (id),
    CONSTRAINT fk_outcome_ledger_tenant
        FOREIGN KEY (org_id, restaurant_id) REFERENCES tenants (org_id, restaurant_id),

    CONSTRAINT ck_ol_agent CHECK (
        agent IN ('payroll_guard','digest','reputation','prospect_scout','concierge','manual')),
    CONSTRAINT ck_ol_load_tier CHECK (load_tier IN ('auto','approval','manual')),
    CONSTRAINT ck_ol_resolved_load_tier CHECK (
        resolved_load_tier IS NULL OR resolved_load_tier IN ('auto','approval','manual')),
    CONSTRAINT ck_ol_status CHECK (
        status IN ('open','approved','applied','dismissed','expired')),
    CONSTRAINT ck_ol_impact_kind CHECK (
        impact_kind IN ('money','minutes','both','none')),
    CONSTRAINT ck_ol_dismissal_code CHECK (
        dismissal_code IS NULL OR dismissal_code IN (
            'not_a_problem','already_handled','known_exception','bad_data',
            'duplicate','not_worth_it','policy_decision','other')),

    -- The canonical list lives in outcome_ledger/constants.py; the database
    -- enforces the shape so prose or a dotted namespace can never fragment the
    -- GROUP BY key that ranks fix types.
    CONSTRAINT ck_ol_finding_type_shape CHECK (finding_type ~ '^[a-z][a-z0-9_]{2,63}$'),

    CONSTRAINT ck_ol_summary_nonempty    CHECK (btrim(finding_summary) <> ''),
    CONSTRAINT ck_ol_action_nonempty     CHECK (btrim(recommended_action) <> ''),
    CONSTRAINT ck_ol_source_ref_nonblank CHECK (btrim(source_ref) <> ''),
    CONSTRAINT ck_ol_detail_object       CHECK (jsonb_typeof(finding_detail) = 'object'),

    -- No invented numbers: an estimate must say where it came from.
    CONSTRAINT ck_ol_estimate_has_basis CHECK (
        (estimated_impact_cents IS NULL AND estimated_minutes_saved IS NULL)
        OR finding_detail ? 'estimate_basis'),

    -- impact_kind gates which columns may ever be non-null. This is what keeps
    -- prospect projections and closed-week retrospectives out of the savings
    -- number instead of trusting prose in a design doc.
    CONSTRAINT ck_ol_impact_kind_money CHECK (
        impact_kind IN ('money','both')
        OR (estimated_impact_cents IS NULL AND realized_impact_cents IS NULL)),
    CONSTRAINT ck_ol_impact_kind_minutes CHECK (
        impact_kind IN ('minutes','both')
        OR (estimated_minutes_saved IS NULL AND realized_minutes_saved IS NULL)),

    CONSTRAINT ck_ol_est_minutes_nonneg CHECK (
        estimated_minutes_saved IS NULL OR estimated_minutes_saved >= 0),
    CONSTRAINT ck_ol_real_minutes_nonneg CHECK (
        realized_minutes_saved IS NULL OR realized_minutes_saved >= 0),
    CONSTRAINT ck_ol_occurrence_positive CHECK (occurrence_count >= 1),

    CONSTRAINT ck_ol_last_surfaced_after CHECK (last_surfaced_at >= surfaced_at),
    CONSTRAINT ck_ol_resolved_after_surfaced CHECK (
        resolved_at IS NULL OR resolved_at >= surfaced_at),

    CONSTRAINT ck_ol_resolution_shape CHECK (
        (status =  'open' AND resolved_at IS NULL AND resolved_by IS NULL
                          AND resolved_load_tier IS NULL)
     OR (status <> 'open' AND resolved_at IS NOT NULL
                          AND btrim(coalesce(resolved_by,'')) <> ''
                          AND resolved_load_tier IS NOT NULL)),

    CONSTRAINT ck_ol_dismissed_reason CHECK (
        status <> 'dismissed'
        OR (btrim(coalesce(outcome_reason,'')) <> '' AND dismissal_code IS NOT NULL)),
    CONSTRAINT ck_ol_dismissal_code_only_dismissed CHECK (
        dismissal_code IS NULL OR status = 'dismissed'),

    CONSTRAINT ck_ol_realized_only_when_applied CHECK (
        status = 'applied'
        OR (realized_impact_cents IS NULL AND realized_minutes_saved IS NULL)),

    CONSTRAINT ck_ol_applied_has_outcome CHECK (
        status <> 'applied'
        OR realized_impact_cents IS NOT NULL
        OR realized_minutes_saved IS NOT NULL
        OR btrim(coalesce(outcome_reason,'')) <> ''),

    CONSTRAINT ck_ol_variance_reason CHECK (
        status <> 'applied'
        OR (realized_impact_cents  IS NOT DISTINCT FROM estimated_impact_cents
            AND realized_minutes_saved IS NOT DISTINCT FROM estimated_minutes_saved)
        OR btrim(coalesce(outcome_reason,'')) <> ''),

    CONSTRAINT ck_ol_outcome_reason_nonblank CHECK (
        outcome_reason IS NULL OR btrim(outcome_reason) <> '')
);

COMMENT ON COLUMN outcome_ledger.realized_impact_cents IS
    'Confirmed outcome only, never a copy of the estimate. Positive = money not '
    'spent (a saving); negative = money spent. CUMULATIVE across every confirmed '
    'occurrence this row absorbed (see occurrence_count), not the last one seen.';
COMMENT ON COLUMN outcome_ledger.realized_minutes_saved IS
    'Confirmed HUMAN OPERATOR minutes not spent. Never employee clock minutes — '
    'a payroll leak is money, via the wage rate.';
COMMENT ON COLUMN outcome_ledger.resolved_at IS
    'When the outcome became known. Frozen once the row reaches a terminal '
    'status: re-dating a resolution puts already-reported dollars into a second '
    'reporting window.';
COMMENT ON COLUMN outcome_ledger.source_ref IS
    'Deterministic pointer to the originating raw record. Must be byte-identical '
    'when the same incident is re-derived on a trailing-window re-run — it is '
    'part of the dedup key.';

-- The dedup key. org_id included deliberately; see the header.
CREATE UNIQUE INDEX IF NOT EXISTS ux_outcome_ledger_dedup
    ON outcome_ledger (org_id, restaurant_id, finding_type, source_ref);

CREATE INDEX IF NOT EXISTS idx_outcome_ledger_restaurant_surfaced
    ON outcome_ledger (restaurant_id, surfaced_at DESC);
CREATE INDEX IF NOT EXISTS idx_outcome_ledger_agent_finding_type
    ON outcome_ledger (agent, finding_type);
CREATE INDEX IF NOT EXISTS idx_outcome_ledger_status
    ON outcome_ledger (status);
CREATE INDEX IF NOT EXISTS idx_outcome_ledger_restaurant_status
    ON outcome_ledger (restaurant_id, status);
CREATE INDEX IF NOT EXISTS idx_outcome_ledger_applied_resolved
    ON outcome_ledger (org_id, restaurant_id, resolved_at)
    WHERE status = 'applied';
-- text_pattern_ops so the prefix lookup that suppresses the
-- missed_clockout/long_shift double count can use this index.
CREATE INDEX IF NOT EXISTS idx_outcome_ledger_source_ref
    ON outcome_ledger (org_id, restaurant_id, source_ref text_pattern_ops);

-- ---------------------------------------------------------------------------
-- Guardrail triggers. Each one exists because the alternative is a wrong number
-- nobody can detect after the fact.
-- ---------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION outcome_ledger_guard() RETURNS trigger AS $$
BEGIN
    NEW.updated_at := now();

    IF NEW.id            IS DISTINCT FROM OLD.id
    OR NEW.org_id        IS DISTINCT FROM OLD.org_id
    OR NEW.restaurant_id IS DISTINCT FROM OLD.restaurant_id
    OR NEW.agent         IS DISTINCT FROM OLD.agent
    OR NEW.finding_type  IS DISTINCT FROM OLD.finding_type
    OR NEW.impact_kind   IS DISTINCT FROM OLD.impact_kind
    OR NEW.source_ref    IS DISTINCT FROM OLD.source_ref
    OR NEW.surfaced_at   IS DISTINCT FROM OLD.surfaced_at
    OR NEW.created_at    IS DISTINCT FROM OLD.created_at THEN
        RAISE EXCEPTION
            'outcome_ledger: identity/tenancy/dedup columns are immutable';
    END IF;

    IF OLD.status IN ('applied','dismissed','expired')
       AND (NEW.status                  IS DISTINCT FROM OLD.status
         OR NEW.resolved_at             IS DISTINCT FROM OLD.resolved_at
         OR NEW.resolved_by             IS DISTINCT FROM OLD.resolved_by
         OR NEW.resolved_load_tier      IS DISTINCT FROM OLD.resolved_load_tier
         OR NEW.realized_impact_cents   IS DISTINCT FROM OLD.realized_impact_cents
         OR NEW.realized_minutes_saved  IS DISTINCT FROM OLD.realized_minutes_saved
         OR NEW.outcome_reason          IS DISTINCT FROM OLD.outcome_reason
         OR NEW.dismissal_code          IS DISTINCT FROM OLD.dismissal_code
         OR NEW.estimated_impact_cents  IS DISTINCT FROM OLD.estimated_impact_cents
         OR NEW.estimated_minutes_saved IS DISTINCT FROM OLD.estimated_minutes_saved) THEN
        RAISE EXCEPTION
            'outcome_ledger: resolved findings are final — record a correction as a new row';
    END IF;

    IF NEW.status IS DISTINCT FROM OLD.status
       AND NOT (OLD.status = 'open'
                AND NEW.status IN ('approved','applied','dismissed','expired'))
       AND NOT (OLD.status = 'approved'
                AND NEW.status IN ('applied','dismissed','expired')) THEN
        RAISE EXCEPTION 'outcome_ledger: illegal status transition % -> %',
            OLD.status, NEW.status;
    END IF;

    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS trg_outcome_ledger_guard ON outcome_ledger;
CREATE TRIGGER trg_outcome_ledger_guard
    BEFORE UPDATE ON outcome_ledger
    FOR EACH ROW EXECUTE FUNCTION outcome_ledger_guard();

-- Outcomes are logged when they become known, never post-dated.
ALTER TABLE outcome_ledger
    DROP CONSTRAINT IF EXISTS ck_ol_resolved_not_future;
-- (Enforced in the application layer on both engines: a CHECK cannot reference
--  now() in Postgres, since CHECK expressions must be immutable.)

COMMIT;

-- ---------------------------------------------------------------------------
-- The five read views. Same semantics as outcome_ledger/schema.sql.
-- ---------------------------------------------------------------------------
CREATE OR REPLACE VIEW v_savings_to_date AS
SELECT l.org_id, l.restaurant_id, t.display_name,
       COUNT(*)                                   AS applied_findings,
       SUM(l.realized_impact_cents)               AS realized_cents,
       COUNT(*) FILTER (WHERE l.realized_impact_cents IS NULL)
                                                  AS unmeasured_findings
  FROM outcome_ledger l
  JOIN tenants t ON t.org_id = l.org_id AND t.restaurant_id = l.restaurant_id
 WHERE l.status = 'applied' AND l.impact_kind IN ('money','both')
 GROUP BY l.org_id, l.restaurant_id, t.display_name;

CREATE OR REPLACE VIEW v_estimate_accuracy AS
SELECT org_id, finding_type,
       COUNT(*)                       AS comparable_findings,
       SUM(estimated_impact_cents)    AS estimated_cents,
       SUM(realized_impact_cents)     AS realized_cents,
       SUM(realized_impact_cents) - SUM(estimated_impact_cents) AS variance_cents,
       MAX(estimated_impact_cents - realized_impact_cents)
           FILTER (WHERE estimated_impact_cents > realized_impact_cents)
                                      AS worst_overestimate_cents,
       MAX(realized_impact_cents - estimated_impact_cents)
           FILTER (WHERE realized_impact_cents > estimated_impact_cents)
                                      AS worst_underestimate_cents
  FROM outcome_ledger
 WHERE status = 'applied' AND impact_kind IN ('money','both')
   AND estimated_impact_cents IS NOT NULL AND realized_impact_cents IS NOT NULL
 GROUP BY org_id, finding_type;

CREATE OR REPLACE VIEW v_top_fix_types AS
SELECT org_id, finding_type,
       COUNT(*)                     AS applied_findings,
       SUM(occurrence_count)        AS occurrences,
       SUM(realized_impact_cents)   AS realized_cents
  FROM outcome_ledger
 WHERE status = 'applied' AND impact_kind IN ('money','both')
   AND realized_impact_cents IS NOT NULL
 GROUP BY org_id, finding_type;

CREATE OR REPLACE VIEW v_load_removed AS
SELECT org_id, resolved_load_tier,
       COUNT(*)                     AS resolutions,
       SUM(realized_minutes_saved)  AS realized_minutes,
       COUNT(*) FILTER (WHERE realized_minutes_saved IS NULL)
                                    AS unmeasured_resolutions
  FROM outcome_ledger
 WHERE status = 'applied' AND resolved_load_tier IN ('auto','approval')
   AND impact_kind IN ('minutes','both')
 GROUP BY org_id, resolved_load_tier;

CREATE OR REPLACE VIEW v_dismissal_reasons AS
SELECT org_id, finding_type, dismissal_code,
       COUNT(*)              AS dismissals,
       SUM(occurrence_count) AS occurrences
  FROM outcome_ledger
 WHERE status = 'dismissed'
 GROUP BY org_id, finding_type, dismissal_code;
