"""Seeded synthetic SaaS accounts with injected, labelled leakage.

Each account starts from the *correct* invoice; a leakage category is
then injected by mutating the invoice (or deleting/duplicating it), and
the exact injected dollar amount is recorded as ground truth. Clean
accounts sometimes carry a small goodwill adjustment below the
materiality threshold. All data is synthetic.
"""
from __future__ import annotations

import random
from dataclasses import dataclass, replace
from decimal import Decimal

from .models import (AccountBundle, Contract, Invoice, InvoiceLine,
                     LeakageCategory, PricingTier, UsageRecord, money)
from .pricing import correct_invoice, expected_charge

PLANS = {
    # plan: (base_fee, included_seats, seat_price, included_units, tiers)
    "starter": (Decimal("99"), 5, Decimal("12"), 1_000,
                (PricingTier(10_000, Decimal("0.020")),
                 PricingTier(None, Decimal("0.012")))),
    "growth": (Decimal("499"), 25, Decimal("18"), 10_000,
               (PricingTier(50_000, Decimal("0.015")),
                PricingTier(200_000, Decimal("0.010")),
                PricingTier(None, Decimal("0.006")))),
    "enterprise": (Decimal("2499"), 100, Decimal("25"), 100_000,
                   (PricingTier(500_000, Decimal("0.008")),
                    PricingTier(None, Decimal("0.004")))),
}

_CATEGORIES = list(LeakageCategory)
_WEIGHTS = [22, 18, 12, 12, 16, 20]  # unbilled, underpriced, missing, dup, discount, stale


@dataclass(frozen=True)
class TruthRecord:
    account_id: str
    category: LeakageCategory
    amount: Decimal


@dataclass(frozen=True)
class SyntheticAccount:
    bundle: AccountBundle
    truth: TruthRecord | None


def _make_contract(rng: random.Random, account_id: str) -> Contract:
    plan = rng.choices(list(PLANS), weights=[45, 35, 20])[0]
    base, inc_seats, seat_price, inc_units, tiers = PLANS[plan]
    discount = Decimal(str(rng.choice([0, 0, 0.05, 0.10, 0.15, 0.20])))
    prorated = rng.random() < 0.12
    return Contract(
        account_id=account_id, plan=plan, base_fee=base,
        included_seats=inc_seats, seat_price=seat_price,
        included_units=inc_units, usage_tiers=tiers,
        discount_pct=discount, max_discount_pct=discount,
        period_days=30,
        days_active=rng.randint(10, 29) if prorated else 30,
    )


def _make_usage(rng: random.Random, contract: Contract, period: str,
                force_overage: bool = False) -> UsageRecord:
    seat_factor = rng.uniform(0.6, 2.4)
    seats = max(1, int(contract.included_seats * seat_factor) + rng.randint(0, 10))
    if force_overage:
        units = contract.included_units + rng.randint(
            max(100, contract.included_units // 2), contract.included_units * 3 + 5000)
        seats = contract.included_seats + rng.randint(1, 30)
    else:
        units = int(contract.included_units * rng.uniform(0.4, 3.2)) + rng.randint(0, 2000)
    return UsageRecord(contract.account_id, period, seats, units)


def _replace_line(invoice: Invoice, kind: str, new_line: InvoiceLine | None) -> Invoice:
    lines = [l for l in invoice.lines if l.kind != kind]
    if new_line is not None:
        lines.append(new_line)
    return replace(invoice, lines=tuple(lines))


def _inject(rng: random.Random, category: LeakageCategory,
            contract: Contract, usage: UsageRecord,
            invoice: Invoice) -> tuple[Contract, tuple[Invoice, ...], Decimal]:
    """Return (contract, invoices, injected_amount)."""
    expected = expected_charge(contract, usage)
    if category is LeakageCategory.MISSING_INVOICE:
        return contract, (), expected.total
    if category is LeakageCategory.DUPLICATE_INVOICE:
        copy = replace(invoice, invoice_id=invoice.invoice_id + "-DUP")
        return contract, (invoice, copy), invoice.total
    if category is LeakageCategory.UNBILLED_USAGE:
        fraction = Decimal(str(rng.uniform(0.35, 0.8)))
        billed_qty = int(Decimal(expected.billable_units) * fraction)
        amount = money(Decimal(billed_qty) * expected.blended_unit_price)
        mutated = _replace_line(invoice, "usage", InvoiceLine(
            "usage", billed_qty, expected.blended_unit_price, amount))
        return contract, (mutated,), money(expected.usage - amount)
    if category is LeakageCategory.UNDERPRICED:
        factor = Decimal(str(rng.uniform(0.65, 0.88)))
        price = expected.blended_unit_price * factor
        amount = money(Decimal(expected.billable_units) * price)
        mutated = _replace_line(invoice, "usage", InvoiceLine(
            "usage", expected.billable_units, price, amount))
        return contract, (mutated,), money(expected.usage - amount)
    if category is LeakageCategory.STALE_PRICE:
        legacy = (expected.blended_unit_price
                  * Decimal(str(rng.uniform(0.7, 0.85)))).quantize(Decimal("0.0001"))
        contract = replace(contract, legacy_unit_price=legacy)
        amount = money(Decimal(expected.billable_units) * legacy)
        mutated = _replace_line(invoice, "usage", InvoiceLine(
            "usage", expected.billable_units, legacy, amount))
        return contract, (mutated,), money(expected.usage - amount)
    if category is LeakageCategory.DISCOUNT_OVERRUN:
        extra_rate = Decimal(str(rng.uniform(0.05, 0.18)))
        extra = money(expected.subtotal * extra_rate)
        total_discount = expected.discount + extra
        mutated = _replace_line(invoice, "discount", InvoiceLine(
            "discount", 1, -total_discount, -total_discount))
        return contract, (mutated,), extra
    raise AssertionError(category)


def generate_accounts(seed: int = 42, n: int = 300,
                      period: str = "2026-11") -> list[SyntheticAccount]:
    rng = random.Random(seed)
    accounts: list[SyntheticAccount] = []
    for i in range(n):
        account_id = f"acct-{i:04d}"
        contract = _make_contract(rng, account_id)
        leaked = rng.random() >= 0.45
        category = rng.choices(_CATEGORIES, weights=_WEIGHTS)[0] if leaked else None
        needs_overage = category in (LeakageCategory.UNBILLED_USAGE,
                                     LeakageCategory.UNDERPRICED,
                                     LeakageCategory.STALE_PRICE)
        usage = _make_usage(rng, contract, period, force_overage=needs_overage)
        invoice = correct_invoice(contract, usage, f"INV-{i:04d}")
        truth = None
        if category is None:
            invoices: tuple[Invoice, ...] = (invoice,)
            # Some clean accounts have a legacy price on file (billed at the
            # current price) or a tiny goodwill credit — neither is leakage.
            if rng.random() < 0.25:
                expected = expected_charge(contract, usage)
                if expected.blended_unit_price > 0:
                    contract = replace(
                        contract,
                        legacy_unit_price=(expected.blended_unit_price
                                           * Decimal("0.8")).quantize(Decimal("0.0001")))
            if rng.random() < 0.2:
                credit = Decimal("-0.50")
                invoices = (replace(invoice, lines=invoice.lines + (
                    InvoiceLine("adjustment", 1, credit, credit),)),)
        else:
            contract, invoices, amount = _inject(rng, category, contract,
                                                 usage, invoice)
            truth = TruthRecord(account_id, category, amount)
        # --- realistic messiness the detector cannot perfectly invert ---
        if invoices and rng.random() < 0.15:
            # Usage split across two invoice lines (aggregation must cope).
            inv = invoices[0]
            usage_lines = [l for l in inv.lines if l.kind == "usage"]
            if usage_lines and usage_lines[0].quantity > 10:
                line = usage_lines[0]
                half = line.quantity // 2
                first_amount = money(Decimal(half) * line.unit_price)
                split = (InvoiceLine("usage", half, line.unit_price, first_amount),
                         InvoiceLine("usage", line.quantity - half,
                                     line.unit_price, line.amount - first_amount))
                invoices = (replace(inv, lines=tuple(
                    [l for l in inv.lines if l.kind != "usage"] + list(split))),) \
                    + invoices[1:]
        if rng.random() < 0.08:
            # Metering noise: usage record overstates true usage by 2-6%.
            # On clean accounts this creates apparent (false) unbilled usage;
            # on leaked accounts it distorts the recovered amount.
            usage = replace(usage, units_used=int(
                usage.units_used * rng.uniform(1.02, 1.06)))
        if category is None and invoices and rng.random() < 0.05:
            # Approved discount amendment never made it into the contract
            # record: legitimately billed, looks like a discount overrun.
            expected = expected_charge(contract, usage)
            extra = money(expected.subtotal * Decimal(str(rng.uniform(0.03, 0.08))))
            total_discount = expected.discount + extra
            invoices = (_replace_line(invoices[0], "discount", InvoiceLine(
                "discount", 1, -total_discount, -total_discount)),) + invoices[1:]
        bundle = AccountBundle(contract, usage, invoices,
                               days_since_period_end=rng.randint(5, 150))
        accounts.append(SyntheticAccount(bundle, truth))
    return accounts
