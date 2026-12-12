"""Unit tests for Phase 2 financial data normalization and provenance preservation."""
from pathlib import Path

import pytest

from backend.agents.intake_ocr import IntakeOCRAgent, IntakeOCRInput
from backend.llm.provider import MockLLMProvider
from backend.models.schemas import (
    DocumentType,
    ExtractedDocument,
    ExtractionMode,
    ExtractionResponse,
    ITRFields,
    PayslipFields,
)
from backend.risk.normalizer import normalize_extraction_response
from scripts.generate_synthetic_docs import generate_default_packages


@pytest.mark.asyncio
async def test_normalize_clean_package_preserves_provenance_and_separates_periods(tmp_path: Path):
    pkg_dirs = generate_default_packages(tmp_path, seed=42)
    files = sorted(str(p) for p in pkg_dirs[0].iterdir() if p.suffix in {".pdf", ".png"})
    intake = IntakeOCRAgent(llm_provider=MockLLMProvider(should_fail=True))
    extraction = await intake.run(
        IntakeOCRInput(
            application_id="norm_clean",
            correlation_id="corr-norm-1",
            file_paths=files,
            use_llm=False,
        )
    )

    normalized, bank_docs = normalize_extraction_response(extraction)
    assert len(bank_docs) == 1
    assert normalized.missing_inputs == []
    assert normalized.income.current_monthly_gross == 8500.0
    assert normalized.income.current_monthly_net == 6630.0
    assert normalized.income.current_ytd_gross == 85000.0
    assert normalized.income.current_pay_period_year == 2026
    assert normalized.income.historical_annual_gross == 102000.0
    assert normalized.income.historical_assessment_year == "2025-2026"
    assert normalized.income.income_source == "payslip"
    assert any(s.filename == "payslip_oct_2026.pdf" for s in normalized.income.sources)
    assert any(s.filename == "itr_fy2025.pdf" for s in normalized.income.sources)
    assert normalized.bank is not None
    assert normalized.bank.closing_balance == 17650.0


def test_normalize_missing_docs_and_employer_conflict_explicit():
    payslip_doc = ExtractedDocument(
        document_id="doc_p",
        filename="payslip.pdf",
        file_type="pdf",
        sha256_hash="h_p",
        document_type=DocumentType.PAYSLIP,
        classification_confidence=0.99,
        ocr_confidence=0.98,
        extraction_confidence=0.98,
        extraction_mode=ExtractionMode.DETERMINISTIC_FALLBACK,
        page_count=1,
        source_pages=[1],
        extracted_fields=PayslipFields(
            employee_name="Alex Rivera",
            employer_name="Northwind Corp",
            gross_pay=6000.0,
            net_pay=4800.0,
        ),
    )
    itr_doc = ExtractedDocument(
        document_id="doc_i",
        filename="itr.pdf",
        file_type="pdf",
        sha256_hash="h_i",
        document_type=DocumentType.ITR_TAX_FORM,
        classification_confidence=0.99,
        ocr_confidence=0.98,
        extraction_confidence=0.98,
        extraction_mode=ExtractionMode.DETERMINISTIC_FALLBACK,
        page_count=1,
        source_pages=[1],
        extracted_fields=ITRFields(
            taxpayer_name="Alex Rivera",
            employer_or_business_name="Southwind LLC",
            assessment_year="2025-2026",
            gross_annual_income=60000.0,
        ),
    )
    from backend.models.schemas import ExtractedApplicantSummary

    extraction = ExtractionResponse(
        application_id="norm_partial",
        correlation_id="corr-norm-2",
        status="needs_review",
        document_count=2,
        overall_confidence=0.98,
        needs_human_review=True,
        documents=[payslip_doc, itr_doc],
        applicant_summary=ExtractedApplicantSummary(
            applicant_name="Alex Rivera",
            documents_present=[DocumentType.PAYSLIP, DocumentType.ITR_TAX_FORM],
        ),
        processing_time_ms=10.0,
    )

    normalized, bank_docs = normalize_extraction_response(extraction)
    assert bank_docs == []
    assert normalized.bank is None
    assert "bank_statement" in normalized.missing_inputs
    assert len(normalized.income.conflicts) == 1
    assert "Northwind Corp" in normalized.income.conflicts[0]
    assert "Southwind LLC" in normalized.income.conflicts[0]
