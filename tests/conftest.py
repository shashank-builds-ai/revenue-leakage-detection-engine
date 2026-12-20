from decimal import Decimal

from revenue_leakage import Contract, PricingTier, UsageRecord

D = Decimal


def make_contract(account_id="acct-1", **overrides):
    params = dict(
        account_id=account_id, plan="growth", base_fee=D("499"),
        included_seats=25, seat_price=D("18"), included_units=10_000,
        usage_tiers=(PricingTier(50_000, D("0.015")),
                     PricingTier(None, D("0.006"))),
        discount_pct=D("0.10"), max_discount_pct=D("0.10"),
    )
    params.update(overrides)
    return Contract(**params)


def make_usage(account_id="acct-1", seats=40, units=60_000, period="2026-11"):
    return UsageRecord(account_id, period, seats, units)
