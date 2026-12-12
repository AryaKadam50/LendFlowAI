"""Integration tests for Phase 2 Financial Analysis API endpoints."""
from pathlib import Path

from fastapi.testclient import TestClient

from backend.api.app import create_app
from backend.config import Settings
from scripts.generate_synthetic_docs import (
    generate_default_packages,
    generate_high_debt_package,
)


def _make_client(tmp_path: Path) -> TestClient:
    settings = Settings(
        upload_dir=str(tmp_path / "uploads"),
        llm_provider="mock",
        max_file_size_mb=5,
    )
    app = create_app(settings=settings)
    return TestClient(app)


def _upload_tuple(pkg_dir: Path):
    paths = sorted(p for p in pkg_dir.iterdir() if p.suffix in {".pdf", ".png"})
    return [
        ("files", (p.name, p.read_bytes(), "application/pdf" if p.suffix == ".pdf" else "image/png"))
        for p in paths
    ]


def test_analyze_endpoint_consumes_phase1_extraction(tmp_path: Path):
    clean_dir, inconsistent_dir = generate_default_packages(tmp_path / "gen", seed=42)
    client = _make_client(tmp_path)

    # First run Phase 1 /extract on pkg_clean_001
    ext_resp = client.post(
        "/api/v1/applications/extract",
        data={"application_id": "api_clean_001", "use_llm": "false"},
        files=_upload_tuple(clean_dir),
    )
    assert ext_resp.status_code == 200
    extraction_payload = ext_resp.json()

    # Then pass Phase 1 JSON into Phase 2 /analyze
    an_resp = client.post("/api/v1/applications/analyze", json=extraction_payload)
    assert an_resp.status_code == 200
    body = an_resp.json()
    assert body["application_id"] == "api_clean_001"
    assert body["status"] == "analyzed"
    assert body["requires_human_review"] is False
    assert body["ratios"]["dti_ratio"] == 0.0
    assert body["ratios"]["dti_evidence_status"] == "confirmed_zero"
    assert body["ratios"]["monthly_disposable_income"] == 3450.0
    assert body["model_prediction_status"] == "not_run_phase2_features_only"

    # Now test /extract on pkg_inconsistent_002 -> /analyze
    ext_inc = client.post(
        "/api/v1/applications/extract",
        data={"application_id": "api_inc_002", "use_llm": "false"},
        files=_upload_tuple(inconsistent_dir),
    ).json()
    an_inc = client.post("/api/v1/applications/analyze", json=ext_inc)
    assert an_inc.status_code == 200
    inc_body = an_inc.json()
    assert inc_body["status"] == "needs_review"
    assert inc_body["requires_human_review"] is True
    flag_ids = {f["flag_id"] for f in inc_body["flags"]}
    assert "salary_credit_discrepancy" in flag_ids
    assert "upstream_document_discrepancies" in flag_ids


def test_extract_and_analyze_high_debt_package_end_to_end(tmp_path: Path):
    hd_dir = generate_high_debt_package(tmp_path / "gen", seed=42)
    client = _make_client(tmp_path)

    resp = client.post(
        "/api/v1/applications/extract-and-analyze",
        data={"application_id": "api_hd_003", "use_llm": "false"},
        files=_upload_tuple(hd_dir),
    )
    assert resp.status_code == 200
    payload = resp.json()
    assert payload["extraction"]["status"] == "extracted"

    analysis = payload["financial_analysis"]
    assert analysis["status"] == "needs_review"
    assert analysis["requires_human_review"] is True
    assert analysis["income_analysis"]["bank_salary_credits_total"] == 6800.0
    assert analysis["income_analysis"]["bank_other_identifiable_income_total"] == 950.0
    assert analysis["income_analysis"]["bank_refund_credits_total"] == 420.0
    assert analysis["income_analysis"]["bank_internal_transfers_total"] == 1000.0
    assert analysis["income_analysis"]["bank_verified_earned_income"] == 7750.0
    assert analysis["expense_analysis"]["double_count_avoided"] is True
    assert analysis["expense_analysis"]["one_off_expenses_excluded"] == 3750.0
    assert analysis["ratios"]["dti_ratio"] == round(4000.0 / 8800.0, 4)
    assert any(f["flag_id"] == "dti_high" for f in analysis["flags"])
