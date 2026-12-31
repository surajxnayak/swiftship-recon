"""Stretch: quarantine replay, the dirty-feed button, action buttons and the audit log."""
import json

from swiftship import actions, db, impact, simulate


def _audit(conn):
    return [(row["action"], row["target_type"], row["target_id"], row["actor"]) for row in actions.audit_rows(conn)]


def test_fixing_a_quarantined_order_and_replaying_it_reveals_the_hidden_breach(seeded, answer_key):
    row = seeded.execute("SELECT * FROM quarantine WHERE reason_code = 'BAD_DATE'").fetchone()
    before = {r["exception_id"] for r in seeded.execute("SELECT exception_id FROM exceptions")}
    assert {"ORPH-TRK-ORD-1002", "ORPH-INV-20002"} <= before

    record = json.loads(row["raw_text"])
    still_bad = actions.replay_quarantine(seeded, row["quarantine_id"], json.dumps({**record, "promised_date": "32/11/2026"}), "ops.lead")
    assert not still_bad["ok"] and "is not a real calendar date" in still_bad["message"]
    assert seeded.execute("SELECT status FROM quarantine WHERE quarantine_id = ?", (row["quarantine_id"],)).fetchone()[0] == "open"
    assert not actions.replay_quarantine(seeded, row["quarantine_id"], "{not json", "ops.lead")["ok"]

    fixed = actions.replay_quarantine(seeded, row["quarantine_id"], json.dumps({**record, "promised_date": "01/12/2026"}), "ops.lead", "typo in ERP")
    assert fixed["ok"] and fixed["key"] == "ORD-1002"
    after = {r["exception_id"]: r["impact_cents"] for r in seeded.execute("SELECT exception_id, impact_cents FROM exceptions")}
    assert "ORPH-TRK-ORD-1002" not in after and "ORPH-INV-20002" not in after
    assert after["SLA-ORD-1002"] == answer_key["after_fixing_quarantined_orders"]["SLA-ORD-1002_impact_cents"] == 8800
    closed = seeded.execute("SELECT * FROM quarantine WHERE quarantine_id = ?", (row["quarantine_id"],)).fetchone()
    assert (closed["status"], closed["resolved_by"]) == ("replayed", "ops.lead")
    assert json.loads(closed["raw_text"])["promised_date"] == "31/11/2026"            # the original evidence is kept
    assert _audit(seeded)[0] == ("quarantine_replayed", "quarantine", str(row["quarantine_id"]), "ops.lead")
    assert not actions.replay_quarantine(seeded, row["quarantine_id"], row["raw_text"], "ops.lead")["ok"]   # already closed


def test_dismiss_needs_a_reason(seeded):
    qid = seeded.execute("SELECT quarantine_id FROM quarantine WHERE reason_code = 'NON_POSITIVE_AMOUNT'").fetchone()[0]
    assert not actions.dismiss_quarantine(seeded, qid, "ops.lead", "  ")["ok"]
    assert actions.dismiss_quarantine(seeded, qid, "ops.lead", "Credit note, handled by finance")["ok"]
    assert impact.quarantine_stats(seeded)["open"] == 20
    assert _audit(seeded)[0][:3] == ("quarantine_dismissed", "quarantine", str(qid))


def test_action_buttons_write_status_and_audit_log(seeded):
    total = impact.total_at_risk(seeded)
    assert actions.act_on_exception(seeded, "BILL-INV-20022", "approve_dispute", "priya", "send to Coastal") == "Dispute approved"
    assert actions.act_on_exception(seeded, "SLA-ORD-1048", "escalate", "priya") == "Escalated"
    assert actions.act_on_exception(seeded, "SLA-ORD-1017", "mark_resolved", "priya", "credited") == "Resolved"
    after = impact.total_at_risk(seeded)
    assert after["cents"] == total["cents"]                                  # nothing is deleted
    assert after["open_cents"] == total["cents"] - 225000 and after["resolved_cents"] == 225000
    status = {e["exception_id"]: e["status"] for e in impact.exceptions(seeded)}
    assert (status["BILL-INV-20022"], status["SLA-ORD-1048"], status["SLA-ORD-1017"], status["STALL-ORD-1054"]) == (
        "Dispute approved", "Escalated", "Resolved", "Open")
    log = actions.audit_rows(seeded)
    assert [(r["action"], r["target_id"]) for r in log] == [
        ("mark_resolved", "SLA-ORD-1017"), ("escalate", "SLA-ORD-1048"), ("approve_dispute", "BILL-INV-20022")]
    assert json.loads(log[0]["details_json"]) == {"from": "Open", "to": "Resolved", "impact_cents": 225000, "type": "SLA_BREACH"}
    assert log[2]["note"] == "send to Coastal" and log[2]["actor"] == "priya"
    assert actions.act_on_exception(seeded, "SLA-ORD-1017", "reopen", "priya") == "Open"
    assert impact.total_at_risk(seeded)["open_cents"] == total["cents"]


def test_dirty_feed_is_absorbed_and_the_renamed_column_is_fixable(seeded):
    before = impact.total_at_risk(seeded)["cents"]
    result = simulate.push_dirty_feed(seeded, "reviewer")
    assert result["as_of_before"] == "2026-12-28T06:00:00Z" and result["as_of_after"] == "2026-12-28T12:00:00Z"
    assert result["counts"] == {"seen": 16, "inserted": 10, "duplicate": 1, "quarantined": 5, "already_quarantined": 0}
    assert result["total_before_cents"] == before and result["total_after_cents"] == impact.total_at_risk(seeded)["cents"]
    reasons = [r["reason"] for r in result["records"] if r["system"] == "erp"]
    assert reasons == ["required column 'promised_date' is missing; unrecognised column in this record: 'eta_commit'"] * 3
    changes = {c["exception_id"]: c["change"] for c in result["changes"]}
    assert changes["STALL-ORD-1054"] == "cleared" and changes["STALL-ORD-1055"] == "new"      # one un-stuck, one crossed 48h
    assert changes["ORPH-TRK-ORD-5011"] == "new" and changes["BILL-INV-70012"] == "new"
    assert simulate.last_feed(seeded)["batch"] == "live-feed-001"

    fields = actions.unrecognised_fields(seeded)
    assert list(fields) == [("orders", "eta_commit")] and len(fields[("orders", "eta_commit")]) == 3
    outcome = actions.rename_and_replay(seeded, fields[("orders", "eta_commit")], "eta_commit", "promised_date", "reviewer")
    assert len(outcome["loaded"]) == 3 and not outcome["failed"]
    cents = dict(seeded.execute("SELECT exception_id, impact_cents FROM exceptions").fetchall())
    assert "ORPH-TRK-ORD-5011" not in cents and "ORPH-INV-70011" not in cents
    assert cents["SLA-ORD-5011"] == 21250          # Enterprise, 1 day late: 5% of $4,250.00
    assert cents["BILL-INV-70011"] == 5940         # contract $396.00, billed $455.40
    assert actions.unrecognised_fields(seeded) == {}


def test_many_feeds_never_crash_and_the_backlog_alert_fires(seeded):
    for expected in range(1, 6):
        result = simulate.push_dirty_feed(seeded, "reviewer")
        assert result["number"] == expected
    stats = impact.quarantine_stats(seeded)
    assert stats["open"] == 21 + 5 * 5 and stats["backlog_alert"] is True
    assert impact.total_at_risk(seeded)["cents"] == seeded.execute("SELECT SUM(impact_cents) FROM exceptions").fetchone()[0]
    ids = [r[0] for r in seeded.execute("SELECT exception_id FROM exceptions")]
    assert len(ids) == len(set(ids))


def test_resending_the_seed_and_resetting_the_demo(seeded):
    summaries = simulate.resend_seed(seeded, "reviewer")
    assert sum(s["inserted"] for s in summaries) == 0 and sum(s["quarantined"] for s in summaries) == 0
    simulate.push_dirty_feed(seeded, "reviewer")
    actions.act_on_exception(seeded, "SLA-ORD-1017", "mark_resolved", "reviewer")
    entries = len(actions.audit_rows(seeded))
    actions.reset_demo(seeded, "reviewer")
    assert db.get_meta(seeded, "as_of") == "2026-12-28T06:00:00Z" and db.get_meta(seeded, "sim_batches") is None
    assert impact.total_at_risk(seeded) == {"count": 49, "cents": 1672461, "open_count": 49, "open_cents": 1672461, "resolved_cents": 0}
    assert impact.quarantine_stats(seeded)["open"] == 21
    log = actions.audit_rows(seeded)
    assert len(log) == entries + 1 and log[0]["action"] == "demo_reset"        # the audit log survives a reset


# ---- found by an independent review -----------------------------------------------------------------------------

def test_a_conflicting_duplicate_can_be_accepted_and_the_replaced_version_is_kept(seeded):
    """Quarantine record 19 is INV-20010 re-sent as a "Corrected invoice" for $381.60 (the loaded one says $336.60).
    Replay never overwrites. A person can decide the correction is right: it replaces the loaded version, the old
    version goes to the audit log, and the money the correction was hiding appears."""
    row = seeded.execute("SELECT * FROM quarantine WHERE reason_code = 'CONFLICTING_DUPLICATE' AND reason LIKE '%INV-20010%'").fetchone()
    assert actions.is_conflict(row) and "amount $336.60 vs $381.60" in row["reason"]
    assert "BILL-INV-20010" not in {r[0] for r in seeded.execute("SELECT exception_id FROM exceptions")}

    refused = actions.replay_quarantine(seeded, row["quarantine_id"], row["raw_text"], "ops.lead")
    assert not refused["ok"] and "Replay never overwrites a loaded record" in refused["message"]
    assert seeded.execute("SELECT amount_usd_cents FROM invoices WHERE invoice_id = 'INV-20010'").fetchone()[0] == 33660

    accepted = actions.use_this_version(seeded, row["quarantine_id"], row["raw_text"], "ops.lead", "carrier confirmed the correction")
    assert accepted["ok"] and accepted["result"] == "replaced" and accepted["key"] == "INV-20010"
    assert seeded.execute("SELECT amount_usd_cents FROM invoices WHERE invoice_id = 'INV-20010'").fetchone()[0] == 38160
    # contract for ORD-1010 is $330.00 (CPL, 240 kg); $381.60 is $51.60 over, beyond the $6.60 tolerance
    assert seeded.execute("SELECT impact_cents FROM exceptions WHERE exception_id = 'BILL-INV-20010'").fetchone()[0] == 5160
    assert impact.total_at_risk(seeded)["cents"] == 1672461 + 5160
    closed = seeded.execute("SELECT status, resolution_note FROM quarantine WHERE quarantine_id = ?", (row["quarantine_id"],)).fetchone()
    assert closed["status"] == "replayed" and closed["resolution_note"].startswith("Replaced the loaded version of INV-20010.")
    entry = actions.audit_rows(seeded)[0]
    details = json.loads(entry["details_json"])
    assert (entry["action"], entry["actor"], entry["note"]) == ("quarantine_version_accepted", "ops.lead", "carrier confirmed the correction")
    assert json.loads(details["replaced_version"])["amount"] == "336.60"            # nothing is lost: the old version is on file
    assert json.loads(details["accepted_version"])["Amount"] == "381.60"
    assert not actions.use_this_version(seeded, row["quarantine_id"], row["raw_text"], "ops.lead")["ok"]     # already closed


def test_use_this_version_still_cleans_the_record_and_never_crashes(seeded):
    conflict = seeded.execute("SELECT * FROM quarantine WHERE reason_code = 'CONFLICTING_DUPLICATE' AND kind = 'orders'").fetchone()
    broken = json.dumps({name: ("9999-12-31" if "promised" in name.lower() else value)
                         for name, value in json.loads(conflict["raw_text"]).items()})
    result = actions.use_this_version(seeded, conflict["quarantine_id"], broken, "ops.lead")
    assert not result["ok"] and "outside the years this pipeline accepts" in result["message"]
    assert seeded.execute("SELECT promised_date FROM orders WHERE order_id = 'ORD-1020'").fetchone()[0] == "2026-12-11"   # untouched
    for text in ("{not json", "[1, 2]", '{"n": ' + "9" * 5000 + "}", "null"):
        assert not actions.use_this_version(seeded, conflict["quarantine_id"], text, "ops.lead")["ok"]
        assert not actions.replay_quarantine(seeded, conflict["quarantine_id"], text, "ops.lead")["ok"]
    assert impact.total_at_risk(seeded)["cents"] == 1672461


def test_the_dashboard_total_the_charts_and_the_fix_cards_always_agree(seeded):
    """Marking an exception Resolved takes it out of 'Total $ at risk'. The charts and the fix cards must drop it too."""
    def views(conn, **filters):
        return (impact.total_at_risk(conn, **filters)["open_cents"],
                sum(r["cents"] for r in impact.by_type(conn, open_only=True, **filters)),
                sum(r["cents"] for r in impact.by_carrier(conn, open_only=True, **filters)),
                sum(f["cents"] for f in impact.top_fixes(conn, None, open_only=True, **filters)))

    assert set(views(seeded)) == {1672461}
    actions.act_on_exception(seeded, "SLA-ORD-1017", "mark_resolved", "priya")           # $2,250.00, RedRock, Enterprise
    actions.act_on_exception(seeded, "BILL-INV-20022", "mark_resolved", "priya")         # $1,880.00, Coastal, Standard
    actions.act_on_exception(seeded, "SLA-ORD-1048", "escalate", "priya")                # still open
    assert set(views(seeded)) == {1672461 - 225000 - 188000}
    assert set(views(seeded, carriers=["RDR"])) == {846350 - 225000}
    assert set(views(seeded, tiers=["Standard"], types=["BILLING_OVERCHARGE"])) == {
        impact.total_at_risk(seeded, tiers=["Standard"], types=["BILLING_OVERCHARGE"])["open_cents"]}
    first = impact.top_fixes(seeded, 1, open_only=True)[0]
    assert (first["fix_code"], first["cents"], first["count"]) == ("CARRIER_SLA", 842910 - 225000, 14)
    # the reports are written from every exception, resolved or not
    assert sum(r["cents"] for r in impact.by_type(seeded)) == 1672461


def test_a_feed_that_loads_nothing_raises_a_warning_until_it_is_fixed(seeded):
    assert impact.feed_warnings(seeded) == []
    simulate.push_dirty_feed(seeded, "reviewer")              # includes an ERP batch whose promised_date column was renamed
    warnings = impact.feed_warnings(seeded)
    assert len(warnings) == 1 and warnings[0].startswith("None of the 3 records in the ERP file ") and "3 are waiting in quarantine" in warnings[0]
    fields = actions.unrecognised_fields(seeded)
    actions.rename_and_replay(seeded, fields[("orders", "eta_commit")], "eta_commit", "promised_date", "reviewer")
    assert impact.feed_warnings(seeded) == []                 # the records are in: the warning goes


def test_how_many_invoices_were_really_checked(seeded):
    checks = impact.invoice_checks(seeded)
    assert checks == {"invoices": 55, "checked": 51, "unmatched": 4, "in_quarantine": 7}
    orphans = {r[0] for r in seeded.execute("SELECT subject_id FROM exceptions WHERE subtype = 'orphan_invoice'")}
    assert orphans == {"INV-20002", "INV-20024", "INV-20027", "INV-20034"}
