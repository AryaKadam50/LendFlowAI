"""Utilities package for the LendFlow AI system."""

__all__ = [
    "DocumentProcessor",
    "RAGSystem",
    "FinancialCalculator",
]


def __getattr__(name: str):
    if name == "DocumentProcessor":
        from .document_processor import DocumentProcessor

        return DocumentProcessor
    if name == "RAGSystem":
        from .rag_system import RAGSystem

        return RAGSystem
    if name == "FinancialCalculator":
        from .financial_calculator import FinancialCalculator

        return FinancialCalculator
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")