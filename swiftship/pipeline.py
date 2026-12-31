"""The command line.

    python -m swiftship run          rebuild everything from the seed and rewrite outputs/
    python -m swiftship trace ID     follow one order, invoice, claim or event through the pipeline
    python -m swiftship check FILE   check a document's IDs, dollar figures and dates against the database
    python -m swiftship preflight    the pre-submission checklist

`run` does, in order: empty the data tables (the audit log is kept), load the seed batch,
load it a second time to prove nothing duplicates, reconcile, write outputs/, refresh the
results block in README.md.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from . import db, grounding, impact, ingest, reconcile, report
from .money import fmt


def build(conn, prove_idempotent: bool = True) -> dict:
    """Rebuild the data from the seed. Returns the load summaries and the reconcile result."""
    db.wipe_data(conn)
    first = ingest.load_seed(conn)
    second = ingest.load_seed(conn) if prove_idempotent else None
    result = reconcile.reconcile(conn)
    return {"first": first, "second": second, "reconcile": result}


def ensure_ready(conn) -> bool:
    """Make sure there is data to show. Loads the seed if the database is empty or was built from a
    different seed (for example after a redeploy with new seed files). Returns True if it loaded."""
    loaded = conn.execute("SELECT COUNT(*) FROM orders").fetchone()[0] > 0
    if loaded and db.get_meta(conn, "seed_signature") == ingest.seed_signature():
        return False
    db.wipe_data(conn)
    ingest.load_seed(conn)
    reconcile.reconcile(conn)
    return True


def _print_loads(title: str, summaries: list) -> None:
    """One line per file. The four outcomes add up to 'seen': every record is accounted for."""
    print(title)
    print(f"  {'file':36s} {'seen':>5s} {'inserted':>9s} {'duplicate':>10s} {'quarantined':>12s} {'already in quarantine':>22s}")
    for s in summaries:
        print(f"  {s['file']:36s} {s['seen']:5d} {s['inserted']:9d} {s['duplicate']:10d} {s['quarantined']:12d} {s['already_quarantined']:22d}")


def cmd_run(_args) -> int:
    with db.session() as conn:
        result = build(conn)
        _print_loads("First load of the seed batch", result["first"])
        _print_loads("Second load of the same batch (nothing new should be inserted or quarantined)", result["second"])
        for warning in impact.feed_warnings(conn):
            print(f"\nWARNING: {warning} The totals below are missing this feed.")
        total = impact.total_at_risk(conn)
        print(f"\nReconciled as of {result['reconcile']['as_of']}: {total['count']} exceptions, {fmt(total['cents'])} at risk")
        for row in impact.by_type(conn):
            print(f"  {row['label']:20s} {row['count']:3d}  {fmt(row['cents']):>12s}")
        print("\nTop 3 fixes by money")
        for fix in impact.top_fixes(conn, 3):
            print(f"  {fix['rank']}. {fix['title']}: {fmt(fix['cents'])} ({fix['count']} exceptions)")
        written = report.write_outputs(conn)
        print(f"\nWrote {len(written)} files to outputs/: {', '.join(written)}")
        if report.sync_readme(conn):
            print("Updated the results block in README.md")
    return 0


def cmd_trace(args) -> int:
    from .trace import trace
    with db.session() as conn:
        ensure_ready(conn)
        print(trace(conn, args.record_id))
    return 0


def other_numbers_note(conn, text: str) -> str | None:
    """The check looks up IDs, money and dates. Percentages, counts and durations cannot be looked up one by
    one, so list the ones that do not appear anywhere in the generated fact sheet or impact summary: those
    are the author's own figures (targets, week numbers) or mistakes, and only a person can tell which."""
    written = grounding.tokens(text)
    numbers = [t for t in written if t.kind == "number"]
    if not numbers:
        return None
    built = report.build_outputs(conn)
    known = {t.key for name in ("handover_facts.md", "impact_summary.md") for t in grounding.tokens(built[name]) if t.kind == "number"}
    unknown = list(dict.fromkeys(t.shown for t in numbers if t.key not in known))
    note = f"not covered by this check: {len(numbers)} other number{'' if len(numbers) == 1 else 's'} (percentages, counts, durations)."
    if unknown:
        note += (f" {len(unknown)} of them appear{'s' if len(unknown) == 1 else ''} in neither outputs/handover_facts.md nor "
                 f"outputs/impact_summary.md, so check {'it' if len(unknown) == 1 else 'them'} by hand: {', '.join(unknown[:40])}"
                 + (" ..." if len(unknown) > 40 else ""))
    else:
        note += " Every one also appears in outputs/handover_facts.md or outputs/impact_summary.md."
    return note


def cmd_check(args) -> int:
    failed = 0
    with db.session() as conn:
        ensure_ready(conn)
        for name in args.files:
            path = Path(name)
            try:
                text = path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                print(f"{name}: file not found or not readable")
                failed += 1
                continue
            result = grounding.check_document(conn, text)
            print(f"{name}: {result.summary()}")
            for problem in result.problems:
                print(f"   - {problem}")
            note = other_numbers_note(conn, text)
            if note:
                print(f"   note: {note}")
            failed += 0 if result.ok else 1
    return 1 if failed else 0


def cmd_preflight(_args) -> int:
    from .preflight import run_preflight
    return run_preflight()


def main(argv=None) -> int:
    try:   # raw records can contain symbols such as € or ₹; some consoles cannot print them
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass
    parser = argparse.ArgumentParser(prog="python -m swiftship", description="SwiftShip reconciliation pipeline")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("run", help="rebuild from the seed, reconcile, write outputs/").set_defaults(func=cmd_run)
    tracer = sub.add_parser("trace", help="follow one record through the pipeline")
    tracer.add_argument("record_id")
    tracer.set_defaults(func=cmd_trace)
    checker = sub.add_parser("check", help="check a document's figures against the database")
    checker.add_argument("files", nargs="+")
    checker.set_defaults(func=cmd_check)
    sub.add_parser("preflight", help="pre-submission checklist").set_defaults(func=cmd_preflight)
    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except ingest.BatchError as err:      # the batch's manifest is missing or wrong: say so plainly
        print(f"Cannot load the batch: {err}")
        return 2


if __name__ == "__main__":
    sys.exit(main())
