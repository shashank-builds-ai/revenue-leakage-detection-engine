from decimal import Decimal

import pytest

from conftest import D, make_contract, make_usage
from revenue_leakage import PricingTier, correct_invoice, expected_charge, tiered_usage_charge


def test_expected_charge_components():
    expected = expected_charge(make_contract(), make_usage())
    assert expected.base == D("499.00")
    assert expected.seats == D("270.00")       # 15 extra seats x $18
    assert expected.usage == D("750.00")       # 50k billable x $0.015
    assert expected.discount == D("151.90")    # 10% of 1519
    assert expected.total == D("1367.10")
    assert expected.billable_seats == 15
    assert expected.billable_units == 50_000


def test_included_allowances_not_billed():
    expected = expected_charge(make_contract(), make_usage(seats=10, units=5_000))
    assert expected.billable_seats == 0
    assert expected.billable_units == 0
    assert expected.seats == 0 and expected.usage == 0
    assert expected.total == D("449.10")  # 499 less 10%


def test_tiered_pricing_crosses_tiers():
    contract = make_contract()
    amount, breakdown = tiered_usage_charge(contract, 80_000)
    # 50k @ .015 = 750; 30k @ .006 = 180
    assert amount == D("930.00")
    assert [b[0] for b in breakdown] == [50_000, 30_000]


def test_tiered_pricing_zero_and_exact_boundary():
    contract = make_contract()
    assert tiered_usage_charge(contract, 0)[0] == 0
    assert tiered_usage_charge(contract, 50_000)[0] == D("750.00")


def test_proration_halves_base_and_seats_not_usage():
    contract = make_contract(days_active=15, period_days=30)
    expected = expected_charge(contract, make_usage())
    assert expected.base == D("249.50")
    assert expected.seats == D("135.00")
    assert expected.usage == D("750.00")


def test_discount_capped_at_max():
    contract = make_contract(discount_pct=D("0.30"), max_discount_pct=D("0.10"))
    expected = expected_charge(contract, make_usage())
    assert expected.discount == D("151.90")


def test_no_max_means_agreed_discount_applies():
    contract = make_contract(discount_pct=D("0.20"), max_discount_pct=D("0"))
    expected = expected_charge(contract, make_usage())
    assert expected.discount == D("303.80")


def test_blended_unit_price():
    expected = expected_charge(make_contract(), make_usage(units=90_000))
    # billable 80k, usage $930 -> blended .011625
    assert expected.blended_unit_price == D("930.00") / 80_000


def test_correct_invoice_matches_expected():
    contract, usage = make_contract(), make_usage()
    invoice = correct_invoice(contract, usage, "INV-1")
    assert invoice.total == expected_charge(contract, usage).total
    assert invoice.amount_of("discount") == D("-151.90")


def test_correct_invoice_omits_zero_lines():
    contract = make_contract(discount_pct=D("0"), max_discount_pct=D("0"))
    invoice = correct_invoice(contract, make_usage(seats=5, units=100), "INV-1")
    assert [line.kind for line in invoice.lines] == ["base"]


def test_contract_validation():
    with pytest.raises(ValueError):
        make_contract(base_fee=D("-1"))
    with pytest.raises(ValueError):
        make_contract(discount_pct=D("0.95"))
    with pytest.raises(ValueError):
        make_contract(days_active=31, period_days=30)
    with pytest.raises(ValueError):
        make_contract(usage_tiers=(PricingTier(100, D("0.01")),))  # bounded last
    with pytest.raises(ValueError):
        make_contract(usage_tiers=(PricingTier(200, D("0.01")),
                                   PricingTier(100, D("0.01")),
                                   PricingTier(None, D("0.01"))))
    with pytest.raises(ValueError):
        PricingTier(0, D("0.01"))


def test_account_mismatch_rejected():
    with pytest.raises(ValueError):
        expected_charge(make_contract("acct-1"), make_usage("acct-2"))


def test_money_is_decimal_not_float():
    expected = expected_charge(make_contract(), make_usage())
    assert isinstance(expected.total, Decimal)
