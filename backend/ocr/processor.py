"""Document OCR and digital PDF extraction built on src.utils.document_processor."""
import hashlib
import shutil
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import pypdfium2 as pdfium
import pytesseract
import structlog
from PIL import Image, ImageOps
from pydantic import BaseModel, Field
from pytesseract import Output

from backend.config import Settings, get_settings
from src.utils.document_processor import DocumentProcessor

logger = structlog.get_logger(__name__)


class OCRPageResult(BaseModel):
    """Extracted text and OCR confidence for a single document page."""

    page_number: int = Field(ge=1)
    text: str = ""
    word_count: int = Field(default=0, ge=0)
    ocr_confidence: float = Field(ge=0.0, le=1.0)
    used_ocr: bool = False


class OCRDocumentOutput(BaseModel):
    """Normalized document parsing output returned by OCRProcessor."""

    filename: str
    file_path: str
    file_type: str
    file_size_bytes: int = Field(ge=0)
    sha256_hash: str
    page_count: int = Field(ge=1)
    full_text: str
    page_contents: List[OCRPageResult]
    ocr_confidence: float = Field(ge=0.0, le=1.0)
    used_ocr: bool = False
    tables: List[Dict[str, Any]] = Field(default_factory=list)
    warnings: List[str] = Field(default_factory=list)


class OCRProcessor:
    """Validates documents, reuses DocumentProcessor, and adds scanned-PDF OCR + confidence."""

    def __init__(self, settings: Optional[Settings] = None):
        self.settings = settings or get_settings()
        self.base_processor = DocumentProcessor()
        self.allowed_extensions = {ext.lower() for ext in self.settings.allowed_extensions}

    @staticmethod
    def is_tesseract_available() -> bool:
        """Check whether the tesseract binary is available on PATH."""
        return shutil.which("tesseract") is not None

    @staticmethod
    def compute_sha256(file_path: Path) -> str:
        """Compute SHA-256 hex digest for duplicate document detection."""
        digest = hashlib.sha256()
        with open(file_path, "rb") as handle:
            for chunk in iter(lambda: handle.read(65536), b""):
                digest.update(chunk)
        return digest.hexdigest()

    def validate_file(self, file_path: Path) -> Tuple[int, str]:
        """Validate existence, extension, non-emptiness, and max size."""
        if not file_path.exists():
            raise FileNotFoundError(f"File not found: {file_path}")
        ext = file_path.suffix.lower()
        if ext not in self.allowed_extensions:
            raise ValueError(
                f"Unsupported file format '{ext}'. Allowed: {sorted(self.allowed_extensions)}"
            )
        size_bytes = file_path.stat().st_size
        if size_bytes == 0:
            raise ValueError(f"Uploaded file is empty: {file_path.name}")
        max_bytes = self.settings.max_file_size_mb * 1024 * 1024
        if size_bytes > max_bytes:
            raise ValueError(
                f"File '{file_path.name}' exceeds max size of {self.settings.max_file_size_mb} MB"
            )
        return size_bytes, ext

    @staticmethod
    def _preprocess_image(image: Image.Image) -> Image.Image:
        """Normalize color, contrast, and resolution to improve Tesseract OCR accuracy."""
        gray = ImageOps.grayscale(image)
        contrasted = ImageOps.autocontrast(gray)
        width, height = contrasted.size
        if width < 1000:
            scale = 2
            contrasted = contrasted.resize(
                (width * scale, height * scale), Image.Resampling.BICUBIC
            )
        return contrasted

    def _ocr_pil_image(self, image: Image.Image) -> Tuple[str, float]:
        """Run Tesseract OCR on a PIL image and return (text, mean_word_confidence)."""
        prepared = self._preprocess_image(image)
        ocr_lang = self.settings.ocr_language
        text = pytesseract.image_to_string(prepared, lang=ocr_lang, config="--psm 6")
        data = pytesseract.image_to_data(
            prepared, lang=ocr_lang, config="--psm 6", output_type=Output.DICT
        )
        confs: List[float] = []
        for raw_conf, word in zip(data.get("conf", []), data.get("text", [])):
            if not str(word).strip():
                continue
            try:
                val = float(raw_conf)
            except (TypeError, ValueError):
                continue
            if val >= 0:
                confs.append(val / 100.0)
        mean_conf = round(sum(confs) / len(confs), 4) if confs else (0.5 if text.strip() else 0.0)
        return text.strip(), min(max(mean_conf, 0.0), 1.0)

    def _render_pdf_page(self, pdf_path: Path, page_index: int) -> Optional[Image.Image]:
        """Render a PDF page to a PIL image using pypdfium2 (no Poppler dependency)."""
        pdf_doc = pdfium.PdfDocument(str(pdf_path))
        try:
            if page_index >= len(pdf_doc):
                return None
            page = pdf_doc[page_index]
            bitmap = page.render(scale=2.0)
            return bitmap.to_pil()
        finally:
            pdf_doc.close()

    async def process_file(self, file_path: Path | str) -> OCRDocumentOutput:
        """Process PDF or scanned image, reusing DocumentProcessor and falling back to OCR."""
        path = Path(file_path)
        size_bytes, ext = self.validate_file(path)
        sha256_hash = self.compute_sha256(path)
        warnings: List[str] = []

        if ext == ".pdf":
            base_result = await self.base_processor._process_pdf(path)
            raw_pages = base_result.get("page_contents", [])
            page_results: List[OCRPageResult] = []
            used_ocr = False

            for idx, raw_page in enumerate(raw_pages):
                page_num = int(raw_page.get("page_number", idx + 1))
                text = (raw_page.get("text") or "").strip()
                if len(text) >= 40:
                    page_results.append(
                        OCRPageResult(
                            page_number=page_num,
                            text=text,
                            word_count=len(text.split()),
                            ocr_confidence=0.98,
                            used_ocr=False,
                        )
                    )
                else:
                    used_ocr = True
                    rendered = self._render_pdf_page(path, idx)
                    if rendered is not None:
                        ocr_text, ocr_conf = self._ocr_pil_image(rendered)
                    else:
                        ocr_text, ocr_conf = text, 0.2
                    if ocr_conf < 0.6:
                        warnings.append(
                            f"Low OCR confidence ({ocr_conf:.2f}) on PDF page {page_num}"
                        )
                    page_results.append(
                        OCRPageResult(
                            page_number=page_num,
                            text=ocr_text,
                            word_count=len(ocr_text.split()),
                            ocr_confidence=ocr_conf,
                            used_ocr=True,
                        )
                    )

            full_text = "\n".join(p.text for p in page_results if p.text).strip()
            mean_conf = (
                round(sum(p.ocr_confidence for p in page_results) / len(page_results), 4)
                if page_results
                else 0.0
            )
            file_type = "pdf"
        else:
            with Image.open(path) as img:
                ocr_text, ocr_conf = self._ocr_pil_image(img)
            used_ocr = True
            if ocr_conf < 0.6:
                warnings.append(f"Low OCR confidence ({ocr_conf:.2f}) on scanned image")
            page_results = [
                OCRPageResult(
                    page_number=1,
                    text=ocr_text,
                    word_count=len(ocr_text.split()),
                    ocr_confidence=ocr_conf,
                    used_ocr=True,
                )
            ]
            full_text = ocr_text
            mean_conf = ocr_conf
            file_type = "image"

        if not full_text:
            warnings.append("No readable text extracted from document")

        tables = self.base_processor.extract_financial_tables(full_text)
        logger.info(
            "OCRProcessor completed",
            filename=path.name,
            file_type=file_type,
            pages=len(page_results),
            used_ocr=used_ocr,
            ocr_confidence=mean_conf,
            text_length=len(full_text),
        )

        return OCRDocumentOutput(
            filename=path.name,
            file_path=str(path),
            file_type=file_type,
            file_size_bytes=size_bytes,
            sha256_hash=sha256_hash,
            page_count=max(1, len(page_results)),
            full_text=full_text,
            page_contents=page_results,
            ocr_confidence=mean_conf,
            used_ocr=used_ocr,
            tables=tables,
            warnings=warnings,
        )
