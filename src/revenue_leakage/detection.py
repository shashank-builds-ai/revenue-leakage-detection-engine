"""Leakage detection: expected charge vs. what was actually invoiced.

The usage/seat shortfall is decomposed algebraically so categories never
double-count the same dollar:

    expected_usage - billed_usage
        = (billable_qty - billed_qty) * expected_price   -> unbilled usage
        + billed_qty * (expected_price - billed_price)   -> underpriced/stale

A billed price that exactly matches the contract's legacy (pre-rise)
price is classified as stale price — a very different fix (update the
price book) from a one-off underpricing (fix the quote).
"""
from __future__ import annotations

from decimal import Decimal

from .models import (AccountBundle, Direction, ExpectedCharge, Invoice,
                     LeakageCategory, LeakageFinding, money)
from .pricing import expected_charge

DEFAULT_MIN_AMOUNT = Decimal("1.00")


def _close(a: Decimal, b: Decimal, tol: Decimal = Decimal("0.0001")) -> bool:
    return abs(a - b) <= tol


def _price_category(billed_price: Decimal, legacy_price: Decimal | None):
    if legacy_price is not None and _close(billed_price, legacy_price):
        return LeakageCategory.STALE_PRICE, 0.95
    return LeakageCategory.UNDERPRICED, 0.90


def detect(bundle: AccountBundle,
           min_amount: Decimal = DEFAULT_MIN_AMOUNT) -> list[LeakageFinding]:
    contract, usage = bundle.contract, bundle.usage
    expected = expected_charge(contract, usage)
    period = usage.period
    findings: list[LeakageFinding] = []

    def add(category, amount, confidence, evidence,
            direction=Direction.COLLECT, billed=Decimal("0")):
        amount = money(amount)
        if amount >= min_amount:
            findings.append(LeakageFinding(
                contract.account_id, period, category, amount, confidence,
                direction, tuple(evidence), expected.total, money(billed)))

    if not bundle.invoices:
        if expected.total > 0:
            add(LeakageCategory.MISSING_INVOICE, expected.total, 0.97, [
                f"expected charge ${expected.total} for {period} "
                f"(base ${expected.base}, seats ${expected.seats}, "
                f"usage ${expected.usage}, discount -${expected.discount})",
                "no invoice found for this account/period",
            ])
        return findings

    # --- duplicate invoices (identical signature or repeated id) ----------
    seen_signatures: dict[tuple, Invoice] = {}
    seen_ids: dict[str, Invoice] = {}
    seen_totals: dict[tuple[str, Decimal], Invoice] = {}
    unique: list[Invoice] = []
    for invoice in bundle.invoices:
        exact = seen_signatures.get(invoice.signature()) \
            or seen_ids.get(invoice.invoice_id)
        # Same period + identical total is a duplicate even if the line
        # layout differs (e.g. usage split across lines on one copy).
        original = exact or seen_totals.get((invoice.period, invoice.total))
        if original is not None and invoice is not original:
            add(LeakageCategory.DUPLICATE_INVOICE, invoice.total,
                0.96 if exact else 0.90, [
                f"invoice {invoice.invoice_id} duplicates {original.invoice_id} "
                f"for {period} (total ${invoice.total})",
                "customer was charged twice; credit/refund owed",
            ], direction=Direction.CREDIT, billed=invoice.total)
        else:
            unique.append(invoice)
            seen_signatures[invoice.signature()] = invoice
            seen_ids[invoice.invoice_id] = invoice
            if invoice.total > 0:
                seen_totals[(invoice.period, invoice.total)] = invoice

    billed_total = money(sum((inv.total for inv in unique), Decimal("0")))

    def billed_amount(kind: str) -> Decimal:
        return sum((inv.amount_of(kind) for inv in unique), Decimal("0"))

    def billed_qty(kind: str) -> int:
        return sum(inv.quantity_of(kind) for inv in unique)

    def billed_unit_price(kind: str) -> Decimal | None:
        qty = billed_qty(kind)
        return (billed_amount(kind) / qty) if qty else None

    # --- base fee ----------------------------------------------------------
    base_billed = billed_amount("base")
    if expected.base - base_billed >= min_amount:
        add(LeakageCategory.UNDERPRICED, expected.base - base_billed, 0.92, [
            f"base fee expected ${expected.base} "
            f"(plan {contract.plan}, proration {contract.days_active}/"
            f"{contract.period_days} days) but billed ${money(base_billed)}",
        ], billed=billed_total)

    # --- quantity shortfalls (unbilled seats / usage) ----------------------
    unbilled = Decimal("0")
    unbilled_evidence: list[str] = []
    seat_qty_billed = billed_qty("seats")
    if expected.billable_seats > seat_qty_billed:
        missing_seats = expected.billable_seats - seat_qty_billed
        amount = Decimal(missing_seats) * contract.seat_price * contract.proration
        unbilled += amount
        unbilled_evidence.append(
            f"{missing_seats} billable seats not invoiced "
            f"({usage.seats_used} used, {contract.included_seats} included, "
            f"{seat_qty_billed} billed) = ${money(amount)}")
    usage_qty_billed = billed_qty("usage")
    if expected.billable_units > usage_qty_billed:
        missing_units = expected.billable_units - usage_qty_billed
        amount = Decimal(missing_units) * expected.blended_unit_price
        unbilled += amount
        unbilled_evidence.append(
            f"{missing_units} billable units not invoiced "
            f"({usage.units_used} used, {contract.included_units} included, "
            f"{usage_qty_billed} billed) at blended "
            f"${expected.blended_unit_price:.4f}/unit = ${money(amount)}")
    if unbilled_evidence:
        add(LeakageCategory.UNBILLED_USAGE, unbilled, 0.94,
            unbilled_evidence, billed=billed_total)

    # --- price shortfalls on billed quantities -----------------------------
    price_findings: dict[LeakageCategory, list] = {}
    for kind, qty, expected_price, legacy in (
        ("usage", usage_qty_billed, expected.blended_unit_price,
         contract.legacy_unit_price),
        ("seats", seat_qty_billed,
         contract.seat_price * contract.proration, contract.legacy_seat_price),
    ):
        billed_price = billed_unit_price(kind)
        if not qty or billed_price is None or expected_price <= 0:
            continue
        shortfall = Decimal(qty) * (expected_price - billed_price)
        if shortfall >= min_amount:
            category, confidence = _price_category(billed_price, legacy)
            entry = price_findings.setdefault(category, [Decimal("0"), confidence, []])
            entry[0] += shortfall
            entry[2].append(
                f"{kind} billed at ${billed_price:.4f} vs contract "
                f"${expected_price:.4f} on {qty} units = ${money(shortfall)}"
                + (" (matches legacy pre-rise price)" if category is LeakageCategory.STALE_PRICE else ""))
    for category, (amount, confidence, evidence) in price_findings.items():
        add(category, amount, confidence, evidence, billed=billed_total)

    # --- discount overrun ----------------------------------------------------
    discount_billed = -billed_amount("discount")  # lines are negative
    if discount_billed - expected.discount >= min_amount:
        billed_subtotal = billed_total + discount_billed
        billed_rate = (discount_billed / billed_subtotal * 100) \
            if billed_subtotal > 0 else Decimal("0")
        add(LeakageCategory.DISCOUNT_OVERRUN,
            discount_billed - expected.discount, 0.93, [
                f"discount billed ${money(discount_billed)} "
                f"({billed_rate:.1f}% of billed subtotal) vs allowed "
                f"${expected.discount} "
                f"({contract.allowed_discount_pct * 100:.1f}% cap)",
            ], billed=billed_total)

    # --- unexplained residual ------------------------------------------------
    explained = sum((f.recoverable_amount for f in findings
                     if f.direction is Direction.COLLECT), Decimal("0"))
    residual = (expected.total - billed_total) - explained
    if residual >= max(min_amount, expected.total * Decimal("0.005")):
        add(LeakageCategory.UNDERPRICED, residual, 0.60, [
            f"expected ${expected.total} vs billed ${billed_total}; "
            f"${money(residual)} not explained by line-level checks "
            f"(possible unclassified adjustment or missing line)",
        ], billed=billed_total)

    findings.sort(key=lambda f: -f.priority_score)
    return findings
