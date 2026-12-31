"""Shared test helpers.

`seeded` is the full seed dataset loaded and reconciled in memory.
`make_db` builds a tiny database from hand-written records so each rule can be
checked against numbers worked out by hand in the test itself.
"""
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from swiftship import config, db, ingest, reconcile  # noqa: E402

AS_OF = "2026-12-28T06:00:00Z"


@pytest.fixture()
def seeded():
    conn = db.connect(":memory:")
    ingest.load_batch(conn, config.SEED_DIR)
    reconcile.reconcile(conn)
    yield conn
    conn.close()


@pytest.fixture(scope="session")
def answer_key():
    return json.loads((ROOT / "tests" / "fixtures" / "seed_answer_key.json").read_text(encoding="utf-8"))


@pytest.fixture()
def damaged_seed(tmp_path):
    """A private copy of the seed batch. Call it with a function that damages the copy; it loads the
    damaged batch, reconciles, and returns the connection. Nothing in the real seed is touched."""
    import shutil
    connections = []

    def build(damage=None):
        folder = tmp_path / f"batch{len(connections)}"
        shutil.copytree(config.SEED_DIR, folder)
        if damage:
            damage(folder)
        conn = db.connect(":memory:")
        connections.append(conn)
        summaries = ingest.load_batch(conn, folder)
        reconcile.reconcile(conn)
        return conn, summaries

    yield build
    for conn in connections:
        conn.close()


def add_line(relative_path: str, text: str):
    """A damage function: append one raw line to a file of the seed copy."""
    def damage(folder):
        with open(folder / relative_path, "a", encoding="utf-8", newline="") as handle:
            handle.write(text + "\n")
    return damage


def order(order_id="ORD-1", tier="Enterprise", carrier="NSF", status="Open", order_date="2026-12-01",
          promised="2026-12-05", value="1000.00", kg="100", customer="Test Customer Ltd"):
    return {"order_id": order_id, "customer": customer, "customer_tier": tier, "carrier": carrier, "status": status,
            "order_date": order_date, "promised_date": promised, "order_value": value, "weight_kg": kg}


def event(event_id, order_id, status, when, carrier="NSF", location="Test Hub"):
    return {"event_id": event_id, "order_id": order_id, "carrier": carrier, "status": status, "event_time": when, "location": location}


def invoice(invoice_id, order_id, amount, carrier="NSF", currency="USD", date="2026-12-06", memo=None):
    return {"invoice_id": invoice_id, "order_id": order_id, "carrier": carrier, "amount": amount, "currency": currency,
            "invoice_date": date, "memo": memo}


def claim(claim_id, order_id, amount, reason="late_delivery", date="2026-12-08", customer="Test Customer Ltd"):
    return {"claim_id": claim_id, "order_id": order_id, "customer": customer, "amount": amount, "currency": "USD",
            "reason": reason, "claim_date": date, "notes": None}


def make_db(orders=(), events=(), invoices=(), claims=(), as_of=AS_OF):
    conn = db.connect(":memory:")
    for kind, rows in (("orders", orders), ("events", events), ("invoices", invoices), ("claims", claims)):
        for number, raw in enumerate(rows, start=1):
            outcome = ingest.ingest_record(conn, kind, raw, "test", number)
            assert outcome.result == "inserted", f"{kind} row {number}: {outcome.result} {outcome.reason}"
    ingest.advance_as_of(conn, as_of)
    reconcile.reconcile(conn)
    return conn


def exceptions_of(conn):
    return {row["exception_id"]: row for row in conn.execute("SELECT * FROM exceptions")}
