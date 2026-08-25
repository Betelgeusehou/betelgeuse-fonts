"""CLI for the outcome ledger — how the agent skills talk to it.

    python3 -m outcome_ledger record --json '{...}'
    python3 -m outcome_ledger resolve --id <id> --status applied --resolved-by chris \
        --realized-impact-cents 746 --outcome-reason "manager corrected to 11:15pm"
    python3 -m outcome_ledger lookup --restaurant-id montrose --prefix toast_punch:...
    python3 -m outcome_ledger report --org-id betelgeuse --since 2026-08-01T00:00:00.000Z

Run from the repository root, or with the repository on PYTHONPATH.
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from pathlib import Path

from . import constants, dashboard, db, ledger, queries

_EXPORT_DEFAULT = Path(__file__).resolve().parent.parent / "data" / "outcome_ledger.jsonl"


def _rows(rs) -> list[dict]:
    return [dict(r) for r in rs]


def _print_json(obj) -> None:
    print(json.dumps(obj, indent=2, sort_keys=True, default=str))


def _money(cents: int | None) -> str:
    if cents is None:
        return "—"
    return f"${cents / 100:,.2f}"


# --- commands ---------------------------------------------------------------

def cmd_record(conn: sqlite3.Connection, args) -> int:
    payload = json.loads(args.json) if args.json else json.load(sys.stdin)
    if isinstance(payload, dict):
        payload = [payload]

    results = []
    for item in payload:
        result = ledger.record_finding(conn, **item)
        results.append(
            {"id": result.id, "action": result.action,
             "occurrence_count": result.occurrence_count,
             "finding_type": item.get("finding_type"),
             "source_ref": item.get("source_ref")}
        )

    if args.quiet:
        for r in results:
            print(r["id"])
    else:
        _print_json(results if len(results) > 1 else results[0])
    return 0


def cmd_resolve(conn: sqlite3.Connection, args) -> int:
    row = ledger.resolve(
        conn,
        args.id,
        args.status,
        resolved_by=args.resolved_by,
        realized_impact_cents=args.realized_impact_cents,
        realized_minutes_saved=args.realized_minutes_saved,
        outcome_reason=args.outcome_reason,
        dismissal_code=args.dismissal_code,
        resolved_at=args.resolved_at,
    )
    _print_json(dict(row))
    return 0


def cmd_lookup(conn: sqlite3.Connection, args) -> int:
    rows = ledger.lookup(
        conn,
        org_id=args.org_id,
        restaurant_id=args.restaurant_id,
        source_ref_prefix=args.prefix,
        finding_types=tuple(args.finding_type) if args.finding_type else None,
    )
    _print_json(_rows(rows))
    return 0


def cmd_get(conn: sqlite3.Connection, args) -> int:
    row = ledger.get(conn, args.id)
    if row is None:
        print(f"no finding with id {args.id}", file=sys.stderr)
        return 1
    _print_json(dict(row))
    return 0


def cmd_tenant(conn: sqlite3.Connection, args) -> int:
    if args.add:
        org_id, restaurant_id, display_name = args.add
        db.register_tenant(
            conn, org_id, restaurant_id, display_name,
            is_sentinel=args.sentinel,
        )
    _print_json(_rows(db.list_tenants(conn, args.org_id)))
    return 0


def cmd_types(conn: sqlite3.Connection, args) -> int:
    if args.json:
        _print_json(constants.FINDING_TYPES)
        return 0
    for spec in constants.FINDING_TYPES.values():
        if args.agent and spec["agent"] != args.agent:
            continue
        print(f"{spec['finding_type']:<26} {spec['agent']:<15} "
              f"{spec['load_tier']:<9} {spec['impact_kind']:<8} "
              f"{spec['source_ref_shape']}")
    return 0


def cmd_report(conn: sqlite3.Connection, args) -> int:
    data = queries.report(
        conn, args.org_id,
        restaurant_id=args.restaurant_id, since=args.since, until=args.until,
    )
    if args.json:
        _print_json(data)
        return 0

    window = "all time"
    if args.since or args.until:
        window = f"{args.since or 'start'} .. {args.until or 'now'}"
    print(f"\nOUTCOME LEDGER — {args.org_id} ({window})")

    print("\n1. Savings to date (realized, applied only)")
    if not data["savings_to_date"]:
        print("   no applied money findings yet")
    for r in data["savings_to_date"]:
        flag = (f"   [{r['unmeasured_findings']} applied without a confirmed "
                f"number — this total is a floor]"
                if r["unmeasured_findings"] else "")
        print(f"   {r['display_name']:<24} {_money(r['realized_cents']):>12}"
              f"   ({r['applied_findings']} findings){flag}")
    print(f"   {'TOTAL':<24} {_money(data['savings_total_cents']):>12}")

    print("\n2. Estimate accuracy (applied rows carrying both numbers)")
    if not data["estimate_accuracy"]:
        print("   nothing comparable yet")
    for r in data["estimate_accuracy"]:
        if not r["comparable_findings"]:
            print(f"   {r['finding_type']:<26} no comparable pairs "
                  f"({r['uncomparable_findings']} applied without an estimate)")
            continue
        print(f"   {r['finding_type']:<26} est {_money(r['estimated_cents']):>11}"
              f"  ->  real {_money(r['realized_cents']):>11}"
              f"   n={r['comparable_findings']}")

    print("\n3. Top fix types by realized dollars")
    if not data["top_fix_types"]:
        print("   nothing realized yet")
    for r in data["top_fix_types"]:
        print(f"   {r['finding_type']:<26} {_money(r['realized_cents']):>12}"
              f"   ({r['occurrences']} occurrences)")

    print("\n4. Load removed (auto + approval tier resolutions)")
    if not data["load_removed"]:
        print("   nothing resolved at the auto or approval tier yet")
    for r in data["load_removed"]:
        print(f"   {r['load_tier']:<12} {r['resolutions']:>4} resolutions"
              f"   {r['realized_minutes']:>6} min"
              + (f"   [{r['unmeasured_resolutions']} unmeasured]"
                 if r["unmeasured_resolutions"] else ""))

    print("\n5. Dismissal reasons (the tuning backlog)")
    if not data["dismissal_reasons"]:
        print("   nothing dismissed yet")
    for r in data["dismissal_reasons"]:
        print(f"   {r['finding_type']:<26} {r['dismissal_code']:<17}"
              f" {r['dismissals']:>3}x   {r['example_reason']}")

    print(f"\nOpen / awaiting a human: {len(data['open_findings'])}\n")
    return 0


def cmd_export(conn: sqlite3.Connection, args) -> int:
    """Write the durable copy.

    The SQLite file is a working artifact; this JSONL is what gets committed.
    Git history is then the ledger's audit trail — which is also the cheapest
    possible proof that a row was written when the outcome was known and not
    quietly backfilled later.
    """
    out = Path(args.out) if args.out else _EXPORT_DEFAULT
    out.parent.mkdir(parents=True, exist_ok=True)
    tenants = _rows(conn.execute("SELECT * FROM tenants ORDER BY org_id, restaurant_id"))
    findings = _rows(conn.execute("SELECT * FROM outcome_ledger ORDER BY created_at, id"))
    with out.open("w") as fh:
        for t in tenants:
            fh.write(json.dumps({"_type": "tenant", **t}, sort_keys=True) + "\n")
        for f in findings:
            fh.write(json.dumps({"_type": "finding", **f}, sort_keys=True) + "\n")
    print(f"{out}: {len(tenants)} tenants, {len(findings)} findings")
    return 0


def cmd_import(conn: sqlite3.Connection, args) -> int:
    """Load the durable copy into a working database.

    Existing rows are left alone. Restoring cannot rewrite an outcome that is
    already recorded locally — that is the same immutability the triggers
    enforce, applied to the transport.
    """
    src = Path(args.path) if args.path else _EXPORT_DEFAULT
    if not src.exists():
        print(f"{src}: not found (nothing to import)", file=sys.stderr)
        return 0 if args.allow_missing else 1

    tenants = findings = skipped = 0
    conn.execute("BEGIN IMMEDIATE")
    try:
        for line in src.read_text().splitlines():
            if not line.strip():
                continue
            rec = json.loads(line)
            kind = rec.pop("_type", "finding")
            if kind == "tenant":
                db.register_tenant(
                    conn, rec["org_id"], rec["restaurant_id"], rec["display_name"],
                    is_sentinel=bool(rec.get("is_sentinel")),
                    timezone_name=rec.get("timezone", "America/Chicago"),
                )
                tenants += 1
                continue
            exists = conn.execute(
                "SELECT 1 FROM outcome_ledger WHERE id = ?", (rec["id"],)
            ).fetchone()
            if exists:
                skipped += 1
                continue
            cols = ",".join(rec)
            conn.execute(
                f"INSERT INTO outcome_ledger ({cols}) "
                f"VALUES ({','.join('?' * len(rec))})",
                list(rec.values()),
            )
            findings += 1
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    print(f"imported {tenants} tenants, {findings} findings "
          f"({skipped} already present)")
    return 0


def cmd_ingested(conn: sqlite3.Connection, args) -> int:
    """Query or update the ingest watermark.

    `--seen <id>...` answers "which of these have I already read?", so the
    ingester only pays to parse mail it has not seen.
    """
    if args.mark:
        message_id, subject, message_date = args.mark
        conn.execute(
            """
            INSERT INTO ingest_log (message_id, org_id, source, subject,
                                    message_date, findings_found, note)
            VALUES (?,?,?,?,?,?,?)
            ON CONFLICT (message_id) DO UPDATE SET
                findings_found = excluded.findings_found,
                note           = excluded.note
            """,
            (message_id, args.org_id, args.source, subject, message_date,
             args.findings or 0, args.note),
        )
        print(f"marked {message_id}")
        return 0

    if args.seen:
        known = {
            r["message_id"] for r in conn.execute(
                f"SELECT message_id FROM ingest_log WHERE message_id IN "
                f"({','.join('?' * len(args.seen))})", args.seen)
        }
        _print_json({"already_ingested": sorted(known),
                     "new": [m for m in args.seen if m not in known]})
        return 0

    _print_json(_rows(conn.execute(
        "SELECT * FROM ingest_log WHERE org_id = ? "
        "ORDER BY message_date DESC LIMIT ?", (args.org_id, args.limit))))
    return 0


def cmd_dashboard(conn: sqlite3.Connection, args) -> int:
    out = Path(args.out)
    data = queries.report(
        conn, args.org_id,
        restaurant_id=args.restaurant_id, since=args.since, until=args.until,
    )
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(dashboard.render(data, org_display=args.title))
    print(out)
    return 0


# --- parser -----------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="outcome_ledger", description=__doc__)
    p.add_argument("--db", help="ledger database path "
                                "(default: $OUTCOME_LEDGER_DB or ~/PrimeCost/)")
    sub = p.add_subparsers(dest="command", required=True)

    r = sub.add_parser("record", help="record a surfaced finding (idempotent)")
    r.add_argument("--json", help="a finding object, or a list of them. "
                                  "Reads stdin when omitted.")
    r.add_argument("--quiet", action="store_true", help="print only the row id(s)")
    r.set_defaults(func=cmd_record)

    s = sub.add_parser("resolve", help="record a known outcome")
    s.add_argument("--id", required=True)
    s.add_argument("--status", required=True,
                   choices=[x for x in constants.STATUSES if x != "open"])
    s.add_argument("--resolved-by", required=True,
                   help="who confirmed it — a user id, or 'system' for auto tier")
    s.add_argument("--realized-impact-cents", type=int,
                   help="CONFIRMED cents. Positive = money not spent. Never the estimate.")
    s.add_argument("--realized-minutes-saved", type=int,
                   help="CONFIRMED operator minutes. Never the estimate.")
    s.add_argument("--outcome-reason",
                   help="required on dismissed, and whenever realized differs from estimated")
    s.add_argument("--dismissal-code", choices=list(constants.DISMISSAL_CODES))
    s.add_argument("--resolved-at", help="defaults to now; may not be in the future")
    s.set_defaults(func=cmd_resolve)

    lk = sub.add_parser("lookup", help="find findings by source_ref prefix (any status)")
    lk.add_argument("--org-id", required=True)
    lk.add_argument("--restaurant-id", required=True)
    lk.add_argument("--prefix", required=True)
    lk.add_argument("--finding-type", action="append")
    lk.set_defaults(func=cmd_lookup)

    g = sub.add_parser("get", help="fetch one finding by id")
    g.add_argument("--id", required=True)
    g.set_defaults(func=cmd_get)

    t = sub.add_parser("tenant", help="list or register tenants")
    t.add_argument("--org-id")
    t.add_argument("--add", nargs=3, metavar=("ORG_ID", "RESTAURANT_ID", "DISPLAY_NAME"))
    t.add_argument("--sentinel", action="store_true",
                   help="a bucket that is not a restaurant (brand, prospects)")
    t.set_defaults(func=cmd_tenant)

    ty = sub.add_parser("types", help="the canonical finding types")
    ty.add_argument("--agent")
    ty.add_argument("--json", action="store_true")
    ty.set_defaults(func=cmd_types)

    rp = sub.add_parser("report", help="the five read queries")
    rp.add_argument("--org-id", required=True)
    rp.add_argument("--restaurant-id")
    rp.add_argument("--since", help="inclusive, on resolved_at")
    rp.add_argument("--until", help="exclusive, on resolved_at")
    rp.add_argument("--json", action="store_true")
    rp.set_defaults(func=cmd_report)

    e = sub.add_parser("export", help="write the durable JSONL copy (commit this)")
    e.add_argument("--out")
    e.set_defaults(func=cmd_export)

    i = sub.add_parser("import", help="load the durable JSONL copy")
    i.add_argument("--path")
    i.add_argument("--allow-missing", action="store_true")
    i.set_defaults(func=cmd_import)

    ing = sub.add_parser("ingested",
                         help="ingest watermark: which mail has already been read")
    ing.add_argument("--org-id", default="betelgeuse")
    ing.add_argument("--source", default="gmail")
    ing.add_argument("--seen", nargs="+", metavar="MESSAGE_ID",
                     help="report which of these message ids are new")
    ing.add_argument("--mark", nargs=3,
                     metavar=("MESSAGE_ID", "SUBJECT", "MESSAGE_DATE"))
    ing.add_argument("--findings", type=int,
                     help="how many ledger rows that message produced")
    ing.add_argument("--note")
    ing.add_argument("--limit", type=int, default=30)
    ing.set_defaults(func=cmd_ingested)

    d = sub.add_parser("dashboard", help="render the ledger as a single HTML page")
    d.add_argument("--org-id", required=True)
    d.add_argument("--restaurant-id")
    d.add_argument("--since")
    d.add_argument("--until")
    d.add_argument("--title", default=None)
    d.add_argument("--out", required=True)
    d.set_defaults(func=cmd_dashboard)

    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    conn = db.connect(args.db)
    try:
        return args.func(conn, args)
    except (ledger.LedgerError, ValueError) as exc:
        print(f"ledger: {exc}", file=sys.stderr)
        return 2
    except sqlite3.IntegrityError as exc:
        print(f"ledger: rejected by a database guardrail: {exc}", file=sys.stderr)
        return 2
    finally:
        conn.close()


if __name__ == "__main__":
    raise SystemExit(main())
