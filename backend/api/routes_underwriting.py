"""Phase C End-to-End Multi-Agent Underwriting API route."""
import uuid
from pathlib import Path
from typing import List, Optional

import structlog
from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile, status

from backend.api.routes_extraction import _sanitize_filename
from backend.config import Settings, get_settings
from backend.models.underwriting import LoanRequestContext, UnderwritingReport
from backend.orchestrator.underwriting_orchestrator import UnderwritingOrchestrator

logger = structlog.get_logger(__name__)

router = APIRouter(prefix="/applications", tags=["Underwriting"])


def get_underwriting_orchestrator(
    settings: Settings = Depends(get_settings),
) -> UnderwritingOrchestrator:
    """Dependency provider for UnderwritingOrchestrator."""
    return UnderwritingOrchestrator(settings=settings)


@router.post(
    "/underwrite",
    response_model=UnderwritingReport,
    status_code=status.HTTP_200_OK,
    summary="Run full multi-agent underwriting workflow on uploaded loan documents",
)
async def underwrite_application(
    request: Request,
    files: List[UploadFile] = File(..., description="PDFs or scanned images (PNG/JPG/TIFF)"),
    application_id: Optional[str] = Form(default=None),
    use_llm: bool = Form(default=True),
    requested_loan_amount: Optional[float] = Form(default=None),
    loan_purpose: Optional[str] = Form(default=None),
    term_months: Optional[int] = Form(default=None),
    monte_carlo_seed: int = Form(default=42),
    settings: Settings = Depends(get_settings),
    orchestrator: UnderwritingOrchestrator = Depends(get_underwriting_orchestrator),
) -> UnderwritingReport:
    """Validate uploaded documents and run all 5 collaborating underwriting agents sequentially."""
    if not files:
        raise HTTPException(status_code=400, detail="At least one document file is required")

    app_id = (
        application_id.strip()
        if application_id and application_id.strip()
        else f"uw_{uuid.uuid4().hex[:10]}"
    )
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

    loan_ctx: Optional[LoanRequestContext] = None
    if requested_loan_amount is not None or loan_purpose is not None or term_months is not None:
        loan_ctx = LoanRequestContext(
            requested_loan_amount=requested_loan_amount,
            loan_purpose=loan_purpose,
            term_months=term_months,
        )

    logger.info(
        "Starting multi-agent underwriting workflow",
        application_id=app_id,
        file_count=len(saved_paths),
        use_llm=use_llm,
    )
    return await orchestrator.run(
        file_paths=saved_paths,
        application_id=app_id,
        correlation_id=correlation_id,
        loan_request=loan_ctx,
        use_llm=use_llm,
        monte_carlo_seed=monte_carlo_seed,
    )
