"""Policy Research Agent (RAG) using persistent ChromaDB and controlled tool access."""
import json
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from pydantic import BaseModel, Field

from backend.agents.base import TypedBaseAgent
from backend.agents.tools import AgentTool, ToolRegistry
from backend.config import Settings, get_settings
from backend.llm.provider import LLMProvider, get_llm_provider
from backend.models.financial import DebtEvidenceStatus, FinancialAnalysisResult
from backend.models.underwriting import (
    LoanRequestContext,
    PolicyCheckItem,
    PolicyClauseCitation,
    PolicyResearchResult,
)
from backend.rag.store import PolicyVectorStore


class PolicySearchArgs(BaseModel):
    """Validated parameters for the ChromaDB policy_search tool."""

    query: str = Field(min_length=2)
    n_results: int = Field(default=3, ge=1, le=10)
    policy_doc_id: Optional[str] = None


class PolicyResearchInput(BaseModel):
    """Typed input for PolicyResearchAgent."""

    financial_analysis: FinancialAnalysisResult
    loan_request: Optional[LoanRequestContext] = None
    additional_queries: List[str] = Field(default_factory=list)
    use_llm: bool = True


class _LLMPolicyComplianceOutput(BaseModel):
    assessments: List[PolicyCheckItem] = Field(default_factory=list)
    summary: str = ""


def register_policy_tools(registry: ToolRegistry, vector_store: PolicyVectorStore) -> None:
    """Register the ChromaDB policy_search tool for PolicyResearchAgent only."""

    def _search_handler(args: PolicySearchArgs) -> List[PolicyClauseCitation]:
        vector_store.ensure_indexed()
        return vector_store.search(
            query=args.query,
            n_results=args.n_results,
            policy_doc_id=args.policy_doc_id,
        )

    registry.register(
        AgentTool(
            name="policy_search",
            description="Search local ChromaDB demonstration lending policies by semantic query.",
            allowed_agents={"policy_research_agent"},
            parameters_schema=PolicySearchArgs,
            handler=_search_handler,
            max_calls_per_run=6,
        )
    )


class PolicyResearchAgent(TypedBaseAgent[PolicyResearchInput, PolicyResearchResult]):
    """Retrieves grounded policy clauses from ChromaDB and produces non-fabricated compliance checks."""

    name = "policy_research_agent"
    prompt_path = Path(__file__).parent / "prompts" / "policy_research.md"

    def __init__(
        self,
        settings: Optional[Settings] = None,
        vector_store: Optional[PolicyVectorStore] = None,
        llm_provider: Optional[LLMProvider] = None,
        tool_registry: Optional[ToolRegistry] = None,
    ):
        self.settings = settings or get_settings()
        self.vector_store = vector_store or PolicyVectorStore(
            persist_dir=self.settings.chroma_persist_dir,
            corpus_dir=self.settings.policy_corpus_dir,
        )
        if tool_registry is None:
            tool_registry = ToolRegistry(max_total_calls_per_run=10)
            register_policy_tools(tool_registry, self.vector_store)
        super().__init__(
            llm_provider=llm_provider or get_llm_provider(self.settings),
            tool_registry=tool_registry,
        )

    def summarize_input(self, payload: PolicyResearchInput) -> Dict[str, Any]:
        return {
            "application_id": payload.financial_analysis.application_id,
            "flag_count": len(payload.financial_analysis.flags),
            "additional_queries": list(payload.additional_queries),
        }

    def summarize_output(self, output: PolicyResearchResult) -> Dict[str, Any]:
        return {
            "clauses_retrieved": len(output.retrieved_clauses),
            "assessments_count": len(output.compliance_assessments),
            "empty_retrieval": output.empty_retrieval,
            "used_fallback": output.used_fallback,
        }

    def summarize_reasoning(self, output: PolicyResearchResult) -> str:
        return (
            f"Executed {len(output.queries_executed)} policy query(ies); retrieved "
            f"{len(output.retrieved_clauses)} grounded clause(s); empty_retrieval={output.empty_retrieval}."
        )

    @staticmethod
    def _build_queries(payload: PolicyResearchInput) -> List[str]:
        fa = payload.financial_analysis
        queries = [
            "Debt-to-Income DTI thresholds 36% 43% disposable income cash flow",
            "required core application documents identity address salary credit consistency",
            "liquidity reserve buffer cash buffer months non-earned inflows refunds transfers",
        ]
        for extra in payload.additional_queries:
            if extra.strip() and extra not in queries:
                queries.append(extra.strip())
        if fa.ratios.dti_evidence_status in (
            DebtEvidenceStatus.INSUFFICIENT,
            DebtEvidenceStatus.PARTIAL,
        ):
            queries.append("incomplete evidence insufficient partial DTI request additional information")
        return queries[:5]

    @staticmethod
    def _deterministic_assessments(
        fa: FinancialAnalysisResult,
        clauses: List[PolicyClauseCitation],
    ) -> Tuple[List[PolicyCheckItem], str]:
        """Generate grounded compliance assessments referencing ONLY actually retrieved clauses."""
        if not clauses:
            return [], "No matching demonstration policy clauses were retrieved from ChromaDB."

        by_key: Dict[Tuple[str, str], PolicyClauseCitation] = {
            (c.policy_doc_id, c.section_id): c for c in clauses
        }
        checks: List[PolicyCheckItem] = []

        # Map deterministic checks strictly onto retrieved citations
        elig_31 = by_key.get(("POL-ELIG-2026", "3.1"))
        if elig_31:
            dti = fa.ratios.dti_ratio
            if dti is None or fa.ratios.dti_evidence_status == DebtEvidenceStatus.INSUFFICIENT:
                status = "insufficient_evidence"
                exp = "DTI could not be computed due to insufficient debt/transaction evidence."
            elif dti > 0.43:
                status = "non_compliant"
                exp = f"Gross/reference DTI of {dti:.2%} exceeds the 43% threshold in Section 3.1."
            elif dti > 0.36:
                status = "needs_review"
                exp = f"DTI of {dti:.2%} is in the 36%-43% caution band requiring compensating factors."
            else:
                status = "compliant"
                exp = f"DTI of {dti:.2%} is within the <=36% standard eligibility threshold."
            checks.append(
                PolicyCheckItem(
                    rule_id="RULE-DTI-3.1",
                    policy_doc_id=elig_31.policy_doc_id,
                    section_id=elig_31.section_id,
                    policy_version=elig_31.policy_version,
                    status=status,
                    explanation=exp,
                )
            )

        elig_32 = by_key.get(("POL-ELIG-2026", "3.2"))
        if elig_32:
            disp = fa.ratios.monthly_disposable_income
            ite = fa.ratios.income_to_expense_ratio
            if disp is None:
                status = "insufficient_evidence"
                exp = "Monthly disposable income unavailable due to missing income or expense data."
            elif disp < 0 or (ite is not None and ite < 1.15):
                status = "needs_review" if disp >= 0 else "non_compliant"
                exp = (
                    f"Monthly disposable income=${disp:,.2f}, income-to-expense={ite}; "
                    "tight or negative monthly cash-flow margin."
                )
            else:
                status = "compliant"
                exp = f"Positive monthly disposable income (${disp:,.2f}) and income-to-expense ({ite})."
            checks.append(
                PolicyCheckItem(
                    rule_id="RULE-CASHFLOW-3.2",
                    policy_doc_id=elig_32.policy_doc_id,
                    section_id=elig_32.section_id,
                    policy_version=elig_32.policy_version,
                    status=status,
                    explanation=exp,
                )
            )

        doc_21 = by_key.get(("POL-DOC-2026", "2.1"))
        if doc_21:
            missing = fa.normalized_data.missing_inputs
            if missing or fa.ratios.dti_evidence_status in (
                DebtEvidenceStatus.INSUFFICIENT,
                DebtEvidenceStatus.PARTIAL,
            ):
                status = "insufficient_evidence"
                exp = (
                    f"Missing/partial evidence detected (missing_inputs={missing}, "
                    f"debt_evidence={fa.ratios.dti_evidence_status.value})."
                )
            else:
                status = "compliant"
                exp = "Core payslip, bank statement, and tax return records are present."
            checks.append(
                PolicyCheckItem(
                    rule_id="RULE-DOCS-2.1",
                    policy_doc_id=doc_21.policy_doc_id,
                    section_id=doc_21.section_id,
                    policy_version=doc_21.policy_version,
                    status=status,
                    explanation=exp,
                )
            )

        doc_22 = by_key.get(("POL-DOC-2026", "2.2"))
        if doc_22:
            has_conflict = bool(fa.upstream_intake_warnings) or (
                fa.income_analysis.salary_matches_payslip is False
            )
            status = "needs_review" if has_conflict else "compliant"
            exp = (
                "Cross-document identity or salary-credit discrepancies require human verification."
                if has_conflict
                else "Applicant identity and salary credits reconcile within policy tolerance."
            )
            checks.append(
                PolicyCheckItem(
                    rule_id="RULE-CONSISTENCY-2.2",
                    policy_doc_id=doc_22.policy_doc_id,
                    section_id=doc_22.section_id,
                    policy_version=doc_22.policy_version,
                    status=status,
                    explanation=exp,
                )
            )

        risk_41 = by_key.get(("POL-RISK-2026", "4.1"))
        if risk_41:
            buf = fa.ratios.cash_buffer_months
            closing_bal = fa.normalized_data.bank.closing_balance if fa.normalized_data.bank else None
            if (
                buf is None
                and fa.expense_analysis.monthly_recurring_expenses == 0.0
                and closing_bal is not None
                and closing_bal > 0
            ):
                status = "compliant"
                exp = (
                    f"Recurring monthly expenses are $0.00 with positive closing balance "
                    f"(${closing_bal:,.2f}); liquidity reserve satisfied."
                )
            elif buf is None:
                status = "insufficient_evidence"
                exp = "Cash reserve buffer could not be calculated without balance and expenses."
            elif buf < 1.0:
                status = "needs_review"
                exp = f"Cash buffer of {buf:.2f} months is below the 1.0 month guideline."
            else:
                status = "compliant"
                exp = f"Cash buffer of {buf:.2f} months satisfies the >=1.0 month guideline."
            checks.append(
                PolicyCheckItem(
                    rule_id="RULE-LIQUIDITY-4.1",
                    policy_doc_id=risk_41.policy_doc_id,
                    section_id=risk_41.section_id,
                    policy_version=risk_41.policy_version,
                    status=status,
                    explanation=exp,
                )
            )

        summary = (
            f"Evaluated {len(checks)} demonstration policy check(s) grounded strictly in "
            f"{len(clauses)} retrieved ChromaDB section(s)."
        )
        return checks, summary

    async def execute(self, payload: PolicyResearchInput) -> PolicyResearchResult:
        """Retrieve relevant policy clauses via ToolRegistry and validate compliance explanations."""
        queries = self._build_queries(payload)
        used_fallback = False

        # Optional LLM tool-selection check (respecting ACL & falling back safely)
        if payload.use_llm and self.llm_provider is not None and self.tool_registry is not None:
            tools_visible = self.tool_registry.list_tools_for_agent(self.name)
            plan, meta = await self.llm_provider.select_tools(
                agent_role="Policy Research Agent",
                context_summary=f"Flags: {[f.flag_id for f in payload.financial_analysis.flags]}",
                available_tools=tools_visible,
            )
            self.record_llm_usage(meta)
            if plan is None:
                used_fallback = True
            elif plan.additional_query and plan.additional_query.strip():
                if plan.additional_query not in queries:
                    queries.append(plan.additional_query.strip())

        seen_keys: set[Tuple[str, str, str]] = set()
        retrieved: List[PolicyClauseCitation] = []
        for q in queries:
            hits: List[PolicyClauseCitation] = await self.call_tool(
                "policy_search", {"query": q, "n_results": 3}
            )
            for hit in hits:
                key = (hit.policy_doc_id, hit.section_id, hit.policy_version)
                if key not in seen_keys:
                    seen_keys.add(key)
                    retrieved.append(hit)

        if not retrieved:
            return PolicyResearchResult(
                application_id=payload.financial_analysis.application_id,
                queries_executed=queries,
                retrieved_clauses=[],
                compliance_assessments=[],
                empty_retrieval=True,
                used_fallback=True,
                summary="ChromaDB returned no policy clauses for the executed queries.",
            )

        assessments: List[PolicyCheckItem] = []
        summary = ""

        # Optional LLM synthesis strictly restricted to retrieved citation keys
        if payload.use_llm and self.llm_provider is not None:
            fa_snapshot = {
                "dti_ratio": payload.financial_analysis.ratios.dti_ratio,
                "dti_evidence_status": payload.financial_analysis.ratios.dti_evidence_status.value,
                "monthly_disposable_income": payload.financial_analysis.ratios.monthly_disposable_income,
                "cash_buffer_months": payload.financial_analysis.ratios.cash_buffer_months,
                "missing_inputs": payload.financial_analysis.normalized_data.missing_inputs,
                "flags": [f.flag_id for f in payload.financial_analysis.flags],
            }
            clauses_json = [c.model_dump() for c in retrieved]
            llm_out, meta = await self.llm_provider.generate_structured(
                system_prompt=self.load_prompt(),
                user_prompt=(
                    f"Financial Snapshot:\n{json.dumps(fa_snapshot, indent=2)}\n\n"
                    f"Retrieved Clauses (ONLY cite these):\n{json.dumps(clauses_json, indent=2)}"
                ),
                schema=_LLMPolicyComplianceOutput,
            )
            self.record_llm_usage(meta)
            if llm_out is not None:
                # Anti-hallucination citation filter: keep ONLY citations matching retrieved_clauses
                valid_assessments = [
                    item
                    for item in llm_out.assessments
                    if (item.policy_doc_id, item.section_id, item.policy_version) in seen_keys
                ]
                if valid_assessments:
                    assessments = valid_assessments
                    summary = llm_out.summary or "Policy assessments grounded in retrieved clauses."
                else:
                    used_fallback = True
            else:
                used_fallback = True

        if not assessments:
            assessments, summary = self._deterministic_assessments(
                payload.financial_analysis, retrieved
            )

        return PolicyResearchResult(
            application_id=payload.financial_analysis.application_id,
            queries_executed=queries,
            retrieved_clauses=retrieved,
            compliance_assessments=assessments,
            empty_retrieval=False,
            used_fallback=used_fallback,
            summary=summary,
        )
