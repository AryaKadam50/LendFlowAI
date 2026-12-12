"""Integration tests for upload-to-extraction FastAPI endpoints."""
from pathlib import Path

from fastapi.testclient import TestClient

from backend.api.app import create_app
from backend.config import Settings
from scripts.generate_synthetic_docs import generate_default_packages


def _make_client(tmp_path: Path) -> TestClient:
    settings = Settings(
        upload_dir=str(tmp_path / "uploads"),
        llm_provider="mock",
        max_file_size_mb=5,
    )
    app = create_app(settings=settings)
    return TestClient(app)


def test_health_endpoint(tmp_path: Path):
    client = _make_client(tmp_path)
    resp = client.get("/health")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "healthy"
    assert body["components"]["tesseract_ocr"] == "available"
    assert "X-Correlation-ID" in resp.headers


def test_upload_to_extraction_end_to_end(tmp_path: Path):
    pkg_dirs = generate_default_packages(tmp_path / "gen", seed=42)
    clean_dir = pkg_dirs[0]
    doc_paths = sorted(p for p in clean_dir.iterdir() if p.suffix in {".pdf", ".png"})

    client = _make_client(tmp_path)
    files = []
    for p in doc_paths:
        mime = "application/pdf" if p.suffix == ".pdf" else "image/png"
        files.append(("files", (p.name, p.read_bytes(), mime)))

    resp = client.post(
        "/api/v1/applications/extract",
        data={"application_id": "loan_e2e_001", "use_llm": "false"},
        files=files,
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["application_id"] == "loan_e2e_001"
    assert data["document_count"] == 4
    assert data["duplicate_count"] == 0
    assert data["status"] == "extracted"
    assert data["needs_human_review"] is False
    assert data["warnings"] == []
    assert data["applicant_summary"]["applicant_name"] == "Jordan Vance"
    assert data["applicant_summary"]["masked_id_number"] == "******7712"
    assert data["applicant_summary"]["masked_account_number"] == "************4455"
    assert data["applicant_summary"]["monthly_net_income"] == 6630.0
    assert data["applicant_summary"]["annual_declared_income"] == 102000.0
    assert data["applicant_summary"]["closing_bank_balance"] == 17650.0


def test_upload_inconsistent_package_triggers_review_and_warnings(tmp_path: Path):
    pkg_dirs = generate_default_packages(tmp_path / "gen", seed=42)
    inconsistent_dir = pkg_dirs[1]
    doc_paths = sorted(p for p in inconsistent_dir.iterdir() if p.suffix in {".pdf", ".png"})

    client = _make_client(tmp_path)
    files = []
    for p in doc_paths:
        mime = "application/pdf" if p.suffix == ".pdf" else "image/png"
        files.append(("files", (p.name, p.read_bytes(), mime)))

    resp = client.post(
        "/api/v1/applications/extract",
        data={"application_id": "loan_e2e_002", "use_llm": "false"},
        files=files,
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["application_id"] == "loan_e2e_002"
    assert data["document_count"] == 4
    assert data["status"] == "needs_review"
    assert data["needs_human_review"] is True
    assert len(data["warnings"]) >= 4

    joined = "\n".join(data["warnings"]).lower()
    assert "name mismatch" in joined
    assert "address mismatch" in joined
    assert "7,150.00" in joined
    assert "5,400.00" in joined
    assert "64,800.00" in joined

    # Verify default use_llm=True (falling back cleanly) and ID-first upload order
    id_first_names = [
        "identity_document.png",
        "payslip_oct_2026.pdf",
        "bank_statement_oct_2026.png",
        "itr_fy2025.pdf",
    ]
    ordered_files = []
    for name in id_first_names:
        p = inconsistent_dir / name
        mime = "application/pdf" if p.suffix == ".pdf" else "image/png"
        ordered_files.append(("files", (p.name, p.read_bytes(), mime)))

    resp_default = client.post(
        "/api/v1/applications/extract",
        data={"application_id": "loan_e2e_002_default"},
        files=ordered_files,
    )
    assert resp_default.status_code == 200
    default_data = resp_default.json()
    assert default_data["status"] == "needs_review"
    assert default_data["needs_human_review"] is True
    assert default_data["applicant_summary"]["applicant_name"] == "Maya Lin"
    assert len(default_data["warnings"]) >= 4


def test_upload_rejects_invalid_and_empty_files(tmp_path: Path):
    client = _make_client(tmp_path)

    resp_bad = client.post(
        "/api/v1/applications/extract",
        files=[("files", ("script.sh", b"#!/bin/sh", "text/plain"))],
    )
    assert resp_bad.status_code == 400
    assert "Unsupported file type" in resp_bad.json()["detail"]

    resp_empty = client.post(
        "/api/v1/applications/extract",
        files=[("files", ("empty.pdf", b"", "application/pdf"))],
    )
    assert resp_empty.status_code == 400
    assert "empty" in resp_empty.json()["detail"]
