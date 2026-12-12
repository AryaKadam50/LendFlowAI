"""PII and sensitive identifier masking helpers."""
import re
from typing import Optional

_SSN_RE = re.compile(r"\b(\d{3})-(\d{2})-(\d{4})\b")
_LONG_DIGITS_RE = re.compile(r"\b\d{8,18}\b")
_PAN_RE = re.compile(r"\b([A-Z]{5})(\d{4})([A-Z])\b")


def mask_identifier(value: Optional[str], visible_tail: int = 4) -> Optional[str]:
    """Mask an account number, tax ID, or government ID keeping only trailing characters."""
    if value is None:
        return None
    cleaned = value.strip()
    if not cleaned:
        return None
    # Strip any already-masked characters to inspect alphanumeric length
    alnum = re.sub(r"[^A-Za-z0-9]", "", cleaned)
    if len(alnum) <= visible_tail:
        return "*" * len(alnum)
    return f"{'*' * max(4, len(alnum) - visible_tail)}{alnum[-visible_tail:]}"


def redact_pii_in_text(text: str) -> str:
    """Redact common sensitive identifiers from free text before logging."""
    if not text:
        return text
    redacted = _SSN_RE.sub(r"***-**-\3", text)
    redacted = _PAN_RE.sub(r"*****\2\3", redacted)

    def _mask_digits(match: re.Match[str]) -> str:
        raw = match.group(0)
        return f"{'*' * (len(raw) - 4)}{raw[-4:]}"

    return _LONG_DIGITS_RE.sub(_mask_digits, redacted)
