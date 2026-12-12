"""Risk Assessment Agent combining deterministic risk indicators, Monte Carlo stress, and synthetic demo ML scoring."""
import json
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

from pydantic import BaseModel, Field

from backend.agents.base import TypedBaseAgent
from backend.agents.tools import AgentTool, ToolRegistry
from backend.config import Settings, get_settings
from backend.llm.provider import LLMProvider, get_llm_provider
from backend.models.financial import DebtEvidenceStatus, FinancialAnalysisResult, RiskFeatureSet
from backend.models.underwriting import (
    DemoMLRiskPrediction,
    LoanRequestContext,
    MonteCarloSummary,
    RiskAssessmentResult,
    RiskIndicator,
)
from backend.risk.scoring import score_risk_features_demo
from backend.risk.simulation import run_cash_flow_monte_carlo


class MonteCarloToolArgs(BaseModel):
    """Validated parameters for run_monte_carlo tool."""

    monthly_net_income: Optional[float] = None
    monthly_recurring_expenses: Optional[float] = None
    seed: int = 42
    iterations: int = Field(default=1000, ge=1, le=10000)
    horizon_months: int = Field(default=12, ge=1, le=60)
    correlation_matrix: Optional[List[List[float]]] = None


class DemoScoringToolArgs(BaseModel):
    """Validated parameters for run_demo_risk_model tool."""

    features: RiskFeatureSet


class RiskAssessmentInput(BaseModel):
    """Typed input for RiskAssessmentAgent."""

    financial_analysis: FinancialAnalysisResult
    loan_request: Optional[LoanRequestContext] = None
    monte_carlo_seed: int = 42
    monte_carlo_iterations: int = Field(default=1000, ge=1, le=10000)
    correlation_matrix: Optional[Sequence[Sequence[float]]] = None
    use_llm: bool = True


class _LLMRiskExplanation(BaseModel):
    explanation: str


def register_risk_tools(registry: ToolRegistry) -> None:
    """Register Monte Carlo and synthetic demo scoring tools for RiskAssessmentAgent."""

    def _mc_handler(args: MonteCarloToolArgs) -> MonteCarloSummary:
        return run_cash_flow_monte_carlo(
            monthly_net_income=args.monthly_net_income,
            monthly_recurring_expenses=args.monthly_recurring_expenses,
            seed=args.seed,
            iterations=args.iterations,
            horizon_months=args.horizon_months,
            correlation_matrix=args.correlation_matrix,
        )

    def _score_handler(args: DemoScoringToolArgs) -> Optional[DemoMLRiskPrediction]:
        return score_risk_features_demo(args.features)

    registry.register(
        AgentTool(
            name="run_monte_carlo",
            description="Run seeded Monte Carlo cash-flow stress simulation.",
            allowed_agents={"risk_assessment_agent"},
            parameters_schema=MonteCarloToolArgs,
            handler=_mc_handler,
            max_calls_per_run=2,
        )
    )
    registry.register(
        AgentTool(
            name="run_demo_risk_model",
            description="Run synthetic demonstration scikit-learn risk & anomaly scorer.",
            allowed_agents={"risk_assessment_agent"},
            parameters_schema=DemoScoringToolArgs,
            handler=_score_handler,
            max_calls_per_run=2,
        )
    )


class RiskAssessmentAgent(TypedBaseAgent[RiskAssessmentInput, RiskAssessmentResult]):
    """Evaluates financial risk indicators, seeded Monte Carlo stress, and synthetic demo ML signals."""

    name = "risk_assessment_agent"
    prompt_path = Path(__file__).parent / "prompts" / "risk_assessment.md"

    def __init__(
        self,
        settings: Optional[Settings] = None,
        llm_provider: Optional[LLMProvider] = None,
        tool_registry: Optional[ToolRegistry] = None,
    ):
        self.settings = settings or get_settings()
        if tool_registry is None:
            tool_registry = ToolRegistry(max_total_calls_per_run=10)
            register_risk_tools(tool_registry)
        super().__init__(
            llm_provider=llm_provider or get_llm_provider(self.settings),
            tool_registry=tool_registry,
        )

    def summarize_input(self, payload: RiskAssessmentInput) -> Dict[str, Any]:
        return {
            "application_id": payload.financial_analysis.application_id,
            "dti_ratio": payload.financial_analysis.ratios.dti_ratio,
            "monte_carlo_seed": payload.monte_carlo_seed,
        }

    def summarize_output(self, output: RiskAssessmentResult) -> Dict[str, Any]:
        return {
            "overall_risk_tier": output.overall_risk_tier,
            "indicator_count": len(output.risk_indicators),
            "mc_prob_negative_cf": (
                output.monte_carlo.probability_of_negative_cash_flow
                if output.monte_carlo
                else None
            ),
            "demo_ml_prob": (
                output.demo_ml_prediction.estimated_risk_probability
                if output.demo_ml_prediction
                else None
            ),
            "used_fallback": output.used_fallback,
        }

    def summarize_reasoning(self, output: RiskAssessmentResult) -> str:
        return (
            f"Risk tier={output.overall_risk_tier}; {len(output.risk_indicators)} indicator(s); "
            f"demo_ml_included={output.demo_ml_prediction is not None}."
        )

    @staticmethod
    def _build_indicators_and_tier(
        fa: FinancialAnalysisResult,
        mc: Optional[MonteCarloSummary],
        demo_ml: Optional[DemoMLRiskPrediction],
    ) -> tuple[List[RiskIndicator], str]:
        indicators: List[RiskIndicator] = []
        source_docs = sorted(
            {doc for flag in fa.flags for doc in flag.source_documents}
        )

        # Carry over structured financial flags with explicit "why_it_matters" context
        for flag in fa.flags:
            indicators.append(
                RiskIndicator(
                    indicator_id=flag.flag_id,
                    severity=flag.severity,
                    title=flag.title,
                    why_it_matters=flag.reason,
                    evidence=dict(flag.evidence),
                    source_documents=list(flag.source_documents),
                )
            )

        if mc is not None and mc.skipped_reason is None:
            if mc.probability_of_negative_cash_flow >= 0.30:
                indicators.append(
                    RiskIndicator(
                        indicator_id="monte_carlo_cash_flow_stress",
                        severity="high" if mc.probability_of_negative_cash_flow >= 0.50 else "medium",
                        title="Elevated Cash-Flow Deficit Risk Under Stress",
                        why_it_matters=(
                            f"Seeded Monte Carlo simulation (seed={mc.seed}) projects a "
                            f"{mc.probability_of_negative_cash_flow:.1%} probability of negative monthly "
                            f"cash flow (p10=${mc.monthly_cash_flow_p10:,.2f}), signaling vulnerability "
                            "to income dips or expense shocks."
                        ),
                        evidence=mc.model_dump(),
                        source_documents=source_docs,
                    )
                )

        if demo_ml is not None and demo_ml.anomaly_detected:
            indicators.append(
                RiskIndicator(
                    indicator_id="demo_isolation_forest_anomaly",
                    severity="medium",
                    title="Outlier Feature Pattern (Synthetic Demo Model)",
                    why_it_matters=(
                        "The synthetic demonstration IsolationForest flagged this feature profile as "
                        "atypical relative to the synthetic baseline; treat as an advisory review cue only."
                    ),
                    evidence={
                        "is_demonstration_model": True,
                        "anomaly_score": demo_ml.anomaly_score,
                    },
                    source_documents=source_docs,
                )
            )

        # Deterministic risk tier (never based on fabricated credit score)
        if fa.ratios.dti_evidence_status == DebtEvidenceStatus.INSUFFICIENT and (
            fa.income_analysis.monthly_net_income is None
            or fa.expense_analysis.monthly_recurring_expenses is None
        ):
            tier = "insufficient_data"
        elif (
            (fa.ratios.dti_ratio is not None and fa.ratios.dti_ratio > 0.43)
            or (fa.ratios.monthly_disposable_income is not None and fa.ratios.monthly_disposable_income < 0)
            or (mc is not None and mc.skipped_reason is None and mc.probability_of_negative_cash_flow >= 0.50)
        ):
            tier = "high"
        elif any(i.severity == "high" for i in indicators):
            tier = "elevated"
        elif any(i.severity == "medium" for i in indicators):
            tier = "moderate"
        else:
            tier = "low"

        return indicators, tier

    async def execute(self, payload: RiskAssessmentInput) -> RiskAssessmentResult:
        """Run Monte Carlo & synthetic demo scoring via ToolRegistry, then explain risk indicators."""
        fa = payload.financial_analysis

        mc_args: Dict[str, Any] = {
            "monthly_net_income": fa.income_analysis.monthly_net_income,
            "monthly_recurring_expenses": fa.expense_analysis.monthly_recurring_expenses,
            "seed": payload.monte_carlo_seed,
            "iterations": payload.monte_carlo_iterations,
            "horizon_months": 12,
        }
        if payload.correlation_matrix is not None:
            mc_args["correlation_matrix"] = [list(row) for row in payload.correlation_matrix]

        mc_summary: MonteCarloSummary = await self.call_tool("run_monte_carlo", mc_args)
        demo_ml: Optional[DemoMLRiskPrediction] = await self.call_tool(
            "run_demo_risk_model", {"features": fa.risk_features.model_dump()}
        )

        indicators, tier = self._build_indicators_and_tier(fa, mc_summary, demo_ml)
        used_fallback = False
        explanation = ""

        if payload.use_llm and self.llm_provider is not None:
            summary_payload = {
                "overall_risk_tier": tier,
                "indicators": [
                    {"id": i.indicator_id, "severity": i.severity, "why": i.why_it_matters}
                    for i in indicators
                ],
                "monte_carlo": mc_summary.model_dump(),
                "demo_ml": demo_ml.model_dump() if demo_ml else None,
            }
            llm_out, meta = await self.llm_provider.generate_structured(
                system_prompt=self.load_prompt(),
                user_prompt=f"Risk Metrics & Indicators:\n{json.dumps(summary_payload, indent=2)}",
                schema=_LLMRiskExplanation,
            )
            self.record_llm_usage(meta)
            if llm_out is not None and llm_out.explanation.strip():
                explanation = llm_out.explanation.strip()
            else:
                used_fallback = True

        if not explanation:
            if tier == "insufficient_data":
                explanation = (
                    "Insufficient verified financial data to complete full risk modeling; "
                    "additional documents are needed."
                )
            elif indicators:
                titles = "; ".join(i.title for i in indicators[:4])
                explanation = (
                    f"Assessed overall risk tier as '{tier}' based on {len(indicators)} indicator(s): "
                    f"{titles}."
                )
            else:
                explanation = (
                    "Assessed overall risk tier as 'low': verified income, confirmed zero/low debt, "
                    "positive disposable income, and stable stress simulation."
                )
            if demo_ml is not None:
                explanation += (
                    f" Advisory synthetic demo model risk probability={demo_ml.estimated_risk_probability:.2%} "
                    "(for demonstration only)."
                )

        return RiskAssessmentResult(
            application_id=fa.application_id,
            overall_risk_tier=tier,  # type: ignore[arg-type]
            risk_indicators=indicators,
            monte_carlo=mc_summary,
            demo_ml_prediction=demo_ml,
            explanation=explanation,
            used_fallback=used_fallback,
        )
