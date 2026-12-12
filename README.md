# LendFlow AI — Multi-Agent Agentic Loan Underwriting Platform

A local-first, modular **Multi-Agent Agentic AI Loan Underwriting Platform** built with **FastAPI**, **Tesseract OCR**, **ChromaDB**, **Scikit-learn**, **Monte Carlo cash-flow stress simulation**, and **local Ollama (`llama3.2:3b`)** with deterministic fallbacks—designed to run within an **8 GB RAM Apple Silicon MacBook Air** budget.

> **Important Notice:** All sample documents, lending policies, and demonstration ML models in this repository are **100% synthetic** and created for technical evaluation and portfolio demonstration only. This system is **not** validated for real-world credit decisions.

---

## Architecture Overview

```mermaid
flowchart LR
    Files["Uploaded Loan Docs\n(ID, Payslip, Bank Statement, ITR)"] --> API["FastAPI\n/api/v1/applications/underwrite"]
    API --> Orch["UnderwritingOrchestrator\n(Sequential, Bounded Retries, Max-1 Reassessment)"]
    Orch --> Doc["1. Document Intelligence Agent\n(OCR + Extraction + Consistency)"]
    Doc --> Fin["2. Financial Analysis Agent\n(Cash Flow + DTI + Risk Features)"]
    Fin --> Pol["3. Policy Research Agent\n(ChromaDB RAG Citations)"]
    Fin --> Risk["4. Risk Assessment Agent\n(Monte Carlo + Demo ML)"]
    Pol --> Dec["5. Underwriting Decision Agent\n(Guardrails + Explanation)"]
    Risk --> Dec
    Dec --> Out["UnderwritingReport\n(Approve | Reject | Request Additional Info,\nhuman_review_required=True, execution_trace)"]
```

See [ARCHITECTURE.md](ARCHITECTURE.md) for detailed component diagrams, tool ACLs, and schema flow.

---

## Specialized Agents & Orchestrator

1. **Document Intelligence Agent (`intake_ocr_agent`)** — [`backend/agents/intake_ocr.py`](backend/agents/intake_ocr.py)
   - Classifies PDFs and scanned images, runs PyPDF2 / `pypdfium2` + Tesseract OCR (`backend/ocr/processor.py`), masks sensitive ID/account numbers (`****1234`), checks cross-document name/address/employer/income consistency, and detects duplicate uploads via SHA-256.
2. **Financial Analysis Agent (`financial_analysis_agent`)** — [`backend/agents/financial_analysis.py`](backend/agents/financial_analysis.py)
   - Normalizes extracted records with source provenance (`backend/risk/normalizer.py`), separates earned salary/other income from refunds and internal transfers, prevents credit-card double-counting and excludes one-off purchases (`backend/risk/cashflow.py`), computes evidence-based DTI (`confirmed_zero`, `supported`, `partial`, `insufficient`) (`backend/risk/ratios.py`), and builds explainable flags + `RiskFeatureSet` (`backend/risk/features.py`).
3. **Policy Research Agent (`policy_research_agent`)** — [`backend/agents/policy_research.py`](backend/agents/policy_research.py)
   - Searches a persistent local ChromaDB store (`backend/rag/store.py`) over synthetic demonstration policies (`data/policies/`), preserving exact `policy_doc_id`, `section_id`, and `policy_version` citations and filtering out any hallucinated citations.
4. **Risk Assessment Agent (`risk_assessment_agent`)** — [`backend/agents/risk_assessment.py`](backend/agents/risk_assessment.py)
   - Runs reproducible seeded Monte Carlo cash-flow stress simulation (`backend/risk/simulation.py`) and an explicitly labeled synthetic demonstration `scikit-learn` `LogisticRegression` + `IsolationForest` scorer (`backend/risk/scoring.py`), emitting structured `RiskIndicator` items rather than an unsupported credit score.
5. **Underwriting Decision Agent (`underwriting_decision_agent`)** — [`backend/agents/underwriting_decision.py`](backend/agents/underwriting_decision.py)
   - Synthesizes all four upstream agents into `Approve`, `Reject`, or `Request Additional Information`, enforcing deterministic guardrails (missing/conflicting evidence routes to `Request Additional Information`; demo ML outputs never independently decide outcomes; `human_review_required=True` always).
6. **Central Orchestrator** — [`backend/orchestrator/underwriting_orchestrator.py`](backend/orchestrator/underwriting_orchestrator.py)
   - Coordinates sequential execution, enforces `ToolRegistry` ACLs and call budgets (`backend/agents/tools.py`), handles bounded retries (`max_retries_per_agent=1`) and up to one conditional reassessment pass (`max_reassessment_passes=1`), and records full `AgentExecutionTrace` histories.

---

## Local Setup & Commands

### Prerequisites
- Python `3.11` or `3.12`
- `tesseract` (`brew install tesseract` on macOS)
- Optional for live local LLM reasoning: [Ollama](https://ollama.com) with `ollama pull llama3.2:3b`

### Setup & Verification
```bash
python3.12 -m venv .venv
.venv/bin/pip install -r requirements-core.txt

# Generate synthetic loan packages (clean, inconsistent, high-debt)
make seed

# Run full pytest suite (51 tests) and ruff linter
make test
make lint

# Run reproducible synthetic evaluation benchmark
make eval

# Start FastAPI server locally on port 8000
make demo
```

---

## Docker & Host Ollama Configuration

`docker-compose.yml` is tuned for an **8 GB MacBook Air** as a single multi-arch container (`lendflow-api`, `mem_limit: 768m`, `cpus: 1.5`) with embedded persistent ChromaDB (`chroma_data` volume) and host Ollama routing (`http://host.docker.internal:11434`):

```bash
# Ensure host Ollama is running if testing live LLM mode:
# ollama serve && ollama pull llama3.2:3b

docker compose up -d --build
curl -s http://localhost:8000/health | python3 -m json.tool
```

Key environment variables (see [`.env.example`](.env.example)):
- `LLM_PROVIDER=ollama` (`ollama | openai | mock`)
- `OLLAMA_BASE_URL=http://localhost:11434` (auto-set to `http://host.docker.internal:11434` inside Docker)
- `OLLAMA_MODEL=llama3.2:3b`
- `POLICY_CORPUS_DIR=./data/policies`
- `CHROMA_PERSIST_DIR=./chroma_db`

---

## API Endpoints & Example Usage

| Method | Path | Description |
|---|---|---|
| `GET` | `/health` | Service health, Tesseract availability, configured LLM provider/model |
| `POST` | `/api/v1/applications/extract` | Phase 1 upload-to-extraction (classification, OCR, masked schemas, cross-doc checks) |
| `POST` | `/api/v1/applications/analyze` | Phase 2 deterministic financial analysis from `ExtractionResponse` JSON |
| `POST` | `/api/v1/applications/extract-and-analyze` | Combined Phase 1 + Phase 2 upload workflow |
| `POST` | `/api/v1/applications/underwrite` | Full 5-agent orchestrated underwriting returning `UnderwritingReport` |

### Full Multi-Agent Underwriting Example (`curl`)
```bash
curl -s -X POST http://localhost:8000/api/v1/applications/underwrite \
  -F "application_id=demo_clean_001" \
  -F "use_llm=false" \
  -F "requested_loan_amount=25000" \
  -F "loan_purpose=working_capital" \
  -F "term_months=36" \
  -F "files=@data/synthetic/pkg_clean_001/identity_document.png" \
  -F "files=@data/synthetic/pkg_clean_001/payslip_oct_2026.pdf" \
  -F "files=@data/synthetic/pkg_clean_001/bank_statement_oct_2026.pdf" \
  -F "files=@data/synthetic/pkg_clean_001/itr_fy2025.pdf" | python3 -m json.tool
```

Set `-F "use_llm=true"` when `ollama serve` is running locally with `llama3.2:3b`. If Ollama is unavailable, agents automatically fall back to deterministic mode and record `used_fallback: true` in the response and `execution_trace`.

---

## Synthetic Policy Corpus & RAG

Demonstration policies live under `data/policies/`:
- [`POL-ELIG-2026_v1.0.md`](data/policies/POL-ELIG-2026_v1.0.md) — DTI thresholds (`<=36%`, `36%–43%`, `>43%`) and cash-flow coverage
- [`POL-DOC-2026_v1.0.md`](data/policies/POL-DOC-2026_v1.0.md) — Required documents and cross-document consistency rules
- [`POL-RISK-2026_v1.0.md`](data/policies/POL-RISK-2026_v1.0.md) — Liquidity reserve buffer, non-earned inflow exclusions, and stress escalation

[`PolicyVectorStore`](backend/rag/store.py) parses section headers into stable IDs (`{policy_doc_id}::{section_id}::{policy_version}`) and upserts them into persistent local ChromaDB using offline `HashingVectorizer` embeddings. Retrieved verbatim excerpts (`retrieved_clauses`) are kept strictly separate from compliance interpretations (`compliance_assessments`).

---

## Evaluation Methodology & Measured Results

[`scripts/evaluate_underwriting.py`](scripts/evaluate_underwriting.py) evaluates 5 reproducible synthetic scenarios (`seed=42`, deterministic fallback mode with `MockLLMProvider(should_fail=True)`):

| Scenario | Expected Outcome | Measured Outcome | DTI (`Evidence`) | Risk Tier | Demo ML Prob *(Advisory Only)* | Latency (ms) |
|---|---|---|---|---|---|---|
| `clean_applicant` | `Approve` | `Approve` | `0.0` (`confirmed_zero`) | `low` | `0.0002` | `559.06` |
| `high_debt_applicant` | `Reject` | `Reject` | `0.4545` (`partial`) | `high` | `0.7009` | `458.73` |
| `inconsistent_documents` | `Request Additional Information` | `Request Additional Information` | `0.0` (`confirmed_zero`) | `elevated` | `0.0121` | `1244.87` |
| `missing_bank_statement` | `Request Additional Information` | `Request Additional Information` | `None` (`insufficient`) | `insufficient_data` | `0.1581` | `444.70` |
| `missing_payslip` | `Request Additional Information` | `Request Additional Information` | `0.0` (`confirmed_zero`) | `low` | `0.0004` | `442.40` |

**Measured aggregate metrics (`make eval`, Apple Silicon MacBook Air):**
- **Evaluation mode:** `deterministic_and_mocked_fallback` (`synthetic_only: true`)
- **Decision consistency against expected synthetic scenario rules:** `5/5` (`1.0`)
- **Human review enforced (`human_review_required=True`):** `5/5` (`true`)
- **Synthetic key field extraction checks (`manifest.json`):** `21/21` (`1.0`) across the 3 full synthetic packages
- **Policy retrieval non-empty across scenarios:** `5/5` (`6` indexed policy chunks)
- **Average end-to-end workflow latency:** `629.95 ms` (scanned-PNG OCR dominates latency)
- **Peak process RSS memory:** `299.91 MiB`

---

## Known Limitations

- **Synthetic data & policies only:** All documents, transaction scenarios, and lending policies are synthetic; results do not reflect real-world borrower behavior or regulatory compliance.
- **Demonstration ML model:** The `scikit-learn` logistic regression and isolation forest models are fit on synthetic feature vectors (`is_demonstration_model=True`) and are not calibrated on historical loan defaults.
- **Live Ollama `llama3.2:3b` unverified in this run:** Host Ollama was unreachable (`localhost:11434`) during evaluation, so automated tests and benchmarks measured `MockLLMProvider` and deterministic fallback paths rather than live Llama 3.2 3B latency or phrasing quality.
- **Lexical RAG embeddings:** Offline `HashingVectorizer` embeddings require zero external model downloads on 8 GB RAM, but match lexical/n-gram overlap rather than deep neural paraphrasing.
- **Not production-ready:** Missing persistent relational storage (`PostgreSQL`), async worker queues (`Redis`), JWT authentication/RBAC, rate limiting, and frontend UI. Legacy modules in `src/` and `enhancements/` remain untouched from the original repo and are not wired into `backend/api/app.py`.