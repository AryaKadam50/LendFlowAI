"""Validated Pydantic schemas for document extraction and applicant summaries."""
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Dict, List, Literal, Optional, Union

from pydantic import BaseModel, Field, field_validator, model_validator

from backend.utils.masking import mask_identifier


class DocumentType(str, Enum):
    """Supported loan application document categories."""

    IDENTITY_DOCUMENT = "identity_document"
    PAYSLIP = "payslip"
    BANK_STATEMENT = "bank_statement"
    ITR_TAX_FORM = "itr_tax_form"
    OTHER = "other"


class ExtractionMode(str, Enum):
    """Indicates how structured fields were extracted."""

    LLM_OLLAMA = "llm_ollama"
    LLM_OPENAI = "llm_openai"
    DETERMINISTIC_FALLBACK = "deterministic_fallback"


class FieldConfidence(BaseModel):
    """Confidence score and source-page reference for a single extracted field."""

    field_name: str
    confidence: float = Field(ge=0.0, le=1.0)
    source_page: int = Field(default=1, ge=1)


class IdentityFields(BaseModel):
    """Structured fields extracted from a government-issued identity document."""

    full_name: Optional[str] = None
    date_of_birth: Optional[str] = None
    id_type: Optional[str] = None
    masked_id_number: Optional[str] = None
    address: Optional[str] = None
    expiry_date: Optional[str] = None
    issuing_authority: Optional[str] = None

    @field_validator("masked_id_number", mode="before")
    @classmethod
    def _ensure_masked_id(cls, value: Optional[str]) -> Optional[str]:
        return mask_identifier(value)


class PayslipFields(BaseModel):
    """Structured fields extracted from an employee payslip."""

    employee_name: Optional[str] = None
    employer_name: Optional[str] = None
    employee_id_masked: Optional[str] = None
    pay_period_start: Optional[str] = None
    pay_period_end: Optional[str] = None
    pay_date: Optional[str] = None
    gross_pay: Optional[float] = Field(default=None, ge=0.0)
    tax_deductions: Optional[float] = Field(default=None, ge=0.0)
    net_pay: Optional[float] = Field(default=None, ge=0.0)
    ytd_gross: Optional[float] = Field(default=None, ge=0.0)
    currency: str = Field(default="USD", min_length=3, max_length=5)

    @field_validator("employee_id_masked", mode="before")
    @classmethod
    def _ensure_masked_emp_id(cls, value: Optional[str]) -> Optional[str]:
        return mask_identifier(value)

    @model_validator(mode="after")
    def _validate_pay_consistency(self) -> "PayslipFields":
        if (
            self.gross_pay is not None
            and self.net_pay is not None
            and self.net_pay > self.gross_pay
        ):
            raise ValueError("net_pay cannot exceed gross_pay")
        return self


class BankTransactionItem(BaseModel):
    """Normalized transaction entry extracted from a bank statement."""

    date: Optional[str] = None
    description: str = Field(min_length=1)
    amount: float = Field(ge=0.0)
    tx_type: Literal["credit", "debit"]


class BankStatementFields(BaseModel):
    """Structured fields extracted from a bank account statement."""

    account_holder_name: Optional[str] = None
    bank_name: Optional[str] = None
    masked_account_number: Optional[str] = None
    statement_period_start: Optional[str] = None
    statement_period_end: Optional[str] = None
    address: Optional[str] = None
    opening_balance: Optional[float] = None
    total_credits: Optional[float] = Field(default=None, ge=0.0)
    total_debits: Optional[float] = Field(default=None, ge=0.0)
    closing_balance: Optional[float] = None
    salary_credits_detected: List[float] = Field(default_factory=list)
    transactions: List[BankTransactionItem] = Field(default_factory=list)
    currency: str = Field(default="USD", min_length=3, max_length=5)

    @field_validator("masked_account_number", mode="before")
    @classmethod
    def _ensure_masked_account(cls, value: Optional[str]) -> Optional[str]:
        return mask_identifier(value)


class ITRFields(BaseModel):
    """Structured fields extracted from an ITR-style annual tax/income return."""

    taxpayer_name: Optional[str] = None
    tax_id_masked: Optional[str] = None
    assessment_year: Optional[str] = None
    employer_or_business_name: Optional[str] = None
    address: Optional[str] = None
    gross_annual_income: Optional[float] = Field(default=None, ge=0.0)
    taxable_income: Optional[float] = Field(default=None, ge=0.0)
    tax_paid: Optional[float] = Field(default=None, ge=0.0)
    filing_date: Optional[str] = None
    currency: str = Field(default="USD", min_length=3, max_length=5)

    @field_validator("tax_id_masked", mode="before")
    @classmethod
    def _ensure_masked_tax_id(cls, value: Optional[str]) -> Optional[str]:
        return mask_identifier(value)


ExtractedFieldsUnion = Union[
    IdentityFields,
    PayslipFields,
    BankStatementFields,
    ITRFields,
    Dict[str, Any],
]


class ExtractedDocument(BaseModel):
    """Extraction output for a single uploaded application document."""

    document_id: str
    filename: str
    file_type: str
    sha256_hash: str
    is_duplicate: bool = False
    document_type: DocumentType
    classification_confidence: float = Field(ge=0.0, le=1.0)
    ocr_confidence: float = Field(ge=0.0, le=1.0)
    extraction_confidence: float = Field(ge=0.0, le=1.0)
    extraction_mode: ExtractionMode
    page_count: int = Field(ge=1)
    source_pages: List[int] = Field(default_factory=list)
    extracted_fields: ExtractedFieldsUnion
    field_confidences: List[FieldConfidence] = Field(default_factory=list)
    needs_human_review: bool = False
    warnings: List[str] = Field(default_factory=list)


class ExtractedApplicantSummary(BaseModel):
    """Consolidated applicant and financial profile derived strictly from extracted docs."""

    applicant_name: Optional[str] = None
    address: Optional[str] = None
    masked_id_number: Optional[str] = None
    employer_name: Optional[str] = None
    masked_account_number: Optional[str] = None
    monthly_gross_income: Optional[float] = Field(default=None, ge=0.0)
    monthly_net_income: Optional[float] = Field(default=None, ge=0.0)
    annual_declared_income: Optional[float] = Field(default=None, ge=0.0)
    closing_bank_balance: Optional[float] = None
    currency: str = "USD"
    documents_present: List[DocumentType] = Field(default_factory=list)


class ExtractionResponse(BaseModel):
    """Top-level response for upload-to-extraction workflow."""

    application_id: str
    correlation_id: str
    status: Literal["extracted", "needs_review"]
    document_count: int = Field(ge=1)
    duplicate_count: int = Field(default=0, ge=0)
    overall_confidence: float = Field(ge=0.0, le=1.0)
    needs_human_review: bool
    documents: List[ExtractedDocument]
    applicant_summary: ExtractedApplicantSummary
    warnings: List[str] = Field(default_factory=list)
    processing_time_ms: float = Field(ge=0.0)
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
