from dataclasses import replace

from conftest import D, make_contract, make_usage
from revenue_leakage import (AccountBundle, Direction, Invoice, InvoiceLine,
                             LeakageCategory, correct_invoice, detect)


def bundle(contract=None, usage=None, invoices=None):
    contract = contract or make_contract()
    usage = usage or make_usage()
    if invoices is None:
        invoices = (correct_invoice(contract, usage, "INV-1"),)
    return AccountBundle(contract, usage, tuple(invoices))


def replace_line(invoice, kind, new_line):
    lines = [l for l in invoice.lines if l.kind != kind]
    if new_line is not None:
        lines.append(new_line)
    return replace(invoice, lines=tuple(lines))


def categories(findings):
    return {f.category for f in findings}


def test_clean_account_no_findings():
    assert detect(bundle()) == []


def test_missing_invoice():
    findings = detect(bundle(invoices=()))
    assert len(findings) == 1
    assert findings[0].category is LeakageCategory.MISSING_INVOICE
    assert findings[0].recoverable_amount == D("1367.10")
    assert findings[0].confidence > 0.9
    assert findings[0].evidence


def test_duplicate_invoice_is_credit():
    contract, usage = make_contract(), make_usage()
    invoice = correct_invoice(contract, usage, "INV-1")
    copy = replace(invoice, invoice_id="INV-1-DUP")
    findings = detect(bundle(contract, usage, (invoice, copy)))
    assert categories(findings) == {LeakageCategory.DUPLICATE_INVOICE}
    assert findings[0].direction is Direction.CREDIT
    assert findings[0].recoverable_amount == invoice.total


def test_duplicate_detected_despite_split_lines():
    contract, usage = make_contract(), make_usage()
    invoice = correct_invoice(contract, usage, "INV-1")
    usage_line = invoice.lines_of("usage")[0]
    half = usage_line.quantity // 2
    split = replace(invoice, invoice_id="INV-2", lines=tuple(
        [l for l in invoice.lines if l.kind != "usage"] + [
            InvoiceLine("usage", half, usage_line.unit_price,
                        D(half) * usage_line.unit_price),
            InvoiceLine("usage", usage_line.quantity - half,
                        usage_line.unit_price,
                        usage_line.amount - D(half) * usage_line.unit_price)]))
    findings = detect(bundle(contract, usage, (invoice, split)))
    assert LeakageCategory.DUPLICATE_INVOICE in categories(findings)


def test_unbilled_usage_quantity_shortfall():
    contract, usage = make_contract(), make_usage()
    invoice = correct_invoice(contract, usage, "INV-1")
    mutated = replace_line(invoice, "usage",
                           InvoiceLine("usage", 30_000, D("0.015"), D("450")))
    findings = detect(bundle(contract, usage, (mutated,)))
    assert categories(findings) == {LeakageCategory.UNBILLED_USAGE}
    assert findings[0].recoverable_amount == D("300.00")  # 20k x .015


def test_unbilled_seats_counted_as_unbilled_usage():
    contract, usage = make_contract(), make_usage()
    invoice = correct_invoice(contract, usage, "INV-1")
    mutated = replace_line(invoice, "seats",
                           InvoiceLine("seats", 10, D("18"), D("180")))
    findings = detect(bundle(contract, usage, (mutated,)))
    assert categories(findings) == {LeakageCategory.UNBILLED_USAGE}
    assert findings[0].recoverable_amount == D("90.00")  # 5 seats x $18


def test_underpriced_usage():
    contract, usage = make_contract(), make_usage()
    invoice = correct_invoice(contract, usage, "INV-1")
    mutated = replace_line(invoice, "usage",
                           InvoiceLine("usage", 50_000, D("0.012"), D("600")))
    findings = detect(bundle(contract, usage, (mutated,)))
    assert categories(findings) == {LeakageCategory.UNDERPRICED}
    assert findings[0].recoverable_amount == D("150.00")


def test_stale_price_when_billed_at_legacy():
    contract = make_contract(legacy_unit_price=D("0.011"))
    usage = make_usage()
    invoice = correct_invoice(contract, usage, "INV-1")
    mutated = replace_line(invoice, "usage",
                           InvoiceLine("usage", 50_000, D("0.011"), D("550")))
    findings = detect(bundle(contract, usage, (mutated,)))
    assert categories(findings) == {LeakageCategory.STALE_PRICE}
    assert findings[0].recoverable_amount == D("200.00")
    assert "legacy" in findings[0].evidence[0]


def test_legacy_on_file_but_billed_correctly_is_clean():
    contract = make_contract(legacy_unit_price=D("0.011"))
    assert detect(bundle(contract=contract)) == []


def test_discount_overrun():
    contract, usage = make_contract(), make_usage()
    invoice = correct_invoice(contract, usage, "INV-1")
    mutated = replace_line(invoice, "discount",
                           InvoiceLine("discount", 1, D("-303.80"), D("-303.80")))
    findings = detect(bundle(contract, usage, (mutated,)))
    assert categories(findings) == {LeakageCategory.DISCOUNT_OVERRUN}
    assert findings[0].recoverable_amount == D("151.90")


def test_base_fee_underpriced():
    contract, usage = make_contract(), make_usage()
    invoice = correct_invoice(contract, usage, "INV-1")
    mutated = replace_line(invoice, "base",
                           InvoiceLine("base", 1, D("399"), D("399")))
    findings = detect(bundle(contract, usage, (mutated,)))
    assert categories(findings) == {LeakageCategory.UNDERPRICED}
    assert findings[0].recoverable_amount == D("100.00")


def test_combined_unbilled_and_underpriced_decompose_without_double_count():
    contract, usage = make_contract(), make_usage()
    invoice = correct_invoice(contract, usage, "INV-1")
    # 30k billed (20k missing) at .012 instead of .015.
    mutated = replace_line(invoice, "usage",
                           InvoiceLine("usage", 30_000, D("0.012"), D("360")))
    findings = detect(bundle(contract, usage, (mutated,)))
    by_category = {f.category: f.recoverable_amount for f in findings}
    assert by_category[LeakageCategory.UNBILLED_USAGE] == D("300.00")
    assert by_category[LeakageCategory.UNDERPRICED] == D("90.00")
    # Sum equals the total usage shortfall: 750 - 360.
    assert sum(by_category.values()) == D("390.00")


def test_small_shortfall_below_materiality_ignored():
    contract, usage = make_contract(), make_usage()
    invoice = correct_invoice(contract, usage, "INV-1")
    mutated = replace_line(invoice, "base",
                           InvoiceLine("base", 1, D("498.50"), D("498.50")))
    assert detect(bundle(contract, usage, (mutated,))) == []
    findings = detect(bundle(contract, usage, (mutated,)),
                      min_amount=D("0.10"))
    assert findings and findings[0].recoverable_amount == D("0.50")


def test_unexplained_residual_flagged_low_confidence():
    contract, usage = make_contract(), make_usage()
    invoice = correct_invoice(contract, usage, "INV-1")
    mutated = replace(invoice, lines=invoice.lines + (
        InvoiceLine("adjustment", 1, D("-200"), D("-200")),))
    findings = detect(bundle(contract, usage, (mutated,)))
    assert len(findings) == 1
    assert findings[0].category is LeakageCategory.UNDERPRICED
    assert findings[0].confidence <= 0.6
    assert findings[0].recoverable_amount == D("200.00")


def test_split_usage_lines_aggregate_cleanly():
    contract, usage = make_contract(), make_usage()
    invoice = correct_invoice(contract, usage, "INV-1")
    split = replace(invoice, lines=tuple(
        [l for l in invoice.lines if l.kind != "usage"] + [
            InvoiceLine("usage", 20_000, D("0.015"), D("300")),
            InvoiceLine("usage", 30_000, D("0.015"), D("450"))]))
    assert detect(bundle(contract, usage, (split,))) == []


def test_overbilling_is_not_reported_as_collectable():
    contract, usage = make_contract(), make_usage()
    invoice = correct_invoice(contract, usage, "INV-1")
    mutated = replace_line(invoice, "usage",
                           InvoiceLine("usage", 50_000, D("0.02"), D("1000")))
    findings = detect(bundle(contract, usage, (mutated,)))
    assert all(f.direction is Direction.CREDIT for f in findings) or not findings


def test_findings_sorted_by_priority():
    contract = make_contract(legacy_unit_price=D("0.011"))
    usage = make_usage()
    invoice = correct_invoice(contract, usage, "INV-1")
    mutated = replace_line(invoice, "usage",
                           InvoiceLine("usage", 30_000, D("0.011"), D("330")))
    findings = detect(bundle(contract, usage, (mutated,)))
    scores = [f.priority_score for f in findings]
    assert scores == sorted(scores, reverse=True)
    assert len(findings) == 2  # unbilled + stale
