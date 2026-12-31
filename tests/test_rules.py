"""Part B rules, each checked on a tiny hand-built case with the dollar figure worked out by hand.

Contract terms used below (config/contract_terms.json):
    Enterprise 5% of order value per day late, cap 25%.  Standard 2% per day, cap 10%.
    NSF $40.00 + $0.90/kg.  RDR $35.00 + $0.75/kg.  Tolerance 2%, minimum $1.00.  Stall limit 48 hours.
The snapshot ("now") is 28 Dec 2026 06:00 UTC unless a test says otherwise.
"""
from conftest import claim, event, exceptions_of, invoice, make_db, order


def _impact(conn, exception_id):
    found = exceptions_of(conn)
    return found[exception_id]["impact_cents"] if exception_id in found else None


# ---- SLA -------------------------------------------------------------------------

def test_delivered_inside_the_window_is_not_a_breach():
    conn = make_db([order(promised="2026-12-05")], [event("EVT-1", "ORD-1", "Delivered", "2026-12-05T23:59:59Z")])
    assert exceptions_of(conn) == {}
    assert conn.execute("SELECT sla_outcome FROM order_facts").fetchone()[0] == "met"


def test_delivered_one_second_after_the_window_is_one_day_late():
    conn = make_db([order(promised="2026-12-05", value="1000.00")], [event("EVT-1", "ORD-1", "Delivered", "2026-12-06T00:00:00Z")])
    assert _impact(conn, "SLA-ORD-1") == 5000            # Enterprise 5% x 1 day x $1,000.00 = $50.00
    assert exceptions_of(conn)["SLA-ORD-1"]["subtype"] == "delivered_late"


def test_penalty_per_day_by_tier_and_caps():
    conn = make_db(
        [order("ORD-1", tier="Standard", promised="2026-12-05"), order("ORD-2", tier="Enterprise", promised="2026-12-05"),
         order("ORD-3", tier="Standard", promised="2026-12-05"), order("ORD-4", tier="Enterprise", promised="2026-12-05", value="333.33")],
        [event("EVT-1", "ORD-1", "Delivered", "2026-12-08T10:00:00Z"),     # 3 days late
         event("EVT-2", "ORD-2", "Delivered", "2026-12-14T10:00:00Z"),     # 9 days late
         event("EVT-3", "ORD-3", "Delivered", "2026-12-14T10:00:00Z"),     # 9 days late
         event("EVT-4", "ORD-4", "Delivered", "2026-12-06T10:00:00Z")])    # 1 day late
    assert _impact(conn, "SLA-ORD-1") == 6000            # Standard 2% x 3 = 6% of $1,000.00
    assert _impact(conn, "SLA-ORD-2") == 25000           # Enterprise 5% x 9 = 45%, capped at 25%
    assert _impact(conn, "SLA-ORD-3") == 10000           # Standard 2% x 9 = 18%, capped at 10%
    assert _impact(conn, "SLA-ORD-4") == 1667            # 5% of $333.33 = $16.6665 -> $16.67


def test_past_the_window_and_still_not_delivered():
    conn = make_db([order("ORD-1", tier="Standard", promised="2026-12-25"), order("ORD-2", tier="Standard", promised="2026-12-28")])
    found = exceptions_of(conn)
    assert found["SLA-ORD-1"]["subtype"] == "overdue_undelivered"
    assert found["SLA-ORD-1"]["impact_cents"] == 6000    # 28 Dec - 25 Dec = 3 days, 2% x 3 x $1,000.00
    assert "SLA-ORD-2" not in found                      # its window is still open at 06:00 on the 28th
    at_the_edge = make_db([order(promised="2026-12-27")], as_of="2026-12-28T00:00:00Z")
    assert _impact(at_the_edge, "SLA-ORD-1") == 5000     # the window closed this very second: 1 day


def test_cancelled_orders_have_no_sla_and_no_stall():
    conn = make_db([order(status="Cancelled", promised="2026-12-05")])
    assert exceptions_of(conn) == {}


# ---- stalled ---------------------------------------------------------------------

def test_stall_needs_more_than_48_hours():
    conn = make_db(
        [order("ORD-1", promised="2026-12-31"), order("ORD-2", promised="2026-12-31"), order("ORD-3", promised="2026-12-31", tier="Standard")],
        [event("EVT-1", "ORD-1", "InTransit", "2026-12-26T06:00:00Z"),     # exactly 48h 00m
         event("EVT-2", "ORD-2", "InTransit", "2026-12-26T05:59:00Z"),     # 48h 01m
         event("EVT-3", "ORD-3", "PickedUp", "2026-12-20T06:00:00Z")])     # 8 days
    found = exceptions_of(conn)
    assert "STALL-ORD-1" not in found
    assert found["STALL-ORD-2"]["impact_cents"] == 25000     # nothing owed yet: the whole Enterprise cap, 25% of $1,000.00
    assert found["STALL-ORD-3"]["impact_cents"] == 10000     # Standard cap, 10%
    assert "48 hours 1 minute" in found["STALL-ORD-2"]["headline"] and "minutes" not in found["STALL-ORD-2"]["headline"]


def test_stall_and_breach_together_never_exceed_the_cap():
    conn = make_db([order(promised="2026-12-26", value="1000.00")], [event("EVT-1", "ORD-1", "InTransit", "2026-12-25T00:00:00Z")])
    found = exceptions_of(conn)
    assert found["SLA-ORD-1"]["impact_cents"] == 10000       # 2 days late x 5%
    assert found["STALL-ORD-1"]["impact_cents"] == 15000     # cap $250.00 minus the $100.00 already counted
    assert found["SLA-ORD-1"]["impact_cents"] + found["STALL-ORD-1"]["impact_cents"] == 25000


def test_no_stall_once_delivered_or_if_never_scanned():
    conn = make_db(
        [order("ORD-1", promised="2026-12-31"), order("ORD-2", promised="2026-12-31")],
        [event("EVT-1", "ORD-1", "PickedUp", "2026-12-10T06:00:00Z"), event("EVT-2", "ORD-1", "Delivered", "2026-12-12T06:00:00Z")])
    assert exceptions_of(conn) == {}


# ---- billing ---------------------------------------------------------------------

def test_invoice_exactly_at_tolerance_passes_and_one_cent_over_fails():
    # NSF, 100 kg: contract $40.00 + 100 x $0.90 = $130.00. Tolerance 2% = $2.60.
    conn = make_db([order("ORD-1", kg="100"), order("ORD-2", kg="100")],
                   invoices=[invoice("INV-1", "ORD-1", "132.60"), invoice("INV-2", "ORD-2", "132.61")])
    found = exceptions_of(conn)
    assert "BILL-INV-1" not in found
    assert found["BILL-INV-2"]["impact_cents"] == 261 and found["BILL-INV-2"]["subtype"] == "above_contract_rate"


def test_minimum_tolerance_on_small_invoices():
    # RDR, 10 kg: contract $35.00 + 10 x $0.75 = $42.50. 2% is $0.85, so the $1.00 minimum applies.
    conn = make_db([order("ORD-1", carrier="RDR", kg="10"), order("ORD-2", carrier="RDR", kg="10")],
                   invoices=[invoice("INV-1", "ORD-1", "43.50", carrier="RDR"), invoice("INV-2", "ORD-2", "43.51", carrier="RDR")])
    found = exceptions_of(conn)
    assert "BILL-INV-1" not in found and found["BILL-INV-2"]["impact_cents"] == 101


def test_undercharge_and_foreign_currency_equal_to_contract_pass():
    # EUR 120.37 x 1.08 = 129.9996 -> $130.00, the contract price exactly.
    conn = make_db([order("ORD-1", kg="100", promised="2026-12-31"), order("ORD-2", kg="100", promised="2026-12-31")],
                   invoices=[invoice("INV-1", "ORD-1", "120.37", currency="EUR"), invoice("INV-2", "ORD-2", "99.00")])
    assert exceptions_of(conn) == {}


def test_second_bill_for_the_same_order_is_disputed_in_full():
    conn = make_db([order("ORD-1", kg="100")], invoices=[
        invoice("INV-2", "ORD-1", "130.00", date="2026-12-09"), invoice("INV-1", "ORD-1", "130.00", date="2026-12-07"),
        invoice("INV-3", "ORD-1", "131.00", date="2026-12-09")])
    found = exceptions_of(conn)
    assert "BILL-INV-1" not in found                                   # the earliest invoice is the original
    assert found["BILL-INV-2"]["impact_cents"] == 13000 and found["BILL-INV-2"]["subtype"] == "duplicate_invoice"
    assert found["BILL-INV-3"]["impact_cents"] == 13100


def test_any_bill_on_a_cancelled_order_is_disputed_in_full():
    conn = make_db([order("ORD-1", status="Cancelled", kg="100")], invoices=[invoice("INV-1", "ORD-1", "130.00"), invoice("INV-2", "ORD-1", "130.00")])
    found = exceptions_of(conn)
    assert {k: (v["subtype"], v["impact_cents"]) for k, v in found.items()} == {
        "BILL-INV-1": ("cancelled_shipment", 13000), "BILL-INV-2": ("cancelled_shipment", 13000)}


# ---- orphans and conflicts ---------------------------------------------------------

def test_records_with_no_valid_order_are_raised_not_dropped():
    conn = make_db([order("ORD-1", promised="2026-12-31")],
                   events=[event("EVT-1", "ORD-404", "PickedUp", "2026-12-02T10:00:00Z"), event("EVT-2", "ORD-404", "InTransit", "2026-12-03T10:00:00Z")],
                   invoices=[invoice("INV-1", "ORD-404", "500.00")], claims=[claim("CLM-1", "ORD-405", "75.00")])
    found = exceptions_of(conn)
    assert found["ORPH-TRK-ORD-404"]["impact_cents"] == 0 and found["ORPH-TRK-ORD-404"]["carrier"] == "NSF"
    assert found["ORPH-INV-1"]["impact_cents"] == 50000
    assert found["ORPH-CLM-1"]["impact_cents"] == 7500 and found["ORPH-CLM-1"]["carrier"] == "UNKNOWN"
    assert set(found) == {"ORPH-TRK-ORD-404", "ORPH-INV-1", "ORPH-CLM-1"}
    assert all(found[k]["tier"] == "Unknown" for k in found)


def test_contradictions():
    conn = make_db(
        [order("ORD-1", status="Cancelled", kg="100"), order("ORD-2", promised="2026-12-05"), order("ORD-3", promised="2026-12-05"),
         order("ORD-4", promised="2026-12-05")],
        events=[event("EVT-1", "ORD-1", "PickedUp", "2026-12-02T10:00:00Z"),
                event("EVT-2", "ORD-2", "Delivered", "2026-12-04T10:00:00Z"), event("EVT-3", "ORD-2", "InTransit", "2026-12-04T18:00:00Z"),
                event("EVT-4", "ORD-3", "Delivered", "2026-12-04T10:00:00Z"),
                event("EVT-5", "ORD-4", "Delivered", "2026-12-07T10:00:00Z")],
        claims=[claim("CLM-1", "ORD-3", "200.00", "late_delivery"), claim("CLM-2", "ORD-3", "90.00", "damaged"),
                claim("CLM-3", "ORD-4", "100.00", "late_delivery")])
    found = exceptions_of(conn)
    assert found["CONF-ORD-1-CANCELLED"]["impact_cents"] == 0
    assert found["CONF-ORD-2-SEQUENCE"]["impact_cents"] == 0
    assert found["CONF-CLM-1"]["impact_cents"] == 20000              # on time, yet a late-delivery claim: hold the whole claim
    assert "CONF-CLM-2" not in found                                 # a damage claim cannot be checked against tracking
    assert "CONF-CLM-3" not in found and found["SLA-ORD-4"]["impact_cents"] == 10000   # really late: the claim is consistent
    assert conn.execute("SELECT sla_outcome FROM order_facts WHERE order_id = 'ORD-2'").fetchone()[0] == "met"


def test_missing_carrier_is_filled_only_when_the_evidence_agrees():
    conn = make_db(
        [order("ORD-1", carrier=""), order("ORD-2", carrier="N/A"), order("ORD-3", carrier=None), order("ORD-4", carrier="")],
        events=[event("EVT-1", "ORD-1", "PickedUp", "2026-12-02T10:00:00Z", carrier="RDR"),
                event("EVT-2", "ORD-3", "PickedUp", "2026-12-02T10:00:00Z", carrier="RDR"),
                event("EVT-3", "ORD-3", "InTransit", "2026-12-03T10:00:00Z", carrier="CPL")],
        invoices=[invoice("INV-1", "ORD-2", "50.00", carrier="BLX")])
    got = {r["order_id"]: (r["carrier"], r["carrier_source"]) for r in conn.execute("SELECT * FROM orders")}
    assert got == {"ORD-1": ("RDR", "tracking"), "ORD-2": ("BLX", "invoice"), "ORD-3": (None, None), "ORD-4": (None, None)}


def test_every_dollar_is_counted_once():
    """Exception IDs are unique and each maps to exactly one fix, so the totals cannot double count."""
    conn = make_db([order(promised="2026-12-26", kg="100")], [event("EVT-1", "ORD-1", "InTransit", "2026-12-25T00:00:00Z")],
                   invoices=[invoice("INV-1", "ORD-1", "200.00"), invoice("INV-2", "ORD-1", "200.00")])
    rows = conn.execute("SELECT exception_id, fix_code, impact_cents FROM exceptions").fetchall()
    assert len({r["exception_id"] for r in rows}) == len(rows) == 4
    by_fix = dict(conn.execute("SELECT fix_code, SUM(impact_cents) FROM exceptions GROUP BY fix_code").fetchall())
    assert sum(by_fix.values()) == sum(r["impact_cents"] for r in rows) == 10000 + 15000 + 7000 + 20000


def test_records_from_different_systems_that_share_a_number_never_collide():
    """An invoice and a refund claim both numbered X1, both pointing at an order the ERP does not have.
    Each is raised, under its own exception ID. (Before this was fixed, the second one stopped the whole run.)"""
    conn = make_db(invoices=[invoice("X1", "ORD-7777", "10.00")], claims=[claim("X1", "ORD-7777", "12.00", "damaged")])
    found = exceptions_of(conn)
    assert set(found) == {"ORPH-INV-X1", "ORPH-CLM-X1"}
    assert (found["ORPH-INV-X1"]["impact_cents"], found["ORPH-CLM-X1"]["impact_cents"]) == (1000, 1200)
    # the usual IDs are unchanged
    conn = make_db(invoices=[invoice("INV-9", "ORD-7777", "10.00")], claims=[claim("CLM-9", "ORD-7777", "12.00", "damaged")])
    assert set(exceptions_of(conn)) == {"ORPH-INV-9", "ORPH-CLM-9"}


def test_if_two_exceptions_ever_ask_for_the_same_id_both_are_kept():
    from swiftship.reconcile import _make_ids_unique
    wanted = [{"exception_id": "ORPH-INV-X1"}, {"exception_id": "SLA-ORD-1"}, {"exception_id": "ORPH-INV-X1"}, {"exception_id": "ORPH-INV-X1"}]
    _make_ids_unique(wanted)
    assert [w["exception_id"] for w in wanted] == ["ORPH-INV-X1", "SLA-ORD-1", "ORPH-INV-X1-2", "ORPH-INV-X1-3"]
    # and the real thing: invoice X1 and invoice INV-X1, both orphans, would both be ORPH-INV-X1
    conn = make_db(invoices=[invoice("X1", "ORD-7777", "10.00"), invoice("INV-X1", "ORD-7777", "20.00")])
    found = exceptions_of(conn)
    assert len(found) == 2 and sum(row["impact_cents"] for row in found.values()) == 3000
    for exception_id in found:                                   # every one of them can still be explained and checked
        from swiftship import comms
        assert comms.check(conn, comms.diagnosis(conn, exception_id)).ok


def test_a_promise_far_in_the_future_cannot_reach_the_rules():
    """The rules add a day to the promised date. A placeholder year would overflow that sum, so it never gets this far."""
    from swiftship import db, ingest
    conn = db.connect(":memory:")
    outcome = ingest.ingest_record(conn, "orders", order(promised="9999-12-31"), "f", 1)
    assert outcome.result == "quarantined" and outcome.reason_code == "DATE_OUT_OF_RANGE"
    edge = make_db([order(promised="2099-12-31", order_date="2099-12-30")], as_of="2099-12-31T12:00:00Z")
    assert edge.execute("SELECT sla_deadline, sla_outcome FROM order_facts").fetchone()[:] == ("2100-01-01T00:00:00Z", "open")
