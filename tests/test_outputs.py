"""The files a reviewer reads on GitHub are current, deterministic, and match the database."""
import hashlib
import runpy
from pathlib import Path

from swiftship import grounding, pipeline, report, trace

ROOT = Path(__file__).resolve().parent.parent


def test_outputs_folder_is_current_and_deterministic(seeded):
    built = report.build_outputs(seeded)
    assert built == report.build_outputs(seeded)                       # same database, same files, byte for byte
    assert set(built) == {"impact_summary.md", "impact_summary.json", "exceptions.csv", "quarantine.csv", "root_causes.md",
                          "grounding_report.md", "handover_facts.md", "email_carrier_dispute.txt", "email_customer_update.txt"}
    for name in ("exceptions.csv", "quarantine.csv", "root_causes.md", "email_carrier_dispute.txt", "email_customer_update.txt",
                 "handover_facts.md"):
        on_disk = (ROOT / "outputs" / name).read_text(encoding="utf-8")
        assert on_disk == built[name], f"outputs/{name} is stale: run python -m swiftship run"


def test_every_shipped_document_matches_the_database(seeded):
    built = report.build_outputs(seeded)
    for name in ("impact_summary.md", "root_causes.md", "handover_facts.md", "email_carrier_dispute.txt", "email_customer_update.txt"):
        result = grounding.check_document(seeded, built[name])
        assert result.ok, (name, [str(p) for p in result.problems])
        assert result.amounts_checked > 0
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert report.readme_block(seeded) in readme, "README results block is stale: run python -m swiftship run"
    assert grounding.check_document(seeded, readme).ok
    guide = grounding.check_document(seeded, (ROOT / "docs" / "DEBUGGING.md").read_text(encoding="utf-8"))
    assert guide.ok, [str(p) for p in guide.problems]


def test_impact_summary_numbers(seeded):
    text = report.impact_summary_md(seeded)
    for needle in ("Total at risk: $16,724.61 across 49 exceptions", "| SLA breach | 15 | $8,429.10 | 50.4% |",
                   "| RedRock Haulage (RDR) | 13 | $8,463.50 | 50.6% |", "**Hold carriers to the delivery promise**: $8,429.10",
                   "15 of 45 orders with a known outcome", "| tracking/webhooks.jsonl | 274 | 256 | 11 | 7 | - | - |"):
        assert needle in text, needle


def test_trace_tool(seeded):
    quarantined = trace.trace(seeded, "ord-1002")
    assert "no valid ERP order with ID ORD-1002" in quarantined
    assert "promised_date '31/11/2026' is not a real calendar date" in quarantined and "ORPH-INV-20002" in quarantined
    by_invoice = trace.trace(seeded, "INV-20022")
    assert "(belongs to ORD-1018)" in by_invoice and "BILL-INV-20022  $1,880.00" in by_invoice
    assert "SLA outcome       : breached, 4 day(s) late" in trace.trace(seeded, "SLA-ORD-1048")
    assert "no valid ERP order" in trace.trace(seeded, "ORD-0000")      # an unknown ID is reported, not a crash
    for odd in ("", "???", "x" * 200, "ord 1048"):
        assert "TRACE" in trace.trace(seeded, odd)
    assert "SLA-ORD-1048" in trace.trace(seeded, " ord1048 ")


def test_command_line(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("SWIFTSHIP_DB", str(tmp_path / "cli.db"))
    assert pipeline.main(["trace", "ORD-1048"]) == 0
    assert "STALL-ORD-1048  $410.00" in capsys.readouterr().out
    good, bad = tmp_path / "good.md", tmp_path / "bad.md"
    good.write_text("Total at risk is $16,724.61, led by ORD-1017 at $2,250.00.", encoding="utf-8")
    bad.write_text("Total at risk is $16,274.61.", encoding="utf-8")
    assert pipeline.main(["check", str(good)]) == 0
    assert pipeline.main(["check", str(good), str(bad)]) == 1
    assert "$16,274.61 is not a figure in the database" in capsys.readouterr().out
    assert pipeline.main(["check", str(tmp_path / "missing.md")]) == 1


def test_seed_generator_is_deterministic():
    tracked = sorted((ROOT / "data" / "seed").rglob("*.*")) + [ROOT / "tests" / "fixtures" / "seed_answer_key.json", ROOT / "docs" / "SEED_DATA.md"]
    before = {path: hashlib.sha256(path.read_bytes()).hexdigest() for path in tracked}
    runpy.run_path(str(ROOT / "scripts" / "generate_seed.py"), run_name="__main__")
    after = {path: hashlib.sha256(path.read_bytes()).hexdigest() for path in tracked}
    assert before == after


def test_the_fact_sheet_does_not_overstate_what_was_checked(seeded):
    sheet = report.handover_facts_md(seeded)
    assert ("Carrier invoices checked against an ERP order and the contract by this run: 51 of 55 loaded. The other 4 name an order "
            "that is not in the ERP, so they are held, not checked. A further 7 invoice records are unreadable and wait in quarantine.") in sheet
    assert "55 of 55" not in sheet
    assert "the totals can move in either direction as the quarantine is cleared" in sheet
    summary = report.impact_summary_md(seeded)
    assert "## Warning: a feed is missing" not in summary                      # the seed is healthy
    assert "The remaining fixes, listed so that the total is visible:" in summary
    assert summary.index("3. **Chase any shipment") < summary.index("The remaining fixes") < summary.index("4. **Hold bills")


def test_a_missing_feed_is_announced_at_the_top_of_the_report(damaged_seed):
    def damage(folder):
        (folder / "tracking" / "webhooks.jsonl").write_text("", encoding="utf-8")
    conn, _ = damaged_seed(damage)
    summary = report.impact_summary_md(conn)
    assert "## Warning: a feed is missing" in summary
    assert "- The carrier tracking file tracking/webhooks.jsonl arrived with no records in it." in summary
    assert summary.index("## Warning: a feed is missing") < summary.index("## Total at risk")
    assert report.build_outputs(conn)                                           # every report can still be written


def test_checking_a_document_lists_the_numbers_it_cannot_look_up(seeded, tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("SWIFTSHIP_DB", str(tmp_path / "cli.db"))
    doc = tmp_path / "handover.md"
    doc.write_text("We found $16,724.61 at risk across 49 exceptions. The SLA breach rate is 33.3% and our target is 12.5% by week 4. "
                   "RedRock Haulage breached on 8 of 11 orders, or 72.7%.", encoding="utf-8")
    assert pipeline.main(["check", str(doc)]) == 0
    out = capsys.readouterr().out
    assert "PASS: 0 IDs, 1 dollar figure and 0 dates checked" in out
    assert "note: not covered by this check: 7 other numbers" in out          # 49, 33.3%, 12.5%, 4, 8, 11, 72.7%
    assert "1 of them appears in neither outputs/handover_facts.md nor outputs/impact_summary.md, so check it by hand: 12.5%" in out
    assert out.rstrip().endswith("by hand: 12.5%")                  # only the author's own target; the rest are in the fact sheet
    empty = tmp_path / "empty.md"
    empty.write_text("Nothing but words here.", encoding="utf-8")
    assert pipeline.main(["check", str(empty)]) == 0
    assert "NOTHING TO CHECK" in capsys.readouterr().out


def test_the_proof_report_shows_four_kinds_of_error_being_caught(seeded):
    text = report.grounding_report_md(seeded)
    for label in ("one dollar figure raised by $10.00", "one order ID changed", "two dollar figures on one line swapped",
                  "a number that is not money changed"):
        assert text.count(label + ":** FAIL") == 2 or text.count(label) >= 2, label
    assert text.count(":** FAIL") == 8 and ":** PASS" not in text
    assert "$1,640.00 appears where the draft built from the database has $8,200.00" in text
