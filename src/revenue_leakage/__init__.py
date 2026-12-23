"""Revenue Leakage Detection Engine.

Reconciles SaaS contracts vs. metered usage vs. issued invoices to find
leaked revenue: unbilled usage, underpricing, missing and duplicate
invoices, discount overruns, and stale price-book prices — each finding
with a recoverable amount, confidence, and line-level evidence, ranked
into a recovery queue. Stdlib only; money is Decimal throughout.
"""
from .aging import (AgingBucket, AgingReport, aging_report, bucket_for_age,
                    expected_recovery, worklist_csv)
from .detection import detect
from .engine import LeakageEngine, QueueItem, queue_score
from .evaluation import evaluate
from .models import (AccountBundle, AuditResult, Contract, Direction,
                     ExpectedCharge, Invoice, InvoiceLine, LeakageCategory,
                     LeakageFinding, PricingTier, UsageRecord)
from .pricing import correct_invoice, expected_charge, tiered_usage_charge
from .synthetic import SyntheticAccount, TruthRecord, generate_accounts

__version__ = "0.1.0"
__all__ = [
    "AccountBundle", "AgingBucket", "AgingReport", "AuditResult",
    "Contract", "Direction",
    "ExpectedCharge", "Invoice", "InvoiceLine", "LeakageCategory",
    "LeakageEngine", "LeakageFinding", "PricingTier", "QueueItem",
    "SyntheticAccount", "TruthRecord", "UsageRecord",
    "aging_report", "bucket_for_age", "correct_invoice", "detect",
    "evaluate", "expected_charge", "expected_recovery",
    "generate_accounts", "queue_score", "tiered_usage_charge",
    "worklist_csv",
]
