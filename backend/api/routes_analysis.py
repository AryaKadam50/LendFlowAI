"""Phase 2 Financial Analysis API routes."""
from typing import Optional

from fastapi import APIRouter, Depends, File, Form, Request, UploadFile, status
from pydantic import BaseModel

from backend.agents.financial_analysis import FinancialAnalysisAgent, FinancialAnalysisInput
from backend.agents.intake_ocr import IntakeOCRAgent
from backend.api.routes_extraction import extract_application_documents, get_intake_agent
from backend.config import Settings, get_settings
from backend.models.financial import FinancialAnalysisResult
from backend.models.schemas import ExtractionResponse

router = APIRouter(prefix="/applications", tags=["Financial Analysis"])


class ExtractAndAnalyzeResponse(BaseModel):
    """Combined Phase 1 extraction and Phase 2 financial analysis response."""

    extraction: ExtractionResponse
    financial_analysis: FinancialAnalysisResult


def get_financial_analysis_agent() -> FinancialAnalysisAgent:
    """Dependency provider for FinancialAnalysisAgent."""
    return FinancialAnalysisAgent()


@router.post(
    "/analyze",
    response_model=FinancialAnalysisResult,
    status_code=status.HTTP_200_OK,
    summary="Run Phase 2 deterministic financial analysis on Phase 1 ExtractionResponse",
)
async def analyze_extracted_application(
    extraction: ExtractionResponse,
    agent: FinancialAnalysisAgent = Depends(get_financial_analysis_agent),
) -> FinancialAnalysisResult:
    """Normalize extracted records, analyze cash flows, compute ratios, and engineer risk features."""
    return await agent.run(FinancialAnalysisInput(extraction=extraction))


@router.post(
    "/extract-and-analyze",
    response_model=ExtractAndAnalyzeResponse,
    status_code=status.HTTP_200_OK,
    summary="Upload documents, run Phase 1 Intake/OCR, and run Phase 2 Financial Analysis",
)
async def extract_and_analyze_documents(
    request: Request,
    files: list[UploadFile] = File(..., description="PDFs or scanned images (PNG/JPG/TIFF)"),
    application_id: Optional[str] = Form(default=None),
    use_llm: bool = Form(default=True),
    settings: Settings = Depends(get_settings),
    intake_agent: IntakeOCRAgent = Depends(get_intake_agent),
    analysis_agent: FinancialAnalysisAgent = Depends(get_financial_analysis_agent),
) -> ExtractAndAnalyzeResponse:
    """Convenience end-to-end endpoint chaining Phase 1 extraction into Phase 2 analysis."""
    extraction = await extract_application_documents(
        request=request,
        files=files,
        application_id=application_id,
        use_llm=use_llm,
        settings=settings,
        agent=intake_agent,
    )
    financial_analysis = await analysis_agent.run(FinancialAnalysisInput(extraction=extraction))
    return ExtractAndAnalyzeResponse(
        extraction=extraction,
        financial_analysis=financial_analysis,
    )
