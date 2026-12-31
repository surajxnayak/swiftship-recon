"""Part A: bring messy data in safely.

    Nothing crashes      a bad record, a bad line or a bad file is caught and quarantined
    Nothing duplicates   natural primary keys + a fingerprint of the cleaned values
    Nothing disappears   every record ends up in exactly one of three places:
                         inserted, skipped as an exact duplicate (counted), or quarantined with the reason

One record takes this path (ingest_record):

    raw record -> map column names -> clean every field -> same key already loaded?
        every field readable, key is new      -> INSERT                      ("inserted")
        key exists with the same clean values -> skip                        ("duplicate")
        key exists with different values      -> quarantine, with the diff   ("quarantined")
        any field unreadable                  -> quarantine, with every reason
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

from . import config, db
from .config import load_terms
from .dates import iso, parse_date, parse_timestamp
from .money import ParseError, fmt, parse_number, read_money
from .normalize import (
    EXTRA_FIELDS_KEY,
    REQUIRED,
    clean_text,
    column_clashes,
    is_plain,
    map_columns,
    normalize_carrier,
    normalize_claim_reason,
    normalize_event_status,
    normalize_id,
    normalize_order_status,
    normalize_tier,
)

SOURCE_OF_KIND = {"orders": "erp", "events": "tracking", "invoices": "billing", "claims": "billing"}
TABLE_OF_KIND = {"orders": "orders", "events": "tracking_events", "invoices": "invoices", "claims": "refund_claims"}
KEY_OF_KIND = {"orders": "order_id", "events": "event_id", "invoices": "invoice_id", "claims": "claim_id"}

# The cleaned fields that decide "same record again" versus "same key, different story".
# Free-text fields (memo, notes, location) are left out on purpose.
IDENTITY_FIELDS = {
    "orders": ["customer", "tier", "status", "carrier_erp", "order_date", "promised_date", "order_value_cents", "weight_g"],
    "events": ["order_id", "carrier", "status", "event_time"],
    "invoices": ["order_id", "carrier", "currency", "amount_usd_cents", "invoice_date"],
    "claims": ["order_id", "currency", "amount_usd_cents", "reason", "claim_date"],
}


@dataclass
class Outcome:
    """What happened to one record."""
    result: str                 # inserted | duplicate | quarantined | already_quarantined | rejected | replaced
    kind: str
    key: str | None = None
    reason: str | None = None
    reason_code: str | None = None
    quarantine_id: int | None = None


MAX_WEIGHT_KG = 100_000   # heavier than any single shipment: a larger value is a data error
MAX_TEXT_LENGTH = 300     # customer names, locations, memos and notes: longer than this is a data error
MAX_REASON_LENGTH = 400   # one problem in a quarantine reason; a value quoted in it may be very long
MAX_FILE_TEXT = 200_000   # how much of an unreadable file is copied into quarantine (the file itself stays where it is)
csv.field_size_limit(16 * 1024 * 1024)   # the default (131,072 characters) would stop a whole file for one long field


class Rejected(Exception):
    def __init__(self, problems):
        super().__init__("; ".join(reason for reason, _ in problems))
        self.problems = problems


class _Problems:
    """Collects every problem in a record so the quarantine reason is complete, not just the first error."""

    def __init__(self):
        self.items = []

    def add(self, reason: str, code: str) -> None:
        reason = reason.encode("utf-8", "backslashreplace").decode("utf-8")   # a reason may quote a value that cannot be stored as written
        if len(reason) > MAX_REASON_LENGTH:
            reason = reason[: MAX_REASON_LENGTH - 3] + "..."
        self.items.append((reason, code))

    def attempt(self, fn, *args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except ParseError as err:
            self.add(err.reason, err.code)
            return None

    def finish(self) -> None:
        if self.items:
            raise Rejected(self.items)


def fingerprint(value) -> str:
    text = value.strip() if isinstance(value, str) else json.dumps(
        value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str
    )
    return hashlib.sha256(text.encode("utf-8", "backslashreplace")).hexdigest()


def _as_text(raw) -> str:
    """A record as storable text. Characters that cannot be stored as UTF-8 are escaped, never dropped."""
    text = raw if isinstance(raw, str) else json.dumps(raw, ensure_ascii=False, default=str)
    return text.encode("utf-8", "backslashreplace").decode("utf-8")


# ---- cleaning: raw record -> canonical values, or Rejected with every reason -------

def _columns(kind: str, raw: dict, problems: _Problems) -> dict:
    """Map column names and report any required column that is absent."""
    if EXTRA_FIELDS_KEY in raw:
        columns = len(raw) - 1
        values = columns + len(raw[EXTRA_FIELDS_KEY] or [])
        problems.add(
            f"row has {values} values but the file has {columns} columns (an unquoted comma is the usual cause)",
            "BAD_ROW_SHAPE",
        )
        problems.finish()   # the values are in the wrong columns, so checking them one by one would only add noise
    mapped, unknown = map_columns(kind, raw)
    for canonical, names in column_clashes(kind, raw):
        problems.add("columns " + " and ".join(f"'{name}'" for name in names) + f" both mean {canonical} but hold different values",
                     "AMBIGUOUS_COLUMNS")
    nested = [name for name, value in mapped.items() if not is_plain(value)]
    if nested:
        problems.add(", ".join(nested) + (" hold" if len(nested) > 1 else " holds")
                     + " a list, an object or true/false where text or a number is expected", "BAD_TYPE")
        problems.finish()
    missing = [name for name in REQUIRED[kind] if name not in mapped]
    if missing:
        plural = len(missing) > 1
        text = (
            f"required column{'s' if plural else ''} "
            + ", ".join(f"'{name}'" for name in missing)
            + (" are" if plural else " is")
            + " missing"
        )
        if unknown:
            text += f"; unrecognised column{'s' if len(unknown) > 1 else ''} in this record: " + ", ".join(
                f"'{name}'" for name in unknown
            )
        problems.add(text, "MISSING_COLUMN")
    return mapped


def _weight_g(raw) -> int:
    if raw is None or not str(raw).strip():
        raise ParseError("weight_kg is empty", "MISSING_FIELD")
    text = str(raw).strip().lower()
    if text.endswith("kg"):
        text = text[:-2].strip()
    value = parse_number(text)
    if value is None or value <= 0 or value > MAX_WEIGHT_KG:
        raise ParseError(f"weight_kg '{str(raw).strip()[:40]}' is not a weight between 0 and {MAX_WEIGHT_KG:,} kg", "BAD_WEIGHT")
    grams = int((value * 1000).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
    if grams < 1:
        raise ParseError(f"weight_kg '{str(raw).strip()[:40]}' is less than one gram, too small to be a real shipment", "BAD_WEIGHT")
    return grams


def _free_text(p: _Problems, row: dict, name: str) -> str | None:
    """A descriptive field: cleaned, and refused if it is implausibly long."""
    text = clean_text(row.get(name))
    if text is not None and len(text) > MAX_TEXT_LENGTH:
        p.add(f"{name} is {len(text):,} characters long (the limit is {MAX_TEXT_LENGTH})", "TEXT_TOO_LONG")
        return None
    return text


def _order_value(raw, terms) -> int:
    money = read_money(raw, None, terms.fx, field="order_value", default_currency="USD")
    if money.currency != "USD":
        raise ParseError(f"order_value '{money.original}' must be in USD", "CURRENCY_MISMATCH")
    return money.usd_cents


def clean_order(raw: dict, terms) -> dict:
    p = _Problems()
    row = _columns("orders", raw, p)
    out = {}
    if "order_id" in row:
        out["order_id"] = p.attempt(normalize_id, row["order_id"], "order_id")
    if "customer" in row:
        out["customer"] = _free_text(p, row, "customer")
        if clean_text(row["customer"]) is None:
            p.add("customer is empty", "MISSING_FIELD")
    if "customer_tier" in row:
        out["tier"] = p.attempt(normalize_tier, row["customer_tier"])
    if "status" in row:
        out["status"] = p.attempt(normalize_order_status, row["status"])
    out["carrier_erp"] = p.attempt(normalize_carrier, row.get("carrier"), terms.carriers)
    order_date = promised = None
    if "order_date" in row:
        order_date = p.attempt(parse_date, row["order_date"], "order_date", terms.day_first)
    if "promised_date" in row:
        promised = p.attempt(parse_date, row["promised_date"], "promised_date", terms.day_first)
    if order_date and promised and promised < order_date:
        p.add(f"promised_date {promised.isoformat()} is before order_date {order_date.isoformat()}", "DATE_ORDER")
    out["order_date"] = order_date.isoformat() if order_date else None
    out["promised_date"] = promised.isoformat() if promised else None
    if "order_value" in row:
        out["order_value_cents"] = p.attempt(_order_value, row["order_value"], terms)
    if "weight_kg" in row:
        out["weight_g"] = p.attempt(_weight_g, row["weight_kg"])
    p.finish()
    return out


def clean_event(raw: dict, terms) -> dict:
    p = _Problems()
    row = _columns("events", raw, p)
    out = {}
    if "event_id" in row:
        out["event_id"] = p.attempt(normalize_id, row["event_id"], "event_id")
    if "order_id" in row:
        out["order_id"] = p.attempt(normalize_id, row["order_id"], "order_id")
    if "status" in row:
        out["status"] = p.attempt(normalize_event_status, row["status"])
    if "event_time" in row:
        moment = p.attempt(parse_timestamp, row["event_time"], "event_time", terms.day_first)
        out["event_time"] = iso(moment) if moment else None
    out["carrier"] = p.attempt(normalize_carrier, row.get("carrier"), terms.carriers)
    out["location"] = _free_text(p, row, "location")
    p.finish()
    return out


def _money_fields(row: dict, terms, p: _Problems, out: dict) -> None:
    if "amount" not in row:
        return
    money = p.attempt(read_money, row["amount"], row.get("currency"), terms.fx)
    if money:
        out["amount_original"] = money.original
        out["currency"] = money.currency
        out["fx_rate"] = str(money.fx_rate)
        out["amount_usd_cents"] = money.usd_cents


def clean_invoice(raw: dict, terms) -> dict:
    p = _Problems()
    row = _columns("invoices", raw, p)
    out = {}
    if "invoice_id" in row:
        out["invoice_id"] = p.attempt(normalize_id, row["invoice_id"], "invoice_id")
    if "order_id" in row:
        out["order_id"] = p.attempt(normalize_id, row["order_id"], "order_id")
    if "carrier" in row:
        out["carrier"] = p.attempt(normalize_carrier, row["carrier"], terms.carriers)
        if out["carrier"] is None and not any(code == "UNKNOWN_CARRIER" for _, code in p.items):
            p.add("carrier is empty", "MISSING_FIELD")
    _money_fields(row, terms, p, out)
    if "invoice_date" in row:
        day = p.attempt(parse_date, row["invoice_date"], "invoice_date", terms.day_first)
        out["invoice_date"] = day.isoformat() if day else None
    out["memo"] = _free_text(p, row, "memo")
    p.finish()
    return out


def clean_claim(raw: dict, terms) -> dict:
    p = _Problems()
    row = _columns("claims", raw, p)
    out = {}
    if "claim_id" in row:
        out["claim_id"] = p.attempt(normalize_id, row["claim_id"], "claim_id")
    if "order_id" in row:
        out["order_id"] = p.attempt(normalize_id, row["order_id"], "order_id")
    out["customer"] = _free_text(p, row, "customer")
    _money_fields(row, terms, p, out)
    if "reason" in row:
        out["reason"] = p.attempt(normalize_claim_reason, row["reason"])
    if "claim_date" in row:
        day = p.attempt(parse_date, row["claim_date"], "claim_date", terms.day_first)
        out["claim_date"] = day.isoformat() if day else None
    out["notes"] = _free_text(p, row, "notes")
    p.finish()
    return out


CLEANERS = {"orders": clean_order, "events": clean_event, "invoices": clean_invoice, "claims": clean_claim}


# ---- storing --------------------------------------------------------------------

def _show(field: str, value) -> str:
    if field.endswith("_cents") and value is not None:
        return fmt(value)
    return "(empty)" if value is None else str(value)


def _differences(kind: str, existing, clean: dict) -> str:
    parts = []
    for field in IDENTITY_FIELDS[kind]:
        if existing[field] != clean.get(field):
            label = field.replace("_usd_cents", "").replace("_cents", "").replace("carrier_erp", "carrier")
            parts.append(f"{label} {_show(field, existing[field])} vs {_show(field, clean.get(field))}")
    return "; ".join(parts)


def _quarantine(conn, kind, source_file, source_row, raw_text, record_hash, problems) -> Outcome:
    reason = "; ".join(text for text, _ in problems)
    code = ",".join(dict.fromkeys(c for _, c in problems))
    seen = conn.execute(
        "SELECT quarantine_id FROM quarantine WHERE kind = ? AND record_hash = ?", (kind, record_hash)
    ).fetchone()
    if seen:
        return Outcome("already_quarantined", kind, None, reason, code, seen["quarantine_id"])
    cursor = conn.execute(
        "INSERT INTO quarantine (source, kind, source_file, source_row, record_hash, raw_text, reason, reason_code, quarantined_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (SOURCE_OF_KIND[kind], kind, source_file, source_row, record_hash, raw_text, reason, code, db.now_utc()),
    )
    return Outcome("quarantined", kind, None, reason, code, cursor.lastrowid)


def _insert(conn, kind: str, clean: dict, meta: dict) -> None:
    row = {**clean, **meta}
    if kind == "events":
        row["arrival_no"] = conn.execute("SELECT COALESCE(MAX(arrival_no), 0) + 1 FROM tracking_events").fetchone()[0]
    columns = ", ".join(row)
    marks = ", ".join("?" for _ in row)
    conn.execute(f"INSERT INTO {TABLE_OF_KIND[kind]} ({columns}) VALUES ({marks})", list(row.values()))


def ingest_record(conn, kind: str, raw, source_file: str, source_row: int, terms=None, quarantine_on_reject: bool = True) -> Outcome:
    """Load one record. Never raises for bad data: the outcome says what happened and why.

    `raw` is a dict (a parsed record) or a str (a line of text we have not parsed yet).
    With quarantine_on_reject=False a bad record is reported as "rejected" and not stored;
    the quarantine replay screen uses that so a failed fix does not create a second entry.

    The cleaners below turn every problem they know about into a plain-English reason. The
    try/except here is the last line of defence: a record that breaks them in a way nobody
    foresaw is still quarantined, with the error named, instead of stopping the load.
    """
    terms = terms or load_terms()
    try:
        return _ingest(conn, kind, raw, source_file, source_row, terms, quarantine_on_reject)
    except Exception as err:   # noqa: BLE001 - deliberate: nothing a single record contains may stop the batch
        reason = f"record could not be processed ({type(err).__name__})"
        if not quarantine_on_reject:
            return Outcome("rejected", kind, None, reason, "UNEXPECTED_ERROR")
        text = _as_text(raw)
        return _quarantine(conn, kind, source_file, source_row, text, fingerprint(text), [(reason, "UNEXPECTED_ERROR")])


def _ingest(conn, kind: str, raw, source_file: str, source_row: int, terms, quarantine_on_reject: bool) -> Outcome:
    if isinstance(raw, str):
        try:
            parsed = json.loads(raw)
        except (ValueError, RecursionError) as err:
            line = raw.strip()
            if isinstance(err, json.JSONDecodeError):
                why = f"line is not valid JSON: it breaks at character {err.pos} of {len(line)}"
            elif isinstance(err, RecursionError):
                why = "line is not usable JSON: it is nested too deeply to read"
            else:                                   # Python refuses to read a number with thousands of digits
                why = "line is not usable JSON: it contains a number too long to read"
            problems = [(why, "BAD_JSON")]
            if not quarantine_on_reject:
                return Outcome("rejected", kind, None, why, "BAD_JSON")
            line = _as_text(line)
            return _quarantine(conn, kind, source_file, source_row, line, fingerprint(line), problems)
        raw = parsed
    if not isinstance(raw, dict):
        text = _as_text(raw)
        problems = [("record is not a set of named fields (expected a JSON object)", "BAD_JSON")]
        if not quarantine_on_reject:
            return Outcome("rejected", kind, None, problems[0][0], "BAD_JSON")
        return _quarantine(conn, kind, source_file, source_row, text, fingerprint(text), problems)

    raw = {str(name): value for name, value in raw.items()}     # field names are always text from a file; make it so for any caller
    raw_text = _as_text(raw)
    record_hash = fingerprint(raw)
    try:
        clean = CLEANERS[kind](raw, terms)
    except Rejected as rejected:
        if not quarantine_on_reject:
            reason = "; ".join(text for text, _ in rejected.problems)
            code = ",".join(dict.fromkeys(c for _, c in rejected.problems))
            return Outcome("rejected", kind, None, reason, code)
        return _quarantine(conn, kind, source_file, source_row, raw_text, record_hash, rejected.problems)

    key_column = KEY_OF_KIND[kind]
    key = clean[key_column]
    norm_hash = fingerprint({name: clean.get(name) for name in [key_column] + IDENTITY_FIELDS[kind]})
    existing = conn.execute(f"SELECT * FROM {TABLE_OF_KIND[kind]} WHERE {key_column} = ?", (key,)).fetchone()
    if existing is not None:
        if existing["norm_hash"] == norm_hash:
            return Outcome("duplicate", kind, key)
        problems = [(
            f"{key_column} {key} is already loaded with different values: {_differences(kind, existing, clean)}",
            "CONFLICTING_DUPLICATE",
        )]
        if not quarantine_on_reject:
            return Outcome("rejected", kind, key, problems[0][0], "CONFLICTING_DUPLICATE")
        return _quarantine(conn, kind, source_file, source_row, raw_text, record_hash, problems)

    _insert(conn, kind, clean, {
        "source_file": source_file, "source_row": source_row, "raw_json": raw_text,
        "record_hash": record_hash, "norm_hash": norm_hash, "loaded_at": db.now_utc(),
    })
    return Outcome("inserted", kind, key)


def replace_record(conn, kind: str, raw, source_file: str, source_row: int, terms=None) -> tuple:
    """Load a record IN PLACE OF the version already stored under the same key: a correction.

    Used only when a person decides that a quarantined "conflicting duplicate" is the right version.
    The record goes through the same cleaning as any other. Returns (Outcome, the row it replaced):
      replaced   the stored version was swapped for this one
      inserted   nothing was stored under that key after all, so it was simply loaded
      duplicate  the stored version already has exactly these values; nothing to do
      rejected   it still cannot be read; nothing changed
    Never raises for bad data.
    """
    terms = terms or load_terms()
    try:
        if not isinstance(raw, dict):
            return Outcome("rejected", kind, None, "record is not a set of named fields (expected a JSON object)", "BAD_JSON"), None
        clean = CLEANERS[kind](raw, terms)
        key_column, table = KEY_OF_KIND[kind], TABLE_OF_KIND[kind]
        key = clean[key_column]
        norm_hash = fingerprint({name: clean.get(name) for name in [key_column] + IDENTITY_FIELDS[kind]})
        existing = conn.execute(f"SELECT * FROM {table} WHERE {key_column} = ?", (key,)).fetchone()
        if existing is not None and existing["norm_hash"] == norm_hash:
            return Outcome("duplicate", kind, key), existing
        if existing is not None:
            conn.execute(f"DELETE FROM {table} WHERE {key_column} = ?", (key,))
        _insert(conn, kind, clean, {
            "source_file": source_file, "source_row": source_row, "raw_json": _as_text(raw),
            "record_hash": fingerprint(raw), "norm_hash": norm_hash, "loaded_at": db.now_utc(),
        })
        return Outcome("replaced" if existing is not None else "inserted", kind, key), existing
    except Rejected as rejected:
        reason = "; ".join(text for text, _ in rejected.problems)
        return Outcome("rejected", kind, None, reason, ",".join(dict.fromkeys(c for _, c in rejected.problems))), None
    except Exception as err:   # noqa: BLE001 - deliberate, as in ingest_record
        return Outcome("rejected", kind, None, f"record could not be processed ({type(err).__name__})", "UNEXPECTED_ERROR"), None


def differences(kind: str, existing, clean_or_row) -> str:
    """The fields on which two versions of a record disagree, in words."""
    return _differences(kind, existing, clean_or_row)


# ---- reading files ----------------------------------------------------------------

def read_records(path: Path, file_format: str):
    """Yield (row number, raw record) from a csv, json or jsonl file.

    Rows that cannot even be split into a record are still yielded (as text, or with
    their surplus values attached) so that ingest_record can quarantine them.
    """
    text = Path(path).read_text(encoding="utf-8-sig", errors="replace")
    if file_format == "csv":
        rows = list(csv.reader(io.StringIO(text)))
        if not rows:
            return
        header = [name.strip() for name in rows[0]]
        for number, values in enumerate(rows[1:], start=2):
            if not any(value.strip() for value in values):
                continue  # a completely blank line carries no record
            record = dict(zip(header, values))
            for name in header[len(values):]:
                record[name] = None                      # short row: missing values are empty
            if len(values) > len(header):
                record[EXTRA_FIELDS_KEY] = values[len(header):]   # long row: keep the surplus
            yield number, record
    elif file_format == "jsonl":
        for number, line in enumerate(text.splitlines(), start=1):
            if line.strip():
                yield number, line
    elif file_format == "json":
        data = json.loads(text)
        if isinstance(data, dict):
            lists = [value for value in data.values() if isinstance(value, list)]
            data = lists[0] if len(lists) == 1 else [data]
        if not isinstance(data, list):
            raise ValueError("the file does not hold a list of records")
        for number, record in enumerate(data, start=1):
            yield number, record
    else:
        raise ValueError(f"unknown file format: {file_format}")


def ingest_records(conn, kind: str, file_label: str, records, batch: str, terms=None, note: str | None = None) -> dict:
    """Load many records from one file or feed. Returns the counts and writes one load_runs row."""
    terms = terms or load_terms()
    counts = {"seen": 0, "inserted": 0, "duplicate": 0, "quarantined": 0, "already_quarantined": 0}
    outcomes = []
    for row_number, raw in records:
        outcome = ingest_record(conn, kind, raw, file_label, row_number, terms)
        counts["seen"] += 1
        counts[outcome.result] += 1
        outcomes.append(outcome)
    if counts["seen"] == 0 and note is None:
        note = EMPTY_FILE_NOTE
    conn.execute(
        "INSERT INTO load_runs (batch, source, kind, file_name, loaded_at, seen, inserted, duplicates, quarantined, already_quarantined, note)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (batch, SOURCE_OF_KIND[kind], kind, file_label, db.now_utc(), counts["seen"], counts["inserted"],
         counts["duplicate"], counts["quarantined"], counts["already_quarantined"], note),
    )
    return {"batch": batch, "kind": kind, "file": file_label, **counts, "outcomes": outcomes}


def advance_as_of(conn, exported_at: str) -> str:
    """The reconciliation clock is the newest export time we have loaded, never the wall clock."""
    current = db.get_meta(conn, "as_of")
    if current is None or exported_at > current:
        db.set_meta(conn, "as_of", exported_at)
        return exported_at
    return current


EMPTY_FILE_NOTE = "no records in this file"
UNREADABLE_FILE_NOTE = "file could not be read"


class BatchError(ValueError):
    """The batch's own control file (manifest.json) is missing or wrong, so nothing in it can be loaded."""


def read_manifest(batch_dir) -> dict:
    """Read and check manifest.json. A broken manifest is reported in plain words, not as a stack trace."""
    path = Path(batch_dir) / "manifest.json"
    try:
        manifest = json.loads(path.read_text(encoding="utf-8-sig"))
    except OSError as err:
        raise BatchError(f"{path} could not be opened ({type(err).__name__})") from None
    except (ValueError, RecursionError):
        raise BatchError(f"{path} is not valid JSON") from None
    if not isinstance(manifest, dict) or not isinstance(manifest.get("files"), list) or not manifest.get("batch"):
        raise BatchError(f"{path} must name the batch and list its files")
    try:
        manifest["exported_at"] = iso(parse_timestamp(manifest.get("exported_at"), "exported_at"))
    except ParseError as err:
        raise BatchError(f"{path}: {err.reason}") from None
    for entry in manifest["files"]:
        if (not isinstance(entry, dict) or entry.get("kind") not in TABLE_OF_KIND
                or entry.get("format") not in ("csv", "json", "jsonl") or not isinstance(entry.get("path"), str)):
            raise BatchError(f"{path}: every file needs a path, a kind ({', '.join(TABLE_OF_KIND)}) and a format (csv, json, jsonl)")
    return manifest


def _unreadable_file(conn, batch: str, entry: dict, path: Path, err: Exception) -> dict:
    """A whole file we cannot open or parse is quarantined as one record and logged: nothing crashes, nothing is lost."""
    try:
        body = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        body = ""
    reason = f"file {entry['path']} could not be read ({type(err).__name__}); none of its records were loaded"
    if len(body) > MAX_FILE_TEXT:
        reason += f". Only the first {MAX_FILE_TEXT:,} of its {len(body):,} characters are copied here; the file itself is untouched"
    reason += ". Correct the file and load the batch again: loading twice is safe"
    text = _as_text(body[:MAX_FILE_TEXT]) or entry["path"]
    outcome = _quarantine(conn, entry["kind"], entry["path"], 0, text, fingerprint(entry["path"] + "\n" + body), [(reason, "BAD_FILE")])
    counts = {"seen": 1, "inserted": 0, "duplicate": 0, "quarantined": int(outcome.result == "quarantined"),
              "already_quarantined": int(outcome.result == "already_quarantined")}
    conn.execute(
        "INSERT INTO load_runs (batch, source, kind, file_name, loaded_at, seen, inserted, duplicates, quarantined, already_quarantined, note)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (batch, SOURCE_OF_KIND[entry["kind"]], entry["kind"], entry["path"], db.now_utc(), 1, 0, 0,
         counts["quarantined"], counts["already_quarantined"], UNREADABLE_FILE_NOTE),
    )
    return {"batch": batch, "kind": entry["kind"], "file": entry["path"], **counts, "outcomes": [outcome]}


def load_batch(conn, batch_dir, terms=None) -> list:
    """Load every file listed in a batch folder's manifest.json. Safe to call again and again."""
    batch_dir = Path(batch_dir)
    manifest = read_manifest(batch_dir)
    batch = str(manifest["batch"])
    summaries = []
    for entry in manifest["files"]:
        path = batch_dir / entry["path"]
        try:
            records = list(read_records(path, entry["format"]))
        except Exception as err:   # noqa: BLE001 - deliberate: one unreadable file must not stop the other feeds
            summaries.append(_unreadable_file(conn, batch, entry, path, err))
            continue
        summaries.append(ingest_records(conn, entry["kind"], entry["path"], records, batch, terms))
    advance_as_of(conn, manifest["exported_at"])
    return summaries


def seed_signature(seed_dir=None) -> str:
    """A fingerprint of the seed files. If the seed changes, the database built from the old one is stale."""
    seed_dir = Path(seed_dir or config.SEED_DIR)
    digest = hashlib.sha256()
    for path in sorted(seed_dir.rglob("*")):
        if path.is_file():
            digest.update(path.relative_to(seed_dir).as_posix().encode("utf-8"))
            digest.update(path.read_bytes())
    return digest.hexdigest()[:16]


def load_seed(conn, terms=None) -> list:
    """Load the seed batch and remember which seed it was."""
    summaries = load_batch(conn, config.SEED_DIR, terms)
    db.set_meta(conn, "seed_signature", seed_signature())
    return summaries
