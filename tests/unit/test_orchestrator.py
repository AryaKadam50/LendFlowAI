"""Unit tests for UnderwritingOrchestrator: collaboration, edge cases, retries, and reassessment bounds."""
from pathlib import Path
from typing import List

import pytest
from PIL import Image, ImageDraw
from reportlab.lib.pagesizes import LETTER
from reportlab.pdfgen import canvas

from backend.agents.policy_research import PolicyResearchAgent
from backend.config import Settings
from backend.llm.provider import MockLLMProvider
from backend.models.underwriting import (
    OrchestratorConfig,
    PolicyResearchResult,
    UnderwritingRecommendation,
)
from backend.orchestrator.underwriting_orchestrator import UnderwritingOrchestrator
from backend.rag.store import PolicyVectorStore
from scripts.generate_synthetic_docs import (
    generate_default_packages,
    generate_high_debt_package,
)


def _write_simple_pdf(path: Path, title: str, lines: List[str]) -> Path:
    c = canvas.Canvas(str(path), pagesize=LETTER)
    y = 740
    c.setFont("Helvetica-Bold", 13)
    c.drawString(50, y, title)
    y -= 24
    c.setFont("Helvetica", 11)
    for line in lines:
        c.drawString(50, y, line)
        y -= 18
    c.save()
    return path


def _make_orchestrator(tmp_path: Path, config: OrchestratorConfig | None = None) -> UnderwritingOrchestrator:
    store = PolicyVectorStore(persist_dir=tmp_path / "chroma", corpus_dir="data/policies")
    store.index_corpus()
    settings = Settings(
        upload_dir=str(tmp_path / "uploads"),
        chroma_persist_dir=str(tmp_path / "chroma"),
        policy_corpus_dir="data/policies",
        llm_provider="mock",
    )
    return UnderwritingOrchestrator(
        settings=settings,
        config=config or OrchestratorConfig(),
        llm_provider=MockLLMProvider(should_fail=True),
        vector_store=store,
    )


@pytest.mark.asyncio
async def test_orchestrator_clean_high_debt_and_inconsistent(tmp_path: Path):
    clean_dir, inc_dir = generate_default_packages(tmp_path / "docs", seed=42)
    hd_dir = generate_high_debt_package(tmp_path / "docs", seed=42)
    orch = _make_orchestrator(tmp_path)

    # 1. Clean applicant -> Approve (human_review_required=True)
    clean_files = sorted(str(p) for p in clean_dir.iterdir() if p.suffix in {".pdf", ".png"})
    rep_clean = await orch.run(clean_files, application_id="uw_clean", use_llm=False)
    assert rep_clean.decision.recommendation == UnderwritingRecommendation.APPROVE
    assert rep_clean.decision.human_review_required is True
    assert len(rep_clean.execution_trace) == 5
    assert [t.agent_name for t in rep_clean.execution_trace] == [
        "intake_ocr_agent",
        "financial_analysis_agent",
        "policy_research_agent",
        "risk_assessment_agent",
        "underwriting_decision_agent",
    ]
    assert rep_clean.policy_research is not None and len(rep_clean.policy_research.retrieved_clauses) >= 3

    # 2. High-debt applicant -> Reject (human_review_required=True)
    hd_files = sorted(str(p) for p in hd_dir.iterdir() if p.suffix in {".pdf", ".png"})
    rep_hd = await orch.run(hd_files, application_id="uw_hd", use_llm=False)
    assert rep_hd.decision.recommendation == UnderwritingRecommendation.REJECT
    assert rep_hd.decision.human_review_required is True
    assert rep_hd.financial_analysis is not None
    assert rep_hd.financial_analysis.ratios.dti_ratio == round(4000.0 / 8800.0, 4)

    # 3. Inconsistent documents -> Request Additional Information
    inc_files = sorted(str(p) for p in inc_dir.iterdir() if p.suffix in {".pdf", ".png"})
    rep_inc = await orch.run(inc_files, application_id="uw_inc", use_llm=False)
    assert rep_inc.decision.recommendation == UnderwritingRecommendation.REQUEST_ADDITIONAL_INFO
    assert rep_inc.decision.human_review_required is True
    assert len(rep_inc.decision.conflicting_evidence) >= 1


@pytest.mark.asyncio
async def test_orchestrator_missing_docs_zero_expenses_and_missing_debt_evidence(tmp_path: Path):
    clean_dir, _ = generate_default_packages(tmp_path / "docs", seed=42)
    orch = _make_orchestrator(tmp_path)

    # 1. Missing bank statement -> Request Additional Information (never auto-reject)
    no_bank = [
        str(clean_dir / "identity_document.png"),
        str(clean_dir / "payslip_oct_2026.pdf"),
    ]
    rep_nb = await orch.run(no_bank, application_id="uw_no_bank", use_llm=False)
    assert rep_nb.decision.recommendation == UnderwritingRecommendation.REQUEST_ADDITIONAL_INFO
    assert "bank_statement" in rep_nb.decision.missing_information

    # 2. Missing payslip -> Request Additional Information (missing payslip + ITR)
    no_payslip = [
        str(clean_dir / "identity_document.png"),
        str(clean_dir / "bank_statement_oct_2026.pdf"),
    ]
    rep_np = await orch.run(no_payslip, application_id="uw_no_payslip", use_llm=False)
    assert rep_np.decision.recommendation == UnderwritingRecommendation.REQUEST_ADDITIONAL_INFO
    assert "payslip" in rep_np.decision.missing_information

    # 3. Zero expenses (bank statement with $0 debits)
    zero_bank_pdf = _write_simple_pdf(
        tmp_path / "bank_zero.pdf",
        "BANK STATEMENT - STATEMENT OF ACCOUNT",
        [
            "Bank Name: Meridian Community Bank",
            "Account Holder: Jordan Vance",
            "Account Number: 9845001122334455",
            "Address: 415 Meadowbrook Lane, Austin, TX 78704",
            "Statement Period: 2026-10-01 to 2026-10-31",
            "Opening Balance: $10,000.00",
            "Total Credits: $6,630.00",
            "Total Debits: $0.00",
            "Closing Balance: $16,630.00",
            "2026-10-31 Salary Direct Deposit Apex Precision Tech Ltd CREDIT $6,630.00",
        ],
    )
    rep_ze = await orch.run(
        [
            str(clean_dir / "identity_document.png"),
            str(clean_dir / "payslip_oct_2026.pdf"),
            str(zero_bank_pdf),
            str(clean_dir / "itr_fy2025.pdf"),
        ],
        application_id="uw_zero_exp",
        use_llm=False,
    )
    assert rep_ze.financial_analysis is not None
    assert rep_ze.financial_analysis.expense_analysis.monthly_recurring_expenses == 0.0
    assert rep_ze.financial_analysis.ratios.income_to_expense_ratio is None
    assert rep_ze.decision.recommendation == UnderwritingRecommendation.APPROVE

    # 4. Missing debt evidence (bank statement has total_debits > 0 without itemized txns)
    unitemized_bank_pdf = _write_simple_pdf(
        tmp_path / "bank_unitemized.pdf",
        "BANK STATEMENT - STATEMENT OF ACCOUNT",
        [
            "Bank Name: Meridian Community Bank",
            "Account Holder: Jordan Vance",
            "Account Number: 9845001122334455",
            "Address: 415 Meadowbrook Lane, Austin, TX 78704",
            "Statement Period: 2026-10-01 to 2026-10-31",
            "Opening Balance: $10,000.00",
            "Total Credits: $6,630.00",
            "Total Debits: $2,400.00",
            "Closing Balance: $14,230.00",
        ],
    )
    rep_mde = await orch.run(
        [
            str(clean_dir / "identity_document.png"),
            str(clean_dir / "payslip_oct_2026.pdf"),
            str(unitemized_bank_pdf),
            str(clean_dir / "itr_fy2025.pdf"),
        ],
        application_id="uw_partial_debt",
        use_llm=False,
    )
    assert rep_mde.decision.recommendation == UnderwritingRecommendation.REQUEST_ADDITIONAL_INFO
    assert rep_mde.financial_analysis is not None
    assert rep_mde.financial_analysis.ratios.dti_ratio is None


@pytest.mark.asyncio
async def test_orchestrator_agent_retry_and_reassessment_bounds(tmp_path: Path):
    clean_dir, _ = generate_default_packages(tmp_path / "docs", seed=42)
    clean_files = sorted(str(p) for p in clean_dir.iterdir() if p.suffix in {".pdf", ".png"})

    class _FlakyPolicyAgent(PolicyResearchAgent):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self.attempts = 0

        async def execute(self, payload):
            self.attempts += 1
            if self.attempts == 1:
                raise RuntimeError("Transient ChromaDB connection hiccup")
            # Return empty retrieval on attempt 2 to also trigger bounded reassessment pass
            if self.attempts == 2:
                return PolicyResearchResult(
                    application_id=payload.financial_analysis.application_id,
                    queries_executed=["initial"],
                    retrieved_clauses=[],
                    compliance_assessments=[],
                    empty_retrieval=True,
                    used_fallback=True,
                    summary="Empty first pass",
                )
            return await super().execute(payload)

    store = PolicyVectorStore(persist_dir=tmp_path / "chroma", corpus_dir="data/policies")
    store.index_corpus()
    settings = Settings(
        upload_dir=str(tmp_path / "uploads"),
        chroma_persist_dir=str(tmp_path / "chroma"),
        llm_provider="mock",
    )
    orch = UnderwritingOrchestrator(
        settings=settings,
        config=OrchestratorConfig(max_retries_per_agent=1, max_reassessment_passes=1),
        llm_provider=MockLLMProvider(should_fail=True),
        vector_store=store,
    )
    flaky_policy = _FlakyPolicyAgent(
        settings=settings,
        vector_store=store,
        llm_provider=MockLLMProvider(should_fail=True),
        tool_registry=orch.tool_registry,
    )
    orch.policy_agent = flaky_policy

    report = await orch.run(clean_files, application_id="uw_retry_reassess", use_llm=False)

    # Attempt 1 failed + Attempt 2 succeeded + 1 bounded reassessment pass = 3 calls total to policy_agent
    assert flaky_policy.attempts == 3
    policy_traces = [t for t in report.execution_trace if t.agent_name == "policy_research_agent"]
    assert policy_traces[0].status == "failed"
    assert "Transient ChromaDB" in (policy_traces[0].error or "")
    assert policy_traces[1].status == "completed"
    assert policy_traces[2].status == "completed"
    # Reassessment recovered valid clauses!
    assert report.policy_research is not None
    assert report.policy_research.empty_retrieval is False
    assert report.decision.recommendation == UnderwritingRecommendation.APPROVE


@pytest.mark.asyncio
async def test_orchestrator_llm_unavailable_fallback_and_low_ocr_confidence(tmp_path: Path):
    orch = _make_orchestrator(tmp_path)

    # Low-quality near-blank scan -> low confidence -> Request Additional Information
    blank_img = tmp_path / "blurry.png"
    img = Image.new("L", (320, 160), color=242)
    ImageDraw.Draw(img).text((20, 70), "doc", fill=195)
    img.save(blank_img)

    rep = await orch.run([str(blank_img)], application_id="uw_llm_off", use_llm=True)
    assert rep.decision.recommendation == UnderwritingRecommendation.REQUEST_ADDITIONAL_INFO
    assert rep.decision.used_fallback is True
    assert rep.decision.human_review_required is True
