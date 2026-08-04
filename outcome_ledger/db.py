"""Connection handling, schema bootstrap, and the one timestamp format."""

from __future__ import annotations

import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

#: Every timestamp in the ledger is this exact 24-character shape:
#: 2026-08-04T15:30:00.123Z — UTC, millisecond precision, fixed width.
#:
#: Fixed width is not fussiness. These strings are compared lexically, and
#: '.' sorts before 'Z', so '...T00:00:00.000Z' < '...T00:00:00Z'. Mixing
#: precisions lets a finding resolved exactly on a window boundary be counted
#: in the month that ends there AND the month that starts there.
TIMESTAMP_FORMAT = "%Y-%m-%dT%H:%M:%S.{ms:03d}Z"

DEFAULT_DB_FILENAME = "outcome_ledger.sqlite3"
DB_ENV_VAR = "OUTCOME_LEDGER_DB"

_SCHEMA_PATH = Path(__file__).with_name("schema.sql")


def now_iso() -> str:
    """Current UTC time in the ledger's timestamp format."""
    return to_iso(datetime.now(timezone.utc))


def to_iso(dt: datetime) -> str:
    """Format an aware datetime into the ledger's timestamp format (UTC)."""
    if dt.tzinfo is None:
        raise ValueError(
            "refusing to format a naive datetime: the ledger is UTC-only and "
            "guessing a timezone would misdate an outcome"
        )
    dt = dt.astimezone(timezone.utc)
    return dt.strftime("%Y-%m-%dT%H:%M:%S.") + f"{dt.microsecond // 1000:03d}Z"


def parse_iso(value: str) -> datetime:
    """Parse a ledger timestamp back into an aware datetime."""
    return datetime.strptime(value, "%Y-%m-%dT%H:%M:%S.%fZ").replace(
        tzinfo=timezone.utc
    )


def normalize_timestamp(value: str) -> str:
    """Coerce a caller-supplied ISO-8601 string into the ledger's format.

    Agents write timestamps by hand, and an offset form like
    ``2026-07-22T17:02:00-05:00`` is both natural to produce and rejected by the
    schema. Normalising here means an agent's honest input lands correctly
    instead of failing a CHECK constraint and silently going to the retry queue.
    """
    raw = value.strip()
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(raw)
    except ValueError as exc:
        raise ValueError(f"unparseable timestamp {value!r}: {exc}") from None
    if dt.tzinfo is None:
        raise ValueError(
            f"timestamp {value!r} has no timezone. Send UTC with a trailing Z, "
            "or a local time with its offset — the ledger will not guess."
        )
    return to_iso(dt)


def default_db_path() -> Path:
    """Where the ledger lives when nobody says otherwise.

    Resolution order: ``$OUTCOME_LEDGER_DB``, else ``~/PrimeCost/``. The home
    directory rather than the repo because the working DB is a build artifact —
    the DURABLE copy is ``data/outcome_ledger.jsonl``, which is committed to git
    so the ledger survives a fresh container and carries its own audit trail.
    """
    env = os.environ.get(DB_ENV_VAR)
    if env:
        return Path(env).expanduser()
    return Path.home() / "PrimeCost" / DEFAULT_DB_FILENAME


def connect(db_path: str | os.PathLike | None = None) -> sqlite3.Connection:
    """Open (creating if needed) a ledger database with the schema applied."""
    path = Path(db_path).expanduser() if db_path else default_db_path()
    path.parent.mkdir(parents=True, exist_ok=True)

    conn = sqlite3.connect(str(path), isolation_level=None)
    conn.row_factory = sqlite3.Row
    # Without this the tenants foreign key is decorative, and a typo'd
    # restaurant_id becomes an orphan row that no read query ever returns.
    conn.execute("PRAGMA foreign_keys = ON")
    conn.executescript(_SCHEMA_PATH.read_text())
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def register_tenant(
    conn: sqlite3.Connection,
    org_id: str,
    restaurant_id: str,
    display_name: str,
    *,
    is_sentinel: bool = False,
    timezone_name: str = "America/Chicago",
) -> None:
    """Register a tenant. Idempotent; refreshes the display name."""
    conn.execute(
        """
        INSERT INTO tenants (org_id, restaurant_id, display_name, is_sentinel, timezone)
        VALUES (?, ?, ?, ?, ?)
        ON CONFLICT (org_id, restaurant_id) DO UPDATE SET
            display_name = excluded.display_name,
            is_sentinel  = excluded.is_sentinel,
            timezone     = excluded.timezone
        """,
        (org_id, restaurant_id, display_name, 1 if is_sentinel else 0, timezone_name),
    )


def list_tenants(conn: sqlite3.Connection, org_id: str | None = None) -> list[sqlite3.Row]:
    sql = "SELECT * FROM tenants"
    params: tuple = ()
    if org_id:
        sql += " WHERE org_id = ?"
        params = (org_id,)
    return conn.execute(sql + " ORDER BY is_sentinel, restaurant_id", params).fetchall()
