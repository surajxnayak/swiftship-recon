"""Build the messy seed dataset for SwiftShip, plus an answer key.

    python scripts/generate_seed.py

Writes
    data/seed/...                         the three systems' exports, deliberately messy
    tests/fixtures/seed_answer_key.json   what a correct pipeline must find (used by the tests)
    docs/SEED_DATA.md                     the catalogue of planted faults, for humans

How it works: every order starts as a clean, fully known "truth" (who, when, how
much, what really happened). The answer key is worked out from that truth with
simple arithmetic written here, on purpose NOT by calling the pipeline. Only then
is the data made messy: mixed date and currency formats, duplicates, events out
of order, orphans and unreadable records. The pipeline has to recover the truth
from the mess, and tests/test_seed_answer_key.py checks that it does, to the cent.

The output is deterministic: running this twice gives byte-identical files.
All company and carrier names are fictional.
"""
from __future__ import annotations

import csv
import io
import json
from datetime import date, datetime, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SEED = ROOT / "data" / "seed"
UTC = timezone.utc
AS_OF = datetime(2026, 12, 28, 6, 0, tzinfo=UTC)
TERMS = json.loads((ROOT / "config" / "contract_terms.json").read_text(encoding="utf-8"))

CUSTOMERS = {
    "HAL": ("Halcyon Medical Supply", "Enterprise"),
    "ORB": ("Orbit Retail Group", "Enterprise"),
    "VAN": ("Vantage Auto Parts", "Enterprise"),
    "KES": ("Kestrel Fresh Foods", "Enterprise"),
    "PIN": ("Pinecrest Hardware", "Standard"),
    "LUM": ("Lumen Office Supply", "Standard"),
    "MAR": ("Marlow, Finch & Co", "Standard"),
    "TID": ("Tideline Outfitters", "Standard"),
    "COP": ("Copperfield Crafts", "Standard"),
    "BRI": ("Brightwater Pet Supply", "Standard"),
}
ROUTES = {  # origin, hub, destination
    "NSF": ["Chicago, IL", "Columbus, OH", "Pittsburgh, PA"],
    "BLX": ["Dallas, TX", "Atlanta, GA", "Charlotte, NC"],
    "RDR": ["Oklahoma City, OK", "Memphis, TN", "Nashville, TN"],
    "CPL": ["Los Angeles, CA", "Sacramento, CA", "Portland, OR"],
}
CARRIER_NAMES = {code: c["name"] for code, c in TERMS["carriers"].items()}


# ---------------------------------------------------------------------------------
# small helpers
# ---------------------------------------------------------------------------------

def day(text: str) -> date:
    """'12-03' -> 2026-12-03, '01-02' -> 2027-01-02."""
    month, dom = (int(part) for part in text.split("-"))
    return date(2027 if month == 1 else 2026, month, dom)


def at(d: date, hour: int, minute: int) -> datetime:
    return datetime(d.year, d.month, d.day, hour, minute, tzinfo=UTC)


def stamp(text: str) -> datetime:
    """'12-25 22:10' -> aware UTC datetime."""
    d, clock = text.split(" ")
    hour, minute = (int(part) for part in clock.split(":"))
    return at(day(d), hour, minute)


def cents(amount) -> int:
    return int((Decimal(str(amount)) * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def money(c: int) -> str:
    return f"{c // 100}.{c % 100:02d}"


def contracted_cents(carrier: str, kg: str) -> int:
    """Independent copy of the contract formula: base fee + kg x rate."""
    terms = TERMS["carriers"][carrier]
    return cents(Decimal(terms["base_usd"]) + Decimal(terms["per_kg_usd"]) * Decimal(kg))


def penalty_cents(tier: str, days_late: int, value_cents: int) -> int:
    term = TERMS["sla_penalty"][tier]
    percent = min(Decimal(term["cap_percent"]), Decimal(term["percent_per_day"]) * days_late)
    return int((Decimal(value_cents) * percent / 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def cap_cents(tier: str, value_cents: int) -> int:
    percent = Decimal(TERMS["sla_penalty"][tier]["cap_percent"])
    return int((Decimal(value_cents) * percent / 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def to_usd_cents(amount: str, currency: str) -> int:
    return cents(Decimal(amount) * Decimal(TERMS["fx_rates_to_usd"][currency]))


def tolerance_cents(contract: int) -> int:
    tol = TERMS["billing_tolerance"]
    by_percent = int((Decimal(contract) * Decimal(tol["percent"]) / 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
    return max(cents(tol["minimum_usd"]), by_percent)


# ---------------------------------------------------------------------------------
# the truth: 64 orders, what really happened to each
# (number, customer, carrier, order date, promised date, value $, weight kg, status, scenario, options)
# ---------------------------------------------------------------------------------

ORDERS = [
    (1001, "HAL", "NSF", "11-28", "12-02", "5200.00", "410", "A", "ontime", dict(early=1, claim=("damaged", "120.00"))),
    (1002, "PIN", "RDR", "11-28", "12-01", "2200.00", "300", "A", "late", dict(days=2, cause="dwell", erp_fault="bad_date")),
    (1003, "TID", "CPL", "11-29", "12-03", "2400.00", "260", "A", "ontime", dict(early=0, dup=True)),
    (1004, "HAL", "RDR", "11-29", "12-03", "6400.00", "480", "A", "late", dict(days=2, cause="dwell", claim=("late_delivery", "640.00"))),
    (1005, "LUM", "RDR", "11-30", "12-04", "1600.00", "500", "A", "ontime", dict(early=1, inv=("INR", "34200"))),
    (1006, "COP", "CPL", "11-30", "12-05", "1250.00", "200", "A", "ontime", dict(early=0, inv=("USD", "285.75"))),
    (1007, "ORB", "BLX", "12-01", "12-04", "4300.00", "290", "A", "ontime", dict(early=0, claim=("late_delivery", "300.00"))),
    (1008, "BRI", "NSF", "12-01", "12-05", "2100.00", "333", "A", "ontime", dict(early=1, inv=("USD", "339.705"))),
    (1009, "ORB", "RDR", "12-02", "12-05", "3850.00", "260", "A", "late", dict(days=1, cause="dwell", claim=("late_delivery", "192.50"))),
    (1010, "MAR", "CPL", "12-02", "12-07", "1700.00", "240", "A", "ontime", dict(early=2, inv=("USD", "336.60"))),
    (1011, "VAN", "BLX", "12-03", "12-07", "3600.00", "185", "A", "ontime", dict(early=0, surcharge=True)),
    (1012, "PIN", "BLX", "12-03", "12-08", "1850.00", "320", "A", "ontime", dict(early=1, surcharge=True)),
    (1013, "PIN", "RDR", "12-03", "12-08", "2200.00", "380", "A", "late", dict(days=3, cause="dwell", dup=True)),
    (1014, "COP", "RDR", "12-04", "12-08", "640.00", "12", "A", "ontime", dict(early=0, inv=("USD", "44.95"))),
    (1015, "KES", "BLX", "12-04", "12-08", "5100.00", "360", "A", "ontime", dict(early=1)),
    (1016, "LUM", "NSF", "12-05", "12-09", "1980.00", "300", "A", "ontime", dict(early=0, inv=("EUR", "287.50"), claim=("not_delivered", "495.00"))),
    (1017, "VAN", "RDR", "12-05", "12-09", "9000.00", "720", "A", "late", dict(days=6, cause="dwell", claim=("late_delivery", "2250.00"))),
    (1018, "TID", "CPL", "12-06", "12-10", "3900.00", "1480", "A", "ontime", dict(early=0, dup=True)),
    (1019, "KES", "BLX", "12-06", "12-10", "6200.00", "540", "A", "ontime", dict(early=1, surcharge=True)),
    (1020, "BRI", "NSF", "12-07", "12-11", "2750.00", "230", "A", "ontime", dict(early=0)),
    (1021, "LUM", "RDR", "12-07", "12-11", "1750.00", "210", "A", "late", dict(days=7, cause="dwell")),
    (1022, "COP", "CPL", "12-08", "12-12", "1100.00", "140", "C", "none", dict()),
    (1023, "HAL", "NSF", "12-08", "12-12", "4450.00", "390", "A", "ontime", dict(early=1)),
    (1024, "MAR", "BLX", "12-09", "12-14", "2050.00", "175", "A", "ontime", dict(early=2)),
    (1025, "TID", "NSF", "12-09", "12-13", "2300.00", "280", "A", "ontime", dict(early=1, erp_fault="bad_value")),
    (1026, "KES", "NSF", "12-10", "12-13", "4800.00", "350", "A", "late", dict(days=1, cause="late_pickup")),
    (1027, "ORB", "NSF", "12-10", "12-14", "5600.00", "450", "A", "ontime", dict(early=0, inv=("INR", "41250"), memo="Linehaul plus handling fee")),
    (1028, "PIN", "CPL", "12-11", "12-15", "1350.00", "95", "A", "ontime", dict(early=1)),
    (1029, "ORB", "BLX", "12-11", "12-16", "3300.00", "210", "C", "none", dict(invoice_anyway=True, erp_carrier="")),
    (1030, "TID", "BLX", "12-12", "12-16", "2950.00", "410", "A", "late", dict(days=2, cause="dwell", surcharge=True)),
    (1031, "BRI", "RDR", "12-12", "12-16", "1900.00", "220", "A", "ontime", dict(early=0)),
    (1032, "VAN", "BLX", "12-13", "12-17", "4700.00", "275", "A", "ontime", dict(early=1, surcharge=True)),
    (1033, "MAR", "CPL", "12-13", "12-17", "1450.00", "150", "A", "ontime", dict(early=0, inv=("GBP", "172.60"))),
    (1034, "HAL", "RDR", "12-14", "12-17", "5200.00", "430", "A", "late", dict(days=3, cause="dwell", claim=("late_delivery", "780.00"))),
    (1035, "LUM", "NSF", "12-14", "12-18", "1500.00", "110", "A", "ontime", dict(early=1, stray_scan="12-18 02:15")),
    (1036, "MAR", "CPL", "12-15", "12-19", "1650.00", "164", "C", "ontime", dict(early=1)),
    (1037, "KES", "NSF", "12-15", "12-19", "3900.00", "305", "A", "ontime", dict(early=0, erp_carrier="")),
    (1038, "COP", "CPL", "12-16", "12-19", "1480.00", "120", "A", "late", dict(days=1, cause="failed_attempt", dup=True)),
    (1039, "BRI", "CPL", "12-16", "12-20", "1250.00", "90", "A", "ontime", dict(early=1, erp_fault="bad_tier", no_invoice=True)),
    (1040, "HAL", "CPL", "12-17", "12-21", "4100.00", "285", "A", "explicit", dict(events=[
        ("PickedUp", "12-18 11:20", 0), ("InTransit", "12-19 04:10", 1), ("InTransit", "12-22 09:30", 1)])),
    (1041, "BRI", "RDR", "12-17", "12-20", "3300.00", "340", "A", "late", dict(days=4, cause="dwell", claim=("late_delivery", "264.00"))),
    (1042, "PIN", "BLX", "12-18", "12-22", "1200.00", "85", "A", "ontime", dict(early=0, erp_carrier="N/A")),
    (1043, "PIN", None, "12-18", "12-23", "1750.00", "130", "C", "none", dict(erp_carrier="")),
    (1044, "VAN", "CPL", "12-19", "12-23", "4200.00", "310", "A", "ontime", dict(early=1)),
    (1045, "ORB", "NSF", "12-19", "12-22", "7250.00", "620", "A", "late", dict(days=2, cause="dwell", inv=("USD", "778.00"), memo="Billed weight 820 kg")),
    (1046, "MAR", "BLX", "12-20", "12-24", "1950.00", "160", "A", "ontime", dict(early=1, erp_fault="unquoted_comma", no_invoice=True)),
    (1047, "HAL", "CPL", "12-20", "12-24", "5800.00", "445", "A", "ontime", dict(early=0)),
    (1048, "VAN", "RDR", "12-20", "12-24", "8200.00", "610", "A", "explicit", dict(dispatch_invoice=True, events=[
        ("PickedUp", "12-21 10:15", 0), ("InTransit", "12-22 03:40", 1), ("Delayed", "12-23 14:05", 1), ("InTransit", "12-25 22:10", 1)])),
    (1049, "TID", "NSF", "12-21", "12-26", "2300.00", "190", "A", "ontime", dict(early=0, deliver_at="23:58")),
    (1050, "LUM", None, "12-21", "12-25", "1900.00", "175", "A", "none", dict(erp_carrier="")),
    (1051, "PIN", "NSF", "12-22", "12-26", "2600.00", "215", "A", "explicit", dict(dispatch_invoice=True, events=[
        ("PickedUp", "12-23 09:25", 0), ("InTransit", "12-24 03:15", 1), ("InTransit", "12-26 16:40", 2), ("OutForDelivery", "12-27 15:30", 2)])),
    (1052, "KES", "BLX", "12-22", "12-27", "4950.00", "330", "A", "ontime", dict(early=0)),
    (1053, "ORB", "CPL", "12-23", "12-27", "3700.00", "265", "A", "ontime", dict(early=1)),
    (1054, "KES", "RDR", "12-23", "12-29", "5600.00", "400", "A", "explicit", dict(events=[
        ("PickedUp", "12-24 08:50", 0), ("InTransit", "12-25 09:40", 1)])),
    (1055, "VAN", "NSF", "12-23", "12-29", "6900.00", "505", "A", "explicit", dict(dispatch_invoice=True, events=[
        ("PickedUp", "12-24 10:05", 0), ("InTransit", "12-26 06:00", 1)])),
    (1056, "BRI", "NSF", "12-24", "12-31", "3150.00", "245", "A", "explicit", dict(events=[
        ("PickedUp", "12-25 09:10", 0), ("Delayed", "12-25 20:00", 1)])),
    (1057, "TID", "BLX", "12-24", "12-30", "2400.00", "180", "A", "explicit", dict(events=[
        ("PickedUp", "12-25 07:30", 0), ("InTransit", "12-26 05:55", 1)])),
    (1058, "HAL", "CPL", "12-24", "12-29", "4600.00", "355", "A", "explicit", dict(dispatch_invoice=True, events=[
        ("PickedUp", "12-25 08:15", 0), ("InTransit", "12-26 07:00", 1)])),
    (1059, "COP", "BLX", "12-25", "12-30", "1300.00", "100", "A", "explicit", dict(events=[
        ("PickedUp", "12-26 09:45", 0), ("InTransit", "12-27 14:20", 1)])),
    (1060, "LUM", "CPL", "12-25", "12-31", "1700.00", "135", "A", "explicit", dict(erp_carrier=None, events=[
        ("PickedUp", "12-26 11:30", 0), ("InTransit", "12-27 09:05", 1)])),
    (1061, "ORB", "RDR", "12-26", "12-31", "5400.00", "420", "A", "explicit", dict(events=[
        ("PickedUp", "12-27 08:20", 0), ("InTransit", "12-27 21:45", 1)])),
    (1062, "MAR", "NSF", "12-26", "01-02", "2150.00", "170", "A", "explicit", dict(events=[
        ("PickedUp", "12-27 10:40", 0), ("InTransit", "12-27 18:30", 1)])),
    (1063, "PIN", "RDR", "12-27", "01-02", "1450.00", "115", "A", "explicit", dict(events=[
        ("PickedUp", "12-27 16:10", 0)])),
    (1064, "COP", None, "12-27", "01-03", "980.00", "70", "A", "none", dict(erp_carrier="TBD")),
]

# Records that point at orders the ERP has never heard of.
ORPHAN_EVENTS = [
    ("ORD-9001", "NSF", [("PickedUp", "12-10 09:12", "Chicago, IL"), ("InTransit", "12-11 03:40", "Columbus, OH"),
                         ("Delivered", "12-12 13:05", "Pittsburgh, PA")]),
    ("SHP-77410", "CPL", [("PickedUp", "12-15 10:30", "Los Angeles, CA"), ("InTransit", "12-16 04:45", "Sacramento, CA")]),
]
ORPHAN_INVOICES = [  # order, carrier, amount, invoice date
    ("ORD-9001", "NSF", "412.00", "12-14"),
    ("ORD-9002", "BLX", "268.40", "12-17"),
]
ORPHAN_CLAIM = ("ORD-9003", "Tideline Outfitters", "150.00", "damaged", "12-19")


class Order:
    def __init__(self, row):
        (self.n, cust, self.carrier, od, pd, value, self.kg, status, self.scenario, self.opt) = row
        self.id = f"ORD-{self.n}"
        self.customer, self.tier = CUSTOMERS[cust]
        self.order_date, self.promised = day(od), day(pd)
        self.value_cents = cents(value)
        self.status = "Cancelled" if status == "C" else "Active"
        self.erp_fault = self.opt.get("erp_fault")
        self.events = self._timeline()          # [(status, datetime, location)]
        self.delivered_at = next((when for status, when, _ in self.events if status == "Delivered"), None)

    @property
    def loaded(self) -> bool:
        """True when the ERP row is readable, so the order exists as far as the pipeline is concerned."""
        return self.erp_fault is None

    def _timeline(self):
        n, od, opt = self.n, self.order_date, self.opt
        if self.scenario == "none":
            return []
        route = ROUTES[self.carrier]
        if self.scenario == "explicit":
            return [(status, stamp(when), route[where]) for status, when, where in opt["events"]]

        pickup = at(od + timedelta(days=1), 8 + n % 7, (n * 7) % 60)
        if self.scenario == "ontime":
            deliver_day = self.promised - timedelta(days=opt.get("early", 0))
        else:
            deliver_day = self.promised + timedelta(days=opt["days"])
        if "deliver_at" in opt:
            hour, minute = (int(part) for part in opt["deliver_at"].split(":"))
            delivered = at(deliver_day, hour, minute)
        else:
            delivered = at(deliver_day, 10 + n % 8, (n * 13) % 60)
        out_for_delivery = at(deliver_day, 6 + n % 3, (n * 17) % 60)
        hub = at(od + timedelta(days=2), 3, (n * 11) % 60)

        cause = opt.get("cause")
        if cause == "dwell":            # reaches the hub on time, then sits there
            return [
                ("PickedUp", pickup, route[0]),
                ("InTransit", hub, route[1]),
                ("Delayed", at(od + timedelta(days=2), 19, (n * 23) % 60), route[1]),
                ("InTransit", at(deliver_day - timedelta(days=1), 21, (n * 29) % 60), route[2]),
                ("OutForDelivery", out_for_delivery, route[2]),
                ("Delivered", delivered, route[2]),
            ]
        if cause == "late_pickup":      # carrier collects on the promised day itself
            return [
                ("PickedUp", at(self.promised, 8, (n * 7) % 60), route[0]),
                ("InTransit", at(self.promised, 15, (n * 11) % 60), route[1]),
                ("OutForDelivery", at(self.promised, 21, (n * 17) % 60), route[2]),
                ("Delivered", at(deliver_day, 0, 20), route[2]),
            ]
        if cause == "failed_attempt":   # out for delivery on the promised day, delivered the next afternoon
            return [
                ("PickedUp", pickup, route[0]),
                ("InTransit", hub, route[1]),
                ("OutForDelivery", at(self.promised, 7, (n * 17) % 60), route[2]),
                ("Delivered", at(deliver_day, 14, (n * 13) % 60), route[2]),
            ]
        events = [("PickedUp", pickup, route[0]), ("InTransit", hub, route[1])]
        if (deliver_day - od).days >= 4:
            events.append(("InTransit", at(deliver_day - timedelta(days=1), 15, (n * 19) % 60), route[1]))
        events += [("OutForDelivery", out_for_delivery, route[2]), ("Delivered", delivered, route[2])]
        if "stray_scan" in opt:         # a scan timestamped after delivery: a contradiction
            events.append(("InTransit", stamp(opt["stray_scan"]), route[1]))
        return events


ALL_ORDERS = [Order(row) for row in ORDERS]
BY_ID = {o.id: o for o in ALL_ORDERS}


# ---------------------------------------------------------------------------------
# clean invoices and claims (the truth), then the answer key
# ---------------------------------------------------------------------------------

def build_invoices():
    """One list of clean invoice facts: order, carrier, amount as written, currency, date, memo, role."""
    rows = []
    for o in ALL_ORDERS:
        opt = o.opt
        billed = (o.delivered_at is not None and not opt.get("no_invoice")) or opt.get("invoice_anyway") or opt.get("dispatch_invoice")
        if not billed:
            continue
        contract = contracted_cents(o.carrier, o.kg)
        if o.delivered_at is not None:
            when = o.delivered_at.date() + timedelta(days=1)
        elif o.events:
            when = o.events[0][1].date() + timedelta(days=1)
        else:
            when = o.order_date + timedelta(days=2)
        when = min(when, AS_OF.date() - timedelta(days=1))   # nothing is invoiced after the snapshot
        amount, currency, memo = money(contract), "USD", opt.get("memo", "Linehaul")
        if opt.get("surcharge"):
            amount = money(cents(Decimal(contract) * Decimal("1.12") / 100))
            memo = "Linehaul incl. fuel surcharge 12%"
        if "inv" in opt:
            currency, amount = opt["inv"]
        rows.append(dict(order=o.id, carrier=o.carrier, amount=amount, currency=currency, date=when, memo=memo, role="original"))
        if opt.get("dup"):
            rows.append(dict(order=o.id, carrier=o.carrier, amount=amount, currency=currency,
                             date=when + timedelta(days=2), memo="Re-issued invoice", role="duplicate"))
    for order_id, carrier, amount, when in ORPHAN_INVOICES:
        rows.append(dict(order=order_id, carrier=carrier, amount=amount, currency="USD", date=day(when), memo="Linehaul", role="orphan"))
    rows.sort(key=lambda r: (r["date"], r["order"], r["role"] != "original"))
    for number, row in enumerate(rows, start=1):
        row["id"] = f"INV-{20000 + number}"
        row["usd_cents"] = to_usd_cents(row["amount"], row["currency"])
    return rows


def build_claims():
    rows = []
    for o in ALL_ORDERS:
        if "claim" in o.opt:
            reason, amount = o.opt["claim"]
            base = o.delivered_at.date() if o.delivered_at else o.promised
            rows.append(dict(order=o.id, customer=o.customer, amount=amount, reason=reason, date=base + timedelta(days=3)))
    order_id, customer, amount, reason, when = ORPHAN_CLAIM
    rows.append(dict(order=order_id, customer=customer, amount=amount, reason=reason, date=day(when)))
    rows.sort(key=lambda r: (r["date"], r["order"]))
    for number, row in enumerate(rows, start=1):
        row["id"] = f"CLM-{3000 + number}"
        row["usd_cents"] = cents(row["amount"])
    return rows


INVOICES = build_invoices()
CLAIMS = build_claims()


def expected_exceptions() -> dict:
    """The answer key, from the truth and plain arithmetic. No pipeline code is used here."""
    found = {}

    def add(exception_id, kind, subtype, impact, carrier, tier):
        found[exception_id] = dict(type=kind, subtype=subtype, impact_cents=impact, carrier=carrier or "UNKNOWN", tier=tier)

    as_of_day = AS_OF.date()
    for o in ALL_ORDERS:
        if not o.loaded:
            continue
        if o.status == "Cancelled":
            if o.events:
                add(f"CONF-{o.id}-CANCELLED", "ORPHAN_OR_CONFLICT", "cancelled_but_shipped", 0, o.carrier, o.tier)
            continue
        # SLA: the window closes at the end of the promised day (UTC)
        sla_penalty = 0
        if o.delivered_at is not None:
            late = (o.delivered_at.date() - o.promised).days
            if late >= 1:
                sla_penalty = penalty_cents(o.tier, late, o.value_cents)
                add(f"SLA-{o.id}", "SLA_BREACH", "delivered_late", sla_penalty, o.carrier, o.tier)
        elif AS_OF >= at(o.promised + timedelta(days=1), 0, 0):
            late = (as_of_day - o.promised).days
            sla_penalty = penalty_cents(o.tier, late, o.value_cents)
            add(f"SLA-{o.id}", "SLA_BREACH", "overdue_undelivered", sla_penalty, o.carrier, o.tier)
        # Stalled: scanned at least once, not delivered, silent for MORE than 48 hours
        if o.events and o.delivered_at is None:
            last_scan = max(when for _, when, _ in o.events)
            if AS_OF - last_scan > timedelta(hours=TERMS["stall_threshold_hours"]):
                add(f"STALL-{o.id}", "STALLED_SHIPMENT", "no_scan_48h", cap_cents(o.tier, o.value_cents) - sla_penalty, o.carrier, o.tier)
        # A scan after delivery
        if o.delivered_at is not None and any(s != "Delivered" and when > o.delivered_at for s, when, _ in o.events):
            add(f"CONF-{o.id}-SEQUENCE", "ORPHAN_OR_CONFLICT", "event_after_delivery", 0, o.carrier, o.tier)

    for inv in INVOICES:
        o = BY_ID.get(inv["order"])
        if o is None or not o.loaded:
            add(f"ORPH-{inv['id']}", "ORPHAN_OR_CONFLICT", "orphan_invoice", inv["usd_cents"], inv["carrier"], "Unknown")
        elif o.status == "Cancelled":
            add(f"BILL-{inv['id']}", "BILLING_OVERCHARGE", "cancelled_shipment", inv["usd_cents"], inv["carrier"], o.tier)
        elif inv["role"] == "duplicate":
            add(f"BILL-{inv['id']}", "BILLING_OVERCHARGE", "duplicate_invoice", inv["usd_cents"], inv["carrier"], o.tier)
        else:
            contract = contracted_cents(inv["carrier"], o.kg)
            if inv["usd_cents"] - contract > tolerance_cents(contract):
                add(f"BILL-{inv['id']}", "BILLING_OVERCHARGE", "above_contract_rate", inv["usd_cents"] - contract, inv["carrier"], o.tier)

    for claim in CLAIMS:
        o = BY_ID.get(claim["order"])
        if o is None or not o.loaded:
            add(f"ORPH-{claim['id']}", "ORPHAN_OR_CONFLICT", "orphan_claim", claim["usd_cents"], None, "Unknown")
        elif (claim["reason"] in ("late_delivery", "not_delivered") and o.status == "Active"
              and o.delivered_at is not None and (o.delivered_at.date() - o.promised).days < 1):
            add(f"CONF-{claim['id']}", "ORPHAN_OR_CONFLICT", "claim_contradicts_tracking", claim["usd_cents"], o.carrier, o.tier)

    for o in ALL_ORDERS:   # tracking for orders whose ERP row is unreadable
        if not o.loaded and o.events:
            add(f"ORPH-TRK-{o.id}", "ORPHAN_OR_CONFLICT", "orphan_tracking", 0, o.carrier, "Unknown")
    for order_id, carrier, _ in ORPHAN_EVENTS:
        add(f"ORPH-TRK-{order_id}", "ORPHAN_OR_CONFLICT", "orphan_tracking", 0, carrier, "Unknown")
    return found


# ---------------------------------------------------------------------------------
# making it messy
# ---------------------------------------------------------------------------------

MONTH = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]


def messy_date(d: date, style: int) -> str:
    style %= 5
    if style == 0:
        return d.isoformat()
    if style == 1:
        return f"{d.day:02d}/{d.month:02d}/{d.year}"
    if style == 2:
        return f"{d.day:02d}-{MONTH[d.month - 1]}-{d.year}"
    if style == 3:
        return f"{MONTH[d.month - 1]} {d.day}, {d.year}"
    return f"{d.isoformat()}T00:00:00Z"


def messy_time(when: datetime, style: int):
    style %= 6
    if style == 0:
        return when.strftime("%Y-%m-%dT%H:%M:%SZ")
    if style == 1:
        return (when + timedelta(hours=5, minutes=30)).strftime("%Y-%m-%dT%H:%M:%S") + "+05:30"
    if style == 2:
        return int(when.timestamp())
    if style == 3:
        return when.strftime("%Y-%m-%d %H:%M:%S")
    if style == 4:
        return (when - timedelta(hours=6)).strftime("%Y-%m-%dT%H:%M:%S") + "-06:00"
    return when.strftime("%d/%m/%Y %H:%M")


def messy_usd(amount: str, style: int):
    """Return (amount as written, currency column) for a USD amount."""
    whole, _, frac = amount.partition(".")
    grouped = f"{int(whole):,}" + (f".{frac}" if frac else "")
    style %= 6
    if style == 0:
        return amount, "USD"
    if style == 1:
        return f"${grouped}", ""
    if style == 2:
        return f"USD {amount}", ""
    if style == 3:
        return (float(amount) if len(frac) <= 2 else amount), "USD"
    if style == 4:
        return grouped, "USD"
    return f"{amount} USD", ""


def messy_foreign(amount: str, currency: str):
    whole, _, frac = amount.partition(".")
    if currency == "EUR":                        # European style: decimal comma, symbol in front
        return f"€{whole},{frac or '00'}", ""
    if currency == "GBP":
        return f"£{amount}", "GBP"
    if currency == "INR":
        if int(whole) < 40000:
            return f"₹{int(whole):,}", ""
        return f"INR {int(whole):,}.00", ""
    raise ValueError(currency)


def messy_value(value_cents: int, style: int):
    dollars, rest = divmod(value_cents, 100)
    plain = f"{dollars}.{rest:02d}"
    style %= 4
    if style == 0:
        return plain
    if style == 1:
        return f"{dollars:,}.{rest:02d}"
    if style == 2:
        return f"${dollars}" if rest == 0 else f"${plain}"
    return str(dollars) if rest == 0 else plain


TIER_STYLES = {"Enterprise": ["Enterprise", "enterprise", "ENT", "Enterprise "], "Standard": ["Standard", "standard", "STD", "Std"]}
STATUS_STYLES = {"Active": ["Open", "OPEN", "Confirmed", "open"], "Cancelled": ["Cancelled", "CANCELED", "cancelled"]}
EVENT_STYLES = {
    "PickedUp": ["PickedUp", "PICKED_UP", "picked up"],
    "InTransit": ["InTransit", "IN_TRANSIT", "in transit", "In-Transit"],
    "Delayed": ["Delayed", "DELAYED", "delayed"],
    "OutForDelivery": ["OutForDelivery", "OUT_FOR_DELIVERY", "Out for delivery"],
    "Delivered": ["Delivered", "DELIVERED", "delivered"],
}


def erp_carrier_text(o: Order) -> str | None:
    if "erp_carrier" in o.opt:
        return o.opt["erp_carrier"]
    if o.n % 9 == 0:
        return CARRIER_NAMES[o.carrier]          # full name instead of the code
    if o.n % 10 == 0:
        return o.carrier.lower()
    return o.carrier


def erp_id_text(o: Order) -> str:
    if o.n % 11 == 0:
        return o.id.lower()
    if o.n % 13 == 0:
        return f" {o.id} "
    return o.id


ERP_COLUMNS = ["order_id", "customer", "customer_tier", "carrier", "status", "order_date", "promised_date", "order_value", "weight_kg"]


def erp_csv_row(o: Order) -> list:
    promised = messy_date(o.promised, o.n)
    value = messy_value(o.value_cents, o.n)
    tier = TIER_STYLES[o.tier][o.n % 4]
    if o.erp_fault == "bad_date":
        promised = "31/11/2026"                  # the ERP added 3 days to 28 Nov without rolling the month over
    if o.erp_fault == "bad_value":
        value = "TBC"
    if o.erp_fault == "bad_tier":
        tier = "Platinum"
    weight = [o.kg, f"{o.kg}.0", f"{o.kg} kg"][o.n % 3]
    return [erp_id_text(o), o.customer, tier, erp_carrier_text(o) or "", STATUS_STYLES[o.status][o.n % len(STATUS_STYLES[o.status])],
            messy_date(o.order_date, o.n + 2), promised, value, weight]


def erp_json_row(o: Order) -> dict:
    """The late-batch export names its fields differently (camelCase) and sends numbers as numbers."""
    return {
        "orderId": o.id,
        "customerName": o.customer,
        "tier": TIER_STYLES[o.tier][(o.n + 1) % 4],
        "carrierCode": erp_carrier_text(o),
        "orderStatus": STATUS_STYLES[o.status][(o.n + 1) % len(STATUS_STYLES[o.status])],
        "orderDate": messy_date(o.order_date, o.n + 1),
        "promisedDeliveryDate": messy_date(o.promised, o.n + 3),
        "orderValueUsd": o.value_cents / 100 if o.n % 2 == 0 else messy_value(o.value_cents, 1),
        "weightKg": int(o.kg) if o.n % 2 == 0 else o.kg,
    }


def write_erp(faults: list) -> dict:
    csv_orders = [o for o in ALL_ORDERS if o.n <= 1052]
    json_orders = [o for o in ALL_ORDERS if o.n >= 1047]

    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(ERP_COLUMNS)
    lines_after = {}
    for o in csv_orders:
        if o.erp_fault == "unquoted_comma":
            # written by hand without quotes, so the comma in the customer name splits the row
            row = erp_csv_row(o)
            row[5], row[6] = o.order_date.isoformat(), messy_date(o.promised, 1)   # keep the name's comma the only stray one
            buffer.write(",".join(str(cell) for cell in row) + "\n")
            continue
        writer.writerow(erp_csv_row(o))
        if o.n in (1003, 1015):
            lines_after[o.n] = erp_csv_row(o)
        if o.n == 1030:                           # a row with no order id at all
            writer.writerow(["", "Lumen Office Supply", "Standard", "NSF", "Open", "12/12/2026", "16/12/2026", "1425.00", "118"])
    for n in (1003, 1015):                        # exact repeats of earlier rows, at the end of the file
        writer.writerow(lines_after[n])
    (SEED / "erp" / "orders_export.csv").write_text(buffer.getvalue(), encoding="utf-8", newline="\n")

    rows = [erp_json_row(o) for o in json_orders]
    conflict = erp_json_row(BY_ID["ORD-1020"])
    conflict["promisedDeliveryDate"] = "2026-12-13"   # CSV says 11 Dec for the same order
    rows.insert(7, conflict)
    (SEED / "erp" / "orders_late_batch.json").write_text(json.dumps(rows, indent=2, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")

    faults += [
        ("erp", "ORD-1002", "BAD_DATE", "promised_date written as 31/11/2026 (the ERP added 3 days to 28 Nov without rolling the month over). True date: 01 Dec 2026."),
        ("erp", "ORD-1025", "BAD_AMOUNT", "order_value is the text TBC. True value: $2,300.00."),
        ("erp", "ORD-1039", "BAD_TIER", "customer_tier is Platinum, which is not a tier SwiftShip sells. True tier: Standard."),
        ("erp", "ORD-1046", "BAD_ROW_SHAPE", "customer name 'Marlow, Finch & Co' written without quotes, so the row has 10 values for 9 columns."),
        ("erp", "(no order id)", "MISSING_FIELD", "a row with an empty order_id."),
        ("erp", "ORD-1020", "CONFLICTING_DUPLICATE", "the late batch repeats ORD-1020 with a different promised date (13 Dec vs 11 Dec)."),
    ]
    return {"seen": len(csv_orders) + 3 + len(rows), "duplicates": 2 + sum(1 for o in json_orders if o.n <= 1052 and o.loaded)}


def write_tracking(faults: list) -> dict:
    clean = []
    for o in ALL_ORDERS:
        for status, when, where in o.events:
            clean.append(dict(order=o.id, carrier=o.carrier, status=status, when=when, where=where, n=o.n))
    for order_id, carrier, events in ORPHAN_EVENTS:
        for status, when, where in events:
            clean.append(dict(order=order_id, carrier=carrier, status=status, when=stamp(when), where=where, n=9000))
    clean.sort(key=lambda e: (e["when"], e["order"]))
    for number, event in enumerate(clean, start=1):
        event["id"] = f"EVT-{number:06d}"

    needs_carrier = {"ORD-1037", "ORD-1042", "ORD-1060"}   # ERP has no carrier: the events must name it

    def payload(event, index):
        body = {"event_id": event["id"]}
        order_text = event["order"]
        if index % 17 == 0:
            order_text = order_text.lower()
        elif index % 19 == 0:
            order_text = f" {order_text}"
        body["order_id"] = order_text
        if event["order"] in needs_carrier or index % 7 != 0:
            body["carrier"] = CARRIER_NAMES[event["carrier"]] if index % 5 == 0 else event["carrier"]
        styles = EVENT_STYLES[event["status"]]
        body["status"] = styles[index % len(styles)]
        body["event_time"] = messy_time(event["when"], index)
        body["location"] = event["where"]
        return body

    # arrival time decides the order of lines in the file; some events arrive long after they happened
    late_arrivals = {
        ("ORD-1017", "Delayed"): timedelta(days=4),
        ("ORD-1004", "PickedUp"): timedelta(days=2),
        ("ORD-1048", "InTransit"): None,   # handled below (only the first InTransit)
    }
    feed = []
    for index, event in enumerate(clean, start=1):
        lag = timedelta(minutes=2 + index % 5)
        key = (event["order"], event["status"])
        if key in late_arrivals and late_arrivals[key] is not None:
            lag = late_arrivals[key]
        elif key == ("ORD-1048", "InTransit") and event["when"] == stamp("12-22 03:40"):
            lag = timedelta(hours=40)
        elif event["status"] == "OutForDelivery" and event["n"] % 6 == 0:
            lag = timedelta(hours=9)             # arrives after the Delivered event
        elif event["status"] == "InTransit" and event["n"] % 8 == 0 and event["n"] < 1040:
            lag = timedelta(hours=30)
        feed.append((event["when"] + lag, json.dumps(payload(event, index), ensure_ascii=False)))

    duplicates = 0
    for index, event in enumerate(clean, start=1):   # the carrier re-sends the same webhook
        if index % 21 == 0:
            again = timedelta(minutes=45) if index % 2 else timedelta(hours=20)
            if event["when"] + again < AS_OF:
                feed.append((event["when"] + again, json.dumps(payload(event, index), ensure_ascii=False)))
                duplicates += 1

    def first(order_id, status):
        return next(e for e in clean if e["order"] == order_id and e["status"] == status)

    reused = first("ORD-1023", "InTransit")
    cut = json.dumps(payload(first("ORD-1028", "Delivered"), 3), ensure_ascii=False)
    bad = [
        (stamp("12-06 10:00"), cut[: len(cut) - 31]),   # truncated mid-record
        (stamp("12-12 08:00"), json.dumps({"event_id": "", "order_id": "ORD-1028", "carrier": "CPL", "status": "InTransit",
                                           "event_time": "2026-12-12T07:55:00Z", "location": "Sacramento, CA"})),
        (stamp("12-15 12:00"), json.dumps({"event_id": "EVT-900001", "order_id": "ORD-1031", "carrier": "RDR", "status": "Exception",
                                           "event_time": "2026-12-15T11:40:00Z", "location": "Memphis, TN"})),
        (stamp("12-21 09:00"), json.dumps({"event_id": "EVT-900002", "order_id": "ORD-1044", "carrier": "CPL", "status": "InTransit",
                                           "event_time": "2026-13-40T25:61:00Z", "location": "Sacramento, CA"})),
        (stamp("12-23 18:00"), json.dumps({"event_id": "EVT-900003", "order_id": "ORD-1047", "carrier": "CPL", "status": "InTransit",
                                           "event_time": "yesterday 5pm", "location": "Sacramento, CA"})),
        (stamp("12-11 16:00"), json.dumps({"event_id": reused["id"], "order_id": "ORD-1023", "carrier": "NSF", "status": "Delivered",
                                           "event_time": "2026-12-11T15:45:00Z", "location": "Pittsburgh, PA"})),
        (stamp("12-19 07:00"), json.dumps({"event_id": "EVT-900004", "order_id": "", "carrier": "BLX", "status": "InTransit",
                                           "event_time": "2026-12-19T06:50:00Z", "location": "Atlanta, GA"})),
    ]
    feed += bad
    feed.sort(key=lambda item: (item[0], item[1]))
    (SEED / "tracking" / "webhooks.jsonl").write_text("\n".join(line for _, line in feed) + "\n", encoding="utf-8", newline="\n")

    faults += [
        ("tracking", "ORD-1028", "BAD_JSON", "a webhook cut off mid-record (not valid JSON)."),
        ("tracking", "ORD-1028", "MISSING_FIELD", "a webhook with an empty event_id."),
        ("tracking", "ORD-1031", "BAD_STATUS", "status 'Exception', which is not one of the five agreed statuses."),
        ("tracking", "ORD-1044", "BAD_TIMESTAMP", "event_time 2026-13-40T25:61:00Z (month 13, day 40)."),
        ("tracking", "ORD-1047", "BAD_TIMESTAMP", "event_time 'yesterday 5pm'."),
        ("tracking", "ORD-1023", "CONFLICTING_DUPLICATE", f"{reused['id']} sent again with a different status and time."),
        ("tracking", "(no order id)", "MISSING_FIELD", "a webhook with an empty order_id."),
    ]
    return {"events": len(clean), "duplicates": duplicates, "seen": len(feed), "clean": clean}


def write_billing(faults: list) -> dict:
    def record(inv, index):
        if inv["currency"] == "USD":
            amount, currency = messy_usd(inv["amount"], index)
        else:
            amount, currency = messy_foreign(inv["amount"], inv["currency"])
        return {
            "invoice_id": inv["id"] if index % 12 else inv["id"].lower(),
            "order_id": inv["order"],
            "carrier": CARRIER_NAMES[inv["carrier"]] if index % 8 == 0 else inv["carrier"],
            "amount": amount,
            "currency": currency,
            "invoice_date": messy_date(inv["date"], index),
            "memo": inv["memo"],
        }

    cutoff = day("12-19")
    in_json = [(i, inv) for i, inv in enumerate(INVOICES, start=1) if inv["date"] <= cutoff]
    in_csv = [(i, inv) for i, inv in enumerate(INVOICES, start=1) if inv["date"] > cutoff]
    overlap = in_json[-3:]                        # three invoices appear in both exports

    json_rows = [record(inv, i) for i, inv in in_json]
    json_rows.insert(5, record(in_json[2][1], in_json[2][0]))            # an exact repeat inside the file
    json_rows.insert(11, {"invoice_id": "INV-20901", "order_id": "ORD-1011", "carrier": "BLX", "amount": "TBD",
                          "currency": "USD", "invoice_date": "2026-12-09", "memo": "Amount to follow"})
    json_rows.insert(19, {"invoice_id": "INV-20902", "order_id": "ORD-1015", "carrier": "BLX", "amount": "310.00",
                          "currency": "XAU", "invoice_date": "2026-12-10", "memo": "Linehaul"})
    json_rows.insert(27, {"invoice_id": "INV-20903", "order_id": "ORD-1020", "carrier": "NSF", "amount": "$450.00",
                          "currency": "EUR", "invoice_date": "2026-12-13", "memo": "Linehaul"})
    (SEED / "billing" / "carrier_invoices.json").write_text(json.dumps(json_rows, indent=2, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")

    # The December CSV export uses different column names for the same things.
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(["Invoice No", "Order Ref", "Carrier Code", "Amount", "Currency", "Invoice Date", "Description"])

    def csv_row(rec):
        return [rec["invoice_id"], rec["order_id"], rec["carrier"], rec["amount"], rec["currency"], rec["invoice_date"], rec["memo"]]

    for i, inv in overlap:
        writer.writerow(csv_row(record(inv, i + 1)))                       # same invoices, written differently
    for position, (i, inv) in enumerate(in_csv):
        writer.writerow(csv_row(record(inv, i)))
        if position == 2:
            writer.writerow(["INV-20904", "ORD-1023", "NSF", "1250", "", "21/12/2026", "Linehaul"])
        if position == 5:
            writer.writerow(["INV-20905", "", "CPL", "184.20", "USD", "2026-12-23", "Linehaul"])
        if position == 8:
            original = in_json[9][1]                                       # an invoice id that is already loaded, new amount
            writer.writerow([original["id"], original["order"], original["carrier"],
                             money(original["usd_cents"] + 4500), "USD", "2026-12-24", "Corrected invoice"])
        if position == 10:
            writer.writerow(["INV-20906", "ORD-1031", "RDR", "-120.00", "USD", "2026-12-26", "Credit"])
    (SEED / "billing" / "carrier_invoices_dec.csv").write_text(buffer.getvalue(), encoding="utf-8", newline="\n")

    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(["claim_id", "order_id", "customer", "amount", "currency", "reason", "claim_date", "notes"])
    reason_text = {"late_delivery": ["late_delivery", "Late delivery"], "not_delivered": ["Not delivered"], "damaged": ["damaged", "Damaged"]}
    for index, claim in enumerate(CLAIMS, start=1):
        amount, currency = messy_usd(claim["amount"], index + 1)
        texts = reason_text[claim["reason"]]
        row = [claim["id"], claim["order"], claim["customer"], amount, currency, texts[index % len(texts)],
               messy_date(claim["date"], index), "Filed by customer portal"]
        writer.writerow(row)
        if index == 3:
            writer.writerow(row)                                           # the same claim exported twice
    writer.writerow(["CLM-3901", "ORD-1012", "Pinecrest Hardware", "see email", "USD", "damaged", "2026-12-12", "Amount pending"])
    (SEED / "billing" / "refund_claims.csv").write_text(buffer.getvalue(), encoding="utf-8", newline="\n")

    conflict_id = in_json[9][1]["id"]
    faults += [
        ("billing", "INV-20901", "BAD_AMOUNT", "amount is the text TBD."),
        ("billing", "INV-20902", "UNKNOWN_CURRENCY", "currency XAU, which has no agreed exchange rate."),
        ("billing", "INV-20903", "CURRENCY_MISMATCH", "amount written as $450.00 while the currency column says EUR."),
        ("billing", "INV-20904", "MISSING_CURRENCY", "amount 1250 with no currency symbol, code or column value."),
        ("billing", "INV-20905", "MISSING_FIELD", "an invoice with an empty order reference."),
        ("billing", conflict_id, "CONFLICTING_DUPLICATE", f"{conflict_id} sent again with a different amount."),
        ("billing", "INV-20906", "NON_POSITIVE_AMOUNT", "a negative amount (-120.00)."),
        ("billing", "CLM-3901", "BAD_AMOUNT", "refund claim whose amount is the text 'see email'."),
    ]
    return {"invoice_duplicates": 1 + len(overlap), "claim_duplicates": 1,
            "invoices_seen": len(json_rows) + len(overlap) + len(in_csv) + 4, "claims_seen": len(CLAIMS) + 2}


# ---------------------------------------------------------------------------------
# write everything
# ---------------------------------------------------------------------------------

def main() -> None:
    for folder in ("erp", "tracking", "billing"):
        (SEED / folder).mkdir(parents=True, exist_ok=True)
    faults = []
    erp = write_erp(faults)
    tracking = write_tracking(faults)
    billing = write_billing(faults)

    manifest = {
        "batch": "seed-2026-12-28",
        "exported_at": AS_OF.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "description": "SwiftShip assignment seed: 30 days of orders (28 Nov to 27 Dec 2026) as exported on the morning of 28 Dec 2026.",
        "files": [
            {"path": "erp/orders_export.csv", "kind": "orders", "format": "csv"},
            {"path": "erp/orders_late_batch.json", "kind": "orders", "format": "json"},
            {"path": "tracking/webhooks.jsonl", "kind": "events", "format": "jsonl"},
            {"path": "billing/carrier_invoices.json", "kind": "invoices", "format": "json"},
            {"path": "billing/carrier_invoices_dec.csv", "kind": "invoices", "format": "csv"},
            {"path": "billing/refund_claims.csv", "kind": "claims", "format": "csv"},
        ],
    }
    (SEED / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8", newline="\n")

    exceptions = expected_exceptions()
    loaded_orders = [o.id for o in ALL_ORDERS if o.loaded]
    totals = {}
    for item in exceptions.values():
        totals[item["type"]] = totals.get(item["type"], 0) + item["impact_cents"]
    key = {
        "as_of": manifest["exported_at"],
        "loaded": {
            "orders": len(loaded_orders),
            "events": tracking["events"],
            "invoices": len(INVOICES),
            "claims": len(CLAIMS),
        },
        "duplicates_skipped": {
            "orders": erp["duplicates"],
            "events": tracking["duplicates"],
            "invoices": billing["invoice_duplicates"],
            "claims": billing["claim_duplicates"],
        },
        "quarantined": {
            "orders": sum(1 for f in faults if f[0] == "erp"),
            "events": sum(1 for f in faults if f[0] == "tracking"),
            "invoices": sum(1 for f in faults if f[0] == "billing" and not f[1].startswith("CLM")),
            "claims": sum(1 for f in faults if f[1].startswith("CLM")),
        },
        "quarantine_reason_codes": sorted(f"{f[0]}:{f[2]}" for f in faults),
        "carrier_backfill": {"ORD-1029": "invoice", "ORD-1037": "tracking", "ORD-1042": "tracking", "ORD-1060": "tracking",
                             "ORD-1043": None, "ORD-1050": None, "ORD-1064": None},
        "exceptions": dict(sorted(exceptions.items())),
        "total_by_type_cents": dict(sorted(totals.items())),
        "total_cents": sum(totals.values()),
        "after_fixing_quarantined_orders": {
            "note": "If ORD-1002's promised date is corrected to 01 Dec 2026 and replayed, its tracking and invoice stop being "
                    "orphans and a new SLA breach appears: delivered 2 days late, Standard tier.",
            "SLA-ORD-1002_impact_cents": penalty_cents("Standard", 2, cents("2200.00")),
        },
    }
    fixtures = ROOT / "tests" / "fixtures"
    fixtures.mkdir(parents=True, exist_ok=True)
    (fixtures / "seed_answer_key.json").write_text(json.dumps(key, indent=2) + "\n", encoding="utf-8", newline="\n")

    write_catalogue(faults, key, tracking)
    print(f"orders loaded {key['loaded']['orders']}, events {key['loaded']['events']}, invoices {key['loaded']['invoices']}, "
          f"claims {key['loaded']['claims']}; quarantined {sum(key['quarantined'].values())}; "
          f"exceptions {len(exceptions)}; total at risk ${key['total_cents'] / 100:,.2f}")


def write_catalogue(faults, key, tracking) -> None:
    # Count each event once, the first time it arrives: a webhook that is re-sent later (an exact duplicate, or the
    # same event ID with different values) is a different fault and is listed under its own heading.
    out_of_order = 0
    lines = (SEED / "tracking" / "webhooks.jsonl").read_text(encoding="utf-8").splitlines()
    by_id = {e["id"]: e["when"] for e in tracking["clean"]}
    latest, counted = {}, set()
    for line in lines:
        try:
            body = json.loads(line)
        except json.JSONDecodeError:
            continue
        event_id = body.get("event_id")
        when = by_id.get(event_id)
        order = str(body.get("order_id", "")).strip().upper()
        if when is None or not order or event_id in counted:
            continue
        counted.add(event_id)
        if order in latest and when < latest[order]:
            out_of_order += 1
        latest[order] = max(latest.get(order, when), when)

    text = [
        "# Seed data: what is planted and why",
        "",
        "Generated by `scripts/generate_seed.py`. Do not edit by hand: rerun the script.",
        "",
        "The seed is 30 days of SwiftShip orders (28 Nov to 27 Dec 2026) as the three systems exported them on the",
        "morning of 28 Dec 2026. All names are fictional. The data is messy on purpose; this page lists every planted",
        "fault so anyone can pick a record, predict what the pipeline should do with it, and check.",
        "",
        "## Size",
        "",
        "| System | Records that load | Exact duplicates skipped | Quarantined |",
        "|---|---:|---:|---:|",
        f"| ERP orders (CSV + JSON) | {key['loaded']['orders']} | {key['duplicates_skipped']['orders']} | {key['quarantined']['orders']} |",
        f"| Carrier tracking webhooks (JSON lines) | {key['loaded']['events']} | {key['duplicates_skipped']['events']} | {key['quarantined']['events']} |",
        f"| Carrier invoices (JSON + CSV) | {key['loaded']['invoices']} | {key['duplicates_skipped']['invoices']} | {key['quarantined']['invoices']} |",
        f"| Customer refund claims (CSV) | {key['loaded']['claims']} | {key['duplicates_skipped']['claims']} | {key['quarantined']['claims']} |",
        "",
        "## The four faults the brief asks for",
        "",
        f"1. **Duplicate webhooks with the same event ID.** {key['duplicates_skipped']['events']} webhooks are sent twice, byte for byte. "
        "They are skipped and counted.",
        f"2. **Events out of order.** {out_of_order} webhooks arrive after a later event for the same order "
        "(for example OutForDelivery arriving after Delivered). The pipeline orders events by when they happened, never by when they arrived.",
        "3. **Mixed date and currency formats.** ERP dates come as `2026-12-03`, `03/12/2026`, `03-Dec-2026`, `Dec 3, 2026` and "
        "`2026-12-03T00:00:00Z`. Tracking times come as ISO with Z, ISO with a +05:30 or -06:00 offset, epoch seconds, "
        "`2026-12-03 14:05:00` and `03/12/2026 14:05`. Invoice amounts come as `455.84`, `$1,880.00`, `USD 455.84`, `455.84 USD`, "
        "a bare JSON number, `€287,50`, `£172.60`, `₹34,200` and `INR 41,250.00`.",
        "4. **Orphan records.** Tracking and billing records that point at orders the ERP export does not contain "
        "(ORD-9001, ORD-9002, ORD-9003, SHP-77410), plus the tracking and invoices of the four orders whose ERP row is unreadable.",
        "",
        "Also planted: the same order in two files with different column names (`order_id` vs `orderId`), carrier names instead of codes, "
        "missing carrier codes (7 orders), IDs in lowercase or with stray spaces, tiers written `ENT` / `STD`, and rounding noise on invoices.",
        "",
        "## Records that cannot be read (they must land in quarantine, with the reason)",
        "",
        "| System | Record | Reason code | What is wrong |",
        "|---|---|---|---|",
    ]
    for system, record, code, note in faults:
        text.append(f"| {system} | {record} | `{code}` | {note} |")
    text += [
        "",
        "## Exceptions a correct reconciliation must raise",
        "",
        f"{len(key['exceptions'])} exceptions, ${key['total_cents'] / 100:,.2f} at risk in total. "
        "The same list, machine-readable, is in `tests/fixtures/seed_answer_key.json`, and "
        "`tests/test_seed_answer_key.py` fails if the pipeline disagrees with it by a single cent.",
        "",
        "| Exception | Type | Rule | Carrier | Tier | $ at risk |",
        "|---|---|---|---|---|---:|",
    ]
    for exception_id, item in key["exceptions"].items():
        text.append(f"| {exception_id} | {item['type']} | {item['subtype']} | {item['carrier']} | {item['tier']} | "
                    f"{item['impact_cents'] / 100:,.2f} |")
    text += [
        "",
        "## Boundary cases (records that sit exactly on a rule's edge)",
        "",
        "| Record | Case | Expected |",
        "|---|---|---|",
        "| ORD-1055 | last scan exactly 48 hours 0 minutes before the snapshot | not stalled (the rule is *more than* 48 hours) |",
        "| ORD-1057 | last scan 48 hours 5 minutes before the snapshot | stalled |",
        "| ORD-1058 | last scan 47 hours before the snapshot | not stalled |",
        "| ORD-1049 | delivered at 23:58 UTC on the promised day | on time |",
        "| ORD-1026 | delivered at 00:20 UTC the day after the promised day | 1 day late |",
        "| ORD-1010 invoice | exactly at tolerance ($6.60 over a $330.00 contract price, tolerance $6.60) | no exception (the rule is *beyond* tolerance) |",
        "| ORD-1006 invoice | $5.75 over a $280.00 contract price, tolerance $5.60 | overcharge of $5.75 |",
        "| ORD-1014 invoice | $0.95 over a $44.00 contract price; 2% would be $0.88, so the $1.00 minimum applies | no exception |",
        "| ORD-1016, ORD-1033, ORD-1005 invoices | billed in EUR, GBP and INR; equal to contract within tolerance after conversion | no exception |",
        "| ORD-1008 invoice | 339.705 (three decimals) rounds half up to $339.71 | no exception |",
        "",
        "## A fix that reveals money",
        "",
        "ORD-1002 is quarantined because its promised date reads 31/11/2026. Its tracking events and its invoice therefore show up as "
        "orphans. Correct the date to 01/12/2026 in the dashboard's Quarantine tab and replay it: the orphans clear and a new SLA breach "
        f"of ${key['after_fixing_quarantined_orders']['SLA-ORD-1002_impact_cents'] / 100:,.2f} appears "
        "(delivered 03 Dec 2026, 2 days late, Standard tier: 2% x 2 days x $2,200.00).",
        "",
    ]
    (ROOT / "docs" / "SEED_DATA.md").write_text("\n".join(text), encoding="utf-8", newline="\n")


if __name__ == "__main__":
    main()
