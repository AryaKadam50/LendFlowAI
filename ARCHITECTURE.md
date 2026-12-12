# LendFlow AI — Architecture

## 1. System Overview

LendFlow AI is a local-first, sequential **Multi-Agent Agentic AI Loan Underwriting Platform** engineered to run comfortably within an **8 GB RAM Apple Silicon MacBook Air** footprint.

Core architectural principles:
- **Deterministic math & guardrails, LLM-assisted reasoning:** Financial normalizations, cash-flow categorization, Debt-to-Income (DTI), Monte Carlo stress testing, and eligibility guardrails are computed deterministically in Python. Local LLM inference (**Ollama `llama3.2:3b`**) assists with structured extraction, tool planning, and human-readable explanations—with automatic deterministic fallbacks whenever Ollama is offline or produces invalid JSON.
- **Zero fabricated data or citations:** Missing fields remain `None`; policy citations are retrieved from a persistent local ChromaDB store and checked against retrieved `(policy_doc_id, section_id, policy_version)` keys; synthetic ML predictions are explicitly labeled `is_demonstration_model=True` and never independently trigger approval or rejection.
- **Controlled agentic orchestration:** All 5 specialized agents communicate through typed Pydantic contracts under a central `UnderwritingOrchestrator` that enforces tool access control (`ToolRegistry`), call budgets, bounded retries, at most one reassessment pass, and full `AgentExecutionTrace` auditability.

---

## 2. Multi-Agent Execution Flow

```mermaid
flowchart TD
    API["POST /api/v1/applications/underwrite"] --> ORCH["UnderwritingOrchestrator\n(Sequential State Machine, Retries, Budgets)"]

    ORCH --> A1["1. Document Intelligence Agent\n(IntakeOCRAgent)\nPyPDF2 + pypdfium2 + Tesseract OCR"]
    A1 -->|"ExtractionResponse\n(Masked IDs, OCR Confidence, Cross-Doc Warnings)"| A2["2. Financial Analysis Agent\n(FinancialAnalysisAgent)\nNormalization, Cash-Flow, DTI, RiskFeatureSet"]

    A2 -->|"Conditional Policy Queries"| A3["3. Policy Research Agent\n(PolicyResearchAgent)\nTool: policy_search -> ChromaDB"]
    A2 -->|"Normalized Financials & Ratios"| A4["4. Risk Assessment Agent\n(RiskAssessmentAgent)\nTools: run_monte_carlo, run_demo_risk_model"]

    A3 -->|"PolicyResearchResult"| RE{"Conditional Reassessment?\n(max_reassessment_passes = 1)"}
    A4 -->|"RiskAssessmentResult"| RE

    RE -->|"Stress/Empty Trigger\n(<= 1 pass)"| A3
    RE -->|"Proceed"| A5["5. Underwriting Decision Agent\n(UnderwritingDecisionAgent)\nDeterministic Guardrails + LLM Synthesis"]

    A5 -->|"UnderwritingReport\n(Approve | Reject | Request Additional Information,\nhuman_review_required = True, execution_trace)"| API
```

---

## 3. Specialized Agents & Responsibilities

| Agent | Module | Tools (via `ToolRegistry`) | Inputs → Outputs |
|---|---|---|---|
| **1. Document Intelligence (`intake_ocr_agent`)** | [`backend/agents/intake_ocr.py`](backend/agents/intake_ocr.py) | Uses [`OCRProcessor`](backend/ocr/processor.py) (wraps `src/utils/document_processor.py`) | Uploaded PDFs/scans → `ExtractionResponse` (document types, masked IDs/accounts, field confidences, source pages, cross-doc consistency warnings) |
| **2. Financial Analysis (`financial_analysis_agent`)** | [`backend/agents/financial_analysis.py`](backend/agents/financial_analysis.py) | Deterministic normalizer, cash-flow, ratio, and feature modules | `ExtractionResponse` → `FinancialAnalysisResult` (current vs. historical income, credit separation, double-count-safe expenses, evidence-based DTI, explainable flags, `RiskFeatureSet`) |
| **3. Policy Research (`policy_research_agent`)** | [`backend/agents/policy_research.py`](backend/agents/policy_research.py) | `policy_search` (ChromaDB `PersistentClient`) | `FinancialAnalysisResult` + dynamic queries → `PolicyResearchResult` (verbatim `retrieved_clauses` kept separate from `compliance_assessments`) |
| **4. Risk Assessment (`risk_assessment_agent`)** | [`backend/agents/risk_assessment.py`](backend/agents/risk_assessment.py) | `run_monte_carlo`, `run_demo_risk_model` | `FinancialAnalysisResult` → `RiskAssessmentResult` (`overall_risk_tier`, `RiskIndicator` list, seeded `MonteCarloSummary`, `DemoMLRiskPrediction`) |
| **5. Underwriting Decision (`underwriting_decision_agent`)** | [`backend/agents/underwriting_decision.py`](backend/agents/underwriting_decision.py) | Consumes all 4 upstream agent outputs | Upstream outputs → `UnderwritingDecisionOutput` (`Approve`, `Reject`, or `Request Additional Information`, `human_review_required=True`, citations, guardrails) |

---

## 4. Orchestrator, Tool ACLs & Traceability

- **Central Orchestrator ([`backend/orchestrator/underwriting_orchestrator.py`](backend/orchestrator/underwriting_orchestrator.py)):**
  - Executes agents **sequentially** to avoid concurrent LLM memory spikes on 8 GB RAM.
  - Enforces [`OrchestratorConfig`](backend/models/underwriting.py): `max_retries_per_agent=1`, `max_reassessment_passes=1`, `max_total_steps=12`, `max_tool_calls_per_run=20`.
  - Records every attempt (including failed attempts and retries) in `OrchestratorState.execution_trace`.
- **Controlled Tool Access ([`backend/agents/tools.py`](backend/agents/tools.py)):**
  - `policy_search`: restricted to `policy_research_agent` (`max_calls_per_run=6`).
  - `run_monte_carlo` and `run_demo_risk_model`: restricted to `risk_assessment_agent` (`max_calls_per_run=2` each).
  - Unauthorized calls raise `ToolAccessError` and are logged as `"denied"` in `ToolRegistry.call_log`.
- **Execution Trace (`AgentExecutionTrace`):**
  - Captures `agent_name`, `step_index`, `started_at`, `completed_at`, `latency_ms`, `status`, `tokens_in`, `tokens_out`, `used_fallback`, `tool_calls`, `input_summary`, `output_summary`, `reasoning_summary`, and `errors`.

---

## 5. Financial, RAG & Risk Layer Details

- **Cash-Flow & Period Safeguards ([`backend/risk/cashflow.py`](backend/risk/cashflow.py)):**
  - **Credit separation:** Classifies bank credits into `salary_income`, `other_identifiable_income`, `refund`, `internal_transfer`, and `unclassified_credit`. Only `salary_income` and `other_identifiable_income` count toward `bank_verified_earned_income`.
  - **Double-count prevention & one-off exclusion:** Prioritizes debits (`one_off` → `debt_repayment` → `credit_card_payment` → `internal_transfer_out` → `essential` → `discretionary` → `unclassified_debit`), excludes `credit_card_payment` when itemized card purchases coexist, and excludes `one_off` outflows from `monthly_recurring_expenses`.
  - **Period-aware YTD vs. ITR:** Separates current payslip YTD income from historical ITR assessment-year income and treats cross-period variance contextually.
  - **Evidence-based DTI ([`backend/risk/ratios.py`](backend/risk/ratios.py)):** Reports `dti_evidence_status` (`confirmed_zero`, `supported`, `partial`, `insufficient`), returning `0.0` only when zero debt is evidenced and `None` when evidence is missing.
- **Persistent ChromaDB RAG ([`backend/rag/store.py`](backend/rag/store.py)):**
  - Indexes synthetic demonstration policies in `data/policies/` using deterministic chunk IDs (`{policy_doc_id}::{section_id}::{policy_version}`) via `upsert` and local `HashingVectorizer` L2-normalized embeddings (zero external embedding APIs).
- **Monte Carlo & Demo ML ([`backend/risk/simulation.py`](backend/risk/simulation.py), [`backend/risk/scoring.py`](backend/risk/scoring.py)):**
  - Reproducible (`np.random.default_rng(seed)`) monthly cash-flow stress simulation with 2x2 correlation-matrix validation (`shape`, symmetry, finite, unit diagonal, positive semi-definite).
  - Synthetic demonstration `LogisticRegression` + normal-baseline `IsolationForest` explicitly flagged `is_demonstration_model=True` with `model_disclaimer`.

---

## 6. Deployment & Resource Layout

- **Local Python (`make demo`):** Single Uvicorn worker + host Ollama (`http://localhost:11434`).
- **Docker Compose ([`docker-compose.yml`](docker-compose.yml) + [`Dockerfile.api`](Dockerfile.api)):** Runs a single lightweight multi-arch container (`lendflow-api`, `mem_limit: 768m`, `cpus: 1.5`) with embedded persistent ChromaDB (`chroma_data` volume), Tesseract OCR, non-root `appuser`, and `host.docker.internal:11434` routing to host Ollama. Unused `postgres`, `redis`, and redundant external `chromadb` containers were removed to preserve RAM on 8 GB hosts.
