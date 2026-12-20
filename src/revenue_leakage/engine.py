"""Audit engine and the prioritised recovery queue.

Finance teams don't work findings in discovery order; they work the
largest, most confident, most recent dollars first (old leakage is harder
to collect). The queue score makes that ordering explicit.
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from .detection import DEFAULT_MIN_AMOUNT, detect
from .models import AccountBundle, AuditResult, Direction, LeakageFinding, money
from .pricing import expected_charge


@dataclass(frozen=True)
class QueueItem:
    rank: int
    finding: LeakageFinding
    score: float
    days_since_period_end: int

    def to_dict(self) -> dict:
        return {"rank": self.rank, "score": round(self.score, 2),
                "days_since_period_end": self.days_since_period_end,
                **self.finding.to_dict()}


def queue_score(finding: LeakageFinding, days_since_period_end: int) -> float:
    """Amount x confidence, decaying with age (collectability)."""
    age_factor = 1.0 / (1.0 + max(0, days_since_period_end) / 180.0)
    return float(finding.recoverable_amount) * finding.confidence * age_factor


class LeakageEngine:
    def __init__(self, min_amount: Decimal = DEFAULT_MIN_AMOUNT) -> None:
        self.min_amount = min_amount

    def audit(self, bundle: AccountBundle) -> AuditResult:
        expected = expected_charge(bundle.contract, bundle.usage)
        findings = detect(bundle, min_amount=self.min_amount)
        # Billed total excludes duplicate copies (they are credit findings).
        duplicate_ids = set()
        seen = set()
        for inv in bundle.invoices:
            keys = {inv.signature(), (inv.period, inv.total)}
            if keys & seen:
                duplicate_ids.add(id(inv))
            seen |= keys
        billed = money(sum((inv.total for inv in bundle.invoices
                            if id(inv) not in duplicate_ids), Decimal("0")))
        return AuditResult(bundle.contract.account_id, bundle.usage.period,
                           expected, billed, findings)

    def audit_many(self, bundles: list[AccountBundle]) -> dict:
        results = [self.audit(b) for b in bundles]
        items: list[tuple[float, int, LeakageFinding]] = []
        for bundle, result in zip(bundles, results):
            for finding in result.findings:
                items.append((queue_score(finding, bundle.days_since_period_end),
                              bundle.days_since_period_end, finding))
        items.sort(key=lambda x: (-x[0], x[2].account_id, x[2].category.value))
        queue = [QueueItem(i + 1, finding, score, age)
                 for i, (score, age, finding) in enumerate(items)]
        collectable = money(sum((r.collectable for r in results), Decimal("0")))
        credit = money(sum((r.credit_owed for r in results), Decimal("0")))
        expected_total = money(sum((r.expected.total for r in results), Decimal("0")))
        return {
            "accounts_audited": len(results),
            "accounts_with_findings": sum(1 for r in results if r.findings),
            "expected_revenue": float(expected_total),
            "collectable": float(collectable),
            "credit_owed": float(credit),
            "net_recoverable": float(money(collectable - credit)),
            "leakage_rate": round(float(collectable / expected_total), 4)
            if expected_total else 0.0,
            "recovery_queue": [q.to_dict() for q in queue],
            "results": results,
        }
