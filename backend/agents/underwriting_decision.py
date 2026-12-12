"""Underwriting Decision Agent synthesizing all upstream agents with deterministic guardrails."""
import json
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from pydantic import BaseModel, Field

from backend.agents.base import TypedBaseAgent
from backend.agents.tools import ToolRegistry
from backend.config import Settings, get_settings
from backend.llm.provider import LLMProvider, get_llm_provider
from backend.models.financial import DebtEvidenceStatus, FinancialAnalysisResult
from backend.models.schemas import ExtractionResponse
from backend.models.underwriting import (
    LoanRequestContext,
    PolicyResearchResult,
    RiskAssessmentResult,
    UnderwritingDecisionOutput,
    UnderwritingRecommendation,
)


class UnderwritingDecisionInput(BaseModel):
    """Typed input bundling all four upstream agent outputs."""

    extraction: ExtractionResponse
    financial_analysis: FinancialAnalysisResult
    policy_research: PolicyResearchResult
    risk_assessment: RiskAssessmentResult
    loan_request: Optional[LoanRequestContext] = None
    use_llm: bool = True


class _LLMDecisionDraft(BaseModel):
    proposed_recommendation: UnderwritingRecommendation
    explanation: str
    decision_factors: List[str] = Field(default_factory=list)


class UnderwritingDecisionAgent(
    TypedBaseAgent[UnderwritingDecisionInput, UnderwritingDecisionOutput]
):
    """Synthesizes upstream agent findings into an auditable, human-reviewed recommendation."""

    name = "underwriting_decision_agent"
    prompt_path = Path(__file__).parent / "prompts" / "underwriting_decision.md"

    def __init__(
        self,
        settings: Optional[Settings] = None,
        llm_provider: Optional[LLMProvider] = None,
        tool_registry: Optional[ToolRegistry] = None,
    ):
        self.settings = settings or get_settings()
        super().__init__(
            llm_provider=llm_provider or get_llm_provider(self.settings),
            tool_registry=tool_registry,
        )

    def summarize_input(self, payload: UnderwritingDecisionInput) -> Dict[str, Any]:
        return {
            "application_id": payload.extraction.application_id,
            "risk_tier": payload.risk_assessment.overall_risk_tier,
            "policy_clauses": len(payload.policy_research.retrieved_clauses),
            "missing_inputs": list(payload.financial_analysis.normalized_data.missing_inputs),
        }

    def summarize_output(self, output: UnderwritingDecisionOutput) -> Dict[str, Any]:
        return {
            "recommendation": output.recommendation.value,
            "human_review_required": output.human_review_required,
            "confidence": output.confidence,
            "guardrails_triggered": list(output.guardrails_triggered),
            "used_fallback": output.used_fallback,
        }

    def summarize_reasoning(self, output: UnderwritingDecisionOutput) -> str:
        return (
            f"Recommended '{output.recommendation.value}' (confidence={output.confidence:.2f}, "
            f"human_review_required={output.human_review_required}, "
            f"guardrails={output.guardrails_triggered})."
        )

    @staticmethod
    def _evaluate_deterministic_guardrails(
        payload: UnderwritingDecisionInput,
    ) -> Tuple[
        UnderwritingRecommendation,
        float,
        List[str],
        List[str],
        List[str],
        List[str],
    ]:
        """Compute deterministic recommendation, missing info, conflicts, factors, and guardrails."""
        ext = payload.extraction
        fa = payload.financial_analysis
        pol = payload.policy_research
        risk = payload.risk_assessment

        missing_info: List[str] = list(
            dict.fromkeys(fa.normalized_data.missing_inputs + fa.ratios.missing_inputs)
        )
        conflicts: List[str] = list(
            dict.fromkeys(ext.warnings + fa.normalized_data.income.conflicts)
        )
        if fa.income_analysis.salary_matches_payslip is False:
            msg = (
                f"Payslip net_pay (${fa.income_analysis.monthly_net_income:,.2f}) does not match "
                f"bank salary credits (${fa.income_analysis.bank_salary_credits_total:,.2f})"
            )
            if msg not in conflicts:
                conflicts.append(msg)

        guardrails: List[str] = []
        factors: List[str] = []

        # Collect factual decision factors
        if fa.ratios.dti_ratio is not None:
            factors.append(
                f"DTI ratio={fa.ratios.dti_ratio:.2%} ({fa.ratios.dti_evidence_status.value})"
            )
        if fa.ratios.monthly_disposable_income is not None:
            factors.append(f"Monthly disposable income=${fa.ratios.monthly_disposable_income:,.2f}")
        if fa.ratios.cash_buffer_months is not None:
            factors.append(f"Cash buffer={fa.ratios.cash_buffer_months:.2f} month(s)")
        factors.append(f"Risk tier={risk.overall_risk_tier}")
        if risk.demo_ml_prediction is not None:
            factors.append(
                f"Advisory synthetic demo model probability="
                f"{risk.demo_ml_prediction.estimated_risk_probability:.2%} (non-decisive)"
            )

        # 1. Missing / incomplete evidence -> Request Additional Information (never auto-reject)
        core_missing = [
            m
            for m in missing_info
            if m in {"bank_statement", "payslip", "payslip_income_amounts", "monthly_debt_obligations"}
        ]
        if (
            core_missing
            or risk.overall_risk_tier == "insufficient_data"
            or fa.ratios.dti_evidence_status == DebtEvidenceStatus.INSUFFICIENT
            or ext.overall_confidence < 0.70
            or pol.empty_retrieval
        ):
            guardrails.append("insufficient_evidence_requires_additional_info")
            if pol.empty_retrieval and "policy_retrieval_empty" not in missing_info:
                missing_info.append("policy_retrieval_empty")
            return (
                UnderwritingRecommendation.REQUEST_ADDITIONAL_INFO,
                0.78,
                factors,
                missing_info,
                conflicts,
                guardrails,
            )

        # 2. Cross-document conflicts -> Request Additional Information (never auto-reject on conflict)
        if conflicts:
            guardrails.append("conflicting_evidence_requires_review")
            return (
                UnderwritingRecommendation.REQUEST_ADDITIONAL_INFO,
                0.76,
                factors,
                missing_info,
                conflicts,
                guardrails,
            )

        # 3. Clear affordability / policy violations on verified evidence -> Reject (with human review)
        non_compliant_policies = [
            c for c in pol.compliance_assessments if c.status == "non_compliant"
        ]
        if (
            (fa.ratios.dti_ratio is not None and fa.ratios.dti_ratio > 0.43)
            or (
                fa.ratios.monthly_disposable_income is not None
                and fa.ratios.monthly_disposable_income < 0
            )
            or len(non_compliant_policies) > 0
        ):
            guardrails.append("affordability_or_policy_threshold_breach")
            return (
                UnderwritingRecommendation.REJECT,
                0.88,
                factors,
                missing_info,
                conflicts,
                guardrails,
            )

        # 4. Partial debt evidence (e.g., unclassified debits alongside compliant/unknown DTI) -> Request Additional Info
        if fa.ratios.dti_evidence_status == DebtEvidenceStatus.PARTIAL:
            guardrails.append("partial_debt_evidence_requires_clarification")
            missing_info.append("itemized_debt_schedule_or_unclassified_debit_clarification")
            return (
                UnderwritingRecommendation.REQUEST_ADDITIONAL_INFO,
                0.76,
                factors,
                missing_info,
                conflicts,
                guardrails,
            )

        # 4. Caution band / tight cash-flow / stress risk -> Request Additional Information
        needs_review_policies = [
            c for c in pol.compliance_assessments if c.status in ("needs_review", "insufficient_evidence")
        ]
        mc_stress_high = (
            risk.monte_carlo is not None
            and risk.monte_carlo.skipped_reason is None
            and risk.monte_carlo.probability_of_negative_cash_flow >= 0.30
        )
        if (
            (fa.ratios.dti_ratio is not None and fa.ratios.dti_ratio > 0.36)
            or (fa.ratios.income_to_expense_ratio is not None and fa.ratios.income_to_expense_ratio < 1.15)
            or (fa.ratios.cash_buffer_months is not None and fa.ratios.cash_buffer_months < 1.0)
            or needs_review_policies
            or mc_stress_high
            or risk.overall_risk_tier in ("elevated", "high")
        ):
            guardrails.append("caution_band_or_stress_requires_compensating_info")
            return (
                UnderwritingRecommendation.REQUEST_ADDITIONAL_INFO,
                0.75,
                factors,
                missing_info,
                conflicts,
                guardrails,
            )

        # 5. All checks compliant and verified -> Approve (still subject to human review)
        return (
            UnderwritingRecommendation.APPROVE,
            0.90,
            factors,
            missing_info,
            conflicts,
            guardrails,
        )

    async def execute(self, payload: UnderwritingDecisionInput) -> UnderwritingDecisionOutput:
        """Combine deterministic guardrails with optional LLM explanation (never auto-bypassing human review)."""
        (
            det_rec,
            det_conf,
            factors,
            missing_info,
            conflicts,
            guardrails,
        ) = self._evaluate_deterministic_guardrails(payload)

        used_fallback = False
        final_rec = det_rec
        explanation = ""

        if payload.use_llm and self.llm_provider is not None:
            context = {
                "deterministic_recommendation": det_rec.value,
                "guardrails_triggered": guardrails,
                "decision_factors": factors,
                "missing_information": missing_info,
                "conflicting_evidence": conflicts,
                "policy_checks": [c.model_dump() for c in payload.policy_research.compliance_assessments],
                "risk_tier": payload.risk_assessment.overall_risk_tier,
                "risk_indicators": [
                    {"id": r.indicator_id, "severity": r.severity, "why": r.why_it_matters}
                    for r in payload.risk_assessment.risk_indicators
                ],
                "loan_request": payload.loan_request.model_dump() if payload.loan_request else None,
            }
            llm_draft, meta = await self.llm_provider.generate_structured(
                system_prompt=self.load_prompt(),
                user_prompt=f"Underwriting Synthesis Context:\n{json.dumps(context, indent=2)}",
                schema=_LLMDecisionDraft,
            )
            self.record_llm_usage(meta)

            if llm_draft is not None:
                if llm_draft.proposed_recommendation != det_rec:
                    guardrails.append(
                        f"deterministic_guardrail_overrode_llm_{llm_draft.proposed_recommendation.value}"
                    )
                    final_rec = det_rec
                explanation = llm_draft.explanation.strip()
                for f in llm_draft.decision_factors:
                    if f and f not in factors:
                        factors.append(f)
            else:
                used_fallback = True

        if not explanation:
            if final_rec == UnderwritingRecommendation.APPROVE:
                explanation = (
                    "All core documents are verified and consistent, financial ratios meet demonstration "
                    "policy thresholds, and cash-flow stress risk is low. Subject to final human review."
                )
            elif final_rec == UnderwritingRecommendation.REJECT:
                explanation = (
                    "Verified financial evidence breaches maximum DTI or cash-flow affordability thresholds "
                    "under demonstration policy rules. Flagged for mandatory human underwriter review."
                )
            else:
                parts: List[str] = []
                if missing_info:
                    parts.append(f"missing/incomplete information ({', '.join(missing_info)})")
                if conflicts:
                    parts.append(f"cross-document discrepancies ({len(conflicts)} conflict(s))")
                if not parts:
                    parts.append("caution-band financial or stress indicators")
                explanation = (
                    "Requesting additional information before a final credit decision due to "
                    + " and ".join(parts)
                    + ". Human underwriter review required."
                )

        return UnderwritingDecisionOutput(
            recommendation=final_rec,
            human_review_required=True,
            confidence=det_conf,
            explanation=explanation,
            decision_factors=factors,
            missing_information=missing_info,
            conflicting_evidence=conflicts,
            policy_citations=list(payload.policy_research.retrieved_clauses),
            guardrails_triggered=guardrails,
            used_fallback=used_fallback,
        )
