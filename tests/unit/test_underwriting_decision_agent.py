"""Unit tests for UnderwritingDecisionAgent guardrails, human review, and LLM override safety."""
import json
from pathlib import Path

import pytest

from backend.agents.financial_analysis import FinancialAnalysisAgent, FinancialAnalysisInput
from backend.agents.intake_ocr import IntakeOCRAgent, IntakeOCRInput
from backend.agents.policy_research import PolicyResearchAgent, PolicyResearchInput
from backend.agents.risk_assessment import RiskAssessmentAgent, RiskAssessmentInput
from backend.agents.underwriting_decision import (
    UnderwritingDecisionAgent,
    UnderwritingDecisionInput,
)
from backend.config import Settings
from backend.llm.provider import MockLLMProvider
from backend.models.underwriting import (
    DemoMLRiskPrediction,
    PolicyResearchResult,
    RiskAssessmentResult,
    UnderwritingRecommendation,
)
from backend.rag.store import PolicyVectorStore
from scripts.generate_synthetic_docs import generate_default_packages


@pytest.mark.asyncio
async def test_decision_guardrail_overrides_unsafe_llm_approval_and_ml_never_decides(tmp_path: Path):
    _, inc_dir = generate_default_packages(tmp_path / "docs", seed=42)
    files = sorted(str(p) for p in inc_dir.iterdir() if p.suffix in {".pdf", ".png"})
    ext = await IntakeOCRAgent(llm_provider=MockLLMProvider(should_fail=True)).run(
        IntakeOCRInput(application_id="dec_inc", correlation_id="c-di", file_paths=files, use_llm=False)
    )
    fa = await FinancialAnalysisAgent().run(FinancialAnalysisInput(extraction=ext))

    store = PolicyVectorStore(persist_dir=tmp_path / "chroma", corpus_dir="data/policies")
    store.index_corpus()
    pol = await PolicyResearchAgent(
        settings=Settings(chroma_persist_dir=str(tmp_path / "chroma")),
        vector_store=store,
        llm_provider=MockLLMProvider(should_fail=True),
    ).run(PolicyResearchInput(financial_analysis=fa, use_llm=False))
    risk = await RiskAssessmentAgent(llm_provider=MockLLMProvider(should_fail=True)).run(
        RiskAssessmentInput(financial_analysis=fa, use_llm=False)
    )

    # Mock LLM tries to approve an inconsistent package -> guardrail MUST override to Request Additional Information
    unsafe_llm = MockLLMProvider(
        canned_response=json.dumps(
            {
                "proposed_recommendation": "Approve",
                "explanation": "Looks fine to me.",
                "decision_factors": ["LLM note"],
            }
        )
    )
    decision_agent = UnderwritingDecisionAgent(llm_provider=unsafe_llm)
    out = await decision_agent.run(
        UnderwritingDecisionInput(
            extraction=ext,
            financial_analysis=fa,
            policy_research=pol,
            risk_assessment=risk,
            use_llm=True,
        )
    )
    assert out.recommendation == UnderwritingRecommendation.REQUEST_ADDITIONAL_INFO
    assert out.human_review_required is True
    assert any("deterministic_guardrail_overrode_llm_Approve" in g for g in out.guardrails_triggered)
    assert len(out.conflicting_evidence) >= 1


@pytest.mark.asyncio
async def test_synthetic_ml_probability_alone_never_triggers_rejection(tmp_path: Path):
    clean_dir, _ = generate_default_packages(tmp_path / "docs", seed=42)
    files = sorted(str(p) for p in clean_dir.iterdir() if p.suffix in {".pdf", ".png"})
    ext = await IntakeOCRAgent(llm_provider=MockLLMProvider(should_fail=True)).run(
        IntakeOCRInput(application_id="dec_ml", correlation_id="c-ml", file_paths=files, use_llm=False)
    )
    fa = await FinancialAnalysisAgent().run(FinancialAnalysisInput(extraction=ext))
    store = PolicyVectorStore(persist_dir=tmp_path / "chroma", corpus_dir="data/policies")
    store.index_corpus()
    pol = await PolicyResearchAgent(
        vector_store=store,
        llm_provider=MockLLMProvider(should_fail=True),
    ).run(PolicyResearchInput(financial_analysis=fa, use_llm=False))

    # Construct a clean RiskAssessmentResult except with an artificially high demo ML probability (0.99)
    risk = RiskAssessmentResult(
        application_id="dec_ml",
        overall_risk_tier="low",
        risk_indicators=[],
        demo_ml_prediction=DemoMLRiskPrediction(
            model_name="synthetic_demo",
            estimated_risk_probability=0.99,
            anomaly_detected=False,
        ),
        explanation="Low deterministic risk.",
    )
    out = await UnderwritingDecisionAgent(llm_provider=MockLLMProvider(should_fail=True)).run(
        UnderwritingDecisionInput(
            extraction=ext,
            financial_analysis=fa,
            policy_research=pol,
            risk_assessment=risk,
            use_llm=False,
        )
    )
    assert out.recommendation == UnderwritingRecommendation.APPROVE
    assert out.human_review_required is True


@pytest.mark.asyncio
async def test_empty_policy_retrieval_triggers_request_additional_info(tmp_path: Path):
    clean_dir, _ = generate_default_packages(tmp_path / "docs", seed=42)
    files = sorted(str(p) for p in clean_dir.iterdir() if p.suffix in {".pdf", ".png"})
    ext = await IntakeOCRAgent(llm_provider=MockLLMProvider(should_fail=True)).run(
        IntakeOCRInput(application_id="dec_ep", correlation_id="c-ep", file_paths=files, use_llm=False)
    )
    fa = await FinancialAnalysisAgent().run(FinancialAnalysisInput(extraction=ext))
    empty_pol = PolicyResearchResult(
        application_id="dec_ep",
        empty_retrieval=True,
        used_fallback=True,
        summary="No policies retrieved.",
    )
    risk = await RiskAssessmentAgent(llm_provider=MockLLMProvider(should_fail=True)).run(
        RiskAssessmentInput(financial_analysis=fa, use_llm=False)
    )
    out = await UnderwritingDecisionAgent(llm_provider=MockLLMProvider(should_fail=True)).run(
        UnderwritingDecisionInput(
            extraction=ext,
            financial_analysis=fa,
            policy_research=empty_pol,
            risk_assessment=risk,
            use_llm=False,
        )
    )
    assert out.recommendation == UnderwritingRecommendation.REQUEST_ADDITIONAL_INFO
    assert out.human_review_required is True
    assert "policy_retrieval_empty" in out.missing_information
