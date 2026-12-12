"""Unit test verifying the synthetic evaluation script runs cleanly and enforces guardrails."""
import pytest

from scripts.evaluate_underwriting import run_evaluation


@pytest.mark.asyncio
async def test_synthetic_evaluation_suite_runs_cleanly():
    summary = await run_evaluation(seed=42, use_llm=False)
    assert summary["synthetic_only"] is True
    assert summary["evaluation_mode"] == "deterministic_and_mocked_fallback"
    assert summary["policy_chunks_indexed"] == 6

    agg = summary["aggregate"]
    assert agg["scenarios_evaluated"] == 5
    assert agg["expected_outcome_matches"] == 5
    assert agg["decision_consistency_rate"] == 1.0
    assert agg["human_review_always_enforced"] is True
    assert agg["all_agent_runs_succeeded"] is True
    assert agg["policy_retrieval_non_empty_all"] is True
    assert agg["synthetic_field_match_rate"] == 1.0
    assert agg["peak_process_rss_mb"] > 0.0
