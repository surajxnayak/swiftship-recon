"""Part C: a code check that the IDs, money and dates in a text match the database.

It works on any text (a template, an LLM answer, a hand-written document):

    1. pull out every ID                 ORD-1017, INV-20022, CLM-3002, SLA-ORD-1017 ...
    2. pull out every money figure       $1,880.00, USD 260.00, INR 41,250.00, EUR 287.50
    3. pull out every date and time      15 Dec 2026 11:21 UTC, December 15, 2026
    4. look each one up in the database

The check is built separately from the code that writes the text (comms.py). It
reads the tables directly, so a bug in a template cannot hide from it.

Three strengths of check:
  * scoped    for an email or a diagnosis about specific records. An ID must be one
              of those records, and a dollar figure on a line that names a record
              must belong to THAT record. This catches a right-looking number
              attached to the wrong invoice.
  * global    for documents (README, handover). Every ID and money figure must
              exist somewhere in the database or the contract terms.
  * same facts as the draft   for a text that started as a draft built from the
              database and was then changed, by a person editing an email or by an
              LLM rewriting a diagnosis. Every ID, money figure, date and every other
              number (days, percentages, weights, counts) must be the same as in the
              draft and in the same order. The words are free; the facts are not.

What no code check can do is judge wording: "has not been delivered" rewritten as
"has been delivered" contains no figure to compare. A person reads an email before
it is sent.
"""
from __future__ import annotations

import difflib
import json
import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import timedelta
from decimal import Decimal

from .config import load_terms, to_cents
from .dates import MONTH_ABBR, MONTHS, show_date, show_ts
from .money import ParseError, fmt, parse_amount
from .reconcile import get_as_of

BASE_PREFIXES = ["ORD", "INV", "EVT", "CLM"]
EXCEPTION_PREFIXES = ["SLA", "STALL", "BILL", "ORPH", "CONF"]
FOREIGN_CODES = ["EUR", "GBP", "INR"]

_NUM = r"(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?"
_MONTH = "|".join(sorted({name.capitalize() for name in MONTHS}, key=len, reverse=True))
_TIME = r"(?:,?\s(?:at\s)?(?P<hour{n}>\d{{1,2}}):(?P<minute{n}>\d{{2}})(?::\d{{2}})?(?:\s?UTC\b)?)?"

# Checked in this order; each match is blanked out before the next pattern runs, so nothing is counted twice.
EXCEPTION_ID_RE = re.compile(r"(?i)\b(?:" + "|".join(EXCEPTION_PREFIXES) + r")-[A-Z0-9][A-Z0-9._#-]*")
STAMP_RE = re.compile(
    r"\b(?:(?P<day1>\d{1,2})\s(?P<month1>" + _MONTH + r")\.?,?\s(?P<year1>\d{4})" + _TIME.format(n=1)
    + r"|(?P<month2>" + _MONTH + r")\.?\s(?P<day2>\d{1,2}),?\s(?P<year2>\d{4})" + _TIME.format(n=2) + r")", re.IGNORECASE)
FOREIGN_RE = re.compile(
    r"[€£₹]\s?\d[\d.,]*\d|[€£₹]\s?\d"
    r"|(?<![A-Za-z])(?:" + "|".join(FOREIGN_CODES) + r"|Rs\.?)\s?\d(?:[\d.,]*\d)?"
    r"|\d(?:[\d.,]*\d)?\s?(?:" + "|".join(FOREIGN_CODES) + r")\b(?!\s+per\b)", re.IGNORECASE)
MONEY_RE = re.compile(
    r"(?<![\w$])(?:US\s?\$|USD\s?|\$)\s?(?P<a>" + _NUM + r")"
    r"|(?<![\w.,])(?P<b>" + _NUM + r")\s?(?:USD\b|US\sdollars?\b|dollars?\b)(?!\s+(?:per|figures?)\b)", re.IGNORECASE)   # "6 dollar figures" is a count
NUMBER_RE = re.compile(r"(?<![\w.,])(?P<n>" + _NUM + r")(?P<pct>\s?%|\s?per\s?cent\b)?", re.IGNORECASE)
NUMBER_WORDS_RE = re.compile(
    r"\b(?:two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|thirteen|fourteen|fifteen|sixteen|seventeen|eighteen|"
    r"nineteen|twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety|hundred|thousand|million|billion|dozen)\b",
    re.IGNORECASE)


@dataclass
class Facts:
    """What a text is allowed to say."""
    ids: set = field(default_factory=set)
    amounts_by_id: dict = field(default_factory=dict)      # ID -> cents that belong to that record
    general_amounts: set = field(default_factory=set)      # cents allowed anywhere (totals, contract constants)
    stamps: set = field(default_factory=set)               # '04 Dec 2026' and '04 Dec 2026 16:40 UTC'
    foreign: set = field(default_factory=set)              # ('INR', Decimal('41250')): amounts as billed in another currency
    required_ids: set = field(default_factory=set)
    required_amounts: set = field(default_factory=set)
    prefixes: list = field(default_factory=lambda: list(BASE_PREFIXES))

    def add(self, record_id, *cents) -> None:
        if record_id is None:
            return
        self.ids.add(record_id)
        self.amounts_by_id.setdefault(record_id, set()).update(c for c in cents if c is not None)

    def all_scoped_amounts(self) -> set:
        merged = set(self.general_amounts)
        for values in self.amounts_by_id.values():
            merged |= values
        return merged


@dataclass
class Problem:
    line: int
    kind: str       # id | amount | date | missing | changed | added | words
    value: str
    message: str

    def __str__(self) -> str:
        where = f"line {self.line}: " if self.line else ""
        return f"{where}{self.value} {self.message}"


@dataclass
class CheckResult:
    ok: bool
    ids_checked: int
    amounts_checked: int
    stamps_checked: int
    problems: list
    foreign_checked: int = 0
    numbers_compared: int = 0      # other numbers compared with the draft (only in a "same facts as the draft" check)

    @property
    def nothing_to_check(self) -> bool:
        return not (self.ids_checked or self.amounts_checked or self.stamps_checked or self.foreign_checked or self.numbers_compared)

    def summary(self) -> str:
        def n(count: int, word: str) -> str:
            return f"{count} {word}" + ("" if count == 1 else "s")
        counted = f"{n(self.ids_checked, 'ID')}, {n(self.amounts_checked, 'dollar figure')} and {n(self.stamps_checked, 'date')}"
        if self.foreign_checked:
            counted += f" (plus {self.foreign_checked} foreign-currency amount{'' if self.foreign_checked == 1 else 's'})"
        if not self.ok:
            return f"FAIL: {len(self.problems)} mismatch(es) in {counted} checked."
        if self.nothing_to_check:
            return "NOTHING TO CHECK: this text contains no IDs, dollar figures or dates."
        extra = (f" The other numbers in it ({self.numbers_compared}) are the same as in the draft built from the database."
                 if self.numbers_compared else "")
        return f"PASS: {counted} checked, all match the database.{extra}"

    def as_dict(self) -> dict:
        return {"ok": self.ok, "ids_checked": self.ids_checked, "amounts_checked": self.amounts_checked,
                "dates_checked": self.stamps_checked, "problems": [str(p) for p in self.problems]}


# ---- pulling claims out of text ------------------------------------------------

@dataclass
class Token:
    kind: str        # id | usd | foreign | stamp | number
    value: object    # id: 'ORD-1017' | usd: cents (None if not whole cents) | foreign: ('INR', Decimal) or None | stamp: '04 Dec 2026 16:40 UTC' | number: '25%'
    shown: str       # as written in the text
    line: int
    position: int

    @property
    def key(self) -> str:
        """Normal form used to compare two texts fact by fact."""
        return f"{self.kind}:{self.value}"


def _cents(number: str):
    value = Decimal(number.replace(",", "")) * 100
    return int(value) if value == value.to_integral_value() else None


def _stamp_value(m) -> str | None:
    n = "1" if m.group("day1") else "2"
    month = MONTHS.get(m.group("month" + n).lower())
    day, year = int(m.group("day" + n)), int(m.group("year" + n))
    if month is None or not 1 <= day <= 31:
        return None
    text = f"{day:02d} {MONTH_ABBR[month - 1]} {year}"
    if m.group("hour" + n) is not None:
        text += f" {int(m.group('hour' + n)):02d}:{m.group('minute' + n)} UTC"
    return text


def tokens(text: str, prefixes=None, known_ids=()) -> list:
    """Every ID, money figure, date and other number in the text, in reading order.

    IDs are found by their shape (ORD-1017, SLA-ORD-1017). `known_ids` adds the IDs the database actually
    holds that do not have that shape (a carrier's invoice numbered X1, say), so they are recognised too."""
    prefixes = prefixes or BASE_PREFIXES
    record_re = re.compile(r"(?i)\b(?:" + "|".join(re.escape(p) for p in prefixes) + r")-\d+[A-Z0-9]*")
    unusual = sorted((i for i in known_ids if i and not record_re.fullmatch(i) and not EXCEPTION_ID_RE.fullmatch(i)), key=len, reverse=True)
    unusual_re = (re.compile(r"(?i)(?<![A-Z0-9._#-])(?:" + "|".join(re.escape(i) for i in unusual) + r")(?![A-Z0-9])") if unusual else None)
    starts = [0]
    for line in text.splitlines(keepends=True):
        starts.append(starts[-1] + len(line))
    found, work = [], text

    def line_of(position: int) -> int:
        low, high = 0, len(starts) - 1
        while low < high:                       # last line start that is <= position
            mid = (low + high + 1) // 2
            if starts[mid] <= position:
                low = mid
            else:
                high = mid - 1
        return low + 1

    def take(pattern, build) -> None:
        nonlocal work
        for m in pattern.finditer(work):
            token = build(m)
            if token is not None:
                kind, value, shown = token
                found.append(Token(kind, value, shown, line_of(m.start()), m.start()))
        work = pattern.sub(lambda m: " " * len(m.group(0)), work)

    def exception_id(m):
        shown = m.group(0).rstrip(".-_#")
        return ("id", shown.upper(), shown) if any(ch.isdigit() for ch in shown) else None   # 'SLA-related' is prose, not an ID

    def foreign(m):
        try:
            amount, code = parse_amount(m.group(0))
        except ParseError:
            return ("foreign", None, m.group(0))
        return ("foreign", (code, amount.normalize()), m.group(0))

    take(EXCEPTION_ID_RE, exception_id)
    if unusual_re:
        take(unusual_re, lambda m: ("id", m.group(0).upper(), m.group(0)))
    take(record_re, lambda m: ("id", m.group(0).upper(), m.group(0)))
    take(STAMP_RE, lambda m: ("stamp", _stamp_value(m), m.group(0)) if _stamp_value(m) else None)
    take(FOREIGN_RE, foreign)
    take(MONEY_RE, lambda m: ("usd", _cents(m.group("a") or m.group("b")), m.group(0)))
    take(NUMBER_RE, lambda m: ("number", str(Decimal(m.group("n").replace(",", "")).normalize()) + ("%" if m.group("pct") else ""),
                               m.group(0).strip()))
    return sorted(found, key=lambda t: t.position)


def extract_amounts(text: str) -> list:
    """Every dollar figure in the text ('$1,234.56', 'USD 260.00', '5 dollars'), as integer cents."""
    return [t.value for t in tokens(text) if t.kind == "usd" and t.value is not None]


def extract_ids(text: str, prefixes=None) -> list:
    """Exception IDs (SLA-ORD-1017) and record IDs (ORD-1017, INV-20022), upper-cased."""
    return [t.value for t in tokens(text, prefixes) if t.kind == "id"]


def extract_stamps(text: str) -> list:
    """Dates and times written in prose, in the report's own format: '15 Dec 2026' or '15 Dec 2026 11:21 UTC'."""
    return [t.value for t in tokens(text) if t.kind == "stamp"]


def other_numbers(text: str, prefixes=None) -> list:
    """Numbers that are not IDs, money or dates (percentages, counts, durations), as written. No database lookup is possible for these."""
    return [t.shown for t in tokens(text, prefixes) if t.kind == "number"]


# ---- the check -----------------------------------------------------------------

def check_text(text: str, facts: Facts, draft: str | None = None, forbid_new_number_words: bool = False) -> CheckResult:
    """Check a text against the database facts it is allowed to state.

    With `draft` (the text built from the database that this one started from), the text must also state
    exactly the same facts as the draft, in the same order: see compare_with_draft.
    """
    problems, ids_seen, amounts_seen, stamps_seen, foreign_seen = [], [], [], [], []
    everything = facts.all_scoped_amounts()
    known_ids = facts.ids | facts.required_ids
    found = tokens(text, facts.prefixes, known_ids)
    by_line = {}
    for token in found:
        by_line.setdefault(token.line, []).append(token)
    for number in sorted(by_line):
        line_tokens = by_line[number]
        line_ids = [t.value for t in line_tokens if t.kind == "id"]
        ids_seen += line_ids
        for record_id in line_ids:
            if record_id not in facts.ids:
                problems.append(Problem(number, "id", record_id, "is not a record this text is about (not found in the database scope)"))
        known = [record_id for record_id in line_ids if record_id in facts.amounts_by_id]
        if known:
            allowed = set(facts.general_amounts)
            for record_id in known:
                allowed |= facts.amounts_by_id[record_id]
        else:
            allowed = everything
        for token in line_tokens:
            if token.kind == "usd":
                amounts_seen.append(token.value)
                if token.value is None:
                    problems.append(Problem(number, "amount", token.shown, "is not a whole number of cents, so it cannot be a figure from the database"))
                elif token.value not in allowed:
                    if token.value in everything:
                        problems.append(Problem(number, "amount", fmt(token.value), "is in the database but does not belong to the record named on this line"))
                    else:
                        problems.append(Problem(number, "amount", fmt(token.value), "is not a figure in the database"))
            elif token.kind == "foreign":
                foreign_seen.append(token.value)
                if token.value not in facts.foreign:
                    problems.append(Problem(number, "amount", token.shown, "is not an amount billed in that currency on these records"))
            elif token.kind == "stamp":
                stamps_seen.append(token.value)
                if token.value not in facts.stamps:
                    problems.append(Problem(number, "date", token.value, "is not a date or time in the database for these records"))
    for record_id in sorted(facts.required_ids - set(ids_seen)):
        problems.append(Problem(0, "missing", record_id, "should be named in this text but is not"))
    for cents in sorted(facts.required_amounts - {a for a in amounts_seen if a is not None}):
        problems.append(Problem(0, "missing", fmt(cents), "should appear in this text but does not"))

    compared = 0
    if draft is not None:
        problems += compare_with_draft(text, draft, facts.prefixes, forbid_new_number_words, known_ids)
        compared = sum(1 for t in found if t.kind == "number")
    return CheckResult(not problems, len(ids_seen), len(amounts_seen), len(stamps_seen), problems, len(foreign_seen), compared)


def compare_with_draft(text: str, draft: str, prefixes=None, forbid_new_number_words: bool = False, known_ids=()) -> list:
    """Where `text` states a different fact from `draft`, the text that was built from the database.

    Every ID, money figure, date and every other number must be the same and in the same order.
    This is what catches a changed day count or percentage, two figures swapped between roles
    (invoiced and contracted), and a figure added or dropped. Wording is not compared.
    """
    ours, theirs = tokens(draft, prefixes, known_ids), tokens(text, prefixes, known_ids)
    problems = []
    if len(ours) == len(theirs):
        # the same number of facts: compare them position by position (this is what names both halves of a swap)
        for was, now in zip(ours, theirs):
            if was.key != now.key:
                problems.append(Problem(now.line, "changed", now.shown, f"appears where the draft built from the database has {was.shown}"))
    else:
        # facts were added or dropped: line the two texts up to say which
        matcher = difflib.SequenceMatcher(None, [t.key for t in ours], [t.key for t in theirs], autojunk=False)
        for tag, i1, i2, j1, j2 in matcher.get_opcodes():
            if tag == "equal":
                continue
            removed, added = ours[i1:i2], theirs[j1:j2]
            for index in range(max(len(removed), len(added))):
                was = removed[index] if index < len(removed) else None
                now = added[index] if index < len(added) else None
                if was and now:
                    problems.append(Problem(now.line, "changed", now.shown, f"appears where the draft built from the database has {was.shown}"))
                elif now:
                    problems.append(Problem(now.line, "added", now.shown, "is an extra figure: the draft built from the database has nothing at this point"))
                else:
                    problems.append(Problem(0, "missing", was.shown, "is stated in the draft built from the database but has been dropped from this text"))
    if forbid_new_number_words:
        allowed = Counter(w.lower() for w in NUMBER_WORDS_RE.findall(draft))
        used = Counter(w.lower() for w in NUMBER_WORDS_RE.findall(text))
        for word, count in sorted((used - allowed).items()):
            problems.append(Problem(0, "words", f"'{word}'", "is a number written in words that the draft does not use"
                                    + (f" ({count} times)" if count > 1 else "")))
    return problems


# ---- building the allowed facts straight from the tables ------------------------

def _stamp(facts: Facts, value) -> None:
    """Allow a stored date ('2026-12-04') or instant ('2026-12-04T16:40:00Z') in display form."""
    if not value:
        return
    if "T" in value:
        facts.stamps.add(show_ts(value))
        facts.stamps.add(show_date(value[:10]))
    else:
        facts.stamps.add(show_date(value))


def _foreign(facts: Facts, row) -> None:
    """Allow an invoice's or claim's amount as it was billed, when that was not in dollars."""
    if row["currency"] != "USD":
        try:
            amount, _ = parse_amount(row["amount_original"])
        except ParseError:          # cannot happen for a loaded row; a missing fact only makes the check stricter
            return
        facts.foreign.add((row["currency"], amount.normalize()))


def _id_prefixes(conn) -> list:
    """ORD, INV, EVT, CLM plus any other ID style present in the data (a carrier's own shipment numbers)."""
    prefixes = set(BASE_PREFIXES)
    for table, column in (("tracking_events", "order_id"), ("invoices", "order_id"), ("refund_claims", "order_id")):
        for row in conn.execute(f"SELECT DISTINCT {column} FROM {table}"):
            match = re.fullmatch(r"([A-Z]{2,5})-\d+", row[0] or "")
            if match:
                prefixes.add(match.group(1))
    return sorted(prefixes)


def _clock(conn, facts: Facts, terms) -> None:
    """The snapshot time and the follow-up deadlines counted from it."""
    as_of = get_as_of(conn)
    facts.stamps.add(show_ts(as_of))
    facts.stamps.add(show_date(as_of))
    for hours in (terms.customer_update_hours, terms.customer_escalation_hours):
        later = as_of + timedelta(hours=hours)
        facts.stamps.add(show_ts(later))
        facts.stamps.add(show_date(later))
    facts.stamps.add(show_date(as_of + timedelta(days=terms.carrier_reply_days)))
    window = conn.execute("SELECT MIN(order_date), MAX(order_date) FROM orders").fetchone()
    _stamp(facts, window[0])
    _stamp(facts, window[1])


def _contract_constants(facts: Facts, terms, carrier_codes) -> None:
    facts.general_amounts |= {0, terms.tolerance_min_cents}
    for code in carrier_codes:
        if code in terms.carriers:
            facts.general_amounts |= {terms.carriers[code].base_cents, to_cents(terms.carriers[code].per_kg_usd)}


def _add_order(conn, facts: Facts, order_id: str, terms) -> set:
    """Add everything the database holds about one order ID. Returns the carrier codes involved."""
    carriers = set()
    order = conn.execute("SELECT * FROM orders WHERE order_id = ?", (order_id,)).fetchone()
    derived = conn.execute("SELECT * FROM order_facts WHERE order_id = ?", (order_id,)).fetchone()
    order_amounts = set()
    if order:
        value = order["order_value_cents"]
        order_amounts |= {value, terms.penalty_cap_cents(order["tier"], value), terms.penalty_cents(order["tier"], 1, value)}
        _stamp(facts, order["order_date"])
        _stamp(facts, order["promised_date"])
        if order["carrier"]:
            carriers.add(order["carrier"])
    if derived:
        _stamp(facts, derived["sla_deadline"])
        order_amounts |= {derived["invoiced_cents"], derived["penalty_cap_cents"]}
        if derived["contracted_cents"] is not None:
            order_amounts.add(derived["contracted_cents"])
    facts.add(order_id, *order_amounts)

    for event in conn.execute("SELECT * FROM tracking_events WHERE order_id = ?", (order_id,)):
        facts.add(event["event_id"])
        _stamp(facts, event["event_time"])
        if event["carrier"]:
            carriers.add(event["carrier"])
    for inv in conn.execute("SELECT * FROM invoices WHERE order_id = ?", (order_id,)):
        amounts = {inv["amount_usd_cents"]}
        if order:
            contracted = terms.contracted_cents(inv["carrier"], order["weight_g"])
            amounts |= {contracted, abs(inv["amount_usd_cents"] - contracted), terms.tolerance_cents(contracted)}
        facts.add(inv["invoice_id"], *amounts)
        facts.add(order_id, *amounts)
        _stamp(facts, inv["invoice_date"])
        _foreign(facts, inv)
        carriers.add(inv["carrier"])
    for claim in conn.execute("SELECT * FROM refund_claims WHERE order_id = ?", (order_id,)):
        facts.add(claim["claim_id"], claim["amount_usd_cents"])
        facts.add(order_id, claim["amount_usd_cents"])
        _stamp(facts, claim["claim_date"])
        _foreign(facts, claim)
    for exc in conn.execute("SELECT * FROM exceptions WHERE order_id = ? OR subject_id = ?", (order_id, order_id)):
        evidence = json.loads(exc["evidence_json"])
        amounts = {exc["impact_cents"]} | {v for k, v in evidence.items() if k.endswith("_cents") and isinstance(v, int)}
        for record_id in (exc["exception_id"], exc["subject_id"], order_id):
            facts.add(record_id, *amounts)
        if exc["carrier"]:
            carriers.add(exc["carrier"])
    return carriers


def facts_for_orders(conn, order_ids, terms=None) -> Facts:
    """Scoped facts: only the records that belong to these orders."""
    terms = terms or load_terms()
    facts = Facts(prefixes=_id_prefixes(conn))
    carriers = set()
    for order_id in order_ids:
        carriers |= _add_order(conn, facts, order_id, terms)
    _contract_constants(facts, terms, carriers)
    _clock(conn, facts, terms)
    return facts


def facts_for_exception(conn, exception_id: str, terms=None) -> Facts:
    """Facts for a diagnosis of one exception: its order, plus the same-carrier pattern totals a diagnosis may quote."""
    terms = terms or load_terms()
    exc = conn.execute("SELECT * FROM exceptions WHERE exception_id = ?", (exception_id,)).fetchone()
    if exc is None:
        raise KeyError(f"no exception {exception_id}")
    facts = facts_for_orders(conn, [exc["order_id"] or exc["subject_id"]], terms)
    facts.add(exception_id, exc["impact_cents"])
    pattern = conn.execute(
        "SELECT COALESCE(SUM(impact_cents), 0) FROM exceptions WHERE carrier = ? AND subtype = ?", (exc["carrier"], exc["subtype"])
    ).fetchone()[0]
    facts.general_amounts |= {pattern}
    for row in conn.execute("SELECT COALESCE(SUM(impact_cents), 0) FROM exceptions WHERE carrier = ? AND type = ?", (exc["carrier"], exc["type"])):
        facts.general_amounts.add(row[0])
    facts.required_ids = {exc["subject_id"]} | ({exc["order_id"]} if exc["order_id"] else set())
    facts.required_amounts = {exc["impact_cents"]}
    return facts


def facts_for_carrier_dispute(conn, carrier: str, terms=None) -> Facts:
    """Facts for a dispute notice to one carrier: its unresolved billing exceptions and their totals."""
    terms = terms or load_terms()
    rows = conn.execute(
        "SELECT e.* FROM exceptions e LEFT JOIN exception_status s ON s.exception_id = e.exception_id"
        " WHERE e.type = 'BILLING_OVERCHARGE' AND e.carrier = ? AND COALESCE(s.status, 'Open') != 'Resolved'", (carrier,),
    ).fetchall()
    facts = facts_for_orders(conn, sorted({row["order_id"] for row in rows}), terms)
    _contract_constants(facts, terms, [carrier])
    facts.general_amounts.add(sum(row["impact_cents"] for row in rows))
    for subtype in {row["subtype"] for row in rows}:
        facts.general_amounts.add(sum(row["impact_cents"] for row in rows if row["subtype"] == subtype))
    facts.required_ids = {row["subject_id"] for row in rows}
    facts.required_amounts = {sum(row["impact_cents"] for row in rows)}
    return facts


def facts_for_customer_update(conn, order_id: str, terms=None) -> Facts:
    facts = facts_for_orders(conn, [order_id], terms)
    facts.required_ids = {order_id}
    for row in conn.execute("SELECT impact_cents FROM exceptions WHERE order_id = ? AND type = 'SLA_BREACH'", (order_id,)):
        facts.required_amounts.add(row[0])
    return facts


def facts_for_scope(conn, scope: dict, terms=None) -> Facts:
    """Pick the right facts for a text, from the small 'scope' tag that comms.py attaches to it."""
    kind = scope["type"]
    if kind == "exception":
        return facts_for_exception(conn, scope["exception_id"], terms)
    if kind == "carrier_dispute":
        return facts_for_carrier_dispute(conn, scope["carrier"], terms)
    if kind == "customer_update":
        return facts_for_customer_update(conn, scope["order_id"], terms)
    if kind == "everything":
        return facts_for_everything(conn, terms)
    raise ValueError(f"unknown scope {kind}")


def facts_for_everything(conn, terms=None) -> Facts:
    """Global facts for documents: every ID, every stored amount, every total the reports quote."""
    terms = terms or load_terms()
    facts = Facts(prefixes=_id_prefixes(conn))
    amounts = {0, terms.tolerance_min_cents, terms.customer_estimate_cents}
    for carrier in terms.carriers.values():
        amounts |= {carrier.base_cents, to_cents(carrier.per_kg_usd)}

    for table, key, columns in (
        ("orders", "order_id", ["order_value_cents"]),
        ("invoices", "invoice_id", ["amount_usd_cents"]),
        ("refund_claims", "claim_id", ["amount_usd_cents"]),
        ("order_facts", None, ["invoiced_cents", "contracted_cents", "penalty_cap_cents"]),
        ("exceptions", "exception_id", ["impact_cents"]),
    ):
        for row in conn.execute(f"SELECT * FROM {table}"):
            if key:
                facts.ids.add(row[key])
            amounts |= {row[c] for c in columns if row[c] is not None}
    for row in conn.execute("SELECT event_id, order_id, event_time FROM tracking_events"):
        facts.ids |= {row["event_id"], row["order_id"]}
        _stamp(facts, row["event_time"])
    for table in ("invoices", "refund_claims"):
        facts.ids |= {row[0] for row in conn.execute(f"SELECT order_id FROM {table}")}
    for row in conn.execute("SELECT order_date, promised_date FROM orders"):
        _stamp(facts, row["order_date"])
        _stamp(facts, row["promised_date"])
    for row in conn.execute("SELECT sla_deadline FROM order_facts"):
        _stamp(facts, row[0])
    for row in conn.execute("SELECT invoice_date, currency, amount_original FROM invoices"):
        _stamp(facts, row[0])
        _foreign(facts, row)
    for row in conn.execute("SELECT claim_date, currency, amount_original FROM refund_claims"):
        _stamp(facts, row[0])
        _foreign(facts, row)
    for row in conn.execute("SELECT evidence_json FROM exceptions"):
        amounts |= {v for k, v in json.loads(row[0]).items() if k.endswith("_cents") and isinstance(v, int)}
    for row in conn.execute("SELECT o.tier, o.order_value_cents FROM orders o"):
        amounts.add(terms.penalty_cents(row["tier"], 1, row["order_value_cents"]))

    # every way the reports add the exceptions up
    total = conn.execute("SELECT COALESCE(SUM(impact_cents), 0) FROM exceptions").fetchone()[0]
    amounts.add(total)
    if terms.customer_estimate_cents > total:
        amounts.add(terms.customer_estimate_cents - total)
    for grouping in ("type", "subtype", "carrier", "tier", "fix_code", "type, carrier", "type, tier", "fix_code, carrier",
                     "fix_code, subtype", "carrier, subtype", "type, subtype, carrier"):
        for row in conn.execute(f"SELECT SUM(impact_cents) FROM exceptions GROUP BY {grouping}"):
            amounts.add(row[0])
    resolved = conn.execute(
        "SELECT COALESCE(SUM(e.impact_cents), 0) FROM exceptions e JOIN exception_status s ON s.exception_id = e.exception_id"
        " WHERE s.status = 'Resolved'"
    ).fetchone()[0]
    amounts |= {resolved, total - resolved}

    facts.general_amounts = amounts
    _clock(conn, facts, terms)
    return facts


def check_document(conn, text: str) -> CheckResult:
    """Global check for a document such as README.md or CUSTOMER_HANDOVER.md."""
    return check_text(text, facts_for_everything(conn))
