"""Read messy money into exact integer cents.

Rules, in plain words:
  * No sum is ever done in floating point. Amounts are Decimal while being read
    and whole cents (int) once stored. Every total in the project is a SUM of
    integer cents. (A JSON number arrives as a float; it is read back through
    its exact printed form, so 8200.0 becomes Decimal('8200.0'), never 8199.99.)
  * One rounding rule everywhere: half up to the nearest cent.
  * A currency is taken from a symbol or code written with the amount, or from
    the currency column. If the two disagree, or neither exists, the record is
    not guessed at: it goes to quarantine with the reason.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

from .config import to_cents


class ParseError(ValueError):
    """A value could not be read. `reason` is the exact text shown in quarantine."""

    def __init__(self, reason: str, code: str):
        super().__init__(reason)
        self.reason = reason
        self.code = code


MAX_AMOUNT = Decimal("1000000000")   # one billion, in any currency: anything larger is a data error, not an invoice
SYMBOLS = {"$": "USD", "€": "EUR", "£": "GBP", "₹": "INR"}
CODE_ALIASES = {"RS": "INR"}

# optional currency code, the number, optional currency code
_SHAPE = re.compile(r"^(?P<pre>[A-Za-z]{2,3}\.?)?\s*(?P<num>[-+]?[\d][\d.,\s]*)\s*(?P<post>[A-Za-z]{2,3})?$")


def parse_number(text: str) -> Decimal | None:
    """Turn '1,234.56', '1.234,56', '34,200', '412,5' or '1,23,456' into a Decimal.

    The conventions, stated so they can be checked with each feed:
      * a dot on its own is a decimal point: '1.234' is 1.234 (one dollar twenty-three after rounding)
      * two or more dots group thousands: '1.234.567'
      * a comma followed by exactly three digits groups thousands: '34,200'
      * a comma followed by one or two digits is a decimal comma: '412,5'
    Anything else (for example '1,2345' or '12,34,5') returns None and the record is quarantined.
    """
    s = text.replace(" ", "").replace("\u00a0", "")
    negative = s.startswith("-")
    s = s.lstrip("+-")
    if not s or not re.fullmatch(r"[\d.,]+", s):
        return None
    has_dot, has_comma = "." in s, "," in s
    if has_dot and has_comma:
        if s.rfind(".") > s.rfind(","):      # 1,234.56  -> comma groups thousands
            s = s.replace(",", "")
        else:                                 # 1.234,56  -> European decimal comma
            s = s.replace(".", "").replace(",", ".")
    elif has_comma:
        if re.fullmatch(r"\d{1,3}(,\d{3})+", s) or re.fullmatch(r"\d{1,2}(,\d{2})+,\d{3}", s):
            s = s.replace(",", "")           # 34,200 or Indian grouping 1,23,456
        elif re.fullmatch(r"\d+,\d{1,2}", s):
            s = s.replace(",", ".")          # 412,50 -> decimal comma
        else:
            return None
    elif has_dot and re.fullmatch(r"\d{1,3}(\.\d{3}){2,}", s):
        s = s.replace(".", "")               # 1.234.567 -> dots group thousands
    if not re.fullmatch(r"\d+(\.\d+)?", s):
        return None
    value = Decimal(s)
    return -value if negative else value


def parse_amount(raw, field: str = "amount") -> tuple:
    """Return (amount as Decimal, currency written with the amount or None)."""
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        raise ParseError(f"{field} is empty", "MISSING_FIELD")
    if isinstance(raw, bool):
        raise ParseError(f"{field} {raw!r} is not an amount of money", "BAD_AMOUNT")
    if isinstance(raw, (int, float)):
        try:
            value = Decimal(repr(raw))
        except InvalidOperation:
            value = Decimal("NaN")
        if not value.is_finite():
            raise ParseError(f"{field} {raw!r} is not an amount of money", "BAD_AMOUNT")
        return value, None

    original = str(raw).strip()
    text = re.sub(r"(?i)\bUS\s?\$", "$", original)      # 'US$ 5' and 'US $5' are dollars, not two currencies
    marker = None
    for symbol, code in SYMBOLS.items():
        if symbol in text:
            if marker and marker != code:
                raise ParseError(f"{field} '{original}' mixes two currencies", "BAD_AMOUNT")
            marker = code
            text = text.replace(symbol, " ")
    match = _SHAPE.match(text.strip())
    if not match:
        raise ParseError(f"{field} '{original}' is not an amount of money", "BAD_AMOUNT")
    for part in (match.group("pre"), match.group("post")):
        if part:
            code = part.rstrip(".").upper()
            code = CODE_ALIASES.get(code, code)
            if marker and marker != code:
                raise ParseError(f"{field} '{original}' mixes two currencies", "BAD_AMOUNT")
            marker = code
    value = parse_number(match.group("num"))
    if value is None:
        raise ParseError(f"{field} '{original}' is not an amount of money", "BAD_AMOUNT")
    return value, marker


def _currency_field(raw) -> str | None:
    if raw is None:
        return None
    text = str(raw).strip()
    if not text:
        return None
    if text in SYMBOLS:
        return SYMBOLS[text]
    code = text.rstrip(".").upper()
    return CODE_ALIASES.get(code, code)


@dataclass(frozen=True)
class Money:
    original: str      # the amount exactly as it was written
    currency: str      # ISO code
    amount: Decimal    # in that currency
    fx_rate: Decimal   # USD per 1 unit of that currency (contract rate)
    usd_cents: int     # converted and rounded half up


def read_money(raw_amount, raw_currency, fx: dict, field: str = "amount", default_currency: str | None = None) -> Money:
    """Read an amount and its currency, convert to USD cents at the contract rate.

    Raises ParseError (which becomes the quarantine reason) when the amount
    cannot be read, has no currency, has two that disagree, uses a currency
    with no agreed rate, or is not greater than zero.
    """
    amount, marker = parse_amount(raw_amount, field)
    original = str(raw_amount).strip()
    column = _currency_field(raw_currency)
    if marker and column and marker != column:
        raise ParseError(
            f"{field} '{original}' is written in {marker} but the currency column says {column}",
            "CURRENCY_MISMATCH",
        )
    currency = marker or column or default_currency
    if currency is None:
        raise ParseError(
            f"{field} '{original}' has no currency (no symbol or code, and the currency column is empty)",
            "MISSING_CURRENCY",
        )
    if currency not in fx:
        raise ParseError(f"currency '{currency}' has no agreed exchange rate", "UNKNOWN_CURRENCY")
    if amount <= 0:
        raise ParseError(f"{field} '{original}' must be greater than zero", "NON_POSITIVE_AMOUNT")
    if amount > MAX_AMOUNT:
        raise ParseError(f"{field} '{original[:40]}' is too large to be a real amount", "BAD_AMOUNT")
    rate = fx[currency]
    usd_cents = to_cents(amount * rate)
    if usd_cents < 1:
        raise ParseError(f"{field} '{original}' is less than one cent in USD, too small to be a real amount", "NON_POSITIVE_AMOUNT")
    return Money(original=original, currency=currency, amount=amount, fx_rate=rate, usd_cents=usd_cents)


def fmt(cents: int) -> str:
    """Integer cents to '$1,234.56'. Built from integers, so no float can creep in."""
    sign = "-" if cents < 0 else ""
    cents = abs(int(cents))
    return f"{sign}${cents // 100:,}.{cents % 100:02d}"


def fmt_rate(amount: Decimal) -> str:
    """A per-kg rate such as Decimal('1.10') to '$1.10'."""
    return fmt(to_cents(amount))
