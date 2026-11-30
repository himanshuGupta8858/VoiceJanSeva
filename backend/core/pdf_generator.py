"""ReportLab Pre-Filled CSC Application & Color-Coded Document Readiness PDF generator."""

from __future__ import annotations

from datetime import datetime, timezone
from io import BytesIO
from typing import Any
from xml.sax.saxutils import escape

from reportlab.graphics.barcode import qr
from reportlab.graphics.shapes import Drawing
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import (
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)

from backend.core.models import (
    DocumentReadinessItem,
    SessionSnapshot,
    mask_bank_account,
)


def _latin_safe(value: Any, fallback: str = "N/A") -> str:
    """Keep strictly printable ASCII/Latin-1 text so Helvetica never renders glyph boxes."""
    raw = str(value if value is not None else "").strip()
    if not raw:
        return fallback
    ascii_only = raw.encode("ascii", errors="ignore").decode("ascii").strip()
    # Collapse repeated whitespace left after stripping non-ASCII glyphs
    cleaned = " ".join(ascii_only.split())
    return cleaned if cleaned else fallback


def _safe_para(text: Any, style: ParagraphStyle, fallback: str = "N/A") -> Paragraph:
    """Escape XML special chars after Latin-safe sanitization."""
    return Paragraph(escape(_latin_safe(text, fallback=fallback)), style)


def _format_inr(amount: int) -> str:
    return f"INR {amount:,}"


def _resolve_target_scheme_title(
    session: SessionSnapshot, scheme_id: str | None
) -> str:
    eligible = session.eligibility.eligible
    target_id = (
        scheme_id
        or session.secondary_pdf_scheme_id
        or session.selected_scheme_id
    )
    if target_id:
        for item in eligible:
            if item.scheme_id == target_id:
                return _latin_safe(item.name_en)
    if eligible:
        return _latin_safe(eligible[0].name_en)
    return "Government Welfare Scheme Application"


def _collect_checklist(
    session: SessionSnapshot,
) -> list[DocumentReadinessItem]:
    if session.eligibility.document_readiness:
        return session.eligibility.document_readiness

    available_set = {d.strip().lower() for d in session.profile.available_docs}
    items: dict[str, DocumentReadinessItem] = {}
    for scheme in session.eligibility.eligible:
        for doc in scheme.required_docs:
            is_avail = doc.id.lower() in available_set
            if doc.id not in items:
                items[doc.id] = DocumentReadinessItem(
                    doc_id=doc.id,
                    name_en=doc.name_en,
                    name_hi=doc.name_hi,
                    available=is_avail,
                    status_color="green" if is_avail else "red",
                    required_for_schemes=[scheme.scheme_id],
                )
            elif scheme.scheme_id not in items[doc.id].required_for_schemes:
                items[doc.id].required_for_schemes.append(scheme.scheme_id)
    return list(items.values())


def _build_qr_drawing(qr_value: str, size_mm: float = 22.0) -> Drawing:
    """Build a crisp vector ReportLab QR code Drawing without external dependencies."""
    widget = qr.QrCodeWidget(qr_value)
    bounds = widget.getBounds()
    width = max(1.0, bounds[2] - bounds[0])
    height = max(1.0, bounds[3] - bounds[1])
    size = size_mm * mm
    drawing = Drawing(size, size, transform=[size / width, 0, 0, size / height, 0, 0])
    drawing.add(widget)
    return drawing


def generate_csc_pdf(
    session: SessionSnapshot,
    scheme_id: str | None = None,
    *,
    receipt_url: str | None = None,
) -> bytes:
    """Generate a print-ready A4 Pre-filled CSC PDF with scannable QR and green/red Checklist."""
    buffer = BytesIO()
    doc = SimpleDocTemplate(
        buffer,
        pagesize=A4,
        leftMargin=16 * mm,
        rightMargin=16 * mm,
        topMargin=12 * mm,
        bottomMargin=12 * mm,
        title="VoiceJanSeva Pre-Filled CSC Application",
    )

    styles = getSampleStyleSheet()
    title_style = ParagraphStyle(
        "VjsTitle",
        parent=styles["Heading1"],
        fontName="Helvetica-Bold",
        fontSize=15,
        leading=19,
        textColor=colors.HexColor("#0F172A"),
        spaceAfter=4,
    )
    subtitle_style = ParagraphStyle(
        "VjsSubtitle",
        parent=styles["Normal"],
        fontName="Helvetica",
        fontSize=9,
        leading=12,
        textColor=colors.HexColor("#475569"),
        spaceAfter=8,
    )
    section_style = ParagraphStyle(
        "VjsSection",
        parent=styles["Heading2"],
        fontName="Helvetica-Bold",
        fontSize=11,
        leading=14,
        textColor=colors.HexColor("#1E3A8A"),
        spaceBefore=8,
        spaceAfter=4,
    )
    cell_style = ParagraphStyle(
        "VjsCell",
        parent=styles["Normal"],
        fontName="Helvetica",
        fontSize=8.5,
        leading=11,
        textColor=colors.HexColor("#0F172A"),
    )
    cell_bold = ParagraphStyle(
        "VjsCellBold",
        parent=cell_style,
        fontName="Helvetica-Bold",
    )
    green_badge_style = ParagraphStyle(
        "VjsGreen",
        parent=cell_bold,
        textColor=colors.HexColor("#166534"),
    )
    red_badge_style = ParagraphStyle(
        "VjsRed",
        parent=cell_bold,
        textColor=colors.HexColor("#991B1B"),
    )

    qr_caption_style = ParagraphStyle(
        "VjsQrCaption",
        parent=styles["Normal"],
        fontName="Helvetica-Bold",
        fontSize=6.5,
        leading=8,
        alignment=1,
        textColor=colors.HexColor("#1E3A8A"),
    )

    elements: list[Any] = []
    now_utc = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    target_scheme_title = _resolve_target_scheme_title(session, scheme_id)
    app_ref = session.submitted_application_id or "CSC-HANDOFF-PENDING"
    qr_target = (receipt_url or f"/api/sessions/{session.session_id}/csc-receipt").strip()
    qr_drawing = _build_qr_drawing(qr_target, size_mm=22.0)

    # 1. Header & Top-Right QR Verification Block
    header_left = [
        Paragraph(
            "VoiceJanSeva - CSC Pre-Filled Application &amp; Readiness Summary",
            title_style,
        ),
        _safe_para(
            f"Primary CSC / Handoff Scheme: {target_scheme_title} | Generated: {now_utc}",
            subtitle_style,
        ),
    ]
    qr_inner = Table(
        [
            [qr_drawing],
            [Paragraph("Scan at CSC for Live Status &amp; Audio Brief", qr_caption_style)],
        ],
        colWidths=[34 * mm],
    )
    qr_inner.setStyle(
        TableStyle(
            [
                ("ALIGN", (0, 0), (-1, -1), "CENTER"),
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ("TOPPADDING", (0, 0), (-1, -1), 1),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 1),
                ("LEFTPADDING", (0, 0), (-1, -1), 2),
                ("RIGHTPADDING", (0, 0), (-1, -1), 2),
            ]
        )
    )
    header_table = Table(
        [[header_left, qr_inner]],
        colWidths=[142 * mm, 36 * mm],
    )
    header_table.setStyle(
        TableStyle(
            [
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("BOX", (1, 0), (1, 0), 0.6, colors.HexColor("#CBD5E1")),
                ("BACKGROUND", (1, 0), (1, 0), colors.HexColor("#F8FAFC")),
                ("LEFTPADDING", (0, 0), (0, 0), 0),
                ("RIGHTPADDING", (0, 0), (0, 0), 6),
                ("TOPPADDING", (0, 0), (-1, -1), 2),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 2),
            ]
        )
    )
    elements.append(header_table)
    elements.append(Spacer(1, 2.5 * mm))

    consent_status = (
        f"GRANTED ({_latin_safe(session.consent_timestamp, 'Timestamp Recorded')})"
        if session.consent_granted
        else "NOT GRANTED"
    )
    meta_rows = [
        [
            Paragraph("<b>SewaSetu / CSC Reference ID</b>", cell_bold),
            _safe_para(app_ref, cell_style),
            Paragraph("<b>Session ID</b>", cell_bold),
            _safe_para(session.session_id[:18], cell_style),
        ],
        [
            Paragraph("<b>DPDP Verbal Consent</b>", cell_bold),
            _safe_para(consent_status, cell_style),
            Paragraph("<b>Language / Dialect</b>", cell_bold),
            _safe_para(session.language, cell_style),
        ],
    ]
    meta_table = Table(meta_rows, colWidths=[42 * mm, 48 * mm, 36 * mm, 52 * mm])
    meta_table.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#F8FAFC")),
                ("BOX", (0, 0), (-1, -1), 0.6, colors.HexColor("#CBD5E1")),
                ("INNERGRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#E2E8F0")),
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ("TOPPADDING", (0, 0), (-1, -1), 4),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
            ]
        )
    )
    elements.append(meta_table)
    elements.append(Spacer(1, 4 * mm))

    # 2. Citizen Profile & Masked Banking Table
    elements.append(Paragraph("1. Citizen Profile &amp; Verified Banking Details", section_style))
    p = session.profile
    masked_acc = (
        mask_bank_account(p.bank_account_masked)
        if p.bank_account_masked
        else "Not Provided"
    )
    ekyc_text = (
        f"VERIFIED - {p.ekyc_reference or '[Aadhaar Redacted]'}"
        if session.ekyc_verified or p.ekyc_verified
        else "PENDING - [Aadhaar Redacted]"
    )
    age_text = (
        f"{p.age} yrs (Estimated)" if p.age is not None and p.age_estimated else (f"{p.age} yrs" if p.age is not None else "N/A")
    )
    land_text = (
        f"Yes ({p.land_hectares or 0} ha)"
        if p.owns_agricultural_land is True
        else ("No" if p.owns_agricultural_land is False else "Not Specified")
    )

    profile_rows = [
        [
            Paragraph("<b>Applicant Name</b>", cell_bold),
            _safe_para(p.name, cell_style, "To Be Filled"),
            Paragraph("<b>Mobile Number</b>", cell_bold),
            _safe_para(p.mobile, cell_style, "To Be Filled"),
        ],
        [
            Paragraph("<b>Date of Birth</b>", cell_bold),
            _safe_para(p.dob, cell_style, "To Be Filled"),
            Paragraph("<b>Age / Gender</b>", cell_bold),
            _safe_para(f"{age_text} / {p.gender.upper()}", cell_style),
        ],
        [
            Paragraph("<b>Marital Status</b>", cell_bold),
            _safe_para(p.marital_status.upper(), cell_style),
            Paragraph("<b>Husband / Spouse</b>", cell_bold),
            _safe_para(p.husband_name, cell_style, "N/A"),
        ],
        [
            Paragraph("<b>State &amp; District</b>", cell_bold),
            _safe_para(f"{_latin_safe(p.state, 'N/A')} / {_latin_safe(p.district, 'N/A')}", cell_style),
            Paragraph("<b>Block &amp; Village</b>", cell_bold),
            _safe_para(f"{_latin_safe(p.block, 'N/A')} / {_latin_safe(p.village, 'N/A')}", cell_style),
        ],
        [
            Paragraph("<b>Annual Income</b>", cell_bold),
            _safe_para(_format_inr(p.annual_income_inr) if p.annual_income_inr is not None else "N/A", cell_style),
            Paragraph("<b>Occupation / Land</b>", cell_bold),
            _safe_para(f"{p.occupation} | Land: {land_text}", cell_style),
        ],
        [
            Paragraph("<b>Bank &amp; IFSC</b>", cell_bold),
            _safe_para(f"{_latin_safe(p.bank_name, 'Bank')} ({_latin_safe(p.ifsc, 'Pending')})", cell_style),
            Paragraph("<b>Account (Masked)</b>", cell_bold),
            _safe_para(masked_acc, cell_style),
        ],
        [
            Paragraph("<b>eKYC Reference</b>", cell_bold),
            _safe_para(ekyc_text, cell_style),
            Paragraph("<b>Ration Card</b>", cell_bold),
            _safe_para("Yes" if p.has_ration_card is True else ("No" if p.has_ration_card is False else "Not Specified"), cell_style),
        ],
    ]
    profile_table = Table(profile_rows, colWidths=[34 * mm, 55 * mm, 36 * mm, 53 * mm])
    profile_table.setStyle(
        TableStyle(
            [
                ("BOX", (0, 0), (-1, -1), 0.6, colors.HexColor("#94A3B8")),
                ("INNERGRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#CBD5E1")),
                ("BACKGROUND", (0, 0), (0, -1), colors.HexColor("#F1F5F9")),
                ("BACKGROUND", (2, 0), (2, -1), colors.HexColor("#F1F5F9")),
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ("TOPPADDING", (0, 0), (-1, -1), 4),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
            ]
        )
    )
    elements.append(profile_table)
    elements.append(Spacer(1, 4 * mm))

    # 3. Matched Schemes & Annual Benefit Table
    elements.append(Paragraph("2. Deterministic Eligible Schemes &amp; Annual Benefits", section_style))
    scheme_rows: list[list[Any]] = [
        [
            Paragraph("<b>Scheme Name</b>", cell_bold),
            Paragraph("<b>Level</b>", cell_bold),
            Paragraph("<b>Channel</b>", cell_bold),
            Paragraph("<b>Annual Benefit</b>", cell_bold),
        ]
    ]
    for item in session.eligibility.eligible:
        scheme_rows.append(
            [
                _safe_para(item.name_en, cell_style),
                _safe_para(f"{item.level.upper()} ({item.state})", cell_style),
                _safe_para(item.submission_mode, cell_style),
                _safe_para(_format_inr(item.annual_benefit_inr), cell_bold),
            ]
        )
    scheme_rows.append(
        [
            Paragraph("<b>Total Combined Annual Benefit Potential</b>", cell_bold),
            Paragraph("", cell_style),
            Paragraph("", cell_style),
            _safe_para(_format_inr(session.eligibility.total_annual_benefit_inr), cell_bold),
        ]
    )
    scheme_table = Table(scheme_rows, colWidths=[82 * mm, 32 * mm, 30 * mm, 34 * mm])
    scheme_table.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1E3A8A")),
                ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                ("BACKGROUND", (0, -1), (-1, -1), colors.HexColor("#EFF6FF")),
                ("BOX", (0, 0), (-1, -1), 0.6, colors.HexColor("#94A3B8")),
                ("INNERGRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#CBD5E1")),
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ("TOPPADDING", (0, 0), (-1, -1), 4),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
            ]
        )
    )
    # Fix header paragraph text color to white explicitly
    header_white = ParagraphStyle("VjsHdr", parent=cell_bold, textColor=colors.white)
    scheme_rows[0] = [
        Paragraph("Scheme Name", header_white),
        Paragraph("Level", header_white),
        Paragraph("Channel", header_white),
        Paragraph("Annual Benefit", header_white),
    ]
    scheme_table = Table(scheme_rows, colWidths=[82 * mm, 32 * mm, 30 * mm, 34 * mm])
    scheme_table.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1E3A8A")),
                ("BACKGROUND", (0, -1), (-1, -1), colors.HexColor("#EFF6FF")),
                ("BOX", (0, 0), (-1, -1), 0.6, colors.HexColor("#94A3B8")),
                ("INNERGRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#CBD5E1")),
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ("TOPPADDING", (0, 0), (-1, -1), 4),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
            ]
        )
    )
    elements.append(scheme_table)

    if session.eligibility.excluded:
        elements.append(Spacer(1, 2.5 * mm))
        elements.append(Paragraph("<b>Mutual-Exclusion Audit (Single-Pension Rule):</b>", cell_bold))
        for ex in session.eligibility.excluded:
            elements.append(
                _safe_para(
                    f"- {ex.name_en}: {ex.exclusion_reason_en or 'Excluded in favor of higher benefit scheme.'}",
                    cell_style,
                )
            )

    elements.append(Spacer(1, 4 * mm))

    # 4. Color-Coded Document Readiness Checklist
    elements.append(Paragraph("3. Color-Coded Document Readiness Checklist", section_style))
    checklist = _collect_checklist(session)
    doc_rows: list[list[Any]] = [
        [
            Paragraph("Document Required", header_white),
            Paragraph("Required For Schemes", header_white),
            Paragraph("Readiness Status", header_white),
        ]
    ]
    doc_style_cmds: list[Any] = [
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#0F172A")),
        ("BOX", (0, 0), (-1, -1), 0.6, colors.HexColor("#94A3B8")),
        ("INNERGRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#CBD5E1")),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("TOPPADDING", (0, 0), (-1, -1), 4),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
    ]

    if not checklist:
        doc_rows.append(
            [
                Paragraph("Aadhaar Card / Bank Passbook", cell_style),
                Paragraph("General Verification", cell_style),
                Paragraph("CHECK AT CSC", red_badge_style),
            ]
        )
        doc_style_cmds.append(("BACKGROUND", (2, 1), (2, 1), colors.HexColor("#FEE2E2")))
    else:
        for row_idx, item in enumerate(checklist, start=1):
            is_green = item.available or item.status_color == "green"
            badge_text = "AVAILABLE" if is_green else "MISSING - BRING TO CSC"
            badge_style = green_badge_style if is_green else red_badge_style
            bg_hex = "#DCFCE7" if is_green else "#FEE2E2"
            doc_rows.append(
                [
                    _safe_para(item.name_en, cell_style),
                    _safe_para(", ".join(item.required_for_schemes), cell_style),
                    Paragraph(badge_text, badge_style),
                ]
            )
            doc_style_cmds.append(("BACKGROUND", (2, row_idx), (2, row_idx), colors.HexColor(bg_hex)))

    doc_table = Table(doc_rows, colWidths=[68 * mm, 64 * mm, 46 * mm])
    doc_table.setStyle(TableStyle(doc_style_cmds))
    elements.append(doc_table)
    elements.append(Spacer(1, 5 * mm))

    # 5. CSC Operator Instructions & Privacy Footer
    elements.append(
        Paragraph(
            "CSC Operator Note: Present this pre-filled summary with original documents marked RED above. "
            "In compliance with DPDP privacy rules, Aadhaar numbers are redacted ([Aadhaar Redacted]) and "
            "bank account numbers are masked to the last 4 digits on this printed summary.",
            subtitle_style,
        )
    )

    doc.build(elements)
    return buffer.getvalue()
