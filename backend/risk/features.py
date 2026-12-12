"""Risk feature engineering and explainable rule-based financial flags (no automated decisions)."""
from typing import List, Optional, Tuple

from backend.models.financial import (
    DebtEvidenceStatus,
    ExpenseAndLiabilityAnalysis,
    FinancialFlag,
    FinancialRatiosResult,
    IncomeAnalysis,
    NormalizedFinancialData,
    RiskFeatureSet,
)
from backend.models.schemas import ExtractionResponse


def build_risk_features_and_flags(
    extraction: ExtractionResponse,
    normalized: NormalizedFinancialData,
    income: IncomeAnalysis,
    expenses: ExpenseAndLiabilityAnalysis,
    ratios: FinancialRatiosResult,
) -> Tuple[RiskFeatureSet, List[FinancialFlag]]:
    """Produce explainable financial flags and structured ML-ready risk features."""
    flags: List[FinancialFlag] = []
    source_docs = [d.filename for d in extraction.documents if not d.is_duplicate]

    # 1. Payslip vs. Bank salary credit verification flag
    if income.salary_matches_payslip is False and income.monthly_net_income is not None:
        flags.append(
            FinancialFlag(
                flag_id="salary_credit_discrepancy",
                category="income_verification",
                severity="high",
                title="Payslip Net Pay vs. Bank Salary Credit Mismatch",
                reason=(
                    f"Payslip net pay (${income.monthly_net_income:,.2f}) differs from bank salary "
                    f"credits (${income.bank_salary_credits_total:,.2f}) by "
                    f"{income.payslip_vs_bank_variance_pct:+.2f}%."
                ),
                evidence={
                    "payslip_net_pay": income.monthly_net_income,
                    "bank_salary_credits_total": income.bank_salary_credits_total,
                    "variance_pct": income.payslip_vs_bank_variance_pct,
                },
                source_documents=source_docs,
                requires_human_review=True,
            )
        )

    # 2. Period-aware Payslip YTD vs. ITR historical comparison
    if (
        income.current_ytd_gross is not None
        and income.historical_annual_income is not None
        and income.historical_annual_income > 0
    ):
        if income.same_reporting_period:
            if income.current_ytd_gross > income.historical_annual_income * 1.20:
                flags.append(
                    FinancialFlag(
                        flag_id="same_period_ytd_itr_mismatch",
                        category="income_consistency",
                        severity="high",
                        title="Same-Period YTD vs. ITR Income Discrepancy",
                        reason=(
                            f"Payslip YTD gross (${income.current_ytd_gross:,.2f}) exceeds same-period "
                            f"ITR gross annual income (${income.historical_annual_income:,.2f}) by more than 20%."
                        ),
                        evidence={
                            "current_ytd_gross": income.current_ytd_gross,
                            "historical_annual_income": income.historical_annual_income,
                            "year": income.current_pay_year,
                        },
                        source_documents=source_docs,
                        requires_human_review=True,
                    )
                )
        else:
            pct_diff = round(
                (income.current_ytd_gross - income.historical_annual_income)
                / income.historical_annual_income
                * 100.0,
                2,
            )
            if abs(pct_diff) > 20.0:
                flags.append(
                    FinancialFlag(
                        flag_id="cross_period_income_shift",
                        category="income_context",
                        severity="medium",
                        title="Cross-Period Income Variance (Contextual Review)",
                        reason=(
                            f"{income.period_comparison_context}. Observed variance: {pct_diff:+.2f}%."
                        ),
                        evidence={
                            "current_ytd_gross": income.current_ytd_gross,
                            "current_pay_year": income.current_pay_year,
                            "historical_annual_income": income.historical_annual_income,
                            "historical_assessment_year": income.historical_assessment_year,
                            "same_reporting_period": False,
                            "is_confirmed_inconsistency": False,
                        },
                        source_documents=source_docs,
                        requires_human_review=True,
                    )
                )

    # 3. Irregular / unclassified bank credits warning
    if income.irregular_income_share is not None and income.irregular_income_share > 0.25:
        flags.append(
            FinancialFlag(
                flag_id="high_irregular_credit_share",
                category="income_stability",
                severity="medium",
                title="Elevated Non-Salary Bank Inflows",
                reason=(
                    f"Non-salary identifiable/unclassified credits represent "
                    f"{income.irregular_income_share:.1%} of bank inflows; refunds and internal "
                    "transfers were excluded from earned income."
                ),
                evidence={
                    "irregular_income_share": income.irregular_income_share,
                    "other_identifiable_income": income.bank_other_identifiable_income_total,
                    "unclassified_credits": income.bank_unclassified_credits_total,
                    "refunds_excluded": income.bank_refund_credits_total,
                    "transfers_excluded": income.bank_internal_transfers_total,
                },
                source_documents=source_docs,
                requires_human_review=True,
            )
        )

    # 4. DTI thresholds (consistent with AugmentedUnderwriterAgent 36% / 43% bands)
    if ratios.dti_ratio is not None:
        if ratios.dti_ratio > 0.43:
            flags.append(
                FinancialFlag(
                    flag_id="dti_high",
                    category="debt_burden",
                    severity="high",
                    title="High Debt-to-Income Ratio",
                    reason=(
                        f"Evidence-based DTI of {ratios.dti_ratio:.2%} ({ratios.dti_reference_income} income) "
                        "exceeds the 43% policy threshold."
                    ),
                    evidence={
                        "dti_ratio": ratios.dti_ratio,
                        "monthly_debt_obligations": expenses.monthly_debt_obligations,
                        "debt_evidence_status": ratios.dti_evidence_status.value,
                    },
                    source_documents=source_docs,
                    requires_human_review=True,
                )
            )
        elif ratios.dti_ratio > 0.36:
            flags.append(
                FinancialFlag(
                    flag_id="dti_elevated",
                    category="debt_burden",
                    severity="medium",
                    title="Elevated Debt-to-Income Ratio",
                    reason=(
                        f"Evidence-based DTI of {ratios.dti_ratio:.2%} exceeds the 36% caution threshold."
                    ),
                    evidence={
                        "dti_ratio": ratios.dti_ratio,
                        "monthly_debt_obligations": expenses.monthly_debt_obligations,
                        "debt_evidence_status": ratios.dti_evidence_status.value,
                    },
                    source_documents=source_docs,
                    requires_human_review=False,
                )
            )

    # 5. Partial or missing debt evidence flag
    if ratios.dti_evidence_status in (DebtEvidenceStatus.PARTIAL, DebtEvidenceStatus.INSUFFICIENT):
        flags.append(
            FinancialFlag(
                flag_id="dti_evidence_incomplete",
                category="data_completeness",
                severity="medium" if ratios.dti_evidence_status == DebtEvidenceStatus.INSUFFICIENT else "low",
                title="Incomplete Debt Obligation Evidence",
                reason=expenses.debt_evidence_explanation,
                evidence={
                    "debt_evidence_status": ratios.dti_evidence_status.value,
                    "unclassified_debits_total": expenses.unclassified_debits_total,
                    "missing_inputs": ratios.missing_inputs,
                },
                source_documents=source_docs,
                requires_human_review=True,
            )
        )

    # 6. Disposable income & cash-flow cushion
    if ratios.monthly_disposable_income is not None and ratios.monthly_disposable_income < 0:
        flags.append(
            FinancialFlag(
                flag_id="negative_disposable_income",
                category="cash_flow",
                severity="high",
                title="Negative Monthly Disposable Income",
                reason=(
                    f"Monthly recurring expenses (${expenses.monthly_recurring_expenses:,.2f}) exceed "
                    f"monthly net income (${income.monthly_net_income:,.2f})."
                ),
                evidence={"monthly_disposable_income": ratios.monthly_disposable_income},
                source_documents=source_docs,
                requires_human_review=True,
            )
        )
    elif ratios.income_to_expense_ratio is not None and ratios.income_to_expense_ratio < 1.15:
        flags.append(
            FinancialFlag(
                flag_id="tight_cash_flow_coverage",
                category="cash_flow",
                severity="medium",
                title="Tight Income-to-Expense Margin",
                reason=(
                    f"Income-to-expense ratio of {ratios.income_to_expense_ratio:.2f} provides limited "
                    "cushion for new debt service."
                ),
                evidence={"income_to_expense_ratio": ratios.income_to_expense_ratio},
                source_documents=source_docs,
                requires_human_review=True,
            )
        )

    # 7. Liquidity buffer
    if ratios.cash_buffer_months is not None and ratios.cash_buffer_months < 1.0:
        flags.append(
            FinancialFlag(
                flag_id="low_liquidity_buffer",
                category="liquidity",
                severity="medium",
                title="Low Cash Reserve Buffer",
                reason=(
                    f"Available bank balance covers only {ratios.cash_buffer_months:.2f} months "
                    "of recurring expenses."
                ),
                evidence={"cash_buffer_months": ratios.cash_buffer_months},
                source_documents=source_docs,
                requires_human_review=False,
            )
        )

    # 8. Upstream identity/document conflicts from Phase 1 (flagged for review, never auto-declined)
    if extraction.warnings or normalized.income.conflicts:
        flags.append(
            FinancialFlag(
                flag_id="upstream_document_discrepancies",
                category="document_consistency",
                severity="high",
                title="Cross-Document Identity or Income Discrepancies",
                reason="Upstream intake checks identified cross-document conflicts requiring human verification.",
                evidence={
                    "intake_warnings": extraction.warnings,
                    "normalization_conflicts": normalized.income.conflicts,
                },
                source_documents=source_docs,
                requires_human_review=True,
            )
        )

    # --- Risk Feature Engineering ---
    consistency_score: Optional[float] = None
    if income.salary_matches_payslip is not None:
        if income.salary_matches_payslip:
            consistency_score = 1.0
        elif income.payslip_vs_bank_variance_pct is not None:
            consistency_score = round(
                max(0.0, 1.0 - min(1.0, abs(income.payslip_vs_bank_variance_pct) / 100.0)), 4
            )

    stability_score: Optional[float] = None
    if income.monthly_net_income is not None:
        base_stab = 0.85 if income.bank_salary_credits_total > 0 else 0.55
        penalty = (income.irregular_income_share or 0.0) * 0.4
        stability_score = round(max(0.0, min(1.0, base_stab - penalty)), 4)

    discrepancy_count = sum(
        1 for f in flags if f.category in ("income_verification", "income_consistency", "document_consistency")
    )

    risk_features = RiskFeatureSet(
        monthly_gross_income=income.monthly_gross_income,
        monthly_net_income=income.monthly_net_income,
        monthly_recurring_expenses=expenses.monthly_recurring_expenses,
        monthly_debt_obligations=expenses.monthly_debt_obligations,
        monthly_disposable_income=ratios.monthly_disposable_income,
        available_bank_balance=normalized.bank.closing_balance if normalized.bank else None,
        dti_ratio=ratios.dti_ratio,
        income_to_expense_ratio=ratios.income_to_expense_ratio,
        expense_burden_ratio=ratios.expense_burden_ratio,
        cash_buffer_months=ratios.cash_buffer_months,
        income_stability_score=stability_score,
        income_consistency_score=consistency_score,
        obligation_count=sum(1 for o in expenses.identified_obligations if o.counted_in_dti),
        discrepancy_flag_count=discrepancy_count,
        missing_input_count=len(set(normalized.missing_inputs + ratios.missing_inputs)),
        debt_evidence_status=ratios.dti_evidence_status,
    )

    return risk_features, flags
