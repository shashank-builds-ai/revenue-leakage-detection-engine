# Revenue Leakage Detection Engine

SaaS **contract vs. metered usage vs. issued invoice** reconciliation,
built **from scratch in pure Python** (stdlib only, zero runtime
dependencies, `Decimal` money throughout). It recomputes what each
account *should* have been billed — base fee, seats, tiered usage,
included allowances, proration, capped discounts — diffs it against the
invoices that actually went out, and emits findings with a recoverable
amount, a confidence, and line-level evidence, ranked into a recovery
queue finance can work top-down.

A Forward Deployed Engineer-style build: revenue leakage is one of the
highest-ROI problems inside a SaaS customer's billing stack, and the fix
is rarely a model — it is exact reconciliation with evidence a finance
team can act on.

> **Honest data note:** all data is synthetic — seeded accounts across
> three plans with labelled leakage injected into otherwise-correct
> invoices, plus deliberate messiness (metering noise, unrecorded discount
> amendments, split invoice lines). Metrics below measure this pipeline
> on simulated patterns, not on any real billing system.

## Measured results (synthetic, seed 42, n=300 accounts)

From an actual run of `revenue-leakage evaluate --seed 42 --n 300`
(178 accounts with injected leakage, $71,255.91 true leaked dollars):

| Metric | Result |
|---|---|
| Precision (all categories) | **0.886** |
| Recall (all categories) | **1.000** |
| Dollar capture rate | **0.9998** ($71,242.92 of $71,255.91) |
| False-positive dollars | $744.95 |
| Mean amount error (matched findings) | $1.10 |

Per-category precision/recall: unbilled usage 0.695/1.000 (metering
noise in the synthetic usage records is the main false-positive source —
exactly the failure mode to expect in production), discount overrun
0.853/1.000 (unrecorded approved amendments look identical to overruns
until someone checks the contract file), and 1.000/1.000 for underpriced,
missing invoice, duplicate invoice, and stale price. 57 tests.

## The business problem

SaaS revenue leaks quietly: usage above the included allowance never
gets invoiced, a price rise updates the price book but not existing
subscriptions (stale price), a discount negotiated for one quarter runs
forever, an invoice job silently skips an account, or a retry double-
charges a customer. Each is small; together they are typically a
meaningful percentage of revenue — and every one is detectable by
recomputing the expected charge and explaining the difference.

## Leakage categories

| Category | Meaning | Direction |
|---|---|---|
| `unbilled_usage` | Billable seats/units above the included allowance were not invoiced (quantity shortfall) | Collect |
| `underpriced` | Billed quantity at below-contract price (incl. base-fee shortfall) | Collect |
| `stale_price` | Billed exactly at the legacy pre-rise price — price book never updated | Collect |
| `missing_invoice` | Expected charge exists, no invoice issued | Collect |
| `duplicate_invoice` | Same period + identical total/signature issued twice | **Credit owed** |
| `discount_overrun` | Discount billed beyond the contractual cap | Collect |

The usage/seat shortfall is decomposed algebraically —
`(billable − billed) × expected price` (unbilled) plus
`billed × (expected − billed price)` (underpriced/stale) — so categories
never double-count the same dollar, and an unexplained residual is
flagged separately at low confidence instead of being silently absorbed.

## What it does

- **Expected-charge engine** — prorated base fee and seats, included
  allowances, cumulative usage tiers with a per-tier breakdown, agreed
  discount capped at the contractual maximum, cent-exact `Decimal`
  rounding (components rounded once, total = sum of components).
- **Detection with evidence** — every finding carries the arithmetic:
  *"usage billed at $0.0110 vs contract $0.0150 on 50000 units = $200.00
  (matches legacy pre-rise price)"*. Materiality threshold suppresses
  sub-dollar noise.
- **Recovery queue** — findings ranked by amount × confidence × age decay
  (old leakage is harder to collect), with collectable vs. credit-owed
  totals and a leakage rate.
- **Synthetic labelled accounts + evaluation** — per-category
  precision/recall, dollar capture rate, false-positive dollars, amount
  error.

## Architecture

```mermaid
flowchart LR
    C[Contract<br/>plan, tiers, discount cap] --> E[Expected charge<br/>Decimal, prorated, tiered]
    U[Metered usage<br/>seats + units] --> E
    E --> D{Reconcile}
    I[Issued invoices] --> D
    D --> F[Findings<br/>category, $, confidence, evidence]
    F --> Q[Recovery queue<br/>amount x confidence x age decay]
    F --> S[Summary<br/>collectable / credit owed / leakage rate]
```

## Quickstart

```bash
pip install -e .                 # or just use PYTHONPATH=src
revenue-leakage demo                       # audit 300 synthetic accounts (JSON)
revenue-leakage evaluate --seed 42 --n 300 # precision/recall + dollar capture
revenue-leakage audit --input examples/accounts.json
python examples/quickstart.py              # programmatic API
pytest                                     # 57 tests
```

Python API:

```python
from decimal import Decimal
from revenue_leakage import (AccountBundle, Contract, Invoice, InvoiceLine,
                             LeakageEngine, PricingTier, UsageRecord)

contract = Contract(account_id="acct-acme", plan="growth",
                    base_fee=Decimal("499"), included_seats=25,
                    seat_price=Decimal("18"), included_units=10_000,
                    usage_tiers=(PricingTier(50_000, Decimal("0.015")),
                                 PricingTier(None, Decimal("0.006"))),
                    discount_pct=Decimal("0.10"),
                    max_discount_pct=Decimal("0.10"),
                    legacy_unit_price=Decimal("0.011"))
# ... build usage + invoices, then:
result = LeakageEngine().audit(AccountBundle(contract, usage, invoices))
for finding in result.findings:
    print(finding.category, finding.recoverable_amount, finding.evidence)
```

## Recovery aging & collections worklist

The recovery queue ranks findings; finance leadership asks how much
recoverable revenue sits in each aging bucket and what it is worth
*now*. `aging_report` buckets queue items by days since period end
(0–30 / 31–60 / 61–90 / 90+) and haircuts each finding by confidence
and an explicit per-bucket collectability factor (1.00 / 0.85 / 0.65 /
0.40 — old leakage is harder to collect), giving gross collectable vs
expected recovery per bucket and per category. Credits owed to
customers are reported separately and never netted into collectable
totals. `worklist_csv` is the same numbers as a collections worklist,
highest expected recovery first, refunds last but never dropped.
Money stays `Decimal` throughout. On the synthetic demo
(`--seed 42 --n 60`) the 61–90 bucket holds $1,620.29 collectable
worth $987.80 expected — synthetic labelled leakage, not real revenue.

```bash
revenue-leakage demo --seed 42 --n 300 --format aging     # bucket report (JSON)
revenue-leakage demo --seed 42 --n 300 --format worklist  # collections CSV
```

```python
from revenue_leakage import LeakageEngine, aging_report, worklist_csv
summary = LeakageEngine().audit_many(bundles)   # queue carries each age
# aging_report / worklist_csv take QueueItems; see cli._queue_items
```

## Design choices

- **`Decimal` everywhere** — float rounding has no place in a system
  whose job is finding missing dollars.
- **Exact reconciliation over anomaly detection** — when the contract is
  known, the expected charge is computable; evidence-grade arithmetic
  beats a statistical flag finance cannot act on. (The residual check
  covers what line-level rules cannot explain.)
- **Stale price as its own category** — the fix is updating the price
  book for a cohort, not renegotiating one quote; conflating it with
  generic underpricing hides the systemic cause.
- **Duplicate = credit, not revenue** — over-billing is reported as money
  owed back, keeping the recovery queue honest.
- **Stdlib only** — drops into any customer environment, air-gapped
  included.

## Layout

```
src/revenue_leakage/
  models.py      Contract, UsageRecord, Invoice, findings (Decimal money)
  pricing.py     expected-charge calculation + correct-invoice builder
  detection.py   six leakage categories, algebraic decomposition, evidence
  engine.py      audit + prioritised recovery queue
  synthetic.py   seeded accounts with injected labelled leakage + noise
  evaluation.py  per-category P/R, dollar capture, FP dollars
  aging.py       recovery aging buckets + expected recovery + worklist CSV
  cli.py         demo | evaluate | audit (JSON/aging/worklist CSV)
tests/           57 tests
examples/        accounts.json, quickstart.py
```

## License

MIT — see [LICENSE](LICENSE).
