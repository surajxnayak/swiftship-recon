"""The whole seed dataset against the answer key, to the cent.

The answer key (tests/fixtures/seed_answer_key.json) is written by scripts/generate_seed.py from
the clean truth, with its own arithmetic, before the data is made messy. The pipeline only ever
sees the messy files. If parsing, de-duplication, ordering or any rule drifts, this fails.
"""
from swiftship import impact


def test_exceptions_match_the_answer_key_exactly(seeded, answer_key):
    got = {r["exception_id"]: {"type": r["type"], "subtype": r["subtype"], "impact_cents": r["impact_cents"],
                               "carrier": r["carrier"], "tier": r["tier"]}
           for r in seeded.execute("SELECT * FROM exceptions")}
    expected = answer_key["exceptions"]
    assert sorted(got) == sorted(expected)
    assert got == expected


def test_totals_match_the_answer_key(seeded, answer_key):
    assert impact.total_at_risk(seeded)["cents"] == answer_key["total_cents"]
    assert {row["type"]: row["cents"] for row in impact.by_type(seeded)} == answer_key["total_by_type_cents"]


def test_headline_numbers_worked_out_by_hand(seeded):
    """Independent of the generator too: these were added up by hand from the scenario table."""
    by_type = {row["type"]: (row["count"], row["cents"]) for row in impact.by_type(seeded)}
    assert by_type["SLA_BREACH"] == (15, 842910)            # $8,429.10
    assert by_type["BILLING_OVERCHARGE"] == (14, 375311)    # $3,753.11
    assert by_type["STALLED_SHIPMENT"] == (5, 236500)       # $2,365.00
    assert by_type["ORPHAN_OR_CONFLICT"] == (15, 217740)    # $2,177.40
    assert impact.total_at_risk(seeded)["cents"] == 1672461  # $16,724.61

    cents = dict(seeded.execute("SELECT exception_id, impact_cents FROM exceptions").fetchall())
    assert cents["SLA-ORD-1017"] == 225000      # Enterprise, 6 days late: capped at 25% of $9,000.00
    assert cents["SLA-ORD-1048"] == 164000      # Enterprise, 4 days overdue: 20% of $8,200.00
    assert cents["STALL-ORD-1048"] == 41000     # cap $2,050.00 minus the $1,640.00 already counted
    assert cents["STALL-ORD-1040"] == 0         # already at the cap: nothing more to lose
    assert cents["STALL-ORD-1054"] == 140000    # Enterprise cap, 25% of $5,600.00, not yet late
    assert cents["SLA-ORD-1038"] == 2960        # Standard, 1 day: 2% of $1,480.00
    assert cents["SLA-ORD-1050"] == 11400       # never picked up, 3 days overdue: 6% of $1,900.00
    rdr_sla = seeded.execute("SELECT SUM(impact_cents) FROM exceptions WHERE type = 'SLA_BREACH' AND carrier = 'RDR'").fetchone()[0]
    assert rdr_sla == 607350                    # $6,073.50 of the $8,429.10


def test_boundary_records(seeded):
    ids = {r["exception_id"] for r in seeded.execute("SELECT exception_id FROM exceptions")}
    facts = {r["order_id"]: r for r in seeded.execute("SELECT * FROM order_facts")}
    assert facts["ORD-1055"]["minutes_since_scan"] == 48 * 60 and "STALL-ORD-1055" not in ids       # exactly 48h
    assert facts["ORD-1057"]["minutes_since_scan"] == 48 * 60 + 5 and "STALL-ORD-1057" in ids       # 48h 05m
    assert facts["ORD-1058"]["minutes_since_scan"] == 47 * 60 and "STALL-ORD-1058" not in ids       # 47h
    assert facts["ORD-1049"]["delivered_at"] == "2026-12-26T23:58:00Z" and facts["ORD-1049"]["sla_outcome"] == "met"
    assert facts["ORD-1026"]["delivered_at"] == "2026-12-14T00:20:00Z" and facts["ORD-1026"]["days_late"] == 1
    invoice_of = {r["order_id"]: r["invoice_id"] for r in seeded.execute("SELECT order_id, invoice_id FROM invoices ORDER BY invoice_date DESC, invoice_id DESC")}
    assert f"BILL-{invoice_of['ORD-1010']}" not in ids       # exactly at tolerance
    assert f"BILL-{invoice_of['ORD-1014']}" not in ids       # inside the $1.00 minimum tolerance
    assert f"BILL-{invoice_of['ORD-1016']}" not in ids       # EUR, equal to contract after conversion
    assert f"BILL-{invoice_of['ORD-1033']}" not in ids       # GBP
    assert f"BILL-{invoice_of['ORD-1005']}" not in ids       # INR
    assert f"BILL-{invoice_of['ORD-1008']}" not in ids       # 339.705 rounds to $339.71


def test_carrier_backfill(seeded, answer_key):
    got = {r["order_id"]: r["carrier_source"] for r in seeded.execute("SELECT order_id, carrier_source FROM orders WHERE carrier_erp IS NULL")}
    assert got == answer_key["carrier_backfill"]


def test_breach_rate(seeded):
    stats = impact.sla_stats(seeded)
    assert (stats["breached"], stats["due"], stats["rate"]) == (15, 45, "33.3")
    assert impact.sla_stats(seeded, carriers=["RDR"])["rate"] == "72.7"      # 8 of 11
    assert impact.sla_stats(seeded, tiers=["Enterprise"]) == {"breached": 8, "due": 21, "orders": 26, "rate": "38.1"}


def test_filters_and_totals_add_up(seeded):
    total = impact.total_at_risk(seeded)["cents"]
    assert sum(row["cents"] for row in impact.by_carrier(seeded)) == total
    assert sum(row["cents"] for row in impact.by_tier(seeded)) == total
    assert sum(row["cents"] for row in impact.by_subtype(seeded)) == total
    assert sum(fix["cents"] for fix in impact.top_fixes(seeded, limit=None)) == total
    assert sum(row["cents"] for row in impact.by_type_and_carrier(seeded)) == total
    one = impact.total_at_risk(seeded, carriers=["CPL"], tiers=["Standard"], types=["BILLING_OVERCHARGE"])
    rows = impact.exceptions(seeded, carriers=["CPL"], tiers=["Standard"], types=["BILLING_OVERCHARGE"])
    assert one["cents"] == sum(r["impact_cents"] for r in rows) == 265575 and one["count"] == len(rows) == 5
    assert all(r["carrier"] == "CPL" and r["tier"] == "Standard" and r["type"] == "BILLING_OVERCHARGE" for r in rows)


def test_top_three_fixes(seeded):
    fixes = impact.top_fixes(seeded, 3)
    assert [(f["fix_code"], f["cents"], f["count"]) for f in fixes] == [
        ("CARRIER_SLA", 842910, 15), ("INVOICE_AUDIT", 375311, 14), ("STALL_ALERT", 236500, 5)]
    assert fixes[0]["lead_carrier"] == "RDR" and fixes[0]["lead_carrier_share"] == "72.1"


def test_kpis(seeded):
    kpis = impact.kpis(seeded)
    assert kpis["risk"]["open_cents"] == 1672461 and kpis["risk"]["count"] == 49
    assert kpis["overcharges"]["cents"] == 375311 and kpis["overcharges"]["count"] == 14
    assert kpis["quarantine"]["open"] == 21 and kpis["quarantine"]["backlog_alert"] is False
    assert kpis["sla"]["rate"] == "33.3"
    filtered = impact.kpis(seeded, types=["SLA_BREACH"])
    assert filtered["risk"]["cents"] == 842910 and filtered["overcharges"]["cents"] == 375311   # the overcharge tile ignores the type filter


def test_feed_health(seeded):
    health = {row["carrier"]: row for row in impact.feed_health(seeded)}
    assert set(health) == {"NSF", "BLX", "RDR", "CPL"} and not any(row["alert"] for row in health.values())
    assert health["RDR"]["minutes_silent"] == 8 * 60 + 15
