"""Unit tests for OCRProcessor (reusing DocumentProcessor + Tesseract + scanned PDF fallback)."""
from pathlib import Path

import pytest
from PIL import Image

from backend.config import Settings
from backend.ocr.processor import OCRProcessor
from scripts.generate_synthetic_docs import generate_default_packages


@pytest.mark.asyncio
async def test_process_digital_pdf_and_scanned_png(tmp_path: Path):
    pkg_dirs = generate_default_packages(tmp_path, seed=42)
    clean_dir = pkg_dirs[0]

    processor = OCRProcessor()

    pdf_out = await processor.process_file(clean_dir / "payslip_oct_2026.pdf")
    assert pdf_out.file_type == "pdf"
    assert pdf_out.used_ocr is False
    assert pdf_out.ocr_confidence >= 0.95
    assert "Jordan Vance" in pdf_out.full_text
    assert "8,500.00" in pdf_out.full_text

    png_out = await processor.process_file(clean_dir / "identity_document.png")
    assert png_out.file_type == "image"
    assert png_out.used_ocr is True
    assert png_out.ocr_confidence > 0.70
    assert "Jordan Vance" in png_out.full_text


@pytest.mark.asyncio
async def test_scanned_pdf_triggers_ocr_fallback(tmp_path: Path):
    pkg_dirs = generate_default_packages(tmp_path, seed=7)
    png_path = pkg_dirs[0] / "identity_document.png"
    scanned_pdf = tmp_path / "scanned_id.pdf"

    with Image.open(png_path) as img:
        img.convert("RGB").save(scanned_pdf, "PDF", resolution=150.0)

    processor = OCRProcessor()
    out = await processor.process_file(scanned_pdf)
    assert out.file_type == "pdf"
    assert out.used_ocr is True
    assert out.ocr_confidence > 0.65
    assert "Jordan Vance" in out.full_text


@pytest.mark.asyncio
async def test_validation_rejects_missing_empty_oversized_and_bad_ext(tmp_path: Path):
    processor = OCRProcessor(Settings(max_file_size_mb=1))

    with pytest.raises(FileNotFoundError):
        await processor.process_file(tmp_path / "does_not_exist.pdf")

    bad_ext = tmp_path / "malware.exe"
    bad_ext.write_bytes(b"1234")
    with pytest.raises(ValueError, match="Unsupported file format"):
        await processor.process_file(bad_ext)

    empty_pdf = tmp_path / "empty.pdf"
    empty_pdf.write_bytes(b"")
    with pytest.raises(ValueError, match="empty"):
        await processor.process_file(empty_pdf)

    huge_pdf = tmp_path / "huge.pdf"
    huge_pdf.write_bytes(b"0" * (1024 * 1024 + 10))
    with pytest.raises(ValueError, match="exceeds max size"):
        await processor.process_file(huge_pdf)
