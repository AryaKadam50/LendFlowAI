"""Central UnderwritingOrchestrator coordinating specialized agents sequentially."""
import time
import uuid
from datetime import datetime, timezone
from typing import Any, Callable, List, Optional, Tuple

import structlog

from backend.agents.base import AgentExecutionTrace, TypedBaseAgent
from backend.agents.financial_analysis import FinancialAnalysisAgent, FinancialAnalysisInput
from backend.agents.intake_ocr import IntakeOCRAgent, IntakeOCRInput
from backend.agents.policy_research import (
    PolicyResearchAgent,
    PolicyResearchInput,
    register_policy_tools,
)
from backend.agents.risk_assessment import (
    RiskAssessmentAgent,
    RiskAssessmentInput,
    register_risk_tools,
)
from backend.agents.tools import ToolRegistry
from backend.agents.underwriting_decision import (
    UnderwritingDecisionAgent,
    UnderwritingDecisionInput,
)
from backend.config import Settings, get_settings
from backend.llm.provider import LLMProvider, get_llm_provider
from backend.models.underwriting import (
    LoanRequestContext,
    OrchestratorConfig,
    OrchestratorState,
    PolicyResearchResult,
    RiskAssessmentResult,
    UnderwritingReport,
)
from backend.rag.store import PolicyVectorStore

logger = structlog.get_logger(__name__)


class UnderwritingOrchestrator:
    """Sequential multi-agent orchestrator with controlled tools, retries, and bounded reassessment."""

    def __init__(
        self,
        settings: Optional[Settings] = None,
        config: Optional[OrchestratorConfig] = None,
        llm_provider: Optional[LLMProvider] = None,
        vector_store: Optional[PolicyVectorStore] = None,
        intake_agent: Optional[IntakeOCRAgent] = None,
        financial_agent: Optional[FinancialAnalysisAgent] = None,
        policy_agent: Optional[PolicyResearchAgent] = None,
        risk_agent: Optional[RiskAssessmentAgent] = None,
        decision_agent: Optional[UnderwritingDecisionAgent] = None,
    ):
        self.settings = settings or get_settings()
        self.config = config or OrchestratorConfig()
        self.llm_provider = llm_provider or get_llm_provider(self.settings)
        self.vector_store = vector_store or PolicyVectorStore(
            persist_dir=self.settings.chroma_persist_dir,
            corpus_dir=self.settings.policy_corpus_dir,
        )

        self.tool_registry = ToolRegistry(
            max_total_calls_per_run=self.config.max_tool_calls_per_run
        )
        register_policy_tools(self.tool_registry, self.vector_store)
        register_risk_tools(self.tool_registry)

        self.intake_agent = intake_agent or IntakeOCRAgent(
            settings=self.settings,
            llm_provider=self.llm_provider,
            tool_registry=self.tool_registry,
        )
        self.financial_agent = financial_agent or FinancialAnalysisAgent(
            llm_provider=self.llm_provider,
            tool_registry=self.tool_registry,
        )
        self.policy_agent = policy_agent or PolicyResearchAgent(
            settings=self.settings,
            vector_store=self.vector_store,
            llm_provider=self.llm_provider,
            tool_registry=self.tool_registry,
        )
        self.risk_agent = risk_agent or RiskAssessmentAgent(
            settings=self.settings,
            llm_provider=self.llm_provider,
            tool_registry=self.tool_registry,
        )
        self.decision_agent = decision_agent or UnderwritingDecisionAgent(
            settings=self.settings,
            llm_provider=self.llm_provider,
            tool_registry=self.tool_registry,
        )

    async def _run_with_retries(
        self,
        agent: TypedBaseAgent[Any, Any],
        payload_factory: Callable[[], Any],
        state: OrchestratorState,
        step_counter: List[int],
    ) -> Tuple[Optional[Any], Optional[str]]:
        """Run an agent with bounded retries and record all attempt traces in state."""
        last_error: Optional[str] = None
        for attempt in range(self.config.max_retries_per_agent + 1):
            if step_counter[0] >= self.config.max_total_steps:
                err = f"Orchestrator max_total_steps ({self.config.max_total_steps}) reached"
                return None, err
            step_idx = step_counter[0]
            step_counter[0] += 1
            try:
                result = await agent.run(payload_factory(), step_index=step_idx)
                if agent.last_trace is not None:
                    state.execution_trace.append(agent.last_trace)
                return result, None
            except Exception as exc:
                last_error = f"{type(exc).__name__}: {exc}"
                if agent.last_trace is not None:
                    state.execution_trace.append(agent.last_trace)
                else:
                    now = datetime.now(timezone.utc)
                    state.execution_trace.append(
                        AgentExecutionTrace(
                            agent_name=agent.name,
                            step_index=step_idx,
                            started_at=now,
                            completed_at=now,
                            latency_ms=0.0,
                            status="failed",
                            error=last_error,
                            errors=[last_error],
                        )
                    )
                logger.warning(
                    "Orchestrator agent attempt failed",
                    agent=agent.name,
                    attempt=attempt + 1,
                    error=last_error,
                )
        return None, last_error

    @staticmethod
    def _derive_policy_queries(state: OrchestratorState) -> List[str]:
        """Conditional routing helper deriving targeted policy queries from financial findings."""
        extra: List[str] = []
        if state.financial_analysis is None:
            return extra
        flag_ids = {f.flag_id for f in state.financial_analysis.flags}
        if "dti_high" in flag_ids or "dti_elevated" in flag_ids:
            extra.append("compensating factors DTI above 36% 43% underwriter review")
        if "high_irregular_credit_share" in flag_ids:
            extra.append("non-salary inflows refunds internal transfers excluded earned income")
        if "salary_credit_discrepancy" in flag_ids or "upstream_document_discrepancies" in flag_ids:
            extra.append("identity address salary credit consistency reconcile 5%")
        return extra

    @staticmethod
    def _needs_reassessment(state: OrchestratorState) -> Optional[str]:
        """Determine whether Risk Assessment surfaced a trigger warranting one policy reassessment."""
        if state.risk_assessment is None or state.policy_research is None:
            return None
        cited_sections = {
            (c.policy_doc_id, c.section_id) for c in state.policy_research.retrieved_clauses
        }
        indicator_ids = {i.indicator_id for i in state.risk_assessment.risk_indicators}
        if (
            "monte_carlo_cash_flow_stress" in indicator_ids
            or "demo_isolation_forest_anomaly" in indicator_ids
        ) and ("POL-RISK-2026", "4.2") not in cited_sections:
            return "cash-flow stress simulation negative cash flow anomaly escalation"
        if state.policy_research.empty_retrieval:
            return "lending policy eligibility documentation requirements"
        return None

    async def run(
        self,
        file_paths: List[str],
        application_id: Optional[str] = None,
        correlation_id: Optional[str] = None,
        loan_request: Optional[LoanRequestContext] = None,
        use_llm: bool = True,
        monte_carlo_seed: int = 42,
    ) -> UnderwritingReport:
        """Execute the collaborative sequential multi-agent underwriting workflow."""
        t0 = time.perf_counter()
        self.tool_registry.reset_run_counters()

        app_id = application_id or f"uw_{uuid.uuid4().hex[:10]}"
        corr_id = correlation_id or str(uuid.uuid4())
        state = OrchestratorState(
            application_id=app_id,
            correlation_id=corr_id,
            loan_request=loan_request,
        )
        step_counter = [0]

        # 1. Document Intelligence Agent (critical first step)
        extraction, ext_err = await self._run_with_retries(
            self.intake_agent,
            lambda: IntakeOCRInput(
                application_id=app_id,
                correlation_id=corr_id,
                file_paths=file_paths,
                use_llm=use_llm,
            ),
            state,
            step_counter,
        )
        if extraction is None:
            raise RuntimeError(f"Document Intelligence Agent failed: {ext_err}")
        state.extraction = extraction

        # 2. Financial Analysis Agent
        fa, fa_err = await self._run_with_retries(
            self.financial_agent,
            lambda: FinancialAnalysisInput(extraction=state.extraction),  # type: ignore[arg-type]
            state,
            step_counter,
        )
        if fa is None:
            raise RuntimeError(f"Financial Analysis Agent failed: {fa_err}")
        state.financial_analysis = fa
        state.missing_information = list(
            dict.fromkeys(fa.normalized_data.missing_inputs + fa.ratios.missing_inputs)
        )
        state.conflicting_evidence = list(
            dict.fromkeys(extraction.warnings + fa.normalized_data.income.conflicts)
        )

        # 3. Policy Research Agent (conditional queries derived from financial findings)
        initial_queries = self._derive_policy_queries(state)
        pol, pol_err = await self._run_with_retries(
            self.policy_agent,
            lambda: PolicyResearchInput(
                financial_analysis=state.financial_analysis,  # type: ignore[arg-type]
                loan_request=loan_request,
                additional_queries=initial_queries,
                use_llm=use_llm,
            ),
            state,
            step_counter,
        )
        if pol is None:
            pol = PolicyResearchResult(
                application_id=app_id,
                queries_executed=initial_queries,
                empty_retrieval=True,
                used_fallback=True,
                summary=f"Policy Research Agent failed after retries ({pol_err}); routed for manual policy review.",
            )
        state.policy_research = pol

        # 4. Risk Assessment Agent
        risk, risk_err = await self._run_with_retries(
            self.risk_agent,
            lambda: RiskAssessmentInput(
                financial_analysis=state.financial_analysis,  # type: ignore[arg-type]
                loan_request=loan_request,
                monte_carlo_seed=monte_carlo_seed,
                use_llm=use_llm,
            ),
            state,
            step_counter,
        )
        if risk is None:
            risk = RiskAssessmentResult(
                application_id=app_id,
                overall_risk_tier="insufficient_data",
                explanation=f"Risk Assessment Agent failed after retries ({risk_err}); manual review required.",
                used_fallback=True,
            )
        state.risk_assessment = risk

        # 5. Conditional Reassessment Loop (strictly bounded: max_reassessment_passes <= 1)
        reassess_query = self._needs_reassessment(state)
        if (
            reassess_query is not None
            and state.reassessment_count < self.config.max_reassessment_passes
            and step_counter[0] < self.config.max_total_steps
        ):
            state.reassessment_count += 1
            re_pol, _ = await self._run_with_retries(
                self.policy_agent,
                lambda: PolicyResearchInput(
                    financial_analysis=state.financial_analysis,  # type: ignore[arg-type]
                    loan_request=loan_request,
                    additional_queries=[reassess_query],
                    use_llm=use_llm,
                ),
                state,
                step_counter,
            )
            if re_pol is not None and re_pol.retrieved_clauses:
                existing_keys = {
                    (c.policy_doc_id, c.section_id, c.policy_version)
                    for c in state.policy_research.retrieved_clauses
                }
                for clause in re_pol.retrieved_clauses:
                    k = (clause.policy_doc_id, clause.section_id, clause.policy_version)
                    if k not in existing_keys:
                        state.policy_research.retrieved_clauses.append(clause)
                        existing_keys.add(k)
                existing_rules = {c.rule_id for c in state.policy_research.compliance_assessments}
                for item in re_pol.compliance_assessments:
                    if item.rule_id not in existing_rules:
                        state.policy_research.compliance_assessments.append(item)
                state.policy_research.empty_retrieval = False
                state.policy_research.queries_executed.extend(
                    q for q in re_pol.queries_executed if q not in state.policy_research.queries_executed
                )

        # 6. Underwriting Decision Agent (synthesizes all 4 upstream outputs)
        decision, dec_err = await self._run_with_retries(
            self.decision_agent,
            lambda: UnderwritingDecisionInput(
                extraction=state.extraction,  # type: ignore[arg-type]
                financial_analysis=state.financial_analysis,  # type: ignore[arg-type]
                policy_research=state.policy_research,  # type: ignore[arg-type]
                risk_assessment=state.risk_assessment,  # type: ignore[arg-type]
                loan_request=loan_request,
                use_llm=use_llm,
            ),
            state,
            step_counter,
        )
        if decision is None:
            raise RuntimeError(f"Underwriting Decision Agent failed: {dec_err}")

        total_ms = round((time.perf_counter() - t0) * 1000, 2)
        return UnderwritingReport(
            application_id=app_id,
            correlation_id=corr_id,
            extracted_applicant=state.extraction.applicant_summary,
            document_intelligence=state.extraction,
            financial_analysis=state.financial_analysis,
            policy_research=state.policy_research,
            risk_assessment=state.risk_assessment,
            decision=decision,
            execution_trace=state.execution_trace,
            total_latency_ms=total_ms,
        )
