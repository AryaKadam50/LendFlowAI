"""Integration tests for POST /api/v1/applications/underwrite."""
from pathlib import Path

from fastapi.testclient import TestClient

from backend.api.app import create_app
from backend.config import Settings
from backend.rag.store import PolicyVectorStore
from scripts.generate_synthetic_docs import (
    generate_default_packages,
    generate_high_debt_package,
)


def _make_client(tmp_path: Path) -> TestClient:
    chroma_dir = tmp_path / "chroma"
    store = PolicyVectorStore(persist_dir=chroma_dir, corpus_dir="data/policies")
    store.index_corpus()
    settings = Settings(
        upload_dir=str(tmp_path / "uploads"),
        chroma_persist_dir=str(chroma_dir),
        policy_corpus_dir="data/policies",
        llm_provider="mock",
        max_file_size_mb=5,
    )
    return TestClient(create_app(settings=settings))


def _upload_files(pkg_dir: Path):
    paths = sorted(p for p in pkg_dir.iterdir() if p.suffix in {".pdf", ".png"})
    return [
        ("files", (p.name, p.read_bytes(), "application/pdf" if p.suffix == ".pdf" else "image/png"))
        for p in paths
    ]


def test_underwrite_endpoint_end_to_end_clean_inconsistent_and_high_debt(tmp_path: Path):
    clean_dir, inc_dir = generate_default_packages(tmp_path / "gen", seed=42)
    hd_dir = generate_high_debt_package(tmp_path / "gen", seed=42)
    client = _make_client(tmp_path)

    # 1. Clean package
    r_clean = client.post(
        "/api/v1/applications/underwrite",
        data={
            "application_id": "e2e_uw_clean",
            "use_llm": "false",
            "requested_loan_amount": "25000",
            "loan_purpose": "working_capital",
            "term_months": "36",
        },
        files=_upload_files(clean_dir),
    )
    assert r_clean.status_code == 200
    body_clean = r_clean.json()
    assert body_clean["application_id"] == "e2e_uw_clean"
    assert body_clean["extracted_applicant"]["applicant_name"] == "Jordan Vance"
    assert body_clean["decision"]["recommendation"] == "Approve"
    assert body_clean["decision"]["human_review_required"] is True
    assert len(body_clean["decision"]["policy_citations"]) >= 3
    assert len(body_clean["execution_trace"]) == 5

    # 2. Inconsistent package -> Request Additional Information
    r_inc = client.post(
        "/api/v1/applications/underwrite",
        data={"application_id": "e2e_uw_inc", "use_llm": "true"},
        files=_upload_files(inc_dir),
    )
    assert r_inc.status_code == 200
    body_inc = r_inc.json()
    assert body_inc["decision"]["recommendation"] == "Request Additional Information"
    assert body_inc["decision"]["human_review_required"] is True
    assert len(body_inc["decision"]["conflicting_evidence"]) >= 1
    assert body_inc["risk_assessment"]["demo_ml_prediction"]["is_demonstration_model"] is True

    # 3. High-debt package -> Reject (human_review_required=True)
    r_hd = client.post(
        "/api/v1/applications/underwrite",
        data={"application_id": "e2e_uw_hd", "use_llm": "false"},
        files=_upload_files(hd_dir),
    )
    assert r_hd.status_code == 200
    body_hd = r_hd.json()
    assert body_hd["decision"]["recommendation"] == "Reject"
    assert body_hd["decision"]["human_review_required"] is True
    assert body_hd["risk_assessment"]["overall_risk_tier"] == "high"
