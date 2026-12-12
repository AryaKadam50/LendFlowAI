"""Unit tests for Phase B reproducible Monte Carlo simulation and synthetic demo sklearn scoring."""
import numpy as np
import pytest

from backend.models.financial import RiskFeatureSet
from backend.risk.scoring import score_risk_features_demo
from backend.risk.simulation import run_cash_flow_monte_carlo


def test_monte_carlo_reproducible_and_handles_correlation_matrix():
    corr = [[1.0, -0.4], [-0.4, 1.0]]
    res_a = run_cash_flow_monte_carlo(
        monthly_net_income=6630.0,
        monthly_recurring_expenses=3180.0,
        seed=42,
        iterations=500,
        correlation_matrix=corr,
    )
    res_b = run_cash_flow_monte_carlo(
        monthly_net_income=6630.0,
        monthly_recurring_expenses=3180.0,
        seed=42,
        iterations=500,
        correlation_matrix=np.array(corr),
    )
    assert res_a == res_b
    assert res_a.skipped_reason is None
    assert res_a.monthly_cash_flow_p10 <= res_a.monthly_cash_flow_p50 <= res_a.monthly_cash_flow_p90


def test_monte_carlo_zero_income_zero_expenses_and_missing_inputs():
    zero_inc = run_cash_flow_monte_carlo(
        monthly_net_income=0.0,
        monthly_recurring_expenses=1500.0,
        seed=7,
        iterations=200,
    )
    assert zero_inc.probability_of_negative_cash_flow == 1.0
    assert zero_inc.monthly_cash_flow_p50 < 0.0

    zero_exp = run_cash_flow_monte_carlo(
        monthly_net_income=5000.0,
        monthly_recurring_expenses=0.0,
        seed=7,
        iterations=200,
    )
    assert zero_exp.probability_of_negative_cash_flow == 0.0
    assert zero_exp.monthly_cash_flow_p50 > 0.0

    both_zero = run_cash_flow_monte_carlo(0.0, 0.0, seed=7, iterations=100)
    assert both_zero.probability_of_negative_cash_flow == 0.0
    assert both_zero.monthly_cash_flow_p50 == 0.0

    missing = run_cash_flow_monte_carlo(None, 2000.0, seed=7, iterations=100)
    assert missing.skipped_reason is not None
    assert missing.monthly_cash_flow_p50 == 0.0


@pytest.mark.parametrize(
    "bad_corr",
    [
        [[1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]],  # wrong shape
        [[1.0, 0.5], [0.2, 1.0]],  # asymmetric
        [[0.5, 0.0], [0.0, 1.0]],  # diagonal != 1
        [[1.0, 1.5], [1.5, 1.0]],  # not PSD
        [[1.0, float("nan")], [float("nan"), 1.0]],  # NaN
    ],
)
def test_monte_carlo_rejects_invalid_correlation_matrices(bad_corr):
    with pytest.raises(ValueError, match="Invalid correlation matrix"):
        run_cash_flow_monte_carlo(5000.0, 3000.0, correlation_matrix=bad_corr)


def test_demo_sklearn_scorer_labels_and_directionality():
    low_risk = RiskFeatureSet(
        monthly_gross_income=8500.0,
        monthly_net_income=6630.0,
        monthly_recurring_expenses=3180.0,
        monthly_debt_obligations=0.0,
        dti_ratio=0.0,
        expense_burden_ratio=0.4796,
        cash_buffer_months=5.55,
        income_consistency_score=1.0,
        income_stability_score=0.85,
        discrepancy_flag_count=0,
    )
    high_risk = RiskFeatureSet(
        monthly_gross_income=5000.0,
        monthly_net_income=4000.0,
        monthly_recurring_expenses=4500.0,
        monthly_debt_obligations=2750.0,
        dti_ratio=0.55,
        expense_burden_ratio=1.125,
        cash_buffer_months=0.2,
        income_consistency_score=0.55,
        income_stability_score=0.45,
        discrepancy_flag_count=2,
    )

    pred_low = score_risk_features_demo(low_risk)
    pred_high = score_risk_features_demo(high_risk)
    assert pred_low is not None and pred_high is not None
    assert pred_low.is_demonstration_model is True
    assert "SYNTHETIC DEMONSTRATION MODEL" in pred_low.model_disclaimer
    assert pred_high.estimated_risk_probability > pred_low.estimated_risk_probability
    assert set(pred_low.feature_contributions.keys()) == {
        "dti_ratio",
        "expense_burden_ratio",
        "cash_buffer_months",
        "income_consistency_score",
        "income_stability_score",
        "discrepancy_flag_count",
    }

    empty_pred = score_risk_features_demo(RiskFeatureSet())
    assert empty_pred is None
