"""Unit tests for granular cash-flow categorization, double-count prevention, period context, and evidence-based DTI."""
from backend.models.financial import CreditCategory, DebitCategory, DebtEvidenceStatus
from backend.models.schemas import (
    BankStatementFields,
    BankTransactionItem,
    DocumentType,
    ExtractedApplicantSummary,
    ExtractedDocument,
    ExtractionMode,
    ExtractionResponse,
    ITRFields,
    PayslipFields,
)
from backend.risk.cashflow import analyze_cash_flow
from backend.risk.normalizer import normalize_extraction_response
from backend.risk.ratios import compute_financial_ratios


def _wrap_extraction(docs):
    return ExtractionResponse(
        application_id="cf_test",
        correlation_id="corr-cf",
        status="extracted",
        document_count=len(docs),
        overall_confidence=0.95,
        needs_human_review=False,
        documents=docs,
        applicant_summary=ExtractedApplicantSummary(
            documents_present=[d.document_type for d in docs]
        ),
        processing_time_ms=5.0,
    )


def _doc(doc_id: str, fname: str, doc_type: DocumentType, fields):
    return ExtractedDocument(
        document_id=doc_id,
        filename=fname,
        file_type="pdf",
        sha256_hash=f"hash_{doc_id}",
        document_type=doc_type,
        classification_confidence=0.99,
        ocr_confidence=0.98,
        extraction_confidence=0.98,
        extraction_mode=ExtractionMode.DETERMINISTIC_FALLBACK,
        page_count=1,
        source_pages=[1],
        extracted_fields=fields,
    )


def test_credit_separation_and_double_count_prevention():
    payslip = _doc(
        "p1",
        "payslip.pdf",
        DocumentType.PAYSLIP,
        PayslipFields(
            employee_name="Devon Patel",
            employer_name="Cascade Robotics Inc",
            pay_date="2026-10-31",
            gross_pay=8800.0,
            net_pay=6800.0,
            ytd_gross=88000.0,
        ),
    )
    bank = _doc(
        "b1",
        "bank.pdf",
        DocumentType.BANK_STATEMENT,
        BankStatementFields(
            account_holder_name="Devon Patel",
            opening_balance=4200.0,
            closing_balance=2590.0,
            total_credits=9470.0,
            total_debits=10780.0,
            salary_credits_detected=[6800.0],
            transactions=[
                BankTransactionItem(date="2026-10-31", description="Salary Direct Deposit", amount=6800.0, tx_type="credit"),
                BankTransactionItem(date="2026-10-20", description="Freelance Consulting Deposit", amount=950.0, tx_type="credit"),
                BankTransactionItem(date="2026-10-18", description="Tax Refund Deposit", amount=420.0, tx_type="credit"),
                BankTransactionItem(date="2026-10-12", description="Internal Transfer from Savings", amount=1000.0, tx_type="credit"),
                BankTransactionItem(date="2026-10-11", description="Cash Counter Deposit", amount=300.0, tx_type="credit"),
                BankTransactionItem(date="2026-10-05", description="Auto Loan EMI", amount=1450.0, tx_type="debit"),
                BankTransactionItem(date="2026-10-08", description="Business Term Loan Installment", amount=2550.0, tx_type="debit"),
                BankTransactionItem(date="2026-10-10", description="Credit Card Payment", amount=650.0, tx_type="debit"),
                BankTransactionItem(date="2026-10-14", description="Apartment Rent Lease", amount=1700.0, tx_type="debit"),
                BankTransactionItem(date="2026-10-16", description="Card Purchase Retail Store", amount=480.0, tx_type="debit"),
                BankTransactionItem(date="2026-10-22", description="One-Time Equipment Purchase", amount=3750.0, tx_type="debit"),
                BankTransactionItem(date="2026-10-25", description="Misc Counter Withdrawal", amount=200.0, tx_type="debit"),
            ],
        ),
    )

    extraction = _wrap_extraction([payslip, bank])
    normalized, bank_docs = normalize_extraction_response(extraction)
    income, expenses = analyze_cash_flow(normalized, bank_docs)
    ratios = compute_financial_ratios(normalized, income, expenses)

    # Refinement 1: Refunds, internal transfers, and unclassified credits excluded from earned income
    assert income.bank_salary_credits_total == 6800.0
    assert income.bank_other_identifiable_income_total == 950.0
    assert income.bank_refund_credits_total == 420.0
    assert income.bank_internal_transfers_total == 1000.0
    assert income.bank_unclassified_credits_total == 300.0
    assert income.bank_verified_earned_income == 7750.0

    # Refinement 3: Double-count prevented, one-off excluded, uncertain debit preserved
    assert expenses.double_count_avoided is True
    assert expenses.credit_card_payments_total == 650.0
    assert expenses.one_off_expenses_excluded == 3750.0
    assert expenses.unclassified_debits_total == 200.0
    assert expenses.loan_repayments_total == 4000.0
    assert expenses.monthly_debt_obligations == 4000.0
    # Recurring = 1700 (essential) + 480 (discretionary) + 4000 (loan EMI) = 6180
    assert expenses.monthly_recurring_expenses == 6180.0

    uncertain_txs = [t for t in expenses.categorized_transactions if t.uncertain]
    assert {t.category for t in uncertain_txs} == {
        CreditCategory.UNCLASSIFIED_CREDIT.value,
        DebitCategory.UNCLASSIFIED_DEBIT.value,
    }

    # Refinement 4: Partial evidence because $200 unclassified debit exists alongside supported loans
    assert expenses.debt_evidence_status == DebtEvidenceStatus.PARTIAL
    assert ratios.dti_ratio == round(4000.0 / 8800.0, 4)
    assert ratios.monthly_disposable_income == 620.0


def test_evidence_based_dti_confirmed_zero_vs_missing_vs_partial():
    # 1. Confirmed zero: itemized transactions with zero debt debits and zero unclassified debits
    p = _doc(
        "p",
        "p.pdf",
        DocumentType.PAYSLIP,
        PayslipFields(gross_pay=8500.0, net_pay=6630.0),
    )
    b_zero = _doc(
        "bz",
        "bz.pdf",
        DocumentType.BANK_STATEMENT,
        BankStatementFields(
            closing_balance=10000.0,
            total_debits=1500.0,
            transactions=[
                BankTransactionItem(date="2026-10-15", description="Office Lease", amount=1500.0, tx_type="debit"),
            ],
        ),
    )
    norm_z, bd_z = normalize_extraction_response(_wrap_extraction([p, b_zero]))
    inc_z, exp_z = analyze_cash_flow(norm_z, bd_z)
    rat_z = compute_financial_ratios(norm_z, inc_z, exp_z)
    assert exp_z.debt_evidence_status == DebtEvidenceStatus.CONFIRMED_ZERO
    assert rat_z.dti_ratio == 0.0

    # 2. Partial: bank statement has total_debits > 0 without itemized transactions
    b_partial = _doc(
        "bp",
        "bp.pdf",
        DocumentType.BANK_STATEMENT,
        BankStatementFields(closing_balance=5000.0, total_debits=2400.0, transactions=[]),
    )
    norm_p, bd_p = normalize_extraction_response(_wrap_extraction([p, b_partial]))
    inc_p, exp_p = analyze_cash_flow(norm_p, bd_p)
    rat_p = compute_financial_ratios(norm_p, inc_p, exp_p)
    assert exp_p.debt_evidence_status == DebtEvidenceStatus.PARTIAL
    assert rat_p.dti_ratio is None
    assert "monthly_debt_obligations" in rat_p.missing_inputs

    # 3. Insufficient: no bank statement at all -> DTI = None
    norm_m, bd_m = normalize_extraction_response(_wrap_extraction([p]))
    inc_m, exp_m = analyze_cash_flow(norm_m, bd_m)
    rat_m = compute_financial_ratios(norm_m, inc_m, exp_m)
    assert exp_m.debt_evidence_status == DebtEvidenceStatus.INSUFFICIENT
    assert rat_m.dti_ratio is None
    assert rat_m.income_to_expense_ratio is None
    assert "monthly_debt_obligations" in rat_m.missing_inputs


def test_period_aware_ytd_vs_itr_separation():
    payslip = _doc(
        "p",
        "payslip.pdf",
        DocumentType.PAYSLIP,
        PayslipFields(
            pay_date="2026-10-31",
            gross_pay=9200.0,
            net_pay=7150.0,
            ytd_gross=92000.0,
        ),
    )
    itr_diff = _doc(
        "i",
        "itr.pdf",
        DocumentType.ITR_TAX_FORM,
        ITRFields(assessment_year="2025-2026", gross_annual_income=64800.0),
    )
    norm, bd = normalize_extraction_response(_wrap_extraction([payslip, itr_diff]))
    inc, _ = analyze_cash_flow(norm, bd)
    assert inc.same_reporting_period is False
    assert inc.current_ytd_gross == 92000.0
    assert inc.historical_annual_income == 64800.0
    assert "different reporting periods" in (inc.period_comparison_context or "")
