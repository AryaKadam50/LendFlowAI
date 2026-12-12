"""Upload-to-extraction API routes."""
import re
import uuid
from pathlib import Path
from typing import List, Optional

import structlog
from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile, status

from backend.agents.intake_ocr import IntakeOCRAgent, IntakeOCRInput
from backend.config import Settings, get_settings
from backend.models.schemas import ExtractionResponse

logger = structlog.get_logger(__name__)

router = APIRouter(prefix="/applications", tags=["Extraction"])

_SAFE_FILENAME_RE = re.compile(r"[^A-Za-z0-9._-]")


def get_intake_agent(settings: Settings = Depends(get_settings)) -> IntakeOCRAgent:
    """Dependency provider for IntakeOCRAgent."""
    return IntakeOCRAgent(settings=settings)


def _sanitize_filename(filename: Optional[str], idx: int) -> str:
    raw = Path(filename or f"document_{idx}.bin").name
    cleaned = _SAFE_FILENAME_RE.sub("_", raw)
    return cleaned or f"document_{idx}.bin"


@router.post(
    "/extract",
    response_model=ExtractionResponse,
    status_code=status.HTTP_200_OK,
    summary="Upload loan package documents and run Intake/OCR extraction",
)
async def extract_application_documents(
    request: Request,
    files: List[UploadFile] = File(..., description="PDFs or scanned images (PNG/JPG/TIFF)"),
    application_id: Optional[str] = Form(default=None),
    use_llm: bool = Form(default=True),
    settings: Settings = Depends(get_settings),
    agent: IntakeOCRAgent = Depends(get_intake_agent),
) -> ExtractionResponse:
    """Validate uploaded documents, run OCR/PDF parsing, and return validated extraction schemas."""
    if not files:
        raise HTTPException(status_code=400, detail="At least one document file is required")

    app_id = application_id.strip() if application_id and application_id.strip() else f"app_{uuid.uuid4().hex[:10]}"
    correlation_id = getattr(request.state, "correlation_id", str(uuid.uuid4()))

    allowed_exts = {ext.lower() for ext in settings.allowed_extensions}
    max_bytes = settings.max_file_size_mb * 1024 * 1024

    app_upload_dir = Path(settings.upload_dir) / app_id
    app_upload_dir.mkdir(parents=True, exist_ok=True)

    saved_paths: List[str] = []
    for idx, upload in enumerate(files):
        safe_name = _sanitize_filename(upload.filename, idx)
        ext = Path(safe_name).suffix.lower()
        if ext not in allowed_exts:
            raise HTTPException(
                status_code=400,
                detail=f"Unsupported file type '{ext}' for '{safe_name}'. Allowed: {sorted(allowed_exts)}",
            )

        content = await upload.read()
        if not content:
            raise HTTPException(status_code=400, detail=f"Uploaded file '{safe_name}' is empty")
        if len(content) > max_bytes:
            raise HTTPException(
                status_code=413,
                detail=f"File '{safe_name}' exceeds maximum size of {settings.max_file_size_mb} MB",
            )

        dest = app_upload_dir / f"{idx:02d}_{safe_name}"
        dest.write_bytes(content)
        saved_paths.append(str(dest))

    logger.info(
        "Running Intake/OCR extraction",
        application_id=app_id,
        file_count=len(saved_paths),
        use_llm=use_llm,
    )
    payload = IntakeOCRInput(
        application_id=app_id,
        correlation_id=correlation_id,
        file_paths=saved_paths,
        use_llm=use_llm,
    )
    return await agent.run(payload)
