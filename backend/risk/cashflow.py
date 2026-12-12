"""Income, expense, and liability categorization with double-count prevention and period awareness."""
import re
from typing import List, Optional, Tuple

from backend.models.financial import (
    CategorizedTransaction,
    CreditCategory,
    DebitCategory,
    DebtEvidenceStatus,
    ExpenseAndLiabilityAnalysis,
    IncomeAnalysis,
    LiabilityObligation,
    NormalizedFinancialData,
)
from backend.models.schemas import BankStatementFields, BankTransactionItem, ExtractedDocument

_SALARY_TERMS = ("salary", "payroll", "direct deposit", "wages", "paycheck")
_OTHER_INCOME_TERMS = (
    "freelance",
    "consulting",
    "dividend",
    "interest earned",
    "rental income",
    "commission",
    "retainer",
)
_REFUND_TERMS = ("refund", "reversal", "cashback", "reimbursement", "chargeback")
_INTERNAL_TRANSFER_TERMS = (
    "internal transfer",
    "transfer from savings",
    "transfer to savings",
    "own account",
    "self transfer",
    "sweep",
    "savings transfer",
)

# Priority order for debits: one_off -> loan_repayment -> credit_card_payment -> internal_transfer_out -> essential -> discretionary
_ONE_OFF_TERMS = (
    "one-time",
    "one time",
    "equipment purchase",
    "security deposit",
    "capital purchase",
    "appliance",
    "furniture",
    "down payment",
    "medical bill",
)
_LOAN_REPAYMENT_TERMS = (
    "emi",
    "loan",
    "mortgage",
    "installment",
    "auto finance",
    "repayment",
    "term loan",
    "debt service",
)
_CREDIT_CARD_PAYMENT_TERMS = (
    "credit card payment",
    "card bill",
    "cc payment",
    "visa payment",
    "mastercard payment",
    "amex payment",
)
_ESSENTIAL_TERMS = (
    "lease",
    "rent",
    "utilities",
    "electric",
    "water",
    "gas bill",
    "internet",
    "insurance",
    "groceries",
    "supermarket",
    "office lease",
    "operations",
    "tax payment",
)
_DISCRETIONARY_TERMS = (
    "card purchase",
    "retail",
    "dining",
    "restaurant",
    "travel",
    "hotel",
    "entertainment",
    "streaming",
    "subscription",
    "shopping",
)


def _contains_any(text: str, terms: Tuple[str, ...]) -> bool:
    low = text.lower()
    return any(term in low for term in terms)


def classify_credit(tx: BankTransactionItem, filename: Optional[str]) -> CategorizedTransaction:
    """Classify a credit transaction without assuming all inflows are earned income."""
    desc = tx.description
    if _contains_any(desc, _SALARY_TERMS):
        return CategorizedTransaction(
            date=tx.date,
            description=desc,
            amount=tx.amount,
            tx_type="credit",
            category=CreditCategory.SALARY_INCOME.value,
            included_in_earned_income=True,
            source_filename=filename,
        )
    if _contains_any(desc, _REFUND_TERMS):
        return CategorizedTransaction(
            date=tx.date,
            description=desc,
            amount=tx.amount,
            tx_type="credit",
            category=CreditCategory.REFUND.value,
            included_in_earned_income=False,
            exclusion_reason="Refund/reimbursement is not earned income",
            source_filename=filename,
        )
    if _contains_any(desc, _INTERNAL_TRANSFER_TERMS):
        return CategorizedTransaction(
            date=tx.date,
            description=desc,
            amount=tx.amount,
            tx_type="credit",
            category=CreditCategory.INTERNAL_TRANSFER.value,
            included_in_earned_income=False,
            exclusion_reason="Internal transfer is not earned income",
            source_filename=filename,
        )
    if _contains_any(desc, _OTHER_INCOME_TERMS):
        return CategorizedTransaction(
            date=tx.date,
            description=desc,
            amount=tx.amount,
            tx_type="credit",
            category=CreditCategory.OTHER_IDENTIFIABLE_INCOME.value,
            included_in_earned_income=True,
            source_filename=filename,
        )
    return CategorizedTransaction(
        date=tx.date,
        description=desc,
        amount=tx.amount,
        tx_type="credit",
        category=CreditCategory.UNCLASSIFIED_CREDIT.value,
        uncertain=True,
        included_in_earned_income=False,
        exclusion_reason="Unclassified credit excluded from verified earned income",
        source_filename=filename,
    )


def classify_debit(tx: BankTransactionItem, filename: Optional[str]) -> CategorizedTransaction:
    """Classify a debit transaction in strict priority order to avoid double-counting."""
    desc = tx.description
    if _contains_any(desc, _ONE_OFF_TERMS):
        return CategorizedTransaction(
            date=tx.date,
            description=desc,
            amount=tx.amount,
            tx_type="debit",
            category=DebitCategory.ONE_OFF.value,
            included_in_recurring_expenses=False,
            exclusion_reason="One-off/capital purchase excluded from recurring monthly expenses",
            source_filename=filename,
        )
    if _contains_any(desc, _LOAN_REPAYMENT_TERMS):
        return CategorizedTransaction(
            date=tx.date,
            description=desc,
            amount=tx.amount,
            tx_type="debit",
            category=DebitCategory.DEBT_REPAYMENT.value,
            included_in_recurring_expenses=True,
            source_filename=filename,
        )
    if _contains_any(desc, _CREDIT_CARD_PAYMENT_TERMS):
        return CategorizedTransaction(
            date=tx.date,
            description=desc,
            amount=tx.amount,
            tx_type="debit",
            category=DebitCategory.CREDIT_CARD_PAYMENT.value,
            included_in_recurring_expenses=True,
            source_filename=filename,
        )
    if _contains_any(desc, _INTERNAL_TRANSFER_TERMS):
        return CategorizedTransaction(
            date=tx.date,
            description=desc,
            amount=tx.amount,
            tx_type="debit",
            category=DebitCategory.INTERNAL_TRANSFER_OUT.value,
            included_in_recurring_expenses=False,
            exclusion_reason="Internal transfer excluded from recurring expenses",
            source_filename=filename,
        )
    if _contains_any(desc, _ESSENTIAL_TERMS):
        return CategorizedTransaction(
            date=tx.date,
            description=desc,
            amount=tx.amount,
            tx_type="debit",
            category=DebitCategory.ESSENTIAL.value,
            included_in_recurring_expenses=True,
            source_filename=filename,
        )
    if _contains_any(desc, _DISCRETIONARY_TERMS):
        return CategorizedTransaction(
            date=tx.date,
            description=desc,
            amount=tx.amount,
            tx_type="debit",
            category=DebitCategory.DISCRETIONARY.value,
            included_in_recurring_expenses=True,
            source_filename=filename,
        )
    return CategorizedTransaction(
        date=tx.date,
        description=desc,
        amount=tx.amount,
        tx_type="debit",
        category=DebitCategory.UNCLASSIFIED_DEBIT.value,
        uncertain=True,
        included_in_recurring_expenses=False,
        exclusion_reason="Uncertain debit classification preserved without assuming recurring expense",
        source_filename=filename,
    )


def _years_in_assessment_label(label: Optional[str]) -> List[int]:
    if not label:
        return []
    return [int(y) for y in re.findall(r"\b(20\d{2}|19\d{2})\b", label)]


def analyze_cash_flow(
    normalized: NormalizedFinancialData,
    bank_docs: List[Tuple[ExtractedDocument, BankStatementFields]],
) -> Tuple[IncomeAnalysis, ExpenseAndLiabilityAnalysis]:
    """Analyze separated income streams, transaction categories, debt obligations, and period context."""
    categorized: List[CategorizedTransaction] = []
    obligations: List[LiabilityObligation] = []

    salary_total = 0.0
    other_income_total = 0.0
    refund_total = 0.0
    transfer_in_total = 0.0
    unclassified_credit_total = 0.0

    essential_total = 0.0
    discretionary_total = 0.0
    loan_repayment_total = 0.0
    cc_payment_total = 0.0
    one_off_total = 0.0
    transfer_out_total = 0.0
    unclassified_debit_total = 0.0

    has_card_purchases = False
    for b_doc, b_fields in bank_docs:
        for tx in b_fields.transactions:
            if tx.tx_type == "credit":
                cat = classify_credit(tx, b_doc.filename)
                categorized.append(cat)
                if cat.category == CreditCategory.SALARY_INCOME.value:
                    salary_total += tx.amount
                elif cat.category == CreditCategory.OTHER_IDENTIFIABLE_INCOME.value:
                    other_income_total += tx.amount
                elif cat.category == CreditCategory.REFUND.value:
                    refund_total += tx.amount
                elif cat.category == CreditCategory.INTERNAL_TRANSFER.value:
                    transfer_in_total += tx.amount
                else:
                    unclassified_credit_total += tx.amount
            else:
                cat = classify_debit(tx, b_doc.filename)
                categorized.append(cat)
                if cat.category == DebitCategory.ESSENTIAL.value:
                    essential_total += tx.amount
                elif cat.category == DebitCategory.DISCRETIONARY.value:
                    discretionary_total += tx.amount
                    if "card purchase" in tx.description.lower() or "retail" in tx.description.lower():
                        has_card_purchases = True
                elif cat.category == DebitCategory.DEBT_REPAYMENT.value:
                    loan_repayment_total += tx.amount
                    obligations.append(
                        LiabilityObligation(
                            obligation_type="loan_emi",
                            description=tx.description,
                            monthly_amount=round(tx.amount, 2),
                            date=tx.date,
                            source_filename=b_doc.filename,
                            counted_in_dti=True,
                        )
                    )
                elif cat.category == DebitCategory.CREDIT_CARD_PAYMENT.value:
                    cc_payment_total += tx.amount
                    obligations.append(
                        LiabilityObligation(
                            obligation_type="credit_card_payment",
                            description=tx.description,
                            monthly_amount=round(tx.amount, 2),
                            date=tx.date,
                            source_filename=b_doc.filename,
                            counted_in_dti=True,
                            notes="Tracked as revolving card bill payment",
                        )
                    )
                elif cat.category == DebitCategory.ONE_OFF.value:
                    one_off_total += tx.amount
                elif cat.category == DebitCategory.INTERNAL_TRANSFER_OUT.value:
                    transfer_out_total += tx.amount
                else:
                    unclassified_debit_total += tx.amount

    # Fallback when bank statement extracted salary_credits_detected without full transaction rows
    if (
        normalized.bank is not None
        and salary_total == 0.0
        and normalized.bank.salary_credits_detected
    ):
        salary_total = round(sum(normalized.bank.salary_credits_detected), 2)

    # Prevent double-counting when both itemized card purchases and credit card bill payment exist
    double_count_avoided = False
    double_count_notes: List[str] = []
    counted_cc_in_recurring = cc_payment_total
    if cc_payment_total > 0 and has_card_purchases:
        double_count_avoided = True
        counted_cc_in_recurring = 0.0
        for item in categorized:
            if item.category == DebitCategory.CREDIT_CARD_PAYMENT.value:
                item.included_in_recurring_expenses = False
                item.exclusion_reason = (
                    "Credit card payment excluded from recurring expenses because underlying card purchases are already itemized"
                )
        for ob in obligations:
            if ob.obligation_type == "credit_card_payment":
                ob.counted_in_dti = False
                ob.notes = "Excluded from DTI/recurring total to prevent double-counting itemized card purchases"
        double_count_notes.append(
            f"Excluded credit card payment (${cc_payment_total:,.2f}) from recurring expenses and DTI because itemized card purchases (${discretionary_total:,.2f}) are present"
        )

    # Monthly scaling if statement period is explicitly multi-month (> 45 days)
    scale = 1.0
    if normalized.bank and normalized.bank.statement_days and normalized.bank.statement_days > 45:
        scale = 30.0 / float(normalized.bank.statement_days)

    # Expense & debt obligation determination (evidence-based)
    monthly_recurring: Optional[float] = None
    monthly_debt: Optional[float] = None
    debt_status = DebtEvidenceStatus.INSUFFICIENT
    debt_explanation = "No bank statement or debt transaction evidence available."

    if normalized.bank is not None:
        if normalized.bank.has_itemized_transactions:
            raw_recurring = (
                essential_total
                + discretionary_total
                + loan_repayment_total
                + counted_cc_in_recurring
            )
            monthly_recurring = round(raw_recurring * scale, 2)
            counted_debt_raw = loan_repayment_total + counted_cc_in_recurring
            monthly_debt = round(counted_debt_raw * scale, 2)

            if monthly_debt == 0.0 and cc_payment_total == 0.0:
                if unclassified_debit_total > 0:
                    debt_status = DebtEvidenceStatus.PARTIAL
                    debt_explanation = (
                        f"No loan/EMI debits found, but ${unclassified_debit_total:,.2f} in unclassified debits exist"
                    )
                else:
                    debt_status = DebtEvidenceStatus.CONFIRMED_ZERO
                    debt_explanation = (
                        "Itemized bank transactions reviewed; zero loan, EMI, or debt-repayment obligations detected"
                    )
            elif double_count_avoided and loan_repayment_total == 0.0:
                debt_status = DebtEvidenceStatus.PARTIAL
                debt_explanation = (
                    "Only credit card payments were detected alongside itemized card purchases; external term-debt obligations could not be isolated"
                )
            elif unclassified_debit_total > 0:
                debt_status = DebtEvidenceStatus.PARTIAL
                debt_explanation = (
                    f"Debt obligations (${monthly_debt:,.2f}/mo) supported by loan/EMI transactions, with ${unclassified_debit_total:,.2f} unclassified debits"
                )
            else:
                debt_status = DebtEvidenceStatus.SUPPORTED
                debt_explanation = (
                    f"Debt obligations (${monthly_debt:,.2f}/mo) directly evidenced by {sum(1 for o in obligations if o.counted_in_dti)} transaction(s)"
                )
        elif normalized.bank.total_debits is not None:
            if normalized.bank.total_debits == 0.0:
                monthly_recurring = 0.0
                monthly_debt = 0.0
                debt_status = DebtEvidenceStatus.CONFIRMED_ZERO
                debt_explanation = "Bank statement shows zero total debits ($0.00); debt obligations confirmed zero"
            else:
                debt_status = DebtEvidenceStatus.PARTIAL
                debt_explanation = (
                    f"Bank statement shows total_debits=${normalized.bank.total_debits:,.2f} without itemized transactions; debt obligations cannot be separated"
                )

    # Income verification & period-aware YTD vs ITR comparison
    bank_earned = round(salary_total + other_income_total, 2) if normalized.bank is not None else None
    total_bank_credits = (
        salary_total + other_income_total + refund_total + transfer_in_total + unclassified_credit_total
    )
    irregular_share = (
        round((other_income_total + unclassified_credit_total) / total_bank_credits, 4)
        if total_bank_credits > 0
        else None
    )

    salary_matches: Optional[bool] = None
    variance_pct: Optional[float] = None
    payslip_net = normalized.income.current_monthly_net
    if normalized.income.income_source == "payslip" and payslip_net and salary_total > 0:
        variance_pct = round(((salary_total - payslip_net) / payslip_net) * 100.0, 2)
        salary_matches = abs(salary_total - payslip_net) / payslip_net <= 0.05

    # Period-aware historical ITR vs current YTD comparison
    pay_year = normalized.income.current_pay_period_year
    itr_years = _years_in_assessment_label(normalized.income.historical_assessment_year)
    same_period: Optional[bool] = None
    period_context: Optional[str] = None
    if normalized.income.current_ytd_gross is not None and normalized.income.historical_annual_gross is not None:
        if pay_year is not None and itr_years:
            # In India/ITR conventions, AY 2025-2026 covers FY 2024-2025 (preceding period relative to late 2026)
            same_period = pay_year == min(itr_years) and len(itr_years) == 1
            if same_period:
                period_context = (
                    f"Payslip YTD (${normalized.income.current_ytd_gross:,.2f}) and ITR gross annual "
                    f"(${normalized.income.historical_annual_gross:,.2f}) appear to reference year {pay_year}"
                )
            else:
                period_context = (
                    f"Current payslip YTD ({pay_year}: ${normalized.income.current_ytd_gross:,.2f}) and "
                    f"historical ITR ({normalized.income.historical_assessment_year}: "
                    f"${normalized.income.historical_annual_gross:,.2f}) cover different reporting periods; "
                    f"differences are contextual and not treated as an automatic inconsistency"
                )
        else:
            period_context = (
                "Reporting period alignment between payslip YTD and ITR could not be confirmed; "
                "figures are preserved separately for contextual review"
            )

    income_analysis = IncomeAnalysis(
        monthly_gross_income=normalized.income.current_monthly_gross,
        monthly_net_income=normalized.income.current_monthly_net,
        bank_salary_credits_total=round(salary_total, 2),
        bank_other_identifiable_income_total=round(other_income_total, 2),
        bank_refund_credits_total=round(refund_total, 2),
        bank_internal_transfers_total=round(transfer_in_total, 2),
        bank_unclassified_credits_total=round(unclassified_credit_total, 2),
        bank_verified_earned_income=bank_earned,
        irregular_income_share=irregular_share,
        salary_matches_payslip=salary_matches,
        payslip_vs_bank_variance_pct=variance_pct,
        historical_annual_income=normalized.income.historical_annual_gross,
        historical_assessment_year=normalized.income.historical_assessment_year,
        current_ytd_gross=normalized.income.current_ytd_gross,
        current_pay_year=pay_year,
        same_reporting_period=same_period,
        period_comparison_context=period_context,
    )

    expense_analysis = ExpenseAndLiabilityAnalysis(
        essential_expenses=round(essential_total, 2),
        discretionary_expenses=round(discretionary_total, 2),
        loan_repayments_total=round(loan_repayment_total, 2),
        credit_card_payments_total=round(cc_payment_total, 2),
        one_off_expenses_excluded=round(one_off_total, 2),
        internal_transfers_out_excluded=round(transfer_out_total, 2),
        unclassified_debits_total=round(unclassified_debit_total, 2),
        monthly_recurring_expenses=monthly_recurring,
        monthly_debt_obligations=monthly_debt,
        double_count_avoided=double_count_avoided,
        double_count_notes=double_count_notes,
        debt_evidence_status=debt_status,
        debt_evidence_explanation=debt_explanation,
        identified_obligations=obligations,
        categorized_transactions=categorized,
    )

    return income_analysis, expense_analysis
