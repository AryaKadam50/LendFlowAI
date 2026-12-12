"""Unit tests for Pydantic extraction schemas and PII masking."""
import pytest
from pydantic import ValidationError

from backend.models.schemas import (
    BankStatementFields,
    IdentityFields,
    ITRFields,
    PayslipFields,
)
from backend.utils.masking import mask_identifier, redact_pii_in_text


def test_sensitive_identifiers_are_always_masked():
    identity = IdentityFields(full_name="Jordan Vance", masked_id_number="DL-9842-7712")
    bank = BankStatementFields(masked_account_number="9845001122334455")
    itr = ITRFields(tax_id_masked="TAX-7741-9920")
    payslip = PayslipFields(employee_id_masked="EMP-3304-8821")

    assert identity.masked_id_number == "******7712"
    assert bank.masked_account_number == "************4455"
    assert itr.tax_id_masked == "*******9920"
    assert payslip.employee_id_masked == "*******8821"
    assert "984500112233" not in (bank.masked_account_number or "")


def test_payslip_rejects_negative_and_inconsistent_net_pay():
    with pytest.raises(ValidationError):
        PayslipFields(gross_pay=-100.0)

    with pytest.raises(ValidationError):
        PayslipFields(gross_pay=5000.0, net_pay=6000.0)


def test_missing_fields_remain_none_and_are_never_invented():
    payslip = PayslipFields(employee_name="Jordan Vance")
    assert payslip.gross_pay is None
    assert payslip.net_pay is None
    assert payslip.employer_name is None


def test_redact_pii_in_text():
    raw = "Account 9845001122334455 SSN 123-45-6789 PAN ABCDE1234F"
    redacted = redact_pii_in_text(raw)
    assert "984500112233" not in redacted
    assert "123-45-" not in redacted
    assert "ABCDE" not in redacted
    assert "4455" in redacted
    assert "6789" in redacted
    assert mask_identifier("12") == "**"
