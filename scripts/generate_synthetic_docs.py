#!/usr/bin/env python3
"""Generate synthetic loan application packages (PDFs and noisy PNG scans) for testing.

All entities, names, addresses, and account/ID numbers are 100% synthetic.
"""
import argparse
import json
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Dict, List

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont
from reportlab.lib.pagesizes import LETTER
from reportlab.pdfgen import canvas


@dataclass
class SyntheticPackageSpec:
    """Specification for one synthetic loan application package."""

    package_id: str
    applicant_name: str
    dob: str
    id_number: str
    address: str
    employer: str
    employee_id: str
    gross_monthly_pay: float
    tax_deductions: float
    net_monthly_pay: float
    ytd_gross: float
    bank_name: str
    bank_account: str
    bank_holder_name: str
    bank_address: str
    bank_opening_balance: float
    bank_salary_credit: float
    bank_other_debits: float
    itr_gross_annual: float
    itr_taxable_income: float
    itr_tax_paid: float
    scan_bank_statement: bool = False
    injected_inconsistencies: List[str] = None  # type: ignore[assignment]
    custom_transactions: List[str] | None = None
    custom_total_credits: float | None = None

    def __post_init__(self) -> None:
        if self.injected_inconsistencies is None:
            self.injected_inconsistencies = []


def _load_font(size: int = 20) -> ImageFont.ImageFont | ImageFont.FreeTypeFont:
    candidates = [
        "/System/Library/Fonts/Menlo.ttc",
        "/System/Library/Fonts/Helvetica.ttc",
        "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    ]
    for path in candidates:
        if Path(path).exists():
            try:
                return ImageFont.truetype(path, size=size)
            except OSError:
                continue
    return ImageFont.load_default()


def _apply_scan_noise(image: Image.Image, rng: np.random.Generator, angle: float = 0.8) -> Image.Image:
    """Apply mild realistic scanner artifacts: slight tilt, speckle noise, and subtle blur."""
    rotated = image.rotate(angle, resample=Image.Resampling.BICUBIC, expand=True, fillcolor=248)
    arr = np.array(rotated, dtype=np.float32)
    noise = rng.normal(loc=0.0, scale=4.5, size=arr.shape)
    noisy = np.clip(arr + noise, 0, 255).astype(np.uint8)
    out = Image.fromarray(noisy, mode=rotated.mode)
    return out.filter(ImageFilter.GaussianBlur(radius=0.35))


def _write_pdf_lines(output_path: Path, title: str, lines: List[str]) -> None:
    """Render a clean multi-line synthetic digital PDF document."""
    c = canvas.Canvas(str(output_path), pagesize=LETTER)
    width, height = LETTER
    y = height - 56

    c.setFont("Helvetica-Bold", 15)
    c.drawString(54, y, title)
    y -= 18
    c.setFont("Helvetica", 8)
    c.drawString(54, y, "SYNTHETIC SAMPLE DOCUMENT - FOR TESTING ONLY (NOT REAL PII)")
    y -= 24

    c.setFont("Helvetica", 11)
    for line in lines:
        if y < 60:
            c.showPage()
            y = height - 56
            c.setFont("Helvetica", 11)
        c.drawString(54, y, line)
        y -= 18

    c.save()


def _render_text_scan_png(
    output_path: Path,
    title: str,
    lines: List[str],
    rng: np.random.Generator,
    angle: float = 0.7,
    size: tuple[int, int] = (1400, 950),
) -> None:
    """Render a synthetic scanned document PNG with realistic scanner noise."""
    img = Image.new("L", size, color=250)
    draw = ImageDraw.Draw(img)
    title_font = _load_font(30)
    body_font = _load_font(22)
    small_font = _load_font(16)

    draw.rectangle([(30, 30), (size[0] - 30, size[1] - 30)], outline=60, width=3)
    draw.text((55, 50), title, fill=15, font=title_font)
    draw.text(
        (55, 92),
        "SYNTHETIC SAMPLE DOCUMENT - FOR TESTING ONLY",
        fill=90,
        font=small_font,
    )
    draw.line([(50, 125), (size[0] - 50, 125)], fill=80, width=2)

    y = 155
    for line in lines:
        draw.text((60, y), line, fill=20, font=body_font)
        y += 42

    noisy = _apply_scan_noise(img, rng=rng, angle=angle)
    noisy.save(output_path, format="PNG")


def generate_package(spec: SyntheticPackageSpec, base_dir: Path, rng: np.random.Generator) -> Path:
    """Generate a full synthetic loan application folder and manifest."""
    pkg_dir = base_dir / spec.package_id
    pkg_dir.mkdir(parents=True, exist_ok=True)

    # 1. Scanned Identity Document (PNG)
    id_lines = [
        "Document Type: Driver License",
        f"Full Name: {spec.applicant_name}",
        f"Date of Birth: {spec.dob}",
        f"ID Number: {spec.id_number}",
        f"Address: {spec.address}",
        "Expiry Date: 2030-08-15",
        "Issuing Authority: Synthetic State DMV",
    ]
    _render_text_scan_png(
        pkg_dir / "identity_document.png",
        title="IDENTITY CARD / DRIVER LICENSE",
        lines=id_lines,
        rng=rng,
        angle=0.8,
        size=(1350, 620),
    )

    # 2. Digital Payslip (PDF)
    payslip_lines = [
        f"Employee Name: {spec.applicant_name}",
        f"Employer Name: {spec.employer}",
        f"Employee ID: {spec.employee_id}",
        "Pay Period: 2026-10-01 to 2026-10-31",
        "Pay Date: 2026-10-31",
        f"Gross Pay: ${spec.gross_monthly_pay:,.2f}",
        f"Tax Deductions: ${spec.tax_deductions:,.2f}",
        f"Net Pay: ${spec.net_monthly_pay:,.2f}",
        f"YTD Gross: ${spec.ytd_gross:,.2f}",
    ]
    _write_pdf_lines(
        pkg_dir / "payslip_oct_2026.pdf",
        title="EMPLOYEE PAYSLIP / EARNINGS STATEMENT",
        lines=payslip_lines,
    )

    # 3. Bank Statement (PDF or noisy scanned PNG)
    total_credits = (
        spec.custom_total_credits if spec.custom_total_credits is not None else spec.bank_salary_credit
    )
    closing_bal = round(
        spec.bank_opening_balance + total_credits - spec.bank_other_debits, 2
    )
    tx_lines = spec.custom_transactions or [
        f"2026-10-31 Salary Direct Deposit {spec.employer} CREDIT ${spec.bank_salary_credit:,.2f}",
        "2026-10-15 Commercial Office Lease DEBIT $1,850.00",
        f"2026-10-05 Utilities and Operations DEBIT ${max(0.0, spec.bank_other_debits - 1850.0):,.2f}",
    ]
    bank_lines = [
        f"Bank Name: {spec.bank_name}",
        f"Account Holder: {spec.bank_holder_name}",
        f"Account Number: {spec.bank_account}",
        f"Address: {spec.bank_address}",
        "Statement Period: 2026-10-01 to 2026-10-31",
        f"Opening Balance: ${spec.bank_opening_balance:,.2f}",
        f"Total Credits: ${total_credits:,.2f}",
        f"Total Debits: ${spec.bank_other_debits:,.2f}",
        f"Closing Balance: ${closing_bal:,.2f}",
        "",
        "Transaction History:",
        *tx_lines,
    ]
    if spec.scan_bank_statement:
        _render_text_scan_png(
            pkg_dir / "bank_statement_oct_2026.png",
            title="BANK STATEMENT - STATEMENT OF ACCOUNT",
            lines=bank_lines,
            rng=rng,
            angle=-0.6,
            size=(1500, 920),
        )
    else:
        _write_pdf_lines(
            pkg_dir / "bank_statement_oct_2026.pdf",
            title="BANK STATEMENT - STATEMENT OF ACCOUNT",
            lines=bank_lines,
        )

    # 4. ITR-Style Annual Tax Return Summary (PDF)
    itr_lines = [
        f"Taxpayer Name: {spec.applicant_name}",
        "Tax ID: TAX-7741-9920",
        "Assessment Year: 2025-2026",
        f"Employer Name: {spec.employer}",
        f"Address: {spec.address}",
        f"Gross Annual Income: ${spec.itr_gross_annual:,.2f}",
        f"Taxable Income: ${spec.itr_taxable_income:,.2f}",
        f"Total Tax Paid: ${spec.itr_tax_paid:,.2f}",
        "Filing Date: 2026-04-12",
    ]
    _write_pdf_lines(
        pkg_dir / "itr_fy2025.pdf",
        title="INCOME TAX RETURN (ITR) ACKNOWLEDGEMENT",
        lines=itr_lines,
    )

    manifest: Dict[str, Any] = {
        "synthetic": True,
        "spec": asdict(spec),
        "expected_closing_balance": closing_bal,
    }
    (pkg_dir / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return pkg_dir


def generate_default_packages(output_dir: Path, seed: int = 42) -> List[Path]:
    """Generate clean and inconsistent synthetic loan application packages."""
    rng = np.random.default_rng(seed)

    clean_spec = SyntheticPackageSpec(
        package_id="pkg_clean_001",
        applicant_name="Jordan Vance",
        dob="1989-04-18",
        id_number="DL-9842-7712",
        address="415 Meadowbrook Lane, Austin, TX 78704",
        employer="Apex Precision Tech Ltd",
        employee_id="EMP-3304-8821",
        gross_monthly_pay=8500.00,
        tax_deductions=1870.00,
        net_monthly_pay=6630.00,
        ytd_gross=85000.00,
        bank_name="Meridian Community Bank",
        bank_account="9845001122334455",
        bank_holder_name="Jordan Vance",
        bank_address="415 Meadowbrook Lane, Austin, TX 78704",
        bank_opening_balance=14200.00,
        bank_salary_credit=6630.00,
        bank_other_debits=3180.00,
        itr_gross_annual=102000.00,
        itr_taxable_income=88400.00,
        itr_tax_paid=19448.00,
        scan_bank_statement=False,
        injected_inconsistencies=[],
    )

    inconsistent_spec = SyntheticPackageSpec(
        package_id="pkg_inconsistent_002",
        applicant_name="Maya Lin",
        dob="1991-11-03",
        id_number="DL-5519-3308",
        address="742 Oakridge Ave, Austin, TX 78701",
        employer="Solstice Logistics Corp",
        employee_id="EMP-1102-4490",
        gross_monthly_pay=9200.00,
        tax_deductions=2050.00,
        net_monthly_pay=7150.00,
        ytd_gross=92000.00,
        bank_name="Horizon Trust Bank",
        bank_account="4411998877662211",
        bank_holder_name="Maya Lin-Carter",
        bank_address="190 Pinecrest Blvd, Dallas, TX 75201",
        bank_opening_balance=8400.00,
        bank_salary_credit=5400.00,
        bank_other_debits=2950.00,
        itr_gross_annual=64800.00,
        itr_taxable_income=55200.00,
        itr_tax_paid=11040.00,
        scan_bank_statement=True,
        injected_inconsistencies=[
            "name_mismatch: ID/Payslip 'Maya Lin' vs Bank Statement 'Maya Lin-Carter'",
            "address_mismatch: ID '742 Oakridge Ave, Austin' vs Bank Statement '190 Pinecrest Blvd, Dallas'",
            "income_mismatch: Payslip net pay $7,150.00 vs Bank salary credit $5,400.00 and ITR annual $64,800.00",
        ],
    )

    return [
        generate_package(clean_spec, output_dir, rng),
        generate_package(inconsistent_spec, output_dir, rng),
    ]


def generate_high_debt_package(output_dir: Path, seed: int = 42) -> Path:
    """Generate a synthetic high-debt package with EMI loans, card bill + itemized retail, refund, transfer, and one-off debit."""
    rng = np.random.default_rng(seed + 100)
    high_debt_spec = SyntheticPackageSpec(
        package_id="pkg_high_debt_003",
        applicant_name="Devon Patel",
        dob="1986-07-22",
        id_number="DL-7120-6634",
        address="880 Harbor View Rd, Seattle, WA 98101",
        employer="Cascade Robotics Inc",
        employee_id="EMP-9021-5512",
        gross_monthly_pay=8800.00,
        tax_deductions=2000.00,
        net_monthly_pay=6800.00,
        ytd_gross=88000.00,
        bank_name="Pacific Crest Bank",
        bank_account="5522889911007733",
        bank_holder_name="Devon Patel",
        bank_address="880 Harbor View Rd, Seattle, WA 98101",
        bank_opening_balance=4200.00,
        bank_salary_credit=6800.00,
        bank_other_debits=10780.00,
        itr_gross_annual=105600.00,
        itr_taxable_income=91000.00,
        itr_tax_paid=21500.00,
        scan_bank_statement=False,
        custom_total_credits=9170.00,
        custom_transactions=[
            "2026-10-31 Salary Direct Deposit Cascade Robotics Inc CREDIT $6,800.00",
            "2026-10-20 Freelance Consulting Deposit CREDIT $950.00",
            "2026-10-18 Tax Refund Deposit CREDIT $420.00",
            "2026-10-12 Internal Transfer from Savings CREDIT $1,000.00",
            "2026-10-05 Auto Loan EMI DEBIT $1,450.00",
            "2026-10-08 Business Term Loan Installment DEBIT $2,550.00",
            "2026-10-10 Credit Card Payment DEBIT $650.00",
            "2026-10-14 Apartment Rent Lease DEBIT $1,700.00",
            "2026-10-16 Card Purchase Retail Store DEBIT $480.00",
            "2026-10-22 One-Time Equipment Purchase DEBIT $3,750.00",
            "2026-10-25 Misc Counter Withdrawal DEBIT $200.00",
        ],
    )
    return generate_package(high_debt_spec, output_dir, rng)


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate synthetic LendFlow AI loan packages.")
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=Path("data/synthetic"),
        help="Output directory for generated synthetic packages",
    )
    parser.add_argument("--seed", type=int, default=42, help="Random seed for scan noise")
    args = parser.parse_args()

    dirs = generate_default_packages(args.output_dir, seed=args.seed)
    dirs.append(generate_high_debt_package(args.output_dir, seed=args.seed))
    for d in dirs:
        print(f"Generated synthetic package: {d}")


if __name__ == "__main__":
    main()
