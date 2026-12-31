# SwiftShip: where the money is going

Data as of 28 Dec 2026 06:00 UTC. Orders placed 28 Nov 2026 to 27 Dec 2026 (30 days): 60 orders, 256 tracking events, 55 carrier invoices, 9 refund claims.

Every figure on this page is a SQL sum over whole cents (`swiftship/impact.py`). Nothing is estimated and nothing is typed by hand. Rebuild it with `python -m swiftship run`.

## Total at risk: $16,724.61 across 49 exceptions

### By exception type

| Exception type | Exceptions | $ at risk | Share | What this money is |
| --- | ---: | ---: | ---: | --- |
| SLA breach | 15 | $8,429.10 | 50.4% | Late-delivery penalties owed to customers under their contracts. |
| Billing overcharge | 14 | $3,753.11 | 22.4% | Money carriers billed above contract, twice, or for cancelled orders. It can be claimed back. |
| Stalled shipment | 5 | $2,365.00 | 14.1% | Further penalties that have not been incurred yet and can still be avoided by acting now. |
| Orphan or conflict | 15 | $2,177.40 | 13.0% | Bills and refund claims that match no order or contradict tracking. They should be held, not paid. |

### By carrier

| Carrier | Exceptions | $ at risk | Share |
| --- | ---: | ---: | ---: |
| RedRock Haulage (RDR) | 13 | $8,463.50 | 50.6% |
| Coastal Parcel Lines (CPL) | 11 | $3,710.35 | 22.2% |
| NorthStar Freight (NSF) | 12 | $2,813.00 | 16.8% |
| BlueLine Express (BLX) | 11 | $1,473.76 | 8.8% |
| No carrier on record (UNKNOWN) | 2 | $264.00 | 1.6% |

### By exception type and carrier

| Exception type | RDR | CPL | NSF | BLX | UNKNOWN | Total |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| SLA breach | $6,073.50 | $1,054.60 | $1,069.00 | $118.00 | $114.00 | $8,429.10 |
| Billing overcharge | $320.00 | $2,655.75 | $230.00 | $547.36 | $0.00 | $3,753.11 |
| Stalled shipment | $1,810.00 | $0.00 | $315.00 | $240.00 | $0.00 | $2,365.00 |
| Orphan or conflict | $260.00 | $0.00 | $1,199.00 | $568.40 | $150.00 | $2,177.40 |
| **Total** | $8,463.50 | $3,710.35 | $2,813.00 | $1,473.76 | $264.00 | $16,724.61 |

### By customer tier

| Tier | Exceptions | $ at risk |
| --- | ---: | ---: |
| Enterprise | 18 | $10,270.30 |
| Standard | 20 | $5,071.91 |
| Unknown | 11 | $1,382.40 |

"Unknown" tier means the record points at an order that is not in the ERP export, so there is no customer to read a tier from.

### By rule

| Exception type | Rule | Exceptions | $ at risk |
| --- | --- | ---: | ---: |
| SLA breach | Delivered late | 11 | $5,546.10 |
| SLA breach | Past due, not delivered | 4 | $2,883.00 |
| Billing overcharge | Billed twice | 4 | $2,735.00 |
| Stalled shipment | No tracking update | 5 | $2,365.00 |
| Orphan or conflict | Invoice with no ERP order | 4 | $1,232.40 |
| Orphan or conflict | Claim contradicts tracking | 2 | $795.00 |
| Billing overcharge | Bill for a cancelled order | 2 | $521.00 |
| Billing overcharge | Above contract rate | 8 | $497.11 |
| Orphan or conflict | Refund claim with no ERP order | 1 | $150.00 |
| Orphan or conflict | Cancelled in ERP, moved by carrier | 1 | $0.00 |
| Orphan or conflict | Scan after delivery | 1 | $0.00 |
| Orphan or conflict | Tracking with no ERP order | 6 | $0.00 |

## The 3 fixes worth the most money

Each exception belongs to exactly one fix, so the fixes add up to the total. Shares are rounded to one decimal place.

1. **Hold carriers to the delivery promise**: $8,429.10 across 15 exceptions (50.4% of the total). Made up of: delivered late $5,546.10 (11); past due, not delivered $2,883.00 (4). Largest share: RedRock Haulage, $6,073.50 (72.1% of this fix).
2. **Check every carrier invoice before it is paid**: $3,753.11 across 14 exceptions (22.4% of the total). Made up of: billed twice $2,735.00 (4); bill for a cancelled order $521.00 (2); above contract rate $497.11 (8). Largest share: Coastal Parcel Lines, $2,655.75 (70.8% of this fix).
3. **Chase any shipment that goes quiet for 48 hours**: $2,365.00 across 5 exceptions (14.1% of the total). Made up of: no tracking update $2,365.00 (5). Largest share: RedRock Haulage, $1,810.00 (76.5% of this fix).

The remaining fixes, listed so that the total is visible:

4. **Hold bills and refund claims that match no order or delivery**: $2,177.40 across 7 exceptions (13.0% of the total). Made up of: invoice with no ERP order $1,232.40 (4); claim contradicts tracking $795.00 (2); refund claim with no ERP order $150.00 (1). Largest share: NorthStar Freight, $1,199.00 (55.1% of this fix).
5. **Fix order and status mismatches at the source**: $0.00 across 8 exceptions (0.0% of the total). Made up of: cancelled in ERP, moved by carrier $0.00 (1); scan after delivery $0.00 (1); tracking with no ERP order $0.00 (6).

## SLA breach rate

15 of 45 orders with a known outcome breached their promised date: **33.3%**. "Known outcome" means delivered, or past the promised window; cancelled orders and orders still inside their window are left out.

| Tier | Breached | Known outcome | Breach rate |
| --- | ---: | ---: | ---: |
| Enterprise | 8 | 21 | 38.1% |
| Standard | 7 | 24 | 29.2% |

| Carrier | Breached | Known outcome | Breach rate |
| --- | ---: | ---: | ---: |
| BlueLine Express (BLX) | 1 | 10 | 10.0% |
| Coastal Parcel Lines (CPL) | 2 | 11 | 18.2% |
| NorthStar Freight (NSF) | 3 | 12 | 25.0% |
| RedRock Haulage (RDR) | 8 | 11 | 72.7% |
| No carrier on record (UNKNOWN) | 1 | 1 | 100.0% |

## Data quality

- 21 records could not be read and are in quarantine with the exact reason: billing 8, erp 6, tracking 7.
- Exact duplicates skipped on the first load: erp/orders_export.csv 2, erp/orders_late_batch.json 6, tracking/webhooks.jsonl 11, billing/carrier_invoices.json 1, billing/carrier_invoices_dec.csv 3, billing/refund_claims.csv 1.
- 10 tracking events arrived after a later event for the same order. Events are ordered by when they happened, so arrival order does not affect any result.
- 51 of the 55 loaded carrier invoices were checked against an ERP order and the contract. The other 4 name an order that is not in the ERP, so they are held as orphans.
- A quarantined record is in no total until it is fixed and replayed, so the totals can move in either direction as the quarantine is cleared.

### Loading the same batch twice

The pipeline loads the seed batch twice on every run to prove it is safe to repeat. The second pass inserts nothing: every record in it is either an exact duplicate of a loaded record or already in quarantine.

| File | Records | Inserted, 1st load | Duplicates skipped, 1st load | Quarantined, 1st load | Inserted, 2nd load | Newly quarantined, 2nd load |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| erp/orders_export.csv | 55 | 48 | 2 | 5 | 0 | 0 |
| erp/orders_late_batch.json | 19 | 12 | 6 | 1 | 0 | 0 |
| tracking/webhooks.jsonl | 274 | 256 | 11 | 7 | 0 | 0 |
| billing/carrier_invoices.json | 43 | 39 | 1 | 3 | 0 | 0 |
| billing/carrier_invoices_dec.csv | 23 | 16 | 3 | 4 | 0 | 0 |
| billing/refund_claims.csv | 11 | 9 | 1 | 1 | 0 | 0 |
