"""Pydantic v2 schemas for Phase 2 Financial Analysis & Risk Assessment."""
from datetime import datetime, timezone
from enum import Enum
from typing import Dict, List, Literal, Optional

from pydantic import BaseModel, Field


class CreditCategory(str, Enum):
    """Granular bank credit categories preventing non-earned inflows from inflating income."""

    SALARY_INCOME = "salary_income"
    OTHER_IDENTIFIABLE_INCOME = "other_identifiable_income"
    REFUND = "refund"
    INTERNAL_TRANSFER = "internal_transfer"
    UNCLASSIFIED_CREDIT = "unclassified_credit"


class DebitCategory(str, Enum):
    """Priority-ordered bank debit categories preventing double-counting and one-off distortion."""

    ONE_OFF = "one_off"
    DEBT_REPAYMENT = "debt_repayment"
    CREDIT_CARD_PAYMENT = "credit_card_payment"
    ESSENTIAL = "essential"
    DISCRETIONARY = "discretionary"
    INTERNAL_TRANSFER_OUT = "internal_transfer_out"
    UNCLASSIFIED_DEBIT = "unclassified_debit"


class DebtEvidenceStatus(str, Enum):
    """Evidence quality behind DTI and debt obligation estimates."""

    CONFIRMED_ZERO = "confirmed_zero"
    SUPPORTED = "supported"
    PARTIAL = "partial"
    INSUFFICIENT = "insufficient"


class SourceReference(BaseModel):
    """Traceability pointer back to an uploaded document and field."""

    document_id: str
    filename: str
    document_type: str
    page_number: int = Field(default=1, ge=1)
    field_name: str


class NormalizedIncomeRecord(BaseModel):
    """Normalized income values separating current earnings from historical tax filings."""

    current_monthly_gross: Optional[float] = Field(default=None, ge=0.0)
    current_monthly_net: Optional[float] = Field(default=None, ge=0.0)
    current_ytd_gross: Optional[float] = Field(default=None, ge=0.0)
    current_pay_period_year: Optional[int] = None
    employer_name: Optional[str] = None
    historical_annual_gross: Optional[float] = Field(default=None, ge=0.0)
    historical_taxable_income: Optional[float] = Field(default=None, ge=0.0)
    historical_tax_paid: Optional[float] = Field(default=None, ge=0.0)
    historical_assessment_year: Optional[str] = None
    income_source: Literal["payslip", "bank_salary_credits", "missing"] = "missing"
    currency: str = "USD"
    sources: List[SourceReference] = Field(default_factory=list)
    conflicts: List[str] = Field(default_factory=list)


class NormalizedBankRecord(BaseModel):
    """Normalized bank statement figures preserving source provenance."""

    bank_name: Optional[str] = None
    masked_account_number: Optional[str] = None
    statement_period_start: Optional[str] = None
    statement_period_end: Optional[str] = None
    statement_days: Optional[int] = Field(default=None, ge=1)
    opening_balance: Optional[float] = None
    closing_balance: Optional[float] = None
    total_credits: Optional[float] = Field(default=None, ge=0.0)
    total_debits: Optional[float] = Field(default=None, ge=0.0)
    salary_credits_detected: List[float] = Field(default_factory=list)
    has_itemized_transactions: bool = False
    sources: List[SourceReference] = Field(default_factory=list)


class NormalizedFinancialData(BaseModel):
    """Complete normalized financial snapshot derived from Phase 1 ExtractionResponse."""

    application_id: str
    correlation_id: str
    income: NormalizedIncomeRecord
    bank: Optional[NormalizedBankRecord] = None
    missing_inputs: List[str] = Field(default_factory=list)
    normalization_notes: List[str] = Field(default_factory=list)


class CategorizedTransaction(BaseModel):
    """Bank transaction tagged with a granular credit/debit category and evidence note."""

    date: Optional[str] = None
    description: str
    amount: float = Field(ge=0.0)
    tx_type: Literal["credit", "debit"]
    category: str
    uncertain: bool = False
    included_in_recurring_expenses: bool = False
    included_in_earned_income: bool = False
    exclusion_reason: Optional[str] = None
    source_filename: Optional[str] = None


class LiabilityObligation(BaseModel):
    """Identified debt or EMI obligation backed by transaction evidence."""

    obligation_type: Literal["loan_emi", "credit_card_payment"]
    description: str
    monthly_amount: float = Field(ge=0.0)
    date: Optional[str] = None
    source_filename: Optional[str] = None
    counted_in_dti: bool = True
    notes: Optional[str] = None


class IncomeAnalysis(BaseModel):
    """Income verification and period-aware breakdown."""

    monthly_gross_income: Optional[float] = Field(default=None, ge=0.0)
    monthly_net_income: Optional[float] = Field(default=None, ge=0.0)
    bank_salary_credits_total: float = Field(default=0.0, ge=0.0)
    bank_other_identifiable_income_total: float = Field(default=0.0, ge=0.0)
    bank_refund_credits_total: float = Field(default=0.0, ge=0.0)
    bank_internal_transfers_total: float = Field(default=0.0, ge=0.0)
    bank_unclassified_credits_total: float = Field(default=0.0, ge=0.0)
    bank_verified_earned_income: Optional[float] = Field(default=None, ge=0.0)
    irregular_income_share: Optional[float] = Field(default=None, ge=0.0, le=1.0)
    salary_matches_payslip: Optional[bool] = None
    payslip_vs_bank_variance_pct: Optional[float] = None
    historical_annual_income: Optional[float] = Field(default=None, ge=0.0)
    historical_assessment_year: Optional[str] = None
    current_ytd_gross: Optional[float] = Field(default=None, ge=0.0)
    current_pay_year: Optional[int] = None
    same_reporting_period: Optional[bool] = None
    period_comparison_context: Optional[str] = None


class ExpenseAndLiabilityAnalysis(BaseModel):
    """Categorized expenses and evidence-backed debt obligations."""

    essential_expenses: float = Field(default=0.0, ge=0.0)
    discretionary_expenses: float = Field(default=0.0, ge=0.0)
    loan_repayments_total: float = Field(default=0.0, ge=0.0)
    credit_card_payments_total: float = Field(default=0.0, ge=0.0)
    one_off_expenses_excluded: float = Field(default=0.0, ge=0.0)
    internal_transfers_out_excluded: float = Field(default=0.0, ge=0.0)
    unclassified_debits_total: float = Field(default=0.0, ge=0.0)
    monthly_recurring_expenses: Optional[float] = Field(default=None, ge=0.0)
    monthly_debt_obligations: Optional[float] = Field(default=None, ge=0.0)
    double_count_avoided: bool = False
    double_count_notes: List[str] = Field(default_factory=list)
    debt_evidence_status: DebtEvidenceStatus = DebtEvidenceStatus.INSUFFICIENT
    debt_evidence_explanation: str = ""
    identified_obligations: List[LiabilityObligation] = Field(default_factory=list)
    categorized_transactions: List[CategorizedTransaction] = Field(default_factory=list)


class FinancialRatiosResult(BaseModel):
    """Deterministic financial ratios with explicit None handling for missing inputs."""

    dti_ratio: Optional[float] = Field(default=None, ge=0.0)
    net_dti_ratio: Optional[float] = Field(default=None, ge=0.0)
    dti_reference_income: Optional[Literal["gross", "net"]] = None
    dti_evidence_status: DebtEvidenceStatus = DebtEvidenceStatus.INSUFFICIENT
    income_to_expense_ratio: Optional[float] = Field(default=None, ge=0.0)
    monthly_disposable_income: Optional[float] = None
    cash_buffer_months: Optional[float] = Field(default=None, ge=0.0)
    expense_burden_ratio: Optional[float] = Field(default=None, ge=0.0)
    missing_inputs: List[str] = Field(default_factory=list)
    calculation_notes: List[str] = Field(default_factory=list)


class FinancialFlag(BaseModel):
    """Explainable rule-based finding; never triggers automatic loan decline."""

    flag_id: str
    category: str
    severity: Literal["info", "low", "medium", "high"]
    title: str
    reason: str
    evidence: Dict[str, object] = Field(default_factory=dict)
    source_documents: List[str] = Field(default_factory=list)
    requires_human_review: bool = False


class RiskFeatureSet(BaseModel):
    """Structured numerical features for downstream ML/risk modeling (no predictions here)."""

    monthly_gross_income: Optional[float] = None
    monthly_net_income: Optional[float] = None
    monthly_recurring_expenses: Optional[float] = None
    monthly_debt_obligations: Optional[float] = None
    monthly_disposable_income: Optional[float] = None
    available_bank_balance: Optional[float] = None
    dti_ratio: Optional[float] = None
    income_to_expense_ratio: Optional[float] = None
    expense_burden_ratio: Optional[float] = None
    cash_buffer_months: Optional[float] = None
    income_stability_score: Optional[float] = Field(default=None, ge=0.0, le=1.0)
    income_consistency_score: Optional[float] = Field(default=None, ge=0.0, le=1.0)
    obligation_count: int = 0
    discrepancy_flag_count: int = 0
    missing_input_count: int = 0
    debt_evidence_status: DebtEvidenceStatus = DebtEvidenceStatus.INSUFFICIENT


class FinancialAnalysisResult(BaseModel):
    """Top-level Phase 2 financial analysis & risk feature output (no automated decision)."""

    application_id: str
    correlation_id: str
    status: Literal["analyzed", "needs_review"]
    requires_human_review: bool
    normalized_data: NormalizedFinancialData
    income_analysis: IncomeAnalysis
    expense_analysis: ExpenseAndLiabilityAnalysis
    ratios: FinancialRatiosResult
    risk_features: RiskFeatureSet
    flags: List[FinancialFlag] = Field(default_factory=list)
    upstream_intake_warnings: List[str] = Field(default_factory=list)
    model_prediction_status: Literal["not_run_phase2_features_only"] = (
        "not_run_phase2_features_only"
    )
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
