"""PrimeCost outcome ledger.

One shared table every agent writes to when an outcome is known. Finding ->
recommended action -> did it happen -> what did it actually save.

    from outcome_ledger import connect, record_finding, resolve

    conn = connect()
    row_id = record_finding(conn, org_id="betelgeuse", ...).id
    resolve(conn, row_id, "applied", realized_impact_cents=746,
            resolved_by="chris", outcome_reason="...")
"""

from .db import connect, list_tenants, now_iso, register_tenant
from .ledger import LedgerError, RecordResult, get, lookup, record_finding, resolve
from .queries import (
    dismissal_reasons,
    estimate_accuracy,
    load_removed,
    open_findings,
    report,
    savings_to_date,
    top_fix_types,
)

__all__ = [
    "connect",
    "register_tenant",
    "list_tenants",
    "now_iso",
    "record_finding",
    "resolve",
    "lookup",
    "get",
    "LedgerError",
    "RecordResult",
    "savings_to_date",
    "estimate_accuracy",
    "top_fix_types",
    "load_removed",
    "dismissal_reasons",
    "open_findings",
    "report",
]

__version__ = "0.1.0"
