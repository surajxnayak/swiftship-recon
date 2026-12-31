"""SwiftShip dashboard (Streamlit). Run locally with:  streamlit run app.py

One screen for the must-haves:
    KPIs      total $ at risk, SLA breach rate, overcharges found, quarantined records
    Filters   carrier, tier, exception type
    Drill     click any exception to see its ERP, tracking and invoice records side by side

Extra tabs for the stretch items: Quarantine (edit and replay), Live feed (simulate a
dirty feed), Emails and root causes (with the database check), Audit log, Rules.

The app holds no logic of its own. Every number on screen comes from swiftship/impact.py
(SQL over integer cents) and every sentence from swiftship/comms.py. On first start it
builds the SQLite database from data/seed/, so it needs no setup and no API key.
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import altair as alt
import pandas as pd
import streamlit as st

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from swiftship import actions, comms, db, impact, llm, pipeline, simulate  # noqa: E402
from swiftship.config import load_terms  # noqa: E402
from swiftship.dates import show_date, show_duration, show_ts  # noqa: E402
from swiftship.money import fmt, fmt_rate  # noqa: E402
from swiftship.normalize import COLUMN_ALIASES, REQUIRED, map_columns  # noqa: E402
from swiftship.reconcile import CLAIM_WORDS, FIX_OF, FIXES, SUBTYPE_LABEL, TYPE_LABEL, _sorted_events, plural, show_kg, show_pct  # noqa: E402

BAR_COLOR = "#00604a"          # the largest bar only, so "who?" is answered at a glance. Same green as primaryColor in config.toml
BAR_REST = "#a3b5ac"           # every other bar
STATUS_BADGE = {"Open": ("gray", ":material/radio_button_unchecked:"), "Dispute approved": ("blue", ":material/gavel:"),
                "Escalated": ("orange", ":material/priority_high:"), "Resolved": ("green", ":material/check_circle:")}
TIER_OPTIONS = ["Enterprise", "Standard", "Unknown"]
# Only what the theme in config.toml has no option for. The page has one loud thing, the road sign at the top that says where
# the money is going; everything below it is plain text, rules and tables, with a box only around the controls that decide.
STYLE = """<style>
:root {--sign: #00604a; --on-sign: #fff; --rule: #c6d1cb; --edge: #7d8c84; --works: #fff3c4; --works-line: #d9a400;}
[data-testid="stMainBlockContainer"] {max-width: 1440px; margin-inline: auto;}
/* Keyboard users see where they are: a solid ring, white on the sign. */
:is(button, a, summary, [role="tab"]):focus-visible {outline: 3px solid var(--sign) !important; outline-offset: 2px;}
.st-key-sign :focus-visible {outline-color: var(--on-sign) !important;}
[data-testid="stTab"]:focus-visible {outline-offset: -3px;}
[data-testid="stElementToolbar"]:focus-within {opacity: 1;}
.st-key-sign {background: var(--sign); border-radius: 1rem; box-shadow: inset 0 0 0 6px var(--sign), inset 0 0 0 9px var(--on-sign); padding: 2rem 2.25rem 1.75rem; margin-bottom: .5rem;}
.st-key-sign :is(h1, p, dt, dd, [data-testid="stMetricValue"]) {color: var(--on-sign) !important;}
.st-key-sign svg {stroke: var(--on-sign) !important;}
.st-key-sign h1 {padding: 0 0 .75rem; line-height: 1.1; text-wrap: balance;}
.st-key-sign [data-testid="stCaptionContainer"] {opacity: 1;}
.st-key-sign [data-testid="stColumn"]:first-child [data-testid="stVerticalBlock"] {height: 100%; justify-content: space-between;}
/* Every figure on the page reads like a line on a road sign: the name on the left, the amount on the right. */
[data-testid="stMetric"] > div {display: flex; flex-wrap: wrap; align-items: baseline; justify-content: space-between; column-gap: 1rem; width: 100%;}
[data-testid="stMetricValue"] {font-variant-numeric: tabular-nums; line-height: 1.15; padding: 0;}
[data-testid="stMetricLabel"] p {font-size: 1rem; font-weight: 600;}
.st-key-sign [data-testid="stMetricLabel"] p {font-size: 1.375rem; font-weight: 700;}
.st-key-sign [data-testid="stMetricValue"] {font-size: 3.25rem; font-weight: 800; line-height: 1;}
.st-key-sign .ways {margin: 0; padding: .625rem 0 0; border-top: 3px solid var(--on-sign);}
.ways div {display: flex; align-items: baseline; justify-content: space-between; gap: 1rem; padding: .25rem 0; font-size: 1.25rem; font-weight: 600; line-height: 1.3;}
.ways dd {margin: 0; font-weight: 700; font-variant-numeric: tabular-nums;}
[data-testid="stMultiSelect"] [role="group"], [data-testid="stTextInputRootElement"] {border-color: var(--edge);}
:is([data-testid="stMultiSelect"] [role="group"], [data-testid="stTextInputRootElement"]):focus-within {border-color: var(--sign); box-shadow: 0 0 0 2px var(--sign);}
.st-key-filters [data-testid="stWidgetLabel"] > div {flex: none; margin-left: .25rem;}
.st-key-kpis {padding: .5rem 0;}
.st-key-kpis [data-testid="stColumn"] {border-top: 1px solid var(--rule); padding-top: .625rem;}
.st-key-fixes [data-testid="stHorizontalBlock"] {border-top: 1px solid var(--rule); padding-top: .75rem;}
.st-key-fixes [data-testid="stColumn"]:last-child {flex: none; width: auto; min-width: max-content;}
.st-key-fixes [data-testid="stColumn"]:last-child p {text-align: right; font-size: 1.25rem; font-variant-numeric: tabular-nums;}
.st-key-systems [data-testid="stColumn"] + [data-testid="stColumn"] {border-left: 1px solid var(--rule); padding-left: 1rem;}
[data-testid="stTable"] > div {border: 0; border-radius: 0;}
[data-testid="stTable"] :is(th, td) {border-left: 0; border-right: 0; padding-left: 0 !important; padding-right: .75rem;}
[data-testid="stMain"] hr {margin: 1rem 0 0;}
[data-testid="stMarkdownContainer"] p {max-width: 80ch;}
[data-testid="stTable"] p {max-width: none;}
[data-testid="stAlertContainer"]:has([data-testid="stAlertContentInfo"]) {background: #eef3f0;}
[data-testid="stAlertContentInfo"] {color: #35443d !important;}
[class*="st-key-email_"] {max-width: 60rem;}
[class*="st-key-works_"] {background: var(--works); border-color: var(--works-line);}
[data-testid="stTabs"] [role="tablist"] {gap: 1.75rem;}
[data-testid="stTab"] {height: 48px; padding: 0;}
[data-testid="stTab"] p {font-size: 1.0625rem; font-weight: 600;}
[data-testid="stTab"][aria-selected="true"] {box-shadow: inset 0 -4px var(--sign);}
/* An ID such as EVT-000060 stays in one piece. */
@media (min-width: 1201px) {
  .st-key-systems :is(th, td) p {font-size: .8125rem;}
  .st-key-systems :is(th, td) {padding-right: .5rem;}
  .st-key-systems [data-testid="stColumn"]:not(:first-child) td:is(:first-child, :last-child) p {white-space: nowrap;}
}
@media (min-width: 641px) and (max-width: 1400px) {[data-testid="stMainBlockContainer"] {padding-left: 2rem; padding-right: 2rem;}}
@media (max-width: 1100px) {
  [data-testid="stHorizontalBlock"]:has(.st-key-fixes) {flex-wrap: wrap;}
  [data-testid="stHorizontalBlock"]:has(.st-key-fixes) > [data-testid="stColumn"] {min-width: 100%;}
}
/* Below this width the three records no longer fit side by side, so they go one under the other instead of being cut off. */
@media (max-width: 1200px) {
  .st-key-systems [data-testid="stHorizontalBlock"] {flex-direction: column;}
  .st-key-systems [data-testid="stColumn"] {width: 100%; flex: none; border-left: 0 !important; padding-left: 0 !important;}
}
@media (max-width: 640px) {
  .st-key-sign {padding: 1.625rem 1.5rem 1.375rem;}
  .st-key-sign [data-testid="stHorizontalBlock"] {gap: 1.25rem;}
  .st-key-sign h1 {font-size: 1.75rem;}
  .st-key-sign [data-testid="stMetricLabel"] p {font-size: 1.125rem;}
  .st-key-sign [data-testid="stMetricValue"] {font-size: 1.75rem;}
  .ways div {font-size: 1.0625rem;}
  .st-key-kpis [data-testid="stHorizontalBlock"] {gap: 1rem;}
  .st-key-fixes [data-testid="stHorizontalBlock"] {flex-wrap: nowrap;}
  .st-key-fixes [data-testid="stColumn"]:first-child {min-width: 0;}
  [data-testid="stTable"] :is(th, td, p) {padding-right: .25rem; font-size: .8125rem;}
}
</style>"""


def esc(text) -> str:
    """Streamlit renders $...$ as maths. Escape dollar signs in anything shown as Markdown."""
    return str(text).replace("$", "\\$")


def clicked_row(event):
    """The row of the cell the viewer clicked in a table, or None if nothing is selected.

    Tables use single-cell selection so that clicking anywhere on a row picks it.
    """
    selection = event.selection if event is not None else {}
    cells = selection.get("cells") or []
    return int(cells[0][0]) if cells else None


def widths(pinned: bool = False, **pixels) -> dict:
    """Column widths for a table whose last column holds a sentence. Spare width is shared among the columns that are not
    pinned, so pinning the short ones leaves all of it to the sentence (and prints them in grey)."""
    return {name: st.column_config.Column(width=width, pinned=pinned) for name, width in pixels.items()}


def flash(kind: str, text: str) -> None:
    st.session_state.setdefault("flash", []).append((kind, text))


def show_flash() -> None:
    for kind, text in st.session_state.pop("flash", []):
        getattr(st, kind)(esc(text))


def actor() -> str:
    return (st.session_state.get("actor") or "").strip() or "Demo reviewer"


@st.cache_resource(show_spinner="Building the database from the seed files...")
def bootstrap() -> bool:
    """Runs once per server start: create the database and load the seed if it is empty."""
    with db.session() as conn:
        pipeline.ensure_ready(conn)
    return True


def load_llm_settings() -> None:
    """Copy optional LLM settings from Streamlit secrets into the environment (never required)."""
    for name in ("LLM_API_KEY", "LLM_BASE_URL", "LLM_MODEL"):
        if os.environ.get(name):
            continue
        try:
            value = st.secrets.get(name)
        except Exception:      # no secrets file at all: the LLM simply stays off
            value = None
        if value:
            os.environ[name] = str(value)


# ---- header, KPIs, filters -------------------------------------------------------------

def sign(conn, carriers, tiers, types) -> None:
    """The road sign at the top: the total at risk, then the exception types it goes to, largest first."""
    window = impact.data_window(conn)
    left, right = st.columns([5, 6], gap="large")
    with left:
        st.title("SwiftShip: where the money is going")
        st.caption(
            f"Data as of **{show_ts(window['as_of'])}**: {window['orders']} orders placed {show_date(window['first_order_date'])} to "
            f"{show_date(window['last_order_date'])}, {window['events']} tracking events, {window['invoices']} carrier invoices, "
            f"{window['claims']} refund claims."
        )
    with right.container(gap="xsmall"):
        risk = impact.total_at_risk(conn, carriers, tiers, types)
        st.metric("Total $ at risk", fmt(risk["open_cents"]),
                  help="Sum of the dollar impact of every exception that matches the filters and is not marked Resolved. "
                       "Every dollar figure is worked out in SQL over whole cents.")
        resolved = f" Resolved so far: {fmt(risk['resolved_cents'])}." if risk["resolved_cents"] else ""
        st.caption(esc(f"{plural(risk['open_count'], 'open exception')}, by type.{resolved}"))
        # Like the total, the lines leave out exceptions marked Resolved, so they always add up to it.
        lines = sorted((r for r in impact.by_type(conn, carriers, tiers, types, open_only=True) if r["count"]), key=lambda r: -r["cents"])
        if lines:
            st.html("<dl class='ways'>" + "".join(f"<div><dt>{r['label']}</dt><dd>{fmt(r['cents'])}</dd></div>" for r in lines) + "</dl>")


def changed_notice(conn) -> None:
    feeds = int(db.get_meta(conn, "sim_batches", "0"))
    decisions = conn.execute("SELECT COUNT(*) FROM exception_status WHERE status != 'Open'").fetchone()[0]
    fixed = conn.execute("SELECT COUNT(*) FROM quarantine WHERE status != 'open'").fetchone()[0]
    if feeds or decisions or fixed:
        note, button = st.columns([5, 1], vertical_alignment="center")
        note.info(
            f"This demo has been changed since the seed was loaded: {feeds} simulated feed(s), {decisions} decision(s) on "
            f"exceptions, {fixed} quarantined record(s) fixed or dismissed. Figures in the README and handover describe the "
            "untouched seed. Reset to see them again.", icon=":material/info:")
        if button.button("Reset demo data", key="reset_top", width="stretch"):
            actions.reset_demo(conn, actor())
            conn.commit()
            st.session_state.pop("selected_exception", None)
            flash("success", "Demo data reset to the seed. The audit log was kept.")
            st.rerun()


def feed_warnings(conn) -> None:
    """Say so, loudly, when a feed delivered nothing usable: the figures on the page are then missing that feed."""
    for warning in impact.feed_warnings(conn):
        st.warning(esc(f"{warning} The figures on this page are missing this feed. See the Quarantine and Live feed tabs."),
                   icon=":material/report:")


def filters(conn) -> tuple:
    carriers_present = [row[0] for row in conn.execute("SELECT DISTINCT carrier FROM exceptions ORDER BY carrier")]
    types_present = [t for t in impact.TYPE_ORDER]
    c1, c2, c3, c4 = st.container(key="filters").columns(4)
    carriers = c1.multiselect("Carrier", carriers_present, format_func=lambda code: f"{impact.carrier_label(code)} ({code})",
                              placeholder="All carriers", key="f_carrier")
    tiers = c2.multiselect("Customer tier", TIER_OPTIONS, placeholder="All tiers", key="f_tier",
                           help="Unknown = the record points at an order that is not in the ERP export.")
    types = c3.multiselect("Exception type", types_present, format_func=lambda t: TYPE_LABEL[t],
                           placeholder="All exception types", key="f_type")
    c4.text_input("Your name (for the audit log)", value="Demo reviewer", key="actor")
    return carriers or None, tiers or None, types or None


def kpi_row(conn, carriers, tiers, types) -> None:
    k = impact.kpis(conn, carriers, tiers, types)
    sla, over, quarantine = k["sla"], k["overcharges"], k["quarantine"]
    # Some tiles ignore some filters. While such a filter is on, the tile itself says so, not only its tooltip.
    not_type = " The exception type filter does not change this." if types else ""
    not_any = " The filters do not change this." if carriers or tiers or types else ""
    c1, c2, c3 = [column.container(gap="xxsmall") for column in st.container(key="kpis").columns(3, gap="large")]
    with c1:
        st.metric("SLA breach rate", f"{sla['rate']}%",
                  help="Breached orders divided by orders whose outcome is known (delivered, or past the promised window). "
                       "Follows the carrier and tier filters.")
        st.caption(f"{sla['breached']} of {sla['due']} orders with a known outcome.{not_type}")
    with c2:
        st.metric("Overcharges found", fmt(over["cents"]),
                  help="Carrier invoices above the contract rate beyond tolerance, billed twice, or billed for a cancelled order. "
                       "Follows the carrier and tier filters.")
        settled = over["count"] - over["open_count"]
        st.caption((f"{plural(over['count'], 'invoice')} to dispute." if not settled else
                    f"{plural(over['count'], 'invoice')} found, {settled} marked Resolved.") + not_type)
    with c3:
        st.metric("Quarantined records", quarantine["open"],
                  help="Records that could not be read. Each is kept with the exact reason and can be fixed and replayed "
                       "in the Quarantine tab. Not affected by the filters.")
        if quarantine["backlog_alert"]:
            # Not a caption: at a caption's 60% strength the amber falls to 2.8:1.
            st.markdown(f":small[:orange[:material/warning: At or above the alert level of {quarantine['backlog_limit']}.]{not_any}]")
        else:
            names = {"erp": "ERP", "tracking": "tracking", "billing": "billing"}
            waiting = ", ".join(f"{names[key]} {quarantine['by_source'][key]}" for key in names if key in quarantine["by_source"])
            st.caption(f"{waiting or 'None waiting'}.{not_any}")


# ---- charts ----------------------------------------------------------------------------

def ranked_bars(rows: list, name_key: str, heading: str) -> None:
    """Ranked horizontal bars, largest first and in green, the dollar value at the tip of each bar."""
    rows = sorted([r for r in rows if r["count"]], key=lambda r: -r["cents"])
    st.markdown(f"#### {heading}")
    if not rows:
        st.caption("Nothing matches the filters.")
        return
    frame = pd.DataFrame({
        "name": [r[name_key] for r in rows],
        "dollars": [r["cents"] / 100 for r in rows],          # floats only to draw the bar; the label is the exact figure
        "label": [fmt(r["cents"]) for r in rows],
        "count": [r["count"] for r in rows],
        "color": [BAR_COLOR if r["cents"] == rows[0]["cents"] else BAR_REST for r in rows],
    })
    top = max(frame["dollars"].max(), 1)
    base = alt.Chart(frame).encode(
        y=alt.Y("name:N", sort=None, title=None, axis=alt.Axis(labelLimit=200, labelFontSize=14, ticks=False, domain=False, labelPadding=8)),
        x=alt.X("dollars:Q", axis=None, scale=alt.Scale(domain=[0, top * 1.55])),     # no axis: every bar carries its exact figure
        tooltip=[alt.Tooltip("name:N", title=heading.split(" by ")[-1].capitalize()),
                 alt.Tooltip("label:N", title="$ at risk"), alt.Tooltip("count:Q", title="Exceptions")],
    )
    bars = base.mark_bar(size=28, cornerRadiusEnd=4).encode(color=alt.Color("color:N", scale=None))
    tips = base.mark_text(align="left", dx=6, fontSize=14, fontWeight=600).encode(text="label:N")
    st.altair_chart((bars + tips).properties(height=48 * len(frame) + 10), width="stretch")


def fixes_and_carriers(conn, carriers, tiers, types) -> None:
    # Like the total on the sign, both sides leave out exceptions marked Resolved.
    by_type = impact.by_type(conn, carriers, tiers, types, open_only=True)
    by_carrier = impact.by_carrier(conn, carriers, tiers, types, open_only=True)
    fixes = impact.top_fixes(conn, 3, carriers, tiers, types, open_only=True)
    left, right = st.columns([7, 5], gap="large")
    with left.container(key="fixes"):
        st.markdown("#### What to do first" + (": the 3 fixes worth the most money" if len(fixes) == 3 else ""))
        for fix in fixes:
            what, worth = st.columns([4, 1])
            with what.container(gap="xxsmall"):
                st.markdown(f"**{fix['rank']}. {fix['title']}**")
                st.caption(esc(f"{plural(fix['count'], 'exception')}, {fix['share']}% of the money shown.  \n"
                               f"Largest share: {fix['lead_carrier_label']}, {fmt(fix['lead_carrier_cents'])}."))
            worth.markdown(f"**{esc(fmt(fix['cents']))}**")
        if not fixes:
            st.caption("Nothing matches the filters.")
    with right:
        ranked_bars(by_carrier, "label", "$ at risk by carrier")
    with st.expander("Show these numbers as a table"):
        a, b = st.columns(2)
        a.dataframe(pd.DataFrame([{"Exception type": r["label"], "Exceptions": r["count"], "$ at risk": r["cents"] / 100}
                                  for r in by_type]),
                    hide_index=True, column_config={"$ at risk": st.column_config.NumberColumn(format="dollar")})
        b.dataframe(pd.DataFrame([{"Carrier": f"{r['label']} ({r['carrier']})", "Exceptions": r["count"], "$ at risk": r["cents"] / 100}
                                  for r in by_carrier]),
                    hide_index=True, column_config={"$ at risk": st.column_config.NumberColumn(format="dollar")})
        st.caption("Exceptions marked Resolved are left out here, as they are from the total above.")


# ---- the exception list and the side-by-side view ------------------------------------------

def exception_table(conn, carriers, tiers, types):
    rows = impact.exceptions(conn, carriers, tiers, types)
    st.markdown(f"#### Exceptions ({len(rows)})")
    st.caption("Click a row to see the ERP, tracking and billing records side by side.")
    if not rows:
        st.info("No exceptions match these filters.")
        return None
    frame = pd.DataFrame([{
        "Exception": r["exception_id"], "$ at risk": r["impact_cents"] / 100, "Type": TYPE_LABEL[r["type"]],
        "Carrier": r["carrier"], "Tier": r["tier"], "Status": r["status"], "What is wrong": r["headline"],
    } for r in rows])
    visible = [r["exception_id"] for r in rows]
    key = f"exceptions_{abs(hash(tuple(visible)))}"
    event = st.dataframe(
        frame, hide_index=True, height=336, on_select="rerun", selection_mode="single-cell", key=key,
        column_config=widths(Exception=146, Type=124, Carrier=82, Tier=78, Status=122, **{"What is wrong": 557})
        | {"$ at risk": st.column_config.NumberColumn(format="dollar", width=80)},
    )
    chosen = clicked_row(event)
    if chosen is not None and chosen < len(visible):
        st.session_state["selected_exception"] = visible[chosen]
    current = st.session_state.get("selected_exception")
    if current not in visible:
        current = visible[0]
        st.caption("Showing the largest exception. Click any row above to switch.")
    return current


def erp_panel(conn, order_id: str) -> None:
    st.markdown("##### ERP order")
    order = conn.execute("SELECT * FROM orders WHERE order_id = ?", (order_id,)).fetchone()
    if order is None:
        st.warning(f"No valid ERP order with ID {order_id}.", icon=":material/link_off:")
        waiting = [q for q in conn.execute("SELECT * FROM quarantine WHERE kind = 'orders' AND status = 'open'")
                   if order_id.lower() in q["raw_text"].lower().replace(" ", "")]
        for q in waiting:
            st.caption(esc(f"An ERP row for this ID is in quarantine (record #{q['quarantine_id']}): {q['reason']}"))
            st.code(_pretty(q["raw_text"]), language="json", wrap_lines=True)
        return
    source = {"erp": "from the ERP", "tracking": "ERP was blank: taken from tracking", "invoice": "ERP was blank: taken from the invoice",
              None: "ERP was blank and nothing else names one"}[order["carrier_source"]]
    fields = [
        ("Order", order["order_id"]), ("Customer", order["customer"]), ("Tier", order["tier"]), ("ERP status", order["status"]),
        ("Carrier", f"{order['carrier'] or 'Unknown'} ({source})"), ("Order date", show_date(order["order_date"])),
        ("Promised by end of", show_date(order["promised_date"])), ("Order value", fmt(order["order_value_cents"])),
        ("Weight", show_kg(order["weight_g"])), ("Source", f"{order['source_file']}, row {order['source_row']}"),
    ]
    st.table(pd.DataFrame(fields, columns=["Field", "Value"]), hide_index=True)
    with st.expander("Record exactly as received"):
        st.code(_pretty(order["raw_json"]), language="json", wrap_lines=True)


def tracking_panel(conn, order_id: str) -> None:
    st.markdown("##### Carrier tracking")
    events = _sorted_events(conn.execute("SELECT * FROM tracking_events WHERE order_id = ?", (order_id,)).fetchall())
    if not events:
        st.caption("No tracking events for this order.")
        return
    st.table(pd.DataFrame([{
        "Happened (UTC)": show_ts(e["event_time"]).replace(" UTC", ""), "Status": e["status"], "Location": e["location"] or "",
        "Arrived": f"#{e['arrival_no']}", "Event": e["event_id"],
    } for e in events]), hide_index=True)
    arrivals = [e["arrival_no"] for e in events]
    if arrivals != sorted(arrivals):
        st.caption(":material/swap_vert: These scans did not arrive in the order they happened. They are shown in the order "
                   "they happened; the Arrived column is the order received.")
    facts = conn.execute("SELECT * FROM order_facts WHERE order_id = ?", (order_id,)).fetchone()
    if facts and facts["minutes_since_scan"] is not None:
        st.caption(f"No scan for {show_duration(facts['minutes_since_scan'])} as of the data snapshot.")
    with st.expander("Events exactly as received"):
        st.code("\n".join(e["raw_json"] for e in sorted(events, key=lambda e: e["arrival_no"])), language="json", wrap_lines=True)


def billing_panel(conn, order_id: str) -> None:
    st.markdown("##### Billing ledger")
    terms = load_terms()
    order = conn.execute("SELECT * FROM orders WHERE order_id = ?", (order_id,)).fetchone()
    invoices = conn.execute("SELECT * FROM invoices WHERE order_id = ? ORDER BY invoice_date, invoice_id", (order_id,)).fetchall()
    claims = conn.execute("SELECT * FROM refund_claims WHERE order_id = ? ORDER BY claim_id", (order_id,)).fetchall()
    if not invoices and not claims:
        st.caption("No invoices or refund claims for this order.")
        return
    if invoices:
        table = []
        for inv in invoices:
            contracted = terms.contracted_cents(inv["carrier"], order["weight_g"]) if order else None
            table.append({
                "Invoice": inv["invoice_id"], "Dated": show_date(inv["invoice_date"]), "As billed": _as_billed(inv),
                "In USD": fmt(inv["amount_usd_cents"]), "Contract": fmt(contracted) if contracted is not None else "no order",
                "Difference": fmt(inv["amount_usd_cents"] - contracted) if contracted is not None else "",
            })
        st.table(pd.DataFrame(table), hide_index=True)
        if order:
            carrier = terms.carriers[invoices[0]["carrier"]]
            st.caption(esc(f"Contract rate for {carrier.name}: {fmt(carrier.base_cents)} base + {fmt_rate(carrier.per_kg_usd)} per kg."))
    if claims:
        st.table(pd.DataFrame([{"Refund claim": c["claim_id"], "Filed": show_date(c["claim_date"]),
                                "Amount": fmt(c["amount_usd_cents"]), "Reason": CLAIM_WORDS[c["reason"]]} for c in claims]),
                 hide_index=True)
    with st.expander("Ledger rows exactly as received"):
        st.code("\n".join([i["raw_json"] for i in invoices] + [c["raw_json"] for c in claims]), language="json", wrap_lines=True)


def _as_billed(inv) -> str:
    """The amount exactly as the carrier wrote it, with the currency added only if the text does not already show it."""
    written = str(inv["amount_original"])
    shows_currency = any(symbol in written for symbol in "$€£₹") or any(ch.isalpha() for ch in written)
    return written if shows_currency else f"{written} {inv['currency']}"


def _pretty(text: str) -> str:
    try:
        return json.dumps(json.loads(text), indent=2, ensure_ascii=False)
    except (ValueError, TypeError):
        return text


def exception_detail(conn, exception_id: str) -> None:
    exc = impact.get_exception(conn, exception_id)
    order_id = exc["order_id"] or exc["subject_id"]
    st.divider()
    top, money = st.columns([4, 1], vertical_alignment="center")
    with top:
        st.subheader(exception_id)
        st.markdown(f"**{esc(exc['headline'])}.**")
        color, icon = STATUS_BADGE[exc["status"]]
        st.markdown(
            f":gray-badge[{TYPE_LABEL[exc['type']]}] :gray-badge[{SUBTYPE_LABEL[exc['subtype']]}] "
            f":gray-badge[{impact.carrier_label(exc['carrier'])}] :gray-badge[Tier: {exc['tier']}] "
            f":{color}-badge[{icon} {exc['status']}]"
        )
    with money:
        st.metric("$ at risk", fmt(exc["impact_cents"]))

    st.markdown("#### How the dollar figure is worked out")
    st.markdown(esc(exc["calculation"]))

    st.markdown("#### The three systems, side by side")
    erp, tracking, billing = st.container(key="systems").columns([0.75, 1.6, 1.3])
    with erp:
        erp_panel(conn, order_id)
    with tracking:
        tracking_panel(conn, order_id)
    with billing:
        billing_panel(conn, order_id)

    left, right = st.columns([3, 2], gap="large")
    with left:
        st.markdown("#### Diagnosis")
        piece = comms.diagnosis(conn, exception_id)
        for label, body in piece["sections"]:
            if label != "What it costs":                     # shown above as "How the dollar figure is worked out"
                st.markdown(f"**{label}.** {esc(body)}")
        verdict = comms.check(conn, piece)
        st.caption(f":material/verified: Checked against the database: {verdict.summary()}")
        llm_panel(conn, exception_id)
    with right:
        action_panel(conn, exc)


def llm_panel(conn, exception_id: str) -> None:
    with st.expander("Rewrite this diagnosis with an LLM (optional)"):
        cfg = llm.llm_config()
        if cfg:
            st.caption(f"LLM configured: model '{cfg['model']}'. Its answer is used only if every ID, date, dollar figure and "
                       "number in it is the same as in the checked diagnosis above, in the same order. It may change the words, "
                       "not the facts. Otherwise the template is kept.")
        else:
            st.caption("No LLM key is set on this deployment, so pressing the button shows the fallback: the checked template. "
                       "Nothing on this dashboard needs an LLM.")
        fail = st.toggle("Simulate an API failure", key=f"llm_fail_{exception_id}", disabled=cfg is None)
        if st.button("Write with LLM", key=f"llm_go_{exception_id}"):
            result = llm.write_diagnosis(conn, exception_id, use_llm=True, simulate_failure=fail)
            st.session_state[f"llm_result_{exception_id}"] = {
                "source": result["source"], "model": result["model"], "text": result["text"], "reason": result["fallback_reason"],
                "check": result["check"].summary(), "rejected": result["rejected_text"],
                "rejected_problems": [str(p) for p in result["rejected_check"].problems] if result["rejected_check"] else [],
            }
        result = st.session_state.get(f"llm_result_{exception_id}")
        if result:
            if result["source"] == "llm":
                st.success(f"Written by the LLM ({result['model']}) and accepted. {result['check']}", icon=":material/smart_toy:")
            else:
                st.warning(esc(f"Template used. {result['reason']}"), icon=":material/article:")
            st.markdown(esc(result["text"]).replace("\n", "  \n"))
            if result["rejected"]:
                st.markdown("*What the LLM wrote, and why it was rejected:*")
                st.markdown(esc(result["rejected"]))
                for problem in result["rejected_problems"]:
                    st.caption(esc(f"- {problem}"))


def action_panel(conn, exc) -> None:
    exception_id = exc["exception_id"]
    with st.container(border=True, key="decide"):
        st.markdown("#### Decide")
        note = st.text_input("Note (optional, saved to the audit log)", key=f"note_{exception_id}")
        buttons = st.container(horizontal=True, gap="xsmall")      # wraps when it is short of room, so no label is ever cut
        choices = [("approve_dispute", "Approve Dispute", ":material/gavel:"), ("mark_resolved", "Mark Resolved", ":material/check_circle:"),
                   ("escalate", "Escalate", ":material/priority_high:")]
        for action, label, icon in choices:
            already = exc["status"] == actions.ACTIONS[action][1]
            if buttons.button(label, key=f"{action}_{exception_id}", icon=icon, disabled=already):
                status = actions.act_on_exception(conn, exception_id, action, actor(), note)
                conn.commit()
                flash("success", f"{exception_id} is now '{status}'. Saved to the audit log.")
                st.rerun()
        if exc["status"] != "Open":
            if st.button("Reopen", key=f"reopen_{exception_id}", icon=":material/undo:"):
                actions.act_on_exception(conn, exception_id, "reopen", actor(), note)
                conn.commit()
                flash("success", f"{exception_id} reopened. Saved to the audit log.")
                st.rerun()
        history = conn.execute(
            "SELECT * FROM audit_log WHERE target_type = 'exception' AND target_id = ? ORDER BY audit_id DESC LIMIT 5", (exception_id,)
        ).fetchall()
        if history:
            st.caption("Recent decisions on this exception")
            for row in history:
                st.caption(esc(f"{show_ts(row['at'])}: {actions.ACTIONS[row['action']][0]} by {row['actor']}"
                               + (f" ({row['note']})" if row["note"] else "")))
        else:
            st.caption("No decision recorded yet.")


def exceptions_tab(conn, carriers, tiers, types) -> None:
    fixes_and_carriers(conn, carriers, tiers, types)
    selected = exception_table(conn, carriers, tiers, types)
    if selected:
        exception_detail(conn, selected)


# ---- quarantine ------------------------------------------------------------------------------

def quarantine_tab(conn) -> None:
    stats = impact.quarantine_stats(conn)
    st.markdown(
        "Records that could not be read are parked here with the exact reason. Nothing is dropped. "
        "Fix a record and replay it: it goes back through the same pipeline as any other record, and everything is reconciled again."
    )
    if stats["backlog_alert"]:
        st.warning(f"{stats['open']} records are waiting. That is at or above the alert level of {stats['backlog_limit']}: "
                   "many records failing for the same reason usually means a feed changed its format.", icon=":material/warning:")

    for (kind, name), ids in actions.unrecognised_fields(conn).items():
        sample = json.loads(conn.execute("SELECT raw_text FROM quarantine WHERE quarantine_id = ?", (ids[0],)).fetchone()[0])
        mapped, _ = map_columns(kind, sample)
        missing = [field for field in REQUIRED[kind] if field not in mapped] or list(COLUMN_ALIASES[kind])
        with st.container(border=True, key=f"works_{kind}_{name}"):
            st.markdown(f":material/build: **{len(ids)} records have a column called `{name}` that the pipeline does not recognise**, "
                        f"and are missing `{'`, `'.join(missing)}`. If the feed renamed the column, map it back and replay them in one go.")
            a, b = st.columns([2, 3], vertical_alignment="bottom")
            target = a.selectbox(f"`{name}` is really", missing, key=f"map_{kind}_{name}")
            if b.button(f"Map '{name}' to '{target}' and replay {len(ids)} records", key=f"mapgo_{kind}_{name}", type="primary"):
                outcome = actions.rename_and_replay(conn, ids, name, target, actor())
                conn.commit()
                flash("success", f"{len(outcome['loaded'])} records loaded after mapping '{name}' to '{target}'."
                      + (f" {len(outcome['failed'])} still cannot be loaded: {outcome['failed'][0][1]}" if outcome["failed"] else ""))
                st.rerun()

    rows = conn.execute("SELECT * FROM quarantine WHERE status = 'open' ORDER BY quarantine_id").fetchall()
    st.markdown(f"#### Waiting ({len(rows)})")
    st.caption("Click a row to fix it.")
    if rows:
        frame = pd.DataFrame([{"#": r["quarantine_id"], "System": r["source"], "File": r["source_file"], "Row": r["source_row"],
                               "Exact reason": r["reason"]} for r in rows])
        ids = [r["quarantine_id"] for r in rows]
        key = f"quarantine_{abs(hash(tuple(ids)))}"
        event = st.dataframe(frame, hide_index=True, height=300, on_select="rerun", selection_mode="single-cell", key=key,
                             column_config=widths(pinned=True, **{"#": 50, "System": 66, "File": 202, "Row": 50}))
        chosen = clicked_row(event)
        if chosen is not None and chosen < len(ids):
            st.session_state["selected_quarantine"] = ids[chosen]
        current = st.session_state.get("selected_quarantine")
        if current not in ids:
            current = ids[0]
        quarantine_editor(conn, next(r for r in rows if r["quarantine_id"] == current))
    else:
        st.success("Nothing is waiting in quarantine.")

    closed = conn.execute("SELECT * FROM quarantine WHERE status != 'open' ORDER BY resolved_at DESC").fetchall()
    with st.expander(f"Closed records ({len(closed)})"):
        if closed:
            st.dataframe(pd.DataFrame([{"#": r["quarantine_id"], "System": r["source"], "Outcome": r["status"], "By": r["resolved_by"],
                                        "When (UTC)": show_ts(r["resolved_at"]).replace(" UTC", ""), "Result": r["resolution_note"],
                                        "Original reason": r["reason"]} for r in closed]), hide_index=True)
        else:
            st.caption("None yet.")


def quarantine_editor(conn, row) -> None:
    qid = row["quarantine_id"]
    with st.container():
        st.markdown(f"**Record #{qid}** from `{row['source_file']}`, row {row['source_row']} ({row['source']})")
        st.error(esc(row["reason"]), icon=":material/report:")
        edited = st.text_area("Edit the record, then replay it", value=_pretty(row["raw_text"]), height=260, key=f"edit_{qid}")
        a, b, c = st.columns([1.2, 2.2, 1], vertical_alignment="bottom")
        if a.button("Replay into the pipeline", key=f"replay_{qid}", type="primary", icon=":material/replay:"):
            result = actions.replay_quarantine(conn, qid, edited, actor())
            conn.commit()
            if result["ok"]:
                flash("success", f"Record #{qid}: {result['message']} Everything was reconciled again.")
                st.rerun()
            st.error(esc(result["message"]), icon=":material/block:")
        reason = b.text_input("Reason for dismissing (required)", key=f"why_{qid}", placeholder="e.g. duplicate of a corrected invoice")
        if c.button("Dismiss", key=f"dismiss_{qid}", icon=":material/delete:"):
            result = actions.dismiss_quarantine(conn, qid, actor(), reason)
            conn.commit()
            if result["ok"]:
                flash("success", result["message"] + " It stays on file under Closed records.")
                st.rerun()
            st.error(result["message"])
        if actions.is_conflict(row):
            st.info("This record has the same ID as one that is already loaded, with different values. The pipeline keeps the "
                    "first version and never picks a winner by itself, so Replay cannot load it. If this is the correct "
                    "version (a corrected invoice, an amended order), use it instead: the version it replaces is written to "
                    "the audit log. If the loaded version is right, dismiss this record with a reason.", icon=":material/compare_arrows:")
            if st.button("Use this version instead", key=f"replace_{qid}", icon=":material/swap_horiz:"):
                result = actions.use_this_version(conn, qid, edited, actor())
                conn.commit()
                if result["ok"]:
                    flash("success", f"Record #{qid}: {result['message']} Everything was reconciled again.")
                    st.rerun()
                st.error(esc(result["message"]), icon=":material/block:")


# ---- live feed ---------------------------------------------------------------------------------

def live_feed_tab(conn) -> None:
    terms = load_terms()
    st.markdown("#### Carrier feed health")
    health = impact.feed_health(conn)
    st.dataframe(pd.DataFrame([{
        "Carrier": f"{h['name']} ({h['carrier']})",
        "Last event (UTC)": show_ts(h["last_event"]).replace(" UTC", "") if h["last_event"] else "never",
        "Silent for": show_duration(h["minutes_silent"]) if h["minutes_silent"] is not None else "",
        "Events on file": h["events"],
        "Status": "ALERT: feed may be down" if h["alert"] else "OK",
    } for h in health]), hide_index=True)
    st.caption(f"A carrier is flagged when it has sent nothing for more than {terms.feed_silent_hours} hours at the data snapshot. "
               "One silent shipment is a stalled shipment; a silent carrier is a feed problem.")

    st.markdown("#### Push new data in")
    a, b, c = st.columns(3)
    with a:
        if st.button("Simulate dirty feed", type="primary", icon=":material/bolt:", width="stretch"):
            result = simulate.push_dirty_feed(conn, actor())
            conn.commit()
            flash("success", f"{result['batch']} pushed: {result['counts']['seen']} messy records, six hours later. "
                             "See below for what happened to each one.")
            st.rerun()
        st.caption(f"Six more hours of traffic: an ERP batch whose '{simulate.RENAMED_COLUMN['was']}' column has been renamed to "
                   f"'{simulate.RENAMED_COLUMN['now']}', duplicate and out-of-order webhooks, an orphan, unreadable records, "
                   "an overcharge and a double bill.")
    with b:
        if st.button("Send the seed batch again", icon=":material/content_copy:", width="stretch"):
            summaries = simulate.resend_seed(conn, actor())
            conn.commit()
            flash("success", f"Seed batch loaded again: {sum(s['seen'] for s in summaries)} records seen, "
                             f"{sum(s['inserted'] for s in summaries)} inserted, {sum(s['quarantined'] for s in summaries)} newly quarantined. "
                             "Nothing was duplicated.")
            st.rerun()
        st.caption("Proves the load is safe to repeat: every record is recognised and skipped.")
    with c:
        if st.button("Reset demo data", key="reset_feed", icon=":material/restart_alt:", width="stretch"):
            actions.reset_demo(conn, actor())
            conn.commit()
            st.session_state.pop("selected_exception", None)
            flash("success", "Demo data reset to the seed. The audit log was kept.")
            st.rerun()
        st.caption("Back to the untouched seed. Decisions and fixes are undone; the audit log is kept.")

    last = simulate.last_feed(conn)
    if last:
        st.markdown(f"#### Last simulated feed: {last['batch']}")
        delta = last["total_after_cents"] - last["total_before_cents"]
        st.markdown(esc(
            f"Clock moved from {show_ts(last['as_of_before'])} to {show_ts(last['as_of_after'])}. "
            f"{last['counts']['seen']} records: {last['counts']['inserted']} loaded, {last['counts']['duplicate']} exact duplicate(s) skipped, "
            f"{last['counts']['quarantined']} quarantined. Total at risk went from {fmt(last['total_before_cents'])} to "
            f"{fmt(last['total_after_cents'])} ({'+' if delta >= 0 else '-'}{fmt(abs(delta))})."))
        for note in last["notes"]:
            st.caption(esc(f"- {note}"))
        left, right = st.container(), st.container()      # one under the other: side by side, both cut off their reasons
        with left:
            st.caption("What happened to each record")
            st.dataframe(pd.DataFrame([{"System": r["system"], "Record": r["record"], "Result": r["result"], "Reason": r["reason"]}
                                       for r in last["records"]]), hide_index=True, height=320)
        with right:
            st.caption("What changed in the exceptions")
            if last["changes"]:
                st.dataframe(pd.DataFrame([{"Change": c["change"], "Exception": c["exception_id"], "$ change": c["cents"] / 100,
                                            "What": c["headline"]} for c in last["changes"]]), hide_index=True, height=320,
                             column_config={"$ change": st.column_config.NumberColumn(format="dollar")})
            else:
                st.caption("No exception changed.")

    st.markdown("#### Load history")
    runs = impact.load_history(conn, 40)
    st.dataframe(pd.DataFrame([{
        "Loaded (UTC)": show_ts(r["loaded_at"]).replace(" UTC", ""), "Batch": r["batch"], "File": r["file_name"], "Records": r["seen"],
        "Inserted": r["inserted"], "Duplicates skipped": r["duplicates"], "Quarantined": r["quarantined"],
        "Already in quarantine": r["already_quarantined"],
    } for r in runs]), hide_index=True, height=250)


# ---- emails and root causes ------------------------------------------------------------------------

def comms_tab(conn) -> None:
    st.markdown("#### Root cause: the top 3 exceptions by dollar impact")
    for rank, exc in enumerate(comms.top_exceptions(conn, 3), start=1):
        piece = comms.diagnosis(conn, exc["exception_id"])
        with st.expander(esc(f"{rank}. {piece['title']}"), expanded=rank == 1):
            for label, body in piece["sections"]:
                st.markdown(f"**{label}.** {esc(body)}")
            st.caption(f":material/verified: {comms.check(conn, piece).summary()}")

    st.markdown("#### Ready-to-send emails")
    st.caption("Drafted from the database, not sent. The box under each email runs the code check on whatever text is in it: "
               "change any ID, dollar figure, date or number and click outside the box to see the check catch it. "
               "Wording can be changed freely; the check cannot judge wording, so a person still reads an email before it goes.")
    for title, email in (("Carrier dispute notice", comms.carrier_dispute_email(conn)),
                         ("Customer update", comms.customer_update_email(conn))):
        with st.container(key=f"email_{title}"):
            st.markdown(f"##### {title}")
            if email is None:
                st.caption("Nothing to send: no open exception of this kind.")
                continue
            text = st.text_area(title, value=email["text"], height=420, label_visibility="collapsed",
                                key=f"email_{email['kind']}_{abs(hash(email['text']))}")
            verdict = comms.check_edit(conn, email, text)
            if verdict.ok:
                st.success(verdict.summary(), icon=":material/verified:")
            else:
                st.error(verdict.summary(), icon=":material/error:")
                for problem in verdict.problems[:8]:
                    st.caption(esc(f"- {problem}"))
            st.download_button("Download as text", data=text, file_name=f"email_{email['kind']}.txt", mime="text/plain",
                               key=f"dl_{email['kind']}")


# ---- audit log and rules ---------------------------------------------------------------------------

def audit_tab(conn) -> None:
    rows = actions.audit_rows(conn)
    st.markdown("Every decision and every change made through this dashboard, newest first. The log is append-only: "
                "nothing edits or deletes it, not even a demo reset.")
    if not rows:
        st.info("Nothing recorded yet. Approve, resolve or escalate an exception, fix a quarantined record, or push a feed.")
        return
    frame = pd.DataFrame([{"When (UTC)": show_ts(r["at"]).replace(" UTC", ""), "Who": r["actor"], "Action": r["action"].replace("_", " "),
                           "On": f"{r['target_type']} {r['target_id']}", "Note": r["note"] or "", "Details": r["details_json"] or ""}
                          for r in rows])
    st.dataframe(frame, hide_index=True, height=420, column_config={"Details": st.column_config.TextColumn(width="large")})
    st.download_button("Download the audit log (CSV)", data=frame.to_csv(index=False), file_name="swiftship_audit_log.csv", mime="text/csv")


def rules_tab() -> None:
    terms = load_terms()
    st.markdown("#### The fixed rules")
    st.caption("All read from `config/contract_terms.json`. These are sample contract terms for the assignment.")
    st.table(pd.DataFrame([
        {"Exception": "SLA breach", "Raised when": "Delivered after the end of the promised day (UTC), or past it and still not delivered.",
         "Dollar figure": "Per-day penalty x days late x order value, up to the tier's cap."},
        {"Exception": "Billing overcharge", "Raised when": "Invoice above the contract rate beyond tolerance, a second invoice for the same order, "
                                                           "or any invoice on a cancelled order.",
         "Dollar figure": "Amount above contract; or the whole invoice for a duplicate or cancelled order."},
        {"Exception": "Stalled shipment", "Raised when": f"Scanned at least once, not delivered, and silent for more than {terms.stall_hours} hours.",
         "Dollar figure": "Penalty cap minus whatever the SLA breach already counts: the part still avoidable."},
        {"Exception": "Orphan or conflict", "Raised when": "A tracking, invoice or claim record with no valid ERP order; an order cancelled in the ERP "
                                                           "but moved by the carrier; a scan after delivery; a lateness claim on an on-time order.",
         "Dollar figure": "The whole invoice or claim (hold it). Scans and status conflicts carry $0: their money sits on the linked exception."},
    ]), hide_index=True)
    a, b = st.columns(2)
    with a:
        st.markdown("#### Late-delivery penalty by tier")
        st.dataframe(pd.DataFrame([{"Tier": tier, "Per day late": show_pct(t.percent_per_day), "Cap": show_pct(t.cap_percent)}
                                   for tier, t in terms.sla.items()]), hide_index=True)
        st.markdown("#### Billing tolerance and currency")
        st.caption(esc(f"An invoice may sit up to {show_pct(terms.tolerance_percent)} above contract (minimum {fmt(terms.tolerance_min_cents)}) "
                       f"before it is raised. Contract exchange rates to USD: "
                       + ", ".join(f"{code} {rate}" for code, rate in terms.fx.items() if code != "USD") + "."))
    with b:
        st.markdown("#### Carrier rate card")
        st.dataframe(pd.DataFrame([{"Carrier": f"{c.name} ({c.code})", "Base fee": fmt(c.base_cents), "Per kg": fmt_rate(c.per_kg_usd)}
                                   for c in terms.carriers.values()]), hide_index=True)
    st.markdown("#### Which fix each rule belongs to")
    st.table(pd.DataFrame([{"Fix": title, "Covers": ", ".join(SUBTYPE_LABEL[rule] for rule, fix in FIX_OF.items() if fix == code)}
                           for code, title in FIXES.items()]), hide_index=True)
    st.caption("Each exception belongs to exactly one fix, so the fixes add up to the total.")


# ---- page ------------------------------------------------------------------------------------------

def main() -> None:
    st.set_page_config(page_title="SwiftShip: where the money is going", layout="wide")
    st.html(STYLE)
    load_llm_settings()
    bootstrap()
    conn = db.connect()
    try:
        pipeline.ensure_ready(conn)        # also covers a database that was wiped while the server kept running
        conn.commit()
        top = st.container(key="sign")     # drawn first, filled once the filters are known
        # The messages that come and go sit in one box that is always there. Drawn loose, each one moved everything below it
        # to a new place, and the browser rebuilt the page: a click made at that moment was lost and the page jumped to the top.
        with st.container():
            changed_notice(conn)
            show_flash()
            feed_warnings(conn)
        carriers, tiers, types = filters(conn)
        with top:
            sign(conn, carriers, tiers, types)
        kpi_row(conn, carriers, tiers, types)
        # Tab names never change (a changing label would bounce the viewer back to the first tab after an action).
        tabs = st.tabs(["Exceptions", "Quarantine", "Live feed", "Emails and root causes", "Audit log", "Rules"], key="main_tabs")
        with tabs[0]:
            exceptions_tab(conn, carriers, tiers, types)
        with tabs[1]:
            quarantine_tab(conn)
        with tabs[2]:
            live_feed_tab(conn)
        with tabs[3]:
            comms_tab(conn)
        with tabs[4]:
            audit_tab(conn)
        with tabs[5]:
            rules_tab()
        conn.commit()
    finally:
        conn.close()


main()
