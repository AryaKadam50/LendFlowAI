"""Unit tests for RiskAssessmentAgent integrating ToolRegistry, Monte Carlo, demo sklearn, and LLM fallback."""
import json
from pathlib import Path

import pytest

from backend.agents.financial_analysis import FinancialAnalysisAgent, FinancialAnalysisInput
from backend.agents.intake_ocr import IntakeOCRAgent, IntakeOCRInput
from backend.agents.risk_assessment import (
    RiskAssessmentAgent,
    RiskAssessmentInput,
    register_risk_tools,
)
from backend.agents.tools import ToolAccessError, ToolRegistry
from backend.llm.provider import MockLLMProvider
from backend.models.schemas import (
    DocumentType,
    ExtractedApplicantSummary,
    ExtractedDocument,
    ExtractionMode,
    ExtractionResponse,
    PayslipFields,
)
from scripts.generate_synthetic_docs import (
    generate_default_packages,
    generate_high_debt_package,
)


@pytest.mark.asyncio
async def test_risk_assessment_agent_clean_inconsistent_and_high_debt(tmp_path: Path):
    clean_dir, inc_dir = generate_default_packages(tmp_path / "docs", seed=42)
    hd_dir = generate_high_debt_package(tmp_path / "docs", seed=42)

    intake = IntakeOCRAgent(llm_provider=MockLLMProvider(should_fail=True))
    fin = FinancialAnalysisAgent()

    async def _prep(pkg_dir: Path, app_id: str):
        files = sorted(str(p) for p in pkg_dir.iterdir() if p.suffix in {".pdf", ".png"})
        ext = await intake.run(
            IntakeOCRInput(application_id=app_id, correlation_id=f"c-{app_id}", file_paths=files, use_llm=False)
        )
        return await fin.run(FinancialAnalysisInput(extraction=ext))

    fa_clean = await _prep(clean_dir, "risk_clean")
    fa_inc = await _prep(inc_dir, "risk_inc")
    fa_hd = await _prep(hd_dir, "risk_hd")

    registry = ToolRegistry(max_total_calls_per_run=20)
    register_risk_tools(registry)

    # Unauthorized agent cannot invoke risk tools
    with pytest.raises(ToolAccessError):
        await registry.invoke("run_monte_carlo", "policy_research_agent", {})

    llm_ok = MockLLMProvider(
        canned_response=json.dumps({"explanation": "Clean cash flow with zero observed debt obligations."})
    )
    risk_clean_agent = RiskAssessmentAgent(llm_provider=llm_ok, tool_registry=registry)
    res_clean = await risk_clean_agent.run(
        RiskAssessmentInput(financial_analysis=fa_clean, monte_carlo_seed=42, use_llm=True),
        step_index=3,
    )
    assert res_clean.overall_risk_tier == "low"
    assert res_clean.demo_ml_prediction is not None
    assert res_clean.demo_ml_prediction.is_demonstration_model is True
    assert res_clean.monte_carlo is not None
    assert res_clean.monte_carlo.skipped_reason is None
    assert "zero observed debt" in res_clean.explanation.lower()
    assert risk_clean_agent.last_trace is not None
    assert [tc.tool_name for tc in risk_clean_agent.last_trace.tool_calls] == [
        "run_monte_carlo",
        "run_demo_risk_model",
    ]

    # Reset tool counters for next run
    registry.reset_run_counters()
    risk_fb = RiskAssessmentAgent(
        llm_provider=MockLLMProvider(canned_response="malformed"),
        tool_registry=registry,
    )
    res_inc = await risk_fb.run(
        RiskAssessmentInput(financial_analysis=fa_inc, monte_carlo_seed=42, use_llm=True)
    )
    assert res_inc.overall_risk_tier == "elevated"
    assert res_inc.used_fallback is True
    assert "for demonstration only" in res_inc.explanation.lower()

    registry.reset_run_counters()
    res_hd = await risk_fb.run(
        RiskAssessmentInput(financial_analysis=fa_hd, monte_carlo_seed=42, use_llm=False)
    )
    assert res_hd.overall_risk_tier == "high"
    assert any(i.indicator_id == "dti_high" for i in res_hd.risk_indicators)


@pytest.mark.asyncio
async def test_risk_assessment_agent_handles_missing_financial_data_gracefully():
    p_only = ExtractionResponse(
        application_id="risk_missing",
        correlation_id="c-rm",
        status="extracted",
        document_count=1,
        overall_confidence=0.98,
        needs_human_review=False,
        documents=[
            ExtractedDocument(
                document_id="dp",
                filename="payslip.pdf",
                file_type="pdf",
                sha256_hash="hp",
                document_type=DocumentType.PAYSLIP,
                classification_confidence=0.99,
                ocr_confidence=0.98,
                extraction_confidence=0.98,
                extraction_mode=ExtractionMode.DETERMINISTIC_FALLBACK,
                page_count=1,
                source_pages=[1],
                extracted_fields=PayslipFields(gross_pay=7000.0, net_pay=5500.0),
            )
        ],
        applicant_summary=ExtractedApplicantSummary(documents_present=[DocumentType.PAYSLIP]),
        processing_time_ms=1.0,
    )
    fa = await FinancialAnalysisAgent().run(FinancialAnalysisInput(extraction=p_only))
    agent = RiskAssessmentAgent(llm_provider=MockLLMProvider(should_fail=True))
    res = await agent.run(RiskAssessmentInput(financial_analysis=fa, use_llm=False))
    assert res.overall_risk_tier == "insufficient_data"
    assert res.monte_carlo is not None
    assert res.monte_carlo.skipped_reason is not None
    assert "Insufficient verified financial data" in res.explanation
