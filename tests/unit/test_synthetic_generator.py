"""Unit tests for the synthetic loan-document generator."""
import json
from pathlib import Path

from scripts.generate_synthetic_docs import generate_default_packages


def test_generates_clean_and_inconsistent_packages(tmp_path: Path):
    pkg_dirs = generate_default_packages(tmp_path, seed=42)
    assert len(pkg_dirs) == 2

    clean_dir, bad_dir = pkg_dirs
    assert (clean_dir / "identity_document.png").stat().st_size > 1000
    assert (clean_dir / "payslip_oct_2026.pdf").stat().st_size > 500
    assert (clean_dir / "bank_statement_oct_2026.pdf").stat().st_size > 500
    assert (clean_dir / "itr_fy2025.pdf").stat().st_size > 500

    assert (bad_dir / "identity_document.png").stat().st_size > 1000
    assert (bad_dir / "bank_statement_oct_2026.png").stat().st_size > 1000

    manifest = json.loads((bad_dir / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["synthetic"] is True
    assert len(manifest["spec"]["injected_inconsistencies"]) == 3


def test_synthetic_generator_is_reproducible_with_seed(tmp_path: Path):
    dir_a = tmp_path / "run_a"
    dir_b = tmp_path / "run_b"
    generate_default_packages(dir_a, seed=99)
    generate_default_packages(dir_b, seed=99)

    png_a = (dir_a / "pkg_clean_001" / "identity_document.png").read_bytes()
    png_b = (dir_b / "pkg_clean_001" / "identity_document.png").read_bytes()
    assert png_a == png_b
