# Debugging a record

How to take any record that looks wrong and find out, in a few minutes, what the pipeline did with it and why.

## The one command

```bash
python -m swiftship trace ORD-1002
```

It accepts an order, invoice, claim, event or exception ID and prints seven sections in pipeline order:

| Section | Question it answers | Decided in |
|---|---|---|
| 1. ERP order | Did the order load? What did the raw row say, and what did we clean it into? Which carrier are we using and where did it come from? | `ingest.clean_order`, `reconcile.resolve_carriers` |
| 2. Quarantine | Is anything about this ID parked as unreadable, and what is the exact reason? | `ingest.ingest_record` |
| 3. Tracking events | What happened, in the order it happened, and in what order did it arrive? What did the raw timestamp look like? | `ingest.clean_event`, `reconcile._sorted_events` |
| 4. Carrier invoices | What was billed, in what currency, what is it in USD, and what does the contract say it should be? | `ingest.clean_invoice`, `config.Terms.contracted_cents` |
| 5. Refund claims | Has the customer claimed anything? | `ingest.clean_claim` |
| 6. What reconciliation worked out | When did the window close? Delivered when? Late by how much? Silent for how long? | `reconcile.order_facts` |
| 7. Exceptions raised | Which rules fired, for how much, and how was the figure worked out? | `reconcile.sla_rule`, `stall_rule`, `billing_rules`, `conflict_rules`, `claim_rules`, `orphan_rules` |

The dashboard shows the same thing: click an exception and the ERP, tracking and billing records appear side by side,
each with a "record exactly as received" expander.

## Where a record can end up

Every record that enters `ingest.ingest_record` ends in exactly one of three places. Nothing is dropped.

1. **Inserted** into `orders`, `tracking_events`, `invoices` or `refund_claims`, with the raw record kept in `raw_json`.
2. **Skipped as an exact duplicate**: the key already exists and the cleaned values are identical. Counted in `load_runs`.
3. **Quarantined** in `quarantine`, with `raw_text` (the record as received) and `reason` (every problem found, in plain
   words). This also covers a key that already exists with *different* values: the first version stays loaded.

So the first question for a "missing" record is always: is it in `quarantine`?

Two cases look alike in quarantine and are fixed differently:

- **Unreadable** (a bad date, a missing column, broken JSON): correct the record in the Quarantine tab and press Replay.
- **Conflicting duplicate** (`reason_code = CONFLICTING_DUPLICATE`): the record is readable, but its ID is already
  loaded with different values, for example a "Corrected invoice". The pipeline keeps the version that arrived first
  and never picks a winner by itself, so Replay refuses. A person decides: "Use this version instead" swaps it in and
  writes the replaced version to the audit log; Dismiss keeps the loaded one.

And one case is bigger than a record: if a whole file is unreadable or empty, or none of its records load, the
dashboard and `outputs/impact_summary.md` open with a warning that the figures are missing that feed
(`impact.feed_warnings`). Fix the file and load the batch again; loading twice is safe.

```sql
SELECT quarantine_id, source_file, source_row, reason FROM quarantine WHERE raw_text LIKE '%1002%';
```

## Three worked examples

### 1. An order that vanished: ORD-1002

`python -m swiftship trace ORD-1002` shows:

- Section 1: `no valid ERP order with ID ORD-1002`.
- Section 2: quarantine record 1, from `erp/orders_export.csv` row 3, reason
  `promised_date '31/11/2026' is not a real calendar date`. November has 30 days. It looks as if three days were
  added to the order date, 28 November, without rolling the month over.
- Section 3: six tracking events, delivered on 03 Dec 2026 12:06 UTC. Note `arrived #29` for OutForDelivery and
  `arrived #26` for Delivered: they came in the wrong order and are shown in the right one.
- Section 7: because the order did not load, its tracking and its invoice are raised as orphans
  (`ORPH-TRK-ORD-1002`, `ORPH-INV-20002`).

The fix: in the dashboard's Quarantine tab, open record 1, change `"promised_date": "31/11/2026"` to
`"01/12/2026"` and press Replay. The order loads, both orphans clear, and a new SLA breach appears for the
order: delivered 2 days late, Standard tier. A data fault was hiding a late delivery.

### 2. A late shipment that is also stuck: ORD-1048

- Section 3: four scans. The second (`arrived #214`) arrived after the third (`arrived #211`).
- Section 6: window closed 25 Dec 2026 00:00 UTC, not delivered, breached, 4 days late; last scan InTransit at
  Memphis, TN; silent for 55 hours 50 minutes.
- Section 7: two exceptions that add up to the contract cap and never more. `SLA-ORD-1048` is the penalty owed so far
  (4 days at the Enterprise rate). `STALL-ORD-1048` is the further penalty that can still be avoided (the cap minus what
  the SLA breach already counts).

### 3. A double bill: INV-20022

`python -m swiftship trace INV-20022` resolves the invoice to its order, ORD-1018, and section 4 shows two invoices for
one shipment: INV-20018 and INV-20022, same amount, the second with the memo "Re-issued invoice". Both match the contract
price, which is why a rate check alone would never catch this. The rule that does: `reconcile.billing_rules` sorts an
order's invoices by date and treats every invoice after the first as a duplicate.

## "Why is this NOT an exception?"

The rules have deliberate edges. The seed contains a record sitting on each one (see [SEED_DATA.md](SEED_DATA.md)).

| Record | What it looks like | Why nothing is raised |
|---|---|---|
| ORD-1055 | Last scan exactly 48 hours before the snapshot | The rule is *more than* 48 hours. ORD-1057, five minutes older, is raised. |
| ORD-1049 | Delivered at 23:58 UTC on the promised day | The window closes at the end of that day. ORD-1026, delivered 20 minutes after midnight, is 1 day late. |
| ORD-1010 | Invoice above contract | It is over by exactly the tolerance. The rule is *beyond* tolerance. |
| ORD-1014 | Invoice above contract by more than 2% | The minimum tolerance applies on small invoices. |
| ORD-1016 | Invoice in euros | Converted at the contract rate it lands within tolerance of the contract price. |
| ORD-1010 | A second, "Corrected invoice" for a higher amount | It has the same invoice number as the one already loaded, so it waits in quarantine (record 19) for a person to decide. Accept it and a new billing overcharge is raised for the difference above contract. |

## Reading the code in the order a record travels

1. `swiftship/ingest.py`: `ingest_record` is the single entry point. `clean_order`, `clean_event`, `clean_invoice` and
   `clean_claim` validate one record each and collect *every* problem before giving up.
2. `swiftship/money.py`, `dates.py`, `normalize.py`: the small parsers the cleaners call. Each refuses what it cannot
   read with a `ParseError` whose message becomes the quarantine reason.
3. `swiftship/reconcile.py`: `reconcile` rebuilds `order_facts` and `exceptions` from scratch on every run.
4. `swiftship/impact.py`: SQL only.

## Changing a rule

Thresholds, rates and penalties are in `config/contract_terms.json`. Change a number there, run
`python -m swiftship run`, and every figure, report and email follows. If the change affects the seed's expected
results, `tests/test_seed_answer_key.py` will say exactly which exceptions moved; rerun `python scripts/generate_seed.py`
to rebuild the answer key from the new terms.
