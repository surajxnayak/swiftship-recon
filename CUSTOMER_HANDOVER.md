# Customer handover: SwiftShip Logistics

For: VP of Operations, SwiftShip Logistics

I took one month of your orders (28 Nov 2026 to 27 Dec 2026) and matched them against the carriers' tracking and bills. I
found 49 problems, with $16,724.61 at risk.

## 1. Diagnosis

Half of the money is late deliveries, and most of that comes from one carrier at one location.

| Where the money is going | Problems | At risk | What to do |
|---|---:|---:|---|
| Late deliveries: penalties you owe customers | 15 | $8,429.10 | Fix the cause so it stops next month |
| Carriers billing too much | 14 | $3,753.11 | Claim it back |
| Shipments with no update for over 48 hours | 5 | $2,365.00 | Call the carrier. This isn't lost yet |
| Records that don't match each other | 15 | $2,177.40 | Hold the bills and refund claims |

- **RedRock Haulage: $8,463.50.** All 9 of its late, overdue or stuck orders stopped at Memphis, TN. That's one problem to
  fix, not nine. Whether RedRock has to pay any of it back depends on your contract, which I haven't seen.
- **Coastal Parcel Lines: $2,655.75 in wrong bills.** It billed 3 shipments twice.
- **BlueLine Express: $261.36 in extra charges.** It added a surcharge that isn't in the contract to 5 bills.

**Monthly savings opportunity: up to $16,724.61**, if all four problems stop. You won't get all of it in the first month.
The fastest money is the $3,753.11 you can claim back and the $2,177.40 you can hold. You estimated $18,000.00 a month. My
figure only counts what shows up in the records, not the hours your team spends on spreadsheets.

## 2. Day 1 and the next 30 days

**What works today**

- The dashboard shows every problem with its dollar figure. Click one to see the order, the tracking and the bill side by
  side.
- Two emails are ready: a billing dispute to Coastal, and an update to Vantage Auto Parts about their late order, ORD-1048.
  Nothing sends by itself.
- Your team can approve a dispute, mark a problem resolved or escalate it. Each decision is saved with a name and a time.

**What doesn't work yet:** it reads exported files and isn't connected to your live systems. I used sample contract terms,
so the dollar figures will change when your real ones go in. The dashboard link is a public demo, so don't put real
customer data in it.

| Week | What happens | What I need from you |
|---|---|---|
| 1 | Send the Coastal dispute. Hold the 7 bills and refund claims that don't match. Chase the 5 quiet shipments. Raise Memphis with RedRock. | Your real contract terms, and one person who owns this |
| 2 | Orders load every day by themselves | IT: a daily ERP export, or read-only ERP access |
| 3 | Tracking and bills load the same way | IT: the carriers' tracking feed and the billing ledger export |
| 4 | Disputed bills are stopped before they're paid. The dashboard moves to a private server with a login. | IT and finance: a server, and a way to hold one bill |

## 3. Runbook

**A carrier's tracking feed goes down.** After 24 hours with no update, the Live feed tab shows "ALERT: feed may be down"
next to that carrier.

1. If only one carrier is silent, call that carrier. If all of them are, call your IT team.
2. Stop sending late-delivery emails and disputes for that carrier. Without tracking, an on-time order can look late.
3. Phone the carrier about any Enterprise order due that day, and update those customers yourself.
4. When the feed is back, ask for everything you missed and have IT load it. Loading the same file twice is safe.
5. Wait until the carrier shows "OK", then start sending again.

**Quarantined records pile up.** Quarantine is where a record waits when the system can't read it. Nothing is deleted.
There are 21 waiting today, and the dashboard warns you at 30.

1. Open the Quarantine tab every morning. Each record says exactly what is wrong with it.
2. Many records with the same reason usually means the sender changed their file. If a column was renamed, one button fixes
   all of those records. Then tell IT.
3. Fix the rest one by one. Look up the right value in the original system, correct it, and press "Replay into the
   pipeline". If a record is junk, write the reason and press "Dismiss".
4. Anything still there after 2 working days goes to the person who owns this on your team.
5. Until the list is clear, treat the totals as incomplete. Quarantined records aren't counted in them.

## 4. 30-day KPIs

| Measure | Today | Target by day 30 |
|---|---|---|
| Share of the $3,753.11 overbilling claimed back or held | None yet | All of it |
| Late orders | 33.3% (15 of 45) | Under 25% |
| Late orders with RedRock | 72.7% (8 of 11) | Under 40% |
| Bills checked against the contract | 51 of 55 | All, before they're paid |
| Shipments quiet for over 48 hours | 5 | None without a call the same day |
| Records in quarantine | 21 | Under 10 |

Watch the first one, because it's the first real money you'll see come back. **What happens next:** send the Coastal
dispute this week and share your real contract terms. I'll then run the numbers again and send you the new totals.
