"""CLI: demo | evaluate | audit. JSON out; demo also renders the
recovery-aging report (``--format aging``) and collections worklist
(``--format worklist``, CSV)."""
from __future__ import annotations

import argparse
import json
import sys
from decimal import Decimal

from .aging import aging_report, worklist_csv
from .engine import LeakageEngine, QueueItem, queue_score
from .evaluation import evaluate
from .models import (AccountBundle, Contract, Invoice, InvoiceLine,
                     PricingTier, UsageRecord)
from .synthetic import generate_accounts


def _dec(value, default="0") -> Decimal:
    return Decimal(str(value)) if value is not None else Decimal(default)


def bundle_from_dict(data: dict) -> AccountBundle:
    c = data["contract"]
    tiers = tuple(
        PricingTier(t.get("up_to_units"), _dec(t["unit_price"]))
        for t in c.get("usage_tiers", [{"up_to_units": None, "unit_price": 0}]))
    contract = Contract(
        account_id=str(c["account_id"]), plan=str(c.get("plan", "custom")),
        base_fee=_dec(c["base_fee"]),
        included_seats=int(c.get("included_seats", 0)),
        seat_price=_dec(c.get("seat_price")),
        included_units=int(c.get("included_units", 0)),
        usage_tiers=tiers,
        discount_pct=_dec(c.get("discount_pct")),
        max_discount_pct=_dec(c.get("max_discount_pct")),
        legacy_unit_price=_dec(c["legacy_unit_price"])
        if c.get("legacy_unit_price") is not None else None,
        legacy_seat_price=_dec(c["legacy_seat_price"])
        if c.get("legacy_seat_price") is not None else None,
        period_days=int(c.get("period_days", 30)),
        days_active=int(c.get("days_active", 30)),
        currency=str(c.get("currency", "USD")),
    )
    u = data["usage"]
    usage = UsageRecord(contract.account_id, str(u.get("period", "2026-11")),
                        int(u["seats_used"]), int(u["units_used"]))
    invoices = tuple(
        Invoice(str(inv["invoice_id"]), contract.account_id,
                str(inv.get("period", usage.period)),
                tuple(InvoiceLine(str(line["kind"]), int(line["quantity"]),
                                  _dec(line["unit_price"]), _dec(line["amount"]))
                      for line in inv.get("lines", [])))
        for inv in data.get("invoices", []))
    return AccountBundle(contract, usage, invoices,
                         days_since_period_end=int(
                             data.get("days_since_period_end", 30)))


def _queue_items(bundles, summary) -> list[QueueItem]:
    """Rebuild ranked QueueItems (with ages) from an audit_many summary."""
    age_by_key = {}
    for bundle in bundles:
        age_by_key.setdefault(
            (bundle.contract.account_id, bundle.usage.period),
            bundle.days_since_period_end)
    items = []
    for result in summary["results"]:
        age = age_by_key.get((result.account_id, result.period), 30)
        for finding in result.findings:
            items.append(QueueItem(0, finding, queue_score(finding, age), age))
    items.sort(key=lambda q: -q.score)
    return [QueueItem(i + 1, q.finding, q.score, q.days_since_period_end)
            for i, q in enumerate(items)]


def _demo(seed: int, n: int) -> dict:
    accounts = generate_accounts(seed=seed, n=n)
    summary = LeakageEngine().audit_many([a.bundle for a in accounts])
    return {
        "demo": "synthetic SaaS accounts (labelled leakage injected)",
        "accounts_audited": summary["accounts_audited"],
        "accounts_with_findings": summary["accounts_with_findings"],
        "expected_revenue": summary["expected_revenue"],
        "collectable": summary["collectable"],
        "credit_owed": summary["credit_owed"],
        "net_recoverable": summary["net_recoverable"],
        "leakage_rate": summary["leakage_rate"],
        "recovery_queue_top_10": summary["recovery_queue"][:10],
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="revenue-leakage",
        description="SaaS contract vs usage vs invoice leakage detection")
    sub = parser.add_subparsers(dest="command", required=True)

    p_demo = sub.add_parser("demo", help="audit synthetic accounts, print JSON")
    p_demo.add_argument("--seed", type=int, default=42)
    p_demo.add_argument("--n", type=int, default=300)
    p_demo.add_argument("--format", choices=("json", "aging", "worklist"),
                        default="json")

    p_eval = sub.add_parser("evaluate", help="precision/recall + dollar capture")
    p_eval.add_argument("--seed", type=int, default=42)
    p_eval.add_argument("--n", type=int, default=300)

    p_audit = sub.add_parser("audit", help="audit accounts from a JSON file")
    p_audit.add_argument("--input", required=True,
                         help="JSON list of {contract, usage, invoices} bundles")
    p_audit.add_argument("--top", type=int, default=25,
                         help="recovery-queue entries to print")

    args = parser.parse_args(argv)
    if args.command == "demo" and args.format != "json":
        accounts = generate_accounts(seed=args.seed, n=args.n)
        bundles = [a.bundle for a in accounts]
        summary = LeakageEngine().audit_many(bundles)
        items = _queue_items(bundles, summary)
        if args.format == "worklist":
            print(worklist_csv(items), end="")
        else:
            print(json.dumps({
                "demo": "synthetic SaaS accounts (labelled leakage injected)",
                "accounts_audited": summary["accounts_audited"],
                "aging": aging_report(items).to_dict(),
            }, indent=2))
    elif args.command == "demo":
        print(json.dumps(_demo(args.seed, args.n), indent=2))
    elif args.command == "evaluate":
        print(json.dumps(evaluate(seed=args.seed, n=args.n), indent=2))
    else:
        with open(args.input, encoding="utf-8") as fh:
            payload = json.load(fh)
        items = payload if isinstance(payload, list) else [payload]
        bundles = [bundle_from_dict(d) for d in items]
        summary = LeakageEngine().audit_many(bundles)
        print(json.dumps({
            "accounts_audited": summary["accounts_audited"],
            "accounts_with_findings": summary["accounts_with_findings"],
            "expected_revenue": summary["expected_revenue"],
            "collectable": summary["collectable"],
            "credit_owed": summary["credit_owed"],
            "net_recoverable": summary["net_recoverable"],
            "leakage_rate": summary["leakage_rate"],
            "recovery_queue": summary["recovery_queue"][:args.top],
            "accounts": [r.to_dict() for r in summary["results"]],
        }, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
