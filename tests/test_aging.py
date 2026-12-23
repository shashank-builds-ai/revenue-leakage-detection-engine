"""Recovery aging buckets, expected recovery, collections worklist."""
import csv
import io
import json
from decimal import Decimal

import pytest

from revenue_leakage import (
    Direction, LeakageCategory, LeakageFinding, QueueItem,
    aging_report, bucket_for_age, expected_recovery, worklist_csv,
)
from revenue_leakage.cli import main

D = Decimal


def item(account="acct-1", amount="1000", confidence=1.0, age=10,
         category=LeakageCategory.UNBILLED_USAGE, direction=Direction.COLLECT,
         rank=1):
    finding = LeakageFinding(account, "2026-11", category, D(amount),
                             confidence, direction)
    return QueueItem(rank, finding, score=0.0, days_since_period_end=age)


def test_bucket_boundaries():
    assert bucket_for_age(0)[0] == "0-30"
    assert bucket_for_age(30)[0] == "0-30"
    assert bucket_for_age(31)[0] == "31-60"
    assert bucket_for_age(60)[0] == "31-60"
    assert bucket_for_age(61)[0] == "61-90"
    assert bucket_for_age(90)[0] == "61-90"
    assert bucket_for_age(91)[0] == "90+"
    assert bucket_for_age(10_000)[0] == "90+"
    with pytest.raises(ValueError):
        bucket_for_age(-1)


def test_expected_recovery_haircuts_confidence_and_age():
    fresh = item(amount="1000", confidence=0.9, age=10)
    assert expected_recovery(fresh.finding, 10) == D("900.00")
    stale = item(amount="1000", confidence=0.9, age=120)
    assert expected_recovery(stale.finding, 120) == D("360.00")  # x0.40
    assert expected_recovery(item(confidence=0.0).finding, 10) == D("0.00")


def test_report_buckets_totals_and_recovery_rate():
    report = aging_report([
        item(account="a", amount="1000", age=10),
        item(account="b", amount="2000", age=45),   # x0.85
        item(account="c", amount="500", age=200),   # x0.40
    ])
    by_label = {b.label: b for b in report.buckets}
    assert by_label["0-30"].expected_recovery == D("1000.00")
    assert by_label["31-60"].expected_recovery == D("1700.00")
    assert by_label["61-90"].findings == 0
    assert by_label["90+"].expected_recovery == D("200.00")
    assert report.total_collectable == D("3500.00")
    assert report.total_expected_recovery == D("2900.00")
    assert report.recovery_rate == pytest.approx(2900 / 3500, abs=1e-4)
    assert report.findings == 3


def test_credits_never_netted_into_collectable():
    report = aging_report([
        item(account="a", amount="1000", age=10),
        item(account="b", amount="400", age=10,
             category=LeakageCategory.DUPLICATE_INVOICE,
             direction=Direction.CREDIT),
    ])
    assert report.total_collectable == D("1000.00")
    assert report.total_expected_recovery == D("1000.00")
    assert report.total_credit_owed == D("400.00")
    cats = {c["category"]: c for c in report.by_category}
    assert cats["duplicate_invoice"]["credit_owed"] == 400.0
    assert cats["duplicate_invoice"]["expected_recovery"] == 0.0


def test_by_category_sorted_by_expected_recovery():
    report = aging_report([
        item(account="a", amount="100", age=10,
             category=LeakageCategory.STALE_PRICE),
        item(account="b", amount="900", age=10,
             category=LeakageCategory.MISSING_INVOICE),
        item(account="c", amount="300", age=10,
             category=LeakageCategory.STALE_PRICE),
    ])
    assert [c["category"] for c in report.by_category] == [
        "missing_invoice", "stale_price"]
    assert report.by_category[1]["collectable"] == 400.0
    assert report.by_category[1]["findings"] == 2


def test_empty_queue_and_custom_buckets():
    report = aging_report([])
    assert report.findings == 0 and report.recovery_rate == 0.0
    assert report.total_expected_recovery == D("0.00")
    assert worklist_csv([]).strip().count("\n") == 0  # header only
    custom = (("fresh", 7, D("1")), ("old", None, D("0.5")))
    aged = aging_report([item(amount="100", age=30)], buckets=custom)
    assert aged.buckets[1].label == "old"
    assert aged.total_expected_recovery == D("50.00")


def test_invalid_bucket_definitions_raise():
    with pytest.raises(ValueError):
        aging_report([], buckets=())
    with pytest.raises(ValueError):  # not open-ended
        aging_report([], buckets=(("a", 30, D("1")),))
    with pytest.raises(ValueError):  # factor out of range
        aging_report([], buckets=(("a", None, D("1.5")),))
    with pytest.raises(ValueError):  # non-increasing bounds
        aging_report([], buckets=(("a", 60, D("1")), ("b", 30, D("1")),
                                  ("c", None, D("1"))))
    with pytest.raises(ValueError):  # duplicate labels
        aging_report([], buckets=(("a", 30, D("1")), ("a", None, D("1"))))


def test_worklist_sorted_by_expected_recovery_credits_last_and_cli(capsys):
    rows = list(csv.DictReader(io.StringIO(worklist_csv([
        item(account="small-fresh", amount="100", age=5),
        item(account="big-stale", amount="1000", age=200),   # expected 400
        item(account="refund", amount="9999", age=5,
             direction=Direction.CREDIT,
             category=LeakageCategory.DUPLICATE_INVOICE),
    ]))))
    assert [r["account_id"] for r in rows] == [
        "big-stale", "small-fresh", "refund"]
    assert rows[0]["age_bucket"] == "90+"
    assert rows[0]["expected_recovery"] == "400.00"
    assert rows[2]["expected_recovery"] == "0.00"

    assert main(["demo", "--seed", "42", "--n", "60",
                 "--format", "aging"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["aging"]["findings"] > 0
    assert [b["bucket"] for b in payload["aging"]["buckets"]] == [
        "0-30", "31-60", "61-90", "90+"]
    assert main(["demo", "--seed", "42", "--n", "60",
                 "--format", "worklist"]) == 0
    assert capsys.readouterr().out.startswith("account_id,period,category")
