"""Unit tests for Phase A agentic foundation: ToolRegistry, traces, LLM tool selection, and schemas."""
import json

import pytest
from pydantic import BaseModel, ValidationError

from backend.agents.base import TypedBaseAgent
from backend.agents.tools import (
    AgentTool,
    ToolAccessError,
    ToolLimitExceededError,
    ToolRegistry,
)
from backend.llm.provider import MockLLMProvider
from backend.models.underwriting import (
    DemoMLRiskPrediction,
    OrchestratorConfig,
    PolicyClauseCitation,
    PolicyResearchResult,
    UnderwritingDecisionOutput,
    UnderwritingRecommendation,
)


class _SampleArgs(BaseModel):
    query: str
    ssn_note: str = ""


class _SampleOut(BaseModel):
    answer: str


class _DemoAgent(TypedBaseAgent[_SampleArgs, _SampleOut]):
    name = "demo_agent"

    def summarize_input(self, payload: _SampleArgs) -> dict:
        return {"query": payload.query}

    def summarize_output(self, output: _SampleOut) -> dict:
        return {"answer": output.answer}

    def summarize_reasoning(self, output: _SampleOut) -> str:
        return f"Answered via tool: {output.answer}"

    async def execute(self, payload: _SampleArgs) -> _SampleOut:
        res = await self.call_tool("policy_lookup", {"query": payload.query, "ssn_note": payload.ssn_note})
        return _SampleOut(answer=res["hit"])


@pytest.mark.asyncio
async def test_tool_registry_acl_budget_and_pii_redaction():
    registry = ToolRegistry(max_total_calls_per_run=3)
    registry.register(
        AgentTool(
            name="policy_lookup",
            description="Search policy clauses",
            allowed_agents={"demo_agent"},
            parameters_schema=_SampleArgs,
            handler=lambda args: {"hit": f"clause_for_{args.query}"},
            max_calls_per_run=2,
        )
    )

    # Unauthorized agent is denied and recorded
    with pytest.raises(ToolAccessError):
        await registry.invoke("policy_lookup", "unauthorized_agent", {"query": "dti"})
    assert registry.call_log[-1].status == "denied"

    # Authorized agent succeeds and redacts SSN in trace arguments
    agent = _DemoAgent(tool_registry=registry)
    out = await agent.run(_SampleArgs(query="dti_limit", ssn_note="123-45-6789"), step_index=1)
    assert out.answer == "clause_for_dti_limit"
    assert agent.last_trace is not None
    assert agent.last_trace.step_index == 1
    assert agent.last_trace.input_summary == {"query": "dti_limit"}
    assert agent.last_trace.output_summary == {"answer": "clause_for_dti_limit"}
    assert "Answered via tool" in agent.last_trace.reasoning_summary
    assert len(agent.last_trace.tool_calls) == 1
    assert "123-45-" not in str(agent.last_trace.tool_calls[0].arguments_summary)

    # Second authorized call succeeds; third hits per-tool max_calls_per_run=2
    await agent.run(_SampleArgs(query="ltv"))
    with pytest.raises(ToolLimitExceededError):
        await agent.run(_SampleArgs(query="overflow"))
    assert registry.call_log[-1].status == "limit_exceeded"


@pytest.mark.asyncio
async def test_llm_select_tools_filters_hallucinations_and_falls_back():
    tools = [
        {"name": "policy_lookup", "description": "Retrieve policy", "parameters_schema": {}},
        {"name": "calc_ratios", "description": "Compute ratios", "parameters_schema": {}},
    ]

    mock = MockLLMProvider(
        canned_responses=[
            json.dumps(
                {
                    "selected_tools": ["policy_lookup", "invented_secret_tool"],
                    "rationale": "Need DTI rules",
                    "needs_reassessment": False,
                }
            ),
            "not valid json",
        ]
    )

    plan, meta = await mock.select_tools("policy_research_agent", "DTI=0.45", tools)
    assert plan is not None
    assert plan.selected_tools == ["policy_lookup"]
    assert meta.used_fallback is False

    bad_plan, bad_meta = await mock.select_tools("policy_research_agent", "DTI=0.45", tools)
    assert bad_plan is None
    assert bad_meta.used_fallback is True


def test_underwriting_schemas_enforce_demo_labels_citations_and_limits():
    demo_pred = DemoMLRiskPrediction(
        model_name="synthetic_logistic_v1",
        estimated_risk_probability=0.31,
        feature_contributions={"dti_ratio": 0.22},
    )
    assert demo_pred.is_demonstration_model is True
    assert "SYNTHETIC DEMONSTRATION MODEL" in demo_pred.model_disclaimer

    citation = PolicyClauseCitation(
        policy_doc_id="POL-ELIG-2026",
        policy_title="Consumer & SME Credit Policy",
        section_id="3.2",
        policy_version="v1.0",
        excerpt="DTI above 43% requires documented compensating factors.",
        similarity_score=0.91,
    )
    research = PolicyResearchResult(
        application_id="app_1",
        queries_executed=["DTI above 43%"],
        retrieved_clauses=[citation],
    )
    assert research.retrieved_clauses[0].policy_version == "v1.0"

    decision = UnderwritingDecisionOutput(
        recommendation=UnderwritingRecommendation.REQUEST_ADDITIONAL_INFO,
        confidence=0.82,
        explanation="Bank statement is missing.",
        missing_information=["bank_statement"],
    )
    assert decision.human_review_required is True
    assert decision.recommendation == UnderwritingRecommendation.REQUEST_ADDITIONAL_INFO

    cfg = OrchestratorConfig()
    assert cfg.max_reassessment_passes == 1
    assert cfg.max_retries_per_agent == 1
    with pytest.raises(ValidationError):
        OrchestratorConfig(max_reassessment_passes=2)
