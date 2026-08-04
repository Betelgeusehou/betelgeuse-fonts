"""The write path: two helpers, and the rules that keep the numbers honest.

    record_finding(...)  -> a finding is surfaced        (creates or refreshes)
    resolve(...)         -> an outcome is known          (ends the row's life)

Everything else in this module exists to make one of the inherited guardrails
impossible to violate by accident rather than merely discouraged in prose.
"""

from __future__ import annotations

import json
import sqlite3
import uuid
from dataclasses import dataclass

from . import constants
from .db import connect, now_iso, normalize_timestamp, parse_iso  # noqa: F401


class LedgerError(Exception):
    """A write that would put a wrong number in the ledger."""


#: What record_finding() actually did. Callers need to tell these apart:
#: a `noop_resolved` is a SUCCESS (the finding is already accounted for), and
#: retrying it as if it were a failure is how a resolved finding gets
#: re-recorded and double counted.
RECORD_ACTIONS = ("inserted", "updated", "noop_resolved")


@dataclass(frozen=True)
class RecordResult:
    id: str
    action: str
    occurrence_count: int

    def __str__(self) -> str:  # what the CLI prints
        return self.id


def _dumps(detail: dict | str | None) -> str:
    if detail is None:
        return "{}"
    if isinstance(detail, str):
        parsed = json.loads(detail)
        if not isinstance(parsed, dict):
            raise LedgerError("finding_detail must be a JSON object")
        return json.dumps(parsed, sort_keys=True)
    if not isinstance(detail, dict):
        raise LedgerError("finding_detail must be a JSON object")
    return json.dumps(detail, sort_keys=True, default=str)


def record_finding(
    conn: sqlite3.Connection,
    *,
    org_id: str,
    restaurant_id: str,
    agent: str,
    finding_type: str,
    finding_summary: str,
    recommended_action: str,
    source_ref: str,
    finding_detail: dict | str | None = None,
    estimated_impact_cents: int | None = None,
    estimated_minutes_saved: int | None = None,
    load_tier: str | None = None,
    surfaced_at: str | None = None,
) -> RecordResult:
    """Record that an agent surfaced a finding. Returns the row id.

    Idempotent on ``(org_id, restaurant_id, finding_type, source_ref)``. Agents
    re-run on trailing windows, so the same missed clock-out surfaced two nights
    running must UPDATE one row and never create a second — a duplicate row is
    double-counted the moment either copy is applied.

    A finding that has already been resolved is left completely alone: a
    re-surface must not erase a confirmed outcome, and must not reopen it.
    """
    spec = constants.finding_type_spec(finding_type)

    if agent != spec["agent"]:
        raise LedgerError(
            f"finding_type {finding_type!r} belongs to agent {spec['agent']!r}, "
            f"not {agent!r}. If this is genuinely a different agent's finding, "
            "it needs its own finding_type."
        )
    if load_tier is None:
        load_tier = spec["load_tier"]
    if load_tier not in constants.LOAD_TIERS:
        raise LedgerError(f"unknown load_tier {load_tier!r}")

    impact_kind = spec["impact_kind"]
    if estimated_impact_cents is not None and impact_kind not in ("money", "both"):
        raise LedgerError(
            f"{finding_type!r} is impact_kind={impact_kind!r} and may not carry a "
            f"dollar estimate. {spec['estimate_basis']}"
        )
    if estimated_minutes_saved is not None and impact_kind not in ("minutes", "both"):
        raise LedgerError(
            f"{finding_type!r} is impact_kind={impact_kind!r} and may not carry a "
            f"minutes estimate. {spec['estimate_basis']}"
        )

    detail = json.loads(_dumps(finding_detail))
    if (estimated_impact_cents is not None or estimated_minutes_saved is not None) \
            and not str(detail.get("estimate_basis", "")).strip():
        raise LedgerError(
            "an estimate needs finding_detail.estimate_basis naming the formula "
            "and its inputs. An unrecomputable estimate is an invented number, "
            f"and estimate-accuracy would score it as if it meant something. "
            f"Expected basis for {finding_type!r}: {spec['estimate_basis']}"
        )
    detail_json = json.dumps(detail, sort_keys=True)

    surfaced = normalize_timestamp(surfaced_at) if surfaced_at else now_iso()
    source_ref = source_ref.strip()
    if not source_ref:
        raise LedgerError(
            "source_ref is required: every row must trace back to the raw record "
            f"it came from. Expected shape: {spec['source_ref_shape']}"
        )

    conn.execute("BEGIN IMMEDIATE")
    try:
        existing = conn.execute(
            """
            SELECT id, status, occurrence_count, surfaced_at, last_surfaced_at
              FROM outcome_ledger
             WHERE org_id = ? AND restaurant_id = ? AND finding_type = ?
               AND source_ref = ?
            """,
            (org_id, restaurant_id, finding_type, source_ref),
        ).fetchone()

        if existing is None:
            row_id = str(uuid.uuid4())
            conn.execute(
                """
                INSERT INTO outcome_ledger (
                    id, org_id, restaurant_id, agent, finding_type, impact_kind,
                    finding_summary, finding_detail, recommended_action, load_tier,
                    estimated_impact_cents, estimated_minutes_saved,
                    status, surfaced_at, last_surfaced_at, occurrence_count,
                    source_ref, created_at, updated_at
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,'open',?,?,1,?,?,?)
                """,
                (
                    row_id, org_id, restaurant_id, agent, finding_type, impact_kind,
                    finding_summary, detail_json, recommended_action, load_tier,
                    estimated_impact_cents, estimated_minutes_saved,
                    surfaced, surfaced, source_ref, now_iso(), now_iso(),
                ),
            )
            result = RecordResult(row_id, "inserted", 1)

        elif existing["status"] != "open":
            # Already approved or finished. Refreshing it would either reopen a
            # confirmed outcome or overwrite the estimate a realized figure was
            # measured against. Leave it exactly as it is.
            result = RecordResult(
                existing["id"], "noop_resolved", existing["occurrence_count"]
            )

        else:
            # A genuine re-surface. occurrence_count tracks distinct DAYS the
            # finding was seen, so re-running the same audit twice in one day
            # does not inflate it — the source_ref is per business date, so a
            # same-day re-run is the same occurrence, not a new one.
            same_day = existing["last_surfaced_at"][:10] == surfaced[:10]
            occurrences = existing["occurrence_count"] + (0 if same_day else 1)
            conn.execute(
                """
                UPDATE outcome_ledger
                   SET finding_summary         = ?,
                       finding_detail          = ?,
                       recommended_action      = ?,
                       load_tier               = ?,
                       estimated_impact_cents  = ?,
                       estimated_minutes_saved = ?,
                       last_surfaced_at        = MAX(last_surfaced_at, ?),
                       occurrence_count        = ?,
                       updated_at              = ?
                 WHERE id = ? AND status = 'open'
                """,
                (
                    finding_summary, detail_json, recommended_action, load_tier,
                    estimated_impact_cents, estimated_minutes_saved,
                    surfaced, occurrences, now_iso(), existing["id"],
                ),
            )
            result = RecordResult(existing["id"], "updated", occurrences)

        conn.execute("COMMIT")
        return result
    except Exception:
        conn.execute("ROLLBACK")
        raise


def resolve(
    conn: sqlite3.Connection,
    finding_id: str,
    status: str,
    *,
    resolved_by: str,
    realized_impact_cents: int | None = None,
    realized_minutes_saved: int | None = None,
    outcome_reason: str | None = None,
    dismissal_code: str | None = None,
    resolved_at: str | None = None,
) -> sqlite3.Row:
    """Record that a finding's outcome is now known. Returns the resolved row.

    `realized_*` are only ever the CONFIRMED outcome. There is deliberately no
    argument, flag, or fallback anywhere in this module that copies an estimate
    into a realized column: the estimate is what we guessed, and the whole
    reason this table exists is to find out how often the guess was wrong.
    """
    if status not in constants.STATUSES or status == "open":
        raise LedgerError(
            f"resolve() moves a finding OUT of open; got status={status!r}"
        )

    row = conn.execute(
        "SELECT * FROM outcome_ledger WHERE id = ?", (finding_id,)
    ).fetchone()
    if row is None:
        raise LedgerError(f"no finding with id {finding_id!r}")

    if row["status"] in constants.TERMINAL_STATUSES:
        raise LedgerError(
            f"finding {finding_id} is already {row['status']} "
            f"(resolved {row['resolved_at']} by {row['resolved_by']}). Resolved "
            "findings are final — re-dating one moves money that has already "
            "been reported into a second reporting window. Record a correction "
            "as a new finding."
        )
    if row["status"] == "approved" and status == "approved":
        raise LedgerError(f"finding {finding_id} is already approved")

    if not str(resolved_by or "").strip():
        raise LedgerError(
            "resolved_by is required — 'system' for an auto-tier resolution, "
            "otherwise the person who confirmed it"
        )

    reason = (outcome_reason or "").strip() or None

    if status == "dismissed":
        if not reason:
            raise LedgerError(
                "a dismissal needs outcome_reason. Why the agent was wrong is "
                "the single most valuable tuning signal this table collects; a "
                "dismissal without one teaches nothing."
            )
        if dismissal_code not in constants.DISMISSAL_CODES:
            raise LedgerError(
                "a dismissal needs a dismissal_code to group on (free text does "
                f"not GROUP BY). One of: {', '.join(constants.DISMISSAL_CODES)}"
            )
    elif dismissal_code is not None:
        raise LedgerError("dismissal_code applies only to a dismissal")

    if status != "applied" and (
        realized_impact_cents is not None or realized_minutes_saved is not None
    ):
        raise LedgerError(
            "realized figures belong only on 'applied' — that is the moment the "
            f"money or the time is real. Got status={status!r}."
        )

    if status == "applied":
        kind = row["impact_kind"]
        if realized_impact_cents is not None and kind not in ("money", "both"):
            raise LedgerError(
                f"{row['finding_type']!r} is impact_kind={kind!r} and may not "
                "carry a dollar outcome"
            )
        if realized_minutes_saved is not None and kind not in ("minutes", "both"):
            raise LedgerError(
                f"{row['finding_type']!r} is impact_kind={kind!r} and may not "
                "carry a minutes outcome"
            )
        measured = (
            realized_impact_cents is not None or realized_minutes_saved is not None
        )
        if not measured and not reason:
            raise LedgerError(
                "an applied finding needs either a confirmed number or an "
                "outcome_reason saying why there isn't one (e.g. 'posted, "
                "drafting time not measured'). Leaving it blank and letting the "
                "estimate stand in is exactly what this table exists to prevent."
            )
        differs = (
            realized_impact_cents != row["estimated_impact_cents"]
            or realized_minutes_saved != row["estimated_minutes_saved"]
        )
        if differs and not reason:
            raise LedgerError(
                "the realized figure differs from the estimate, so outcome_reason "
                "is required: why was the estimate wrong? "
                f"(estimated {row['estimated_impact_cents']}c / "
                f"{row['estimated_minutes_saved']}min, realized "
                f"{realized_impact_cents}c / {realized_minutes_saved}min)"
            )

    resolved = normalize_timestamp(resolved_at) if resolved_at else now_iso()
    if resolved < row["surfaced_at"]:
        raise LedgerError(
            f"resolved_at {resolved} precedes surfaced_at {row['surfaced_at']}"
        )

    conn.execute("BEGIN IMMEDIATE")
    try:
        conn.execute(
            """
            UPDATE outcome_ledger
               SET status                  = ?,
                   outcome_reason          = ?,
                   dismissal_code          = ?,
                   realized_impact_cents   = ?,
                   realized_minutes_saved  = ?,
                   resolved_at             = ?,
                   resolved_by             = ?,
                   resolved_load_tier      = load_tier,
                   updated_at              = ?
             WHERE id = ?
            """,
            (
                status, reason, dismissal_code,
                realized_impact_cents, realized_minutes_saved,
                resolved, resolved_by.strip(), now_iso(), finding_id,
            ),
        )
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise

    return conn.execute(
        "SELECT * FROM outcome_ledger WHERE id = ?", (finding_id,)
    ).fetchone()


def lookup(
    conn: sqlite3.Connection,
    *,
    org_id: str,
    restaurant_id: str,
    source_ref_prefix: str,
    finding_types: tuple[str, ...] | None = None,
) -> list[sqlite3.Row]:
    """Find existing findings whose source_ref starts with a prefix, any status.

    This is the precedence check that stops one incident being counted twice.
    A forgotten clock-out shows up as ``missed_clockout`` on the night it
    happens and, once a manager closes it with a guess, as ``long_shift`` the
    next morning — two finding types, two source_refs, one incident and one set
    of dollars. Writers call this before recording the secondary type.
    """
    sql = """
        SELECT * FROM outcome_ledger
         WHERE org_id = ? AND restaurant_id = ?
           AND source_ref >= ? AND source_ref < ?
    """
    # Range scan rather than LIKE so the index is usable and '%' or '_' inside a
    # source_ref cannot act as a wildcard.
    params: list = [org_id, restaurant_id, source_ref_prefix, source_ref_prefix + "￿"]
    if finding_types:
        sql += f" AND finding_type IN ({','.join('?' * len(finding_types))})"
        params.extend(finding_types)
    return conn.execute(sql + " ORDER BY surfaced_at", params).fetchall()


def get(conn: sqlite3.Connection, finding_id: str) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT * FROM outcome_ledger WHERE id = ?", (finding_id,)
    ).fetchone()
