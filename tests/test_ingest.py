"""Part A: nothing crashes, nothing duplicates, nothing disappears."""
import json

import pytest
from conftest import add_line, event, order

from swiftship import config, db, impact, ingest, reconcile

TABLES = ["orders", "tracking_events", "invoices", "refund_claims", "quarantine"]


def _dump(conn):
    """Every stored row except the wall-clock stamps, for comparing two database states."""
    state = {}
    for table in TABLES + ["exceptions", "order_facts"]:
        rows = [dict(row) for row in conn.execute(f"SELECT * FROM {table} ORDER BY 1")]
        for row in rows:
            for stamp in ("loaded_at", "quarantined_at"):
                row.pop(stamp, None)
        state[table] = rows
    return state


def test_seed_meets_the_brief(seeded):
    counts = {table: seeded.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] for table in TABLES}
    assert counts["orders"] >= 50 and counts["tracking_events"] >= 150 and counts["invoices"] >= 50
    assert counts["quarantine"] > 0


def test_loading_the_same_batch_again_changes_nothing(seeded):
    before = _dump(seeded)
    for _ in range(3):
        summaries = ingest.load_batch(seeded, config.SEED_DIR)
        assert sum(s["inserted"] for s in summaries) == 0
        assert sum(s["quarantined"] for s in summaries) == 0
        reconcile.reconcile(seeded)
    assert _dump(seeded) == before


def test_every_record_is_accounted_for(answer_key):
    """seen = inserted + exact duplicates skipped + quarantined, for every file: nothing disappears."""
    conn = db.connect(":memory:")
    summaries = ingest.load_batch(conn, config.SEED_DIR)
    for s in summaries:
        assert s["seen"] == s["inserted"] + s["duplicate"] + s["quarantined"] + s["already_quarantined"], s["file"]
    by_kind = {}
    for s in summaries:
        for name in ("inserted", "duplicate", "quarantined"):
            by_kind.setdefault(s["kind"], {}).setdefault(name, 0)
            by_kind[s["kind"]][name] += s[name]
    for kind in ("orders", "events", "invoices", "claims"):
        assert by_kind[kind]["inserted"] == answer_key["loaded"][kind]
        assert by_kind[kind]["duplicate"] == answer_key["duplicates_skipped"][kind]
        assert by_kind[kind]["quarantined"] == answer_key["quarantined"][kind]


def test_quarantine_keeps_the_record_and_the_exact_reason(seeded, answer_key):
    rows = seeded.execute("SELECT * FROM quarantine ORDER BY quarantine_id").fetchall()
    assert all(row["reason"].strip() and row["raw_text"].strip() for row in rows)
    codes = sorted(f"{row['source']}:{row['reason_code']}" for row in rows)
    assert codes == answer_key["quarantine_reason_codes"]
    reasons = {row["reason"] for row in rows}
    assert "promised_date '31/11/2026' is not a real calendar date" in reasons
    assert "order_value 'TBC' is not an amount of money" in reasons
    assert "customer_tier 'Platinum' is not Enterprise or Standard" in reasons
    assert "row has 10 values but the file has 9 columns (an unquoted comma is the usual cause)" in reasons
    assert "order_id ORD-1020 is already loaded with different values: promised_date 2026-12-11 vs 2026-12-13" in reasons
    assert "event_time 'yesterday 5pm' is not in a recognised timestamp format" in reasons
    assert "status 'Exception' is not one of PickedUp, InTransit, Delayed, OutForDelivery, Delivered" in reasons
    assert "amount '$450.00' is written in USD but the currency column says EUR" in reasons
    assert "amount '1250' has no currency (no symbol or code, and the currency column is empty)" in reasons
    assert any(reason.startswith("line is not valid JSON") for reason in reasons)
    # the conflicting records did not overwrite what was loaded first
    assert seeded.execute("SELECT promised_date FROM orders WHERE order_id = 'ORD-1020'").fetchone()[0] == "2026-12-11"


def test_duplicate_versus_conflict():
    conn = db.connect(":memory:")
    first = ingest.ingest_record(conn, "events", event("EVT-1", "ORD-1", "InTransit", "2026-12-03T14:05:00Z"), "f", 1)
    same_different_format = ingest.ingest_record(conn, "events", event("evt-1", " ord-1", "IN_TRANSIT", 1796306700), "f", 2)
    conflict = ingest.ingest_record(conn, "events", event("EVT-1", "ORD-1", "Delivered", "2026-12-03T14:05:00Z"), "f", 3)
    conflict_again = ingest.ingest_record(conn, "events", event("EVT-1", "ORD-1", "Delivered", "2026-12-03T14:05:00Z"), "f", 4)
    assert [first.result, same_different_format.result, conflict.result, conflict_again.result] == [
        "inserted", "duplicate", "quarantined", "already_quarantined"]
    assert "status InTransit vs Delivered" in conflict.reason
    assert conn.execute("SELECT COUNT(*) FROM tracking_events").fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM quarantine").fetchone()[0] == 1


def test_all_problems_in_a_record_are_reported_together():
    conn = db.connect(":memory:")
    raw = order(tier="Gold", value="lots", promised="2026-11-30", order_date="2026-12-01")
    outcome = ingest.ingest_record(conn, "orders", raw, "f", 1)
    assert outcome.result == "quarantined"
    assert "customer_tier 'Gold' is not Enterprise or Standard" in outcome.reason
    assert "promised_date 2026-11-30 is before order_date 2026-12-01" in outcome.reason
    assert "order_value 'lots' is not an amount of money" in outcome.reason


def test_known_column_names_are_mapped_and_unknown_ones_are_not_guessed():
    conn = db.connect(":memory:")
    camel = {"orderId": "ORD-7", "customerName": "A", "tier": "STD", "carrierCode": "CPL", "orderStatus": "Open",
             "orderDate": "2026-12-01", "promisedDeliveryDate": "2026-12-05", "orderValueUsd": 250.5, "weightKg": 12}
    assert ingest.ingest_record(conn, "orders", camel, "f", 1).result == "inserted"
    row = conn.execute("SELECT * FROM orders WHERE order_id = 'ORD-7'").fetchone()
    assert (row["tier"], row["order_value_cents"], row["weight_g"], row["carrier_erp"]) == ("Standard", 25050, 12000, "CPL")

    renamed = order(order_id="ORD-8")
    renamed["eta_commit"] = renamed.pop("promised_date")
    outcome = ingest.ingest_record(conn, "orders", renamed, "f", 2)
    assert outcome.result == "quarantined" and outcome.reason_code == "MISSING_COLUMN"
    assert outcome.reason == "required column 'promised_date' is missing; unrecognised column in this record: 'eta_commit'"


def test_bad_lines_and_bad_files_do_not_crash(tmp_path):
    conn = db.connect(":memory:")
    assert ingest.ingest_record(conn, "events", '{"event_id": "EVT-1", "order_id": "ORD', "f", 1).result == "quarantined"
    assert ingest.ingest_record(conn, "events", "[1, 2, 3]", "f", 2).result == "quarantined"
    assert ingest.ingest_record(conn, "events", "", "f", 3).result == "quarantined"

    (tmp_path / "erp").mkdir()
    (tmp_path / "erp" / "broken.json").write_text("{ this is not json", encoding="utf-8")
    (tmp_path / "erp" / "orders.csv").write_text(
        "order_id,customer,customer_tier,carrier,status,order_date,promised_date,order_value,weight_kg\n"
        "ORD-1,A,Standard,NSF,Open,2026-12-01,2026-12-05,100.00,10\n"
        "ORD-2,B,Standard,NSF,Open,2026-12-01\n"                       # short row
        "\n"                                                            # blank line
        "ORD-3,C, Inc,Standard,NSF,Open,2026-12-01,2026-12-05,100.00,10\n",   # unquoted comma
        encoding="utf-8")
    (tmp_path / "manifest.json").write_text(json.dumps({
        "batch": "t", "exported_at": "2026-12-28T06:00:00Z",
        "files": [{"path": "erp/broken.json", "kind": "orders", "format": "json"},
                  {"path": "erp/missing.csv", "kind": "orders", "format": "csv"},
                  {"path": "erp/orders.csv", "kind": "orders", "format": "csv"}]}), encoding="utf-8")
    summaries = ingest.load_batch(conn, tmp_path)
    assert [s["quarantined"] for s in summaries] == [1, 1, 2]
    assert summaries[2]["inserted"] == 1
    reasons = [row["reason"] for row in conn.execute("SELECT reason FROM quarantine WHERE source_file LIKE 'erp/%' ORDER BY quarantine_id")]
    assert reasons[0] == ("file erp/broken.json could not be read (JSONDecodeError); none of its records were loaded. "
                          "Correct the file and load the batch again: loading twice is safe")
    assert reasons[1].startswith("file erp/missing.csv could not be read (FileNotFoundError); none of its records were loaded.")
    assert "promised_date is empty" in reasons[2] and "weight_kg is empty" in reasons[2]
    assert reasons[3] == "row has 10 values but the file has 9 columns (an unquoted comma is the usual cause)"
    ingest.load_batch(conn, tmp_path)   # and again: still no crash, no growth
    assert conn.execute("SELECT COUNT(*) FROM quarantine WHERE source_file LIKE 'erp/%'").fetchone()[0] == 4


def test_events_out_of_order_are_put_back_in_order(seeded):
    scrambled = seeded.execute(
        "SELECT COUNT(*) FROM tracking_events e WHERE EXISTS (SELECT 1 FROM tracking_events x WHERE x.order_id = e.order_id"
        " AND x.arrival_no < e.arrival_no AND x.event_time > e.event_time)").fetchone()[0]
    assert scrambled >= 5
    # ORD-1026: OutForDelivery arrived after Delivered, yet the delivery time and outcome are right
    facts = seeded.execute("SELECT * FROM order_facts WHERE order_id = 'ORD-1026'").fetchone()
    arrivals = {r["status"]: r["arrival_no"] for r in seeded.execute("SELECT status, arrival_no FROM tracking_events WHERE order_id = 'ORD-1026'")}
    assert arrivals["OutForDelivery"] > arrivals["Delivered"]
    assert facts["delivered_at"] == "2026-12-14T00:20:00Z" and facts["last_status"] == "Delivered"


def test_invoice_currency_is_converted_once_and_kept_as_written(seeded):
    row = seeded.execute("SELECT * FROM invoices WHERE currency = 'EUR'").fetchone()
    assert (row["amount_original"], row["fx_rate"], row["amount_usd_cents"]) == ("€287,50", "1.08", 31050)
    assert json.loads(row["raw_json"])["amount"] == "€287,50"


def test_a_database_written_by_another_version_of_the_code_is_rebuilt(tmp_path):
    import sqlite3
    path = tmp_path / "old.db"
    old = sqlite3.connect(path)
    old.execute("CREATE TABLE orders (something_else TEXT)")
    old.execute("PRAGMA user_version = 99")
    old.commit()
    old.close()
    conn = db.connect(path)
    columns = [row[1] for row in conn.execute("PRAGMA table_info(orders)")]
    assert "order_value_cents" in columns and "something_else" not in columns
    assert conn.execute("PRAGMA user_version").fetchone()[0] == db.SCHEMA_VERSION
    conn.close()


def test_the_seed_is_loaded_once_and_reloaded_only_if_the_seed_files_change(tmp_path):
    from swiftship import pipeline
    conn = db.connect(tmp_path / "fresh.db")
    assert pipeline.ensure_ready(conn) is True           # empty database: load
    assert pipeline.ensure_ready(conn) is False          # already loaded from this seed: leave it alone
    db.set_meta(conn, "seed_signature", "built-from-an-older-seed")
    assert pipeline.ensure_ready(conn) is True           # built from different seed files: rebuild
    assert conn.execute("SELECT COUNT(*) FROM orders").fetchone()[0] == 60
    assert conn.execute("SELECT COUNT(*) FROM exceptions").fetchone()[0] == 49
    conn.close()


WEIRD = [None, "", " ", 0, -1, 1.5, 1e308, float("inf"), float("nan"), True, False, [], [1, 2], {}, {"a": 1}, "x" * 5000, "é₹€£$",
         "31/11/2026", 10 ** 30, "1e5", "NaN", "null", "\x00", "\ud800", "ORD-" + "9" * 400, "12,34,56", "1.2.3", "--5", "$", "12 USD EUR",
         "2026-12-01T25:00:00Z", "9999-99-99", "2026-12-01T10:00:00+99:99", 17e11, "1796306700999", "１２３",
         # found by an independent review: each of these once stopped a load or a reconciliation
         "9999-12-31", "0001-01-01", "0.004", "0.0001", 10 ** 400, "9999-12-31T23:59:00-06:00", "0001-01-01T00:00:00+05:30",
         "Chicago \ud83d", "US$ 5", "₹0.40", "1" * 400, "2026-12-20Tgarbage", 4102444800, "1e400", "x" * 200_000, b"bytes", ("t",), 3 + 4j]
GOOD = {
    "orders": order(),
    "events": event("EVT-1", "ORD-1", "InTransit", "2026-12-02T10:00:00Z"),
    "invoices": {"invoice_id": "INV-1", "order_id": "ORD-1", "carrier": "NSF", "amount": "49.00", "currency": "USD",
                 "invoice_date": "2026-12-06", "memo": "m"},
    "claims": {"claim_id": "CLM-1", "order_id": "ORD-1", "customer": "A", "amount": "5.00", "currency": "USD", "reason": "damaged",
               "claim_date": "2026-12-07", "notes": "n"},
}


def test_no_value_in_any_field_can_crash_the_load():
    """Every odd value in every field of every kind of record: the outcome is always one of the known four,
    every rejection carries a reason, and what did load can still be reconciled and reported on."""
    import random

    from swiftship import comms, impact, report
    conn = db.connect(":memory:")
    rng = random.Random(7)
    tried = 0
    for kind, sample in GOOD.items():
        cases = [{**sample, name: value} for name in sample for value in WEIRD]
        cases += [{name: rng.choice(WEIRD) for name in rng.sample(list(sample), rng.randint(0, len(sample)))} for _ in range(150)]
        cases += ["", "{", "null", "[]", "123", '"text"', '{"a": {"b": [1, {"c": null}]}}', "{}{}",
                  '{"n": ' + "9" * 5000 + "}", "[" * 100_000, {**sample, 5: "a number as a field name"}, {**sample, None: "no field name"}]
        for raw in cases:
            tried += 1
            outcome = ingest.ingest_record(conn, kind, raw, "fuzz", tried)
            assert outcome.result in ("inserted", "duplicate", "quarantined", "already_quarantined"), (kind, raw, outcome)
            if outcome.result.endswith("quarantined"):
                assert outcome.reason and outcome.reason.strip() and outcome.quarantine_id
    assert tried > 1500
    # every rejection names what is wrong: none fell through to the catch-all "could not be processed"
    assert conn.execute("SELECT COUNT(*) FROM quarantine WHERE reason_code LIKE '%UNEXPECTED_ERROR%'").fetchone()[0] == 0
    # absurd values are refused with a reason, not stored
    reasons = " | ".join(row[0] for row in conn.execute("SELECT reason FROM quarantine"))
    assert "is too large to be a real amount" in reasons and "is not a weight between 0 and 100,000 kg" in reasons
    assert "a list, an object or true/false where text or a number is expected" in reasons
    assert "characters long (the limit is 40)" in reasons
    assert conn.execute("SELECT COUNT(*) FROM orders WHERE order_value_cents > 100000000000 OR LENGTH(order_id) > 40").fetchone()[0] == 0
    # whatever did load is still usable end to end
    ingest.advance_as_of(conn, "2026-12-28T06:00:00Z")
    reconcile.reconcile(conn)
    for exc in impact.exceptions(conn):
        assert comms.diagnosis(conn, exc["exception_id"])["text"]
    assert report.build_outputs(conn)


# ---- cases an independent review used to stop a load or a reconciliation ------------------------------------------

ONE_BAD_RECORD = [
    ("erp/orders_export.csv", "ORD-8001,Fuzz Co,Standard,NSF,Open,2026-12-20,9999-12-31,1000.00,100", "DATE_OUT_OF_RANGE",
     "promised_date '9999-12-31' is outside the years this pipeline accepts (2000 to 2099)"),
    ("erp/orders_export.csv", "ORD-8002,Fuzz Co,Standard,NSF,Open,2026-12-20,2026-12-25,1000.00,0.0001", "BAD_WEIGHT",
     "weight_kg '0.0001' is less than one gram"),
    ("billing/carrier_invoices_dec.csv", "INV-88001,ORD-1001,NSF,0.004,USD,2026-12-20,Linehaul", "NON_POSITIVE_AMOUNT",
     "amount '0.004' is less than one cent in USD"),
    ("billing/carrier_invoices_dec.csv", "INV-88002,ORD-1001,NSF,₹0.40,INR,2026-12-20,Linehaul", "NON_POSITIVE_AMOUNT",
     "amount '₹0.40' is less than one cent in USD"),
    ("billing/carrier_invoices_dec.csv", "INV-88003,ORD-1001,NSF,999999999999999999999999999999,USD,2026-12-20,Linehaul", "BAD_AMOUNT",
     "is too large to be a real amount"),
    ("billing/carrier_invoices_dec.csv", "INV-88004,ORD-1001,NSF,1000000000000000000,USD,2026-12-20,Linehaul", "BAD_AMOUNT",
     "is too large to be a real amount"),
    ("billing/carrier_invoices_dec.csv", "INV-88005,ORD-1001,NSF,10.00,USD,2026-12-20," + "x" * 140_000, "TEXT_TOO_LONG",
     "memo is 140,000 characters long (the limit is 300)"),
    ("billing/carrier_invoices_dec.csv", "INV-88006,ORD-1001,NSF,10.00,USD,2026-12-20Tgarbage,Linehaul", "BAD_DATE",
     "invoice_date '2026-12-20Tgarbage' is not in a recognised date format"),
    ("tracking/webhooks.jsonl", '{"event_id": "EVT-999002", "order_id": "ORD-1001", "carrier": "NSF", "status": "InTransit", "event_time": '
     + "9" * 400 + ', "location": "Chicago"}', "BAD_TIMESTAMP", "is not a date and time between 2000 and 2099"),
    ("tracking/webhooks.jsonl", '{"event_id": "EVT-999003", "order_id": "ORD-1001", "carrier": "NSF", "status": "InTransit", '
     '"event_time": "2026-12-01T10:00:00Z", "n": ' + "9" * 5000 + "}", "BAD_JSON", "it contains a number too long to read"),
    ("tracking/webhooks.jsonl", '{"event_id": "EVT-999004", "order_id": "ORD-1001", "carrier": "NSF", "status": "InTransit", '
     '"event_time": "9999-12-31T23:59:00-06:00"}', "DATE_OUT_OF_RANGE", "outside the years this pipeline accepts"),
]


@pytest.mark.parametrize("path, line, code, reason", ONE_BAD_RECORD, ids=[f"{c[2]}-{i}" for i, c in enumerate(ONE_BAD_RECORD)])
def test_one_bad_record_is_quarantined_with_its_reason_and_changes_nothing_else(damaged_seed, path, line, code, reason):
    conn, _ = damaged_seed(add_line(path, line))
    total = impact.total_at_risk(conn)
    assert (total["count"], total["cents"]) == (49, 1672461)                       # every other record is untouched
    new = conn.execute("SELECT reason, reason_code FROM quarantine ORDER BY quarantine_id").fetchall()
    assert len(new) == 22
    assert any(row["reason_code"] == code and reason in row["reason"] for row in new), [r["reason"] for r in new if r["reason_code"] == code]


def test_a_character_that_cannot_be_stored_does_not_lose_the_record(damaged_seed):
    """Half of an emoji pair in a free-text field. The record is otherwise fine, so it loads; the bad character becomes '?'."""
    conn, _ = damaged_seed(add_line("tracking/webhooks.jsonl", '{"event_id": "EVT-999001", "order_id": "ORD-1001", "carrier": "NSF", '
                                    '"status": "InTransit", "event_time": "2026-11-29T10:00:00Z", "location": "Chicago \\ud83d"}'))
    row = conn.execute("SELECT location, raw_json FROM tracking_events WHERE event_id = 'EVT-999001'").fetchone()
    assert row["location"] == "Chicago ?" and "\\ud83d" in row["raw_json"]            # as received is kept, escaped
    assert conn.execute("SELECT COUNT(*) FROM quarantine").fetchone()[0] == 21


@pytest.mark.parametrize("content", ["null", "42", '"just text"', "{ not json", ""])
def test_a_file_that_holds_no_list_of_records_is_one_quarantine_entry_not_a_crash(damaged_seed, content):
    def damage(folder):
        (folder / "billing" / "carrier_invoices.json").write_text(content, encoding="utf-8")
    conn, summaries = damaged_seed(damage)
    row = conn.execute("SELECT * FROM quarantine WHERE reason_code = 'BAD_FILE'").fetchone()
    assert row["source_file"] == "billing/carrier_invoices.json" and "none of its records were loaded" in row["reason"]
    run = conn.execute("SELECT * FROM load_runs WHERE file_name = 'billing/carrier_invoices.json'").fetchone()
    assert run["note"] == "file could not be read" and run["inserted"] == 0
    assert impact.feed_warnings(conn) == ["The billing file billing/carrier_invoices.json could not be read, so none of its records are loaded."]
    assert conn.execute("SELECT COUNT(*) FROM exceptions").fetchone()[0] > 0           # the other feeds still reconcile
    by_file = {s["file"]: s for s in summaries}
    assert by_file["erp/orders_export.csv"]["inserted"] == 48                           # the other files loaded as usual


def test_an_unreadable_file_is_kept_whole_and_a_later_good_file_clears_the_warning(damaged_seed, tmp_path):
    good = (config.SEED_DIR / "billing" / "carrier_invoices.json").read_text(encoding="utf-8")

    def damage(folder):
        (folder / "billing" / "carrier_invoices.json").write_text(good[:-40], encoding="utf-8")       # cut off mid-record
    conn, _ = damaged_seed(damage)
    row = conn.execute("SELECT raw_text FROM quarantine WHERE reason_code = 'BAD_FILE'").fetchone()
    assert row["raw_text"] == good[:-40]                                                # all of it, not the first few lines
    assert impact.feed_warnings(conn)
    ingest.load_batch(conn, config.SEED_DIR)                                            # the corrected file arrives
    reconcile.reconcile(conn)
    assert impact.feed_warnings(conn) == []
    assert conn.execute("SELECT COUNT(*) FROM invoices").fetchone()[0] == 55            # every invoice is in now
    # One consequence of "the version that arrives first is kept": INV-20010 exists twice in the seed (the original,
    # and a "Corrected invoice" in the other billing file). This time the corrected one arrived first, so it is the
    # one loaded, and it is $51.60 over contract. The original now waits in quarantine for a person to decide.
    total = impact.total_at_risk(conn)
    assert (total["count"], total["cents"]) == (50, 1672461 + 5160)
    waiting = conn.execute("SELECT reason FROM quarantine WHERE reason_code = 'CONFLICTING_DUPLICATE' AND reason LIKE '%INV-20010%'").fetchone()
    assert "amount $381.60 vs $336.60" in waiting["reason"]


@pytest.mark.parametrize("content", ["", "order_id,customer,customer_tier,carrier,status,order_date,promised_date,order_value,weight_kg\n"])
def test_an_empty_feed_file_is_flagged_because_the_totals_cannot_be_trusted_without_it(damaged_seed, content):
    def damage(folder):
        (folder / "erp" / "orders_export.csv").write_text(content, encoding="utf-8")
    conn, summaries = damaged_seed(damage)
    assert summaries[0]["seen"] == 0
    assert conn.execute("SELECT note FROM load_runs WHERE file_name = 'erp/orders_export.csv'").fetchone()[0] == "no records in this file"
    assert impact.feed_warnings(conn) == ["The ERP file erp/orders_export.csv arrived with no records in it."]
    assert impact.total_at_risk(conn)["cents"] != 1672461       # which is exactly why the warning matters


def test_a_feed_of_pure_garbage_is_flagged(damaged_seed):
    def damage(folder):
        (folder / "tracking" / "webhooks.jsonl").write_bytes(bytes(range(256)) * 50)
    conn, _ = damaged_seed(damage)
    warnings = impact.feed_warnings(conn)
    assert len(warnings) == 1 and "carrier tracking file tracking/webhooks.jsonl could be loaded" in warnings[0]


def test_the_healthy_seed_has_no_feed_warning(seeded):
    assert impact.feed_warnings(seeded) == []


@pytest.mark.parametrize("manifest, message", [
    (None, "could not be opened"),
    ("{ not json", "is not valid JSON"),
    ('{"files": []}', "must name the batch and list its files"),
    ('{"batch": "b", "exported_at": "last tuesday", "files": []}', "exported_at 'last tuesday' is not in a recognised timestamp format"),
    ('{"batch": "b", "exported_at": "2026-12-28T06:00:00Z", "files": [{"path": "x.csv", "kind": "payments", "format": "csv"}]}',
     "every file needs a path, a kind"),
])
def test_a_broken_manifest_is_reported_in_plain_words(tmp_path, manifest, message):
    if manifest is not None:
        (tmp_path / "manifest.json").write_text(manifest, encoding="utf-8")
    with pytest.raises(ingest.BatchError) as err:
        ingest.load_batch(db.connect(":memory:"), tmp_path)
    assert message in str(err.value)


def test_a_manifest_time_in_another_format_is_normalised(tmp_path):
    (tmp_path / "manifest.json").write_text('{"batch": "b", "exported_at": "2026-12-28 11:30:00+05:30", "files": []}', encoding="utf-8")
    conn = db.connect(":memory:")
    ingest.load_batch(conn, tmp_path)
    assert db.get_meta(conn, "as_of") == "2026-12-28T06:00:00Z"
    reconcile.reconcile(conn)                                           # and the clock can be read back


def test_two_columns_that_mean_the_same_field_but_disagree_are_not_guessed_between():
    conn = db.connect(":memory:")
    clash = {**order(order_id="ORD-5"), "orderId": "ORD-6"}
    outcome = ingest.ingest_record(conn, "orders", clash, "f", 1)
    assert outcome.result == "quarantined" and outcome.reason_code == "AMBIGUOUS_COLUMNS"
    assert outcome.reason == "columns 'order_id' and 'orderId' both mean order_id but hold different values"
    agree = {**order(order_id="ORD-7"), "orderId": " ord-7 "}                # the same ID, written differently: no disagreement
    assert ingest.ingest_record(conn, "orders", agree, "f", 2).result == "inserted"
    blank = {**order(order_id="ORD-8"), "orderId": ""}                       # one of the two is empty: no disagreement either
    assert ingest.ingest_record(conn, "orders", blank, "f", 3).result == "inserted"


def test_every_file_row_adds_up_on_a_second_load(seeded):
    """inserted + duplicate + quarantined + already in quarantine = seen, on the first load and on any later one."""
    for s in ingest.load_batch(seeded, config.SEED_DIR):
        assert s["seen"] == s["inserted"] + s["duplicate"] + s["quarantined"] + s["already_quarantined"], s["file"]
        assert s["inserted"] == 0 and s["quarantined"] == 0
