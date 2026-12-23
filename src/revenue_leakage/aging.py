"""Recovery aging: what the leakage is worth *now*, by age bucket.

The recovery queue ranks findings; finance leadership asks a different
question -- how much recoverable revenue sits in each aging bucket
(0-30 / 31-60 / 61-90 / 90+ days since period end), and what is it
realistically worth after collectability decay?  Old leakage is harder
to collect (contracts roll, contacts leave, dispute windows close), so
each finding's expected recovery is its amount haircut by confidence
and an explicit per-bucket collectability factor.  Credits owed to
customers are reported separately and never netted into a bucket's
collectable total -- you do not get to pay a refund with someone
else's unbilled usage.  Money stays ``Decimal`` end to end; the CSV
worklist is the same numbers, sorted by expected recovery, for the
collections team to work top-down.
"""

from __future__ import annotations

import csv
import io
from dataclasses import dataclass
from decimal import Decimal
from typing import Iterable, Sequence

from .engine import QueueItem
from .models import Direction, LeakageFinding, money

# (label, max days inclusive or None, collectability factor)
DEFAULT_BUCKETS: tuple[tuple[str, int | None, Decimal], ...] = (
    ("0-30", 30, Decimal("1.00")),
    ("31-60", 60, Decimal("0.85")),
    ("61-90", 90, Decimal("0.65")),
    ("90+", None, Decimal("0.40")),
)


def bucket_for_age(days_since_period_end: int,
                   buckets=DEFAULT_BUCKETS) -> tuple[str, Decimal]:
    """(bucket label, collectability factor) for an age in days."""
    if days_since_period_end < 0:
        raise ValueError("days_since_period_end must be >= 0")
    for label, max_days, factor in buckets:
        if max_days is None or days_since_period_end <= max_days:
            return label, factor
    raise ValueError("buckets must end with an open-ended (None) bucket")


def expected_recovery(finding: LeakageFinding, days_since_period_end: int,
                      buckets=DEFAULT_BUCKETS) -> Decimal:
    """Amount x confidence x age collectability, rounded to cents."""
    _, factor = bucket_for_age(days_since_period_end, buckets)
    return money(finding.recoverable_amount
                 * Decimal(str(finding.confidence)) * factor)


@dataclass(frozen=True)
class AgingBucket:
    label: str
    collectability_factor: Decimal
    findings: int
    collectable: Decimal       # gross COLLECT amount in bucket
    expected_recovery: Decimal  # after confidence + age haircut
    credit_owed: Decimal       # gross CREDIT amount (never netted)

    def to_dict(self) -> dict:
        return {"bucket": self.label,
                "collectability_factor": float(self.collectability_factor),
                "findings": self.findings,
                "collectable": float(self.collectable),
                "expected_recovery": float(self.expected_recovery),
                "credit_owed": float(self.credit_owed)}


@dataclass(frozen=True)
class AgingReport:
    buckets: tuple[AgingBucket, ...]
    by_category: tuple[dict, ...]  # expected recovery desc
    total_collectable: Decimal
    total_expected_recovery: Decimal
    total_credit_owed: Decimal
    findings: int

    @property
    def recovery_rate(self) -> float:
        """Expected / gross collectable (0 when nothing collectable)."""
        if not self.total_collectable:
            return 0.0
        return round(float(self.total_expected_recovery
                           / self.total_collectable), 4)

    def to_dict(self) -> dict:
        return {
            "buckets": [b.to_dict() for b in self.buckets],
            "by_category": list(self.by_category),
            "total_collectable": float(self.total_collectable),
            "total_expected_recovery": float(self.total_expected_recovery),
            "total_credit_owed": float(self.total_credit_owed),
            "recovery_rate": self.recovery_rate,
            "findings": self.findings,
        }


def _validate_buckets(buckets) -> None:
    if not buckets:
        raise ValueError("buckets must be non-empty")
    labels = [b[0] for b in buckets]
    if len(set(labels)) != len(labels):
        raise ValueError("bucket labels must be unique")
    previous = -1
    for label, max_days, factor in buckets:
        if not (Decimal("0") <= factor <= Decimal("1")):
            raise ValueError(f"bucket {label!r} factor must be in [0, 1]")
        if max_days is not None:
            if max_days <= previous:
                raise ValueError("bucket max-days must strictly increase")
            previous = max_days
    if buckets[-1][1] is not None:
        raise ValueError("last bucket must be open-ended (max_days=None)")


def aging_report(items: Iterable[QueueItem], buckets=DEFAULT_BUCKETS) -> AgingReport:
    """Age a recovery queue (``QueueItem``s carry each finding's age)."""
    _validate_buckets(buckets)
    per_bucket = {label: {"findings": 0, "collectable": Decimal("0"),
                          "expected": Decimal("0"), "credit": Decimal("0")}
                  for label, _, _ in buckets}
    per_category: dict[str, dict] = {}
    total_findings = 0
    for item in items:
        finding = item.finding
        label, _ = bucket_for_age(item.days_since_period_end, buckets)
        slot = per_bucket[label]
        slot["findings"] += 1
        total_findings += 1
        cat = per_category.setdefault(
            finding.category.value,
            {"category": finding.category.value, "findings": 0,
             "collectable": Decimal("0"), "expected": Decimal("0"),
             "credit": Decimal("0")})
        cat["findings"] += 1
        if finding.direction is Direction.CREDIT:
            slot["credit"] += finding.recoverable_amount
            cat["credit"] += finding.recoverable_amount
        else:
            expected = expected_recovery(finding, item.days_since_period_end,
                                         buckets)
            slot["collectable"] += finding.recoverable_amount
            slot["expected"] += expected
            cat["collectable"] += finding.recoverable_amount
            cat["expected"] += expected
    bucket_rows = tuple(
        AgingBucket(label=label, collectability_factor=factor,
                    findings=per_bucket[label]["findings"],
                    collectable=money(per_bucket[label]["collectable"]),
                    expected_recovery=money(per_bucket[label]["expected"]),
                    credit_owed=money(per_bucket[label]["credit"]))
        for label, _, factor in buckets)
    category_rows = tuple(
        {"category": c["category"], "findings": c["findings"],
         "collectable": float(money(c["collectable"])),
         "expected_recovery": float(money(c["expected"])),
         "credit_owed": float(money(c["credit"]))}
        for c in sorted(per_category.values(),
                        key=lambda c: (-c["expected"], c["category"])))
    return AgingReport(
        buckets=bucket_rows, by_category=category_rows,
        total_collectable=money(sum((b.collectable for b in bucket_rows),
                                    Decimal("0"))),
        total_expected_recovery=money(sum(
            (b.expected_recovery for b in bucket_rows), Decimal("0"))),
        total_credit_owed=money(sum((b.credit_owed for b in bucket_rows),
                                    Decimal("0"))),
        findings=total_findings)


def worklist_csv(items: Sequence[QueueItem], buckets=DEFAULT_BUCKETS) -> str:
    """Collections worklist CSV, highest expected recovery first.

    Credit findings sort last (they are refunds to process, not revenue
    to chase) but stay on the list so nothing is silently dropped.
    """
    _validate_buckets(buckets)
    rows = []
    for item in items:
        finding = item.finding
        label, factor = bucket_for_age(item.days_since_period_end, buckets)
        is_credit = finding.direction is Direction.CREDIT
        rows.append({
            "account_id": finding.account_id, "period": finding.period,
            "category": finding.category.value,
            "direction": finding.direction.value,
            "amount": str(money(finding.recoverable_amount)),
            "confidence": finding.confidence,
            "days_since_period_end": item.days_since_period_end,
            "age_bucket": label,
            "collectability_factor": str(factor),
            "expected_recovery": "0.00" if is_credit else str(
                expected_recovery(finding, item.days_since_period_end, buckets)),
            "_sort": (is_credit,
                      -float(expected_recovery(
                          finding, item.days_since_period_end, buckets))
                      if not is_credit else 0.0,
                      finding.account_id, finding.category.value),
        })
    rows.sort(key=lambda r: r["_sort"])
    buffer = io.StringIO()
    fields = [k for k in rows[0] if not k.startswith("_")] if rows else [
        "account_id", "period", "category", "direction", "amount",
        "confidence", "days_since_period_end", "age_bucket",
        "collectability_factor", "expected_recovery"]
    writer = csv.DictWriter(buffer, fieldnames=fields, extrasaction="ignore")
    writer.writeheader()
    writer.writerows(rows)
    return buffer.getvalue()
