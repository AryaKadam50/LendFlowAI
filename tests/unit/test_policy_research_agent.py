"""Unit tests for persistent ChromaDB store and PolicyResearchAgent."""
import json
from pathlib import Path

import pytest

from backend.agents.financial_analysis import FinancialAnalysisAgent, FinancialAnalysisInput
from backend.agents.intake_ocr import IntakeOCRAgent, IntakeOCRInput
from backend.agents.policy_research import (
    PolicyResearchAgent,
    PolicyResearchInput,
    register_policy_tools,
)
from backend.agents.tools import ToolAccessError, ToolRegistry
from backend.config import Settings
from backend.llm.provider import MockLLMProvider
from backend.rag.store import PolicyVectorStore
from scripts.generate_synthetic_docs import generate_default_packages


def test_persistent_chromadb_stable_ids_and_upsert(tmp_path: Path):
    persist_dir = tmp_path / "chroma"
    store1 = PolicyVectorStore(persist_dir=persist_dir, corpus_dir="data/policies")
    count1 = store1.index_corpus()
    assert count1 == 6

    # Re-indexing must upsert with stable IDs and never duplicate chunks
    count2 = store1.index_corpus()
    assert count2 == 6
    assert store1.collection.count() == 6

    # New instance pointing to same persistent dir retains data and metadata
    store2 = PolicyVectorStore(persist_dir=persist_dir, corpus_dir="data/policies")
    assert store2.collection.count() == 6
    hits = store2.search("Debt-to-Income DTI 43%", n_results=2)
    assert len(hits) == 2
    assert hits[0].policy_doc_id == "POL-ELIG-2026"
    assert hits[0].policy_version == "v1.0"
    assert hits[0].section_id in {"3.1", "3.2"}


@pytest.mark.asyncio
async def test_policy_research_agent_citations_acl_and_anti_hallucination(tmp_path: Path):
    clean_dir, _ = generate_default_packages(tmp_path / "docs", seed=42)
    clean_files = sorted(str(p) for p in clean_dir.iterdir() if p.suffix in {".pdf", ".png"})
    intake = IntakeOCRAgent(llm_provider=MockLLMProvider(should_fail=True))
    ext = await intake.run(
        IntakeOCRInput(application_id="pol_clean", correlation_id="c-p1", file_paths=clean_files, use_llm=False)
    )
    fa = await FinancialAnalysisAgent().run(FinancialAnalysisInput(extraction=ext))

    store = PolicyVectorStore(persist_dir=tmp_path / "chroma", corpus_dir="data/policies")
    store.index_corpus()
    registry = ToolRegistry(max_total_calls_per_run=10)
    register_policy_tools(registry, store)

    # Unauthorized agent cannot call policy_search
    with pytest.raises(ToolAccessError):
        await registry.invoke("policy_search", "risk_assessment_agent", {"query": "DTI"})

    # Mock LLM tries to inject a fabricated citation alongside a real retrieved one
    mock_llm = MockLLMProvider(
        canned_responses=[
            json.dumps({"selected_tools": ["policy_search"], "rationale": "Check policy", "needs_reassessment": False}),
            json.dumps(
                {
                    "assessments": [
                        {
                            "rule_id": "RULE-DTI-3.1",
                            "policy_doc_id": "POL-ELIG-2026",
                            "section_id": "3.1",
                            "policy_version": "v1.0",
                            "status": "compliant",
                            "explanation": "DTI is 0.0%.",
                        },
                        {
                            "rule_id": "RULE-FAKE-99",
                            "policy_doc_id": "POL-INVENTED-999",
                            "section_id": "99.9",
                            "policy_version": "v9.9",
                            "status": "non_compliant",
                            "explanation": "Hallucinated rule.",
                        },
                    ],
                    "summary": "Verified against retrieved policy.",
                }
            ),
        ]
    )

    agent = PolicyResearchAgent(
        settings=Settings(chroma_persist_dir=str(tmp_path / "chroma")),
        vector_store=store,
        llm_provider=mock_llm,
        tool_registry=registry,
    )
    res = await agent.run(PolicyResearchInput(financial_analysis=fa, use_llm=True), step_index=2)

    assert res.empty_retrieval is False
    assert len(res.retrieved_clauses) >= 3
    # Fabricated citation must be stripped
    cited_ids = {a.policy_doc_id for a in res.compliance_assessments}
    assert "POL-INVENTED-999" not in cited_ids
    assert "POL-ELIG-2026" in cited_ids

    # Trace includes tool calls and token usage
    assert agent.last_trace is not None
    assert agent.last_trace.step_index == 2
    assert len(agent.last_trace.tool_calls) >= 1
    assert agent.last_trace.tool_calls[0].tool_name == "policy_search"


@pytest.mark.asyncio
async def test_policy_research_agent_empty_retrieval_and_llm_fallback(tmp_path: Path):
    clean_dir, _ = generate_default_packages(tmp_path / "docs", seed=42)
    clean_files = sorted(str(p) for p in clean_dir.iterdir() if p.suffix in {".pdf", ".png"})
    intake = IntakeOCRAgent(llm_provider=MockLLMProvider(should_fail=True))
    ext = await intake.run(
        IntakeOCRInput(application_id="pol_empty", correlation_id="c-pe", file_paths=clean_files, use_llm=False)
    )
    fa = await FinancialAnalysisAgent().run(FinancialAnalysisInput(extraction=ext))

    # Empty corpus directory -> empty_retrieval=True
    empty_corpus = tmp_path / "empty_policies"
    empty_corpus.mkdir()
    empty_store = PolicyVectorStore(persist_dir=tmp_path / "chroma_empty", corpus_dir=empty_corpus)
    reg_empty = ToolRegistry()
    register_policy_tools(reg_empty, empty_store)

    agent_empty = PolicyResearchAgent(
        vector_store=empty_store,
        llm_provider=MockLLMProvider(should_fail=True),
        tool_registry=reg_empty,
    )
    res_empty = await agent_empty.run(PolicyResearchInput(financial_analysis=fa, use_llm=False))
    assert res_empty.empty_retrieval is True
    assert res_empty.retrieved_clauses == []
    assert res_empty.used_fallback is True

    # Real store + failing LLM -> deterministic compliance assessments still grounded in retrieved clauses
    real_store = PolicyVectorStore(persist_dir=tmp_path / "chroma_real", corpus_dir="data/policies")
    real_store.index_corpus()
    reg_real = ToolRegistry()
    register_policy_tools(reg_real, real_store)
    agent_fb = PolicyResearchAgent(
        vector_store=real_store,
        llm_provider=MockLLMProvider(canned_response="invalid json"),
        tool_registry=reg_real,
    )
    res_fb = await agent_fb.run(PolicyResearchInput(financial_analysis=fa, use_llm=True))
    assert res_fb.empty_retrieval is False
    assert res_fb.used_fallback is True
    assert len(res_fb.compliance_assessments) >= 3
