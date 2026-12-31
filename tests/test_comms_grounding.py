"""Part C: the words match the database, and the check that proves it can fail."""
import re

import pytest

from swiftship import comms, grounding, impact
from swiftship.money import fmt


def test_every_diagnosis_matches_the_database(seeded):
    for exc in impact.exceptions(seeded):
        piece = comms.diagnosis(seeded, exc["exception_id"])
        result = comms.check(seeded, piece)
        assert result.ok, (exc["exception_id"], [str(p) for p in result.problems])
        assert exc["subject_id"] in piece["text"] and fmt(exc["impact_cents"]) in piece["text"]
        labels = [label for label, _ in piece["sections"]]
        assert labels == ["What happened", "Why", "What it costs", "Invoiced against contract", "What happens next"]
        assert all(body.strip() for _, body in piece["sections"])


def test_top_three_root_causes_cite_order_timestamps_and_invoiced_against_contracted(seeded):
    top = comms.top_exceptions(seeded, 3)
    assert [e["exception_id"] for e in top] == ["SLA-ORD-1017", "BILL-INV-20022", "SLA-ORD-1048"]
    for exc in top:
        text = comms.diagnosis(seeded, exc["exception_id"])["text"]
        assert re.search(r"ORD-\d+", text)
        assert re.search(r"\d{2} [A-Z][a-z]{2} 2026 \d{2}:\d{2} UTC", text)
        assert re.search(r"invoiced \$[\d,]+\.\d{2} against a contracted \$[\d,]+\.\d{2}", text)
    late = comms.diagnosis(seeded, "SLA-ORD-1017")["text"]
    assert "Memphis, TN" in late and "169 hours 42 minutes" in late and "$2,250.00" in late and "CLM-3006" in late


def test_both_emails_match_the_database(seeded):
    dispute = comms.carrier_dispute_email(seeded)
    update = comms.customer_update_email(seeded)
    for email in (dispute, update):
        result = comms.check(seeded, email)
        assert result.ok, [str(p) for p in result.problems]
        assert result.ids_checked > 0 and result.amounts_checked > 0
        assert email["subject"] and email["to"] and "What happens next" in email["text"] or "next" in email["text"].lower()
    # the dispute goes to the carrier with the most disputed money and lists every one of its billing exceptions
    assert dispute["scope"] == {"type": "carrier_dispute", "carrier": "CPL"}
    listed = impact.exceptions(seeded, carriers=["CPL"], types=["BILLING_OVERCHARGE"])
    assert len(listed) == 5 and all(e["subject_id"] in dispute["text"] for e in listed)
    assert fmt(sum(e["impact_cents"] for e in listed)) == "$2,655.75" and "$2,655.75" in dispute["subject"]
    assert "04 Jan 2027" in dispute["text"]                       # snapshot + 7 days
    # the customer update is about the biggest breach that is still undelivered
    assert update["scope"] == {"type": "customer_update", "order_id": "ORD-1048"}
    for needle in ("ORD-1048", "Vantage Auto Parts", "$1,640.00", "$2,050.00", "25 Dec 2026 22:10 UTC", "29 Dec 2026 06:00 UTC"):
        assert needle in update["text"]


def test_customer_update_for_a_delivered_late_order(seeded):
    email = comms.customer_update_email(seeded, "ORD-1017")
    assert "6 days late" in email["text"] and "$2,250.00" in email["text"] and comms.check(seeded, email).ok


@pytest.mark.parametrize("old, new, expected", [
    ("$2,655.75", "$2,656.75", "is not a figure in the database"),                 # a total that is off by a dollar
    ("ORD-1018", "ORD-1081", "is not a record this text is about"),                # transposed digits in an ID
    ("INV-20022", "INV-20023", "is not a record this text is about"),              # a real invoice, but another carrier's
    ("Disputed: $355.00", "Disputed: $1,880.00", "does not belong to the record named on this line"),   # right number, wrong invoice
    ("11 Dec 2026", "12 Dec 2026", "is not a date or time in the database"),
])
def test_the_check_catches_a_tampered_email(seeded, old, new, expected):
    email = comms.carrier_dispute_email(seeded)
    facts = grounding.facts_for_scope(seeded, email["scope"])
    assert old in email["text"]
    result = grounding.check_text(email["text"].replace(old, new, 1), facts)
    assert not result.ok and any(expected in str(problem) for problem in result.problems), [str(p) for p in result.problems]


def test_the_check_notices_when_a_required_fact_is_left_out(seeded):
    email = comms.carrier_dispute_email(seeded)
    facts = grounding.facts_for_scope(seeded, email["scope"])
    without_total = email["text"].replace("$2,655.75", "the amount above")
    result = grounding.check_text(without_total, facts)
    assert not result.ok and any("should appear in this text" in str(p) for p in result.problems)
    without_invoice = "\n".join(line for line in email["text"].splitlines() if "INV-20009" not in line)
    assert any("INV-20009 should be named" in str(p) for p in grounding.check_text(without_invoice, facts).problems)


def test_extraction():
    text = "SLA-ORD-1017 and BILL-INV-20022: paid $1,880.00, then $55 and $0.75/kg on 15 Dec 2026 11:21 UTC; see ORD-1018 by 04 Jan 2027."
    assert grounding.extract_amounts(text) == [188000, 5500, 75]
    assert grounding.extract_ids(text) == ["SLA-ORD-1017", "BILL-INV-20022", "ORD-1018"]
    assert grounding.extract_stamps(text) == ["15 Dec 2026 11:21 UTC", "04 Jan 2027"]


def test_document_check_knows_every_total_and_rejects_invented_ones(seeded):
    good = ("Total at risk $16,724.61 across SLA breaches ($8,429.10), overcharges ($3,753.11), stalled shipments ($2,365.00) "
            "and unmatched records ($2,177.40). RedRock Haulage accounts for $6,073.50 of the SLA penalties. "
            "SwiftShip estimated $18,000 a month. See ORD-1017 and INV-20022, data as of 28 Dec 2026 06:00 UTC.")
    assert grounding.check_document(seeded, good).ok
    bad = grounding.check_document(seeded, "We found $16,742.61 at risk, mostly on ORD-1917.")
    assert not bad.ok and len(bad.problems) == 2


# ---- found by an independent review: errors the first version of the check let through ---------------------------------

def test_no_feed_status_code_reaches_a_reader(seeded):
    """PickedUp, InTransit and OutForDelivery are the carriers' feed codes. Customers, carriers and the VP get plain words."""
    texts = [comms.diagnosis(seeded, e["exception_id"])["text"] for e in impact.exceptions(seeded)]
    texts += [comms.carrier_dispute_email(seeded)["text"], comms.customer_update_email(seeded)["text"],
              comms.customer_update_email(seeded, "ORD-1017")["text"]]
    texts += [e["headline"] + " " + e["calculation"] for e in impact.exceptions(seeded)]
    for text in texts:
        assert not re.search(r"PickedUp|InTransit|OutForDelivery|scanned Delayed|flagged it Delayed|: Delivered | Delivered scan", text), text
    update = comms.customer_update_email(seeded)["text"]
    assert "- Last scan: in transit at Memphis, TN on 25 Dec 2026 22:10 UTC." in update
    assert "- The carrier marked it delayed at Memphis, TN on 23 Dec 2026 14:05 UTC." in update


def test_the_emails_do_not_contradict_themselves(seeded):
    update = comms.customer_update_email(seeded)["text"]
    assert "with that date, even if the carrier still has no answer" not in update
    assert "with the delivery date if the carrier has given one, and with what we are doing next if it has not" in update
    dispute = comms.carrier_dispute_email(seeded)["text"]
    assert "the invoices above are on hold" not in dispute                    # only the disputed amounts are held ...
    assert "the disputed amounts above are on hold" in dispute
    assert "including the contract amount on any invoice we dispute only in part" in dispute   # ... and the rest of INV-20009 is paid


EDITS_THE_DATABASE_CHECK_ALONE_MISSES = [
    # (email, text to find, replacement, what the comparison with the draft says)
    ("customer", "the credit is $1,640.00 today. It can rise to $2,050.00", "the credit is $2,050.00 today. It can rise to $1,640.00",
     "$2,050.00 appears where the draft built from the database has $1,640.00"),          # two real figures, swapped
    ("customer", "the credit is $1,640.00 today", "the credit is $8,200.00 today",
     "$8,200.00 appears where the draft built from the database has $1,640.00"),          # the order value in the credit's place
    ("customer", "it is 4 days late", "it is 9 days late", "9 appears where the draft built from the database has 4"),
    ("customer", "5% of the order value for each day late, up to 25%", "50% of the order value for each day late, up to 100%",
     "50% appears where the draft built from the database has 5%"),
    ("carrier", "INV-20022 bills $1,880.00 for order ORD-1018", "INV-20022 bills $1,880.00 for order ORD-1003",
     "ORD-1003 appears where the draft built from the database has ORD-1018"),            # a real order of this carrier, wrong line
    ("carrier", "INV-20009 bills $285.75 for order ORD-1006. Contract rate: $30.00 base + 200 kg x $1.25 per kg = $280.00",
     "INV-20009 bills $280.00 for order ORD-1006. Contract rate: $30.00 base + 200 kg x $1.25 per kg = $285.75",
     "$280.00 appears where the draft built from the database has $285.75"),              # invoiced and contracted swapped
    ("carrier", "by 04 Jan 2027.", "by 04 Jan 2027. Late fees of US$9,999.99 apply.", "US$9,999.99"),
    ("carrier", "by 04 Jan 2027.", "by 04 Jan 2027. Late fees of USD 9,999.99 apply.", "USD 9,999.99"),
    ("carrier", "by 04 Jan 2027.", "by 04 Jan 2027. Late fees of 9,999.99 dollars apply.", "9,999.99 dollars"),
    ("carrier", "by 04 Jan 2027.", "by 04 Jan 2027. Late fees of €9,999.99 apply.", "€9,999.99"),
    ("carrier", "for order ORD-1018", "for order ORD-1018 (see invoice 99999)", "99999"),
    ("carrier", "for order ORD-1018", "for order ORD-1018 (PO-55555)", "55555"),
    ("carrier", "for order ORD-1018", "for order ORD-1018A", "ORD-1018A"),
    ("carrier", "for order ORD-1018", "for order ord-1081", "ORD-1081"),                    # lower case is still an ID
    ("carrier", "by 04 Jan 2027.", "by January 9, 2027.", "09 Jan 2027"),
    ("carrier", "by 04 Jan 2027.", "by 9 Jan 2027.", "09 Jan 2027"),
    ("carrier", "by 04 Jan 2027.", "by 2027-01-09.", "2027"),
    ("carrier", "delivered 18 Dec 2026 14:28 UTC", "delivered 18 Dec 2026 23:59", "18 Dec 2026 23:59 UTC"),   # 'UTC' dropped, time changed
]


@pytest.mark.parametrize("which, old, new, expected", EDITS_THE_DATABASE_CHECK_ALONE_MISSES,
                         ids=[f"{c[0]}-{i}" for i, c in enumerate(EDITS_THE_DATABASE_CHECK_ALONE_MISSES)])
def test_an_edited_email_is_compared_with_the_draft_fact_by_fact(seeded, which, old, new, expected):
    email = comms.customer_update_email(seeded) if which == "customer" else comms.carrier_dispute_email(seeded)
    assert old in email["text"], old
    assert comms.check_edit(seeded, email, email["text"]).ok                    # untouched: passes
    result = comms.check_edit(seeded, email, email["text"].replace(old, new, 1))
    assert not result.ok and any(expected in str(problem) for problem in result.problems), [str(p) for p in result.problems]


def test_rewording_an_email_without_touching_a_figure_still_passes(seeded):
    email = comms.customer_update_email(seeded)
    reworded = email["text"].replace("We are sorry.", "Please accept our apologies.").replace("Hello", "Dear")
    result = comms.check_edit(seeded, email, reworded)
    assert result.ok and result.numbers_compared > 0 and "are the same as in the draft built from the database" in result.summary()


def test_an_amount_billed_in_another_currency_is_checked_too(seeded):
    exc = next(e for e in impact.exceptions(seeded) if "billed as" in e["calculation"])
    piece = comms.diagnosis(seeded, exc["exception_id"])
    result = comms.check(seeded, piece)
    assert result.ok and result.foreign_checked >= 1
    original = re.search(r"billed as (INR|EUR|GBP|[€£₹])\s?([\d.,]*\d)", piece["text"])
    assert original, piece["text"]
    wrong = piece["text"].replace(original.group(0), original.group(0)[:-1] + ("7" if original.group(0)[-1] != "7" else "8"), 1)
    bad = grounding.check_text(wrong, grounding.facts_for_scope(seeded, piece["scope"]))
    assert not bad.ok and any("is not an amount billed in that currency on these records" in str(p) for p in bad.problems)


def test_a_text_with_nothing_to_check_does_not_claim_a_pass(seeded):
    result = grounding.check_document(seeded, "SLA breach rate is 99.9% across 500 exceptions; 9 of 10 orders were late.")
    assert result.ok and result.nothing_to_check
    assert result.summary() == "NOTHING TO CHECK: this text contains no IDs, dollar figures or dates."
    assert grounding.other_numbers("SLA breach rate is 99.9% across 500 exceptions; 9 of 10 orders were late.") == ["99.9%", "500", "9", "10"]


def test_more_ways_of_writing_the_same_things_are_read():
    text = ("ord-1048 and ORD-1018A; US$9,999.99, USD 260.00, 1880.00 USD, 5 dollars, $1.234; INR 41,250.00 at 0.012 USD per INR; "
            "€287,50; December 15, 2026 at 11:21 UTC; 9 Jan 2027; SLA-related work; 6 dollar figures; 25%; 5 percent")
    found = grounding.tokens(text)
    assert [t.value for t in found if t.kind == "id"] == ["ORD-1048", "ORD-1018A"]                     # 'SLA-related' is prose
    assert [t.value for t in found if t.kind == "usd"] == [999999, 26000, 188000, 500, None]            # $1.234 is not whole cents
    assert [(t.value[0], str(t.value[1])) for t in found if t.kind == "foreign"] == [("INR", "4.125E+4"), ("EUR", "287.5")]
    assert [t.value for t in found if t.kind == "stamp"] == ["15 Dec 2026 11:21 UTC", "09 Jan 2027"]
    assert [t.value for t in found if t.kind == "number"] == ["0.012", "6", "25%", "5%"]                # the rate, the count, the percentages
