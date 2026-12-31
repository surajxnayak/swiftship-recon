"""Part B: the dollar totals. Every figure here is a SQL SUM over integer cents.

Nothing in this file estimates. If a number appears on the dashboard, in an email
or in the handover fact sheet, it was produced by one of these queries.
"""
from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal

from . import db
from .config import UNKNOWN, load_terms
from .dates import from_iso
from .reconcile import FIXES, SUBTYPE_LABEL, TYPE_LABEL, get_as_of

TYPE_ORDER = ["SLA_BREACH", "BILLING_OVERCHARGE", "STALLED_SHIPMENT", "ORPHAN_OR_CONFLICT"]


_FROM = "FROM exceptions e LEFT JOIN exception_status s ON s.exception_id = e.exception_id"
_STATUS = "COALESCE(s.status, 'Open')"


def _filters(carriers=None, tiers=None, types=None, open_only: bool = False) -> tuple:
    """Build the WHERE clause for the exception filters. Empty or None means 'all'.

    open_only leaves out exceptions someone has marked Resolved. The dashboard uses it everywhere so
    that its total, its charts and its fix cards always add up to the same number; the reports are
    written from the untouched seed, where nothing is resolved yet."""
    clauses, params = [], []
    for column, values in (("e.carrier", carriers), ("e.tier", tiers), ("e.type", types)):
        if values:
            clauses.append(f"{column} IN ({', '.join('?' for _ in values)})")
            params += list(values)
    if open_only:
        clauses.append(f"{_STATUS} != 'Resolved'")
    return (" WHERE " + " AND ".join(clauses)) if clauses else "", params


def exceptions(conn, carriers=None, tiers=None, types=None) -> list:
    """The exception list, biggest dollar impact first, with its workflow status."""
    where, params = _filters(carriers, tiers, types)
    return conn.execute(
        f"SELECT e.*, {_STATUS} AS status {_FROM}{where} ORDER BY e.impact_cents DESC, e.exception_id", params
    ).fetchall()


def get_exception(conn, exception_id: str):
    return conn.execute(f"SELECT e.*, {_STATUS} AS status {_FROM} WHERE e.exception_id = ?", (exception_id,)).fetchone()


def total_at_risk(conn, carriers=None, tiers=None, types=None) -> dict:
    """Total dollars at risk. 'Open' excludes exceptions someone has marked Resolved."""
    where, params = _filters(carriers, tiers, types)
    row = conn.execute(
        f"SELECT COUNT(*) AS n, COALESCE(SUM(e.impact_cents), 0) AS cents,"
        f" COALESCE(SUM(CASE WHEN {_STATUS} != 'Resolved' THEN e.impact_cents ELSE 0 END), 0) AS open_cents,"
        f" COALESCE(SUM(CASE WHEN {_STATUS} != 'Resolved' THEN 1 ELSE 0 END), 0) AS open_n"
        f" {_FROM}{where}", params,
    ).fetchone()
    return {"count": row["n"], "cents": row["cents"], "open_count": row["open_n"], "open_cents": row["open_cents"],
            "resolved_cents": row["cents"] - row["open_cents"]}


def _grouped(conn, column: str, carriers=None, tiers=None, types=None, open_only: bool = False) -> list:
    where, params = _filters(carriers, tiers, types, open_only)
    return conn.execute(
        f"SELECT {column} AS name, COUNT(*) AS n, SUM(e.impact_cents) AS cents {_FROM}{where}"
        f" GROUP BY {column} ORDER BY cents DESC, name", params,
    ).fetchall()


def by_type(conn, carriers=None, tiers=None, types=None, open_only: bool = False) -> list:
    rows = {row["name"]: row for row in _grouped(conn, "e.type", carriers, tiers, types, open_only)}
    return [{"type": t, "label": TYPE_LABEL[t], "count": rows[t]["n"] if t in rows else 0, "cents": rows[t]["cents"] if t in rows else 0}
            for t in TYPE_ORDER]


def by_carrier(conn, carriers=None, tiers=None, types=None, open_only: bool = False) -> list:
    return [{"carrier": row["name"], "label": carrier_label(row["name"]), "count": row["n"], "cents": row["cents"]}
            for row in _grouped(conn, "e.carrier", carriers, tiers, types, open_only)]


def by_tier(conn, carriers=None, tiers=None, types=None) -> list:
    return [{"tier": row["name"], "count": row["n"], "cents": row["cents"]} for row in _grouped(conn, "e.tier", carriers, tiers, types)]


def by_subtype(conn, carriers=None, tiers=None, types=None) -> list:
    where, params = _filters(carriers, tiers, types)
    rows = conn.execute(
        f"SELECT e.type, e.subtype, COUNT(*) AS n, SUM(e.impact_cents) AS cents {_FROM}{where}"
        f" GROUP BY e.type, e.subtype ORDER BY cents DESC, e.subtype", params,
    ).fetchall()
    return [{"type": r["type"], "subtype": r["subtype"], "label": SUBTYPE_LABEL[r["subtype"]], "count": r["n"], "cents": r["cents"]} for r in rows]


def by_type_and_carrier(conn) -> list:
    return conn.execute(
        "SELECT type, carrier, COUNT(*) AS n, SUM(impact_cents) AS cents FROM exceptions GROUP BY type, carrier ORDER BY type, cents DESC"
    ).fetchall()


def carrier_label(code: str) -> str:
    carriers = load_terms().carriers
    return carriers[code].name if code in carriers else "No carrier on record"


def top_fixes(conn, limit: int | None = 3, carriers=None, tiers=None, types=None, open_only: bool = False) -> list:
    """Which fixes are worth the most money. Each exception belongs to exactly one fix, so these add up to the total."""
    where, params = _filters(carriers, tiers, types, open_only)
    rows = conn.execute(
        f"SELECT e.fix_code, COUNT(*) AS n, SUM(e.impact_cents) AS cents {_FROM}{where}"
        f" GROUP BY e.fix_code ORDER BY cents DESC, e.fix_code", params,
    ).fetchall()
    total = sum(row["cents"] for row in rows)
    within = (where + " AND " if where else " WHERE ") + "e.fix_code = ?"
    fixes = []
    for rank, row in enumerate(rows, start=1):
        parts = conn.execute(
            f"SELECT e.subtype, COUNT(*) AS n, SUM(e.impact_cents) AS cents {_FROM}{within}"
            f" GROUP BY e.subtype ORDER BY cents DESC, e.subtype", params + [row["fix_code"]],
        ).fetchall()
        lead = conn.execute(
            f"SELECT e.carrier, COUNT(*) AS n, SUM(e.impact_cents) AS cents {_FROM}{within}"
            f" GROUP BY e.carrier ORDER BY cents DESC, e.carrier LIMIT 1", params + [row["fix_code"]],
        ).fetchone()
        fixes.append({
            "rank": rank, "fix_code": row["fix_code"], "title": FIXES[row["fix_code"]], "count": row["n"], "cents": row["cents"],
            "share": percent(row["cents"], total),
            "parts": [{"subtype": p["subtype"], "label": SUBTYPE_LABEL[p["subtype"]], "count": p["n"], "cents": p["cents"]} for p in parts],
            "lead_carrier": lead["carrier"], "lead_carrier_label": carrier_label(lead["carrier"]),
            "lead_carrier_cents": lead["cents"], "lead_carrier_count": lead["n"], "lead_carrier_share": percent(lead["cents"], row["cents"]),
        })
    return fixes[:limit] if limit else fixes


def percent(part: int, whole: int) -> str:
    """part/whole as a percentage with one decimal, rounded half up. '0.0' when whole is zero."""
    if not whole:
        return "0.0"
    return str((Decimal(part) * 100 / Decimal(whole)).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP))


def sla_stats(conn, carriers=None, tiers=None) -> dict:
    """SLA breach rate = breached orders / orders whose outcome is known.

    'Known' means delivered, or past the promised window. Orders still in transit
    inside their window, and cancelled orders, are left out of both numbers.
    """
    clauses, params = [], []
    if carriers:
        clauses.append(f"COALESCE(o.carrier, '{UNKNOWN}') IN ({', '.join('?' for _ in carriers)})")
        params += list(carriers)
    if tiers:
        clauses.append(f"o.tier IN ({', '.join('?' for _ in tiers)})")
        params += list(tiers)
    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    row = conn.execute(
        "SELECT COALESCE(SUM(f.sla_outcome = 'breached'), 0) AS breached,"
        " COALESCE(SUM(f.sla_outcome IN ('met', 'breached')), 0) AS due, COUNT(*) AS orders"
        f" FROM order_facts f JOIN orders o ON o.order_id = f.order_id{where}", params,
    ).fetchone()
    return {"breached": row["breached"], "due": row["due"], "orders": row["orders"], "rate": percent(row["breached"], row["due"])}


def sla_by(conn, column: str) -> list:
    """Breach rate split by 'tier' or 'carrier'."""
    expr = "o.tier" if column == "tier" else f"COALESCE(o.carrier, '{UNKNOWN}')"
    rows = conn.execute(
        f"SELECT {expr} AS name, SUM(f.sla_outcome = 'breached') AS breached, SUM(f.sla_outcome IN ('met', 'breached')) AS due"
        f" FROM order_facts f JOIN orders o ON o.order_id = f.order_id GROUP BY name ORDER BY name"
    ).fetchall()
    return [{"name": r["name"], "breached": r["breached"], "due": r["due"], "rate": percent(r["breached"], r["due"])} for r in rows]


def quarantine_stats(conn) -> dict:
    terms = load_terms()
    open_count = conn.execute("SELECT COUNT(*) FROM quarantine WHERE status = 'open'").fetchone()[0]
    by_source = conn.execute(
        "SELECT source, COUNT(*) AS n FROM quarantine WHERE status = 'open' GROUP BY source ORDER BY source"
    ).fetchall()
    by_reason = conn.execute(
        "SELECT reason_code, COUNT(*) AS n FROM quarantine WHERE status = 'open' GROUP BY reason_code ORDER BY n DESC, reason_code"
    ).fetchall()
    closed = conn.execute("SELECT status, COUNT(*) AS n FROM quarantine WHERE status != 'open' GROUP BY status").fetchall()
    return {
        "open": open_count,
        "by_source": {r["source"]: r["n"] for r in by_source},
        "by_reason": {r["reason_code"]: r["n"] for r in by_reason},
        "closed": {r["status"]: r["n"] for r in closed},
        "backlog_limit": terms.quarantine_backlog,
        "backlog_alert": open_count >= terms.quarantine_backlog,
    }


def kpis(conn, carriers=None, tiers=None, types=None) -> dict:
    """The four dashboard tiles: total $ at risk, SLA breach rate, overcharges found, quarantined records."""
    risk = total_at_risk(conn, carriers, tiers, types)
    # The overcharge and SLA tiles are about one exception type each, so only the carrier and tier filters apply to them.
    over = total_at_risk(conn, carriers, tiers, ["BILLING_OVERCHARGE"])
    return {"risk": risk, "sla": sla_stats(conn, carriers, tiers), "overcharges": over, "quarantine": quarantine_stats(conn)}


def feed_health(conn) -> list:
    """Hours since each carrier last sent a tracking event, measured at the data snapshot.

    A carrier that has been silent for longer than the alert limit probably has a
    feed problem, which is a different thing from one shipment being stuck.
    """
    terms = load_terms()
    as_of = get_as_of(conn)
    rows = conn.execute(
        "SELECT COALESCE(t.carrier, o.carrier) AS carrier, MAX(t.event_time) AS last_event, COUNT(*) AS events"
        " FROM tracking_events t LEFT JOIN orders o ON o.order_id = t.order_id"
        " GROUP BY COALESCE(t.carrier, o.carrier)"
    ).fetchall()
    seen = {r["carrier"]: r for r in rows if r["carrier"]}
    health = []
    for code, carrier in terms.carriers.items():
        row = seen.get(code)
        if row is None:
            health.append({"carrier": code, "name": carrier.name, "last_event": None, "minutes_silent": None, "events": 0, "alert": True})
            continue
        minutes = max(0, int((as_of - from_iso(row["last_event"])).total_seconds() // 60))   # a scan stamped after the snapshot counts as "just now"
        health.append({"carrier": code, "name": carrier.name, "last_event": row["last_event"], "minutes_silent": minutes,
                       "events": row["events"], "alert": minutes > terms.feed_silent_hours * 60})
    return health


def invoice_checks(conn) -> dict:
    """How many loaded carrier invoices could be checked against an order and the contract.

    An invoice whose order is not in the ERP has no weight or status to check it against, so it is
    held (raised as an orphan) rather than checked."""
    row = conn.execute(
        "SELECT COUNT(*) AS invoices, COALESCE(SUM(o.order_id IS NOT NULL), 0) AS matched"
        " FROM invoices i LEFT JOIN orders o ON o.order_id = i.order_id"
    ).fetchone()
    waiting = conn.execute("SELECT COUNT(*) FROM quarantine WHERE kind = 'invoices' AND status = 'open'").fetchone()[0]
    return {"invoices": row["invoices"], "checked": row["matched"], "unmatched": row["invoices"] - row["matched"], "in_quarantine": waiting}


def feed_warnings(conn) -> list:
    """Feeds whose most recent file delivered nothing usable. While one is listed, the totals are missing
    that feed and should not be acted on: with no tracking file, for example, every order looks undelivered.

    A file is listed when its latest load was unreadable, was empty, or loaded none of its records and
    some of those records are still waiting in quarantine. Fixing the records (or loading a good file
    under the same name) clears the warning."""
    latest = conn.execute(
        "SELECT r.* FROM load_runs r JOIN (SELECT file_name, MAX(run_id) AS run_id FROM load_runs GROUP BY file_name) m"
        " ON m.run_id = r.run_id ORDER BY r.run_id"
    ).fetchall()
    names = {"erp": "ERP", "tracking": "carrier tracking", "billing": "billing"}
    warnings = []
    for run in latest:
        waiting = conn.execute(
            "SELECT COUNT(*) FROM quarantine WHERE source_file = ? AND status = 'open'", (run["file_name"],)
        ).fetchone()[0]
        feed = names.get(run["source"], run["source"])
        if run["note"] == "file could not be read" and waiting:
            warnings.append(f"The {feed} file {run['file_name']} could not be read, so none of its records are loaded.")
        elif run["seen"] == 0:
            warnings.append(f"The {feed} file {run['file_name']} arrived with no records in it.")
        elif run["inserted"] + run["duplicates"] == 0 and waiting:
            warnings.append(f"None of the {run['seen']} records in the {feed} file {run['file_name']} could be loaded; "
                            f"{waiting} are waiting in quarantine.")
    return warnings


def data_window(conn) -> dict:
    row = conn.execute("SELECT MIN(order_date) AS first, MAX(order_date) AS last, COUNT(*) AS orders FROM orders").fetchone()
    counts = {table: conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
              for table in ("tracking_events", "invoices", "refund_claims")}
    first, last = row["first"], row["last"]
    days = None
    if first and last:
        from datetime import date
        days = (date.fromisoformat(last) - date.fromisoformat(first)).days + 1
    return {"first_order_date": first, "last_order_date": last, "days": days, "orders": row["orders"],
            "events": counts["tracking_events"], "invoices": counts["invoices"], "claims": counts["refund_claims"],
            "as_of": db.get_meta(conn, "as_of")}


def load_history(conn, limit: int = 60) -> list:
    return conn.execute("SELECT * FROM load_runs ORDER BY run_id DESC LIMIT ?", (limit,)).fetchall()
