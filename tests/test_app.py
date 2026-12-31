"""The dashboard, driven headlessly with Streamlit's own test harness.

Each test gets its own empty database file; the app builds it from the seed on first run,
exactly as it does on a fresh deployment.
"""
import json
import sqlite3
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

APP = str(Path(__file__).resolve().parent.parent / "app.py")


@pytest.fixture()
def app(tmp_path, monkeypatch):
    monkeypatch.setenv("SWIFTSHIP_DB", str(tmp_path / "dashboard.db"))
    monkeypatch.delenv("LLM_API_KEY", raising=False)
    at = AppTest.from_file(APP, default_timeout=120)
    at.run()
    assert not at.exception, [str(e.value) for e in at.exception]
    at.db_path = str(tmp_path / "dashboard.db")
    return at


def tiles(at) -> dict:
    return {m.label: m.value for m in at.metric}


def query(at, sql, *params):
    conn = sqlite3.connect(at.db_path)
    try:
        return conn.execute(sql, params).fetchall()
    finally:
        conn.close()


def test_first_load_builds_the_database_and_shows_the_four_kpis(app):
    shown = tiles(app)
    assert shown["Total $ at risk"] == "$16,724.61"
    assert shown["SLA breach rate"] == "33.3%"
    assert shown["Overcharges found"] == "$3,753.11"
    assert shown["Quarantined records"] == "21"
    assert [t.label for t in app.tabs] == ["Exceptions", "Quarantine", "Live feed", "Emails and root causes", "Audit log", "Rules"]
    assert shown["$ at risk"] == "$2,250.00"                       # the largest exception is opened by default
    assert any(s.value == "SLA-ORD-1017" for s in app.subheader)
    text = " ".join(m.value for m in app.markdown)
    assert "ERP order" in text and "Carrier tracking" in text and "Billing ledger" in text


def test_filters_by_carrier_tier_and_exception_type(app):
    app.multiselect(key="f_carrier").set_value(["RDR"]).run()
    shown = tiles(app)
    assert (shown["Total $ at risk"], shown["SLA breach rate"], shown["Overcharges found"]) == ("$8,463.50", "72.7%", "$320.00")
    app.multiselect(key="f_tier").set_value(["Enterprise"]).run()
    assert tiles(app)["Total $ at risk"] == "$7,312.50"            # RedRock + Enterprise: SLA $5,502.50 + stalled $1,810.00
    app.multiselect(key="f_type").set_value(["STALLED_SHIPMENT"]).run()
    assert tiles(app)["Total $ at risk"] == "$1,810.00"            # RedRock + Enterprise + stalled
    assert tiles(app)["$ at risk"] == "$1,400.00"                  # the detail panel follows the filtered list
    app.multiselect(key="f_carrier").set_value(["BLX"]).run()
    assert tiles(app)["Total $ at risk"] == "$0.00" and not app.exception


def test_clicking_an_exception_shows_the_three_systems_side_by_side(app):
    app.session_state["selected_exception"] = "BILL-INV-20022"
    app.run()
    assert not app.exception and tiles(app)["$ at risk"] == "$1,880.00"
    tables = [t.value for t in app.table]
    erp = next(t for t in tables if list(t.columns) == ["Field", "Value"])
    assert dict(zip(erp["Field"], erp["Value"]))["Order"] == "ORD-1018"
    tracking = next(t for t in tables if "Happened (UTC)" in t.columns)
    assert list(tracking["Status"])[-1] == "Delivered"
    billing = next(t for t in tables if "Invoice" in t.columns)
    assert list(billing["Invoice"]) == ["INV-20018", "INV-20022"] and list(billing["Contract"]) == ["$1,880.00", "$1,880.00"]


def test_action_buttons_save_to_the_audit_log(app):
    app.session_state["selected_exception"] = "BILL-INV-20022"
    app.run()
    app.text_input(key="actor").set_value("Priya (Ops)").run()
    app.text_input(key="note_BILL-INV-20022").set_value("send to Coastal today").run()
    app.button(key="approve_dispute_BILL-INV-20022").click().run()
    assert not app.exception
    assert query(app, "SELECT status FROM exception_status WHERE exception_id = 'BILL-INV-20022'") == [("Dispute approved",)]
    assert query(app, "SELECT actor, action, target_id, note FROM audit_log") == [
        ("Priya (Ops)", "approve_dispute", "BILL-INV-20022", "send to Coastal today")]
    app.button(key="mark_resolved_BILL-INV-20022").click().run()
    assert tiles(app)["Total $ at risk"] == "$14,844.61"           # $16,724.61 minus the resolved $1,880.00
    app.button(key="escalate_BILL-INV-20022").click().run()
    app.button(key="reopen_BILL-INV-20022").click().run()
    assert [row[0] for row in query(app, "SELECT action FROM audit_log ORDER BY audit_id")] == [
        "approve_dispute", "mark_resolved", "escalate", "reopen"]
    assert tiles(app)["Total $ at risk"] == "$16,724.61"


def test_edit_a_quarantined_record_and_replay_it(app):
    qid = query(app, "SELECT quarantine_id FROM quarantine WHERE reason_code = 'BAD_DATE'")[0][0]
    app.session_state["selected_quarantine"] = qid
    app.run()
    area = app.text_area(key=f"edit_{qid}")
    record = json.loads(area.value)
    assert record["promised_date"] == "31/11/2026"
    area.set_value(json.dumps({**record, "promised_date": "still wrong"})).run()
    app.button(key=f"replay_{qid}").click().run()
    assert any("Still cannot be loaded" in e.value for e in app.error) and tiles(app)["Quarantined records"] == "21"
    app.text_area(key=f"edit_{qid}").set_value(json.dumps({**record, "promised_date": "01/12/2026"})).run()
    app.button(key=f"replay_{qid}").click().run()
    assert not app.exception and tiles(app)["Quarantined records"] == "20"
    assert query(app, "SELECT impact_cents FROM exceptions WHERE exception_id = 'SLA-ORD-1002'") == [(8800,)]
    assert query(app, "SELECT COUNT(*) FROM exceptions WHERE exception_id IN ('ORPH-TRK-ORD-1002', 'ORPH-INV-20002')") == [(0,)]
    assert tiles(app)["Total $ at risk"] == "$16,552.61"           # + $88.00 breach revealed, - $260.00 orphan invoice now matched
    assert query(app, "SELECT action FROM audit_log") == [("quarantine_replayed",)]


def test_simulate_dirty_feed_map_the_renamed_column_and_reset(app):
    app.button(key="reset_feed")                                   # exists
    feed_button = next(b for b in app.button if b.label == "Simulate dirty feed")
    feed_button.click().run()
    assert not app.exception
    assert tiles(app)["Quarantined records"] == "26" and tiles(app)["Total $ at risk"] == "$18,654.01"
    assert query(app, "SELECT value FROM meta WHERE key = 'as_of'") == [("2026-12-28T12:00:00Z",)]
    mapper = next(b for b in app.button if b.label.startswith("Map 'eta_commit' to 'promised_date'"))
    mapper.click().run()
    assert not app.exception and tiles(app)["Quarantined records"] == "23"
    assert query(app, "SELECT COUNT(*) FROM orders WHERE order_id LIKE 'ORD-50%'") == [(3,)]
    next(b for b in app.button if b.label == "Send the seed batch again").click().run()
    assert query(app, "SELECT COUNT(*) FROM orders") == [(63,)]    # nothing duplicated
    app.button(key="reset_top").click().run()
    assert tiles(app)["Total $ at risk"] == "$16,724.61" and tiles(app)["Quarantined records"] == "21"
    actions_logged = [row[0] for row in query(app, "SELECT action FROM audit_log ORDER BY audit_id")]
    assert actions_logged == ["dirty_feed_pushed", "quarantine_replayed", "quarantine_replayed", "quarantine_replayed",
                              "seed_resent", "demo_reset"]        # the reset did not wipe the log


def test_email_check_runs_live_on_edited_text(app):
    area = next(a for a in app.text_area if str(a.value).startswith("Subject: Billing dispute"))
    assert any("PASS: 13 IDs, 24 dollar figures" in s.value for s in app.success)
    area.set_value(area.value.replace("$2,655.75", "$2,755.75")).run()
    assert not app.exception
    assert any(e.value.startswith("FAIL") for e in app.error)
    assert any("$2,755.75 is not a figure in the database" in c.value.replace("\\$", "$") for c in app.caption)


def test_llm_button_falls_back_to_the_template_without_a_key(app):
    app.button(key="llm_go_SLA-ORD-1017").click().run()
    assert not app.exception
    assert any("No LLM API key is configured" in w.value for w in app.warning)


# ---- added after an independent review ---------------------------------------------------------------------------

def test_a_conflicting_duplicate_offers_use_this_version_instead(app):
    qid = query(app, "SELECT quarantine_id FROM quarantine WHERE reason_code = 'CONFLICTING_DUPLICATE' AND reason LIKE '%INV-20010%'")[0][0]
    app.session_state["selected_quarantine"] = qid
    app.run()
    app.button(key=f"replay_{qid}").click().run()                 # replay refuses, and says what to do instead
    assert any("Replay never overwrites a loaded record" in e.value for e in app.error)
    app.button(key=f"replace_{qid}").click().run()
    assert not app.exception
    assert tiles(app)["Total $ at risk"] == "$16,776.21"           # the corrected invoice is $51.60 over contract
    assert tiles(app)["Quarantined records"] == "20"
    assert query(app, "SELECT action FROM audit_log") == [("quarantine_version_accepted",)]
    # a record that is not a conflict has no such button
    other = query(app, "SELECT quarantine_id FROM quarantine WHERE reason_code = 'BAD_AMOUNT' AND status = 'open'")[0][0]
    app.session_state["selected_quarantine"] = other
    app.run()
    assert not [b for b in app.button if b.key == f"replace_{other}"]


def test_after_mark_resolved_the_fix_cards_and_the_total_still_agree(app):
    app.session_state["selected_exception"] = "SLA-ORD-1017"
    app.run()
    app.button(key="mark_resolved_SLA-ORD-1017").click().run()
    assert tiles(app)["Total $ at risk"] == "$14,474.61"
    page = " ".join(m.value for m in app.markdown).replace("\\$", "$")
    assert "$6,179.10" in page and "$8,429.10" not in page         # fix 1 no longer counts the resolved $2,250.00
    assert any("Exceptions marked Resolved are left out here" in c.value for c in app.caption)


def test_swapping_two_real_figures_in_an_email_is_caught(app):
    area = next(a for a in app.text_area if str(a.value).startswith("Subject: Your order ORD-1048"))
    swapped = area.value.replace("the credit is $1,640.00 today. It can rise to $2,050.00", "the credit is $2,050.00 today. It can rise to $1,640.00")
    assert swapped != area.value
    area.set_value(swapped).run()
    assert not app.exception and any(e.value.startswith("FAIL: 2 mismatch") for e in app.error)
    assert any("appears where the draft built from the database has" in c.value for c in app.caption)
    reworded = next(a for a in app.text_area if str(a.value).startswith("Subject: Your order ORD-1048"))
    reworded.set_value(area.value.replace("We are sorry.", "Please accept our apologies.").replace(
        "the credit is $2,050.00 today. It can rise to $1,640.00", "the credit is $1,640.00 today. It can rise to $2,050.00")).run()
    assert any(s.value.startswith("PASS: 2 IDs, 3 dollar figures") for s in app.success)     # words changed, facts intact


def test_a_feed_that_loads_nothing_puts_a_warning_at_the_top_of_the_page(app):
    assert not [w for w in app.warning if "missing this feed" in w.value]
    next(b for b in app.button if b.label == "Simulate dirty feed").click().run()
    assert any("None of the 3 records in the ERP file" in w.value and "missing this feed" in w.value for w in app.warning)
    next(b for b in app.button if b.label.startswith("Map 'eta_commit' to 'promised_date'")).click().run()
    assert not [w for w in app.warning if "missing this feed" in w.value]
