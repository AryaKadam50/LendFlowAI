"""Phase 2 Financial Analysis Agent consuming Phase 1 ExtractionResponse."""
from pathlib import Path

from pydantic import BaseModel

from backend.agents.base import TypedBaseAgent
from backend.models.financial import FinancialAnalysisResult
from backend.models.schemas import ExtractionResponse
from backend.risk.cashflow import analyze_cash_flow
from backend.risk.features import build_risk_features_and_flags
from backend.risk.normalizer import normalize_extraction_response
from backend.risk.ratios import compute_financial_ratios


class FinancialAnalysisInput(BaseModel):
    """Typed input wrapping Phase 1 extraction results."""

    extraction: ExtractionResponse


class FinancialAnalysisAgent(TypedBaseAgent[FinancialAnalysisInput, FinancialAnalysisResult]):
    """Deterministic Phase 2 agent: normalizes financials, categorizes cash flows, computes ratios & features."""

    name = "financial_analysis_agent"
    prompt_path = Path(__file__).parent / "prompts" / "financial_analysis.md"

    def __init__(self, llm_provider=None, tool_registry=None):
        super().__init__(llm_provider=llm_provider, tool_registry=tool_registry)

    def summarize_input(self, payload: FinancialAnalysisInput) -> dict:
        return {
            "application_id": payload.extraction.application_id,
            "document_count": payload.extraction.document_count,
        }

    def summarize_output(self, output: FinancialAnalysisResult) -> dict:
        return {
            "status": output.status,
            "requires_human_review": output.requires_human_review,
            "dti_ratio": output.ratios.dti_ratio,
            "dti_evidence_status": output.ratios.dti_evidence_status.value,
            "flag_count": len(output.flags),
        }

    def summarize_reasoning(self, output: FinancialAnalysisResult) -> str:
        return (
            f"Normalized financial records; dti_ratio={output.ratios.dti_ratio}, "
            f"evidence={output.ratios.dti_evidence_status.value}, flags={len(output.flags)}."
        )

    async def execute(self, payload: FinancialAnalysisInput) -> FinancialAnalysisResult:
        """Run normalization, income/expense/liability analysis, ratios, and risk feature engineering."""
        extraction = payload.extraction
        normalized, bank_docs = normalize_extraction_response(extraction)
        income_analysis, expense_analysis = analyze_cash_flow(normalized, bank_docs)
        ratios = compute_financial_ratios(normalized, income_analysis, expense_analysis)
        risk_features, flags = build_risk_features_and_flags(
            extraction=extraction,
            normalized=normalized,
            income=income_analysis,
            expenses=expense_analysis,
            ratios=ratios,
        )

        requires_review = (
            extraction.needs_human_review
            or any(flag.requires_human_review for flag in flags)
        )

        return FinancialAnalysisResult(
            application_id=extraction.application_id,
            correlation_id=extraction.correlation_id,
            status="needs_review" if requires_review else "analyzed",
            requires_human_review=requires_review,
            normalized_data=normalized,
            income_analysis=income_analysis,
            expense_analysis=expense_analysis,
            ratios=ratios,
            risk_features=risk_features,
            flags=flags,
            upstream_intake_warnings=list(extraction.warnings),
        )
