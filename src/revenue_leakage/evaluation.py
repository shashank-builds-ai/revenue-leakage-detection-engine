"""Evaluation against injected ground truth.

A finding matches truth when account + category agree. Dollar capture is
the share of true leaked dollars the engine surfaces (capped per account
at the true amount, so over-claiming cannot inflate it).
"""
from __future__ import annotations

from collections import Counter
from decimal import Decimal

from .engine import LeakageEngine
from .models import LeakageCategory, money
from .synthetic import SyntheticAccount, generate_accounts


def evaluate(accounts: list[SyntheticAccount] | None = None,
             seed: int = 42, n: int = 300) -> dict:
    accounts = accounts if accounts is not None else generate_accounts(seed, n)
    engine = LeakageEngine()

    truth_by_key: dict[tuple[str, LeakageCategory], Decimal] = {}
    for account in accounts:
        if account.truth:
            truth_by_key[(account.truth.account_id,
                          account.truth.category)] = account.truth.amount

    tp, fp, fn = Counter(), Counter(), Counter()
    captured = Decimal("0")
    false_positive_dollars = Decimal("0")
    amount_errors: list[Decimal] = []
    matched_keys: set[tuple[str, LeakageCategory]] = set()

    for account in accounts:
        result = engine.audit(account.bundle)
        for finding in result.findings:
            key = (finding.account_id, finding.category)
            if key in truth_by_key and key not in matched_keys:
                tp[finding.category] += 1
                matched_keys.add(key)
                captured += min(finding.recoverable_amount, truth_by_key[key])
                amount_errors.append(abs(finding.recoverable_amount
                                         - truth_by_key[key]))
            else:
                fp[finding.category] += 1
                false_positive_dollars += finding.recoverable_amount
    for key in truth_by_key:
        if key not in matched_keys:
            fn[key[1]] += 1

    def pr(category: LeakageCategory) -> tuple[float, float]:
        precision = tp[category] / (tp[category] + fp[category]) \
            if tp[category] + fp[category] else 1.0
        recall = tp[category] / (tp[category] + fn[category]) \
            if tp[category] + fn[category] else 1.0
        return round(precision, 4), round(recall, 4)

    total_truth = sum(truth_by_key.values(), Decimal("0"))
    total_tp, total_fp, total_fn = sum(tp.values()), sum(fp.values()), sum(fn.values())
    summary = engine.audit_many([a.bundle for a in accounts])
    return {
        "n_accounts": len(accounts),
        "accounts_with_leakage": sum(1 for a in accounts if a.truth),
        "precision": round(total_tp / (total_tp + total_fp), 4)
        if total_tp + total_fp else 1.0,
        "recall": round(total_tp / (total_tp + total_fn), 4)
        if total_tp + total_fn else 1.0,
        "per_category": {
            c.value: {"precision": pr(c)[0], "recall": pr(c)[1],
                      "tp": tp[c], "fp": fp[c], "fn": fn[c]}
            for c in LeakageCategory
        },
        "true_leaked_dollars": float(money(total_truth)),
        "captured_dollars": float(money(captured)),
        "dollar_capture_rate": round(float(captured / total_truth), 4)
        if total_truth else 0.0,
        "false_positive_dollars": float(money(false_positive_dollars)),
        "mean_amount_error_matched": float(money(
            sum(amount_errors, Decimal("0")) / len(amount_errors)))
        if amount_errors else 0.0,
        "expected_revenue": summary["expected_revenue"],
        "collectable": summary["collectable"],
        "credit_owed": summary["credit_owed"],
        "leakage_rate": summary["leakage_rate"],
    }
