"""Write the files in outputs/ from the database.

Nothing here is typed by hand: each file is rebuilt from SQL results every time the
pipeline runs, so the numbers in outputs/ can never drift from the database. The
files contain no wall-clock timestamps, so running twice gives identical files.

    impact_summary.md / .json   Part B: totals by type and carrier, top fixes, SLA rate
    exceptions.csv              every exception with its dollar figure and how it was worked out
    quarantine.csv              every record that could not be read, with the exact reason
    root_causes.md              Part C: plain-English root cause for the top 3 exceptions
    email_carrier_dispute.txt   Part C: ready-to-send dispute notice
    email_customer_update.txt   Part C: ready-to-send customer update
    grounding_report.md         Part C: proof that the texts match the database (and that the check can fail)
    handover_facts.md           every number the customer handover quotes, traceable to a query
"""
from __future__ import annotations

import csv
import io
import json
import re
from pathlib import Path

from . import comms, grounding, impact
from .config import OUTPUT_DIR, ROOT, load_terms
from .dates import show_date, show_duration, show_ts
from .money import fmt
from .reconcile import FIXES, TYPE_LABEL, get_as_of, lower_first, plural, show_pct

WHAT_THE_MONEY_IS = {
    "SLA_BREACH": "Late-delivery penalties owed to customers under their contracts.",
    "BILLING_OVERCHARGE": "Money carriers billed above contract, twice, or for cancelled orders. It can be claimed back.",
    "STALLED_SHIPMENT": "Further penalties that have not been incurred yet and can still be avoided by acting now.",
    "ORPHAN_OR_CONFLICT": "Bills and refund claims that match no order or contradict tracking. They should be held, not paid.",
}
README_START, README_END = "<!-- RESULTS:START -->", "<!-- RESULTS:END -->"


def _table(headers: list, rows: list, align: str = "") -> str:
    """A Markdown table. `align` is one letter per column: l or r."""
    align = align or "l" * len(headers)
    rule = ["---:" if a == "r" else "---" for a in align]
    lines = ["| " + " | ".join(headers) + " |", "| " + " | ".join(rule) + " |"]
    lines += ["| " + " | ".join(str(cell) for cell in row) + " |" for row in rows]
    return "\n".join(lines)


def seed_load_runs(conn) -> list:
    """First and latest load of each file in the seed batch: the proof that loading twice changes nothing."""
    rows = conn.execute("SELECT * FROM load_runs WHERE batch LIKE 'seed-%' ORDER BY run_id").fetchall()
    by_file = {}
    for row in rows:
        by_file.setdefault(row["file_name"], []).append(row)
    return [{"file": name, "first": runs[0], "again": runs[-1] if len(runs) > 1 else None} for name, runs in by_file.items()]


def out_of_order_events(conn) -> int:
    """Events that arrived after a later event for the same order."""
    return conn.execute(
        "SELECT COUNT(*) FROM tracking_events e WHERE EXISTS (SELECT 1 FROM tracking_events x"
        " WHERE x.order_id = e.order_id AND x.arrival_no < e.arrival_no AND x.event_time > e.event_time)"
    ).fetchone()[0]


def collect(conn) -> dict:
    """Every number the reports use, gathered once."""
    terms = load_terms()
    total = impact.total_at_risk(conn)
    window = impact.data_window(conn)
    quarantine = impact.quarantine_stats(conn)
    runs = seed_load_runs(conn)
    return {
        "as_of": window["as_of"], "window": window, "total": total,
        "by_type": impact.by_type(conn), "by_carrier": impact.by_carrier(conn), "by_tier": impact.by_tier(conn),
        "by_subtype": impact.by_subtype(conn), "matrix": [dict(r) for r in impact.by_type_and_carrier(conn)],
        "fixes": impact.top_fixes(conn, limit=None),
        "sla": impact.sla_stats(conn), "sla_by_tier": impact.sla_by(conn, "tier"), "sla_by_carrier": impact.sla_by(conn, "carrier"),
        "quarantine": quarantine, "feed_health": impact.feed_health(conn),
        "duplicates_skipped": {r["file"]: r["first"]["duplicates"] for r in runs},
        "load_runs": [{"file": r["file"], "seen": r["first"]["seen"], "inserted_first": r["first"]["inserted"],
                       "duplicates_first": r["first"]["duplicates"], "quarantined_first": r["first"]["quarantined"],
                       "inserted_again": r["again"]["inserted"] if r["again"] else None,
                       "quarantined_again": r["again"]["quarantined"] if r["again"] else None} for r in runs],
        "out_of_order_events": out_of_order_events(conn),
        "estimate_cents": terms.customer_estimate_cents,
        "invoice_checks": impact.invoice_checks(conn),
        "feed_warnings": impact.feed_warnings(conn),
    }


# ---- Part B ----------------------------------------------------------------------

def impact_summary_md(conn) -> str:
    d = collect(conn)
    total, window = d["total"], d["window"]
    carriers = [c["carrier"] for c in d["by_carrier"]]
    matrix = {(m["type"], m["carrier"]): m["cents"] for m in d["matrix"]}
    parts = [
        "# SwiftShip: where the money is going",
        "",
        f"Data as of {show_ts(d['as_of'])}. Orders placed {show_date(window['first_order_date'])} to "
        f"{show_date(window['last_order_date'])} ({window['days']} days): {window['orders']} orders, {window['events']} tracking events, "
        f"{window['invoices']} carrier invoices, {window['claims']} refund claims.",
        "",
        "Every figure on this page is a SQL sum over whole cents (`swiftship/impact.py`). Nothing is estimated and nothing is typed by "
        "hand. Rebuild it with `python -m swiftship run`.",
        "",
    ]
    if d["feed_warnings"]:
        parts += ["## Warning: a feed is missing", ""]
        parts += [f"- {warning}" for warning in d["feed_warnings"]]
        parts += ["", "The totals below are missing that feed. Do not act on them until it has been reloaded.", ""]
    parts += [
        f"## Total at risk: {fmt(total['cents'])} across {total['count']} exceptions",
        "",
        "### By exception type",
        "",
        _table(["Exception type", "Exceptions", "$ at risk", "Share", "What this money is"],
               [[t["label"], t["count"], fmt(t["cents"]), impact.percent(t["cents"], total["cents"]) + "%", WHAT_THE_MONEY_IS[t["type"]]]
                for t in d["by_type"]], "lrrrl"),
        "",
        "### By carrier",
        "",
        _table(["Carrier", "Exceptions", "$ at risk", "Share"],
               [[f"{c['label']} ({c['carrier']})", c["count"], fmt(c["cents"]), impact.percent(c["cents"], total["cents"]) + "%"]
                for c in d["by_carrier"]], "lrrr"),
        "",
        "### By exception type and carrier",
        "",
        _table(["Exception type"] + carriers + ["Total"],
               [[t["label"]] + [fmt(matrix.get((t["type"], c), 0)) for c in carriers] + [fmt(t["cents"])] for t in d["by_type"]]
               + [["**Total**"] + [fmt(c["cents"]) for c in d["by_carrier"]] + [fmt(total["cents"])]],
               "l" + "r" * (len(carriers) + 1)),
        "",
        "### By customer tier",
        "",
        _table(["Tier", "Exceptions", "$ at risk"], [[t["tier"], t["count"], fmt(t["cents"])] for t in d["by_tier"]], "lrr"),
        "",
        "\"Unknown\" tier means the record points at an order that is not in the ERP export, so there is no customer to read a tier from.",
        "",
        "### By rule",
        "",
        _table(["Exception type", "Rule", "Exceptions", "$ at risk"],
               [[TYPE_LABEL[s["type"]], s["label"], s["count"], fmt(s["cents"])] for s in d["by_subtype"]], "llrr"),
        "",
        "## The 3 fixes worth the most money",
        "",
        "Each exception belongs to exactly one fix, so the fixes add up to the total. Shares are rounded to one decimal place.",
        "",
    ]
    for fix in d["fixes"]:
        if fix["rank"] == 4:
            parts += ["", "The remaining fixes, listed so that the total is visible:", ""]
        made_of = "; ".join(f"{lower_first(p['label'])} {fmt(p['cents'])} ({p['count']})" for p in fix["parts"])
        line = (f"{fix['rank']}. **{fix['title']}**: {fmt(fix['cents'])} across {plural(fix['count'], 'exception')} "
                f"({fix['share']}% of the total). Made up of: {made_of}.")
        if fix["cents"]:
            line += (f" Largest share: {fix['lead_carrier_label']}, {fmt(fix['lead_carrier_cents'])} "
                     f"({fix['lead_carrier_share']}% of this fix).")
        parts.append(line)
    parts += [
        "",
        "## SLA breach rate",
        "",
        f"{d['sla']['breached']} of {d['sla']['due']} orders with a known outcome breached their promised date: **{d['sla']['rate']}%**. "
        "\"Known outcome\" means delivered, or past the promised window; cancelled orders and orders still inside their window are left out.",
        "",
        _table(["Tier", "Breached", "Known outcome", "Breach rate"],
               [[r["name"], r["breached"], r["due"], r["rate"] + "%"] for r in d["sla_by_tier"]], "lrrr"),
        "",
        _table(["Carrier", "Breached", "Known outcome", "Breach rate"],
               [[f"{impact.carrier_label(r['name'])} ({r['name']})", r["breached"], r["due"], r["rate"] + "%"] for r in d["sla_by_carrier"]], "lrrr"),
        "",
        "## Data quality",
        "",
        f"- {d['quarantine']['open']} records could not be read and are in quarantine with the exact reason: "
        + ", ".join(f"{source} {count}" for source, count in d["quarantine"]["by_source"].items()) + ".",
        "- Exact duplicates skipped on the first load: "
        + ", ".join(f"{name} {count}" for name, count in d["duplicates_skipped"].items()) + ".",
        f"- {d['out_of_order_events']} tracking events arrived after a later event for the same order. Events are ordered by when "
        "they happened, so arrival order does not affect any result.",
        f"- {d['invoice_checks']['checked']} of the {d['invoice_checks']['invoices']} loaded carrier invoices were checked against an ERP "
        f"order and the contract. The other {d['invoice_checks']['unmatched']} name an order that is not in the ERP, so they are held as orphans.",
        "- A quarantined record is in no total until it is fixed and replayed, so the totals can move in either direction as the "
        "quarantine is cleared.",
        "",
        "### Loading the same batch twice",
        "",
        "The pipeline loads the seed batch twice on every run to prove it is safe to repeat. The second pass inserts nothing: "
        "every record in it is either an exact duplicate of a loaded record or already in quarantine.",
        "",
        _table(["File", "Records", "Inserted, 1st load", "Duplicates skipped, 1st load", "Quarantined, 1st load", "Inserted, 2nd load", "Newly quarantined, 2nd load"],
               [[r["file"], r["seen"], r["inserted_first"], r["duplicates_first"], r["quarantined_first"],
                 "-" if r["inserted_again"] is None else r["inserted_again"],
                 "-" if r["quarantined_again"] is None else r["quarantined_again"]] for r in d["load_runs"]], "lrrrrrr"),
        "",
    ]
    return "\n".join(parts)


def exceptions_csv(conn) -> str:
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(["exception_id", "type", "rule", "order_id", "customer", "tier", "carrier", "usd_at_risk", "fix", "what_happened", "how_the_figure_was_worked_out"])
    for e in impact.exceptions(conn):
        cents = e["impact_cents"]
        writer.writerow([e["exception_id"], e["type"], e["subtype"], e["order_id"] or "", e["customer"] or "", e["tier"], e["carrier"],
                         f"{cents // 100}.{cents % 100:02d}", FIXES[e["fix_code"]], e["headline"], e["calculation"]])
    return buffer.getvalue()


def quarantine_csv(conn) -> str:
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(["quarantine_id", "system", "file", "row", "status", "reason_code", "exact_reason", "record_as_received"])
    for q in conn.execute("SELECT * FROM quarantine ORDER BY quarantine_id"):
        writer.writerow([q["quarantine_id"], q["source"], q["source_file"], q["source_row"], q["status"], q["reason_code"], q["reason"], q["raw_text"]])
    return buffer.getvalue()


# ---- Part C ----------------------------------------------------------------------

def root_causes_md(conn, limit: int = 3) -> str:
    as_of = get_as_of(conn)
    parts = [
        f"# Root cause: the top {limit} exceptions by dollar impact",
        "",
        f"Data as of {show_ts(as_of)}. Each write-up is filled in from the database by `swiftship/comms.py` and then checked "
        "against the database by `swiftship/grounding.py`; the check result is under each one.",
        "",
    ]
    for rank, exc in enumerate(comms.top_exceptions(conn, limit), start=1):
        piece = comms.diagnosis(conn, exc["exception_id"])
        parts.append(f"## {rank}. {piece['title']}")
        parts.append("")
        for label, body in piece["sections"]:
            parts += [f"**{label}.** {body}", ""]
        parts += [f"*Check: {comms.check(conn, piece).summary()}*", ""]
    return "\n".join(parts)


def corruptions(text: str) -> list:
    """Four deliberate errors of four different kinds, as (label, corrupted text), to prove the check notices each."""
    found = grounding.tokens(text)
    money = [t for t in found if t.kind == "usd" and t.value is not None]
    out = []

    def swap_in(token, replacement: str) -> str:
        return text[: token.position] + replacement + text[token.position + len(token.shown):]

    if money:
        out.append(("one dollar figure raised by $10.00", swap_in(money[0], fmt(money[0].value + 1000))))
    order = re.search(r"\bORD-(\d+)\b", text)
    if order:
        out.append(("one order ID changed", text[: order.start()] + f"ORD-{int(order.group(1)) + 7000}" + text[order.end():]))
    for first in money:                       # two different dollar figures on the same line, exchanged
        partner = next((t for t in money if t.line == first.line and t.position > first.position and t.value != first.value), None)
        if partner:
            swapped = text[: first.position] + partner.shown + text[first.position + len(first.shown): partner.position] \
                + first.shown + text[partner.position + len(partner.shown):]
            out.append(("two dollar figures on one line swapped", swapped))
            break
    count = next((t for t in found if t.kind == "number" and t.shown.isdigit()), None)
    if count:
        out.append((f"a number that is not money changed ({count.shown} to {int(count.shown) + 5})", swap_in(count, str(int(count.shown) + 5))))
    return out


def grounding_report_md(conn) -> str:
    pieces = [("Root cause: " + e["exception_id"], comms.diagnosis(conn, e["exception_id"])) for e in comms.top_exceptions(conn, 3)]
    for name, email in (("Email: carrier dispute notice", comms.carrier_dispute_email(conn)),
                        ("Email: customer update", comms.customer_update_email(conn))):
        if email:
            pieces.append((name, email))
    every = [comms.check(conn, comms.diagnosis(conn, e["exception_id"])) for e in impact.exceptions(conn)]
    parts = [
        "# Grounding report: do the words match the database?",
        "",
        "`swiftship/grounding.py` pulls every ID, every money figure and every date out of a text and looks each one up in the "
        "database. It is built separately from the code that writes the text, and it is scoped: a figure on a line that names a record "
        "must belong to that record.",
        "",
        "## Texts shipped in outputs/",
        "",
        _table(["Text", "IDs checked", "Dollar figures checked", "Dates checked", "Result"],
               [[name, r.ids_checked, r.amounts_checked, r.stamps_checked, "PASS" if r.ok else "FAIL"]
                for name, r in ((name, comms.check(conn, piece)) for name, piece in pieces)], "lrrrl"),
        "",
        f"The dashboard can show a diagnosis for any exception. All {len(every)} were generated and checked: "
        f"{sum(1 for r in every if r.ok)} pass, {sum(1 for r in every if not r.ok)} fail.",
        "",
        "## Proof that the check can fail",
        "",
        "A check that always passes proves nothing. Below, each email is corrupted on purpose in four different ways and checked "
        "again, the way the dashboard checks an email someone has edited: against the database, and against the draft that was "
        "built from the database. The second comparison is what catches the last two kinds of error, where every figure is still "
        "a real figure for that record.",
        "",
    ]
    for name, piece in pieces[3:]:
        for label, text in corruptions(piece["text"]):
            result = comms.check_edit(conn, piece, text)
            parts.append(f"**{name}, {label}:** {result.summary()}")
            parts += [f"- {problem}" for problem in result.problems[:4]]
            parts.append("")
    parts += [
        "## What the check does not do",
        "",
        "It compares IDs, money, dates and numbers. It cannot judge wording: \"has not been delivered\" rewritten as "
        "\"has been delivered\" contains no figure to compare. The emails are drafts for a person to read before sending.",
        "",
    ]
    return "\n".join(parts)


# ---- the fact sheet for the handover author ----------------------------------------

def _has_ord_1002_example(conn) -> bool:
    """True while the seed's quarantine record 1 (order ORD-1002, impossible date) is still waiting."""
    row = conn.execute("SELECT raw_text, status FROM quarantine WHERE quarantine_id = 1").fetchone()
    return bool(row and row["status"] == "open" and "ORD-1002" in row["raw_text"])


def handover_facts_md(conn) -> str:
    d = collect(conn)
    terms = load_terms()
    total, window = d["total"], d["window"]
    cents = total["cents"]
    estimate = d["estimate_cents"]
    live = conn.execute(
        "SELECT e.exception_id, e.order_id, e.customer, e.tier, e.carrier, e.impact_cents, e.headline FROM exceptions e"
        " WHERE e.subtype IN ('overdue_undelivered', 'no_scan_48h') ORDER BY e.impact_cents DESC, e.exception_id"
    ).fetchall()
    hubs = [(code, comms.worst_stop(conn, code)) for code in terms.carriers]
    surcharge = conn.execute(
        "SELECT e.carrier, COUNT(*) AS n, SUM(e.impact_cents) AS cents FROM exceptions e JOIN invoices i ON i.invoice_id = e.subject_id"
        " WHERE e.subtype = 'above_contract_rate' AND LOWER(COALESCE(i.memo, '')) LIKE '%surcharge%' GROUP BY e.carrier ORDER BY cents DESC"
    ).fetchall()
    duplicates = conn.execute(
        "SELECT carrier, COUNT(*) AS n, SUM(impact_cents) AS cents FROM exceptions WHERE subtype = 'duplicate_invoice'"
        " GROUP BY carrier ORDER BY cents DESC"
    ).fetchall()
    checks = d["invoice_checks"]
    orphan_orders = conn.execute("SELECT COUNT(*) FROM exceptions WHERE subtype = 'orphan_tracking'").fetchone()[0]
    missing_carrier = conn.execute("SELECT COUNT(*), COALESCE(SUM(carrier IS NULL), 0) FROM orders WHERE carrier_erp IS NULL").fetchone()

    parts = [
        "# Fact sheet behind CUSTOMER_HANDOVER.md",
        "",
        "Built by code from the database (`swiftship/report.py`), so every figure quoted in the customer handover can be traced to a "
        "query. It holds numbers and facts only. `python -m swiftship check CUSTOMER_HANDOVER.md` flags any dollar figure, ID or date "
        "in the handover that is not in the database.",
        "",
        "## Headline",
        "",
        f"- Data as of {show_ts(d['as_of'])}. Orders placed {show_date(window['first_order_date'])} to {show_date(window['last_order_date'])}: "
        f"{window['days']} days, so the totals below are one month of activity.",
        f"- Records matched: {window['orders']} orders, {window['events']} tracking events, {window['invoices']} carrier invoices, {window['claims']} refund claims.",
        f"- Money at risk found in the records: {fmt(cents)} across {total['count']} exceptions.",
        f"- For scale: SwiftShip's own estimate of its monthly loss is {fmt(estimate)} (from the brief). The money at risk found in the "
        f"records is {impact.percent(cents, estimate)}% of that figure. The two are not the same measure: \"at risk\" includes penalties "
        "that can still be avoided and bills that should be held, and it leaves out manual spreadsheet work, which the brief also "
        "names as a cost and which leaves no trace in these three systems.",
        "",
        "## Where the money is",
        "",
        _table(["Exception type", "Exceptions", "$ at risk", "Share", "What this money is"],
               [[t["label"], t["count"], fmt(t["cents"]), impact.percent(t["cents"], cents) + "%", WHAT_THE_MONEY_IS[t["type"]]]
                for t in d["by_type"]], "lrrrl"),
        "",
        "## The fixes, ranked by money",
        "",
    ]
    for fix in d["fixes"]:
        made_of = "; ".join(f"{lower_first(p['label'])} {fmt(p['cents'])} ({p['count']})" for p in fix["parts"])
        parts.append(f"{fix['rank']}. {fix['title']}: {fmt(fix['cents'])}, {plural(fix['count'], 'exception')}, {fix['share']}% of the total. "
                     f"Made up of: {made_of}."
                     + (f" Largest share: {fix['lead_carrier_label']} {fmt(fix['lead_carrier_cents'])} ({fix['lead_carrier_share']}%)." if fix["cents"] else ""))
    parts += [
        "",
        "## Where it concentrates",
        "",
        _table(["Carrier", "Exceptions", "$ at risk", "Share"],
               [[f"{c['label']} ({c['carrier']})", c["count"], fmt(c["cents"]), impact.percent(c["cents"], cents) + "%"] for c in d["by_carrier"]], "lrrr"),
        "",
    ]
    for code, stop in hubs:
        if stop and stop[1] >= 2:
            parts.append(f"- {impact.carrier_label(code)}: {stop[1]} of its {stop[2]} late, overdue or stalled orders stopped at {stop[0]}.")
    for row in surcharge:
        parts.append(f"- {impact.carrier_label(row['carrier'])}: {plural(row['n'], 'invoice')} carry a surcharge that is not in the contract, {fmt(row['cents'])} in total.")
    for row in duplicates:
        parts.append(f"- {impact.carrier_label(row['carrier'])}: {plural(row['n'], 'shipment')} billed twice, {fmt(row['cents'])} in total.")
    parts += [
        "",
        "## SLA",
        "",
        f"- Breach rate: {d['sla']['breached']} of {d['sla']['due']} orders with a known outcome, {d['sla']['rate']}%.",
    ]
    parts += [f"- {r['name']}: {r['breached']} of {r['due']}, {r['rate']}%." for r in d["sla_by_tier"]]
    parts += [f"- {impact.carrier_label(r['name'])}: {r['breached']} of {r['due']}, {r['rate']}%." for r in d["sla_by_carrier"] if r["due"]]
    parts += [
        "- Penalty terms used: " + "; ".join(
            f"{tier} {show_pct(t.percent_per_day)} of order value per day late, capped at {show_pct(t.cap_percent)}" for tier, t in terms.sla.items()) + ".",
        "",
        "## Shipments that need a phone call today",
        "",
        _table(["Exception", "Customer", "Tier", "Carrier", "$ at risk", "What is wrong"],
               [[r["exception_id"], r["customer"], r["tier"], r["carrier"], fmt(r["impact_cents"]), r["headline"]] for r in live], "llllrl"),
        "",
        "## Data quality",
        "",
        f"- Quarantined (unreadable) records: {d['quarantine']['open']}. By system: "
        + ", ".join(f"{source} {count}" for source, count in d["quarantine"]["by_source"].items()) + ".",
        "- By reason: " + ", ".join(f"{code} {count}" for code, count in d["quarantine"]["by_reason"].items()) + ".",
        "- Exact duplicates skipped: " + ", ".join(f"{name} {count}" for name, count in d["duplicates_skipped"].items()) + ".",
        f"- Tracking events that arrived out of order: {d['out_of_order_events']}.",
        f"- Order IDs seen in tracking that are not in the ERP export: {orphan_orders}.",
        f"- Orders with no carrier code in the ERP: {missing_carrier[0]}. Carrier recovered from tracking or invoices for "
        f"{missing_carrier[0] - missing_carrier[1]}; still unknown for {missing_carrier[1]}.",
        "- A quarantined record is in no total until it is fixed and replayed, so the totals can move in either direction as the "
        "quarantine is cleared. Example: correcting the one bad date on ORD-1002 (quarantine record 1) removes an orphan invoice and "
        "reveals a late delivery." if _has_ord_1002_example(conn) else
        "- A quarantined record is in no total until it is fixed and replayed, so the totals can move in either direction as the "
        "quarantine is cleared.",
        "",
        "## What exists today (facts about this build)",
        "",
        "- Reads the three systems from exported files (CSV, JSON, JSON lines). It has no live connection to SwiftShip's ERP, carriers or ledger.",
        "- Loading is safe to repeat; unreadable records are quarantined with the reason and can be corrected and replayed from the dashboard.",
        "- Four exception types with a dollar figure each, recomputed on every run; dashboard with filters and side-by-side records.",
        "- Approve Dispute, Mark Resolved and Escalate are recorded in an audit log. Dispute and customer emails are drafted, not sent.",
        "",
        "## What it assumes, and what only SwiftShip can confirm or provide",
        "",
        f"- Contract terms in `config/contract_terms.json` are sample values: rate card for {len(terms.carriers)} carriers, penalty schedule, "
        f"billing tolerance ({show_pct(terms.tolerance_percent)}, minimum {fmt(terms.tolerance_min_cents)}), exchange rates.",
        "- ERP dates have no timezone and are treated as UTC; slash dates are read day first (03/12/2026 = 3 December).",
        f"- \"Stalled\" means more than {terms.stall_hours} hours without a scan.",
        "- The promised window closes at the end of the promised day in UTC. Customer contracts may say local time instead.",
        "- Carrier liability is not modelled. The SLA figure is what SwiftShip owes its customers; whether a carrier must reimburse "
        "any of it depends on the carrier contracts.",
        "- Needs from SwiftShip IT: a scheduled ERP export or read access, the carriers' webhook feed, the billing ledger export, "
        "and a way to place a payment hold on a disputed invoice.",
        "",
        "## Signals the ops team can watch (they exist in the dashboard today)",
        "",
        f"- Feed health, Live feed tab: hours since each carrier last sent an event. Alert when a carrier is silent for more than {terms.feed_silent_hours} hours.",
    ]
    for feed in d["feed_health"]:
        silent = show_duration(feed["minutes_silent"]) if feed["minutes_silent"] is not None else "never seen"
        parts.append(f"  - {feed['name']}: last event {show_ts(feed['last_event']) if feed['last_event'] else 'none'}, silent {silent}"
                     f"{' (ALERT)' if feed['alert'] else ''}.")
    parts += [
        f"- Quarantine backlog, Quarantine tab: {d['quarantine']['open']} open now. Alert at {d['quarantine']['backlog_limit']} open records.",
        "- A renamed column shows up as many records quarantined for the same \"required column is missing\" reason; the Quarantine tab "
        "offers a one-click rename and replay.",
        "",
        "## Baselines for 30-day KPIs (today's values)",
        "",
        f"- Total at risk per 30 days: {fmt(cents)}.",
    ]
    parts += [f"- {t['label']}: {fmt(t['cents'])} ({t['count']})." for t in d["by_type"]]
    parts += [
        f"- SLA breach rate: {d['sla']['rate']}%.",
        f"- Carrier invoices checked against an ERP order and the contract by this run: {checks['checked']} of {checks['invoices']} loaded. "
        f"The other {checks['unmatched']} name an order that is not in the ERP, so they are held, not checked. "
        f"A further {checks['in_quarantine']} invoice records are unreadable and wait in quarantine.",
        f"- Open quarantined records: {d['quarantine']['open']}.",
        f"- Stalled shipments open: {sum(1 for r in live if r['exception_id'].startswith('STALL'))}.",
        "",
    ]
    return "\n".join(parts)


# ---- writing ---------------------------------------------------------------------

def readme_block(conn) -> str:
    d = collect(conn)
    total = d["total"]
    lines = [
        README_START,
        f"Seed data as of {show_ts(d['as_of'])}: {d['window']['orders']} orders, {d['window']['events']} tracking events, "
        f"{d['window']['invoices']} invoices, {d['window']['claims']} refund claims; {d['quarantine']['open']} records quarantined.",
        "",
        f"**Total at risk: {fmt(total['cents'])} across {total['count']} exceptions.** SLA breach rate {d['sla']['rate']}% "
        f"({d['sla']['breached']} of {d['sla']['due']} orders with a known outcome).",
        "",
        _table(["Exception type", "Exceptions", "$ at risk"], [[t["label"], t["count"], fmt(t["cents"])] for t in d["by_type"]], "lrr"),
        "",
        "Top 3 fixes by money:",
        "",
    ]
    lines += [f"{f['rank']}. {f['title']}: {fmt(f['cents'])} ({plural(f['count'], 'exception')})" for f in d["fixes"][:3]]
    lines += ["", "This block is written by `python -m swiftship run`; the numbers come from the database.", README_END]
    return "\n".join(lines)


def sync_readme(conn, path: Path | None = None) -> bool:
    """Replace the results block in README.md. Returns True if the file changed."""
    path = path or ROOT / "README.md"
    if not path.exists():
        return False
    text = path.read_text(encoding="utf-8")
    if README_START not in text or README_END not in text:
        return False
    start, end = text.index(README_START), text.index(README_END) + len(README_END)
    updated = text[:start] + readme_block(conn) + text[end:]
    if updated != text:
        path.write_text(updated, encoding="utf-8", newline="\n")
        return True
    return False


def build_outputs(conn) -> dict:
    """All output files as {file name: content}."""
    files = {
        "impact_summary.md": impact_summary_md(conn),
        "impact_summary.json": json.dumps(_jsonable(collect(conn)), indent=2, ensure_ascii=False) + "\n",
        "exceptions.csv": exceptions_csv(conn),
        "quarantine.csv": quarantine_csv(conn),
        "root_causes.md": root_causes_md(conn),
        "grounding_report.md": grounding_report_md(conn),
        "handover_facts.md": handover_facts_md(conn),
    }
    for name, email in (("email_carrier_dispute.txt", comms.carrier_dispute_email(conn)),
                        ("email_customer_update.txt", comms.customer_update_email(conn))):
        if email:
            files[name] = email["text"] + "\n"
    return files


def _jsonable(value):
    if isinstance(value, dict):
        return {str(k): _jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(v) for v in value]
    return value


def write_outputs(conn, directory: Path | None = None) -> list:
    directory = Path(directory or OUTPUT_DIR)
    directory.mkdir(parents=True, exist_ok=True)
    written = []
    for name, content in build_outputs(conn).items():
        (directory / name).write_text(content, encoding="utf-8", newline="\n")
        written.append(name)
    return written
