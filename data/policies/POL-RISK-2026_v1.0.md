---
policy_doc_id: POL-RISK-2026
policy_title: Demonstration Liquidity, Anomaly & Stress Risk Policy
policy_version: v1.0
status: DEMONSTRATION SYNTHETIC POLICY - FOR TESTING ONLY (NOT REAL BANK OR REGULATORY POLICY)
---

# Demonstration Liquidity, Anomaly & Stress Risk Policy (v1.0)

> **Notice:** This is a synthetic demonstration lending policy created solely for local testing of LendFlow AI. It is not a real bank, regulatory, or underwriting policy.

## Section 4.1: Liquidity Reserve Buffer
- Applicants should maintain an available bank balance covering at least `1.0` month of recurring expenses (`cash_buffer_months >= 1.0`).
- A cash buffer below `1.0` month elevates liquidity risk and requires human underwriter review.

## Section 4.2: Non-Earned Inflows, One-Off Outflows & Cash-Flow Stress
- Refunds, internal transfers, and unclassified bank credits must not be counted as verified recurring earned income. Elevated non-salary inflows (`> 25%` of total credits) require income stability review.
- Isolated one-off capital or equipment purchases are excluded from recurring monthly expense calculations, while credit card bill payments must not be double-counted alongside itemized retail card purchases.
- If cash-flow stress simulation shows a high probability of negative monthly cash flow (`> 30%`) or synthetic anomaly flags appear, escalate for human underwriter review.
