"""SQLite schema and connection.

Three groups of tables:
  1. What we loaded        orders, tracking_events, invoices, refund_claims
  2. What we could not     quarantine (+ load_runs, the log of every load)
  3. What we worked out    order_facts, exceptions  (rebuilt from scratch on every reconcile)
Plus the human side: exception_status and audit_log (append-only).

Primary keys are the natural business keys (order_id, event_id, invoice_id,
claim_id). That is what makes loading safe to repeat: the same record can never
be stored twice.
"""
from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from . import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS orders (
    order_id          TEXT PRIMARY KEY,
    customer          TEXT NOT NULL,
    tier              TEXT NOT NULL CHECK (tier IN ('Enterprise', 'Standard')),
    status            TEXT NOT NULL CHECK (status IN ('Active', 'Cancelled')),
    carrier_erp       TEXT,              -- carrier as the ERP gave it (may be missing)
    carrier           TEXT,              -- carrier we use: ERP value, else worked out
    carrier_source    TEXT,              -- erp | tracking | invoice | NULL when unknown
    order_date        TEXT NOT NULL,     -- YYYY-MM-DD
    promised_date     TEXT NOT NULL,     -- YYYY-MM-DD, delivery window closes at the end of this day (UTC)
    order_value_cents INTEGER NOT NULL CHECK (order_value_cents > 0),
    weight_g          INTEGER NOT NULL CHECK (weight_g > 0),
    source_file       TEXT NOT NULL,
    source_row        INTEGER NOT NULL,
    raw_json          TEXT NOT NULL,     -- the record exactly as received
    record_hash       TEXT NOT NULL,     -- fingerprint of the raw record
    norm_hash         TEXT NOT NULL,     -- fingerprint of the cleaned values (duplicate vs conflict test)
    loaded_at         TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS tracking_events (
    event_id     TEXT PRIMARY KEY,
    order_id     TEXT NOT NULL,          -- not a foreign key on purpose: orphans must load so they can be raised
    carrier      TEXT,
    status       TEXT NOT NULL CHECK (status IN ('PickedUp', 'InTransit', 'Delayed', 'OutForDelivery', 'Delivered')),
    event_time   TEXT NOT NULL,          -- UTC, YYYY-MM-DDTHH:MM:SSZ (when it happened)
    location     TEXT,
    arrival_no   INTEGER NOT NULL,       -- order in which we received it (not when it happened)
    source_file  TEXT NOT NULL,
    source_row   INTEGER NOT NULL,
    raw_json     TEXT NOT NULL,
    record_hash  TEXT NOT NULL,
    norm_hash    TEXT NOT NULL,
    loaded_at    TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_events_order ON tracking_events (order_id, event_time);

CREATE TABLE IF NOT EXISTS invoices (
    invoice_id       TEXT PRIMARY KEY,
    order_id         TEXT NOT NULL,
    carrier          TEXT NOT NULL,
    amount_original  TEXT NOT NULL,      -- as written on the invoice
    currency         TEXT NOT NULL,
    fx_rate          TEXT NOT NULL,      -- contract rate used, USD per unit
    amount_usd_cents INTEGER NOT NULL CHECK (amount_usd_cents > 0),
    invoice_date     TEXT NOT NULL,
    memo             TEXT,
    source_file      TEXT NOT NULL,
    source_row       INTEGER NOT NULL,
    raw_json         TEXT NOT NULL,
    record_hash      TEXT NOT NULL,
    norm_hash        TEXT NOT NULL,
    loaded_at        TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_invoices_order ON invoices (order_id);

CREATE TABLE IF NOT EXISTS refund_claims (
    claim_id         TEXT PRIMARY KEY,
    order_id         TEXT NOT NULL,
    customer         TEXT,
    amount_original  TEXT NOT NULL,
    currency         TEXT NOT NULL,
    fx_rate          TEXT NOT NULL,
    amount_usd_cents INTEGER NOT NULL CHECK (amount_usd_cents > 0),
    reason           TEXT NOT NULL,
    claim_date       TEXT NOT NULL,
    notes            TEXT,
    source_file      TEXT NOT NULL,
    source_row       INTEGER NOT NULL,
    raw_json         TEXT NOT NULL,
    record_hash      TEXT NOT NULL,
    norm_hash        TEXT NOT NULL,
    loaded_at        TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_claims_order ON refund_claims (order_id);

CREATE TABLE IF NOT EXISTS quarantine (
    quarantine_id   INTEGER PRIMARY KEY AUTOINCREMENT,
    source          TEXT NOT NULL,       -- erp | tracking | billing
    kind            TEXT NOT NULL,       -- orders | events | invoices | claims
    source_file     TEXT NOT NULL,
    source_row      INTEGER NOT NULL,
    record_hash     TEXT NOT NULL,
    raw_text        TEXT NOT NULL,       -- the record exactly as received, so nothing is lost
    reason          TEXT NOT NULL,       -- the exact reason, in plain words
    reason_code     TEXT NOT NULL,
    status          TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'replayed', 'dismissed')),
    quarantined_at  TEXT NOT NULL,
    resolved_at     TEXT,
    resolved_by     TEXT,
    resolution_note TEXT,
    UNIQUE (kind, record_hash)           -- the same bad record is never quarantined twice
);

CREATE TABLE IF NOT EXISTS load_runs (
    run_id              INTEGER PRIMARY KEY AUTOINCREMENT,
    batch               TEXT NOT NULL,
    source              TEXT NOT NULL,
    kind                TEXT NOT NULL,
    file_name           TEXT NOT NULL,
    loaded_at           TEXT NOT NULL,
    seen                INTEGER NOT NULL,
    inserted            INTEGER NOT NULL,
    duplicates          INTEGER NOT NULL,
    quarantined         INTEGER NOT NULL,
    already_quarantined INTEGER NOT NULL,
    note                TEXT
);

CREATE TABLE IF NOT EXISTS order_facts (
    order_id              TEXT PRIMARY KEY,
    event_count           INTEGER NOT NULL,
    pickup_time           TEXT,
    last_event_time       TEXT,
    last_status           TEXT,
    last_location         TEXT,
    delivered_at          TEXT,
    sla_deadline          TEXT NOT NULL,   -- first instant after the promised window (UTC)
    sla_outcome           TEXT NOT NULL CHECK (sla_outcome IN ('met', 'breached', 'open', 'cancelled')),
    days_late             INTEGER NOT NULL,
    minutes_since_scan    INTEGER,         -- as of the data snapshot; NULL if never scanned or delivered
    longest_gap_minutes   INTEGER,
    longest_gap_from      TEXT,
    longest_gap_to        TEXT,
    longest_gap_location  TEXT,
    longest_gap_status    TEXT,
    invoice_count         INTEGER NOT NULL,
    invoiced_cents        INTEGER NOT NULL,
    contracted_cents      INTEGER,         -- NULL when the carrier is unknown
    penalty_cap_cents     INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS exceptions (
    exception_id  TEXT PRIMARY KEY,        -- stable and readable, e.g. SLA-ORD-1017, BILL-INV-20019
    type          TEXT NOT NULL CHECK (type IN ('SLA_BREACH', 'BILLING_OVERCHARGE', 'STALLED_SHIPMENT', 'ORPHAN_OR_CONFLICT')),
    subtype       TEXT NOT NULL,
    subject_id    TEXT NOT NULL,           -- the record the exception is about (order, invoice or claim)
    order_id      TEXT,
    customer      TEXT,
    tier          TEXT NOT NULL,           -- Enterprise | Standard | Unknown (no valid ERP order)
    carrier       TEXT NOT NULL,           -- carrier code or UNKNOWN
    impact_cents  INTEGER NOT NULL CHECK (impact_cents >= 0),
    fix_code      TEXT NOT NULL,
    headline      TEXT NOT NULL,           -- one plain-English line: what is wrong
    calculation   TEXT NOT NULL,           -- how the dollar figure was worked out
    evidence_json TEXT NOT NULL,           -- the IDs, timestamps and amounts behind it
    as_of         TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_exceptions_type ON exceptions (type, carrier, tier);

CREATE TABLE IF NOT EXISTS exception_status (
    exception_id TEXT PRIMARY KEY,
    status       TEXT NOT NULL CHECK (status IN ('Open', 'Dispute approved', 'Escalated', 'Resolved')),
    updated_at   TEXT NOT NULL,
    updated_by   TEXT NOT NULL,
    note         TEXT
);

CREATE TABLE IF NOT EXISTS audit_log (
    audit_id     INTEGER PRIMARY KEY AUTOINCREMENT,
    at           TEXT NOT NULL,
    actor        TEXT NOT NULL,
    action       TEXT NOT NULL,
    target_type  TEXT NOT NULL,
    target_id    TEXT NOT NULL,
    note         TEXT,
    details_json TEXT
);
"""

SCHEMA_VERSION = 1   # bump when SCHEMA changes: an older database file is then rebuilt, not patched

# Tables that hold loaded or derived data. A demo reset empties these; it never touches audit_log.
DATA_TABLES = [
    "orders", "tracking_events", "invoices", "refund_claims", "quarantine", "load_runs",
    "order_facts", "exceptions", "exception_status", "meta",
]


def now_utc() -> str:
    """Wall-clock time for operational stamps (loaded_at, audit). Never used in a rule."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def connect(path=None) -> sqlite3.Connection:
    target = str(path) if path is not None else str(config.db_path())
    if target != ":memory:":
        Path(target).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(target, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    if target != ":memory:":
        conn.execute("PRAGMA journal_mode = WAL")   # readers do not block the writer
    found = conn.execute("PRAGMA user_version").fetchone()[0]
    if found not in (0, SCHEMA_VERSION):            # written by a different version of this code: start clean
        for (name,) in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'").fetchall():
            conn.execute(f"DROP TABLE IF EXISTS {name}")
    conn.executescript(SCHEMA)
    if found != SCHEMA_VERSION:                     # written only when it changes: opening an existing database is read-only
        conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
    conn.commit()
    return conn


@contextmanager
def session(path=None):
    """Open a connection, commit on success, roll back on error, always close."""
    conn = connect(path)
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def get_meta(conn, key: str, default=None):
    row = conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else default


def set_meta(conn, key: str, value) -> None:
    conn.execute(
        "INSERT INTO meta (key, value) VALUES (?, ?) ON CONFLICT (key) DO UPDATE SET value = excluded.value",
        (key, str(value)),
    )


def wipe_data(conn) -> None:
    """Empty every data table. The audit log is append-only and is left alone."""
    for table in DATA_TABLES:
        conn.execute(f"DELETE FROM {table}")
    conn.execute("DELETE FROM sqlite_sequence WHERE name IN ('quarantine', 'load_runs')")
