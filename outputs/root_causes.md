# Root cause: the top 3 exceptions by dollar impact

Data as of 28 Dec 2026 06:00 UTC. Each write-up is filled in from the database by `swiftship/comms.py` and then checked against the database by `swiftship/grounding.py`; the check result is under each one.

## 1. SLA-ORD-1017: $2,250.00 (SLA breach, delivered late)

**What happened.** Order ORD-1017 for Vantage Auto Parts (Enterprise) was promised for 09 Dec 2026 and was delivered on 15 Dec 2026 11:21 UTC, 6 days late.

**Why.** RedRock Haulage picked it up on 06 Dec 2026 10:39 UTC, 3 days before the promised date. It was marked delayed at Memphis, TN on 07 Dec 2026 19:51 UTC and not scanned again until 14 Dec 2026 21:33 UTC: 169 hours 42 minutes without a scan. This is a pattern, not a one-off: 9 of the 9 RedRock Haulage orders that are late, overdue or stalled in this period stopped at Memphis, TN.

**What it costs.** ORD-1017 was promised by the end of 09 Dec 2026 and delivered 15 Dec 2026 11:21 UTC. Enterprise contract: 5% of the order value per day late, capped at 25%. 6 days late = 25% (the cap) x $9,000.00 = $2,250.00. Vantage Auto Parts has already filed CLM-3006 for $2,250.00 (late delivery).

**Invoiced against contract.** INV-20031 (RedRock Haulage, dated 16 Dec 2026): invoiced $575.00 against a contracted $575.00. Exact match.

**What happens next.** Credit $2,250.00 to Vantage Auto Parts under the contract, then put this timeline in front of RedRock Haulage at the next carrier review and ask them to cover it.

*Check: PASS: 4 IDs, 6 dollar figures and 8 dates checked, all match the database.*

## 2. BILL-INV-20022: $1,880.00 (Billing overcharge, billed twice)

**What happened.** Coastal Parcel Lines invoice INV-20022, dated 13 Dec 2026, bills $1,880.00 for order ORD-1018 (Tideline Outfitters). Tracking shows one shipment: picked up at Los Angeles, CA on 07 Dec 2026 11:46 UTC, delivered at Portland, OR on 10 Dec 2026 12:34 UTC.

**Why.** Coastal Parcel Lines issued a second invoice number for a shipment it had already billed on INV-20018; the memo on the second one reads "Re-issued invoice". The amount matches the contract price, so a rate check alone would not catch it: only comparing invoices for the same order does. It is not the only one: Coastal Parcel Lines has 3 exceptions of this kind in the period, $2,415.00 in total.

**What it costs.** INV-20018 dated 11 Dec 2026 already billed $1,880.00 for ORD-1018. INV-20022 dated 13 Dec 2026 bills $1,880.00 for the same order. Contract rate for Coastal Parcel Lines: $30.00 base + 1,480 kg x $1.25 per kg = $1,880.00. One shipment, one bill: the whole second invoice, $1,880.00, is disputed.

**Invoiced against contract.** INV-20018 (Coastal Parcel Lines, dated 11 Dec 2026): invoiced $1,880.00 against a contracted $1,880.00. Exact match. INV-20022 (Coastal Parcel Lines, dated 13 Dec 2026): a second bill for the same shipment, invoiced $1,880.00 against a contracted $1,880.00. The whole $1,880.00 is disputed.

**What happens next.** Do not pay INV-20022. Ask Coastal Parcel Lines for a credit note for $1,880.00 and check whether INV-20018 has already been paid.

*Check: PASS: 10 IDs, 14 dollar figures and 7 dates checked, all match the database.*

## 3. SLA-ORD-1048: $1,640.00 (SLA breach, past due, not delivered)

**What happened.** Order ORD-1048 for Vantage Auto Parts (Enterprise) was promised for 24 Dec 2026 and has still not been delivered as of 28 Dec 2026 06:00 UTC: 4 days late so far.

**Why.** RedRock Haulage picked it up on 21 Dec 2026 10:15 UTC, 3 days before the promised date. It was marked delayed at Memphis, TN on 23 Dec 2026 14:05 UTC and not scanned again until 25 Dec 2026 22:10 UTC: 56 hours 5 minutes without a scan. The last scan shows it in transit at Memphis, TN on 25 Dec 2026 22:10 UTC; nothing has come in for 55 hours 50 minutes. This is a pattern, not a one-off: 9 of the 9 RedRock Haulage orders that are late, overdue or stalled in this period stopped at Memphis, TN.

**What it costs.** ORD-1048 was promised by the end of 24 Dec 2026 and is not delivered as of 28 Dec 2026 06:00 UTC. The penalty grows each day until the cap. Enterprise contract: 5% of the order value per day late, capped at 25%. 4 days late = 20% x $8,200.00 = $1,640.00. No refund claim has been filed for it yet.

**Invoiced against contract.** INV-20043 (RedRock Haulage, dated 22 Dec 2026): invoiced $492.50 against a contracted $492.50. Exact match.

**What happens next.** Open a trace with RedRock Haulage today and give Vantage Auto Parts a firm delivery date. Each further day late adds $410.00, up to the cap of $2,050.00.

*Check: PASS: 3 IDs, 6 dollar figures and 9 dates checked, all match the database.*
