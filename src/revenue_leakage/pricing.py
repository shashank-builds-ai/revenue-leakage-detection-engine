"""Expected-charge calculation: what the contract says we should have billed.

Base fee and seats prorate by days active; usage is metered above the
included allowance through cumulative price tiers; the agreed discount is
capped at the contractual maximum. Every component is rounded to cents
exactly once, and the total is the sum of the rounded components — the
same arithmetic an invoice should have used.
"""
from __future__ import annotations

from decimal import Decimal

from .models import Contract, ExpectedCharge, Invoice, InvoiceLine, UsageRecord, money


def tiered_usage_charge(contract: Contract, billable_units: int):
    """Return (amount, breakdown) pricing billable units through the tiers."""
    if billable_units <= 0:
        return Decimal("0.00"), ()
    remaining = billable_units
    lower = 0
    total = Decimal("0")
    breakdown: list[tuple[int, Decimal, Decimal]] = []
    for tier in contract.usage_tiers:
        if remaining <= 0:
            break
        capacity = remaining if tier.up_to_units is None \
            else min(remaining, tier.up_to_units - lower)
        if capacity > 0:
            amount = Decimal(capacity) * tier.unit_price
            breakdown.append((capacity, tier.unit_price, amount))
            total += amount
            remaining -= capacity
        if tier.up_to_units is not None:
            lower = tier.up_to_units
    return money(total), tuple(breakdown)


def expected_charge(contract: Contract, usage: UsageRecord) -> ExpectedCharge:
    if contract.account_id != usage.account_id:
        raise ValueError("contract and usage account_id mismatch")
    billable_seats = max(0, usage.seats_used - contract.included_seats)
    billable_units = max(0, usage.units_used - contract.included_units)

    base = money(contract.base_fee * contract.proration)
    seats = money(Decimal(billable_seats) * contract.seat_price
                  * contract.proration)
    usage_amount, breakdown = tiered_usage_charge(contract, billable_units)
    subtotal = money(base + seats + usage_amount)
    discount = money(subtotal * contract.allowed_discount_pct)
    blended = (usage_amount / billable_units) if billable_units else Decimal("0")
    return ExpectedCharge(
        base=base, seats=seats, usage=usage_amount, discount=discount,
        total=money(subtotal - discount),
        billable_seats=billable_seats, billable_units=billable_units,
        blended_unit_price=blended, tier_breakdown=breakdown,
    )


def correct_invoice(contract: Contract, usage: UsageRecord,
                    invoice_id: str) -> Invoice:
    """The invoice that *should* have been issued (used by the synthetic
    generator and as a reference implementation for callers)."""
    expected = expected_charge(contract, usage)
    lines: list[InvoiceLine] = [
        InvoiceLine("base", 1, expected.base, expected.base)]
    if expected.billable_seats:
        lines.append(InvoiceLine("seats", expected.billable_seats,
                                 contract.seat_price * contract.proration,
                                 expected.seats))
    if expected.billable_units:
        lines.append(InvoiceLine("usage", expected.billable_units,
                                 expected.blended_unit_price, expected.usage))
    if expected.discount:
        lines.append(InvoiceLine("discount", 1, -expected.discount,
                                 -expected.discount))
    return Invoice(invoice_id, contract.account_id, usage.period, tuple(lines))
