# Design notes

The detail behind the [README](../README.md): how a record moves through the pipeline, how each dollar figure is worked
out, what is assumed, and what this project does not do.

## How it works

```
data/seed/  ERP orders (CSV + JSON)   tracking webhooks (JSON lines)   billing ledger (JSON + CSV)
                 |                              |                               |
                 +------------------------------+-------------------------------+
                                                |
  ingest.py     map column names -> clean every field -> same key already loaded?
                  readable and new ............... INSERT
                  same key, same values .......... skip, counted as a duplicate
                  same key, different values ..... quarantine, with the difference
                  any field unreadable ........... quarantine, with every reason
                                                |
  reconcile.py  join on order ID; sort events by when they happened; apply the four rules;
                write one row per exception with its dollar figure and how it was worked out
                                                |
  impact.py     SQL totals: by type, by carrier, top fixes, the dashboard KPIs
                                                |
  comms.py      root causes and emails, filled in from the database
  grounding.py  checks every ID, dollar figure and date in any text against the database
                                                |
  app.py        the dashboard            report.py   the files in outputs/
```

Read `swiftship/__init__.py` for the module map. Each module opens with a short explanation of what it does and why.

### Why loading twice is safe

Primary keys are the business keys (`order_id`, `event_id`, `invoice_id`, `claim_id`), so a record can only be stored
once. Every record also gets a fingerprint of its cleaned values. The same key with the same values is a duplicate and is
skipped. The same key with different values is a conflict: the version that arrived first stays, the other goes to
quarantine with the exact difference, and a person decides (the Quarantine tab offers "Use this version instead", which
swaps the record and writes the replaced version to the audit log). Quarantine has its own uniqueness rule, so the same
bad record is never quarantined twice. `python -m swiftship run` loads the seed twice on every run and prints both
passes; in each, inserted + duplicate + quarantined + already in quarantine adds up to the records seen, and the second
pass inserts nothing.

### If a whole feed is missing

A file that cannot be opened or parsed is kept as one quarantine entry and the other feeds still load. A file that
arrives empty, or whose records all fail, is flagged the same way: the dashboard and the reports open with a warning
that the figures are missing that feed. This matters because the rules cannot tell "no tracking file" from "nothing was
delivered": without the warning, a lost tracking feed would look like a wave of late orders.

### The four exception types

All thresholds and contract numbers live in [config/contract_terms.json](../config/contract_terms.json). They are sample
terms for this scenario. Nothing is hard-coded in the rules.

| Exception | Raised when | Dollar figure |
|---|---|---|
| **SLA breach** | Delivered after the end of the promised day (UTC), or past it and still not delivered. Tagged Enterprise or Standard. | Per-day penalty x days late x order value, up to the tier's cap. |
| **Billing overcharge** | Invoice above the contract rate (base fee + weight x rate per kg) beyond tolerance; or a second invoice for the same order; or any invoice on a cancelled order. | Amount above contract; or the whole invoice. |
| **Stalled shipment** | Scanned at least once, not delivered, and silent for more than 48 hours. | Penalty cap minus what the SLA breach already counts: the part that can still be avoided. |
| **Orphan or conflict** | A tracking, invoice or claim record with no valid ERP order; an order cancelled in the ERP but moved by the carrier; a scan after delivery; a lateness claim on an order that arrived on time. | The whole invoice or claim. Scans and status conflicts carry no dollars of their own. |

Each dollar belongs to exactly one exception, and each exception to exactly one fix, so the totals by type, by carrier
and by fix all add up to the same number. "Now" is the export time of the newest batch loaded, never the wall clock, so
the same data always gives the same answer.

### Money

No sum is done in floating point. Amounts are parsed as decimals, converted to USD at the contract exchange rate,
rounded half up once, and stored as whole cents. Every total is a SQL `SUM` over integers (`swiftship/impact.py`). The
only floats are at the edges: a JSON number arrives as one and is read back through its exact printed form, and a
finished cent total is divided by 100 to draw a bar or fill a table cell. No LLM touches a number: where an LLM is used
at all, it only rewrites sentences, and its output is thrown away unless it states exactly the facts it was given.

### The check on words (Part C)

`swiftship/grounding.py` pulls every ID, money figure and date out of a text and looks each one up in the database. It
is built separately from the code that writes the text, so a wrong template cannot hide from it. It works at three
strengths:

- **Scoped**, for an email or a root cause about particular records: an ID must be one of those records, and a dollar
  figure on a line that names an invoice must belong to that invoice. This catches a right-looking number attached to
  the wrong record.
- **Same facts as the draft**, for a text that started as a draft built from the database and was then changed, by a
  person editing an email in the dashboard or by an LLM rewriting a diagnosis. Every ID, money figure, date and every
  other number (days late, percentages, weights, counts) must be the same as in the draft, in the same order. This
  catches what a lookup alone cannot: two real figures swapped (invoiced and contracted), "4 days late" turned into
  "9 days late", a figure added or dropped.
- **Global**, for a document such as the README or the handover: every ID, dollar figure and date must exist in the
  database. `python -m swiftship check FILE` also lists the percentages and counts in the document that appear in no
  generated report, because those can only be confirmed by eye.

[outputs/grounding_report.md](../outputs/grounding_report.md) shows it passing on the shipped texts and failing on copies
corrupted in four different ways. The same check runs live in the dashboard: change a figure in an email and it turns red.

## Debugging one record

```bash
python -m swiftship trace ORD-1002
```

prints, in pipeline order: the ERP row as received and as cleaned, anything about it in quarantine and why, its tracking
events in the order they happened (with the order they arrived), its invoices against the contract price, what the
reconciliation worked out, and the exceptions it raised. It accepts an order, invoice, claim, event or exception ID.
[docs/DEBUGGING.md](DEBUGGING.md) walks through three records end to end, and [docs/SEED_DATA.md](SEED_DATA.md)
lists every planted fault and what the pipeline should do with it.

## Stretch items

- **Edit and replay a quarantined record.** Quarantine tab: pick a record, fix it, replay. It goes through the same
  ingest path as any other record. If it still fails, nothing changes and the new reason is shown. Try record 1
  (order ORD-1002, promised date `31/11/2026`): correct it to `01/12/2026` and a late delivery that was hidden appears.
  Try record 19 too: a "Corrected invoice" that collides with an invoice already loaded. Replay refuses to overwrite;
  "Use this version instead" swaps it in, logs the version it replaced, and raises the overcharge the correction was hiding.
- **Simulate dirty feed.** Live feed tab. Each press pushes six more hours of messy traffic, including an ERP batch whose
  `promised_date` column has been renamed to `eta_commit`. The pipeline does not guess: those rows are quarantined naming
  the missing column, and the Quarantine tab offers a one-click mapping that replays them.
- **Approve Dispute, Mark Resolved, Escalate.** On every exception, saved to an append-only audit log (Audit log tab).
- **LLM-written diagnosis with a grounding check and a template fallback.** Off unless `LLM_API_KEY` is set. The LLM
  may change the words, never the facts: its answer is kept only if every ID, money figure, date and number in it is
  identical to the checked template's, in the same order, with no number spelled out in words. With no key, or if the
  call fails in any way, or if the answer fails that test, the template is shown with the reason.
  `tests/test_llm.py` exercises all of these against a local fake API. Settings are in `swiftship/llm.py`.

## Assumptions, and what SwiftShip would need to confirm

- The contract terms in `config/contract_terms.json` (rate card, penalty schedule, tolerance, exchange rates) are sample
  values. Real ones replace them without code changes.
- ERP dates carry no timezone and are treated as UTC. Slash dates are read day first (`03/12/2026` is 3 December).
  A tracking timestamp with no timezone is treated as UTC.
- Only dates in the years 2000 to 2099 are accepted. `9999-12-31` and the like are how systems write "no date", so they
  are quarantined, not treated as a promise.
- In an amount, a dot on its own is a decimal point (`339.705` is $339.71 after rounding), two or more dots group
  thousands, a comma before exactly three digits groups thousands, and a comma before one or two digits is a decimal
  comma. Anything else is quarantined.
- The promised window closes at the end of the promised day, in UTC. Days late are counted as calendar days. The choice
  of clock decides one breach in the seed: ORD-1026 was delivered 20 minutes after midnight UTC, which is still the
  evening of the promised day in the city it was delivered to. It is raised here as 1 day late ($240.00); a rule on local
  time would not raise it. SwiftShip's customer contracts say which clock applies.
- A second invoice for the same order is treated as a duplicate. A carrier that legitimately bills in parts would need a
  rule of its own.
- When one ID arrives twice with different values, the version that arrived first is the one loaded until a person
  decides otherwise. Which one arrives first depends on the order the files are loaded in.
- When the ERP has no carrier code, the carrier is taken from the order's tracking events or invoices, but only when they
  all name the same one. Otherwise it stays unknown.
- Negative invoice amounts (credit notes) are quarantined, not netted off.

## Limits

- It reads exported files. There is no live connection to an ERP, a carrier or a ledger.
- The dashboard keeps its data in a SQLite file on the host. On free hosting that file is rebuilt from the seed when the
  app restarts, so decisions and the audit log last until then.
- The live dashboard is one shared demo: every visitor works on the same data. A banner says when it has been changed
  since the seed was loaded and offers a reset.
- The emails are drafts for a person to review. Nothing is sent.
- The check on words compares IDs, money, dates and numbers. It cannot judge wording: "has not been delivered" rewritten
  as "has been delivered" contains no figure to compare. That is one reason the emails are drafts.
- In a free-standing document the check can confirm that a dollar figure exists in the database, not that it is used
  in the right sense (a subtotal described as the total would pass).
- A record in quarantine is in no total until it is fixed and replayed, so the totals can move in either direction as
  the quarantine is cleared.
- The SLA figure is what SwiftShip owes its customers under the sample penalty terms. Whether a carrier has to
  reimburse any of it depends on the carrier contracts, which are not modelled here.
- "At risk" is not all money already lost: the stalled-shipment figure is penalty that has not been incurred yet.
- The LLM path has been tested against a local fake API, not against a paid provider.

## Tests

`pytest` runs in under a minute and covers: every parser, each rule on a hand-built case with the dollar figure worked
out by hand, the whole seed against an answer key written by the seed generator from the clean truth (to the cent), the
check on words, the stretch features, the dashboard driven headlessly, and several thousand malformed records and
damaged files, none of which may stop a load or a reconciliation.
