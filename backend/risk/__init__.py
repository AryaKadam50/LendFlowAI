"""Phase 2 deterministic financial normalization, cash-flow analysis, ratios, and risk features."""
from backend.risk.cashflow import analyze_cash_flow
from backend.risk.features import build_risk_features_and_flags
from backend.risk.normalizer import normalize_extraction_response
from backend.risk.ratios import compute_financial_ratios

__all__ = [
    "analyze_cash_flow",
    "build_risk_features_and_flags",
    "compute_financial_ratios",
    "normalize_extraction_response",
]
