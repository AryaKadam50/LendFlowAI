"""Structured JSON logging with correlation IDs and PII redaction."""
import logging
from typing import Any, MutableMapping

import structlog

from backend.utils.masking import redact_pii_in_text


def _mask_sensitive_fields(
    logger: Any, method_name: str, event_dict: MutableMapping[str, Any]
) -> MutableMapping[str, Any]:
    """Structlog processor that redacts sensitive strings and account/ID keys."""
    sensitive_keys = {
        "account_number",
        "id_number",
        "ssn",
        "tax_id",
        "password",
        "token",
        "authorization",
    }
    for key, value in list(event_dict.items()):
        if key.lower() in sensitive_keys and isinstance(value, str):
            event_dict[key] = f"****{value[-4:]}" if len(value) > 4 else "****"
        elif isinstance(value, str):
            event_dict[key] = redact_pii_in_text(value)
    return event_dict


def configure_logging(log_level: str = "INFO") -> None:
    """Configure structlog JSON output."""
    logging.basicConfig(
        format="%(message)s",
        level=getattr(logging, log_level.upper(), logging.INFO),
    )
    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            structlog.stdlib.filter_by_level,
            structlog.stdlib.add_logger_name,
            structlog.stdlib.add_log_level,
            structlog.processors.TimeStamper(fmt="iso"),
            _mask_sensitive_fields,
            structlog.processors.StackInfoRenderer(),
            structlog.processors.format_exc_info,
            structlog.processors.JSONRenderer(),
        ],
        context_class=dict,
        logger_factory=structlog.stdlib.LoggerFactory(),
        wrapper_class=structlog.stdlib.BoundLogger,
        cache_logger_on_first_use=True,
    )
