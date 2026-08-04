"""The read path — the five things the ledger exists to answer.

Every query here is scoped to an org and windowed on ``resolved_at``, because
that is when an outcome became KNOWN. Windowing on ``surfaced_at`` instead would
credit a month with money that was confirmed in a later one.

Windows are half-open ``[since, until)``. Two adjacent months share a boundary
string, so a finding resolved exactly at midnight on the 1st lands in exactly one
of them.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field
from typing import Any

# money-kind rows are the only rows that may ever be read as savings.
_MONEY = "l.impact_kind IN ('money','both')"
_MINUTES = "l.impact_kind IN ('minutes','both')"


@dataclass
class _Filter:
    sql: list[str] = field(default_factory=list)
    params: list[Any] = field(default_factory=list)

    def add(self, clause: str, *params: Any) -> None:
        self.sql.append(clause)
        self.params.extend(params)

    @property
    def where(self) -> str:
        return " AND ".join(self.sql)


def _scope(
    org_id: str,
    restaurant_id: str | None,
    since: str | None,
    until: str | None,
    include_sentinels: bool,
    *,
    time_column: str = "l.resolved_at",
) -> _Filter:
    f = _Filter()
    f.add("l.org_id = ?", org_id)
    if restaurant_id:
        f.add("l.restaurant_id = ?", restaurant_id)
    elif not include_sentinels:
        # A sentinel bucket (brand-level DMs, the prospect pipeline) is not a
        # restaurant. Left in, it renders on a per-store comparison as though it
        # were a third location.
        f.add("t.is_sentinel = 0")
    if since:
        f.add(f"{time_column} >= ?", since)
    if until:
        f.add(f"{time_column} < ?", until)
    return f


def savings_to_date(
    conn: sqlite3.Connection,
    org_id: str,
    *,
    restaurant_id: str | None = None,
    since: str | None = None,
    until: str | None = None,
    include_sentinels: bool = False,
) -> list[sqlite3.Row]:
    """1. Realized savings per restaurant — the renewal sentence.

    Applied rows only, realized figures only, money-kind findings only. This is
    the number the guarantee is measured on, so it never touches an estimate.

    ``unmeasured_findings`` is a tripwire, not decoration: if it is non-zero the
    total is a FLOOR, because those findings were confirmed applied without a
    confirmed number.
    """
    f = _scope(org_id, restaurant_id, since, until, include_sentinels)
    f.add("l.status = 'applied'")
    f.add(_MONEY)
    return conn.execute(
        f"""
        SELECT l.restaurant_id,
               t.display_name,
               COUNT(*)                                AS applied_findings,
               COALESCE(SUM(l.realized_impact_cents),0) AS realized_cents,
               SUM(CASE WHEN l.realized_impact_cents IS NULL THEN 1 ELSE 0 END)
                                                        AS unmeasured_findings
          FROM outcome_ledger l
          JOIN tenants t
            ON t.org_id = l.org_id AND t.restaurant_id = l.restaurant_id
         WHERE {f.where}
         GROUP BY l.restaurant_id, t.display_name
         ORDER BY realized_cents DESC
        """,
        f.params,
    ).fetchall()


def estimate_accuracy(
    conn: sqlite3.Connection,
    org_id: str,
    *,
    restaurant_id: str | None = None,
    since: str | None = None,
    until: str | None = None,
    include_sentinels: bool = False,
) -> list[sqlite3.Row]:
    """2. Realized vs estimated on applied rows — catches confident garbage.

    Only rows carrying BOTH numbers are comparable. Scoring a confirmed outcome
    against a missing estimate is not accuracy, it is noise, so those rows are
    counted separately in ``uncomparable_findings`` rather than silently folded
    in at zero.
    """
    f = _scope(org_id, restaurant_id, since, until, include_sentinels)
    f.add("l.status = 'applied'")
    f.add(_MONEY)
    return conn.execute(
        f"""
        SELECT l.finding_type,
               SUM(CASE WHEN l.estimated_impact_cents IS NOT NULL
                         AND l.realized_impact_cents  IS NOT NULL
                        THEN 1 ELSE 0 END)              AS comparable_findings,
               SUM(CASE WHEN l.estimated_impact_cents IS NULL
                          OR l.realized_impact_cents  IS NULL
                        THEN 1 ELSE 0 END)              AS uncomparable_findings,
               SUM(CASE WHEN l.estimated_impact_cents IS NOT NULL
                         AND l.realized_impact_cents  IS NOT NULL
                        THEN l.estimated_impact_cents END) AS estimated_cents,
               SUM(CASE WHEN l.estimated_impact_cents IS NOT NULL
                         AND l.realized_impact_cents  IS NOT NULL
                        THEN l.realized_impact_cents END)  AS realized_cents,
               MAX(CASE WHEN l.estimated_impact_cents > l.realized_impact_cents
                        THEN l.estimated_impact_cents - l.realized_impact_cents END)
                                                        AS worst_overestimate_cents,
               MAX(CASE WHEN l.realized_impact_cents > l.estimated_impact_cents
                        THEN l.realized_impact_cents - l.estimated_impact_cents END)
                                                        AS worst_underestimate_cents
          FROM outcome_ledger l
          JOIN tenants t
            ON t.org_id = l.org_id AND t.restaurant_id = l.restaurant_id
         WHERE {f.where}
         GROUP BY l.finding_type
         ORDER BY comparable_findings DESC, l.finding_type
        """,
        f.params,
    ).fetchall()


def top_fix_types(
    conn: sqlite3.Connection,
    org_id: str,
    *,
    restaurant_id: str | None = None,
    since: str | None = None,
    until: str | None = None,
    include_sentinels: bool = False,
    limit: int | None = None,
) -> list[sqlite3.Row]:
    """3. Fix types ranked by cumulative realized dollars — the empirical 80/20.

    ``window_total_cents`` rides along on every row so a caller can render
    "top N of M" honestly. Shares are NOT computed here: with a negative-value
    fix type in the mix the denominator shrinks and naive shares exceed 100%.
    """
    f = _scope(org_id, restaurant_id, since, until, include_sentinels)
    f.add("l.status = 'applied'")
    f.add(_MONEY)
    f.add("l.realized_impact_cents IS NOT NULL")
    sql = f"""
        SELECT l.finding_type,
               l.agent,
               COUNT(*)                        AS applied_findings,
               SUM(l.occurrence_count)         AS occurrences,
               SUM(l.realized_impact_cents)    AS realized_cents,
               SUM(SUM(l.realized_impact_cents)) OVER ()  AS window_total_cents,
               COUNT(*) OVER ()                AS finding_types_in_window
          FROM outcome_ledger l
          JOIN tenants t
            ON t.org_id = l.org_id AND t.restaurant_id = l.restaurant_id
         WHERE {f.where}
         GROUP BY l.finding_type, l.agent
         ORDER BY realized_cents DESC
    """
    params = list(f.params)
    if limit:
        sql += " LIMIT ?"
        params.append(limit)
    return conn.execute(sql, params).fetchall()


def load_removed(
    conn: sqlite3.Connection,
    org_id: str,
    *,
    restaurant_id: str | None = None,
    since: str | None = None,
    until: str | None = None,
    include_sentinels: bool = True,
) -> list[sqlite3.Row]:
    """4. Weight removed — the §4a metric, finally measurable.

    Counts resolutions at the auto and approval tiers, grouped on the tier
    FROZEN at resolution time. Re-tiering a still-open finding therefore cannot
    retroactively convert manual work into "load removed".

    Sentinels are included by default here: brand-level DMs and prospect
    one-sheets are real work that really got removed, even though the bucket
    they hang off is not a restaurant.
    """
    f = _scope(org_id, restaurant_id, since, until, include_sentinels)
    f.add("l.status = 'applied'")
    f.add("l.resolved_load_tier IN ('auto','approval')")
    f.add(_MINUTES)
    return conn.execute(
        f"""
        SELECT l.resolved_load_tier              AS load_tier,
               COUNT(*)                          AS resolutions,
               COALESCE(SUM(l.realized_minutes_saved),0) AS realized_minutes,
               SUM(CASE WHEN l.realized_minutes_saved IS NULL THEN 1 ELSE 0 END)
                                                 AS unmeasured_resolutions
          FROM outcome_ledger l
          JOIN tenants t
            ON t.org_id = l.org_id AND t.restaurant_id = l.restaurant_id
         WHERE {f.where}
         GROUP BY l.resolved_load_tier
         ORDER BY l.resolved_load_tier
        """,
        f.params,
    ).fetchall()


def dismissal_reasons(
    conn: sqlite3.Connection,
    org_id: str,
    *,
    restaurant_id: str | None = None,
    since: str | None = None,
    until: str | None = None,
    include_sentinels: bool = True,
) -> list[sqlite3.Row]:
    """5. Why findings got rejected — the tuning backlog.

    Ranked on ``dismissal_code`` because free text does not GROUP BY. The prose
    is what you actually read, so a sample of it comes along on each row.
    """
    f = _scope(org_id, restaurant_id, since, until, include_sentinels)
    f.add("l.status = 'dismissed'")
    return conn.execute(
        f"""
        SELECT l.finding_type,
               l.agent,
               l.dismissal_code,
               COUNT(*)                       AS dismissals,
               SUM(l.occurrence_count)        AS occurrences,
               MIN(l.outcome_reason)          AS example_reason
          FROM outcome_ledger l
          JOIN tenants t
            ON t.org_id = l.org_id AND t.restaurant_id = l.restaurant_id
         WHERE {f.where}
         GROUP BY l.finding_type, l.agent, l.dismissal_code
         ORDER BY dismissals DESC, l.finding_type
        """,
        f.params,
    ).fetchall()


def open_findings(
    conn: sqlite3.Connection,
    org_id: str,
    *,
    restaurant_id: str | None = None,
    include_sentinels: bool = True,
) -> list[sqlite3.Row]:
    """Everything still waiting on a human. Not one of the five, but the queue
    the five are fed by — and an open row that never resolves is a finding the
    ledger will never learn anything from."""
    f = _scope(org_id, restaurant_id, None, None, include_sentinels)
    f.add("l.status IN ('open','approved')")
    return conn.execute(
        f"""
        SELECT l.*, t.display_name
          FROM outcome_ledger l
          JOIN tenants t
            ON t.org_id = l.org_id AND t.restaurant_id = l.restaurant_id
         WHERE {f.where}
         ORDER BY l.surfaced_at
        """,
        f.params,
    ).fetchall()


def report(
    conn: sqlite3.Connection,
    org_id: str,
    *,
    restaurant_id: str | None = None,
    since: str | None = None,
    until: str | None = None,
) -> dict:
    """All five queries plus the open queue, as plain dicts."""
    kw = dict(restaurant_id=restaurant_id, since=since, until=until)
    rows = lambda rs: [dict(r) for r in rs]  # noqa: E731
    savings = rows(savings_to_date(conn, org_id, **kw))
    return {
        "org_id": org_id,
        "restaurant_id": restaurant_id,
        "window": {"since": since, "until": until},
        "savings_to_date": savings,
        "savings_total_cents": sum(r["realized_cents"] for r in savings),
        "savings_unmeasured": sum(r["unmeasured_findings"] for r in savings),
        "estimate_accuracy": rows(estimate_accuracy(conn, org_id, **kw)),
        "top_fix_types": rows(top_fix_types(conn, org_id, **kw)),
        "load_removed": rows(load_removed(conn, org_id, **kw)),
        "dismissal_reasons": rows(dismissal_reasons(conn, org_id, **kw)),
        "open_findings": rows(open_findings(conn, org_id, restaurant_id=restaurant_id)),
    }
