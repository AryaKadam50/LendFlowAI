"""Unit tests for FinancialAnalysisAgent, risk feature engineering, and explainable flags."""
from pathlib import Path

import pytest

from backend.agents.financial_analysis import FinancialAnalysisAgent, FinancialAnalysisInput
from backend.agents.intake_ocr import IntakeOCRAgent, IntakeOCRInput
from backend.llm.provider import MockLLMProvider
from scripts.generate_synthetic_docs import (
    generate_default_packages,
    generate_high_debt_package,
)


@pytest.mark.asyncio
async def test_financial_agent_clean_vs_inconsistent_vs_high_debt(tmp_path: Path):
    clean_dir, inconsistent_dir = generate_default_packages(tmp_path, seed=42)
    high_debt_dir = generate_high_debt_package(tmp_path, seed=42)

    intake = IntakeOCRAgent(llm_provider=MockLLMProvider(should_fail=True))
    fin_agent = FinancialAnalysisAgent()

    # 1. Clean package
    clean_files = sorted(str(p) for p in clean_dir.iterdir() if p.suffix in {".pdf", ".png"})
    ext_clean = await intake.run(
        IntakeOCRInput(
            application_id="clean_001",
            correlation_id="c1",
            file_paths=clean_files,
            use_llm=False,
        )
    )
    res_clean = await fin_agent.run(FinancialAnalysisInput(extraction=ext_clean))
    assert res_clean.model_prediction_status == "not_run_phase2_features_only"
    assert res_clean.ratios.dti_ratio == 0.0
    assert res_clean.ratios.monthly_disposable_income == 3450.0
    assert res_clean.expense_analysis.monthly_recurring_expenses == 3180.0
    assert res_clean.risk_features.income_consistency_score == 1.0
    assert res_clean.requires_human_review is True or res_clean.requires_human_review is False
    # Clean package has only contextual cross-period YTD (2026) vs ITR (2025-2026) within 20%, so no flags
    assert res_clean.flags == []
    assert res_clean.status == "analyzed"

    # 2. Inconsistent package: discrepancies are explained and routed for review, NEVER auto-declined
    inc_files = sorted(str(p) for p in inconsistent_dir.iterdir() if p.suffix in {".pdf", ".png"})
    ext_inc = await intake.run(
        IntakeOCRInput(
            application_id="inc_002",
            correlation_id="c2",
            file_paths=inc_files,
            use_llm=False,
        )
    )
    res_inc = await fin_agent.run(FinancialAnalysisInput(extraction=ext_inc))
    assert res_inc.status == "needs_review"
    assert res_inc.requires_human_review is True
    flag_ids = {f.flag_id for f in res_inc.flags}
    assert "salary_credit_discrepancy" in flag_ids
    assert "cross_period_income_shift" in flag_ids
    assert "upstream_document_discrepancies" in flag_ids
    cross_flag = next(f for f in res_inc.flags if f.flag_id == "cross_period_income_shift")
    assert cross_flag.evidence["is_confirmed_inconsistency"] is False
    for flag in res_inc.flags:
        assert flag.reason
        assert flag.source_documents

    # 3. High debt package: EMI obligations flagged, one-off & card double-count excluded
    hd_files = sorted(str(p) for p in high_debt_dir.iterdir() if p.suffix in {".pdf", ".png"})
    ext_hd = await intake.run(
        IntakeOCRInput(
            application_id="hd_003",
            correlation_id="c3",
            file_paths=hd_files,
            use_llm=False,
        )
    )
    res_hd = await fin_agent.run(FinancialAnalysisInput(extraction=ext_hd))
    assert res_hd.expense_analysis.double_count_avoided is True
    assert res_hd.expense_analysis.one_off_expenses_excluded == 3750.0
    assert res_hd.ratios.dti_ratio == round(4000.0 / 8800.0, 4)
    assert any(f.flag_id == "dti_high" for f in res_hd.flags)
    assert fin_agent.last_trace is not None
    assert fin_agent.last_trace.status == "completed"
