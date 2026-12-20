"""Domain models for SaaS revenue-leakage detection.

Money is ``Decimal`` everywhere — float rounding has no place in a system
whose whole job is finding missing dollars. Quantities are ints; prices
may carry sub-cent precision (usage pricing often does).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from enum import Enum

CENT = Decimal("0.01")


def money(value: Decimal) -> Decimal:
    return value.quantize(CENT)


class LeakageCategory(str, Enum):
    UNBILLED_USAGE = "unbilled_usage"
    UNDERPRICED = "underpriced"
    MISSING_INVOICE = "missing_invoice"
    DUPLICATE_INVOICE = "duplicate_invoice"
    DISCOUNT_OVERRUN = "discount_overrun"
    STALE_PRICE = "stale_price"


class Direction(str, Enum):
    COLLECT = "collect_from_customer"   # we under-billed; recover revenue
    CREDIT = "credit_to_customer"       # we over-billed; owe a credit/refund


@dataclass(frozen=True)
class PricingTier:
    """Usage tier: units up to ``up_to_units`` (cumulative) at ``unit_price``.
    The final tier must have ``up_to_units=None`` (unbounded)."""
    up_to_units: int | None
    unit_price: Decimal

    def __post_init__(self) -> None:
        if self.unit_price < 0:
            raise ValueError("unit_price must be >= 0")
        if self.up_to_units is not None and self.up_to_units <= 0:
            raise ValueError("up_to_units must be positive or None")


@dataclass(frozen=True)
class Contract:
    account_id: str
    plan: str
    base_fee: Decimal
    included_seats: int = 0
    seat_price: Decimal = Decimal("0")
    included_units: int = 0
    usage_tiers: tuple[PricingTier, ...] = (PricingTier(None, Decimal("0")),)
    discount_pct: Decimal = Decimal("0")       # agreed discount, e.g. 0.10
    max_discount_pct: Decimal = Decimal("0")   # contractual cap
    legacy_unit_price: Decimal | None = None   # pre-price-rise usage price
    legacy_seat_price: Decimal | None = None
    period_days: int = 30
    days_active: int = 30                      # < period_days => proration
    currency: str = "USD"

    def __post_init__(self) -> None:
        if not self.account_id.strip():
            raise ValueError("account_id must be non-empty")
        if self.base_fee < 0 or self.seat_price < 0:
            raise ValueError("fees must be >= 0")
        if self.included_seats < 0 or self.included_units < 0:
            raise ValueError("included quantities must be >= 0")
        if not (Decimal("0") <= self.discount_pct <= Decimal("0.9")):
            raise ValueError("discount_pct must be in [0, 0.9]")
        if not (Decimal("0") <= self.max_discount_pct <= Decimal("0.9")):
            raise ValueError("max_discount_pct must be in [0, 0.9]")
        if self.period_days <= 0 or not (0 < self.days_active <= self.period_days):
            raise ValueError("need 0 < days_active <= period_days")
        caps = [t.up_to_units for t in self.usage_tiers]
        if not caps or caps[-1] is not None:
            raise ValueError("last usage tier must be unbounded (up_to_units=None)")
        bounded = [c for c in caps if c is not None]
        if bounded != sorted(bounded) or len(set(bounded)) != len(bounded):
            raise ValueError("usage tier caps must be strictly increasing")

    @property
    def proration(self) -> Decimal:
        return Decimal(self.days_active) / Decimal(self.period_days)

    @property
    def allowed_discount_pct(self) -> Decimal:
        return min(self.discount_pct, self.max_discount_pct) \
            if self.max_discount_pct else self.discount_pct


@dataclass(frozen=True)
class UsageRecord:
    account_id: str
    period: str                 # e.g. "2026-11"
    seats_used: int
    units_used: int

    def __post_init__(self) -> None:
        if self.seats_used < 0 or self.units_used < 0:
            raise ValueError("usage quantities must be >= 0")


@dataclass(frozen=True)
class InvoiceLine:
    kind: str                   # base | seats | usage | discount | adjustment
    quantity: int
    unit_price: Decimal
    amount: Decimal             # signed; discount lines are negative

    def to_dict(self) -> dict:
        return {"kind": self.kind, "quantity": self.quantity,
                "unit_price": float(self.unit_price),
                "amount": float(money(self.amount))}


@dataclass(frozen=True)
class Invoice:
    invoice_id: str
    account_id: str
    period: str
    lines: tuple[InvoiceLine, ...]

    @property
    def total(self) -> Decimal:
        return money(sum((line.amount for line in self.lines), Decimal("0")))

    def lines_of(self, kind: str) -> list[InvoiceLine]:
        return [line for line in self.lines if line.kind == kind]

    def amount_of(self, kind: str) -> Decimal:
        return sum((line.amount for line in self.lines_of(kind)), Decimal("0"))

    def quantity_of(self, kind: str) -> int:
        return sum(line.quantity for line in self.lines_of(kind))

    def signature(self) -> tuple:
        return (self.account_id, self.period,
                tuple(sorted((l.kind, l.quantity, str(l.unit_price),
                              str(money(l.amount))) for l in self.lines)))

    def to_dict(self) -> dict:
        return {"invoice_id": self.invoice_id, "account_id": self.account_id,
                "period": self.period, "total": float(self.total),
                "lines": [line.to_dict() for line in self.lines]}


@dataclass(frozen=True)
class AccountBundle:
    """Everything needed to audit one account for one period."""
    contract: Contract
    usage: UsageRecord
    invoices: tuple[Invoice, ...] = ()
    days_since_period_end: int = 30

    def __post_init__(self) -> None:
        if self.contract.account_id != self.usage.account_id:
            raise ValueError("contract and usage account_id mismatch")
        for inv in self.invoices:
            if inv.account_id != self.contract.account_id:
                raise ValueError("invoice account_id mismatch")


@dataclass(frozen=True)
class ExpectedCharge:
    base: Decimal
    seats: Decimal
    usage: Decimal
    discount: Decimal           # positive amount subtracted
    total: Decimal
    billable_seats: int
    billable_units: int
    blended_unit_price: Decimal  # expected usage $ / billable units
    tier_breakdown: tuple[tuple[int, Decimal, Decimal], ...] = ()

    @property
    def subtotal(self) -> Decimal:
        return money(self.base + self.seats + self.usage)

    def to_dict(self) -> dict:
        return {
            "base": float(self.base), "seats": float(self.seats),
            "usage": float(self.usage), "discount": float(self.discount),
            "subtotal": float(self.subtotal), "total": float(self.total),
            "billable_seats": self.billable_seats,
            "billable_units": self.billable_units,
            "blended_unit_price": float(self.blended_unit_price),
            "tier_breakdown": [
                {"units": u, "unit_price": float(p), "amount": float(money(a))}
                for u, p, a in self.tier_breakdown
            ],
        }


@dataclass(frozen=True)
class LeakageFinding:
    account_id: str
    period: str
    category: LeakageCategory
    recoverable_amount: Decimal
    confidence: float
    direction: Direction = Direction.COLLECT
    evidence: tuple[str, ...] = ()
    expected_total: Decimal = Decimal("0")
    billed_total: Decimal = Decimal("0")

    @property
    def priority_score(self) -> float:
        return float(self.recoverable_amount) * self.confidence

    def to_dict(self) -> dict:
        return {
            "account_id": self.account_id, "period": self.period,
            "category": self.category.value,
            "recoverable_amount": float(money(self.recoverable_amount)),
            "confidence": round(self.confidence, 4),
            "direction": self.direction.value,
            "evidence": list(self.evidence),
            "expected_total": float(money(self.expected_total)),
            "billed_total": float(money(self.billed_total)),
        }


@dataclass
class AuditResult:
    account_id: str
    period: str
    expected: ExpectedCharge
    billed_total: Decimal
    findings: list[LeakageFinding] = field(default_factory=list)

    @property
    def collectable(self) -> Decimal:
        return money(sum((f.recoverable_amount for f in self.findings
                          if f.direction is Direction.COLLECT), Decimal("0")))

    @property
    def credit_owed(self) -> Decimal:
        return money(sum((f.recoverable_amount for f in self.findings
                          if f.direction is Direction.CREDIT), Decimal("0")))

    def to_dict(self) -> dict:
        return {
            "account_id": self.account_id, "period": self.period,
            "expected": self.expected.to_dict(),
            "billed_total": float(money(self.billed_total)),
            "collectable": float(self.collectable),
            "credit_owed": float(self.credit_owed),
            "findings": [f.to_dict() for f in self.findings],
        }
