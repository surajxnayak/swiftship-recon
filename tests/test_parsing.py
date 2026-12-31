"""Money, dates, IDs: the messy formats the three systems send, and the ones we refuse."""
from datetime import date, datetime, timezone
from decimal import Decimal

import pytest

from swiftship import dates, money, normalize
from swiftship.config import load_terms
from swiftship.money import ParseError

FX = load_terms().fx


@pytest.mark.parametrize("raw, currency, cents", [
    ("455.84", "USD", 45584),
    ("$1,880.00", "", 188000),
    ("USD 455.84", None, 45584),
    ("455.84 USD", "", 45584),
    (455.84, "USD", 45584),
    (778, "USD", 77800),
    ("1,880.00", "USD", 188000),
    ("339.705", "USD", 33971),          # three decimals round half up
    ("339.704", "USD", 33970),
    ("€287,50", "", 31050),             # 287.50 EUR x 1.08
    ("1.234,56 EUR", None, 133332),     # European grouping: 1234.56 x 1.08 = 1333.3248
    ("£172.60", "GBP", 21748),          # 172.60 x 1.26 = 217.476
    ("₹34,200", "", 41040),             # 34200 x 0.012
    ("INR 41,250.00", "", 49500),
    ("Rs. 1,23,456", "", 148147),       # Indian grouping: 123456 x 0.012 = 1481.472
    ("412,5", "EUR", 44550),            # decimal comma
])
def test_money_formats_are_read_exactly(raw, currency, cents):
    assert money.read_money(raw, currency, FX).usd_cents == cents


@pytest.mark.parametrize("raw, currency, code", [
    ("TBD", "USD", "BAD_AMOUNT"),
    ("see email", "USD", "BAD_AMOUNT"),
    ("12 hundred", "USD", "BAD_AMOUNT"),
    ("1,234,56", "USD", "BAD_AMOUNT"),          # separators make no sense: refuse rather than guess
    ("", "USD", "MISSING_FIELD"),
    (None, "USD", "MISSING_FIELD"),
    ("1250", "", "MISSING_CURRENCY"),
    ("310.00", "XAU", "UNKNOWN_CURRENCY"),
    ("$450.00", "EUR", "CURRENCY_MISMATCH"),
    ("-120.00", "USD", "NON_POSITIVE_AMOUNT"),
    ("0", "USD", "NON_POSITIVE_AMOUNT"),
])
def test_money_that_cannot_be_trusted_is_refused(raw, currency, code):
    with pytest.raises(ParseError) as err:
        money.read_money(raw, currency, FX)
    assert err.value.code == code


def test_money_formatting_never_uses_floats():
    assert money.fmt(1672461) == "$16,724.61"
    assert money.fmt(5) == "$0.05"
    assert money.fmt(0) == "$0.00"
    assert money.fmt(-41000) == "-$410.00"
    assert money.fmt(100000000001) == "$1,000,000,000.01"


@pytest.mark.parametrize("raw", ["2026-12-03", "03/12/2026", "03-Dec-2026", "3 Dec 2026", "Dec 3, 2026", "December 3, 2026",
                                 "2026-12-03T00:00:00Z", "2026-12-03T00:00:00+05:30", "20261203", "2026/12/03", "03.12.2026"])
def test_date_formats(raw):
    assert dates.parse_date(raw, "promised_date") == date(2026, 12, 3)


def test_slash_dates_follow_the_configured_order():
    assert dates.parse_date("03/12/2026", "d", day_first=True) == date(2026, 12, 3)
    assert dates.parse_date("03/12/2026", "d", day_first=False) == date(2026, 3, 12)


@pytest.mark.parametrize("raw, code", [("31/11/2026", "BAD_DATE"), ("2026-02-30", "BAD_DATE"), ("TBD", "BAD_DATE"),
                                       ("03/12/26", "BAD_DATE"), ("", "MISSING_FIELD"), (None, "MISSING_FIELD")])
def test_bad_dates_are_refused(raw, code):
    with pytest.raises(ParseError) as err:
        dates.parse_date(raw, "promised_date")
    assert err.value.code == code


@pytest.mark.parametrize("raw", [
    "2026-12-03T14:05:00Z", "2026-12-03 14:05:00", "2026-12-03T14:05", "2026-12-03T19:35:00+05:30", "2026-12-03T08:05:00-06:00",
    "2026-12-03T19:35:00+0530", 1796306700, "1796306700", 1796306700000, "03/12/2026 14:05", "2026-12-03T14:05:00.250Z",
])
def test_timestamp_formats_all_mean_the_same_instant(raw):
    assert dates.parse_timestamp(raw, "event_time") == datetime(2026, 12, 3, 14, 5, tzinfo=timezone.utc)


@pytest.mark.parametrize("raw", ["2026-13-40T25:61:00Z", "yesterday 5pm", "32/13/2026 25:00", "", None, 12, True])
def test_bad_timestamps_are_refused(raw):
    with pytest.raises(ParseError):
        dates.parse_timestamp(raw, "event_time")


def test_ids_tiers_statuses_and_carriers():
    carriers = load_terms().carriers
    assert normalize.normalize_id(" ord-1017 ", "order_id") == "ORD-1017"
    assert normalize.normalize_id("ORD1017", "order_id") == "ORD-1017"
    assert normalize.normalize_id("inv-20022", "invoice_id") == "INV-20022"
    assert normalize.normalize_id("shp-77410", "order_id") == "SHP-77410"       # another system's ID is kept, not rejected
    assert normalize.normalize_tier("ENT") == "Enterprise" and normalize.normalize_tier(" std ") == "Standard"
    assert normalize.normalize_order_status("CANCELED") == "Cancelled" and normalize.normalize_order_status("open") == "Active"
    assert normalize.normalize_event_status("OUT_FOR_DELIVERY") == "OutForDelivery"
    assert normalize.normalize_event_status("in transit") == "InTransit"
    assert normalize.normalize_carrier("redrock haulage", carriers) == "RDR"
    assert normalize.normalize_carrier("nsf", carriers) == "NSF"
    assert normalize.normalize_carrier("N/A", carriers) is None and normalize.normalize_carrier("", carriers) is None
    for bad_call in (lambda: normalize.normalize_id("  ", "order_id"), lambda: normalize.normalize_tier("Platinum"),
                     lambda: normalize.normalize_event_status("Exception"), lambda: normalize.normalize_carrier("XPO", carriers)):
        with pytest.raises(ParseError):
            bad_call()


def test_contract_formulas_by_hand():
    terms = load_terms()
    assert terms.contracted_cents("NSF", 100_000) == 13000          # $40.00 + 100 kg x $0.90
    assert terms.contracted_cents("CPL", 1_480_000) == 188000       # $30.00 + 1,480 kg x $1.25
    assert terms.contracted_cents("BLX", 342_600) == 43186          # $55.00 + 342.6 x $1.10 = $431.86
    assert terms.tolerance_cents(13000) == 260                      # 2% of $130.00
    assert terms.tolerance_cents(4400) == 100                       # 2% would be $0.88: the $1.00 minimum applies
    assert terms.penalty_cents("Enterprise", 2, 480000) == 48000    # 5% x 2 days x $4,800.00
    assert terms.penalty_cents("Enterprise", 9, 480000) == 120000   # capped at 25%
    assert terms.penalty_cents("Standard", 9, 100000) == 10000      # capped at 10%
    assert terms.penalty_cents("Enterprise", 1, 33333) == 1667      # $16.6665 rounds half up to $16.67
    assert Decimal("1.08") == terms.fx["EUR"]


@pytest.mark.parametrize("raw", ["9999-12-31", "0001-01-01", "1999-12-31", "2100-01-01", "99991231", "31/12/9999"])
def test_dates_outside_2000_to_2099_are_refused_as_placeholders(raw):
    """9999-12-31 is how many systems write 'no date'. Treating it as a promise would be wrong, and adding a day to it would crash."""
    with pytest.raises(ParseError) as err:
        dates.parse_date(raw, "promised_date")
    assert err.value.code == "DATE_OUT_OF_RANGE" and "2000 to 2099" in err.value.reason


def test_dates_at_the_edges_of_the_window_are_accepted():
    assert dates.parse_date("2000-01-01", "d") == date(2000, 1, 1)
    assert dates.parse_date("2099-12-31", "d") == date(2099, 12, 31)


@pytest.mark.parametrize("raw", ["2026-12-20Tgarbage", "2026-12-20 x", "2026-12-20T", "2026-12-20T99"])
def test_a_date_followed_by_something_that_is_not_a_time_is_refused(raw):
    with pytest.raises(ParseError) as err:
        dates.parse_date(raw, "invoice_date")
    assert err.value.code == "BAD_DATE"


@pytest.mark.parametrize("raw, code", [
    ("9999-12-31T23:59:00-06:00", "DATE_OUT_OF_RANGE"),      # the offset would push it past the last possible date
    ("0001-01-01T00:00:00+05:30", "DATE_OUT_OF_RANGE"),      # ... or before the first
    ("9999-12-31T23:59:00Z", "DATE_OUT_OF_RANGE"),
    ("25/12/9999 15:11", "DATE_OUT_OF_RANGE"),
    (10 ** 400, "BAD_TIMESTAMP"),                            # too long to be a number of seconds
    (float("inf"), "BAD_TIMESTAMP"),
    (float("nan"), "BAD_TIMESTAMP"),
    (-5, "BAD_TIMESTAMP"),
    (4102444800, "BAD_TIMESTAMP"),                           # 2100-01-01 00:00:00 UTC: one second past the window
    (946684799, "BAD_TIMESTAMP"),                            # 1999-12-31 23:59:59 UTC
])
def test_timestamps_outside_the_window_are_refused_not_crashed_on(raw, code):
    with pytest.raises(ParseError) as err:
        dates.parse_timestamp(raw, "event_time")
    assert err.value.code == code


def test_timestamps_at_the_edges_of_the_window():
    assert dates.parse_timestamp(946684800, "t") == datetime(2000, 1, 1, tzinfo=timezone.utc)
    assert dates.parse_timestamp(4102444799, "t") == datetime(2099, 12, 31, 23, 59, 59, tzinfo=timezone.utc)


@pytest.mark.parametrize("raw, currency, cents", [("US$ 5", "USD", 500), ("US$5.50", None, 550), ("us $ 12", "", 1200),
                                                  ("0.005", "USD", 1), ("0.01", "USD", 1), (0.1 + 0.2, "USD", 30)])
def test_more_money_formats(raw, currency, cents):
    assert money.read_money(raw, currency, FX).usd_cents == cents


@pytest.mark.parametrize("raw, currency, code", [
    ("0.004", "USD", "NON_POSITIVE_AMOUNT"),       # rounds to no cents at all
    ("₹0.40", "INR", "NON_POSITIVE_AMOUNT"),       # 0.40 x 0.012 = $0.0048
    ("US$ 5", "EUR", "CURRENCY_MISMATCH"),
    ("999999999999999999999999999999", "USD", "BAD_AMOUNT"),
    (1e308, "USD", "BAD_AMOUNT"),
    (float("nan"), "USD", "BAD_AMOUNT"),
    (True, "USD", "BAD_AMOUNT"),
])
def test_more_money_that_is_refused(raw, currency, code):
    with pytest.raises(ParseError) as err:
        money.read_money(raw, currency, FX)
    assert err.value.code == code


def test_the_number_conventions_are_the_documented_ones():
    assert money.parse_number("1.234") == Decimal("1.234")          # a dot on its own is a decimal point
    assert money.parse_number("1.234.567") == Decimal("1234567")    # two dots group thousands
    assert money.parse_number("34,200") == Decimal("34200")         # comma + three digits groups thousands
    assert money.parse_number("412,5") == Decimal("412.5")          # comma + one or two digits is a decimal comma
    assert money.parse_number("1,2345") is None and money.parse_number("12,34,5") is None


def test_text_that_cannot_be_stored_is_made_storable():
    assert normalize.clean_text("Chicago \ud83d") == "Chicago ?"          # half of an emoji pair
    assert normalize.clean_text("a\x00b\tc") == "a b c"
    assert normalize.normalize_carrier("\x00", load_terms().carriers) is None
