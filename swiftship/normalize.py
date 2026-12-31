"""Small, fixed normalisation rules: column names, IDs, tiers, statuses, carriers.

Each rule is a lookup table, not a guess. A value that is not in the table is
rejected with the reason, and the record goes to quarantine.
"""
from __future__ import annotations

import re

from .money import ParseError

# ---- column names ---------------------------------------------------------------
# Different exports name the same column differently (order_id, orderId, "Order No").
# We squash a header to lowercase letters and digits and look it up here. A header
# that is not listed is NOT guessed: the row is quarantined naming the missing column.

COLUMN_ALIASES = {
    "orders": {
        "order_id": ["orderid", "orderno", "ordernumber", "order"],
        "customer": ["customer", "customername", "account", "accountname"],
        "customer_tier": ["customertier", "tier", "servicetier"],
        "carrier": ["carrier", "carriercode", "carriername"],
        "status": ["status", "orderstatus"],
        "order_date": ["orderdate", "createddate", "ordercreated"],
        "promised_date": ["promiseddate", "promiseddeliverydate", "promisedate", "promiseddelivery"],
        "order_value": ["ordervalue", "ordervalueusd", "ordertotal", "ordertotalusd"],
        "weight_kg": ["weightkg", "weight", "grossweightkg"],
    },
    "events": {
        "event_id": ["eventid", "id", "webhookid"],
        "order_id": ["orderid", "orderref", "orderreference", "shipmentref"],
        "carrier": ["carrier", "carriercode", "carriername"],
        "status": ["status", "eventtype", "event"],
        "event_time": ["eventtime", "timestamp", "occurredat", "eventtimestamp"],
        "location": ["location", "facility", "city"],
    },
    "invoices": {
        "invoice_id": ["invoiceid", "invoiceno", "invoicenumber"],
        "order_id": ["orderid", "orderref", "orderreference"],
        "carrier": ["carrier", "carriercode", "carriername"],
        "amount": ["amount", "invoiceamount", "total", "amountdue"],
        "currency": ["currency", "currencycode", "ccy"],
        "invoice_date": ["invoicedate", "date", "issuedate"],
        "memo": ["memo", "description", "note", "notes"],
    },
    "claims": {
        "claim_id": ["claimid", "claimno", "claimnumber"],
        "order_id": ["orderid", "orderref", "orderreference"],
        "customer": ["customer", "customername", "account"],
        "amount": ["amount", "claimamount", "refundamount"],
        "currency": ["currency", "currencycode", "ccy"],
        "reason": ["reason", "claimreason", "reasoncode"],
        "claim_date": ["claimdate", "date", "filedon"],
        "notes": ["notes", "note", "memo", "description"],
    },
}

REQUIRED = {
    "orders": ["order_id", "customer", "customer_tier", "status", "order_date", "promised_date", "order_value", "weight_kg"],
    "events": ["event_id", "order_id", "status", "event_time"],
    "invoices": ["invoice_id", "order_id", "carrier", "amount", "invoice_date"],
    "claims": ["claim_id", "order_id", "amount", "reason", "claim_date"],
}

EXTRA_FIELDS_KEY = "__extra_values__"  # where surplus CSV values are kept so nothing is lost


def squash(name) -> str:
    return re.sub(r"[^a-z0-9]", "", str(name).lower())


_LOOKUP = {
    kind: {alias: canonical for canonical, aliases in table.items() for alias in aliases}
    for kind, table in COLUMN_ALIASES.items()
}


def map_columns(kind: str, raw: dict) -> tuple:
    """Rename a raw record's keys to canonical names.

    Returns (record with canonical keys, list of keys we did not recognise).
    """
    lookup = _LOOKUP[kind]
    mapped, unknown = {}, []
    for key, value in raw.items():
        if key == EXTRA_FIELDS_KEY:
            continue
        canonical = lookup.get(squash(key))
        if canonical is None:
            unknown.append(str(key))
        elif canonical not in mapped:
            mapped[canonical] = value
    return mapped, unknown


FREE_TEXT_FIELDS = {"memo", "notes", "location"}   # descriptive only: never used to match, price or date a record


def column_clashes(kind: str, raw: dict) -> list:
    """Two columns in one record that mean the same field but disagree, e.g. orderId and order_id.

    Returns [(canonical field, [the raw column names])]. Picking one silently would be a guess,
    so the record is quarantined instead. Free-text fields are exempt.
    """
    lookup = _LOOKUP[kind]
    seen = {}
    for key, value in raw.items():
        canonical = lookup.get(squash(key)) if key != EXTRA_FIELDS_KEY else None
        if canonical is not None and canonical not in FREE_TEXT_FIELDS:
            seen.setdefault(canonical, []).append((str(key), value))
    clashes = []
    for canonical, pairs in seen.items():
        values = {str(value).strip().lower() for _, value in pairs if not is_blank(value)}
        if len(values) > 1:
            clashes.append((canonical, [name for name, _ in pairs]))
    return clashes


# ---- single values ----------------------------------------------------------------

NULLISH = {"", "n/a", "na", "nan", "none", "null", "-", "--", "tbd", "tbc", "unknown", "unassigned"}


def is_blank(value) -> bool:
    return value is None or str(value).strip().lower() in NULLISH


MAX_ID_LENGTH = 40


def is_plain(value) -> bool:
    """True for the kinds of value a field may hold: text, a number, or nothing. Lists, objects and true/false are not."""
    return value is None or (isinstance(value, (str, int, float)) and not isinstance(value, bool))


def clean_text(value) -> str | None:
    """Trim, collapse runs of spaces, and drop control characters. Empty text becomes None.

    A character that cannot be stored (half of an emoji pair, which some feeds emit) becomes '?'.
    The record as received is kept separately, escaped, so nothing is lost.
    """
    if value is None:
        return None
    text = str(value).encode("utf-8", "replace").decode("utf-8")
    text = re.sub(r"[\x00-\x1f\x7f]", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text or None


def normalize_id(raw, field: str) -> str:
    """Trim, uppercase, and write order IDs one way: ' ord1017 ' -> 'ORD-1017'.

    An ID in some other system's format is kept as written (it will simply fail
    to match an order and be raised as an orphan). An empty ID is an error.
    """
    if isinstance(raw, float):
        raise ParseError(f"{field} {raw!r} is a decimal number, not an ID", "BAD_ID")
    text = clean_text(raw)
    if text is None or is_blank(text):          # "null", "n/a", "-" and the like are not IDs
        raise ParseError(f"{field} is empty", "MISSING_FIELD")
    if len(text) > MAX_ID_LENGTH:
        raise ParseError(f"{field} is {len(text)} characters long (the limit is {MAX_ID_LENGTH})", "BAD_ID")
    text = text.upper()
    m = re.fullmatch(r"(ORD|INV|EVT|CLM)[\s\-_]?(\d+)", text)
    if m:
        return f"{m.group(1)}-{m.group(2)}"
    if not re.fullmatch(r"[A-Z0-9][A-Z0-9._#\-]*", text):
        raise ParseError(f"{field} '{text}' is not a usable ID (letters, digits, dot, dash, underscore and # only)", "BAD_ID")
    return text


TIER_MAP = {"enterprise": "Enterprise", "ent": "Enterprise", "standard": "Standard", "std": "Standard"}


def normalize_tier(raw) -> str:
    text = clean_text(raw)
    if text is None:
        raise ParseError("customer_tier is empty", "MISSING_FIELD")
    tier = TIER_MAP.get(text.lower())
    if tier is None:
        raise ParseError(f"customer_tier '{text}' is not Enterprise or Standard", "BAD_TIER")
    return tier


ORDER_STATUS_MAP = {
    "active": "Active", "open": "Active", "confirmed": "Active", "released": "Active", "shipped": "Active",
    "cancelled": "Cancelled", "canceled": "Cancelled", "void": "Cancelled",
}


def normalize_order_status(raw) -> str:
    text = clean_text(raw)
    if text is None:
        raise ParseError("status is empty", "MISSING_FIELD")
    status = ORDER_STATUS_MAP.get(text.lower())
    if status is None:
        raise ParseError(f"status '{text}' is not a known order status (Open or Cancelled)", "BAD_STATUS")
    return status


EVENT_STATUSES = ["PickedUp", "InTransit", "Delayed", "OutForDelivery", "Delivered"]
_EVENT_LOOKUP = {squash(s): s for s in EVENT_STATUSES}
_EVENT_LOOKUP.update({"pickup": "PickedUp", "collected": "PickedUp"})


def normalize_event_status(raw) -> str:
    text = clean_text(raw)
    if text is None:
        raise ParseError("status is empty", "MISSING_FIELD")
    status = _EVENT_LOOKUP.get(squash(text))
    if status is None:
        raise ParseError(f"status '{text}' is not one of {', '.join(EVENT_STATUSES)}", "BAD_STATUS")
    return status


CLAIM_REASONS = {
    "latedelivery": "late_delivery", "late": "late_delivery",
    "notdelivered": "not_delivered", "nondelivery": "not_delivered",
    "damaged": "damaged", "damage": "damaged",
    "billingerror": "billing_error",
}


def normalize_claim_reason(raw) -> str:
    text = clean_text(raw)
    if text is None:
        raise ParseError("reason is empty", "MISSING_FIELD")
    reason = CLAIM_REASONS.get(squash(text))
    if reason is None:
        raise ParseError(f"reason '{text}' is not a known claim reason", "BAD_REASON")
    return reason


def normalize_carrier(raw, carriers: dict) -> str | None:
    """Carrier code from a code or a full name. Blank-ish values become None (missing).

    A value that is neither blank nor a known carrier is an error: we cannot price
    or attribute a shipment for a carrier that is not in the contract rate card.
    """
    text = clean_text(raw)
    if text is None or is_blank(text):
        return None
    code = text.upper()
    if code in carriers:
        return code
    for known_code, carrier in carriers.items():
        if squash(carrier.name) == squash(text):
            return known_code
    raise ParseError(f"carrier '{text}' is not in the contract rate card", "UNKNOWN_CARRIER")
