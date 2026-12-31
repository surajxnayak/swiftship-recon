"""Pre-submission checklist: python -m swiftship preflight

Runs against a throwaway database so it never disturbs the real one. Each line is
PASS, FAIL, TODO (something only the author can do, such as writing the handover), or
NOTE (something to confirm by eye; it does not hold the submission up).
"""
from __future__ import annotations

import json
import re
import tempfile
from pathlib import Path

from . import comms, db, grounding, impact, pipeline, report
from .config import ROOT

HANDOVER = ROOT / "CUSTOMER_HANDOVER.md"
README = ROOT / "README.md"
PLACEHOLDER = re.compile(r"\bTODO\b|\[\s*write|\bLOREM\b|REPLACE[-_ ]?ME|YOUR[-_ ]LIVE[-_ ]LINK|YOUR[-_ ]VIDEO[-_ ]LINK", re.IGNORECASE)


def _words(text: str) -> int:
    return len(re.findall(r"[A-Za-z0-9$][\w$,.'%-]*", re.sub(r"<!--.*?-->", " ", text, flags=re.S)))


def run_preflight() -> int:
    lines = []

    def add(status: str, label: str, detail: str = "") -> None:
        lines.append((status, label, detail))

    with tempfile.TemporaryDirectory() as folder:
        conn = db.connect(Path(folder) / "preflight.db")
        try:
            result = pipeline.build(conn)
            conn.commit()

            # Part A
            window = impact.data_window(conn)
            sizes_ok = window["orders"] >= 50 and window["events"] >= 150 and window["invoices"] >= 50
            add("PASS" if sizes_ok else "FAIL", "Seed size: 50+ orders, 150+ tracking events, 50+ invoices",
                f"{window['orders']} orders, {window['events']} events, {window['invoices']} invoices")
            duplicates = sum(s["duplicate"] for s in result["first"] if s["kind"] == "events")
            orphans = conn.execute("SELECT COUNT(*) FROM exceptions WHERE subtype LIKE 'orphan_%'").fetchone()[0]
            faults = {"duplicate webhooks": duplicates, "events out of order": report.out_of_order_events(conn),
                      "unreadable records quarantined": impact.quarantine_stats(conn)["open"], "orphan records": orphans}
            add("PASS" if all(faults.values()) else "FAIL", "The four planted fault types are present and handled",
                ", ".join(f"{name} {count}" for name, count in faults.items()))
            again = result["second"]
            safe = sum(s["inserted"] for s in again) == 0 and sum(s["quarantined"] for s in again) == 0
            add("PASS" if safe else "FAIL", "Loading the same batch twice inserts and quarantines nothing new")
            blank = conn.execute("SELECT COUNT(*) FROM quarantine WHERE TRIM(reason) = ''").fetchone()[0]
            add("PASS" if blank == 0 else "FAIL", "Every quarantined record has a reason")

            # Part B
            key = json.loads((ROOT / "tests" / "fixtures" / "seed_answer_key.json").read_text(encoding="utf-8"))
            got = {r["exception_id"]: r["impact_cents"] for r in conn.execute("SELECT exception_id, impact_cents FROM exceptions")}
            expected = {name: item["impact_cents"] for name, item in key["exceptions"].items()}
            add("PASS" if got == expected else "FAIL", "Exceptions and dollar figures match the answer key to the cent",
                f"{len(got)} exceptions, {impact.total_at_risk(conn)['cents'] / 100:,.2f} at risk")
            types = {row["type"] for row in conn.execute("SELECT DISTINCT type FROM exceptions")}
            add("PASS" if len(types) == 4 else "FAIL", "All four exception types are raised", ", ".join(sorted(types)))

            # Part C
            pieces = [comms.diagnosis(conn, e["exception_id"]) for e in comms.top_exceptions(conn, 3)]
            pieces += [comms.carrier_dispute_email(conn), comms.customer_update_email(conn)]
            checks = [comms.check(conn, piece) for piece in pieces if piece]
            add("PASS" if len(checks) == 5 and all(c.ok for c in checks) else "FAIL",
                "Top-3 root causes and both emails match the database")

            # outputs and README are current
            stale = [name for name, content in report.build_outputs(conn).items()
                     if not (ROOT / "outputs" / name).exists() or (ROOT / "outputs" / name).read_text(encoding="utf-8") != content]
            add("PASS" if not stale else "FAIL", "outputs/ is up to date with the code", ", ".join(stale) or "")
            if README.exists():
                text = README.read_text(encoding="utf-8")
                current = report.readme_block(conn) in text
                add("PASS" if current else "FAIL", "README results block is up to date", "" if current else "run: python -m swiftship run")
                verdict = grounding.check_document(conn, text)
                add("PASS" if verdict.ok else "FAIL", "README figures match the database",
                    "; ".join(str(p) for p in verdict.problems[:3]))
                linked = re.search(r"https://[\w.-]+\.(streamlit\.app|onrender\.com|vercel\.app|hf\.space|railway\.app)", text)
                add("PASS" if linked else "TODO", "README has the live dashboard link", linked.group(0) if linked else "deploy, then paste the link into README.md")
                if "YOUR-VIDEO-LINK" in text:
                    add("TODO", "Walkthrough video (optional stretch item)", "paste the link into README.md, or delete that row")
            else:
                add("FAIL", "README.md exists")

            # Part D: the handover is written by the author
            if not HANDOVER.exists():
                add("TODO", "CUSTOMER_HANDOVER.md is written", "the file does not exist yet")
            else:
                text = HANDOVER.read_text(encoding="utf-8")
                words = _words(text)
                if PLACEHOLDER.search(text):
                    add("TODO", "CUSTOMER_HANDOVER.md is written", f"placeholder still present: {PLACEHOLDER.search(text).group(0)}")
                else:
                    add("PASS" if 400 <= words <= 1100 else "FAIL", "CUSTOMER_HANDOVER.md is 1 to 2 pages",
                        f"{words} words (about 500 words to a page)")
                    verdict = grounding.check_document(conn, text)
                    if verdict.ok and verdict.amounts_checked == 0:
                        add("FAIL", "CUSTOMER_HANDOVER.md quotes exact dollar figures", "it contains no dollar figure at all")
                    else:
                        add("PASS" if verdict.ok else "FAIL", "CUSTOMER_HANDOVER.md figures match the database",
                            "; ".join(str(p) for p in verdict.problems[:5]) or verdict.summary())
                        note = pipeline.other_numbers_note(conn, text)
                        if verdict.ok and note and "by hand" in note:
                            add("NOTE", "CUSTOMER_HANDOVER.md numbers no check can look up: confirm them by eye",
                                note.split("by hand: ")[1])
                    wanted = {"diagnosis": r"diagnos|lost money|where the money", "day 1 / 30 days": r"day 1|30 days|week",
                              "runbook": r"runbook|feed goes down|quarantin", "KPIs": r"kpi|measure|target"}
                    missing = [name for name, pattern in wanted.items() if not re.search(pattern, text, re.IGNORECASE)]
                    add("PASS" if not missing else "FAIL", "CUSTOMER_HANDOVER.md covers the four things the brief asks for",
                        "not found: " + ", ".join(missing) if missing else "")
        finally:
            conn.close()

    width = max(len(label) for _, label, _ in lines)
    for status, label, detail in lines:
        print(f"[{status:4s}] {label.ljust(width)}  {detail}")
    failed = sum(1 for status, _, _ in lines if status == "FAIL")
    todo = sum(1 for status, _, _ in lines if status == "TODO")
    notes = sum(1 for status, _, _ in lines if status == "NOTE")
    print(f"\n{len(lines) - failed - todo - notes} passed, {failed} failed, {todo} still to do."
          + (f" {notes} note to read above." if notes else ""))
    return 1 if failed else 0
