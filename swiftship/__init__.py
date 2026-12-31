"""SwiftShip reconciliation: connect the ERP, carrier tracking and billing ledger,
find where the money is going, and put an exact dollar figure on every problem.

Module map (read in this order to follow one record through the pipeline):

    config.py     contract terms and file paths (the fixed rules live in config/contract_terms.json)
    money.py      read messy amounts and currencies into exact integer cents
    dates.py      read messy dates and timestamps into UTC
    normalize.py  IDs, tiers, statuses, carrier codes, renamed columns
    db.py         SQLite schema and connection
    ingest.py     Part A: load safely, never duplicate, quarantine what cannot be read
    reconcile.py  Part B: the four exception types and their dollar impact
    impact.py     Part B: totals by type and carrier, top fixes, dashboard KPIs (all SQL)
    grounding.py  Part C: code check that the IDs, money and dates in a text match the database
    comms.py      Part C: root causes and the two customer-facing emails
    actions.py    stretch: quarantine replay, approve / resolve / escalate, audit log
    simulate.py   stretch: push a new messy feed in live
    llm.py        stretch: optional LLM-written diagnosis with a template fallback
    report.py     writes outputs/ (impact summary, root causes, emails, fact sheet)
    trace.py      follow one record through every step (the debugging tool)
    preflight.py  the pre-submission checklist
    pipeline.py   the command line: python -m swiftship run | trace | check | preflight
"""

__version__ = "1.0.0"
