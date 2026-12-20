import json
from dataclasses import replace

import pytest

from conftest import D, make_contract, make_usage
from revenue_leakage import (AccountBundle, LeakageEngine, LeakageFinding,
                             LeakageCategory, correct_invoice, evaluate,
                             generate_accounts, queue_score)
from revenue_leakage.cli import bundle_from_dict, main


def missing_bundle(account_id, days=30):
    contract = make_contract(account_id)
    return AccountBundle(contract, make_usage(account_id), (),
                         days_since_period_end=days)


def test_audit_totals():
    engine = LeakageEngine()
    result = engine.audit(missing_bundle("acct-1"))
    assert result.collectable == D("1367.10")
    assert result.credit_owed == 0
    assert result.billed_total == 0


def test_audit_many_summary_and_queue_order():
    engine = LeakageEngine()
    bundles = [missing_bundle("acct-small", days=10),
               missing_bundle("acct-old", days=300)]
    # Make acct-small genuinely smaller: starter-like base fee.
    small_contract = make_contract("acct-small", base_fee=D("99"))
    bundles[0] = AccountBundle(small_contract,
                               make_usage("acct-small", seats=26, units=11000), (),
                               days_since_period_end=10)
    summary = engine.audit_many(bundles)
    assert summary["accounts_audited"] == 2
    assert summary["accounts_with_findings"] == 2
    queue = summary["recovery_queue"]
    assert [q["rank"] for q in queue] == [1, 2]
    # Larger + older still outranks much smaller + recent here.
    assert queue[0]["account_id"] == "acct-old"
    assert summary["collectable"] > 0
    assert 0 < summary["leakage_rate"] <= 1


def test_queue_score_decays_with_age_and_scales_with_confidence():
    finding = LeakageFinding("a", "2026-11", LeakageCategory.UNBILLED_USAGE,
                             D("1000"), 0.9)
    assert queue_score(finding, 10) > queue_score(finding, 300)
    low_conf = replace(finding, confidence=0.5)
    assert queue_score(finding, 10) > queue_score(low_conf, 10)


def test_clean_accounts_not_in_queue():
    contract, usage = make_contract(), make_usage()
    bundle = AccountBundle(contract, usage,
                           (correct_invoice(contract, usage, "INV-1"),))
    summary = LeakageEngine().audit_many([bundle])
    assert summary["recovery_queue"] == []
    assert summary["collectable"] == 0.0


def test_synthetic_deterministic_and_labelled():
    a = generate_accounts(seed=42, n=80)
    b = generate_accounts(seed=42, n=80)
    assert [x.truth for x in a] == [x.truth for x in b]
    assert any(x.truth for x in a) and any(x.truth is None for x in a)
    categories = {x.truth.category for x in a if x.truth}
    assert len(categories) >= 4


def test_evaluation_metrics_sane():
    metrics = evaluate(seed=42, n=300)
    assert metrics["n_accounts"] == 300
    assert metrics["precision"] > 0.8
    assert metrics["recall"] > 0.95
    assert metrics["dollar_capture_rate"] > 0.95
    assert metrics["false_positive_dollars"] >= 0
    for category, stats in metrics["per_category"].items():
        assert 0.0 <= stats["precision"] <= 1.0, category
        assert 0.0 <= stats["recall"] <= 1.0, category


def test_evaluation_reproducible():
    assert evaluate(seed=7, n=120) == evaluate(seed=7, n=120)


def test_cli_evaluate(capsys):
    assert main(["evaluate", "--seed", "42", "--n", "100"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["n_accounts"] == 100
    assert "dollar_capture_rate" in payload


def test_cli_demo(capsys):
    assert main(["demo", "--seed", "42", "--n", "100"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["accounts_audited"] == 100
    assert len(payload["recovery_queue_top_10"]) <= 10


def test_cli_audit_input_file(capsys, tmp_path):
    path = tmp_path / "accounts.json"
    path.write_text(json.dumps([{
        "contract": {"account_id": "acct-1", "plan": "starter", "base_fee": 99,
                     "included_seats": 5, "seat_price": 12,
                     "included_units": 1000,
                     "usage_tiers": [{"up_to_units": None, "unit_price": 0.02}]},
        "usage": {"period": "2026-11", "seats_used": 8, "units_used": 5000},
        "invoices": [],
    }]))
    assert main(["audit", "--input", str(path)]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["accounts_audited"] == 1
    assert payload["recovery_queue"][0]["category"] == "missing_invoice"
    assert payload["collectable"] == 215.0


def test_bundle_from_dict_parses_decimals():
    bundle = bundle_from_dict({
        "contract": {"account_id": "a", "base_fee": "99.99",
                     "usage_tiers": [{"up_to_units": 100, "unit_price": "0.015"},
                                     {"up_to_units": None, "unit_price": "0.006"}],
                     "discount_pct": "0.10", "max_discount_pct": "0.10"},
        "usage": {"seats_used": 3, "units_used": 500},
        "invoices": [{"invoice_id": "I-1", "lines": [
            {"kind": "base", "quantity": 1, "unit_price": "99.99",
             "amount": "99.99"}]}],
    })
    assert bundle.contract.base_fee == D("99.99")
    assert bundle.invoices[0].total == D("99.99")


def test_bundle_account_mismatch_rejected():
    with pytest.raises(ValueError):
        AccountBundle(make_contract("acct-1"), make_usage("acct-2"), ())
