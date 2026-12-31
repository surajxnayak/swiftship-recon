"""Part B: match the three systems with fixed rules and put a dollar figure on every problem.

The join key is the order ID. For every order we line up its ERP row, its tracking
events (sorted by when they happened, not when they arrived) and its invoices, then
apply the rules below. The result is rebuilt from scratch on every run, so the same
data always gives the same exceptions.

    SLA_BREACH          delivered after the promised window, or past it and still not delivered
    BILLING_OVERCHARGE  invoice above the contract rate beyond tolerance, or a bill for a
                        cancelled order, or a second bill for the same order
    STALLED_SHIPMENT    scanned at least once, not delivered, and silent for MORE than 48 hours
    ORPHAN_OR_CONFLICT  a tracking or billing record with no valid ERP order, or records
                        that contradict each other

Each dollar belongs to exactly one exception, so the totals add up without double counting:
  * SLA breach            the penalty owed under the customer's contract so far
  * Stalled shipment      the FURTHER penalty still avoidable (contract cap minus what the
                          SLA breach already counts)
  * Billing overcharge    the amount above contract (rate), or the whole bill (duplicate, cancelled)
  * Orphan invoice/claim  the whole amount: it cannot be checked, so it should not be paid yet
  * Status conflicts and orphan tracking carry $0 themselves; any money involved is counted
    on the linked billing or SLA exception.

"Now" is the export time of the newest batch loaded (meta.as_of), never the wall clock.
"""
from __future__ import annotations

import json
from datetime import date, datetime, time, timedelta, timezone

from . import db
from .config import UNKNOWN, load_terms
from .dates import from_iso, iso, show_date, show_duration, show_ts
from .money import fmt, fmt_rate
from .normalize import EXTRA_FIELDS_KEY, map_columns, normalize_id

UTC = timezone.utc

TYPE_LABEL = {
    "SLA_BREACH": "SLA breach",
    "BILLING_OVERCHARGE": "Billing overcharge",
    "STALLED_SHIPMENT": "Stalled shipment",
    "ORPHAN_OR_CONFLICT": "Orphan or conflict",
}
SUBTYPE_LABEL = {
    "delivered_late": "Delivered late",
    "overdue_undelivered": "Past due, not delivered",
    "above_contract_rate": "Above contract rate",
    "duplicate_invoice": "Billed twice",
    "cancelled_shipment": "Bill for a cancelled order",
    "no_scan_48h": "No tracking update",
    "orphan_tracking": "Tracking with no ERP order",
    "orphan_invoice": "Invoice with no ERP order",
    "orphan_claim": "Refund claim with no ERP order",
    "cancelled_but_shipped": "Cancelled in ERP, moved by carrier",
    "event_after_delivery": "Scan after delivery",
    "claim_contradicts_tracking": "Claim contradicts tracking",
}

# Every exception maps to exactly one fix, so the fixes can be ranked by dollars.
FIXES = {
    "CARRIER_SLA": "Hold carriers to the delivery promise",
    "INVOICE_AUDIT": "Check every carrier invoice before it is paid",
    "STALL_ALERT": "Chase any shipment that goes quiet for 48 hours",
    "MATCH_BEFORE_PAY": "Hold bills and refund claims that match no order or delivery",
    "CLEAN_FEEDS": "Fix order and status mismatches at the source",
}
FIX_OF = {
    "delivered_late": "CARRIER_SLA",
    "overdue_undelivered": "CARRIER_SLA",
    "above_contract_rate": "INVOICE_AUDIT",
    "duplicate_invoice": "INVOICE_AUDIT",
    "cancelled_shipment": "INVOICE_AUDIT",
    "no_scan_48h": "STALL_ALERT",
    "orphan_invoice": "MATCH_BEFORE_PAY",
    "orphan_claim": "MATCH_BEFORE_PAY",
    "claim_contradicts_tracking": "MATCH_BEFORE_PAY",
    "orphan_tracking": "CLEAN_FEEDS",
    "cancelled_but_shipped": "CLEAN_FEEDS",
    "event_after_delivery": "CLEAN_FEEDS",
}

STATUS_RANK = {"PickedUp": 0, "InTransit": 1, "Delayed": 1, "OutForDelivery": 2, "Delivered": 3}

CLAIM_WORDS = {"late_delivery": "late delivery", "not_delivered": "non-delivery", "damaged": "damage", "billing_error": "a billing error"}

# PickedUp, InTransit ... are the carriers' feed codes. Anything a customer, a carrier or the VP reads uses plain words.
STATUS_WORDS = {"PickedUp": "picked up", "InTransit": "in transit", "Delayed": "delayed",
                "OutForDelivery": "out for delivery", "Delivered": "delivered"}          # "the last scan shows it ..."
SCAN_PHRASE = {"PickedUp": "picked up", "InTransit": "scanned in transit", "Delayed": "marked delayed",
               "OutForDelivery": "sent out for delivery", "Delivered": "delivered"}      # "it was ... at Memphis"


# ---- small display helpers -----------------------------------------------------

def show_kg(weight_g: int) -> str:
    whole, rest = divmod(int(weight_g), 1000)
    return f"{whole:,} kg" if rest == 0 else f"{whole:,}.{str(rest).zfill(3).rstrip('0')} kg"


def show_pct(value) -> str:
    return f"{format(value.normalize(), 'f')}%"


def lower_first(text: str) -> str:
    """'Invoice with no ERP order' -> 'invoice with no ERP order' (keeps acronyms intact)."""
    return text[:1].lower() + text[1:]


def plural(count: int, word: str) -> str:
    return f"{count} {word}" if count == 1 else f"{count} {word}s"


def get_as_of(conn) -> datetime:
    value = db.get_meta(conn, "as_of")
    if value is None:
        raise RuntimeError("No data loaded yet: run the pipeline first (python -m swiftship run).")
    return from_iso(value)


# ---- step 1: fill in missing carrier codes -------------------------------------

def resolve_carriers(conn) -> None:
    """Use the ERP carrier when there is one. If the ERP left it blank, take the carrier named
    on the order's tracking events, else on its invoices, but only when they all agree.
    Otherwise the carrier stays unknown: we would rather say 'unknown' than pick one."""
    conn.execute(
        "UPDATE orders SET carrier = carrier_erp, carrier_source = CASE WHEN carrier_erp IS NULL THEN NULL ELSE 'erp' END"
    )
    blanks = [row["order_id"] for row in conn.execute("SELECT order_id FROM orders WHERE carrier_erp IS NULL")]
    for order_id in blanks:
        for source, table in (("tracking", "tracking_events"), ("invoice", "invoices")):
            named = [row[0] for row in conn.execute(
                f"SELECT DISTINCT carrier FROM {table} WHERE order_id = ? AND carrier IS NOT NULL", (order_id,)
            )]
            if len(named) == 1:
                conn.execute("UPDATE orders SET carrier = ?, carrier_source = ? WHERE order_id = ?", (named[0], source, order_id))
            if named:
                break


# ---- step 2: one row of facts per order ----------------------------------------

def _sorted_events(rows) -> list:
    """Order by when it happened. Arrival order is ignored on purpose."""
    return sorted(rows, key=lambda e: (e["event_time"], STATUS_RANK[e["status"]], e["event_id"]))


def order_facts(order, events: list, invoices: list, as_of: datetime, terms) -> dict:
    promised = date.fromisoformat(order["promised_date"])
    deadline = datetime.combine(promised + timedelta(days=1), time(0, 0), tzinfo=UTC)   # first instant after the window
    delivered_index = next((i for i, e in enumerate(events) if e["status"] == "Delivered"), None)
    delivered = events[delivered_index] if delivered_index is not None else None
    delivered_at = from_iso(delivered["event_time"]) if delivered else None
    pickup = next((e for e in events if e["status"] == "PickedUp"), events[0] if events else None)
    last = events[-1] if events else None

    if order["status"] == "Cancelled":
        outcome, days_late = "cancelled", 0
    elif delivered_at is not None:
        late = delivered_at >= deadline
        outcome, days_late = ("breached", (delivered_at.date() - promised).days) if late else ("met", 0)
    elif as_of >= deadline:
        outcome, days_late = "breached", (as_of.date() - promised).days
    else:
        outcome, days_late = "open", 0

    journey = events[: delivered_index + 1] if delivered else events   # scans after delivery are not part of the journey
    gap = None
    for before, after in zip(journey, journey[1:]):
        minutes = int((from_iso(after["event_time"]) - from_iso(before["event_time"])).total_seconds() // 60)
        if gap is None or minutes > gap["minutes"]:
            gap = {"minutes": minutes, "from": before, "to": after}

    silent = None
    if last is not None and delivered is None:
        # never negative: a scan stamped after the snapshot (a carrier clock running fast) counts as "just now"
        silent = max(0, int((as_of - from_iso(last["event_time"])).total_seconds() // 60))

    return {
        "order_id": order["order_id"],
        "event_count": len(events),
        "pickup_time": pickup["event_time"] if pickup else None,
        "last_event_time": last["event_time"] if last else None,
        "last_status": last["status"] if last else None,
        "last_location": last["location"] if last else None,
        "delivered_at": delivered["event_time"] if delivered else None,
        "sla_deadline": iso(deadline),
        "sla_outcome": outcome,
        "days_late": days_late,
        "minutes_since_scan": silent,
        "longest_gap_minutes": gap["minutes"] if gap else None,
        "longest_gap_from": gap["from"]["event_time"] if gap else None,
        "longest_gap_to": gap["to"]["event_time"] if gap else None,
        "longest_gap_location": gap["from"]["location"] if gap else None,
        "longest_gap_status": gap["from"]["status"] if gap else None,
        "invoice_count": len(invoices),
        "invoiced_cents": sum(i["amount_usd_cents"] for i in invoices),
        "contracted_cents": terms.contracted_cents(order["carrier"], order["weight_g"]) if order["carrier"] else None,
        "penalty_cap_cents": terms.penalty_cap_cents(order["tier"], order["order_value_cents"]),
    }


# ---- step 3: the rules ---------------------------------------------------------

def _exception(exception_id, kind, subtype, subject_id, order_id, customer, tier, carrier, impact, headline, calculation, evidence, as_of):
    return {
        "exception_id": exception_id, "type": kind, "subtype": subtype, "subject_id": subject_id,
        "order_id": order_id, "customer": customer, "tier": tier or "Unknown", "carrier": carrier or UNKNOWN,
        "impact_cents": int(impact), "fix_code": FIX_OF[subtype], "headline": headline, "calculation": calculation,
        "evidence_json": json.dumps(evidence, ensure_ascii=False), "as_of": iso(as_of),
    }


def sla_rule(order, facts, claims, as_of, terms) -> list:
    if facts["sla_outcome"] != "breached":
        return []
    order_id, tier, days = order["order_id"], order["tier"], facts["days_late"]
    term = terms.sla[tier]
    percent = terms.penalty_percent(tier, days)
    penalty = terms.penalty_cents(tier, days, order["order_value_cents"])
    capped = percent == term.cap_percent
    promised = show_date(order["promised_date"])
    if facts["delivered_at"]:
        subtype = "delivered_late"
        headline = f"{order_id} was delivered {plural(days, 'day')} late"
        what = f"{order_id} was promised by the end of {promised} and delivered {show_ts(facts['delivered_at'])}."
    else:
        subtype = "overdue_undelivered"
        headline = f"{order_id} is {plural(days, 'day')} past its promised date and still not delivered"
        what = f"{order_id} was promised by the end of {promised} and is not delivered as of {show_ts(as_of)}. The penalty grows each day until the cap."
    calculation = (
        f"{what} {tier} contract: {show_pct(term.percent_per_day)} of the order value per day late, capped at "
        f"{show_pct(term.cap_percent)}. {plural(days, 'day')} late = {show_pct(percent)}"
        f"{' (the cap)' if capped else ''} x {fmt(order['order_value_cents'])} = {fmt(penalty)}."
    )
    evidence = {
        "order_id": order_id, "promised_date": order["promised_date"], "delivered_at": facts["delivered_at"],
        "days_late": days, "percent": str(percent), "capped": capped, "order_value_cents": order["order_value_cents"],
        "penalty_cents": penalty, "claims": [{"claim_id": c["claim_id"], "cents": c["amount_usd_cents"], "reason": c["reason"]} for c in claims],
    }
    return [_exception(f"SLA-{order_id}", "SLA_BREACH", subtype, order_id, order_id, order["customer"], tier,
                       order["carrier"], penalty, headline, calculation, evidence, as_of)]


def stall_rule(order, facts, sla_penalty_cents: int, as_of, terms) -> list:
    if order["status"] == "Cancelled" or facts["event_count"] == 0 or facts["delivered_at"]:
        return []
    silent = as_of - from_iso(facts["last_event_time"])
    if not silent > timedelta(hours=terms.stall_hours):          # exactly 48 hours is not a stall
        return []
    order_id, tier = order["order_id"], order["tier"]
    cap = facts["penalty_cap_cents"]
    exposure = cap - sla_penalty_cents
    duration = show_duration(facts["minutes_since_scan"])
    headline = f"{order_id} has had no tracking update for {duration}"
    counted = (
        f" {fmt(sla_penalty_cents)} of that is already counted as an SLA breach, so {fmt(exposure)} more is still avoidable."
        if sla_penalty_cents else f" None of it is owed yet, so the full {fmt(exposure)} is still avoidable."
    )
    calculation = (
        f"Last scan for {order_id}: {STATUS_WORDS[facts['last_status']]} at {facts['last_location']} on {show_ts(facts['last_event_time'])}; "
        f"{duration} of silence as of {show_ts(as_of)} (the limit is {terms.stall_hours} hours). "
        f"If the shipment is not recovered, the late penalty can reach the {tier} cap of "
        f"{show_pct(terms.sla[tier].cap_percent)} x {fmt(order['order_value_cents'])} = {fmt(cap)}.{counted}"
    )
    evidence = {
        "order_id": order_id, "last_status": facts["last_status"], "last_location": facts["last_location"],
        "last_event_time": facts["last_event_time"], "minutes_silent": facts["minutes_since_scan"],
        "promised_date": order["promised_date"], "cap_cents": cap, "sla_penalty_cents": sla_penalty_cents, "exposure_cents": exposure,
    }
    return [_exception(f"STALL-{order_id}", "STALLED_SHIPMENT", "no_scan_48h", order_id, order_id, order["customer"], tier,
                       order["carrier"], exposure, headline, calculation, evidence, as_of)]


def billing_rules(order, facts, invoices: list, as_of, terms) -> list:
    """`invoices` is sorted by invoice date then ID, so the first one is the original bill."""
    found = []
    order_id = order["order_id"]
    for position, inv in enumerate(invoices):
        invoice_id, invoiced = inv["invoice_id"], inv["amount_usd_cents"]
        carrier = terms.carriers[inv["carrier"]]
        converted = ""
        if inv["currency"] != "USD":
            converted = f" (billed as {inv['amount_original']}, converted at {inv['fx_rate']} USD per {inv['currency']})"
        contracted = terms.contracted_cents(inv["carrier"], order["weight_g"])
        rate_line = (
            f"Contract rate for {carrier.name}: {fmt(carrier.base_cents)} base + {show_kg(order['weight_g'])} x "
            f"{fmt_rate(carrier.per_kg_usd)} per kg = {fmt(contracted)}."
        )
        evidence = {
            "invoice_id": invoice_id, "order_id": order_id, "invoiced_cents": invoiced, "contracted_cents": contracted,
            "currency": inv["currency"], "amount_original": inv["amount_original"], "invoice_date": inv["invoice_date"], "memo": inv["memo"],
        }
        if order["status"] == "Cancelled":
            subtype, impact = "cancelled_shipment", invoiced
            headline = f"{invoice_id} bills {fmt(invoiced)} for {order_id}, which was cancelled"
            moved = (
                f" Tracking shows the carrier handled it anyway ({plural(facts['event_count'], 'scan')}"
                + (f", delivered {show_ts(facts['delivered_at'])}" if facts["delivered_at"] else "")
                + "), so expect the carrier to contest: the cancellation did not reach them."
                if facts["event_count"] else " Tracking shows no pickup, so nothing was carried."
            )
            calculation = f"{order_id} is cancelled in the ERP, so no carrier charge is due. Invoiced {fmt(invoiced)}{converted}; the whole amount is disputed.{moved}"
        elif position > 0:
            original = invoices[0]
            subtype, impact = "duplicate_invoice", invoiced
            headline = f"{invoice_id} bills {order_id} a second time (already billed on {original['invoice_id']})"
            calculation = (
                f"{original['invoice_id']} dated {show_date(original['invoice_date'])} already billed {fmt(original['amount_usd_cents'])} "
                f"for {order_id}. {invoice_id} dated {show_date(inv['invoice_date'])} bills {fmt(invoiced)}{converted} for the same order. "
                f"{rate_line} One shipment, one bill: the whole second invoice, {fmt(invoiced)}, is disputed."
            )
            evidence.update({"original_invoice_id": original["invoice_id"], "original_cents": original["amount_usd_cents"],
                             "original_invoice_date": original["invoice_date"]})
        else:
            tolerance = terms.tolerance_cents(contracted)
            over = invoiced - contracted
            if not over > tolerance:                               # exactly at tolerance is allowed
                continue
            subtype, impact = "above_contract_rate", over
            headline = f"{invoice_id} is {fmt(over)} above the contract rate for {order_id}"
            calculation = (
                f"{rate_line} Invoiced {fmt(invoiced)}{converted}. Over by {fmt(over)}, beyond the tolerance of {fmt(tolerance)} "
                f"({show_pct(terms.tolerance_percent)} of the contract price, minimum {fmt(terms.tolerance_min_cents)})."
                + (f" Invoice memo: \"{inv['memo']}\"." if inv["memo"] else "")
            )
            evidence.update({"tolerance_cents": tolerance, "over_cents": over})
        found.append(_exception(f"BILL-{invoice_id}", "BILLING_OVERCHARGE", subtype, invoice_id, order_id, order["customer"],
                                order["tier"], inv["carrier"], impact, headline, calculation, evidence, as_of))
    return found


def conflict_rules(order, facts, events: list, invoices: list, as_of) -> list:
    found = []
    order_id = order["order_id"]
    if order["status"] == "Cancelled" and events:
        ending = f"delivered it on {show_ts(facts['delivered_at'])}" if facts["delivered_at"] else f"scanned it {plural(len(events), 'time')}"
        headline = f"{order_id} is cancelled in the ERP but the carrier {ending}"
        linked = ", ".join(f"BILL-{inv['invoice_id']}" for inv in invoices)
        calculation = (
            f"The ERP says the order is cancelled; tracking shows {plural(len(events), 'scan')} from {show_ts(events[0]['event_time'])} "
            f"to {show_ts(events[-1]['event_time'])}. One of the two systems is wrong. $0.00 is counted here"
            + (f": the carrier's bill is counted on {linked}." if linked else ": no carrier bill has arrived yet.")
        )
        evidence = {"order_id": order_id, "event_count": len(events), "first_event_time": events[0]["event_time"],
                    "last_event_time": events[-1]["event_time"], "delivered_at": facts["delivered_at"],
                    "invoice_ids": [inv["invoice_id"] for inv in invoices]}
        found.append(_exception(f"CONF-{order_id}-CANCELLED", "ORPHAN_OR_CONFLICT", "cancelled_but_shipped", order_id, order_id,
                                order["customer"], order["tier"], order["carrier"], 0, headline, calculation, evidence, as_of))
    if facts["delivered_at"]:
        later = [e for e in events if e["event_time"] > facts["delivered_at"] and e["status"] != "Delivered"]
        if later:
            stray = later[0]
            headline = f"{order_id} was {SCAN_PHRASE[stray['status']]} after it was marked delivered"
            calculation = (
                f"{order_id} was delivered {show_ts(facts['delivered_at'])}, then {SCAN_PHRASE[stray['status']]} at {stray['location']} on "
                f"{show_ts(stray['event_time'])} ({stray['event_id']}). A shipment cannot move after delivery, so one scan is wrong "
                f"and the delivery time cannot be fully trusted. $0.00 is counted here: the SLA check uses the delivery scan."
            )
            evidence = {"order_id": order_id, "delivered_at": facts["delivered_at"], "later_event_id": stray["event_id"],
                        "later_status": stray["status"], "later_time": stray["event_time"]}
            found.append(_exception(f"CONF-{order_id}-SEQUENCE", "ORPHAN_OR_CONFLICT", "event_after_delivery", order_id, order_id,
                                    order["customer"], order["tier"], order["carrier"], 0, headline, calculation, evidence, as_of))
    return found


def claim_rules(order, facts, claims: list, as_of) -> list:
    """A refund claim for lateness or non-delivery on an order that tracking shows arrived on time."""
    found = []
    if order["status"] == "Cancelled" or facts["sla_outcome"] != "met":
        return found
    for claim in claims:
        if claim["reason"] not in ("late_delivery", "not_delivered"):
            continue
        claim_id, order_id, amount = claim["claim_id"], order["order_id"], claim["amount_usd_cents"]
        reason = CLAIM_WORDS[claim["reason"]]
        headline = f"{claim_id} claims {fmt(amount)} for {reason} on {order_id}, but tracking shows it arrived on time"
        calculation = (
            f"On {claim_id} the customer claims {fmt(amount)} for {reason}. Tracking shows {order_id} was delivered "
            f"{show_ts(facts['delivered_at'])}, inside the promised window (end of {show_date(order['promised_date'])}). "
            f"No penalty is due under the contract, so the whole claim, {fmt(amount)}, should be held until proof of delivery is checked."
        )
        evidence = {"claim_id": claim_id, "order_id": order_id, "claim_cents": amount, "reason": claim["reason"],
                    "delivered_at": facts["delivered_at"], "promised_date": order["promised_date"], "claim_date": claim["claim_date"]}
        found.append(_exception(f"CONF-{claim_id}", "ORPHAN_OR_CONFLICT", "claim_contradicts_tracking", claim_id, order_id,
                                order["customer"], order["tier"], order["carrier"], amount, headline, calculation, evidence, as_of))
    return found


def _quarantined_orders(conn) -> dict:
    """Order IDs that have an unreadable ERP row waiting in quarantine -> (quarantine id, reason)."""
    waiting = {}
    for row in conn.execute("SELECT quarantine_id, raw_text, reason FROM quarantine WHERE kind = 'orders' AND status = 'open'"):
        try:
            raw = json.loads(row["raw_text"])
            mapped, _ = map_columns("orders", {k: v for k, v in raw.items() if k != EXTRA_FIELDS_KEY})
            waiting[normalize_id(mapped.get("order_id"), "order_id")] = (row["quarantine_id"], row["reason"])
        except Exception:        # unreadable beyond recovery: it simply offers no hint
            continue
    return waiting


def orphan_rules(conn, known_orders: set, as_of) -> list:
    found = []
    waiting = _quarantined_orders(conn)

    def hint(order_id: str) -> tuple:
        if order_id in waiting:
            quarantine_id, reason = waiting[order_id]
            return (f" An ERP row for {order_id} is waiting in quarantine (record #{quarantine_id}: {reason}). "
                    f"Fix it there and this exception clears."), quarantine_id
        return f" No ERP row for {order_id} has been received at all.", None

    groups = {}
    for event in conn.execute("SELECT * FROM tracking_events ORDER BY event_time, event_id"):
        if event["order_id"] not in known_orders:
            groups.setdefault(event["order_id"], []).append(event)
    for order_id, events in sorted(groups.items()):
        carriers = sorted({e["carrier"] for e in events if e["carrier"]})
        note, quarantine_id = hint(order_id)
        headline = f"{plural(len(events), 'tracking event')} for {order_id}, which is not in the ERP export"
        calculation = (
            f"Scans from {show_ts(events[0]['event_time'])} to {show_ts(events[-1]['event_time'])} point at {order_id}, "
            f"but there is no valid ERP order with that ID.{note} $0.00 is counted: a scan moves no money by itself."
        )
        evidence = {"order_id": order_id, "event_ids": [e["event_id"] for e in events], "event_count": len(events),
                    "first_event_time": events[0]["event_time"], "last_event_time": events[-1]["event_time"], "quarantine_id": quarantine_id}
        found.append(_exception(f"ORPH-TRK-{order_id}", "ORPHAN_OR_CONFLICT", "orphan_tracking", order_id, order_id, None, None,
                                carriers[0] if len(carriers) == 1 else None, 0, headline, calculation, evidence, as_of))

    for inv in conn.execute("SELECT * FROM invoices ORDER BY invoice_id"):
        if inv["order_id"] in known_orders:
            continue
        amount = inv["amount_usd_cents"]
        note, quarantine_id = hint(inv["order_id"])
        headline = f"{inv['invoice_id']} bills {fmt(amount)} for {inv['order_id']}, which is not in the ERP export"
        calculation = (
            f"{inv['invoice_id']} dated {show_date(inv['invoice_date'])} bills {fmt(amount)} for {inv['order_id']}, but there is no valid "
            f"ERP order with that ID, so there is no weight or status to check the bill against.{note} "
            f"The whole amount, {fmt(amount)}, should be held from payment until the order is matched."
        )
        evidence = {"invoice_id": inv["invoice_id"], "order_id": inv["order_id"], "invoiced_cents": amount,
                    "invoice_date": inv["invoice_date"], "quarantine_id": quarantine_id}
        found.append(_exception(_orphan_id("INV", inv["invoice_id"]), "ORPHAN_OR_CONFLICT", "orphan_invoice", inv["invoice_id"], inv["order_id"],
                                None, None, inv["carrier"], amount, headline, calculation, evidence, as_of))

    for claim in conn.execute("SELECT * FROM refund_claims ORDER BY claim_id"):
        if claim["order_id"] in known_orders:
            continue
        amount = claim["amount_usd_cents"]
        note, quarantine_id = hint(claim["order_id"])
        headline = f"{claim['claim_id']} claims {fmt(amount)} against {claim['order_id']}, which is not in the ERP export"
        calculation = (
            f"{claim['claim_id']} dated {show_date(claim['claim_date'])} asks for {fmt(amount)} ({CLAIM_WORDS[claim['reason']]}) "
            f"against {claim['order_id']}, but there is no valid ERP order with that ID.{note} "
            f"The whole amount, {fmt(amount)}, should be held until the order is matched."
        )
        evidence = {"claim_id": claim["claim_id"], "order_id": claim["order_id"], "claim_cents": amount, "reason": claim["reason"],
                    "claim_date": claim["claim_date"], "quarantine_id": quarantine_id}
        found.append(_exception(_orphan_id("CLM", claim["claim_id"]), "ORPHAN_OR_CONFLICT", "orphan_claim", claim["claim_id"], claim["order_id"],
                                claim["customer"], None, None, amount, headline, calculation, evidence, as_of))
    return found


def _orphan_id(kind: str, record_id: str) -> str:
    """ORPH-INV-20002 for invoice INV-20002, ORPH-CLM-3007 for claim CLM-3007.

    A record whose own ID does not start with its kind (an invoice numbered X1) gets the kind added,
    ORPH-INV-X1, so that an invoice and a refund claim that share a number can never collide."""
    return f"ORPH-{record_id}" if record_id.startswith(kind + "-") else f"ORPH-{kind}-{record_id}"


def _make_ids_unique(exceptions: list) -> None:
    """Exception IDs are built from record IDs, and record IDs come from three systems that do not
    coordinate. If two exceptions ever ask for the same ID, the later one gets -2, -3 ... so that
    neither is lost and the run does not stop."""
    taken = set()
    for item in exceptions:
        base, n = item["exception_id"], 1
        while item["exception_id"] in taken:
            n += 1
            item["exception_id"] = f"{base}-{n}"
        taken.add(item["exception_id"])


# ---- run it --------------------------------------------------------------------

def _group(rows, key: str) -> dict:
    grouped = {}
    for row in rows:
        grouped.setdefault(row[key], []).append(row)
    return grouped


def reconcile(conn, terms=None) -> dict:
    """Rebuild order_facts and exceptions from whatever is loaded. Safe to run any number of times."""
    terms = terms or load_terms()
    as_of = get_as_of(conn)
    resolve_carriers(conn)

    orders = conn.execute("SELECT * FROM orders ORDER BY order_id").fetchall()
    events = _group(conn.execute("SELECT * FROM tracking_events").fetchall(), "order_id")
    invoices = _group(conn.execute("SELECT * FROM invoices ORDER BY invoice_date, invoice_id").fetchall(), "order_id")
    claims = _group(conn.execute("SELECT * FROM refund_claims ORDER BY claim_id").fetchall(), "order_id")

    facts_rows, exceptions = [], []
    for order in orders:
        order_id = order["order_id"]
        order_events = _sorted_events(events.get(order_id, []))
        order_invoices = invoices.get(order_id, [])
        order_claims = claims.get(order_id, [])
        facts = order_facts(order, order_events, order_invoices, as_of, terms)
        facts_rows.append(facts)

        sla = sla_rule(order, facts, order_claims, as_of, terms)
        exceptions += sla
        exceptions += stall_rule(order, facts, sla[0]["impact_cents"] if sla else 0, as_of, terms)
        exceptions += billing_rules(order, facts, order_invoices, as_of, terms)
        exceptions += conflict_rules(order, facts, order_events, order_invoices, as_of)
        exceptions += claim_rules(order, facts, order_claims, as_of)
    exceptions += orphan_rules(conn, {order["order_id"] for order in orders}, as_of)
    _make_ids_unique(exceptions)

    conn.execute("DELETE FROM order_facts")
    conn.execute("DELETE FROM exceptions")
    for facts in facts_rows:
        conn.execute(f"INSERT INTO order_facts ({', '.join(facts)}) VALUES ({', '.join('?' for _ in facts)})", list(facts.values()))
    for item in exceptions:
        conn.execute(f"INSERT INTO exceptions ({', '.join(item)}) VALUES ({', '.join('?' for _ in item)})", list(item.values()))
    return {"as_of": iso(as_of), "orders": len(orders), "exceptions": len(exceptions),
            "total_cents": sum(item["impact_cents"] for item in exceptions)}
