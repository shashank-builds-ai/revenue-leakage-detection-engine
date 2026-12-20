from dataclasses import replace

from conftest import D, make_contract, make_usage
from revenue_leakage import (AccountBundle, Invoice, InvoiceLine,
                             LeakageCategory, correct_invoice, detect,
                             expected_charge)
from test_detection import bundle, categories, replace_line


def test_supplementary_invoice_different_total_not_duplicate():
    contract, usage = make_contract(), make_usage()
    invoice = correct_invoice(contract, usage, "INV-1")
    supplement = Invoice("INV-2", contract.account_id, usage.period, (
        InvoiceLine("adjustment", 1, D("25"), D("25")),))
    findings = detect(bundle(contract, usage, (invoice, supplement)))
    assert LeakageCategory.DUPLICATE_INVOICE not in categories(findings)


def test_stale_seat_price():
    contract = make_contract(legacy_seat_price=D("12"))
    usage = make_usage()
    invoice = correct_invoice(contract, usage, "INV-1")
    mutated = replace_line(invoice, "seats",
                           InvoiceLine("seats", 15, D("12"), D("180")))
    findings = detect(bundle(contract, usage, (mutated,)))
    assert categories(findings) == {LeakageCategory.STALE_PRICE}
    assert findings[0].recoverable_amount == D("90.00")


def test_prorated_account_billed_full_month_base_is_not_leakage():
    # Over-billing the base fee is a customer-credit issue, never collectable.
    contract = make_contract(days_active=15, period_days=30)
    usage = make_usage()
    invoice = correct_invoice(contract, usage, "INV-1")
    mutated = replace_line(invoice, "base",
                           InvoiceLine("base", 1, D("499"), D("499")))
    findings = detect(bundle(contract, usage, (mutated,)))
    assert all(f.direction.value == "credit_to_customer" for f in findings)


def test_missing_invoice_with_zero_expected_is_clean():
    contract = make_contract(base_fee=D("0"), discount_pct=D("0"),
                             max_discount_pct=D("0"))
    usage = make_usage(seats=5, units=100)
    assert expected_charge(contract, usage).total == 0
    assert detect(AccountBundle(contract, usage, ())) == []


def test_invoice_signature_ignores_line_order():
    contract, usage = make_contract(), make_usage()
    invoice = correct_invoice(contract, usage, "INV-1")
    reordered = replace(invoice, invoice_id="INV-2",
                        lines=tuple(reversed(invoice.lines)))
    assert invoice.signature() == reordered.signature()
    findings = detect(bundle(contract, usage, (invoice, reordered)))
    assert LeakageCategory.DUPLICATE_INVOICE in categories(findings)


def test_allowed_discount_pct_logic():
    assert make_contract(discount_pct=D("0.2"),
                         max_discount_pct=D("0.1")).allowed_discount_pct == D("0.1")
    assert make_contract(discount_pct=D("0.05"),
                         max_discount_pct=D("0.1")).allowed_discount_pct == D("0.05")
    assert make_contract(discount_pct=D("0.2"),
                         max_discount_pct=D("0")).allowed_discount_pct == D("0.2")


def test_every_finding_has_evidence_and_bounded_confidence():
    contract = make_contract(legacy_unit_price=D("0.011"))
    usage = make_usage()
    invoice = correct_invoice(contract, usage, "INV-1")
    mutated = replace_line(invoice, "usage",
                           InvoiceLine("usage", 30_000, D("0.011"), D("330")))
    mutated = replace_line(mutated, "discount",
                           InvoiceLine("discount", 1, D("-300"), D("-300")))
    findings = detect(bundle(contract, usage, (mutated,)))
    assert len(findings) == 3
    for finding in findings:
        assert finding.evidence
        assert 0.0 < finding.confidence <= 1.0
        assert finding.recoverable_amount > 0
