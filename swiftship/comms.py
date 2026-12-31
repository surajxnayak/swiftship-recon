"""Part C: say what went wrong, why, and what happens next, in plain English.

Everything here is a template that fills in values read from the database. No
number is typed by hand and none is worked out here: dollar figures come from the
exceptions table and the contract terms. Every text carries a small `scope` tag so
grounding.py can check it against the database afterwards (see check()).

    diagnosis(conn, exception_id)        plain-English root cause for one exception
    carrier_dispute_email(conn)          dispute notice to the carrier with the most disputed money
    customer_update_email(conn)          update to the customer with the most urgent late order
"""
from __future__ import annotations

import json
import re
from datetime import date, timedelta

from . import grounding, impact
from .config import load_terms
from .dates import show_date, show_duration, show_ts
from .money import fmt, fmt_rate
from .reconcile import (CLAIM_WORDS, SCAN_PHRASE, STATUS_WORDS, SUBTYPE_LABEL, TYPE_LABEL, _sorted_events, get_as_of, lower_first,
                        plural, show_kg, show_pct)

DAY_MINUTES = 24 * 60


def _bundle(conn, order_id: str) -> dict:
    """Everything the database holds about one order ID (the order row may not exist: orphans)."""
    return {
        "order": conn.execute("SELECT * FROM orders WHERE order_id = ?", (order_id,)).fetchone(),
        "facts": conn.execute("SELECT * FROM order_facts WHERE order_id = ?", (order_id,)).fetchone(),
        "events": _sorted_events(conn.execute("SELECT * FROM tracking_events WHERE order_id = ?", (order_id,)).fetchall()),
        "invoices": conn.execute("SELECT * FROM invoices WHERE order_id = ? ORDER BY invoice_date, invoice_id", (order_id,)).fetchall(),
        "claims": conn.execute("SELECT * FROM refund_claims WHERE order_id = ? ORDER BY claim_id", (order_id,)).fetchall(),
    }


def _carrier_name(terms, code) -> str:
    return terms.carriers[code].name if code in terms.carriers else "the carrier"


def _original_amount(inv) -> str:
    return "" if inv["currency"] == "USD" else f" (billed as {inv['amount_original']})"


def tracking_sentence(bundle: dict) -> str:
    """The shipment's key timestamps in one sentence, so every diagnosis can be checked against the scans."""
    facts, events = bundle["facts"], bundle["events"]
    if not events:
        return "Tracking shows no scans for this order."
    first, last = events[0], events[-1]
    delivered = next((e for e in events if e["status"] == "Delivered"), None)
    if delivered:
        return (f"Tracking shows one shipment: {STATUS_WORDS[first['status']]} at {first['location']} on {show_ts(first['event_time'])}, "
                f"delivered at {delivered['location']} on {show_ts(delivered['event_time'])}.")
    silent = f" ({show_duration(facts['minutes_since_scan'])} ago)" if facts and facts["minutes_since_scan"] is not None else ""
    return (f"Tracking shows it is not delivered: the first scan ({STATUS_WORDS[first['status']]}) is dated {show_ts(first['event_time'])}, "
            f"the last ({STATUS_WORDS[last['status']]}) is at {last['location']} on {show_ts(last['event_time'])}{silent}.")


def billing_lines(bundle: dict, terms) -> list:
    """One sentence per invoice: invoiced against contracted. Used in every diagnosis."""
    order, invoices = bundle["order"], bundle["invoices"]
    if not invoices:
        return ["No carrier invoice has been received for this order."]
    lines = []
    for position, inv in enumerate(invoices):
        invoiced = inv["amount_usd_cents"]
        head = f"{inv['invoice_id']} ({_carrier_name(terms, inv['carrier'])}, dated {show_date(inv['invoice_date'])})"
        if order is None:
            lines.append(f"{head} bills {fmt(invoiced)}{_original_amount(inv)}. With no ERP order there is no weight to price it against.")
            continue
        contracted = terms.contracted_cents(inv["carrier"], order["weight_g"])
        tolerance = terms.tolerance_cents(contracted)
        pair = f"invoiced {fmt(invoiced)}{_original_amount(inv)} against a contracted {fmt(contracted)}"
        if order["status"] == "Cancelled":
            lines.append(f"{head}: {pair}, but the order is cancelled, so the whole {fmt(invoiced)} is disputed.")
        elif position > 0:
            lines.append(f"{head}: a second bill for the same shipment, {pair}. The whole {fmt(invoiced)} is disputed.")
        elif invoiced - contracted > tolerance:
            lines.append(f"{head}: {pair}. That is {fmt(invoiced - contracted)} over, beyond the {fmt(tolerance)} tolerance.")
        elif invoiced == contracted:
            lines.append(f"{head}: {pair}. Exact match.")
        else:
            lines.append(f"{head}: {pair}. The {fmt(abs(invoiced - contracted))} difference is inside the {fmt(tolerance)} tolerance.")
    return lines


def _hub_pattern(conn, carrier: str, location: str) -> tuple:
    """How many of a carrier's late, overdue or stalled orders share this stopping place."""
    same = conn.execute(
        "SELECT COUNT(DISTINCT e.order_id) FROM exceptions e JOIN order_facts f ON f.order_id = e.order_id"
        " WHERE e.carrier = ? AND e.type IN ('SLA_BREACH', 'STALLED_SHIPMENT')"
        " AND ((f.longest_gap_location = ? AND f.longest_gap_minutes >= ?) OR (f.delivered_at IS NULL AND f.last_location = ?))",
        (carrier, location, DAY_MINUTES, location),
    ).fetchone()[0]
    every = conn.execute(
        "SELECT COUNT(DISTINCT order_id) FROM exceptions WHERE carrier = ? AND type IN ('SLA_BREACH', 'STALLED_SHIPMENT')", (carrier,)
    ).fetchone()[0]
    return same, every


def worst_stop(conn, carrier: str):
    """The place where most of a carrier's late, overdue or stalled orders stopped: (place, how many, out of how many)."""
    places = [row[0] for row in conn.execute(
        "SELECT DISTINCT CASE WHEN f.delivered_at IS NULL THEN f.last_location ELSE f.longest_gap_location END"
        " FROM exceptions e JOIN order_facts f ON f.order_id = e.order_id"
        " WHERE e.carrier = ? AND e.type IN ('SLA_BREACH', 'STALLED_SHIPMENT') AND f.event_count > 0", (carrier,),
    ) if row[0]]
    best = None
    for place in sorted(places):
        same, every = _hub_pattern(conn, carrier, place)
        if best is None or same > best[1]:
            best = (place, same, every)
    return best


def _journey_cause(conn, bundle: dict, terms) -> str:
    """Why a shipment is late or stuck, as far as the scans can show. Fixed rules, checked in this order:
    never scanned -> collected too late -> one long stop -> nothing stands out."""
    order, facts, events = bundle["order"], bundle["facts"], bundle["events"]
    carrier = _carrier_name(terms, order["carrier"])
    if not events:
        if order["carrier"] is None:
            return ("The ERP order has no carrier code, and no carrier has scanned or billed it. "
                    "As far as the data shows, the order was never handed to a carrier.")
        return f"{carrier} has not scanned the shipment at all: no pickup is on record."

    promised = date.fromisoformat(order["promised_date"])
    pickup_day = date.fromisoformat(facts["pickup_time"][:10])
    in_hand = (promised - pickup_day).days
    delivered = facts["delivered_at"] is not None
    sentences = []
    opening = f"{carrier} picked it up on {show_ts(facts['pickup_time'])}"
    gap = facts["longest_gap_minutes"]
    # A stop between two scans counts as "long" after a day for a finished journey. For a shipment still
    # out there the bar is the stall limit, because the silence since the last scan is the bigger story.
    long_stop = gap is not None and gap >= (DAY_MINUTES if delivered else terms.stall_hours * 60)
    if in_hand <= 0:
        waited = (pickup_day - date.fromisoformat(order["order_date"])).days
        sentences.append(
            f"{opening}, {'on the promised day itself' if in_hand == 0 else 'after the promised date'} and "
            f"{plural(waited, 'day')} after the order was placed on {show_date(order['order_date'])}. "
            f"It was collected too late to arrive on time."
        )
    elif long_stop:
        opening += f", {plural(in_hand, 'day')} before the promised date."
        if facts["longest_gap_status"] == "OutForDelivery":
            sentences.append(
                f"{opening} It went out for delivery at {facts['longest_gap_location']} on {show_ts(facts['longest_gap_from'])}, "
                f"but the delivery was not completed until {show_ts(facts['longest_gap_to'])}: {show_duration(gap)} later."
            )
        else:
            sentences.append(
                f"{opening} It was {SCAN_PHRASE[facts['longest_gap_status']]} at {facts['longest_gap_location']} on "
                f"{show_ts(facts['longest_gap_from'])} and not scanned again until {show_ts(facts['longest_gap_to'])}: "
                f"{show_duration(gap)} without a scan."
            )
    else:
        sentences.append(f"{opening}, {plural(in_hand, 'day')} before the promised date."
                         + (" No single long stop shows in the scans: it kept moving, but too slowly." if delivered else ""))

    if not delivered:
        sentences.append(
            f"The last scan shows it {STATUS_WORDS[facts['last_status']]} at {facts['last_location']} on {show_ts(facts['last_event_time'])}; "
            f"nothing has come in for {show_duration(facts['minutes_since_scan'])}."
        )
    flagged = [e for e in events if e["status"] == "Delayed"]
    already_said = (in_hand > 0 and long_stop and facts["longest_gap_status"] == "Delayed") or (
        not delivered and facts["last_status"] == "Delayed" and len(flagged) == 1)
    if flagged and not already_said:
        sentences.append(f"The carrier itself marked it delayed at {flagged[0]['location']} on {show_ts(flagged[0]['event_time'])}.")

    place = facts["last_location"] if not delivered else (facts["longest_gap_location"] if long_stop and in_hand > 0 else None)
    if place and order["carrier"]:
        same, every = _hub_pattern(conn, order["carrier"], place)
        if same >= 2:
            sentences.append(
                f"This is a pattern, not a one-off: {same} of the {every} {carrier} orders that are late, overdue or stalled "
                f"in this period stopped at {place}."
            )
    return " ".join(sentences)


def _carrier_pattern(conn, exc, terms) -> str:
    row = conn.execute(
        "SELECT COUNT(*) AS n, SUM(impact_cents) AS cents FROM exceptions WHERE carrier = ? AND subtype = ?",
        (exc["carrier"], exc["subtype"]),
    ).fetchone()
    if row["n"] < 2:
        return ""
    return (f" It is not the only one: {_carrier_name(terms, exc['carrier'])} has {row['n']} exceptions of this kind "
            f"in the period, {fmt(row['cents'])} in total.")


def diagnosis(conn, exception_id: str, terms=None) -> dict:
    """Plain-English root cause for one exception: what happened, why, what it costs,
    invoiced against contract, what happens next."""
    terms = terms or load_terms()
    exc = impact.get_exception(conn, exception_id)
    if exc is None:
        raise KeyError(f"no exception {exception_id}")
    evidence = json.loads(exc["evidence_json"])
    order_id = exc["order_id"] or exc["subject_id"]
    bundle = _bundle(conn, order_id)
    order, facts = bundle["order"], bundle["facts"]
    carrier = _carrier_name(terms, exc["carrier"])
    customer = exc["customer"] or "the customer"
    subtype = exc["subtype"]
    as_of = get_as_of(conn)

    what = exc["headline"] + "."
    costs = exc["calculation"]
    why = next_step = ""

    if exc["type"] == "SLA_BREACH":
        what = (
            f"Order {order_id} for {customer} ({exc['tier']}) was promised for {show_date(order['promised_date'])} "
            + (f"and was delivered on {show_ts(facts['delivered_at'])}, {plural(facts['days_late'], 'day')} late."
               if facts["delivered_at"] else
               f"and has still not been delivered as of {show_ts(as_of)}: {plural(facts['days_late'], 'day')} late so far.")
        )
        why = _journey_cause(conn, bundle, terms)
        claims = evidence["claims"]
        if claims:
            costs += " " + " ".join(
                f"{customer} has already filed {c['claim_id']} for {fmt(c['cents'])} ({CLAIM_WORDS[c['reason']]})." for c in claims)
        else:
            costs += " No refund claim has been filed for it yet."
        one_day = terms.penalty_cents(order["tier"], 1, order["order_value_cents"])
        cap = facts["penalty_cap_cents"]
        if subtype == "delivered_late":
            next_step = (f"Credit {fmt(exc['impact_cents'])} to {customer} under the contract, then put this timeline in front of "
                         f"{carrier} at the next carrier review and ask them to cover it.")
        elif order["carrier"] is None:
            next_step = (f"Assign a carrier in the ERP today and give {customer} a new delivery date. "
                         + (f"The penalty is already at its cap of {fmt(cap)}." if evidence["capped"] else
                            f"Each further day late adds {fmt(one_day)}, up to the cap of {fmt(cap)}."))
        else:
            next_step = (f"Open a trace with {carrier} today and give {customer} a firm delivery date. "
                         + (f"The penalty is already at its cap of {fmt(cap)}, so the priority is getting the goods delivered."
                            if evidence["capped"] else f"Each further day late adds {fmt(one_day)}, up to the cap of {fmt(cap)}."))

    elif exc["type"] == "STALLED_SHIPMENT":
        what = (f"Order {order_id} for {customer} ({exc['tier']}) has had no tracking update for "
                f"{show_duration(evidence['minutes_silent'])} as of {show_ts(as_of)}. "
                f"It {'was' if facts['sla_outcome'] == 'breached' else 'is'} promised for {show_date(order['promised_date'])}.")
        why = _journey_cause(conn, bundle, terms) + " The scans show where it stopped, not why: only the carrier can say."
        if facts["sla_outcome"] == "breached":
            next_step = (f"Call {carrier} today for the shipment's physical location and a firm delivery date. It is already past "
                         f"its promised date, so this sits alongside SLA-{order_id}.")
        else:
            next_step = (f"Call {carrier} today for the shipment's physical location. If it is delivered by the end of "
                         f"{show_date(order['promised_date'])}, none of the {fmt(exc['impact_cents'])} is ever owed.")

    elif exc["type"] == "BILLING_OVERCHARGE":
        invoice_id = exc["subject_id"]
        memo = evidence.get("memo") or ""
        what = (f"{carrier} invoice {invoice_id}, dated {show_date(evidence['invoice_date'])}, bills {fmt(evidence['invoiced_cents'])} "
                f"for order {order_id} ({customer}). {tracking_sentence(bundle)}")
        if subtype == "above_contract_rate":
            if "surcharge" in memo.lower():
                why = f"The invoice memo reads \"{memo}\". The contract rate card has no surcharge, so the extra was added outside the contract."
            elif "weight" in memo.lower():
                why = (f"The invoice memo reads \"{memo}\", but the ERP shipped weight is {show_kg(order['weight_g'])}. "
                       f"The carrier billed a heavier shipment than SwiftShip booked.")
            elif memo:
                why = f"The invoice memo reads \"{memo}\", which does not correspond to anything in the contract rate card."
            else:
                why = "The invoice gives no reason for the higher amount."
            why += _carrier_pattern(conn, exc, terms)
            next_step = (f"Pay the contract amount of {fmt(evidence['contracted_cents'])} and dispute the {fmt(exc['impact_cents'])} "
                         f"difference with {carrier} until they send a credit note or proof for the extra charge.")
        elif subtype == "duplicate_invoice":
            why = (f"{carrier} issued a second invoice number for a shipment it had already billed on {evidence['original_invoice_id']}"
                   + (f"; the memo on the second one reads \"{memo}\"." if memo else ".")
                   + (" The amount matches the contract price, so a rate check alone would not catch it: only comparing "
                      "invoices for the same order does." if evidence["invoiced_cents"] == evidence["contracted_cents"] else "")
                   + _carrier_pattern(conn, exc, terms))
            next_step = (f"Do not pay {invoice_id}. Ask {carrier} for a credit note for {fmt(exc['impact_cents'])} and check "
                         f"whether {evidence['original_invoice_id']} has already been paid.")
        else:
            moved = facts["event_count"] > 0
            why = ("The order is cancelled in the ERP, but the cancellation did not stop the carrier from "
                   + ("moving and billing it." if moved else "billing it.") + _carrier_pattern(conn, exc, terms))
            next_step = (f"Hold {invoice_id} and send {carrier} the cancellation record."
                         + (" Because they did carry the shipment, also find out where the cancellation was missed." if moved else ""))

    else:  # ORPHAN_OR_CONFLICT
        waiting = evidence.get("quarantine_id")
        if subtype in ("orphan_invoice", "orphan_claim"):
            what += " " + tracking_sentence(bundle)
        if subtype in ("orphan_tracking", "orphan_invoice", "orphan_claim"):
            why = (f"The ERP row for {order_id} could not be read and is waiting in quarantine as record #{waiting}, so nothing can be matched to it."
                   if waiting else
                   f"No ERP order has the ID {order_id}. Either the ID was keyed wrongly on this record, or the order was created outside the ERP.")
            if subtype == "orphan_invoice":
                next_step = (f"Hold {exc['subject_id']} from payment. "
                             + (f"Correct quarantine record #{waiting} in the dashboard and replay it; the invoice is then checked against the contract automatically."
                                if waiting else f"Ask {carrier} which order this bill belongs to."))
            elif subtype == "orphan_claim":
                next_step = f"Hold {exc['subject_id']}. Ask {customer} for the correct order number before anything is refunded."
            else:
                next_step = (f"Correct quarantine record #{waiting} in the dashboard and replay it." if waiting else
                             f"Ask {carrier} which SwiftShip order these scans belong to.")
        elif subtype == "cancelled_but_shipped":
            why = "The cancellation was recorded in the ERP but never reached the carrier, or the ERP status is wrong."
            next_step = ("Decide which system is right. If the order really was cancelled, dispute the carrier's charge and recover the goods; "
                         "if it was not, re-open it in the ERP so the customer is billed.")
        elif subtype == "event_after_delivery":
            why = "The carrier sent a scan dated after its own delivery scan: a late or mis-keyed scan."
            next_step = f"Ask {carrier} for the proof of delivery for {order_id}. Once confirmed, the later scan can be ignored."
        else:
            why = (f"The claim was filed on {show_date(evidence['claim_date'])}; the carrier's delivery scan is dated "
                   f"{show_ts(evidence['delivered_at'])}. Either that scan is wrong or the claim is.")
            next_step = (f"Do not pay {exc['subject_id']} yet. Send {customer} the delivery scan and ask what was late or missing. "
                         f"If the scan turns out to be wrong, this becomes an SLA breach instead.")

    sections = [
        ("What happened", what),
        ("Why", why),
        ("What it costs", costs),
        ("Invoiced against contract", " ".join(billing_lines(bundle, terms))),
        ("What happens next", next_step),
    ]
    title = f"{exception_id}: {fmt(exc['impact_cents'])} ({TYPE_LABEL[exc['type']]}, {lower_first(SUBTYPE_LABEL[subtype])})"
    text = "\n".join(f"{label}. {body}" for label, body in sections)
    return {"exception_id": exception_id, "title": title, "sections": sections, "text": text,
            "scope": {"type": "exception", "exception_id": exception_id}}


def top_exceptions(conn, limit: int = 3) -> list:
    """The exceptions with the most money on them, biggest first."""
    return impact.exceptions(conn)[:limit]


# ---- the two emails --------------------------------------------------------------

def _slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")


def _email(kind, subject, to, sender, body, scope) -> dict:
    text = f"Subject: {subject}\nTo: {to}\nFrom: {sender}\n\n{body}"
    return {"kind": kind, "subject": subject, "to": to, "from": sender, "body": body, "text": text, "scope": scope}


def dispute_carrier(conn):
    """The carrier with the most unresolved billing-overcharge money, or None."""
    row = conn.execute(
        "SELECT e.carrier, SUM(e.impact_cents) AS cents FROM exceptions e"
        " LEFT JOIN exception_status s ON s.exception_id = e.exception_id"
        " WHERE e.type = 'BILLING_OVERCHARGE' AND COALESCE(s.status, 'Open') != 'Resolved'"
        " GROUP BY e.carrier ORDER BY cents DESC, e.carrier LIMIT 1"
    ).fetchone()
    return row["carrier"] if row else None


def carrier_dispute_email(conn, carrier: str | None = None, terms=None):
    """Dispute notice to one carrier, listing every unresolved billing exception with its numbers."""
    terms = terms or load_terms()
    carrier = carrier or dispute_carrier(conn)
    if carrier is None:
        return None
    rows = [r for r in impact.exceptions(conn, carriers=[carrier], types=["BILLING_OVERCHARGE"]) if r["status"] != "Resolved"]
    if not rows:
        return None
    info = terms.carriers[carrier]
    total = sum(r["impact_cents"] for r in rows)
    window = impact.data_window(conn)
    as_of = get_as_of(conn)
    reply_by = show_date(as_of + timedelta(days=terms.carrier_reply_days))

    groups = [
        ("duplicate_invoice", "Billed twice"),
        ("above_contract_rate", "Above the contract rate"),
        ("cancelled_shipment", "Billed for a cancelled order"),
    ]
    blocks = []
    for subtype, label in groups:
        members = [r for r in rows if r["subtype"] == subtype]
        if not members:
            continue
        lines = [f"{label} ({plural(len(members), 'invoice')}, {fmt(sum(r['impact_cents'] for r in members))})"]
        for r in members:
            ev = json.loads(r["evidence_json"])
            order = conn.execute("SELECT * FROM orders WHERE order_id = ?", (r["order_id"],)).fetchone()
            facts = conn.execute("SELECT * FROM order_facts WHERE order_id = ?", (r["order_id"],)).fetchone()
            invoiced, contracted = ev["invoiced_cents"], ev["contracted_cents"]
            if subtype == "duplicate_invoice":
                lines.append(
                    f"- {ev['invoice_id']} bills {fmt(invoiced)} for order {r['order_id']}. You already billed this order on "
                    f"{ev['original_invoice_id']} (dated {show_date(ev['original_invoice_date'])}) for {fmt(ev['original_cents'])}. "
                    f"Disputed: {fmt(r['impact_cents'])}."
                )
            elif subtype == "above_contract_rate":
                lines.append(
                    f"- {ev['invoice_id']} bills {fmt(invoiced)} for order {r['order_id']}. Contract rate: {fmt(info.base_cents)} base + "
                    f"{show_kg(order['weight_g'])} x {fmt_rate(info.per_kg_usd)} per kg = {fmt(contracted)}. "
                    f"Disputed: {fmt(r['impact_cents'])}. We will pay the contract amount of {fmt(contracted)} as normal."
                )
            else:
                moved = (f" Your scans show it was still carried (delivered {show_ts(facts['delivered_at'])}). Please send the booking "
                         f"reference so we can trace where the cancellation was missed." if facts["delivered_at"] else
                         " Our records show no pickup for it.")
                lines.append(
                    f"- {ev['invoice_id']} bills {fmt(invoiced)} for order {r['order_id']}, which was cancelled in our system."
                    f"{moved} Disputed: {fmt(r['impact_cents'])}."
                )
        blocks.append("\n".join(lines))

    part_paid = (", including the contract amount on any invoice we dispute only in part,"
                 if any(r["subtype"] == "above_contract_rate" for r in rows) else "")
    body = "\n\n".join([
        f"Hello {info.name} billing team,",
        f"We have checked your invoices for orders placed between {show_date(window['first_order_date'])} and "
        f"{show_date(window['last_order_date'])} against our contract rate card and our order records. "
        f"{plural(len(rows), 'invoice')} {'does' if len(rows) == 1 else 'do'} not match. We are disputing {fmt(total)} in total "
        f"and holding payment on that amount only.",
        *blocks,
        "What we need from you\n"
        f"Please send a credit note for {fmt(total)}, or the proof behind each charge (signed delivery note, weight ticket or the rate "
        f"you applied), by {reply_by}.",
        "What happens next\n"
        f"- Today: the disputed amounts above are on hold. Everything else you have billed{part_paid} is paid on the normal schedule.\n"
        f"- By {reply_by}: we apply your credit note, or we review your proof and reply within two working days.\n"
        f"- If we have not heard from you by {reply_by}: we deduct {fmt(total)} from the next payment run and send you the remittance detail.",
        "If any line looks wrong to you, reply to this email and we will go through it together.",
        "Regards,\nCarrier Billing\nSwiftShip Logistics",
    ])
    subject = f"Billing dispute: {plural(len(rows), 'invoice')}, {fmt(total)} ({info.name})"
    return _email("carrier_dispute", subject, f"{info.name} Accounts Receivable <{info.billing_contact}>",
                  "SwiftShip Logistics Carrier Billing <carrier-billing@swiftship.example>", body,
                  {"type": "carrier_dispute", "carrier": carrier})


def update_order(conn):
    """The order a customer most needs to hear about: the biggest breach that is still undelivered,
    else the biggest stalled shipment, else the biggest late delivery."""
    for clause in ("e.subtype = 'overdue_undelivered'", "e.type = 'STALLED_SHIPMENT'", "e.subtype = 'delivered_late'"):
        row = conn.execute(
            "SELECT e.order_id FROM exceptions e LEFT JOIN exception_status s ON s.exception_id = e.exception_id"
            f" WHERE {clause} AND COALESCE(s.status, 'Open') != 'Resolved' ORDER BY e.impact_cents DESC, e.exception_id LIMIT 1"
        ).fetchone()
        if row:
            return row["order_id"]
    return None


def customer_update_email(conn, order_id: str | None = None, terms=None):
    """Update to a customer about a late order: where it is, what we are doing, what they are owed, when they hear next."""
    terms = terms or load_terms()
    order_id = order_id or update_order(conn)
    if order_id is None:
        return None
    bundle = _bundle(conn, order_id)
    order, facts, events = bundle["order"], bundle["facts"], bundle["events"]
    if order is None:
        return None
    as_of = get_as_of(conn)
    tier, value = order["tier"], order["order_value_cents"]
    term = terms.sla[tier]
    carrier = _carrier_name(terms, order["carrier"])
    sla = conn.execute("SELECT * FROM exceptions WHERE exception_id = ?", (f"SLA-{order_id}",)).fetchone()
    penalty = sla["impact_cents"] if sla else 0
    cap = facts["penalty_cap_cents"]
    promised = show_date(order["promised_date"])
    flagged = [e for e in events if e["status"] == "Delayed"]
    contract_line = (f"- Your {tier} agreement gives a late-delivery credit of {show_pct(term.percent_per_day)} of the order value for "
                     f"each day late, up to {show_pct(term.cap_percent)}.")

    if facts["delivered_at"]:
        subject = f"Your order {order_id} arrived late: what happened and what you are owed"
        opening = (f"Your order {order_id} was promised for {promised} and was delivered on {show_ts(facts['delivered_at'])}, "
                   f"{plural(facts['days_late'], 'day')} late. We are sorry. Here is what happened and what we are doing about it.")
        where = ["What happened", f"- Carrier: {carrier}."]
        gap = facts["longest_gap_minutes"]
        if gap is not None and gap >= DAY_MINUTES:
            where.append(f"- The shipment was {SCAN_PHRASE[facts['longest_gap_status']]} at {facts['longest_gap_location']} on "
                         f"{show_ts(facts['longest_gap_from'])} and was not scanned again until {show_ts(facts['longest_gap_to'])}: "
                         f"{show_duration(gap)} without a scan.")
        else:
            where.append(f"- It was picked up on {show_ts(facts['pickup_time'])}, which left too little time to reach you by {promised}.")
        doing = ["What we are doing",
                 f"- We have raised this delay with {carrier} and asked for a written explanation.",
                 f"- We are now alerted when one of your shipments goes {terms.stall_hours} hours without a scan, so we can act before the promised date passes."]
        owed = ["What you are owed", contract_line,
                f"- Your order value is {fmt(value)}. At {plural(facts['days_late'], 'day')} late the credit is {fmt(penalty)}.",
                "- You do not need to file a claim. The credit will appear on your next invoice."]
        closing = "If the credit is not on your next invoice, reply to this email and we will correct it the same day."
    else:
        update_by = show_ts(as_of + timedelta(hours=terms.customer_update_hours))
        escalate_by = show_ts(as_of + timedelta(hours=terms.customer_escalation_hours))
        late = facts["sla_outcome"] == "breached"
        subject = (f"Your order {order_id} is late: where it is and what happens next" if late else
                   f"Your order {order_id}: a delay we are chasing, and what happens next")
        opening = (
            f"Your order {order_id} was promised for {promised} and has not been delivered. As of {show_ts(as_of)} it is "
            f"{plural(facts['days_late'], 'day')} late. We are sorry. Here is exactly where things stand."
            if late else
            f"Your order {order_id} is promised for {promised}. It has stopped moving, so we are telling you now rather than "
            f"after the date has passed. Here is exactly where things stand as of {show_ts(as_of)}."
        )
        where = ["Where your shipment is", f"- Carrier: {carrier}."]
        if events:
            where.append(f"- Last scan: {STATUS_WORDS[facts['last_status']]} at {facts['last_location']} on {show_ts(facts['last_event_time'])}.")
            where.append(f"- There has been no scan since then ({show_duration(facts['minutes_since_scan'])}).")
            if flagged:
                where.append(f"- The carrier marked it delayed at {flagged[0]['location']} on {show_ts(flagged[0]['event_time'])}.")
        else:
            where.append("- The carrier has not yet scanned the shipment.")
        doing = ["What we are doing",
                 f"- We have opened a trace with {carrier} and asked for the shipment's physical location and a firm delivery date.",
                 f"- You will hear from us by {update_by}: with the delivery date if the carrier has given one, and with what we are "
                 f"doing next if it has not.",
                 f"- If the carrier cannot locate the shipment by {escalate_by}, we will call you to agree a replacement shipment or a refund."]
        owed = ["What you are owed", contract_line]
        if late:
            growth = "That is the maximum under your agreement." if penalty == cap else f"It can rise to {fmt(cap)} if the delay continues."
            owed.append(f"- Your order value is {fmt(value)}. At {plural(facts['days_late'], 'day')} late the credit is {fmt(penalty)} today. {growth}")
        else:
            owed.append(f"- Your order value is {fmt(value)}. If the order arrives after {promised}, the credit applies automatically, up to {fmt(cap)}.")
        owed.append("- You do not need to file a claim. Any credit will appear on your next invoice once the order is delivered.")
        closing = "If anything here does not match what you are seeing, reply to this email and we will call you back the same day."

    body = "\n\n".join([
        f"Hello {order['customer']} team,", opening, "\n".join(where), "\n".join(doing), "\n".join(owed), closing,
        "Regards,\nCustomer Operations\nSwiftShip Logistics",
    ])
    return _email("customer_update", subject, f"{order['customer']} Logistics <logistics@{_slug(order['customer'])}.example>",
                  "SwiftShip Logistics Customer Operations <customer-ops@swiftship.example>", body,
                  {"type": "customer_update", "order_id": order_id})


def check(conn, piece: dict):
    """Run the code check on a diagnosis or an email produced by this module."""
    return grounding.check_text(piece["text"], grounding.facts_for_scope(conn, piece["scope"]))


def check_edit(conn, piece: dict, edited_text: str):
    """Check a copy of a piece that someone has edited (the email boxes in the dashboard).

    Two tests: every ID, money figure and date must match the database, and every figure of any
    kind must be the same as in the draft and in the same order. Wording can be changed freely."""
    return grounding.check_text(edited_text, grounding.facts_for_scope(conn, piece["scope"]), draft=piece["text"])
