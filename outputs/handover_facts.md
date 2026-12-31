# Fact sheet behind CUSTOMER_HANDOVER.md

Built by code from the database (`swiftship/report.py`), so every figure quoted in the customer handover can be traced to a query. It holds numbers and facts only. `python -m swiftship check CUSTOMER_HANDOVER.md` flags any dollar figure, ID or date in the handover that is not in the database.

## Headline

- Data as of 28 Dec 2026 06:00 UTC. Orders placed 28 Nov 2026 to 27 Dec 2026: 30 days, so the totals below are one month of activity.
- Records matched: 60 orders, 256 tracking events, 55 carrier invoices, 9 refund claims.
- Money at risk found in the records: $16,724.61 across 49 exceptions.
- For scale: SwiftShip's own estimate of its monthly loss is $18,000.00 (from the brief). The money at risk found in the records is 92.9% of that figure. The two are not the same measure: "at risk" includes penalties that can still be avoided and bills that should be held, and it leaves out manual spreadsheet work, which the brief also names as a cost and which leaves no trace in these three systems.

## Where the money is

| Exception type | Exceptions | $ at risk | Share | What this money is |
| --- | ---: | ---: | ---: | --- |
| SLA breach | 15 | $8,429.10 | 50.4% | Late-delivery penalties owed to customers under their contracts. |
| Billing overcharge | 14 | $3,753.11 | 22.4% | Money carriers billed above contract, twice, or for cancelled orders. It can be claimed back. |
| Stalled shipment | 5 | $2,365.00 | 14.1% | Further penalties that have not been incurred yet and can still be avoided by acting now. |
| Orphan or conflict | 15 | $2,177.40 | 13.0% | Bills and refund claims that match no order or contradict tracking. They should be held, not paid. |

## The fixes, ranked by money

1. Hold carriers to the delivery promise: $8,429.10, 15 exceptions, 50.4% of the total. Made up of: delivered late $5,546.10 (11); past due, not delivered $2,883.00 (4). Largest share: RedRock Haulage $6,073.50 (72.1%).
2. Check every carrier invoice before it is paid: $3,753.11, 14 exceptions, 22.4% of the total. Made up of: billed twice $2,735.00 (4); bill for a cancelled order $521.00 (2); above contract rate $497.11 (8). Largest share: Coastal Parcel Lines $2,655.75 (70.8%).
3. Chase any shipment that goes quiet for 48 hours: $2,365.00, 5 exceptions, 14.1% of the total. Made up of: no tracking update $2,365.00 (5). Largest share: RedRock Haulage $1,810.00 (76.5%).
4. Hold bills and refund claims that match no order or delivery: $2,177.40, 7 exceptions, 13.0% of the total. Made up of: invoice with no ERP order $1,232.40 (4); claim contradicts tracking $795.00 (2); refund claim with no ERP order $150.00 (1). Largest share: NorthStar Freight $1,199.00 (55.1%).
5. Fix order and status mismatches at the source: $0.00, 8 exceptions, 0.0% of the total. Made up of: cancelled in ERP, moved by carrier $0.00 (1); scan after delivery $0.00 (1); tracking with no ERP order $0.00 (6).

## Where it concentrates

| Carrier | Exceptions | $ at risk | Share |
| --- | ---: | ---: | ---: |
| RedRock Haulage (RDR) | 13 | $8,463.50 | 50.6% |
| Coastal Parcel Lines (CPL) | 11 | $3,710.35 | 22.2% |
| NorthStar Freight (NSF) | 12 | $2,813.00 | 16.8% |
| BlueLine Express (BLX) | 11 | $1,473.76 | 8.8% |
| No carrier on record (UNKNOWN) | 2 | $264.00 | 1.6% |

- NorthStar Freight: 3 of its 4 late, overdue or stalled orders stopped at Columbus, OH.
- BlueLine Express: 2 of its 2 late, overdue or stalled orders stopped at Atlanta, GA.
- RedRock Haulage: 9 of its 9 late, overdue or stalled orders stopped at Memphis, TN.
- BlueLine Express: 5 invoices carry a surcharge that is not in the contract, $261.36 in total.
- Coastal Parcel Lines: 3 shipments billed twice, $2,415.00 in total.
- RedRock Haulage: 1 shipment billed twice, $320.00 in total.

## SLA

- Breach rate: 15 of 45 orders with a known outcome, 33.3%.
- Enterprise: 8 of 21, 38.1%.
- Standard: 7 of 24, 29.2%.
- BlueLine Express: 1 of 10, 10.0%.
- Coastal Parcel Lines: 2 of 11, 18.2%.
- NorthStar Freight: 3 of 12, 25.0%.
- RedRock Haulage: 8 of 11, 72.7%.
- No carrier on record: 1 of 1, 100.0%.
- Penalty terms used: Enterprise 5% of order value per day late, capped at 25%; Standard 2% of order value per day late, capped at 10%.

## Shipments that need a phone call today

| Exception | Customer | Tier | Carrier | $ at risk | What is wrong |
| --- | --- | --- | --- | ---: | --- |
| SLA-ORD-1048 | Vantage Auto Parts | Enterprise | RDR | $1,640.00 | ORD-1048 is 4 days past its promised date and still not delivered |
| STALL-ORD-1054 | Kestrel Fresh Foods | Enterprise | RDR | $1,400.00 | ORD-1054 has had no tracking update for 68 hours 20 minutes |
| SLA-ORD-1040 | Halcyon Medical Supply | Enterprise | CPL | $1,025.00 | ORD-1040 is 7 days past its promised date and still not delivered |
| STALL-ORD-1048 | Vantage Auto Parts | Enterprise | RDR | $410.00 | ORD-1048 has had no tracking update for 55 hours 50 minutes |
| STALL-ORD-1056 | Brightwater Pet Supply | Standard | NSF | $315.00 | ORD-1056 has had no tracking update for 58 hours |
| STALL-ORD-1057 | Tideline Outfitters | Standard | BLX | $240.00 | ORD-1057 has had no tracking update for 48 hours 5 minutes |
| SLA-ORD-1050 | Lumen Office Supply | Standard | UNKNOWN | $114.00 | ORD-1050 is 3 days past its promised date and still not delivered |
| SLA-ORD-1051 | Pinecrest Hardware | Standard | NSF | $104.00 | ORD-1051 is 2 days past its promised date and still not delivered |
| STALL-ORD-1040 | Halcyon Medical Supply | Enterprise | CPL | $0.00 | ORD-1040 has had no tracking update for 140 hours 30 minutes |

## Data quality

- Quarantined (unreadable) records: 21. By system: billing 8, erp 6, tracking 7.
- By reason: MISSING_FIELD 4, BAD_AMOUNT 3, CONFLICTING_DUPLICATE 3, BAD_TIMESTAMP 2, BAD_DATE 1, BAD_JSON 1, BAD_ROW_SHAPE 1, BAD_STATUS 1, BAD_TIER 1, CURRENCY_MISMATCH 1, MISSING_CURRENCY 1, NON_POSITIVE_AMOUNT 1, UNKNOWN_CURRENCY 1.
- Exact duplicates skipped: erp/orders_export.csv 2, erp/orders_late_batch.json 6, tracking/webhooks.jsonl 11, billing/carrier_invoices.json 1, billing/carrier_invoices_dec.csv 3, billing/refund_claims.csv 1.
- Tracking events that arrived out of order: 10.
- Order IDs seen in tracking that are not in the ERP export: 6.
- Orders with no carrier code in the ERP: 7. Carrier recovered from tracking or invoices for 4; still unknown for 3.
- A quarantined record is in no total until it is fixed and replayed, so the totals can move in either direction as the quarantine is cleared. Example: correcting the one bad date on ORD-1002 (quarantine record 1) removes an orphan invoice and reveals a late delivery.

## What exists today (facts about this build)

- Reads the three systems from exported files (CSV, JSON, JSON lines). It has no live connection to SwiftShip's ERP, carriers or ledger.
- Loading is safe to repeat; unreadable records are quarantined with the reason and can be corrected and replayed from the dashboard.
- Four exception types with a dollar figure each, recomputed on every run; dashboard with filters and side-by-side records.
- Approve Dispute, Mark Resolved and Escalate are recorded in an audit log. Dispute and customer emails are drafted, not sent.

## What it assumes, and what only SwiftShip can confirm or provide

- Contract terms in `config/contract_terms.json` are sample values: rate card for 4 carriers, penalty schedule, billing tolerance (2%, minimum $1.00), exchange rates.
- ERP dates have no timezone and are treated as UTC; slash dates are read day first (03/12/2026 = 3 December).
- "Stalled" means more than 48 hours without a scan.
- The promised window closes at the end of the promised day in UTC. Customer contracts may say local time instead.
- Carrier liability is not modelled. The SLA figure is what SwiftShip owes its customers; whether a carrier must reimburse any of it depends on the carrier contracts.
- Needs from SwiftShip IT: a scheduled ERP export or read access, the carriers' webhook feed, the billing ledger export, and a way to place a payment hold on a disputed invoice.

## Signals the ops team can watch (they exist in the dashboard today)

- Feed health, Live feed tab: hours since each carrier last sent an event. Alert when a carrier is silent for more than 24 hours.
  - NorthStar Freight: last event 27 Dec 2026 18:30 UTC, silent 11 hours 30 minutes.
  - BlueLine Express: last event 27 Dec 2026 14:56 UTC, silent 15 hours 4 minutes.
  - RedRock Haulage: last event 27 Dec 2026 21:45 UTC, silent 8 hours 15 minutes.
  - Coastal Parcel Lines: last event 27 Dec 2026 09:05 UTC, silent 20 hours 55 minutes.
- Quarantine backlog, Quarantine tab: 21 open now. Alert at 30 open records.
- A renamed column shows up as many records quarantined for the same "required column is missing" reason; the Quarantine tab offers a one-click rename and replay.

## Baselines for 30-day KPIs (today's values)

- Total at risk per 30 days: $16,724.61.
- SLA breach: $8,429.10 (15).
- Billing overcharge: $3,753.11 (14).
- Stalled shipment: $2,365.00 (5).
- Orphan or conflict: $2,177.40 (15).
- SLA breach rate: 33.3%.
- Carrier invoices checked against an ERP order and the contract by this run: 51 of 55 loaded. The other 4 name an order that is not in the ERP, so they are held, not checked. A further 7 invoice records are unreadable and wait in quarantine.
- Open quarantined records: 21.
- Stalled shipments open: 5.
