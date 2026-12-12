"""Shared inter-agent, RAG, ML risk, and orchestrator schemas for LendFlow AI."""
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, Field

from backend.agents.base import AgentExecutionTrace
from backend.models.financial import FinancialAnalysisResult
from backend.models.schemas import ExtractedApplicantSummary, ExtractionResponse


class UnderwritingRecommendation(str, Enum):
    """Allowed underwriting recommendations (always subject to human review)."""

    APPROVE = "Approve"
    REJECT = "Reject"
    REQUEST_ADDITIONAL_INFO = "Request Additional Information"


class LoanRequestContext(BaseModel):
    """Optional loan request parameters provided alongside uploaded application documents."""

    requested_loan_amount: Optional[float] = Field(default=None, gt=0.0)
    loan_purpose: Optional[str] = None
    term_months: Optional[int] = Field(default=None, ge=1, le=360)
    proposed_interest_rate_pct: Optional[float] = Field(default=None, ge=0.0, le=50.0)
    applicant_notes: Optional[str] = None


class PolicyClauseCitation(BaseModel):
    """Exact policy citation retrieved from ChromaDB (never LLM-invented)."""

    policy_doc_id: str
    policy_title: str
    section_id: str
    policy_version: str
    excerpt: str
    similarity_score: Optional[float] = Field(default=None, ge=0.0, le=1.0)


class PolicyCheckItem(BaseModel):
    """Compliance evaluation referencing retrieved policy IDs and sections."""

    rule_id: str
    policy_doc_id: str
    section_id: str
    policy_version: str
    status: Literal["compliant", "non_compliant", "needs_review", "insufficient_evidence"]
    explanation: str


class PolicyResearchResult(BaseModel):
    """Output of PolicyResearchAgent separating retrieved clauses from generated reasoning."""

    application_id: str
    queries_executed: List[str] = Field(default_factory=list)
    retrieved_clauses: List[PolicyClauseCitation] = Field(default_factory=list)
    compliance_assessments: List[PolicyCheckItem] = Field(default_factory=list)
    empty_retrieval: bool = False
    used_fallback: bool = False
    summary: str = ""


class MonteCarloSummary(BaseModel):
    """Reproducible cash-flow stress simulation summary."""

    seed: int = 42
    iterations: int = Field(ge=1)
    horizon_months: int = Field(ge=1)
    probability_of_negative_cash_flow: float = Field(ge=0.0, le=1.0)
    monthly_cash_flow_p10: float
    monthly_cash_flow_p50: float
    monthly_cash_flow_p90: float
    var_95: float
    skipped_reason: Optional[str] = None


class DemoMLRiskPrediction(BaseModel):
    """Explicitly labeled synthetic demonstration ML prediction (NOT real-world validated)."""

    is_demonstration_model: Literal[True] = True
    model_name: str
    model_disclaimer: str = (
        "SYNTHETIC DEMONSTRATION MODEL ONLY: trained on synthetic data; "
        "do not use as a validated real-world credit-risk prediction."
    )
    estimated_risk_probability: float = Field(ge=0.0, le=1.0)
    anomaly_detected: bool = False
    anomaly_score: Optional[float] = None
    feature_contributions: Dict[str, float] = Field(default_factory=dict)


class RiskIndicator(BaseModel):
    """Structured risk indicator explaining why an observed factor matters."""

    indicator_id: str
    severity: Literal["info", "low", "medium", "high"]
    title: str
    why_it_matters: str
    evidence: Dict[str, Any] = Field(default_factory=dict)
    source_documents: List[str] = Field(default_factory=list)


class RiskAssessmentResult(BaseModel):
    """Structured risk assessment output (replaces unsupported credit scores)."""

    application_id: str
    overall_risk_tier: Literal["low", "moderate", "elevated", "high", "insufficient_data"]
    risk_indicators: List[RiskIndicator] = Field(default_factory=list)
    monte_carlo: Optional[MonteCarloSummary] = None
    demo_ml_prediction: Optional[DemoMLRiskPrediction] = None
    explanation: str = ""
    used_fallback: bool = False


class UnderwritingDecisionOutput(BaseModel):
    """Final underwriting recommendation produced by UnderwritingDecisionAgent."""

    recommendation: UnderwritingRecommendation
    human_review_required: bool = True
    confidence: float = Field(ge=0.0, le=1.0)
    explanation: str
    decision_factors: List[str] = Field(default_factory=list)
    missing_information: List[str] = Field(default_factory=list)
    conflicting_evidence: List[str] = Field(default_factory=list)
    policy_citations: List[PolicyClauseCitation] = Field(default_factory=list)
    guardrails_triggered: List[str] = Field(default_factory=list)
    used_fallback: bool = False


class OrchestratorConfig(BaseModel):
    """Execution limits and retry bounds enforced by UnderwritingOrchestrator."""

    max_retries_per_agent: int = Field(default=1, ge=0, le=3)
    max_reassessment_passes: int = Field(default=1, ge=0, le=1)
    max_total_steps: int = Field(default=12, ge=1, le=25)
    max_tool_calls_per_run: int = Field(default=20, ge=1, le=50)
    sequential_execution: bool = True


class OrchestratorState(BaseModel):
    """Shared inter-agent state maintained across an underwriting run."""

    application_id: str
    correlation_id: str
    loan_request: Optional[LoanRequestContext] = None
    extraction: Optional[ExtractionResponse] = None
    financial_analysis: Optional[FinancialAnalysisResult] = None
    policy_research: Optional[PolicyResearchResult] = None
    risk_assessment: Optional[RiskAssessmentResult] = None
    reassessment_count: int = 0
    missing_information: List[str] = Field(default_factory=list)
    conflicting_evidence: List[str] = Field(default_factory=list)
    execution_trace: List[AgentExecutionTrace] = Field(default_factory=list)


class UnderwritingReport(BaseModel):
    """Complete end-to-end underwriting report returned by the orchestrator & API."""

    application_id: str
    correlation_id: str
    extracted_applicant: Optional[ExtractedApplicantSummary] = None
    document_intelligence: Optional[ExtractionResponse] = None
    financial_analysis: Optional[FinancialAnalysisResult] = None
    policy_research: Optional[PolicyResearchResult] = None
    risk_assessment: Optional[RiskAssessmentResult] = None
    decision: UnderwritingDecisionOutput
    execution_trace: List[AgentExecutionTrace] = Field(default_factory=list)
    total_latency_ms: float = Field(default=0.0, ge=0.0)
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
