"""Stretch: the "Simulate dirty feed" button.

Each press builds a new batch that looks like six more hours of real traffic and
pushes it through the same ingest and reconcile code as the seed. A batch has:

  ERP       3 new orders in an export whose promised-date column has been renamed
            to `eta_commit` (the pipeline does not guess: the rows are quarantined
            naming the missing column, and one click in the Quarantine tab maps it back)
  Tracking  scans for the new orders, a scan that un-sticks the worst stalled shipment,
            a Delivered scan for the worst overdue one, a webhook sent twice, a scan that
            arrives long after it happened, an orphan, and one with an unreadable time
  Billing   an invoice 15% above contract for a new order, a second bill for a shipment
            already billed, and an invoice whose amount is not a number

The reconciliation clock moves forward six hours with each batch, so shipments that
were just inside the 48-hour limit can cross it. That is what would happen in real life.
The batch is deterministic: the same starting data always produces the same batch.
"""
from __future__ import annotations

import json
from datetime import timedelta
from decimal import Decimal

from . import actions, db, ingest, reconcile
from .config import load_terms, to_cents
from .dates import from_iso, iso
from .money import fmt

FEED_GAP_HOURS = 6
RENAMED_COLUMN = {"was": "promised_date", "now": "eta_commit"}
DESTINATION = {"NSF": "Pittsburgh, PA", "BLX": "Charlotte, NC", "RDR": "Nashville, TN", "CPL": "Portland, OR"}
ORIGIN = {"NSF": "Chicago, IL", "BLX": "Dallas, TX", "RDR": "Oklahoma City, OK", "CPL": "Los Angeles, CA"}
HUB = {"NSF": "Columbus, OH", "BLX": "Atlanta, GA", "RDR": "Memphis, TN", "CPL": "Sacramento, CA"}
NEW_ORDERS = [  # customer, tier as typed, carrier, value as typed, weight as typed
    ("Orbit Retail Group", "Enterprise", "BLX", "4,250.00", "310"),
    ("Pinecrest Hardware", "STD", "RDR", "$1890", "150 kg"),
    ("Kestrel Fresh Foods", "ENT", "NSF", "3600.00", "275"),
]


def _dmy(day) -> str:
    return day.strftime("%d/%m/%Y")


def build_feed(conn) -> dict:
    """Work out the next batch from what is in the database right now."""
    terms = load_terms()
    number = int(db.get_meta(conn, "sim_batches", "0")) + 1
    now = reconcile.get_as_of(conn) + timedelta(hours=FEED_GAP_HOURS)
    delivered_at = now - timedelta(hours=2)

    def order_id(k):
        return f"ORD-{5000 + number * 10 + k}"

    def event_id(k):
        return f"EVT-{800000 + number * 100 + k}"

    def invoice_id(k):
        return f"INV-{70000 + number * 10 + k}"

    # --- ERP: three new orders, promised-date column renamed -----------------------
    orders = []
    for k, (customer, tier, carrier, value, weight) in enumerate(NEW_ORDERS, start=1):
        promised = delivered_at.date() - timedelta(days=1) if k == 1 else now.date() + timedelta(days=3 + k)
        orders.append({
            "order_id": order_id(k), "customer": customer, "customer_tier": tier, "carrier": carrier, "status": "Open",
            "order_date": _dmy((now - timedelta(days=5)).date()), RENAMED_COLUMN["now"]: _dmy(promised),
            "order_value": value, "weight_kg": weight,
        })

    # --- Tracking -------------------------------------------------------------------
    first_carrier = NEW_ORDERS[0][2]
    events = [
        {"event_id": event_id(1), "order_id": order_id(1), "carrier": first_carrier, "status": "PICKED_UP",
         "event_time": iso(now - timedelta(days=3)), "location": ORIGIN[first_carrier]},
        {"event_id": event_id(2), "order_id": order_id(1), "carrier": first_carrier, "status": "in transit",
         "event_time": int((now - timedelta(days=2)).timestamp()), "location": HUB[first_carrier]},
        {"event_id": event_id(3), "order_id": order_id(1), "carrier": first_carrier, "status": "Delivered",
         "event_time": (delivered_at + timedelta(hours=5, minutes=30)).strftime("%Y-%m-%dT%H:%M:%S") + "+05:30",
         "location": DESTINATION[first_carrier]},
        {"event_id": event_id(4), "order_id": order_id(2).lower(), "carrier": NEW_ORDERS[1][2], "status": "PickedUp",
         "event_time": (now - timedelta(hours=20)).strftime("%Y-%m-%d %H:%M:%S"), "location": ORIGIN[NEW_ORDERS[1][2]]},
    ]
    notes = [f"ERP export arrived with the column '{RENAMED_COLUMN['was']}' renamed to '{RENAMED_COLUMN['now']}'."]

    stalled = conn.execute(
        "SELECT e.order_id, o.carrier FROM exceptions e JOIN orders o ON o.order_id = e.order_id"
        " WHERE e.type = 'STALLED_SHIPMENT' AND o.carrier IS NOT NULL ORDER BY e.impact_cents DESC, e.exception_id LIMIT 1"
    ).fetchone()
    if stalled:
        events.append({"event_id": event_id(5), "order_id": stalled["order_id"], "carrier": stalled["carrier"],
                       "status": "OUT_FOR_DELIVERY", "event_time": iso(now - timedelta(hours=1)),
                       "location": DESTINATION[stalled["carrier"]]})
        notes.append(f"{stalled['order_id']} (stalled) was scanned again.")
    overdue = conn.execute(
        "SELECT e.order_id, o.carrier FROM exceptions e JOIN orders o ON o.order_id = e.order_id"
        " JOIN order_facts f ON f.order_id = e.order_id"
        " WHERE e.subtype = 'overdue_undelivered' AND o.carrier IS NOT NULL AND f.event_count > 0 AND e.order_id != ?"
        " ORDER BY e.impact_cents DESC, e.exception_id LIMIT 1", (stalled["order_id"] if stalled else "",),
    ).fetchone()
    if overdue:
        events.append({"event_id": event_id(6), "order_id": overdue["order_id"], "carrier": overdue["carrier"],
                       "status": "delivered", "event_time": iso(now - timedelta(minutes=30)),
                       "location": DESTINATION[overdue["carrier"]]})
        notes.append(f"{overdue['order_id']} (overdue) was delivered.")
    latest = conn.execute("SELECT raw_json FROM tracking_events ORDER BY arrival_no DESC LIMIT 1").fetchone()
    if latest:
        events.append(json.loads(latest["raw_json"]))            # the carrier re-sends a webhook we already have
    delivered = conn.execute(
        "SELECT f.order_id, f.pickup_time, o.carrier FROM order_facts f JOIN orders o ON o.order_id = f.order_id"
        " WHERE f.delivered_at IS NOT NULL AND o.carrier IS NOT NULL AND o.status = 'Active' ORDER BY f.order_id"
    ).fetchall()
    if delivered:
        old = delivered[(number - 1) % len(delivered)]
        events.append({"event_id": event_id(7), "order_id": old["order_id"], "carrier": old["carrier"], "status": "InTransit",
                       "event_time": iso(from_iso(old["pickup_time"]) + timedelta(minutes=90)), "location": ORIGIN[old["carrier"]]})
        notes.append(f"A scan for {old['order_id']} arrived days after it happened.")
    events.append({"event_id": event_id(8), "order_id": f"ORD-{9000 + number * 10}", "carrier": "CPL", "status": "InTransit",
                   "event_time": iso(now - timedelta(hours=4)), "location": HUB["CPL"]})
    events.append({"event_id": event_id(9), "order_id": order_id(1), "carrier": first_carrier, "status": "InTransit",
                   "event_time": "32/13/2026 25:00", "location": HUB[first_carrier]})

    # --- Billing --------------------------------------------------------------------
    weight_g = 310_000
    contracted = terms.contracted_cents(first_carrier, weight_g)
    padded = to_cents(Decimal(contracted) * Decimal("1.15") / 100)
    invoices = [{"invoice_id": invoice_id(1), "order_id": order_id(1), "carrier": first_carrier,
                 "amount": fmt(padded), "currency": "", "invoice_date": _dmy(now.date()), "memo": "Linehaul plus peak season fee"}]
    billed_once = conn.execute(
        "SELECT i.order_id, i.carrier, i.amount_usd_cents FROM invoices i JOIN orders o ON o.order_id = i.order_id"
        " WHERE o.status = 'Active' AND i.currency = 'USD'"
        " AND (SELECT COUNT(*) FROM invoices x WHERE x.order_id = i.order_id) = 1"
        " AND NOT EXISTS (SELECT 1 FROM exceptions e WHERE e.order_id = i.order_id AND e.type = 'BILLING_OVERCHARGE')"
        " ORDER BY i.order_id LIMIT 1"
    ).fetchone()
    if billed_once:
        cents = billed_once["amount_usd_cents"]
        invoices.append({"invoice_id": invoice_id(2), "order_id": billed_once["order_id"], "carrier": billed_once["carrier"],
                         "amount": f"{cents // 100}.{cents % 100:02d}", "currency": "USD", "invoice_date": now.date().isoformat(),
                         "memo": "Re-issued invoice"})
        notes.append(f"{billed_once['order_id']} was billed a second time.")
    invoices.append({"invoice_id": invoice_id(3), "order_id": order_id(2), "carrier": NEW_ORDERS[1][2], "amount": "12 hundred",
                     "currency": "USD", "invoice_date": now.date().isoformat(), "memo": "Linehaul"})

    label = f"{number:03d}"
    return {
        "batch": f"live-feed-{label}", "number": number, "exported_at": iso(now), "notes": notes,
        "parts": [
            ("orders", f"live/erp_batch_{label}.csv", orders),
            ("events", f"live/webhooks_{label}.jsonl", events),
            ("invoices", f"live/invoices_{label}.json", invoices),
        ],
    }


def _snapshot(conn) -> dict:
    return {row["exception_id"]: (row["impact_cents"], row["headline"]) for row in conn.execute("SELECT * FROM exceptions")}


def push_dirty_feed(conn, actor: str) -> dict:
    """Build the next batch, load it, reconcile, and report exactly what happened to every record."""
    before = _snapshot(conn)
    as_of_before = db.get_meta(conn, "as_of")
    feed = build_feed(conn)

    records, counts = [], {"seen": 0, "inserted": 0, "duplicate": 0, "quarantined": 0, "already_quarantined": 0}
    for kind, label, rows in feed["parts"]:
        summary = ingest.ingest_records(conn, kind, label, list(enumerate(rows, start=1)), feed["batch"], note="simulated dirty feed")
        for key in counts:
            counts[key] += summary[key]
        key_column = ingest.KEY_OF_KIND[kind]
        for raw, outcome in zip(rows, summary["outcomes"]):
            records.append({
                "system": ingest.SOURCE_OF_KIND[kind], "record": outcome.key or str(raw.get(key_column) or "(no id)"),
                "result": outcome.result, "reason": outcome.reason or "", "raw": json.dumps(raw, ensure_ascii=False),
            })
    ingest.advance_as_of(conn, feed["exported_at"])
    db.set_meta(conn, "sim_batches", feed["number"])
    reconcile.reconcile(conn)

    after = _snapshot(conn)
    changes = []
    for exception_id in sorted(set(after) - set(before)):
        changes.append({"change": "new", "exception_id": exception_id, "cents": after[exception_id][0], "headline": after[exception_id][1]})
    for exception_id in sorted(set(before) - set(after)):
        changes.append({"change": "cleared", "exception_id": exception_id, "cents": -before[exception_id][0], "headline": before[exception_id][1]})
    for exception_id in sorted(set(before) & set(after)):
        if before[exception_id][0] != after[exception_id][0]:
            changes.append({"change": "changed", "exception_id": exception_id, "cents": after[exception_id][0] - before[exception_id][0],
                            "headline": after[exception_id][1]})
    result = {
        "batch": feed["batch"], "number": feed["number"], "as_of_before": as_of_before, "as_of_after": feed["exported_at"],
        "notes": feed["notes"], "counts": counts, "records": records, "changes": changes,
        "total_before_cents": sum(value[0] for value in before.values()),
        "total_after_cents": sum(value[0] for value in after.values()),
    }
    db.set_meta(conn, "last_feed", json.dumps(result, ensure_ascii=False))
    actions.log(conn, actor, "dirty_feed_pushed", "batch", feed["batch"], None,
                {**counts, "as_of": feed["exported_at"], "exceptions_changed": len(changes)})
    return result


def last_feed(conn):
    stored = db.get_meta(conn, "last_feed")
    return json.loads(stored) if stored else None


def resend_seed(conn, actor: str) -> list:
    """Load the seed batch again, on purpose, to show that nothing is duplicated."""
    summaries = ingest.load_seed(conn)
    reconcile.reconcile(conn)
    totals = {key: sum(s[key] for s in summaries) for key in ("seen", "inserted", "duplicate", "quarantined", "already_quarantined")}
    actions.log(conn, actor, "seed_resent", "batch", "seed", "Seed batch loaded again to prove it is safe", totals)
    return summaries
