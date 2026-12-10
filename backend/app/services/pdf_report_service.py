import io
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional
from xml.sax.saxutils import escape as xml_escape

from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER, TA_LEFT
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.pdfgen import canvas
from reportlab.platypus import (
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)

# Exact color palette from SecureAuth_X_User_Login_Records_Report_Template.pdf
NAVY = colors.HexColor("#1B365D")
SUMMARY_HDR_BG = colors.HexColor("#E8F0F8")
ROW_ALT_BG = colors.HexColor("#F4F7FA")
BORDER_GRAY = colors.HexColor("#CBD5E1")
TEXT_DARK = colors.HexColor("#0F172A")
TEXT_SLATE = colors.HexColor("#64748B")
SUCCESS_GREEN = colors.HexColor("#047857")
FAILED_RED = colors.HexColor("#DC2626")


class TemplateNumberedCanvas(canvas.Canvas):
    """Stamps the exact template footer ('SecureAuth X | Confidential — Admin Use Only' and 'Page X of Y')."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._saved_page_states = []

    def showPage(self):
        self._saved_page_states.append(dict(self.__dict__))
        self._startPage()

    def save(self):
        num_pages = len(self._saved_page_states)
        for state in self._saved_page_states:
            self.__dict__.update(state)
            self._draw_footer(num_pages)
            super().showPage()
        super().save()

    def _draw_footer(self, page_count: int):
        page_width, _ = self._pagesize
        self.saveState()
        self.setStrokeColor(BORDER_GRAY)
        self.setLineWidth(0.5)
        self.line(28, 28, page_width - 28, 28)

        self.setFillColor(TEXT_SLATE)
        self.setFont("Helvetica", 8)
        self.drawString(28, 16, "SecureAuth X | Confidential — Admin Use Only")
        self.drawRightString(page_width - 28, 16, f"Page {self._pageNumber} of {page_count}")
        self.restoreState()


def generate_login_activity_pdf(
    *,
    summary: Dict[str, Any],
    analytics: Dict[str, Any],
    records: List[Dict[str, Any]],
    admin_user: Dict[str, Any],
    filters_meta: Dict[str, Optional[str]],
    tz_offset: int = 0,
) -> bytes:
    """
    Fills the SecureAuth X User Login Records Report template layout
    using real MongoDB login_activity, users, and sessions data.
    Automatically paginates (>12 records) and repeats table headers on every page.
    Never includes passwords, OTPs, or authentication tokens.
    """
    buffer = io.BytesIO()
    page_size = landscape(A4)
    left_margin = 28
    right_margin = 28
    top_margin = 26
    bottom_margin = 38

    doc = SimpleDocTemplate(
        buffer,
        pagesize=page_size,
        leftMargin=left_margin,
        rightMargin=right_margin,
        topMargin=top_margin,
        bottomMargin=bottom_margin,
        title="SecureAuth X - User Login Records Report",
        author="SecureAuth X",
    )

    usable_width = page_size[0] - left_margin - right_margin  # ~785.9 pt

    now_utc = datetime.now(timezone.utc)
    offset = max(-840, min(840, int(tz_offset)))
    local_now = now_utc - timedelta(minutes=offset)
    generated_on_str = local_now.strftime("%Y-%m-%d %I:%M:%S %p")

    admin_name = (
        f"{admin_user.get('firstName', '')} {admin_user.get('lastName', '')}".strip()
        or admin_user.get("email", "Admin")
    )
    admin_email = admin_user.get("email", "")
    generated_by_str = f"{admin_name} ({admin_email})" if admin_email else admin_name

    period_from = filters_meta.get("startDate") or "All Time"
    period_to = filters_meta.get("endDate") or local_now.strftime("%Y-%m-%d")

    styles = getSampleStyleSheet()

    title_style = ParagraphStyle(
        "TemplateTitle",
        parent=styles["Normal"],
        fontName="Helvetica-Bold",
        fontSize=17,
        leading=20,
        textColor=NAVY,
        alignment=TA_CENTER,
    )
    subtitle_style = ParagraphStyle(
        "TemplateSubtitle",
        parent=styles["Normal"],
        fontName="Helvetica",
        fontSize=9.5,
        leading=13,
        textColor=TEXT_SLATE,
        alignment=TA_CENTER,
    )
    meta_style = ParagraphStyle(
        "MetaLine",
        parent=styles["Normal"],
        fontName="Helvetica",
        fontSize=8.5,
        leading=12,
        textColor=TEXT_DARK,
        alignment=TA_LEFT,
    )
    section_heading_style = ParagraphStyle(
        "SectionHeading",
        parent=styles["Normal"],
        fontName="Helvetica-Bold",
        fontSize=11,
        leading=15,
        textColor=NAVY,
        spaceBefore=6,
        spaceAfter=5,
    )
    sum_hdr_style = ParagraphStyle(
        "SummaryHeader",
        parent=styles["Normal"],
        fontName="Helvetica-Bold",
        fontSize=8.5,
        leading=11,
        textColor=NAVY,
        alignment=TA_CENTER,
    )
    sum_val_style = ParagraphStyle(
        "SummaryValue",
        parent=styles["Normal"],
        fontName="Helvetica-Bold",
        fontSize=12.5,
        leading=16,
        textColor=TEXT_DARK,
        alignment=TA_CENTER,
    )
    tbl_hdr_style = ParagraphStyle(
        "TableHeader",
        parent=styles["Normal"],
        fontName="Helvetica-Bold",
        fontSize=7.5,
        leading=10,
        textColor=colors.white,
        alignment=TA_CENTER,
    )
    cell_style = ParagraphStyle(
        "CellText",
        parent=styles["Normal"],
        fontName="Helvetica",
        fontSize=7.2,
        leading=9.5,
        textColor=TEXT_DARK,
        wordWrap="CJK",
    )
    cell_center_style = ParagraphStyle(
        "CellCenter",
        parent=cell_style,
        alignment=TA_CENTER,
    )
    cell_mono_style = ParagraphStyle(
        "CellMono",
        parent=cell_style,
        fontName="Courier",
        fontSize=6.6,
        leading=8.6,
        wordWrap="CJK",
    )
    note_style = ParagraphStyle(
        "NotesText",
        parent=styles["Normal"],
        fontName="Helvetica",
        fontSize=8.2,
        leading=12,
        textColor=TEXT_DARK,
    )
    data_note_style = ParagraphStyle(
        "DataNote",
        parent=styles["Normal"],
        fontName="Helvetica",
        fontSize=7.8,
        leading=11,
        textColor=TEXT_SLATE,
    )

    elements: List[Any] = []

    # ─── HEADER (Exact Template Match) ─────────────────────────────────────────
    elements.append(Paragraph("SECUREAUTH X", title_style))
    elements.append(Paragraph("USER LOGIN RECORDS REPORT", subtitle_style))
    elements.append(Spacer(1, 12))

    # Metadata Row: Report period, Generated on, Generated by
    meta_table = Table(
        [[
            Paragraph(
                f"<b>Report period:</b> <u>{xml_escape(str(period_from))}</u> to <u>{xml_escape(str(period_to))}</u>",
                meta_style,
            ),
            Paragraph(
                f"<b>Generated on:</b> <u>{xml_escape(generated_on_str)}</u>",
                meta_style,
            ),
            Paragraph(
                f"<b>Generated by:</b> <u>{xml_escape(generated_by_str)}</u>",
                meta_style,
            ),
        ]],
        colWidths=[usable_width * 0.34, usable_width * 0.30, usable_width * 0.36],
    )
    meta_table.setStyle(TableStyle([
        ("LEFTPADDING", (0, 0), (-1, -1), 0),
        ("RIGHTPADDING", (0, 0), (-1, -1), 6),
        ("TOPPADDING", (0, 0), (-1, -1), 2),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
    ]))
    elements.append(meta_table)
    elements.append(Spacer(1, 4))

    # ─── 1. LOGIN SUMMARY (Exact 5-column Template Table) ──────────────────────
    elements.append(Paragraph("1. Login Summary", section_heading_style))

    summary_rows = [
        [
            Paragraph("Total Registered Users", sum_hdr_style),
            Paragraph("Total Unique Users Logged In", sum_hdr_style),
            Paragraph("Successful Logins", sum_hdr_style),
            Paragraph("Failed Login Attempts", sum_hdr_style),
            Paragraph("Active Sessions", sum_hdr_style),
        ],
        [
            Paragraph(str(summary.get("totalRegisteredUsers", 0)), sum_val_style),
            Paragraph(str(summary.get("uniqueUsersLoggedIn", 0)), sum_val_style),
            Paragraph(str(summary.get("totalSuccessfulLogins", 0)), sum_val_style),
            Paragraph(str(summary.get("totalFailedLogins", 0)), sum_val_style),
            Paragraph(str(summary.get("currentlyActiveUsers", 0)), sum_val_style),
        ],
    ]
    summary_table = Table(summary_rows, colWidths=[usable_width / 5.0] * 5)
    summary_table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), SUMMARY_HDR_BG),
        ("BACKGROUND", (0, 1), (-1, 1), colors.white),
        ("GRID", (0, 0), (-1, -1), 0.75, BORDER_GRAY),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("TOPPADDING", (0, 0), (-1, 0), 7),
        ("BOTTOMPADDING", (0, 0), (-1, 0), 7),
        ("TOPPADDING", (0, 1), (-1, 1), 10),
        ("BOTTOMPADDING", (0, 1), (-1, 1), 10),
    ]))
    elements.append(summary_table)
    elements.append(Spacer(1, 8))

    # ─── 2. DETAILED USER LOGIN HISTORY (Exact 11-column Template Table) ───────
    elements.append(Paragraph("2. Detailed User Login History", section_heading_style))

    col_widths = [
        usable_width * 0.042,  # Sr. No.
        usable_width * 0.095,  # User Name
        usable_width * 0.148,  # Email Address
        usable_width * 0.095,  # User ID
        usable_width * 0.075,  # Login Date
        usable_width * 0.078,  # Login Time
        usable_width * 0.088,  # Logout Time
        usable_width * 0.084,  # IP Address
        usable_width * 0.115,  # Browser / Device
        usable_width * 0.068,  # Status
        usable_width * 0.112,  # Failure Reason
    ]

    table_rows: List[List[Any]] = [[
        Paragraph("Sr. No.", tbl_hdr_style),
        Paragraph("User Name", tbl_hdr_style),
        Paragraph("Email Address", tbl_hdr_style),
        Paragraph("User ID", tbl_hdr_style),
        Paragraph("Login Date", tbl_hdr_style),
        Paragraph("Login Time", tbl_hdr_style),
        Paragraph("Logout Time", tbl_hdr_style),
        Paragraph("IP Address", tbl_hdr_style),
        Paragraph("Browser / Device", tbl_hdr_style),
        Paragraph("Status", tbl_hdr_style),
        Paragraph("Failure Reason", tbl_hdr_style),
    ]]

    if records:
        for rec in records:
            is_success = (rec.get("status") or "").upper() == "SUCCESS"
            status_html = (
                "<font color='#047857'><b>Success</b></font>"
                if is_success
                else "<font color='#DC2626'><b>Failed</b></font>"
            )
            logout_val = rec.get("logoutTime") or (
                "Active Session" if rec.get("isSessionActive") else "—"
            )
            uid_val = rec.get("userId") or "N/A"
            browser_dev = rec.get("browserDevice") or "Unknown"
            failure_val = rec.get("failureReason") or "—"

            table_rows.append([
                Paragraph(str(rec.get("srNo", "")), cell_center_style),
                Paragraph(xml_escape(str(rec.get("userName") or "Unknown User")), cell_style),
                Paragraph(xml_escape(str(rec.get("email") or "—")), cell_style),
                Paragraph(xml_escape(str(uid_val)), cell_mono_style),
                Paragraph(xml_escape(str(rec.get("loginDate") or "—")), cell_center_style),
                Paragraph(xml_escape(str(rec.get("loginTime") or "—")), cell_center_style),
                Paragraph(xml_escape(str(logout_val)), cell_center_style),
                Paragraph(xml_escape(str(rec.get("ipAddress") or "—")), cell_mono_style),
                Paragraph(xml_escape(str(browser_dev)), cell_style),
                Paragraph(status_html, cell_center_style),
                Paragraph(xml_escape(str(failure_val)), cell_style),
            ])
    else:
        table_rows.append([
            Paragraph("No login records found in MongoDB for the selected criteria.", cell_center_style),
            "", "", "", "", "", "", "", "", "", "",
        ])

    history_table = Table(table_rows, colWidths=col_widths, repeatRows=1)
    history_style = [
        ("BACKGROUND", (0, 0), (-1, 0), NAVY),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, ROW_ALT_BG]),
        ("GRID", (0, 0), (-1, -1), 0.55, BORDER_GRAY),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("TOPPADDING", (0, 0), (-1, 0), 6.5),
        ("BOTTOMPADDING", (0, 0), (-1, 0), 6.5),
        ("TOPPADDING", (0, 1), (-1, -1), 5),
        ("BOTTOMPADDING", (0, 1), (-1, -1), 5),
        ("LEFTPADDING", (0, 0), (-1, -1), 4),
        ("RIGHTPADDING", (0, 0), (-1, -1), 4),
    ]
    if not records:
        history_style.append(("SPAN", (0, 1), (-1, 1)))
    history_table.setStyle(TableStyle(history_style))
    elements.append(history_table)
    elements.append(Spacer(1, 14))

    # ─── 3. NOTES / OBSERVATIONS (Exact Template Section) ──────────────────────
    elements.append(Paragraph("3. Notes / Observations", section_heading_style))

    total_events = len(records)
    filtered_success = sum(1 for r in records if (r.get("status") or "").upper() == "SUCCESS")
    filtered_failed = total_events - filtered_success
    success_rate = f"{(filtered_success / total_events) * 100:.1f}%" if total_events else "0.0%"
    top_reasons = analytics.get("failureReasons") or []
    top_reason_text = (
        f"Most common failure reason: {top_reasons[0]['reason']} ({top_reasons[0]['count']} attempts)."
        if top_reasons
        else "No failed login attempts recorded in this report scope."
    )
    active_users_list = analytics.get("mostActiveUsers") or []
    top_user_text = (
        f"Most active user: {active_users_list[0]['userName']} ({active_users_list[0]['email']}) with {active_users_list[0]['loginCount']} successful logins."
        if active_users_list
        else "No active user logins recorded in this report scope."
    )

    obs_rows = [
        [Paragraph(
            f"• Report scope contains <b>{total_events}</b> login record(s): "
            f"<b>{filtered_success}</b> successful and <b>{filtered_failed}</b> failed "
            f"(Success Rate: <b>{success_rate}</b>). Today's total logins: <b>{summary.get('todaysLoginCount', 0)}</b>.",
            note_style,
        )],
        [Paragraph(f"• {xml_escape(top_user_text)}", note_style)],
        [Paragraph(f"• {xml_escape(top_reason_text)}", note_style)],
    ]
    obs_table = Table(obs_rows, colWidths=[usable_width])
    obs_table.setStyle(TableStyle([
        ("LINEBELOW", (0, 0), (-1, -1), 0.5, BORDER_GRAY),
        ("LEFTPADDING", (0, 0), (-1, -1), 2),
        ("RIGHTPADDING", (0, 0), (-1, -1), 2),
        ("TOPPADDING", (0, 0), (-1, -1), 4),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
    ]))
    elements.append(obs_table)
    elements.append(Spacer(1, 10))

    elements.append(
        Paragraph(
            "<b>Data note:</b> Generated from verified login activity in the SecureAuth X MongoDB database. "
            "No passwords, OTPs, JWT tokens, or authentication secrets are included.",
            data_note_style,
        )
    )

    doc.build(elements, canvasmaker=TemplateNumberedCanvas)
    pdf_bytes = buffer.getvalue()
    buffer.close()
    return pdf_bytes
