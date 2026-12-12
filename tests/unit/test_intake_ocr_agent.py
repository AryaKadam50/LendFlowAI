"""Unit tests for IntakeOCRAgent classification, schema extraction, and LLM fallback."""
import json
from pathlib import Path

import pytest
from PIL import Image, ImageDraw

from backend.agents.intake_ocr import IntakeOCRAgent, IntakeOCRInput
from backend.llm.provider import MockLLMProvider
from backend.models.schemas import (
    BankStatementFields,
    DocumentType,
    ExtractionMode,
    IdentityFields,
    ITRFields,
    PayslipFields,
)
from scripts.generate_synthetic_docs import generate_default_packages


@pytest.mark.asyncio
async def test_intake_agent_extracts_clean_synthetic_package(tmp_path: Path):
    pkg_dirs = generate_default_packages(tmp_path, seed=42)
    clean_dir = pkg_dirs[0]
    files = sorted(str(p) for p in clean_dir.iterdir() if p.suffix in {".pdf", ".png"})

    agent = IntakeOCRAgent(llm_provider=MockLLMProvider(should_fail=True))
    res = await agent.run(
        IntakeOCRInput(
            application_id="app_clean_001",
            correlation_id="corr-001",
            file_paths=files,
            use_llm=False,
        )
    )

    assert res.document_count == 4
    assert res.duplicate_count == 0
    assert res.overall_confidence >= 0.85
    assert res.needs_human_review is False

    by_type = {doc.document_type: doc for doc in res.documents}
    assert set(by_type.keys()) == {
        DocumentType.IDENTITY_DOCUMENT,
        DocumentType.PAYSLIP,
        DocumentType.BANK_STATEMENT,
        DocumentType.ITR_TAX_FORM,
    }

    id_fields = by_type[DocumentType.IDENTITY_DOCUMENT].extracted_fields
    assert isinstance(id_fields, IdentityFields)
    assert id_fields.full_name == "Jordan Vance"
    assert id_fields.masked_id_number == "******7712"

    pay_fields = by_type[DocumentType.PAYSLIP].extracted_fields
    assert isinstance(pay_fields, PayslipFields)
    assert pay_fields.gross_pay == 8500.0
    assert pay_fields.net_pay == 6630.0
    assert pay_fields.employer_name == "Apex Precision Tech Ltd"

    bank_fields = by_type[DocumentType.BANK_STATEMENT].extracted_fields
    assert isinstance(bank_fields, BankStatementFields)
    assert bank_fields.masked_account_number == "************4455"
    assert bank_fields.closing_balance == 17650.0
    assert bank_fields.salary_credits_detected == [6630.0]

    itr_fields = by_type[DocumentType.ITR_TAX_FORM].extracted_fields
    assert isinstance(itr_fields, ITRFields)
    assert itr_fields.gross_annual_income == 102000.0
    assert itr_fields.employer_or_business_name == "Apex Precision Tech Ltd"

    assert res.applicant_summary.applicant_name == "Jordan Vance"
    assert res.applicant_summary.monthly_net_income == 6630.0
    assert res.applicant_summary.annual_declared_income == 102000.0
    assert agent.last_trace is not None
    assert agent.last_trace.status == "completed"


@pytest.mark.asyncio
async def test_intake_agent_uses_llm_when_valid_and_falls_back_when_malformed(tmp_path: Path):
    pkg_dirs = generate_default_packages(tmp_path, seed=42)
    payslip_path = str(pkg_dirs[0] / "payslip_oct_2026.pdf")

    canned = json.dumps(
        {
            "employee_name": "Jordan Vance",
            "employer_name": "Apex Precision Tech Ltd",
            "employee_id_masked": "EMP-3304-8821",
            "gross_pay": 8500.0,
            "tax_deductions": 1870.0,
            "net_pay": 6630.0,
            "currency": "USD",
        }
    )
    llm_agent = IntakeOCRAgent(llm_provider=MockLLMProvider(canned_response=canned))
    res_llm = await llm_agent.run(
        IntakeOCRInput(
            application_id="app_llm",
            correlation_id="corr-llm",
            file_paths=[payslip_path],
            use_llm=True,
        )
    )
    assert res_llm.documents[0].extraction_mode == ExtractionMode.LLM_OLLAMA
    assert res_llm.documents[0].extracted_fields.employee_id_masked == "*******8821"

    bad_llm_agent = IntakeOCRAgent(llm_provider=MockLLMProvider(canned_response="{not valid json"))
    res_fallback = await bad_llm_agent.run(
        IntakeOCRInput(
            application_id="app_fb",
            correlation_id="corr-fb",
            file_paths=[payslip_path],
            use_llm=True,
        )
    )
    doc = res_fallback.documents[0]
    assert doc.extraction_mode == ExtractionMode.DETERMINISTIC_FALLBACK
    assert doc.extracted_fields.gross_pay == 8500.0
    assert any("deterministic parser" in w for w in doc.warnings)


@pytest.mark.asyncio
async def test_duplicate_detection_and_low_confidence_review_flag(tmp_path: Path):
    pkg_dirs = generate_default_packages(tmp_path, seed=42)
    payslip_path = str(pkg_dirs[0] / "payslip_oct_2026.pdf")

    # Create a near-blank image so OCR confidence/coverage is very low
    blank_img = tmp_path / "blurry_note.png"
    img = Image.new("L", (400, 200), color=240)
    draw = ImageDraw.Draw(img)
    draw.text((20, 80), "misc", fill=200)
    img.save(blank_img)

    agent = IntakeOCRAgent(llm_provider=MockLLMProvider(should_fail=True))
    res = await agent.run(
        IntakeOCRInput(
            application_id="app_dup",
            correlation_id="corr-dup",
            file_paths=[payslip_path, payslip_path, str(blank_img)],
            use_llm=False,
        )
    )
    assert res.duplicate_count == 1
    assert res.documents[1].is_duplicate is True
    assert res.documents[2].needs_human_review is True
    assert res.needs_human_review is True
    assert res.status == "needs_review"


@pytest.mark.asyncio
async def test_intake_agent_flags_inconsistent_synthetic_package(tmp_path: Path):
    pkg_dirs = generate_default_packages(tmp_path, seed=42)
    inconsistent_dir = pkg_dirs[1]
    files = sorted(str(p) for p in inconsistent_dir.iterdir() if p.suffix in {".pdf", ".png"})

    agent = IntakeOCRAgent(llm_provider=MockLLMProvider(should_fail=True))
    res = await agent.run(
        IntakeOCRInput(
            application_id="app_inconsistent_002",
            correlation_id="corr-inc-002",
            file_paths=files,
            use_llm=False,
        )
    )

    assert res.document_count == 4
    assert res.needs_human_review is True
    assert res.status == "needs_review"
    assert res.applicant_summary.applicant_name == "Maya Lin"
    assert res.applicant_summary.address == "742 Oakridge Ave, Austin, TX 78701"

    joined_warnings = "\n".join(res.warnings)
    assert "name mismatch" in joined_warnings.lower()
    assert "Maya Lin-Carter" in joined_warnings
    assert "address mismatch" in joined_warnings.lower()
    assert "190 Pinecrest Blvd, Dallas, TX 75201" in joined_warnings
    assert "7,150.00" in joined_warnings
    assert "5,400.00" in joined_warnings
    assert "64,800.00" in joined_warnings


def test_cross_doc_normalization_and_missing_fields_edge_cases():
    from backend.models.schemas import ExtractedDocument

    id_doc = ExtractedDocument(
        document_id="d1",
        filename="id.png",
        file_type="image",
        sha256_hash="h1",
        document_type=DocumentType.IDENTITY_DOCUMENT,
        classification_confidence=0.95,
        ocr_confidence=0.9,
        extraction_confidence=0.9,
        extraction_mode=ExtractionMode.DETERMINISTIC_FALLBACK,
        page_count=1,
        source_pages=[1],
        extracted_fields=IdentityFields(
            full_name="Jordan  Vance",
            address="415 Meadowbrook Lane, Austin TX 78704.",
        ),
    )
    pay_doc = ExtractedDocument(
        document_id="d2",
        filename="payslip.pdf",
        file_type="pdf",
        sha256_hash="h2",
        document_type=DocumentType.PAYSLIP,
        classification_confidence=0.95,
        ocr_confidence=0.98,
        extraction_confidence=0.95,
        extraction_mode=ExtractionMode.DETERMINISTIC_FALLBACK,
        page_count=1,
        source_pages=[1],
        extracted_fields=PayslipFields(
            employee_name="jordan vance",
            gross_pay=8500.0,
            net_pay=6630.0,
        ),
    )
    bank_doc = ExtractedDocument(
        document_id="d3",
        filename="bank.pdf",
        file_type="pdf",
        sha256_hash="h3",
        document_type=DocumentType.BANK_STATEMENT,
        classification_confidence=0.95,
        ocr_confidence=0.98,
        extraction_confidence=0.95,
        extraction_mode=ExtractionMode.DETERMINISTIC_FALLBACK,
        page_count=1,
        source_pages=[1],
        extracted_fields=BankStatementFields(
            account_holder_name="Jordan Vance",
            address="415 Meadowbrook Lane Austin TX 78704",
            salary_credits_detected=[6600.0],
        ),
    )

    warnings = IntakeOCRAgent._check_cross_document_consistency([id_doc, pay_doc, bank_doc])
    assert warnings == []

