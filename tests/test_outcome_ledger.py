"""Tests for the outcome ledger.

The interesting tests here are the negative ones. A ledger that accepts a write
it should have refused does not fail loudly — it produces a plausible number
that is wrong, and nobody finds out until a client asks how it was calculated.

Run: python3 -m pytest tests/ -q      (or: python3 tests/test_outcome_ledger.py)
"""

from __future__ import annotations

import json
import sqlite3
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from outcome_ledger import constants, db, ledger, queries  # noqa: E402
from outcome_ledger.ledger import LedgerError  # noqa: E402

ORG = "betelgeuse"
MONTROSE = "montrose"
WASHINGTON = "washington"


def _iso(dt: datetime) -> str:
    return db.to_iso(dt)


def _days_ago(n: int) -> str:
    return _iso(datetime.now(timezone.utc) - timedelta(days=n))


class LedgerTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.conn = db.connect(":memory:")
        db.register_tenant(self.conn, ORG, MONTROSE, "Betelgeuse Montrose")
        db.register_tenant(self.conn, ORG, WASHINGTON, "Betelgeuse Washington")
        db.register_tenant(self.conn, ORG, "brand", "Betelgeuse (brand)",
                           is_sentinel=True)

    def tearDown(self) -> None:
        self.conn.close()

    # -- helpers ------------------------------------------------------------
    def clockout(self, *, restaurant=MONTROSE, employee="melany",
                 date="2026-07-22", cents=746, surfaced_at=None, org=ORG):
        return ledger.record_finding(
            self.conn,
            org_id=org,
            restaurant_id=restaurant,
            agent="payroll_guard",
            finding_type="missed_clockout",
            finding_summary=f"{employee} clocked in and never clocked out on {date}.",
            recommended_action="Correct the out-time in Toast to 11:15pm.",
            source_ref=f"toast_punch:{restaurant}:{employee}:{date}:open",
            finding_detail={
                "employee": employee,
                "business_date": date,
                "leaked_minutes": 63,
                "estimate_basis": "F-PG1: 63 min / 60 * $7.11/hr",
            },
            estimated_impact_cents=cents,
            surfaced_at=surfaced_at,
        )

    def review(self, *, restaurant=MONTROSE, hash12="a1b2c3d4e5f6"):
        return ledger.record_finding(
            self.conn,
            org_id=ORG,
            restaurant_id=restaurant,
            agent="reputation",
            finding_type="review_reply",
            finding_summary="Drafted a reply to a 5-star Google review.",
            recommended_action="Approve and post the drafted reply.",
            source_ref=f"review:google:{restaurant}:jdoe:2026-07-30:{hash12}",
            finding_detail={"platform": "google", "rating": 5},
        )


class TestDedup(LedgerTestCase):
    """(restaurant_id, finding_type, source_ref) is load-bearing."""

    def test_resurfacing_updates_one_row(self):
        first = self.clockout(surfaced_at=_days_ago(2))
        second = self.clockout(surfaced_at=_days_ago(1))
        self.assertEqual(first.id, second.id)
        self.assertEqual(first.action, "inserted")
        self.assertEqual(second.action, "updated")
        count = self.conn.execute("SELECT COUNT(*) FROM outcome_ledger").fetchone()[0]
        self.assertEqual(count, 1, "a re-surface must never mint a second row")

    def test_occurrence_count_tracks_days_not_runs(self):
        self.clockout(surfaced_at=_days_ago(2))
        same_day = self.clockout(surfaced_at=_days_ago(2))
        self.assertEqual(same_day.occurrence_count, 1,
                         "two runs on one business day is one occurrence")
        next_day = self.clockout(surfaced_at=_days_ago(1))
        self.assertEqual(next_day.occurrence_count, 2)

    def test_resurfacing_never_clobbers_a_resolved_row(self):
        rec = self.clockout(surfaced_at=_days_ago(2))
        ledger.resolve(self.conn, rec.id, "applied", resolved_by="chris",
                       realized_impact_cents=746)
        again = self.clockout(surfaced_at=_days_ago(1))
        self.assertEqual(again.action, "noop_resolved")
        row = ledger.get(self.conn, rec.id)
        self.assertEqual(row["status"], "applied")
        self.assertEqual(row["realized_impact_cents"], 746)

    def test_dedup_is_scoped_by_org(self):
        db.register_tenant(self.conn, "othercorp", MONTROSE, "Other Montrose")
        mine = self.clockout()
        theirs = self.clockout(org="othercorp")
        self.assertNotEqual(mine.id, theirs.id,
                            "two customers sharing a location slug must not collide")

    def test_dedup_is_scoped_by_restaurant(self):
        a = self.clockout(restaurant=MONTROSE)
        b = self.clockout(restaurant=WASHINGTON)
        self.assertNotEqual(a.id, b.id)

    def test_source_ref_is_required(self):
        with self.assertRaises(LedgerError):
            ledger.record_finding(
                self.conn, org_id=ORG, restaurant_id=MONTROSE,
                agent="payroll_guard", finding_type="missed_clockout",
                finding_summary="x", recommended_action="y", source_ref="   ",
            )


class TestNoInventedNumbers(LedgerTestCase):
    def test_estimate_requires_a_basis(self):
        with self.assertRaises(LedgerError) as ctx:
            ledger.record_finding(
                self.conn, org_id=ORG, restaurant_id=MONTROSE,
                agent="payroll_guard", finding_type="missed_clockout",
                finding_summary="x", recommended_action="y",
                source_ref="toast_punch:montrose:x:2026-07-22:open",
                estimated_impact_cents=500,
                finding_detail={"employee": "x"},
            )
        self.assertIn("estimate_basis", str(ctx.exception))

    def test_estimate_is_never_copied_into_realized(self):
        rec = self.clockout(cents=746)
        row = ledger.get(self.conn, rec.id)
        self.assertEqual(row["estimated_impact_cents"], 746)
        self.assertIsNone(row["realized_impact_cents"])
        # and there is no argument anywhere that would do it
        import inspect
        sig = inspect.signature(ledger.resolve)
        self.assertNotIn("copy_estimate", sig.parameters)

    def test_projection_types_cannot_carry_dollars(self):
        with self.assertRaises(LedgerError) as ctx:
            ledger.record_finding(
                self.conn, org_id=ORG, restaurant_id="brand",
                agent="prospect_scout", finding_type="prospect_identified",
                finding_summary="A venue in the band.", recommended_action="Walk in.",
                source_ref="tabc:12345678901:001",
                estimated_impact_cents=2_400_00,
                finding_detail={"estimate_basis": "what-if 5 points"},
            )
        self.assertIn("impact_kind", str(ctx.exception))

    def test_informational_types_cannot_carry_dollars(self):
        with self.assertRaises(LedgerError):
            ledger.record_finding(
                self.conn, org_id=ORG, restaurant_id=MONTROSE,
                agent="digest", finding_type="labor_variance_week",
                finding_summary="Week ran over.", recommended_action="Note it.",
                source_ref="labor_week:montrose:2026-W30:hourly",
                estimated_impact_cents=50_000,
                finding_detail={"estimate_basis": "actual minus budget"},
            )

    def test_money_type_cannot_carry_minutes(self):
        with self.assertRaises(LedgerError):
            ledger.record_finding(
                self.conn, org_id=ORG, restaurant_id=MONTROSE,
                agent="payroll_guard", finding_type="missed_clockout",
                finding_summary="x", recommended_action="y",
                source_ref="toast_punch:montrose:z:2026-07-22:open",
                estimated_minutes_saved=30,
                finding_detail={"estimate_basis": "made up"},
            )

    def test_unknown_finding_type_is_refused(self):
        with self.assertRaises(ValueError):
            ledger.record_finding(
                self.conn, org_id=ORG, restaurant_id=MONTROSE,
                agent="payroll_guard", finding_type="missed_clock_out",
                finding_summary="x", recommended_action="y", source_ref="a:b",
            )

    def test_reserved_finding_type_says_why(self):
        with self.assertRaises(ValueError) as ctx:
            constants.finding_type_spec("invoice_price_drift")
        self.assertIn("RESERVED", str(ctx.exception))

    def test_finding_type_must_match_its_agent(self):
        with self.assertRaises(LedgerError):
            ledger.record_finding(
                self.conn, org_id=ORG, restaurant_id=MONTROSE,
                agent="digest", finding_type="missed_clockout",
                finding_summary="x", recommended_action="y",
                source_ref="toast_punch:montrose:q:2026-07-22:open",
            )


class TestResolution(LedgerTestCase):
    def test_dismissal_requires_reason_and_code(self):
        rec = self.clockout()
        with self.assertRaises(LedgerError):
            ledger.resolve(self.conn, rec.id, "dismissed", resolved_by="chris")
        with self.assertRaises(LedgerError):
            ledger.resolve(self.conn, rec.id, "dismissed", resolved_by="chris",
                           outcome_reason="she did clock out, Toast lagged")
        row = ledger.resolve(self.conn, rec.id, "dismissed", resolved_by="chris",
                             outcome_reason="she did clock out, Toast lagged",
                             dismissal_code="bad_data")
        self.assertEqual(row["status"], "dismissed")

    def test_variance_from_estimate_requires_a_reason(self):
        rec = self.clockout(cents=746)
        with self.assertRaises(LedgerError) as ctx:
            ledger.resolve(self.conn, rec.id, "applied", resolved_by="chris",
                           realized_impact_cents=400)
        self.assertIn("differs from the estimate", str(ctx.exception))
        row = ledger.resolve(self.conn, rec.id, "applied", resolved_by="chris",
                             realized_impact_cents=400,
                             outcome_reason="she actually left at 10:40, not 11:15")
        self.assertEqual(row["realized_impact_cents"], 400)

    def test_matching_estimate_needs_no_reason(self):
        rec = self.clockout(cents=746)
        row = ledger.resolve(self.conn, rec.id, "applied", resolved_by="chris",
                             realized_impact_cents=746)
        self.assertEqual(row["status"], "applied")

    def test_applied_without_a_number_needs_an_explanation(self):
        rec = self.review()
        with self.assertRaises(LedgerError) as ctx:
            ledger.resolve(self.conn, rec.id, "applied", resolved_by="chris")
        self.assertIn("outcome_reason", str(ctx.exception))
        row = ledger.resolve(self.conn, rec.id, "applied", resolved_by="chris",
                             outcome_reason="posted; drafting time not measured")
        self.assertEqual(row["status"], "applied")
        self.assertIsNone(row["realized_minutes_saved"])

    def test_realized_only_on_applied(self):
        rec = self.clockout()
        with self.assertRaises(LedgerError):
            ledger.resolve(self.conn, rec.id, "approved", resolved_by="chris",
                           realized_impact_cents=746)

    def test_terminal_rows_are_final(self):
        rec = self.clockout()
        ledger.resolve(self.conn, rec.id, "applied", resolved_by="chris",
                       realized_impact_cents=746)
        with self.assertRaises(LedgerError) as ctx:
            ledger.resolve(self.conn, rec.id, "applied", resolved_by="chris",
                           realized_impact_cents=900, outcome_reason="correction")
        self.assertIn("final", str(ctx.exception))

    def test_resolved_at_cannot_be_rewritten_by_raw_sql(self):
        """Re-dating a resolution moves already-reported money into a second
        reporting window, so it must fail even from raw SQL."""
        rec = self.clockout(surfaced_at=_days_ago(3))
        ledger.resolve(self.conn, rec.id, "applied", resolved_by="chris",
                       realized_impact_cents=746, resolved_at=_days_ago(2))
        with self.assertRaises(sqlite3.IntegrityError):
            self.conn.execute(
                "UPDATE outcome_ledger SET resolved_at = ? WHERE id = ?",
                (_days_ago(1), rec.id),
            )
        self.assertEqual(ledger.get(self.conn, rec.id)["resolved_at"][:10],
                         _days_ago(2)[:10])

    def test_a_resolved_finding_cannot_reopen(self):
        rec = self.clockout()
        ledger.resolve(self.conn, rec.id, "dismissed", resolved_by="chris",
                       outcome_reason="not real", dismissal_code="not_a_problem")
        with self.assertRaises(sqlite3.IntegrityError):
            self.conn.execute(
                "UPDATE outcome_ledger SET status='open' WHERE id = ?", (rec.id,)
            )

    def test_approval_then_applied_is_allowed(self):
        rec = self.review()
        ledger.resolve(self.conn, rec.id, "approved", resolved_by="chris")
        row = ledger.resolve(self.conn, rec.id, "applied", resolved_by="chris",
                             realized_minutes_saved=6,
                             outcome_reason="posted; timed at 6 min")
        self.assertEqual(row["status"], "applied")
        self.assertEqual(row["resolved_load_tier"], "approval")

    def test_resolution_freezes_the_load_tier(self):
        rec = self.review()
        ledger.resolve(self.conn, rec.id, "applied", resolved_by="chris",
                       realized_minutes_saved=6,
                       outcome_reason="posted; timed at 6 min")
        self.conn.execute(
            "UPDATE outcome_ledger SET load_tier='auto' WHERE id=?", (rec.id,))
        row = ledger.get(self.conn, rec.id)
        self.assertEqual(row["resolved_load_tier"], "approval",
                         "re-tiering must not rewrite history")

    def test_resolved_at_may_not_be_in_the_future(self):
        rec = self.clockout()
        future = _iso(datetime.now(timezone.utc) + timedelta(days=1))
        with self.assertRaises(sqlite3.IntegrityError):
            ledger.resolve(self.conn, rec.id, "applied", resolved_by="chris",
                           realized_impact_cents=746, resolved_at=future)

    def test_resolved_by_is_required(self):
        rec = self.clockout()
        with self.assertRaises(LedgerError):
            ledger.resolve(self.conn, rec.id, "applied", resolved_by="  ",
                           realized_impact_cents=746)


class TestTenancy(LedgerTestCase):
    def test_unknown_tenant_is_refused(self):
        with self.assertRaises(sqlite3.IntegrityError):
            self.clockout(restaurant="montroze")  # a typo, not a restaurant

    def test_queries_never_cross_orgs(self):
        db.register_tenant(self.conn, "othercorp", MONTROSE, "Other Montrose")
        mine = self.clockout(cents=746)
        theirs = self.clockout(org="othercorp", cents=999_99)
        ledger.resolve(self.conn, mine.id, "applied", resolved_by="chris",
                       realized_impact_cents=746)
        ledger.resolve(self.conn, theirs.id, "applied", resolved_by="them",
                       realized_impact_cents=999_99)
        rows = queries.savings_to_date(self.conn, ORG)
        self.assertEqual(sum(r["realized_cents"] for r in rows), 746)

    def test_identity_columns_are_immutable(self):
        rec = self.clockout()
        for column, value in [("org_id", "othercorp"),
                              ("restaurant_id", WASHINGTON),
                              ("finding_type", "long_shift"),
                              ("source_ref", "toast_punch:x:y:z:open")]:
            with self.subTest(column=column):
                with self.assertRaises(sqlite3.IntegrityError):
                    self.conn.execute(
                        f"UPDATE outcome_ledger SET {column}=? WHERE id=?",
                        (value, rec.id),
                    )


class TestSchemaShape(LedgerTestCase):
    def test_finding_type_shape_rejects_dotted_and_prose(self):
        """The naive GLOB '[a-z][a-z0-9_]*' accepts both of these."""
        for bad in ("labor_leak.open_punch", "missed clockout!!! DROP", "Missed"):
            with self.subTest(value=bad):
                with self.assertRaises(sqlite3.IntegrityError):
                    self.conn.execute(
                        """INSERT INTO outcome_ledger (id, org_id, restaurant_id,
                             agent, finding_type, impact_kind, finding_summary,
                             recommended_action, load_tier, status, surfaced_at,
                             last_surfaced_at, source_ref)
                           VALUES ('11111111-2222-3333-4444-555555555555', ?, ?,
                             'payroll_guard', ?, 'money', 's', 'a', 'manual',
                             'open', ?, ?, 'x:y')""",
                        (ORG, MONTROSE, bad, _days_ago(1), _days_ago(1)),
                    )

    def test_timestamps_are_fixed_width(self):
        rec = self.clockout()
        row = ledger.get(self.conn, rec.id)
        for column in ("surfaced_at", "last_surfaced_at", "created_at", "updated_at"):
            with self.subTest(column=column):
                self.assertEqual(len(row[column]), 24, row[column])
                self.assertTrue(row[column].endswith("Z"))

    def test_offset_timestamps_are_normalized_not_rejected(self):
        rec = self.clockout(surfaced_at="2026-07-22T17:02:00-05:00")
        row = ledger.get(self.conn, rec.id)
        self.assertEqual(row["surfaced_at"], "2026-07-22T22:02:00.000Z")

    def test_naive_timestamp_is_refused(self):
        with self.assertRaises(ValueError):
            self.clockout(surfaced_at="2026-07-22T17:02:00")

    def test_finding_detail_must_be_a_json_object(self):
        with self.assertRaises(LedgerError):
            ledger.record_finding(
                self.conn, org_id=ORG, restaurant_id=MONTROSE,
                agent="payroll_guard", finding_type="missed_clockout",
                finding_summary="x", recommended_action="y",
                source_ref="toast_punch:montrose:w:2026-07-22:open",
                finding_detail="[1,2,3]",
            )

    def test_every_shipped_finding_type_is_writable(self):
        """A type in the constants file that the schema rejects is a category
        that silently reads as zero forever."""
        for i, (name, spec) in enumerate(constants.FINDING_TYPES.items()):
            with self.subTest(finding_type=name):
                rec = ledger.record_finding(
                    self.conn, org_id=ORG,
                    restaurant_id="brand" if spec["agent"] == "prospect_scout" else MONTROSE,
                    agent=spec["agent"], finding_type=name,
                    finding_summary=spec["meaning"],
                    recommended_action="Review it.",
                    source_ref=f"synthetic:{i}:{name}",
                )
                self.assertEqual(rec.action, "inserted")


class TestLookup(LedgerTestCase):
    def test_prefix_lookup_finds_the_sibling_incident(self):
        """The missed_clockout / long_shift double count is caught here."""
        self.clockout(employee="melany", date="2026-07-22")
        hits = ledger.lookup(
            self.conn, org_id=ORG, restaurant_id=MONTROSE,
            source_ref_prefix="toast_punch:montrose:melany:2026-07-22",
        )
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0]["finding_type"], "missed_clockout")

    def test_lookup_is_scoped_and_not_a_wildcard(self):
        self.clockout(employee="melany", date="2026-07-22")
        self.assertEqual(
            ledger.lookup(self.conn, org_id=ORG, restaurant_id=WASHINGTON,
                          source_ref_prefix="toast_punch:montrose:melany"),
            [],
        )
        self.assertEqual(
            ledger.lookup(self.conn, org_id=ORG, restaurant_id=MONTROSE,
                          source_ref_prefix="toast_punch:%"),
            [],
        )


class TestReadQueries(LedgerTestCase):
    def _applied(self, cents, restaurant=MONTROSE, employee="a", date="2026-07-22",
                 resolved_days_ago=1):
        rec = self.clockout(restaurant=restaurant, employee=employee, date=date,
                            cents=cents, surfaced_at=_days_ago(resolved_days_ago + 1))
        ledger.resolve(self.conn, rec.id, "applied", resolved_by="chris",
                       realized_impact_cents=cents,
                       resolved_at=_days_ago(resolved_days_ago))
        return rec

    def test_savings_counts_only_applied_realized(self):
        self._applied(746, employee="a")
        self.clockout(employee="b", cents=500)                      # open
        rec = self.clockout(employee="c", cents=900)
        ledger.resolve(self.conn, rec.id, "dismissed", resolved_by="chris",
                       outcome_reason="not real", dismissal_code="not_a_problem")
        rows = queries.savings_to_date(self.conn, ORG)
        self.assertEqual(sum(r["realized_cents"] for r in rows), 746)

    def test_savings_window_is_half_open(self):
        self._applied(100, employee="a", resolved_days_ago=5)
        self._applied(200, employee="b", resolved_days_ago=1)
        rows = queries.savings_to_date(self.conn, ORG, since=_days_ago(3))
        self.assertEqual(sum(r["realized_cents"] for r in rows), 200)

    def test_savings_excludes_sentinels_by_default(self):
        rec = self.review(restaurant="brand")
        ledger.resolve(self.conn, rec.id, "applied", resolved_by="chris",
                       realized_minutes_saved=6,
                       outcome_reason="posted; timed")
        rows = queries.savings_to_date(self.conn, ORG)
        self.assertEqual([r["restaurant_id"] for r in rows], [])

    def test_minutes_never_leak_into_savings(self):
        rec = self.review()
        ledger.resolve(self.conn, rec.id, "applied", resolved_by="chris",
                       realized_minutes_saved=6, outcome_reason="posted; timed")
        rows = queries.savings_to_date(self.conn, ORG)
        self.assertEqual(sum(r["realized_cents"] for r in rows), 0)

    def test_unmeasured_applied_rows_are_flagged(self):
        rec = self.clockout(cents=746)
        ledger.resolve(self.conn, rec.id, "applied", resolved_by="chris",
                       outcome_reason="fixed in Toast; exact dollars not recomputed")
        rows = queries.savings_to_date(self.conn, ORG)
        self.assertEqual(rows[0]["unmeasured_findings"], 1)
        self.assertEqual(rows[0]["realized_cents"], 0)

    def test_estimate_accuracy_only_compares_pairs(self):
        rec = self.clockout(employee="a", cents=746)
        ledger.resolve(self.conn, rec.id, "applied", resolved_by="chris",
                       realized_impact_cents=400, outcome_reason="left earlier")
        rec2 = self.clockout(employee="b", cents=500)
        ledger.resolve(self.conn, rec2.id, "applied", resolved_by="chris",
                       outcome_reason="fixed; dollars not recomputed")
        row = queries.estimate_accuracy(self.conn, ORG)[0]
        self.assertEqual(row["comparable_findings"], 1)
        self.assertEqual(row["uncomparable_findings"], 1)
        self.assertEqual(row["estimated_cents"], 746)
        self.assertEqual(row["realized_cents"], 400)
        self.assertEqual(row["worst_overestimate_cents"], 346)
        self.assertIsNone(row["worst_underestimate_cents"])

    def test_top_fix_types_carries_the_window_total(self):
        self._applied(746, employee="a")
        self._applied(254, employee="b")
        rows = queries.top_fix_types(self.conn, ORG)
        self.assertEqual(rows[0]["finding_type"], "missed_clockout")
        self.assertEqual(rows[0]["realized_cents"], 1000)
        self.assertEqual(rows[0]["window_total_cents"], 1000)

    def test_load_removed_uses_the_frozen_tier(self):
        rec = self.review()
        ledger.resolve(self.conn, rec.id, "applied", resolved_by="chris",
                       realized_minutes_saved=6, outcome_reason="posted; timed")
        rows = queries.load_removed(self.conn, ORG)
        self.assertEqual(rows[0]["load_tier"], "approval")
        self.assertEqual(rows[0]["resolutions"], 1)
        self.assertEqual(rows[0]["realized_minutes"], 6)

    def test_load_removed_excludes_manual_tier(self):
        rec = self.clockout()
        ledger.resolve(self.conn, rec.id, "applied", resolved_by="chris",
                       realized_impact_cents=746)
        self.assertEqual(queries.load_removed(self.conn, ORG), [])

    def test_dismissal_reasons_group_on_the_code(self):
        for i, code in enumerate(["bad_data", "bad_data", "already_handled"]):
            rec = self.clockout(employee=f"e{i}")
            ledger.resolve(self.conn, rec.id, "dismissed", resolved_by="chris",
                           outcome_reason=f"reason {i}", dismissal_code=code)
        rows = queries.dismissal_reasons(self.conn, ORG)
        by_code = {r["dismissal_code"]: r["dismissals"] for r in rows}
        self.assertEqual(by_code, {"bad_data": 2, "already_handled": 1})

    def test_report_totals_agree_with_the_query(self):
        self._applied(746, employee="a")
        self._applied(254, employee="b", restaurant=WASHINGTON)
        data = queries.report(self.conn, ORG)
        self.assertEqual(data["savings_total_cents"], 1000)
        self.assertEqual(len(data["savings_to_date"]), 2)


class TestViewsMatchQueries(LedgerTestCase):
    def test_view_and_query_agree(self):
        rec = self.clockout(cents=746)
        ledger.resolve(self.conn, rec.id, "applied", resolved_by="chris",
                       realized_impact_cents=746)
        view = self.conn.execute(
            "SELECT SUM(realized_cents) AS c FROM v_savings_to_date WHERE org_id=?",
            (ORG,),
        ).fetchone()["c"]
        query = sum(r["realized_cents"] for r in queries.savings_to_date(self.conn, ORG))
        self.assertEqual(view, query)

    def test_all_five_views_exist(self):
        names = {r["name"] for r in self.conn.execute(
            "SELECT name FROM sqlite_master WHERE type='view'")}
        self.assertEqual(names, {
            "v_savings_to_date", "v_estimate_accuracy", "v_top_fix_types",
            "v_load_removed", "v_dismissal_reasons",
        })


class TestPortability(unittest.TestCase):
    """The Postgres migration must express the same logical schema."""

    def setUp(self) -> None:
        root = Path(__file__).resolve().parent.parent
        self.sqlite_sql = (root / "outcome_ledger" / "schema.sql").read_text()
        self.pg_sql = (root / "migrations" / "0001_outcome_ledger.postgres.sql").read_text()

    def test_column_sets_match(self):
        import re

        conn = db.connect(":memory:")
        try:
            live = {r["name"] for r in
                    conn.execute("PRAGMA table_info(outcome_ledger)")}
        finally:
            conn.close()

        body = self.pg_sql.split("CREATE TABLE IF NOT EXISTS outcome_ledger (", 1)[1]
        body = body.split("\n    CONSTRAINT", 1)[0]
        pg = set(re.findall(
            r"^\s{4}([a-z_]+)\s+(?:uuid|text|jsonb|integer|timestamptz|boolean)\b",
            body, re.M))

        self.assertEqual(live, pg,
                         "SQLite and Postgres schemas have drifted apart")

    def test_both_define_the_org_scoped_dedup_key(self):
        for sql in (self.sqlite_sql, self.pg_sql):
            self.assertIn("ux_outcome_ledger_dedup", sql)
            idx = sql.split("ux_outcome_ledger_dedup", 1)[1][:200]
            for column in ("org_id", "restaurant_id", "finding_type", "source_ref"):
                self.assertIn(column, idx)


class TestExportImport(LedgerTestCase):
    def test_roundtrip_preserves_rows(self):
        import tempfile
        from outcome_ledger.__main__ import main

        rec = self.clockout(cents=746)
        ledger.resolve(self.conn, rec.id, "applied", resolved_by="chris",
                       realized_impact_cents=746)
        with tempfile.TemporaryDirectory() as tmp:
            src_db = Path(tmp) / "a.sqlite3"
            dst_db = Path(tmp) / "b.sqlite3"
            jsonl = Path(tmp) / "ledger.jsonl"

            src = db.connect(src_db)
            db.register_tenant(src, ORG, MONTROSE, "Betelgeuse Montrose")
            r = ledger.record_finding(
                src, org_id=ORG, restaurant_id=MONTROSE, agent="payroll_guard",
                finding_type="missed_clockout", finding_summary="x",
                recommended_action="y",
                source_ref="toast_punch:montrose:m:2026-07-22:open",
                finding_detail={"estimate_basis": "F-PG1"},
                estimated_impact_cents=746)
            ledger.resolve(src, r.id, "applied", resolved_by="chris",
                           realized_impact_cents=746)
            src.close()

            self.assertEqual(main(["--db", str(src_db), "export", "--out", str(jsonl)]), 0)
            self.assertEqual(main(["--db", str(dst_db), "import", "--path", str(jsonl)]), 0)

            dst = db.connect(dst_db)
            rows = queries.savings_to_date(dst, ORG)
            self.assertEqual(sum(x["realized_cents"] for x in rows), 746)
            dst.close()


class TestDashboard(LedgerTestCase):
    def test_renders_with_no_data(self):
        from outcome_ledger import dashboard
        html_out = dashboard.render(queries.report(self.conn, ORG))
        self.assertIn("$0.00", html_out)
        self.assertIn("No applied money findings yet.", html_out)

    def test_escapes_untrusted_text(self):
        from outcome_ledger import dashboard
        rec = ledger.record_finding(
            self.conn, org_id=ORG, restaurant_id=MONTROSE, agent="reputation",
            finding_type="review_reply",
            finding_summary="<script>alert(1)</script>",
            recommended_action="post it",
            source_ref="review:google:montrose:x:2026-07-30:abc123abc123")
        ledger.resolve(self.conn, rec.id, "dismissed", resolved_by="chris",
                       outcome_reason="<img src=x onerror=alert(1)>",
                       dismissal_code="other")
        html_out = dashboard.render(queries.report(self.conn, ORG))
        # Review text and reviewer-supplied prose reach this page. It must land
        # as inert text, never as live markup.
        self.assertNotIn("<script>", html_out)
        self.assertNotIn("<img", html_out)
        self.assertIn("&lt;img src=x onerror=alert(1)&gt;", html_out)


if __name__ == "__main__":
    unittest.main(verbosity=2)
