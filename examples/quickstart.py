"""Programmatic quickstart: audit one account with stale-price leakage."""
import json
from decimal import Decimal

from revenue_leakage import (AccountBundle, Contract, Invoice, InvoiceLine,
                             LeakageEngine, PricingTier, UsageRecord)

contract = Contract(
    account_id="acct-acme", plan="growth", base_fee=Decimal("499"),
    included_seats=25, seat_price=Decimal("18"), included_units=10_000,
    usage_tiers=(PricingTier(50_000, Decimal("0.015")),
                 PricingTier(None, Decimal("0.006"))),
    discount_pct=Decimal("0.10"), max_discount_pct=Decimal("0.10"),
    legacy_unit_price=Decimal("0.011"))
usage = UsageRecord("acct-acme", "2026-11", seats_used=40, units_used=60_000)
invoice = Invoice("INV-1", "acct-acme", "2026-11", (
    InvoiceLine("base", 1, Decimal("499"), Decimal("499")),
    InvoiceLine("seats", 15, Decimal("18"), Decimal("270")),
    # Billed at the legacy pre-rise price instead of the tiered contract price.
    InvoiceLine("usage", 50_000, Decimal("0.011"), Decimal("550")),
    InvoiceLine("discount", 1, Decimal("-151.90"), Decimal("-151.90")),
))

result = LeakageEngine().audit(AccountBundle(contract, usage, (invoice,)))
print(json.dumps(result.to_dict(), indent=2))
