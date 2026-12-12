"""Intake and OCR Agent: classifies documents, runs OCR/PDF parsing, and extracts validated schemas."""
import re
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple, Type

from pydantic import BaseModel, Field

from backend.agents.base import TypedBaseAgent
from backend.config import Settings, get_settings
from backend.llm.provider import LLMProvider, get_llm_provider
from backend.models.schemas import (
    BankStatementFields,
    BankTransactionItem,
    DocumentType,
    ExtractedApplicantSummary,
    ExtractedDocument,
    ExtractionMode,
    ExtractionResponse,
    FieldConfidence,
    IdentityFields,
    ITRFields,
    PayslipFields,
)
from backend.ocr.processor import OCRDocumentOutput, OCRProcessor

_DOC_SCHEMA_MAP: Dict[DocumentType, Type[BaseModel]] = {
    DocumentType.IDENTITY_DOCUMENT: IdentityFields,
    DocumentType.PAYSLIP: PayslipFields,
    DocumentType.BANK_STATEMENT: BankStatementFields,
    DocumentType.ITR_TAX_FORM: ITRFields,
}

_DOC_KEYWORDS: Dict[DocumentType, List[Tuple[str, float]]] = {
    DocumentType.IDENTITY_DOCUMENT: [
        ("driver license", 2.5),
        ("driver's license", 2.5),
        ("identity card", 2.5),
        ("national id", 2.0),
        ("passport", 2.0),
        ("date of birth", 1.5),
        ("dob", 1.0),
        ("expiry", 1.0),
        ("id number", 1.5),
        ("issuing authority", 1.5),
    ],
    DocumentType.PAYSLIP: [
        ("payslip", 3.0),
        ("pay stub", 3.0),
        ("earnings statement", 2.5),
        ("gross pay", 2.0),
        ("net pay", 2.0),
        ("tax deductions", 1.5),
        ("pay period", 1.5),
        ("ytd gross", 1.5),
        ("employee name", 1.2),
    ],
    DocumentType.BANK_STATEMENT: [
        ("bank statement", 3.0),
        ("statement of account", 2.5),
        ("opening balance", 2.0),
        ("closing balance", 2.0),
        ("account number", 1.5),
        ("total credits", 1.5),
        ("total debits", 1.5),
        ("transaction history", 1.5),
    ],
    DocumentType.ITR_TAX_FORM: [
        ("income tax return", 3.0),
        ("itr", 2.5),
        ("assessment year", 2.5),
        ("taxable income", 2.0),
        ("gross annual income", 2.0),
        ("tax paid", 1.5),
        ("taxpayer", 1.5),
    ],
}


class IntakeOCRInput(BaseModel):
    """Typed input for IntakeOCRAgent."""

    application_id: str
    correlation_id: str
    file_paths: List[str] = Field(min_length=1)
    use_llm: bool = True


def _parse_money(raw: Optional[str]) -> Optional[float]:
    if not raw:
        return None
    cleaned = raw.replace("$", "").replace(",", "").replace(" ", "").strip()
    try:
        return round(float(cleaned), 2)
    except ValueError:
        return None


def _match_first(patterns: List[str], text: str) -> Optional[str]:
    for pat in patterns:
        match = re.search(pat, text, re.IGNORECASE | re.MULTILINE)
        if match:
            value = match.group(1).strip()
            if value:
                return value
    return None


def _find_source_page(ocr_doc: OCRDocumentOutput, needle: Optional[str]) -> int:
    if not needle:
        return 1
    needle_low = needle.lower()
    for page in ocr_doc.page_contents:
        if needle_low in page.text.lower():
            return page.page_number
    return 1


class IntakeOCRAgent(TypedBaseAgent[IntakeOCRInput, ExtractionResponse]):
    """Agent 1: Document classification, OCR/PDF parsing, and validated schema extraction."""

    name = "intake_ocr_agent"
    prompt_path = Path(__file__).parent / "prompts" / "intake_ocr.md"

    def __init__(
        self,
        settings: Optional[Settings] = None,
        ocr_processor: Optional[OCRProcessor] = None,
        llm_provider: Optional[LLMProvider] = None,
        tool_registry=None,
    ):
        self.settings = settings or get_settings()
        super().__init__(
            llm_provider=llm_provider or get_llm_provider(self.settings),
            tool_registry=tool_registry,
        )
        self.ocr_processor = ocr_processor or OCRProcessor(self.settings)

    def summarize_input(self, payload: IntakeOCRInput) -> Dict[str, Any]:
        return {
            "application_id": payload.application_id,
            "file_count": len(payload.file_paths),
            "use_llm": payload.use_llm,
        }

    def summarize_output(self, output: ExtractionResponse) -> Dict[str, Any]:
        return {
            "status": output.status,
            "document_count": output.document_count,
            "overall_confidence": output.overall_confidence,
            "needs_human_review": output.needs_human_review,
            "warning_count": len(output.warnings),
        }

    def summarize_reasoning(self, output: ExtractionResponse) -> str:
        return (
            f"Processed {output.document_count} document(s) with overall_confidence="
            f"{output.overall_confidence:.2f}; status={output.status}, warnings={len(output.warnings)}."
        )

    def classify_document(self, text: str, filename: str = "") -> Tuple[DocumentType, float]:
        """Classify a document type from extracted text and filename heuristics."""
        combined = f"{filename}\n{text}".lower()
        scores: Dict[DocumentType, float] = {dt: 0.0 for dt in _DOC_KEYWORDS}
        for doc_type, weighted_terms in _DOC_KEYWORDS.items():
            for term, weight in weighted_terms:
                if term in combined:
                    scores[doc_type] += weight

        best_type = max(scores, key=lambda dt: scores[dt])
        best_score = scores[best_type]
        if best_score < 1.5:
            return DocumentType.OTHER, 0.35

        total_score = sum(scores.values())
        margin = best_score / total_score if total_score > 0 else 0.5
        confidence = min(0.99, round(0.55 + 0.44 * margin * min(1.0, best_score / 5.0), 4))
        return best_type, confidence

    def _extract_deterministic(
        self, doc_type: DocumentType, text: str
    ) -> Tuple[BaseModel | Dict[str, Any], List[str]]:
        """Deterministic regex/line-item extractor used offline or when LLM validation fails."""
        warnings: List[str] = []

        if doc_type == DocumentType.IDENTITY_DOCUMENT:
            fields = IdentityFields(
                full_name=_match_first(
                    [r"(?:Full\s*Name|Name)\s*[:\-]\s*([^\n]+)"], text
                ),
                date_of_birth=_match_first(
                    [r"(?:Date\s*of\s*Birth|DOB)\s*[:\-]\s*([0-9]{4}-[0-9]{2}-[0-9]{2}|[0-9]{2}/[0-9]{2}/[0-9]{4})"],
                    text,
                ),
                id_type=_match_first(
                    [r"(?:Document\s*Type|ID\s*Type)\s*[:\-]\s*([^\n]+)"], text
                )
                or ("driver_license" if "driver" in text.lower() else None),
                masked_id_number=_match_first(
                    [r"(?:ID\s*(?:Number|No\.?)|License\s*(?:Number|No\.?))\s*[:\-]\s*([A-Za-z0-9\-*]+)"],
                    text,
                ),
                address=_match_first([r"Address\s*[:\-]\s*([^\n]+)"], text),
                expiry_date=_match_first(
                    [r"(?:Expiry\s*Date|Expires)\s*[:\-]\s*([0-9]{4}-[0-9]{2}-[0-9]{2}|[0-9]{2}/[0-9]{2}/[0-9]{4})"],
                    text,
                ),
                issuing_authority=_match_first(
                    [r"(?:Issuing\s*Authority|Issued\s*By)\s*[:\-]\s*([^\n]+)"], text
                ),
            )
            return fields, warnings

        if doc_type == DocumentType.PAYSLIP:
            gross = _parse_money(
                _match_first([r"Gross\s*Pay\s*[:\-]?\s*\$?([\d,]+\.\d{2}|[\d,]+)"], text)
            )
            tax = _parse_money(
                _match_first([r"Tax\s*Deductions?\s*[:\-]?\s*\$?([\d,]+\.\d{2}|[\d,]+)"], text)
            )
            net = _parse_money(
                _match_first([r"Net\s*Pay\s*[:\-]?\s*\$?([\d,]+\.\d{2}|[\d,]+)"], text)
            )
            ytd = _parse_money(
                _match_first([r"YTD\s*Gross\s*[:\-]?\s*\$?([\d,]+\.\d{2}|[\d,]+)"], text)
            )
            if gross is not None and net is not None and net > gross:
                warnings.append("Extracted net_pay exceeded gross_pay; cleared net_pay for review")
                net = None
            fields = PayslipFields(
                employee_name=_match_first(
                    [r"(?:Employee\s*Name|Name)\s*[:\-]\s*([^\n]+)"], text
                ),
                employer_name=_match_first(
                    [r"(?:Employer(?:\s*Name)?|Company)\s*[:\-]\s*([^\n]+)"], text
                ),
                employee_id_masked=_match_first(
                    [r"Employee\s*ID\s*[:\-]\s*([A-Za-z0-9\-*]+)"], text
                ),
                pay_period_start=_match_first(
                    [r"Pay\s*Period\s*[:\-]\s*([0-9]{4}-[0-9]{2}-[0-9]{2})\s*(?:to|\-)"], text
                ),
                pay_period_end=_match_first(
                    [r"Pay\s*Period\s*[:\-]\s*[0-9]{4}-[0-9]{2}-[0-9]{2}\s*(?:to|\-)\s*([0-9]{4}-[0-9]{2}-[0-9]{2})"],
                    text,
                ),
                pay_date=_match_first(
                    [r"Pay\s*Date\s*[:\-]\s*([0-9]{4}-[0-9]{2}-[0-9]{2})"], text
                ),
                gross_pay=gross,
                tax_deductions=tax,
                net_pay=net,
                ytd_gross=ytd,
            )
            return fields, warnings

        if doc_type == DocumentType.BANK_STATEMENT:
            tx_items: List[BankTransactionItem] = []
            salary_credits: List[float] = []
            tx_pattern = re.compile(
                r"^(\d{4}-\d{2}-\d{2})\s+(.+?)\s+(CREDIT|DEBIT)\s+\$?([\d,]+\.\d{2})",
                re.IGNORECASE | re.MULTILINE,
            )
            for m in tx_pattern.finditer(text):
                tx_date, desc, kind, amt_str = m.groups()
                amt = _parse_money(amt_str)
                if amt is None:
                    continue
                tx_type = "credit" if kind.lower() == "credit" else "debit"
                tx_items.append(
                    BankTransactionItem(
                        date=tx_date,
                        description=desc.strip(),
                        amount=amt,
                        tx_type=tx_type,  # type: ignore[arg-type]
                    )
                )
                if tx_type == "credit" and any(
                    kw in desc.lower() for kw in ("salary", "payroll", "direct deposit")
                ):
                    salary_credits.append(amt)

            fields = BankStatementFields(
                account_holder_name=_match_first(
                    [r"(?:Account\s*Holder|Customer\s*Name)\s*[:\-]\s*([^\n]+)"], text
                ),
                bank_name=_match_first(
                    [r"(?:Bank\s*Name|Institution)\s*[:\-]\s*([^\n]+)"], text
                ),
                masked_account_number=_match_first(
                    [r"Account\s*(?:Number|No\.?)\s*[:\-]\s*([A-Za-z0-9\-*]+)"], text
                ),
                statement_period_start=_match_first(
                    [r"Statement\s*Period\s*[:\-]\s*([0-9]{4}-[0-9]{2}-[0-9]{2})\s*(?:to|\-)"],
                    text,
                ),
                statement_period_end=_match_first(
                    [r"Statement\s*Period\s*[:\-]\s*[0-9]{4}-[0-9]{2}-[0-9]{2}\s*(?:to|\-)\s*([0-9]{4}-[0-9]{2}-[0-9]{2})"],
                    text,
                ),
                address=_match_first([r"Address\s*[:\-]\s*([^\n]+)"], text),
                opening_balance=_parse_money(
                    _match_first([r"Opening\s*Balance\s*[:\-]?\s*\$?([\d,]+\.\d{2}|[\d,]+)"], text)
                ),
                total_credits=_parse_money(
                    _match_first([r"Total\s*Credits\s*[:\-]?\s*\$?([\d,]+\.\d{2}|[\d,]+)"], text)
                ),
                total_debits=_parse_money(
                    _match_first([r"Total\s*Debits\s*[:\-]?\s*\$?([\d,]+\.\d{2}|[\d,]+)"], text)
                ),
                closing_balance=_parse_money(
                    _match_first([r"Closing\s*Balance\s*[:\-]?\s*\$?([\d,]+\.\d{2}|[\d,]+)"], text)
                ),
                salary_credits_detected=salary_credits,
                transactions=tx_items,
            )
            return fields, warnings

        if doc_type == DocumentType.ITR_TAX_FORM:
            fields = ITRFields(
                taxpayer_name=_match_first(
                    [r"(?:Taxpayer\s*Name|Assessee\s*Name|Name)\s*[:\-]\s*([^\n]+)"], text
                ),
                tax_id_masked=_match_first(
                    [r"(?:Tax\s*ID|SSN|PAN|TIN)\s*[:\-]\s*([A-Za-z0-9\-*]+)"], text
                ),
                assessment_year=_match_first(
                    [r"(?:Assessment\s*Year|Tax\s*Year)\s*[:\-]\s*([^\n]+)"], text
                ),
                employer_or_business_name=_match_first(
                    [r"(?:Employer(?:\s*Name)?|Business\s*Name)\s*[:\-]\s*([^\n]+)"], text
                ),
                address=_match_first([r"Address\s*[:\-]\s*([^\n]+)"], text),
                gross_annual_income=_parse_money(
                    _match_first(
                        [r"(?:Gross\s*Annual\s*Income|Total\s*Gross\s*Income)\s*[:\-]?\s*\$?([\d,]+\.\d{2}|[\d,]+)"],
                        text,
                    )
                ),
                taxable_income=_parse_money(
                    _match_first(
                        [r"Taxable\s*Income\s*[:\-]?\s*\$?([\d,]+\.\d{2}|[\d,]+)"], text
                    )
                ),
                tax_paid=_parse_money(
                    _match_first([r"Total\s*Tax\s*Paid\s*[:\-]?\s*\$?([\d,]+\.\d{2}|[\d,]+)"], text)
                ),
                filing_date=_match_first(
                    [r"Filing\s*Date\s*[:\-]\s*([0-9]{4}-[0-9]{2}-[0-9]{2})"], text
                ),
            )
            return fields, warnings

        warnings.append("Unrecognized document type; returning raw text snippet only")
        return {"raw_text_preview": text[:400]}, warnings

    async def _extract_with_llm_or_fallback(
        self,
        doc_type: DocumentType,
        ocr_doc: OCRDocumentOutput,
        use_llm: bool,
    ) -> Tuple[BaseModel | Dict[str, Any], ExtractionMode, List[str]]:
        """Attempt structured LLM extraction when enabled; fall back to deterministic parser."""
        target_schema = _DOC_SCHEMA_MAP.get(doc_type)
        if not use_llm or target_schema is None or self.llm_provider is None:
            fields, warns = self._extract_deterministic(doc_type, ocr_doc.full_text)
            return fields, ExtractionMode.DETERMINISTIC_FALLBACK, warns

        system_prompt = self.load_prompt()
        schema_json = target_schema.model_json_schema()
        user_prompt = (
            f"Document Type: {doc_type.value}\n"
            f"Filename: {ocr_doc.filename}\n"
            f"Target JSON Schema:\n{schema_json}\n\n"
            f"Document Text:\n{ocr_doc.full_text[:6000]}"
        )
        validated, llm_meta = await self.llm_provider.generate_structured(
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            schema=target_schema,
        )
        self.record_llm_usage(llm_meta)
        if validated is not None:
            mode = (
                ExtractionMode.LLM_OPENAI
                if llm_meta.provider == "openai"
                else ExtractionMode.LLM_OLLAMA
            )
            return validated, mode, []

        fields, warns = self._extract_deterministic(doc_type, ocr_doc.full_text)
        warns.append(
            f"LLM extraction unavailable ({llm_meta.error or 'fallback'}); used deterministic parser"
        )
        return fields, ExtractionMode.DETERMINISTIC_FALLBACK, warns

    @staticmethod
    def _compute_field_confidences(
        fields: BaseModel | Dict[str, Any],
        ocr_doc: OCRDocumentOutput,
        classification_conf: float,
    ) -> Tuple[List[FieldConfidence], float]:
        """Compute field-level confidences and overall extraction confidence."""
        if isinstance(fields, BaseModel):
            data = fields.model_dump()
        else:
            data = fields

        ignored = {"currency", "transactions", "salary_credits_detected", "raw_text_preview"}
        relevant = {k: v for k, v in data.items() if k not in ignored}
        populated = {k: v for k, v in relevant.items() if v is not None and v != ""}

        field_confs: List[FieldConfidence] = []
        for fname, fval in populated.items():
            page_num = _find_source_page(ocr_doc, str(fval))
            conf = round(min(0.99, (ocr_doc.ocr_confidence * 0.7) + (classification_conf * 0.3)), 4)
            field_confs.append(
                FieldConfidence(field_name=fname, confidence=conf, source_page=page_num)
            )

        coverage = len(populated) / max(1, len(relevant))
        extraction_conf = round(
            (ocr_doc.ocr_confidence * 0.45)
            + (classification_conf * 0.25)
            + (min(1.0, coverage * 1.25) * 0.30),
            4,
        )
        return field_confs, min(max(extraction_conf, 0.0), 1.0)

    @staticmethod
    def _normalize_text(value: Optional[str]) -> Optional[str]:
        """Normalize names, addresses, and employer labels for cross-document comparison."""
        if value is None:
            return None
        cleaned = re.sub(r"[,.;]+", " ", value.strip().lower())
        collapsed = re.sub(r"\s+", " ", cleaned).strip()
        return collapsed or None

    @classmethod
    def _check_cross_document_consistency(cls, docs: List[ExtractedDocument]) -> List[str]:
        """Detect cross-document identity, address, employer, and income discrepancies."""
        warnings: List[str] = []

        names: List[Tuple[str, str]] = []
        addresses: List[Tuple[str, str]] = []
        employers: List[Tuple[str, str]] = []
        payslips: List[Tuple[str, PayslipFields]] = []
        banks: List[Tuple[str, BankStatementFields]] = []
        itrs: List[Tuple[str, ITRFields]] = []

        for doc in docs:
            fields = doc.extracted_fields
            if isinstance(fields, IdentityFields):
                if fields.full_name:
                    names.append((doc.filename, fields.full_name))
                if fields.address:
                    addresses.append((doc.filename, fields.address))
            elif isinstance(fields, PayslipFields):
                payslips.append((doc.filename, fields))
                if fields.employee_name:
                    names.append((doc.filename, fields.employee_name))
                if fields.employer_name:
                    employers.append((doc.filename, fields.employer_name))
            elif isinstance(fields, BankStatementFields):
                banks.append((doc.filename, fields))
                if fields.account_holder_name:
                    names.append((doc.filename, fields.account_holder_name))
                if fields.address:
                    addresses.append((doc.filename, fields.address))
            elif isinstance(fields, ITRFields):
                itrs.append((doc.filename, fields))
                if fields.taxpayer_name:
                    names.append((doc.filename, fields.taxpayer_name))
                if fields.address:
                    addresses.append((doc.filename, fields.address))
                if fields.employer_or_business_name:
                    employers.append((doc.filename, fields.employer_or_business_name))

        def _check_text_group(label: str, items: List[Tuple[str, str]]) -> None:
            distinct: Dict[str, Tuple[str, str]] = {}
            for fname, raw_val in items:
                norm = cls._normalize_text(raw_val)
                if norm and norm not in distinct:
                    distinct[norm] = (fname, raw_val)
            if len(distinct) > 1:
                details = "; ".join(f"{fname}: '{raw}'" for fname, raw in distinct.values())
                warnings.append(f"Cross-document {label} mismatch across documents ({details})")

        _check_text_group("name", names)
        _check_text_group("address", addresses)
        _check_text_group("employer", employers)

        for p_file, payslip in payslips:
            for b_file, bank in banks:
                if (
                    payslip.net_pay is not None
                    and payslip.net_pay > 0
                    and bank.salary_credits_detected
                ):
                    matches = any(
                        abs(credit - payslip.net_pay) / payslip.net_pay <= 0.05
                        for credit in bank.salary_credits_detected
                    )
                    if not matches:
                        credits_fmt = ", ".join(f"${c:,.2f}" for c in bank.salary_credits_detected)
                        warnings.append(
                            f"Income mismatch between payslip '{p_file}' net_pay "
                            f"(${payslip.net_pay:,.2f}) and bank statement '{b_file}' "
                            f"salary credits ([{credits_fmt}])"
                        )

            for i_file, itr in itrs:
                if itr.gross_annual_income is None or itr.gross_annual_income <= 0:
                    continue
                if (
                    payslip.ytd_gross is not None
                    and payslip.ytd_gross > itr.gross_annual_income * 1.20
                ):
                    warnings.append(
                        f"Income mismatch between payslip '{p_file}' ytd_gross "
                        f"(${payslip.ytd_gross:,.2f}) and tax return '{i_file}' "
                        f"gross_annual_income (${itr.gross_annual_income:,.2f})"
                    )
                elif payslip.gross_pay is not None and payslip.gross_pay > 0:
                    annualized = payslip.gross_pay * 12
                    pct_diff = abs(annualized - itr.gross_annual_income) / max(
                        annualized, itr.gross_annual_income
                    )
                    if pct_diff > 0.20:
                        warnings.append(
                            f"Income mismatch between payslip '{p_file}' annualized gross "
                            f"(${annualized:,.2f}) and tax return '{i_file}' "
                            f"gross_annual_income (${itr.gross_annual_income:,.2f})"
                        )

        return warnings

    @staticmethod
    def _build_applicant_summary(docs: List[ExtractedDocument]) -> ExtractedApplicantSummary:
        """Build consolidated applicant summary strictly from extracted fields (never fabricated)."""
        priority = {
            DocumentType.IDENTITY_DOCUMENT: 0,
            DocumentType.PAYSLIP: 1,
            DocumentType.ITR_TAX_FORM: 2,
            DocumentType.BANK_STATEMENT: 3,
            DocumentType.OTHER: 4,
        }
        ordered_docs = sorted(docs, key=lambda d: priority.get(d.document_type, 99))
        summary_data: Dict[str, Any] = {
            "documents_present": [d.document_type for d in docs],
        }

        def _set_if_present(key: str, value: Any) -> None:
            if value is not None and summary_data.get(key) is None:
                summary_data[key] = value

        for doc in ordered_docs:
            fields = doc.extracted_fields
            if isinstance(fields, IdentityFields):
                _set_if_present("applicant_name", fields.full_name)
                _set_if_present("address", fields.address)
                _set_if_present("masked_id_number", fields.masked_id_number)
            elif isinstance(fields, PayslipFields):
                _set_if_present("applicant_name", fields.employee_name)
                _set_if_present("employer_name", fields.employer_name)
                _set_if_present("monthly_gross_income", fields.gross_pay)
                _set_if_present("monthly_net_income", fields.net_pay)
                summary_data["currency"] = fields.currency
            elif isinstance(fields, BankStatementFields):
                _set_if_present("applicant_name", fields.account_holder_name)
                _set_if_present("address", fields.address)
                _set_if_present("masked_account_number", fields.masked_account_number)
                _set_if_present("closing_bank_balance", fields.closing_balance)
            elif isinstance(fields, ITRFields):
                _set_if_present("applicant_name", fields.taxpayer_name)
                _set_if_present("address", fields.address)
                _set_if_present("employer_name", fields.employer_or_business_name)
                _set_if_present("annual_declared_income", fields.gross_annual_income)

        return ExtractedApplicantSummary(**summary_data)

    async def execute(self, payload: IntakeOCRInput) -> ExtractionResponse:
        """Process all files in an application package into validated extraction schemas."""
        t0 = time.perf_counter()
        seen_hashes: set[str] = set()
        extracted_docs: List[ExtractedDocument] = []
        package_warnings: List[str] = []
        duplicate_count = 0

        for path_str in payload.file_paths:
            ocr_doc = await self.ocr_processor.process_file(path_str)
            is_dup = ocr_doc.sha256_hash in seen_hashes
            if is_dup:
                duplicate_count += 1
                package_warnings.append(f"Duplicate document detected: {ocr_doc.filename}")
            seen_hashes.add(ocr_doc.sha256_hash)

            doc_type, cls_conf = self.classify_document(ocr_doc.full_text, ocr_doc.filename)
            fields, mode, extract_warnings = await self._extract_with_llm_or_fallback(
                doc_type=doc_type,
                ocr_doc=ocr_doc,
                use_llm=payload.use_llm,
            )
            field_confs, ext_conf = self._compute_field_confidences(fields, ocr_doc, cls_conf)

            all_doc_warnings = list(ocr_doc.warnings) + extract_warnings
            needs_review = (
                ext_conf < self.settings.low_confidence_threshold
                or ocr_doc.ocr_confidence < 0.60
                or doc_type == DocumentType.OTHER
                or len(field_confs) == 0
            )
            if needs_review:
                all_doc_warnings.append("Document flagged for human review due to low confidence")

            extracted_docs.append(
                ExtractedDocument(
                    document_id=f"doc_{uuid.uuid4().hex[:12]}",
                    filename=ocr_doc.filename,
                    file_type=ocr_doc.file_type,
                    sha256_hash=ocr_doc.sha256_hash,
                    is_duplicate=is_dup,
                    document_type=doc_type,
                    classification_confidence=cls_conf,
                    ocr_confidence=ocr_doc.ocr_confidence,
                    extraction_confidence=ext_conf,
                    extraction_mode=mode,
                    page_count=ocr_doc.page_count,
                    source_pages=[p.page_number for p in ocr_doc.page_contents],
                    extracted_fields=fields,
                    field_confidences=field_confs,
                    needs_human_review=needs_review,
                    warnings=all_doc_warnings,
                )
            )

        consistency_warnings = self._check_cross_document_consistency(extracted_docs)
        package_warnings.extend(consistency_warnings)

        overall_conf = round(
            sum(d.extraction_confidence for d in extracted_docs) / len(extracted_docs), 4
        )
        package_review = (
            overall_conf < self.settings.low_confidence_threshold
            or any(d.needs_human_review for d in extracted_docs)
            or len(consistency_warnings) > 0
        )
        elapsed_ms = round((time.perf_counter() - t0) * 1000, 2)

        return ExtractionResponse(
            application_id=payload.application_id,
            correlation_id=payload.correlation_id,
            status="needs_review" if package_review else "extracted",
            document_count=len(extracted_docs),
            duplicate_count=duplicate_count,
            overall_confidence=overall_conf,
            needs_human_review=package_review,
            documents=extracted_docs,
            applicant_summary=self._build_applicant_summary(extracted_docs),
            warnings=package_warnings,
            processing_time_ms=elapsed_ms,
            created_at=datetime.now(timezone.utc),
        )
