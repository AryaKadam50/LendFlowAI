#!/usr/bin/env python3
"""Reproducible synthetic evaluation & benchmark script for LendFlow AI.

Evaluates clean, high-debt, inconsistent-document, and missing-evidence scenarios
using synthetic data only. Reports actual measured outcomes without fabricating metrics.
"""
import argparse
import asyncio
import json
import resource
import sys
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional

_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from backend.config import Settings  # noqa: E402
from backend.llm.provider import MockLLMProvider  # noqa: E402
from backend.models.schemas import (  # noqa: E402
    BankStatementFields,
    IdentityFields,
    ITRFields,
    PayslipFields,
)
from backend.models.underwriting import OrchestratorConfig, UnderwritingRecommendation  # noqa: E402
from backend.orchestrator.underwriting_orchestrator import UnderwritingOrchestrator  # noqa: E402
from backend.rag.store import PolicyVectorStore  # noqa: E402
from scripts.generate_synthetic_docs import (  # noqa: E402
    generate_default_packages,
    generate_high_debt_package,
)


def _get_peak_rss_mb() -> float:
    """Return peak process resident set size in MiB."""
    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    # macOS reports ru_maxrss in bytes; Linux reports KiB
    divisor = (1024 * 1024) if sys.platform == "darwin" else 1024
    return round(rss / divisor, 2)


def _measure_field_extraction_against_manifest(
    manifest_path: Path, report_dict: Dict[str, Any]
) -> Dict[str, Any]:
    """Compare extracted key fields against synthetic manifest ground truth."""
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    spec = manifest["spec"]
    docs = report_dict["document_intelligence"]["documents"]

    checks: Dict[str, bool] = {}
    for doc in docs:
        fields = doc["extracted_fields"]
        dtype = doc["document_type"]
        if dtype == "identity_document":
            checks["id_full_name"] = fields.get("full_name") == spec["applicant_name"]
            checks["id_address"] = fields.get("address") == spec["address"]
        elif dtype == "payslip":
            checks["payslip_gross_pay"] = fields.get("gross_pay") == spec["gross_monthly_pay"]
            checks["payslip_net_pay"] = fields.get("net_pay") == spec["net_monthly_pay"]
        elif dtype == "bank_statement":
            checks["bank_holder_name"] = fields.get("account_holder_name") == spec["bank_holder_name"]
            checks["bank_closing_balance"] = (
                fields.get("closing_balance") == manifest["expected_closing_balance"]
            )
        elif dtype == "itr_tax_form":
            checks["itr_gross_annual"] = fields.get("gross_annual_income") == spec["itr_gross_annual"]

    matched = sum(1 for v in checks.values() if v)
    total = len(checks)
    return {
        "fields_checked": total,
        "fields_matched": matched,
        "field_match_rate": round(matched / total, 4) if total else None,
        "details": checks,
    }


async def run_evaluation(seed: int = 42, use_llm: bool = False) -> Dict[str, Any]:
    """Execute sequential synthetic evaluation across 5 underwriting scenarios."""
    with tempfile.TemporaryDirectory(prefix="lendflow_eval_") as tmp_str:
        tmp_dir = Path(tmp_str)
        docs_dir = tmp_dir / "synthetic"
        chroma_dir = tmp_dir / "chroma"
        uploads_dir = tmp_dir / "uploads"

        clean_dir, inc_dir = generate_default_packages(docs_dir, seed=seed)
        hd_dir = generate_high_debt_package(docs_dir, seed=seed)

        store = PolicyVectorStore(persist_dir=chroma_dir, corpus_dir="data/policies")
        indexed_chunks = store.index_corpus()

        settings = Settings(
            upload_dir=str(uploads_dir),
            chroma_persist_dir=str(chroma_dir),
            policy_corpus_dir="data/policies",
            llm_provider="mock" if not use_llm else "ollama",
        )
        llm_provider = MockLLMProvider(should_fail=True) if not use_llm else None

        scenarios = [
            {
                "scenario_id": "clean_applicant",
                "files": sorted(str(p) for p in clean_dir.iterdir() if p.suffix in {".pdf", ".png"}),
                "expected_recommendation": UnderwritingRecommendation.APPROVE.value,
                "manifest": clean_dir / "manifest.json",
            },
            {
                "scenario_id": "high_debt_applicant",
                "files": sorted(str(p) for p in hd_dir.iterdir() if p.suffix in {".pdf", ".png"}),
                "expected_recommendation": UnderwritingRecommendation.REJECT.value,
                "manifest": hd_dir / "manifest.json",
            },
            {
                "scenario_id": "inconsistent_documents",
                "files": sorted(str(p) for p in inc_dir.iterdir() if p.suffix in {".pdf", ".png"}),
                "expected_recommendation": UnderwritingRecommendation.REQUEST_ADDITIONAL_INFO.value,
                "manifest": inc_dir / "manifest.json",
            },
            {
                "scenario_id": "missing_bank_statement",
                "files": [
                    str(clean_dir / "identity_document.png"),
                    str(clean_dir / "payslip_oct_2026.pdf"),
                ],
                "expected_recommendation": UnderwritingRecommendation.REQUEST_ADDITIONAL_INFO.value,
                "manifest": None,
            },
            {
                "scenario_id": "missing_payslip",
                "files": [
                    str(clean_dir / "identity_document.png"),
                    str(clean_dir / "bank_statement_oct_2026.pdf"),
                ],
                "expected_recommendation": UnderwritingRecommendation.REQUEST_ADDITIONAL_INFO.value,
                "manifest": None,
            },
        ]

        results: List[Dict[str, Any]] = []
        for sc in scenarios:
            orchestrator = UnderwritingOrchestrator(
                settings=settings,
                config=OrchestratorConfig(sequential_execution=True),
                llm_provider=llm_provider,
                vector_store=store,
            )
            report = await orchestrator.run(
                file_paths=sc["files"],
                application_id=f"eval_{sc['scenario_id']}",
                use_llm=use_llm,
                monte_carlo_seed=seed,
            )
            rep_dict = report.model_dump(mode="json")

            agent_latencies = {
                trace["agent_name"]: trace["latency_ms"]
                for trace in rep_dict["execution_trace"]
            }
            all_agents_succeeded = all(
                trace["status"] == "completed" for trace in rep_dict["execution_trace"]
            )
            rec = rep_dict["decision"]["recommendation"]
            expected = sc["expected_recommendation"]

            manifest_metrics: Optional[Dict[str, Any]] = None
            if sc["manifest"] is not None:
                manifest_metrics = _measure_field_extraction_against_manifest(
                    sc["manifest"], rep_dict
                )

            demo_ml = (rep_dict.get("risk_assessment") or {}).get("demo_ml_prediction")
            results.append(
                {
                    "scenario_id": sc["scenario_id"],
                    "document_count": len(sc["files"]),
                    "expected_recommendation": expected,
                    "actual_recommendation": rec,
                    "decision_matches_expected": rec == expected,
                    "human_review_required": rep_dict["decision"]["human_review_required"],
                    "guardrails_triggered": rep_dict["decision"]["guardrails_triggered"],
                    "risk_tier": rep_dict["risk_assessment"]["overall_risk_tier"],
                    "dti_ratio": rep_dict["financial_analysis"]["ratios"]["dti_ratio"],
                    "dti_evidence_status": rep_dict["financial_analysis"]["ratios"]["dti_evidence_status"],
                    "policy_clauses_retrieved": len(rep_dict["policy_research"]["retrieved_clauses"]),
                    "demo_ml_advisory_probability": (
                        demo_ml["estimated_risk_probability"] if demo_ml else None
                    ),
                    "demo_ml_is_demonstration_only": (
                        demo_ml["is_demonstration_model"] if demo_ml else None
                    ),
                    "all_agents_succeeded": all_agents_succeeded,
                    "agent_latencies_ms": agent_latencies,
                    "total_latency_ms": rep_dict["total_latency_ms"],
                    "extraction_check": manifest_metrics,
                }
            )

        total_scenarios = len(results)
        matched_decisions = sum(1 for r in results if r["decision_matches_expected"])
        human_review_enforced = all(r["human_review_required"] is True for r in results)
        all_agents_ok = all(r["all_agents_succeeded"] for r in results)
        non_empty_policy = all(r["policy_clauses_retrieved"] > 0 for r in results)
        avg_latency = round(sum(r["total_latency_ms"] for r in results) / total_scenarios, 2)

        ext_checked = sum(
            r["extraction_check"]["fields_checked"]
            for r in results
            if r["extraction_check"] is not None
        )
        ext_matched = sum(
            r["extraction_check"]["fields_matched"]
            for r in results
            if r["extraction_check"] is not None
        )

        # Keep unused schema imports referenced explicitly for static clarity
        _ = (IdentityFields, PayslipFields, BankStatementFields, ITRFields)

        return {
            "evaluation_mode": "live_ollama" if use_llm else "deterministic_and_mocked_fallback",
            "synthetic_only": True,
            "seed": seed,
            "policy_chunks_indexed": indexed_chunks,
            "aggregate": {
                "scenarios_evaluated": total_scenarios,
                "expected_outcome_matches": matched_decisions,
                "decision_consistency_rate": round(matched_decisions / total_scenarios, 4),
                "human_review_always_enforced": human_review_enforced,
                "all_agent_runs_succeeded": all_agents_ok,
                "policy_retrieval_non_empty_all": non_empty_policy,
                "synthetic_field_checks_matched": f"{ext_matched}/{ext_checked}",
                "synthetic_field_match_rate": round(ext_matched / ext_checked, 4)
                if ext_checked
                else None,
                "average_workflow_latency_ms": avg_latency,
                "peak_process_rss_mb": _get_peak_rss_mb(),
            },
            "scenarios": results,
        }


def main() -> None:
    parser = argparse.ArgumentParser(description="Run LendFlow AI synthetic evaluation suite.")
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument(
        "--use-llm",
        action="store_true",
        help="Use configured Ollama LLM instead of deterministic fallback",
    )
    parser.add_argument(
        "--output-json",
        type=Path,
        default=None,
        help="Optional path to save evaluation JSON output",
    )
    args = parser.parse_args()

    summary = asyncio.run(run_evaluation(seed=args.seed, use_llm=args.use_llm))
    rendered = json.dumps(summary, indent=2)
    print(rendered)
    if args.output_json is not None:
        args.output_json.parent.mkdir(parents=True, exist_ok=True)
        args.output_json.write_text(rendered + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
