"""Reproducible Monte Carlo cash-flow stress simulation adapted from enhancements/advanced_financial_models.py."""
from typing import Optional, Sequence

import numpy as np

from backend.models.underwriting import MonteCarloSummary


def _validate_correlation_matrix(correlation_matrix: Optional[Sequence[Sequence[float]]]) -> np.ndarray:
    """Validate a 2x2 correlation matrix or return identity when omitted."""
    if correlation_matrix is None:
        return np.eye(2, dtype=float)

    corr = np.asarray(correlation_matrix, dtype=float)
    if corr.shape != (2, 2):
        raise ValueError(f"Invalid correlation matrix shape {corr.shape}; expected (2, 2)")
    if not np.all(np.isfinite(corr)):
        raise ValueError("Invalid correlation matrix: contains NaN or infinite values")
    if not np.allclose(corr, corr.T, atol=1e-6):
        raise ValueError("Invalid correlation matrix: matrix must be symmetric")
    if not np.allclose(np.diag(corr), 1.0, atol=1e-6):
        raise ValueError("Invalid correlation matrix: diagonal entries must equal 1.0")
    eigvals = np.linalg.eigvalsh(corr)
    if np.min(eigvals) < -1e-8:
        raise ValueError("Invalid correlation matrix: matrix is not positive semi-definite")
    return corr


def run_cash_flow_monte_carlo(
    monthly_net_income: Optional[float],
    monthly_recurring_expenses: Optional[float],
    income_volatility: float = 0.15,
    expense_volatility: float = 0.10,
    horizon_months: int = 12,
    iterations: int = 1000,
    seed: int = 42,
    correlation_matrix: Optional[Sequence[Sequence[float]]] = None,
) -> MonteCarloSummary:
    """Simulate monthly net cash flow under correlated income and expense shocks."""
    corr = _validate_correlation_matrix(correlation_matrix)

    if monthly_net_income is None or monthly_recurring_expenses is None:
        return MonteCarloSummary(
            seed=seed,
            iterations=iterations,
            horizon_months=horizon_months,
            probability_of_negative_cash_flow=0.0,
            monthly_cash_flow_p10=0.0,
            monthly_cash_flow_p50=0.0,
            monthly_cash_flow_p90=0.0,
            var_95=0.0,
            skipped_reason="Missing monthly_net_income or monthly_recurring_expenses; simulation skipped",
        )

    if monthly_net_income < 0 or monthly_recurring_expenses < 0:
        raise ValueError("monthly_net_income and monthly_recurring_expenses must be non-negative")
    if income_volatility < 0 or expense_volatility < 0:
        raise ValueError("Volatility parameters must be non-negative")
    if iterations < 1 or horizon_months < 1:
        raise ValueError("iterations and horizon_months must be >= 1")

    rng = np.random.default_rng(seed)
    cov = corr  # unit variance shocks scaled below by vol parameters

    # Shape: (iterations, horizon_months, 2)
    shocks = rng.multivariate_normal(mean=[0.0, 0.0], cov=cov, size=(iterations, horizon_months))

    # Floor simulated income and expenses at 0.0 (avoid negative sales/expenses)
    sim_income = np.maximum(0.0, monthly_net_income * (1.0 + shocks[:, :, 0] * income_volatility))
    sim_expenses = np.maximum(
        0.0, monthly_recurring_expenses * (1.0 + shocks[:, :, 1] * expense_volatility)
    )
    monthly_net_cf = sim_income - sim_expenses

    prob_negative = float(np.mean(monthly_net_cf < 0.0))
    p10, p50, p90 = np.percentile(monthly_net_cf, [10.0, 50.0, 90.0])
    horizon_total_cf = np.sum(monthly_net_cf, axis=1)
    var_95 = float(np.percentile(horizon_total_cf, 5.0))

    return MonteCarloSummary(
        seed=seed,
        iterations=iterations,
        horizon_months=horizon_months,
        probability_of_negative_cash_flow=round(prob_negative, 4),
        monthly_cash_flow_p10=round(float(p10), 2),
        monthly_cash_flow_p50=round(float(p50), 2),
        monthly_cash_flow_p90=round(float(p90), 2),
        var_95=round(var_95, 2),
        skipped_reason=None,
    )
