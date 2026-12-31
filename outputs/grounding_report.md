# Grounding report: do the words match the database?

`swiftship/grounding.py` pulls every ID, every money figure and every date out of a text and looks each one up in the database. It is built separately from the code that writes the text, and it is scoped: a figure on a line that names a record must belong to that record.

## Texts shipped in outputs/

| Text | IDs checked | Dollar figures checked | Dates checked | Result |
| --- | ---: | ---: | ---: | --- |
| Root cause: SLA-ORD-1017 | 4 | 6 | 8 | PASS |
| Root cause: BILL-INV-20022 | 10 | 14 | 7 | PASS |
| Root cause: SLA-ORD-1048 | 3 | 6 | 9 | PASS |
| Email: carrier dispute notice | 13 | 24 | 9 | PASS |
| Email: customer update | 2 | 3 | 6 | PASS |

The dashboard can show a diagnosis for any exception. All 49 were generated and checked: 49 pass, 0 fail.

## Proof that the check can fail

A check that always passes proves nothing. Below, each email is corrupted on purpose in four different ways and checked again, the way the dashboard checks an email someone has edited: against the database, and against the draft that was built from the database. The second comparison is what catches the last two kinds of error, where every figure is still a real figure for that record.

**Email: carrier dispute notice, one dollar figure raised by $10.00:** FAIL: 2 mismatch(es) in 13 IDs, 24 dollar figures and 9 dates checked.
- line 1: $2,665.75 is not a figure in the database
- line 1: $2,665.75 appears where the draft built from the database has $2,655.75

**Email: carrier dispute notice, one order ID changed:** FAIL: 2 mismatch(es) in 13 IDs, 24 dollar figures and 9 dates checked.
- line 10: ORD-8018 is not a record this text is about (not found in the database scope)
- line 10: ORD-8018 appears where the draft built from the database has ORD-1018

**Email: carrier dispute notice, two dollar figures on one line swapped:** FAIL: 2 mismatch(es) in 13 IDs, 24 dollar figures and 9 dates checked.
- line 15: $30.00 appears where the draft built from the database has $285.75
- line 15: $285.75 appears where the draft built from the database has $30.00

**Email: carrier dispute notice, a number that is not money changed (5 to 10):** FAIL: 1 mismatch(es) in 13 IDs, 24 dollar figures and 9 dates checked.
- line 1: 10 appears where the draft built from the database has 5

**Email: customer update, one dollar figure raised by $10.00:** FAIL: 2 mismatch(es) in 2 IDs, 3 dollar figures and 6 dates checked.
- line 22: $8,210.00 is not a figure in the database
- line 22: $8,210.00 appears where the draft built from the database has $8,200.00

**Email: customer update, one order ID changed:** FAIL: 2 mismatch(es) in 2 IDs, 3 dollar figures and 6 dates checked.
- line 1: ORD-8048 is not a record this text is about (not found in the database scope)
- line 1: ORD-8048 appears where the draft built from the database has ORD-1048

**Email: customer update, two dollar figures on one line swapped:** FAIL: 2 mismatch(es) in 2 IDs, 3 dollar figures and 6 dates checked.
- line 22: $1,640.00 appears where the draft built from the database has $8,200.00
- line 22: $8,200.00 appears where the draft built from the database has $1,640.00

**Email: customer update, a number that is not money changed (4 to 9):** FAIL: 1 mismatch(es) in 2 IDs, 3 dollar figures and 6 dates checked.
- line 7: 9 appears where the draft built from the database has 4

## What the check does not do

It compares IDs, money, dates and numbers. It cannot judge wording: "has not been delivered" rewritten as "has been delivered" contains no figure to compare. The emails are drafts for a person to read before sending.
