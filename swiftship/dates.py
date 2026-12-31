"""Read messy dates and timestamps. Everything is stored in UTC.

Two kinds of value:
  * ERP dates (order date, promised date) are calendar dates. If a time is
    attached we keep the date as written.
  * Tracking timestamps are instants. They are converted to UTC. A timestamp
    with no timezone is treated as UTC (an assumption to confirm with each
    carrier on Day 1).

Anything that does not match a listed format is rejected with the reason; we
never guess. Slash dates such as 03/12/2026 are read day-first because that is
how the ERP is configured (config: erp_slash_dates_are_day_first).

Only the years 2000 to 2099 are accepted. A date such as 9999-12-31 is how many
systems write "no date"; treating it as a real promise would be wrong, so it is
quarantined with that reason.
"""
from __future__ import annotations

import re
from datetime import date, datetime, timedelta, timezone

from .money import ParseError

UTC = timezone.utc
MONTHS = {
    "jan": 1, "january": 1, "feb": 2, "february": 2, "mar": 3, "march": 3,
    "apr": 4, "april": 4, "may": 5, "jun": 6, "june": 6, "jul": 7, "july": 7,
    "aug": 8, "august": 8, "sep": 9, "sept": 9, "september": 9, "oct": 10,
    "october": 10, "nov": 11, "november": 11, "dec": 12, "december": 12,
}
MONTH_ABBR = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]

MIN_YEAR, MAX_YEAR = 2000, 2099
_ZONE = r"(?:Z|[+-]\d{2}:?\d{2})"
# a date, optionally followed by a time of day (which is ignored: the date is kept as written)
_ISO_DATE = re.compile(r"^(\d{4})[-/](\d{1,2})[-/](\d{1,2})(?:[T ]\d{1,2}:\d{2}(?::\d{2}(?:\.\d+)?)?\s*" + _ZONE + r"?)?$")
_COMPACT = re.compile(r"^(\d{4})(\d{2})(\d{2})$")
_NUMERIC = re.compile(r"^(\d{1,2})[/\-.](\d{1,2})[/\-.](\d{4})$")
_DAY_MON = re.compile(r"^(\d{1,2})[ \-]([A-Za-z]{3,9})[ \-,]+(\d{4})$")
_MON_DAY = re.compile(r"^([A-Za-z]{3,9})\.? (\d{1,2}),? (\d{4})$")


def _check_year(year: int, field: str, original) -> None:
    if not (MIN_YEAR <= year <= MAX_YEAR):
        raise ParseError(
            f"{field} '{original}' is outside the years this pipeline accepts ({MIN_YEAR} to {MAX_YEAR}); "
            f"a year like this usually stands for 'no date'", "DATE_OUT_OF_RANGE")


def _build(year: int, month: int, day: int, field: str, original: str) -> date:
    try:
        built = date(year, month, day)
    except ValueError:
        raise ParseError(f"{field} '{original}' is not a real calendar date", "BAD_DATE") from None
    _check_year(year, field, original)
    return built


def parse_date(raw, field: str, day_first: bool = True) -> date:
    """Read a calendar date in any of the formats the ERP has been seen to send."""
    if raw is None or not str(raw).strip():
        raise ParseError(f"{field} is empty", "MISSING_FIELD")
    text = str(raw).strip()

    m = _ISO_DATE.match(text)
    if m:
        return _build(int(m.group(1)), int(m.group(2)), int(m.group(3)), field, text)
    m = _COMPACT.match(text)
    if m:
        return _build(int(m.group(1)), int(m.group(2)), int(m.group(3)), field, text)
    m = _NUMERIC.match(text)
    if m:
        first, second, year = int(m.group(1)), int(m.group(2)), int(m.group(3))
        day, month = (first, second) if day_first else (second, first)
        return _build(year, month, day, field, text)
    m = _DAY_MON.match(text)
    if m and m.group(2).lower() in MONTHS:
        return _build(int(m.group(3)), MONTHS[m.group(2).lower()], int(m.group(1)), field, text)
    m = _MON_DAY.match(text)
    if m and m.group(1).lower() in MONTHS:
        return _build(int(m.group(3)), MONTHS[m.group(1).lower()], int(m.group(2)), field, text)
    raise ParseError(f"{field} '{text}' is not in a recognised date format", "BAD_DATE")


_ISO_TS = re.compile(
    r"^(\d{4})-(\d{2})-(\d{2})[T ](\d{2}):(\d{2})(?::(\d{2})(?:\.\d+)?)?\s*(Z|[+-]\d{2}:?\d{2})?$"
)
_DMY_TS = re.compile(r"^(\d{1,2})/(\d{1,2})/(\d{4}) (\d{1,2}):(\d{2})(?::(\d{2}))?$")
_EPOCH_MIN, _EPOCH_MAX = 946684800, 4102444800  # 2000-01-01 00:00 UTC up to, not including, 2100-01-01 00:00 UTC


def _from_epoch(number, field: str, original) -> datetime:
    try:
        number = float(number)
        shown = str(original)[:40]
    except (OverflowError, ValueError):                          # a number with hundreds of digits
        number, shown = float("inf"), "a number too long to be a timestamp"
    seconds = number / 1000 if number >= _EPOCH_MAX else number  # 13-digit values are milliseconds
    if not (_EPOCH_MIN <= seconds < _EPOCH_MAX):                 # also false for NaN and infinity
        raise ParseError(f"{field} '{shown}' is not a date and time between {MIN_YEAR} and {MAX_YEAR}", "BAD_TIMESTAMP")
    return datetime.fromtimestamp(int(seconds), tz=UTC)


def parse_timestamp(raw, field: str, day_first: bool = True) -> datetime:
    """Read an instant and return it as an aware UTC datetime (whole seconds)."""
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        raise ParseError(f"{field} is empty", "MISSING_FIELD")
    if isinstance(raw, bool):
        raise ParseError(f"{field} {raw!r} is not in a recognised timestamp format", "BAD_TIMESTAMP")
    if isinstance(raw, (int, float)):
        return _from_epoch(raw, field, raw)
    text = str(raw).strip()
    if re.fullmatch(r"\d{10}|\d{13}", text):
        return _from_epoch(text, field, text)

    m = _ISO_TS.match(text)
    if m:
        year, month, day, hour, minute = (int(m.group(i)) for i in range(1, 6))
        second = int(m.group(6) or 0)
        zone = m.group(7)
        try:
            naive = datetime(year, month, day, hour, minute, second)
        except ValueError:
            raise ParseError(f"{field} '{text}' is not a real date and time", "BAD_TIMESTAMP") from None
        _check_year(year, field, text)          # before any offset arithmetic, which would overflow at the extremes
        if zone is None or zone == "Z":
            return naive.replace(tzinfo=UTC)
        sign = 1 if zone[0] == "+" else -1
        digits = zone[1:].replace(":", "")
        offset = timedelta(hours=int(digits[:2]), minutes=int(digits[2:]))
        return (naive - sign * offset).replace(tzinfo=UTC)

    m = _DMY_TS.match(text)
    if m:
        first, second_part, year = int(m.group(1)), int(m.group(2)), int(m.group(3))
        day, month = (first, second_part) if day_first else (second_part, first)
        try:
            moment = datetime(year, month, day, int(m.group(4)), int(m.group(5)), int(m.group(6) or 0), tzinfo=UTC)
        except ValueError:
            raise ParseError(f"{field} '{text}' is not a real date and time", "BAD_TIMESTAMP") from None
        _check_year(year, field, text)
        return moment

    raise ParseError(f"{field} '{text}' is not in a recognised timestamp format", "BAD_TIMESTAMP")


# ---- storage and display formats (one of each, used everywhere) ----------------

def iso(dt: datetime) -> str:
    """Storage format for instants: 2026-12-04T16:40:00Z."""
    return dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def from_iso(text: str) -> datetime:
    return datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)


def show_date(value) -> str:
    """Display format for dates: 04 Dec 2026."""
    d = value if isinstance(value, date) and not isinstance(value, datetime) else None
    if d is None:
        d = date.fromisoformat(value) if isinstance(value, str) else value.date()
    return f"{d.day:02d} {MONTH_ABBR[d.month - 1]} {d.year}"


def show_ts(value) -> str:
    """Display format for instants: 04 Dec 2026 16:40 UTC."""
    dt = from_iso(value) if isinstance(value, str) else value.astimezone(UTC)
    return f"{dt.day:02d} {MONTH_ABBR[dt.month - 1]} {dt.year} {dt.hour:02d}:{dt.minute:02d} UTC"


def show_duration(minutes: int) -> str:
    """Whole minutes to '55 hours 50 minutes' (exact, no rounding)."""
    hours, mins = divmod(int(minutes), 60)
    parts = []
    if hours:
        parts.append(f"{hours} hour{'' if hours == 1 else 's'}")
    if mins or not hours:
        parts.append(f"{mins} minute{'' if mins == 1 else 's'}")
    return " ".join(parts)
