"""Trace one record through the whole pipeline: the tool for debugging a broken record.

    python -m swiftship trace ORD-1017
    python -m swiftship trace INV-20022
    python -m swiftship trace ORD-1002        (an order that is in quarantine)

It prints, in pipeline order: where the record came from, what was loaded, what was
quarantined and why, what the reconciliation worked out, and which exceptions it raised.
"""
from __future__ import annotations

import json

from .config import load_terms
from .dates import show_date, show_duration, show_ts
from .money import ParseError, fmt
from .normalize import normalize_id
from .reconcile import _sorted_events, show_kg


def _order_id_for(conn, record_id: str) -> str:
    """Accept an order, invoice, claim, event or exception ID and return the order it belongs to."""
    for table, key in (("invoices", "invoice_id"), ("refund_claims", "claim_id"), ("tracking_events", "event_id"), ("exceptions", "exception_id")):
        row = conn.execute(f"SELECT order_id FROM {table} WHERE {key} = ?", (record_id,)).fetchone()
        if row and row["order_id"]:
            return row["order_id"]
    return record_id


def trace(conn, record_id: str) -> str:
    terms = load_terms()
    asked = record_id.strip().upper()
    if not asked.startswith(("SLA-", "STALL-", "BILL-", "ORPH-", "CONF-")):
        try:
            asked = normalize_id(record_id, "id")       # ' ord1048 ' -> 'ORD-1048'
        except ParseError:
            pass                                         # not an ID we can tidy: search for it as typed
    order_id = _order_id_for(conn, asked)
    out = [f"TRACE {asked}" + (f"  (belongs to {order_id})" if order_id != asked else ""), "=" * 78]

    order = conn.execute("SELECT * FROM orders WHERE order_id = ?", (order_id,)).fetchone()
    out.append("\n[1] ERP ORDER")
    if order:
        out += [
            f"  loaded from {order['source_file']} row {order['source_row']}",
            f"  as received : {order['raw_json']}",
            f"  cleaned     : {order['customer']} | {order['tier']} | {order['status']} | ordered {show_date(order['order_date'])} | "
            f"promised {show_date(order['promised_date'])} | value {fmt(order['order_value_cents'])} | {show_kg(order['weight_g'])}",
            f"  carrier     : ERP said {order['carrier_erp'] or '(blank)'} -> using {order['carrier'] or 'UNKNOWN'}"
            f" (source: {order['carrier_source'] or 'none'})",
        ]
    else:
        out.append(f"  no valid ERP order with ID {order_id}")

    quarantined = conn.execute(
        "SELECT * FROM quarantine WHERE raw_text LIKE ? ORDER BY quarantine_id", (f"%{order_id.split('-')[-1]}%",)
    ).fetchall()
    quarantined = [q for q in quarantined if order_id.lower() in q["raw_text"].lower().replace(" ", "")
                   or asked.lower() in q["raw_text"].lower()]
    out.append("\n[2] QUARANTINE (records about this ID that could not be read)")
    if quarantined:
        for q in quarantined:
            out += [f"  #{q['quarantine_id']} [{q['status']}] {q['source']} {q['source_file']} row {q['source_row']}",
                    f"     reason : {q['reason']}", f"     record : {q['raw_text']}"]
    else:
        out.append("  none")

    events = _sorted_events(conn.execute("SELECT * FROM tracking_events WHERE order_id = ?", (order_id,)).fetchall())
    out.append(f"\n[3] TRACKING EVENTS ({len(events)}), in the order they happened; 'arrived' is the order we received them")
    for e in events:
        raw_time = json.loads(e["raw_json"]).get("event_time")
        out.append(f"  {show_ts(e['event_time'])}  {e['status']:15s} {e['location'] or '':20s} {e['event_id']}  arrived #{e['arrival_no']}"
                   f"  (time as received: {raw_time!r})")
    if not events:
        out.append("  none")

    invoices = conn.execute("SELECT * FROM invoices WHERE order_id = ? ORDER BY invoice_date, invoice_id", (order_id,)).fetchall()
    out.append(f"\n[4] CARRIER INVOICES ({len(invoices)})")
    for i in invoices:
        line = (f"  {i['invoice_id']}  {i['carrier']}  dated {show_date(i['invoice_date'])}  as received {i['amount_original']!r} {i['currency']}"
                f" x {i['fx_rate']} = {fmt(i['amount_usd_cents'])}")
        if order:
            contracted = terms.contracted_cents(i["carrier"], order["weight_g"])
            line += (f" | contract {fmt(contracted)} | difference {fmt(i['amount_usd_cents'] - contracted)}"
                     f" | tolerance {fmt(terms.tolerance_cents(contracted))}")
        out.append(line + (f" | memo: {i['memo']}" if i["memo"] else ""))
    if not invoices:
        out.append("  none")

    claims = conn.execute("SELECT * FROM refund_claims WHERE order_id = ? ORDER BY claim_id", (order_id,)).fetchall()
    out.append(f"\n[5] REFUND CLAIMS ({len(claims)})")
    for c in claims:
        out.append(f"  {c['claim_id']}  {fmt(c['amount_usd_cents'])}  {c['reason']}  filed {show_date(c['claim_date'])}")
    if not claims:
        out.append("  none")

    facts = conn.execute("SELECT * FROM order_facts WHERE order_id = ?", (order_id,)).fetchone()
    out.append("\n[6] WHAT RECONCILIATION WORKED OUT")
    if facts:
        out += [
            f"  SLA window closes : {show_ts(facts['sla_deadline'])}",
            f"  delivered at      : {show_ts(facts['delivered_at']) if facts['delivered_at'] else 'not delivered'}",
            f"  SLA outcome       : {facts['sla_outcome']}" + (f", {facts['days_late']} day(s) late" if facts["days_late"] else ""),
            "  last scan         : " + (f"{facts['last_status']} at {facts['last_location']} on {show_ts(facts['last_event_time'])}"
                                         if facts["last_event_time"] else "never scanned"),
            "  silent for        : " + (show_duration(facts["minutes_since_scan"]) if facts["minutes_since_scan"] is not None else "n/a"),
            "  contract price    : " + (fmt(facts["contracted_cents"]) if facts["contracted_cents"] is not None else "unknown (no carrier)"),
            f"  invoiced in total : {fmt(facts['invoiced_cents'])} on {facts['invoice_count']} invoice(s)",
            f"  penalty cap       : {fmt(facts['penalty_cap_cents'])}",
        ]
    else:
        out.append("  nothing: there is no valid ERP order to reconcile against")

    exceptions = conn.execute(
        "SELECT * FROM exceptions WHERE order_id = ? OR subject_id = ? ORDER BY impact_cents DESC, exception_id", (order_id, order_id)
    ).fetchall()
    out.append(f"\n[7] EXCEPTIONS RAISED ({len(exceptions)})")
    for e in exceptions:
        out += [f"  {e['exception_id']}  {fmt(e['impact_cents'])}  {e['headline']}", f"     how: {e['calculation']}"]
    if not exceptions:
        out.append("  none")
    return "\n".join(out)
