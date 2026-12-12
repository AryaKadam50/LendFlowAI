"""Deterministic financial ratio calculations with explicit missing-input & evidence handling."""
from typing import List, Literal, Optional

from backend.models.financial import (
    DebtEvidenceStatus,
    ExpenseAndLiabilityAnalysis,
    FinancialRatiosResult,
    IncomeAnalysis,
    NormalizedFinancialData,
)


def compute_financial_ratios(
    normalized: NormalizedFinancialData,
    income: IncomeAnalysis,
    expenses: ExpenseAndLiabilityAnalysis,
) -> FinancialRatiosResult:
    """Compute DTI, income-to-expense, disposable income, and liquidity buffer deterministically."""
    missing: List[str] = []
    notes: List[str] = []

    gross_income = income.monthly_gross_income
    net_income = income.monthly_net_income
    monthly_debt = expenses.monthly_debt_obligations
    monthly_exp = expenses.monthly_recurring_expenses
    closing_bal = normalized.bank.closing_balance if normalized.bank else None

    # --- Evidence-based DTI ---
    dti_ratio: Optional[float] = None
    net_dti_ratio: Optional[float] = None
    dti_ref: Optional[Literal["gross", "net"]] = None

    if expenses.debt_evidence_status == DebtEvidenceStatus.INSUFFICIENT or monthly_debt is None:
        missing.append("monthly_debt_obligations")
        notes.append(f"DTI not computed: {expenses.debt_evidence_explanation}")
    elif gross_income is not None and gross_income > 0:
        dti_ratio = round(monthly_debt / gross_income, 4)
        dti_ref = "gross"
        if net_income is not None and net_income > 0:
            net_dti_ratio = round(monthly_debt / net_income, 4)
        notes.append(f"DTI computed using gross monthly income ({expenses.debt_evidence_status.value})")
    elif net_income is not None and net_income > 0:
        dti_ratio = round(monthly_debt / net_income, 4)
        net_dti_ratio = dti_ratio
        dti_ref = "net"
        notes.append(
            f"DTI computed using net monthly income because gross income is unavailable ({expenses.debt_evidence_status.value})"
        )
    else:
        missing.append("monthly_income_for_dti")
        notes.append("DTI not computed: monthly income is missing or zero")

    if expenses.debt_evidence_status == DebtEvidenceStatus.PARTIAL:
        notes.append(f"Partial debt evidence: {expenses.debt_evidence_explanation}")

    # --- Income-to-Expense, Disposable Income, Expense Burden ---
    income_to_expense: Optional[float] = None
    disposable_income: Optional[float] = None
    expense_burden: Optional[float] = None

    if net_income is None or net_income <= 0:
        missing.append("monthly_net_income")
        notes.append("Income-to-expense and expense burden not computed: monthly net income missing/zero")
    if monthly_exp is None:
        missing.append("monthly_recurring_expenses")
        notes.append("Income-to-expense and disposable income not computed: itemized expenses unavailable")

    if net_income is not None and monthly_exp is not None:
        disposable_income = round(net_income - monthly_exp, 2)
        if monthly_exp > 0:
            income_to_expense = round(net_income / monthly_exp, 4)
        else:
            notes.append("Income-to-expense ratio omitted because recurring expenses are $0.00")
        if net_income > 0:
            expense_burden = round(monthly_exp / net_income, 4)

    # --- Cash Buffer Months ---
    cash_buffer: Optional[float] = None
    if closing_bal is None:
        missing.append("closing_bank_balance")
    elif monthly_exp is not None and monthly_exp > 0:
        cash_buffer = round(max(0.0, closing_bal) / monthly_exp, 2)

    return FinancialRatiosResult(
        dti_ratio=dti_ratio,
        net_dti_ratio=net_dti_ratio,
        dti_reference_income=dti_ref,
        dti_evidence_status=expenses.debt_evidence_status,
        income_to_expense_ratio=income_to_expense,
        monthly_disposable_income=disposable_income,
        cash_buffer_months=cash_buffer,
        expense_burden_ratio=expense_burden,
        missing_inputs=missing,
        calculation_notes=notes,
    )
