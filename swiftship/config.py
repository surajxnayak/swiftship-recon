"""File paths and the contract terms that every rule depends on.

Nothing in the pipeline hard-codes a rate, a penalty or a threshold. They are all
read from config/contract_terms.json so SwiftShip can change a number without
touching code.
"""
from __future__ import annotations

import json
import os
import tempfile
from dataclasses import dataclass
from decimal import Decimal
from functools import lru_cache
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SEED_DIR = ROOT / "data" / "seed"
TERMS_PATH = ROOT / "config" / "contract_terms.json"
OUTPUT_DIR = ROOT / "outputs"

TIERS = ("Enterprise", "Standard")
UNKNOWN = "UNKNOWN"  # carrier bucket for records with no usable carrier


def db_path() -> Path:
    """Where the SQLite file lives.

    SWIFTSHIP_DB overrides it. Otherwise it sits in data/. If that folder is
    read-only (some hosts mount the repo read-only) we fall back to the temp dir.
    """
    override = os.environ.get("SWIFTSHIP_DB")
    if override:
        return Path(override)
    return _default_db_path()


@lru_cache(maxsize=1)
def _default_db_path() -> Path:
    preferred = ROOT / "data" / "swiftship.db"
    try:
        preferred.parent.mkdir(parents=True, exist_ok=True)
        probe = preferred.parent / ".write_test"
        probe.write_text("ok")
        probe.unlink()
        return preferred
    except OSError:
        return Path(tempfile.gettempdir()) / "swiftship.db"


def to_cents(amount: Decimal) -> int:
    """Dollars (Decimal) to whole cents, rounding half up. The only rounding rule in the project."""
    from decimal import ROUND_HALF_UP

    return int((amount * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


@dataclass(frozen=True)
class Carrier:
    code: str
    name: str
    base_cents: int
    per_kg_usd: Decimal
    billing_contact: str


@dataclass(frozen=True)
class SlaTerm:
    percent_per_day: Decimal
    cap_percent: Decimal


@dataclass(frozen=True)
class Terms:
    carriers: dict
    fx: dict
    tolerance_percent: Decimal
    tolerance_min_cents: int
    sla: dict
    stall_hours: int
    day_first: bool
    carrier_reply_days: int
    customer_update_hours: int
    customer_escalation_hours: int
    feed_silent_hours: int
    quarantine_backlog: int
    customer_estimate_cents: int

    # ---- the three money formulas, each used in exactly one place -------------

    def contracted_cents(self, carrier_code: str, weight_g: int) -> int:
        """Contract price of one shipment: base fee + weight x rate per kg."""
        carrier = self.carriers[carrier_code]
        variable = carrier.per_kg_usd * Decimal(weight_g) / Decimal(1000)
        return carrier.base_cents + to_cents(variable)

    def tolerance_cents(self, contracted_cents: int) -> int:
        """How far an invoice may sit above contract before we raise it."""
        by_percent = to_cents(Decimal(contracted_cents) * self.tolerance_percent / Decimal(10000))
        return max(self.tolerance_min_cents, by_percent)

    def penalty_percent(self, tier: str, days_late: int) -> Decimal:
        """Late-delivery penalty as a percent of order value: per-day rate, capped."""
        term = self.sla[tier]
        return min(term.cap_percent, term.percent_per_day * days_late)

    def penalty_cents(self, tier: str, days_late: int, order_value_cents: int) -> int:
        return percent_of(order_value_cents, self.penalty_percent(tier, days_late))

    def penalty_cap_cents(self, tier: str, order_value_cents: int) -> int:
        return percent_of(order_value_cents, self.sla[tier].cap_percent)


def percent_of(cents: int, percent: Decimal) -> int:
    """percent % of an amount in cents, rounded half up to a whole cent."""
    return to_cents(Decimal(cents) * percent / Decimal(10000))


@lru_cache(maxsize=4)
def load_terms(path: str = str(TERMS_PATH)) -> Terms:
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    carriers = {
        code: Carrier(
            code=code,
            name=c["name"],
            base_cents=to_cents(Decimal(c["base_usd"])),
            per_kg_usd=Decimal(c["per_kg_usd"]),
            billing_contact=c["billing_contact"],
        )
        for code, c in raw["carriers"].items()
    }
    sla = {
        tier: SlaTerm(Decimal(t["percent_per_day"]), Decimal(t["cap_percent"]))
        for tier, t in raw["sla_penalty"].items()
    }
    return Terms(
        carriers=carriers,
        fx={code: Decimal(rate) for code, rate in raw["fx_rates_to_usd"].items()},
        tolerance_percent=Decimal(raw["billing_tolerance"]["percent"]),
        tolerance_min_cents=to_cents(Decimal(raw["billing_tolerance"]["minimum_usd"])),
        sla=sla,
        stall_hours=int(raw["stall_threshold_hours"]),
        day_first=bool(raw["erp_slash_dates_are_day_first"]),
        carrier_reply_days=int(raw["follow_up"]["carrier_reply_days"]),
        customer_update_hours=int(raw["follow_up"]["customer_update_hours"]),
        customer_escalation_hours=int(raw["follow_up"]["customer_escalation_hours"]),
        feed_silent_hours=int(raw["ops_alerts"]["carrier_feed_silent_hours"]),
        quarantine_backlog=int(raw["ops_alerts"]["quarantine_backlog_records"]),
        customer_estimate_cents=to_cents(Decimal(raw["customer_estimate_monthly_usd"])),
    )
