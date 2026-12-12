"""Financial data normalization from Phase 1 ExtractionResponse with provenance tracking."""
import re
from datetime import datetime
from typing import List, Optional, Tuple

from backend.models.financial import (
    NormalizedBankRecord,
    NormalizedFinancialData,
    NormalizedIncomeRecord,
    SourceReference,
)
from backend.models.schemas import (
    BankStatementFields,
    ExtractedDocument,
    ExtractionResponse,
    ITRFields,
    PayslipFields,
)


def _extract_year(date_str: Optional[str]) -> Optional[int]:
    if not date_str:
        return None
    m = re.search(r"\b(20\d{2}|19\d{2})\b", date_str)
    return int(m.group(1)) if m else None


def _compute_period_days(start: Optional[str], end: Optional[str]) -> Optional[int]:
    if not start or not end:
        return None
    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%m/%d/%Y"):
        try:
            d0 = datetime.strptime(start.strip(), fmt)
            d1 = datetime.strptime(end.strip(), fmt)
            diff = (d1 - d0).days + 1
            return diff if diff >= 1 else None
        except ValueError:
            continue
    return None


def _source_page_for(doc: ExtractedDocument, field_name: str) -> int:
    for fc in doc.field_confidences:
        if fc.field_name == field_name:
            return fc.source_page
    return doc.source_pages[0] if doc.source_pages else 1


def normalize_extraction_response(
    extraction: ExtractionResponse,
) -> Tuple[NormalizedFinancialData, List[Tuple[ExtractedDocument, BankStatementFields]]]:
    """Normalize Phase 1 extracted documents into structured financial records without inventing data."""
    missing_inputs: List[str] = []
    notes: List[str] = []
    sources: List[SourceReference] = []
    income_conflicts: List[str] = []

    payslip_docs: List[Tuple[ExtractedDocument, PayslipFields]] = []
    bank_docs: List[Tuple[ExtractedDocument, BankStatementFields]] = []
    itr_docs: List[Tuple[ExtractedDocument, ITRFields]] = []

    for doc in extraction.documents:
        if doc.is_duplicate:
            notes.append(f"Skipped duplicate document '{doc.filename}' during normalization")
            continue
        fields = doc.extracted_fields
        if isinstance(fields, PayslipFields):
            payslip_docs.append((doc, fields))
        elif isinstance(fields, BankStatementFields):
            bank_docs.append((doc, fields))
        elif isinstance(fields, ITRFields):
            itr_docs.append((doc, fields))

    # --- Income normalization ---
    current_gross: Optional[float] = None
    current_net: Optional[float] = None
    current_ytd: Optional[float] = None
    current_pay_year: Optional[int] = None
    employer_name: Optional[str] = None
    currency = "USD"
    income_source = "missing"

    if payslip_docs:
        if len(payslip_docs) > 1:
            notes.append(
                f"Multiple payslips ({len(payslip_docs)}) uploaded; using highest-confidence payslip for current monthly income"
            )
        p_doc, p_fields = max(payslip_docs, key=lambda item: item[0].extraction_confidence)
        current_gross = p_fields.gross_pay
        current_net = p_fields.net_pay
        current_ytd = p_fields.ytd_gross
        current_pay_year = _extract_year(p_fields.pay_date or p_fields.pay_period_end)
        employer_name = p_fields.employer_name
        currency = p_fields.currency
        income_source = "payslip"

        for fname, val in (
            ("gross_pay", p_fields.gross_pay),
            ("net_pay", p_fields.net_pay),
            ("ytd_gross", p_fields.ytd_gross),
        ):
            if val is not None:
                sources.append(
                    SourceReference(
                        document_id=p_doc.document_id,
                        filename=p_doc.filename,
                        document_type=p_doc.document_type.value,
                        page_number=_source_page_for(p_doc, fname),
                        field_name=fname,
                    )
                )

        if current_gross is None and current_net is None:
            missing_inputs.append("payslip_income_amounts")
    else:
        missing_inputs.append("payslip")

    # Historical tax return normalization (kept separate from current income)
    hist_annual: Optional[float] = None
    hist_taxable: Optional[float] = None
    hist_tax_paid: Optional[float] = None
    hist_year: Optional[str] = None

    if itr_docs:
        i_doc, i_fields = max(itr_docs, key=lambda item: item[0].extraction_confidence)
        hist_annual = i_fields.gross_annual_income
        hist_taxable = i_fields.taxable_income
        hist_tax_paid = i_fields.tax_paid
        hist_year = i_fields.assessment_year
        if employer_name is None:
            employer_name = i_fields.employer_or_business_name
        elif (
            i_fields.employer_or_business_name
            and i_fields.employer_or_business_name.strip().lower() != employer_name.strip().lower()
        ):
            income_conflicts.append(
                f"Employer differs between payslip ('{employer_name}') and ITR ('{i_fields.employer_or_business_name}')"
            )
        if hist_annual is not None:
            sources.append(
                SourceReference(
                    document_id=i_doc.document_id,
                    filename=i_doc.filename,
                    document_type=i_doc.document_type.value,
                    page_number=_source_page_for(i_doc, "gross_annual_income"),
                    field_name="gross_annual_income",
                )
            )
    else:
        missing_inputs.append("itr_tax_form")

    # --- Bank normalization ---
    normalized_bank: Optional[NormalizedBankRecord] = None
    if bank_docs:
        b_doc, b_fields = max(bank_docs, key=lambda item: item[0].extraction_confidence)
        bank_sources: List[SourceReference] = []
        for fname, val in (
            ("opening_balance", b_fields.opening_balance),
            ("closing_balance", b_fields.closing_balance),
            ("total_credits", b_fields.total_credits),
            ("total_debits", b_fields.total_debits),
        ):
            if val is not None:
                bank_sources.append(
                    SourceReference(
                        document_id=b_doc.document_id,
                        filename=b_doc.filename,
                        document_type=b_doc.document_type.value,
                        page_number=_source_page_for(b_doc, fname),
                        field_name=fname,
                    )
                )

        stmt_days = _compute_period_days(
            b_fields.statement_period_start, b_fields.statement_period_end
        )
        normalized_bank = NormalizedBankRecord(
            bank_name=b_fields.bank_name,
            masked_account_number=b_fields.masked_account_number,
            statement_period_start=b_fields.statement_period_start,
            statement_period_end=b_fields.statement_period_end,
            statement_days=stmt_days,
            opening_balance=b_fields.opening_balance,
            closing_balance=b_fields.closing_balance,
            total_credits=b_fields.total_credits,
            total_debits=b_fields.total_debits,
            salary_credits_detected=list(b_fields.salary_credits_detected),
            has_itemized_transactions=len(b_fields.transactions) > 0,
            sources=bank_sources,
        )

        # Only populate current_monthly_net from verified bank salary credits if payslip net is missing
        if current_net is None and b_fields.salary_credits_detected:
            current_net = round(sum(b_fields.salary_credits_detected), 2)
            income_source = "bank_salary_credits"
            notes.append(
                "Payslip net_pay unavailable; using bank salary_credits_detected for current monthly net income"
            )
    else:
        missing_inputs.append("bank_statement")

    income_record = NormalizedIncomeRecord(
        current_monthly_gross=current_gross,
        current_monthly_net=current_net,
        current_ytd_gross=current_ytd,
        current_pay_period_year=current_pay_year,
        employer_name=employer_name,
        historical_annual_gross=hist_annual,
        historical_taxable_income=hist_taxable,
        historical_tax_paid=hist_tax_paid,
        historical_assessment_year=hist_year,
        income_source=income_source,  # type: ignore[arg-type]
        currency=currency,
        sources=sources,
        conflicts=income_conflicts,
    )

    normalized = NormalizedFinancialData(
        application_id=extraction.application_id,
        correlation_id=extraction.correlation_id,
        income=income_record,
        bank=normalized_bank,
        missing_inputs=missing_inputs,
        normalization_notes=notes,
    )
    return normalized, bank_docs
