import io
from pathlib import Path
from xml.sax.saxutils import escape as xml_escape

from reportlab.lib import colors
from reportlab.lib.pagesizes import LETTER
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import inch
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

ACCENT = colors.HexColor("#18181b")
LINE = colors.HexColor("#e4e4e7")
MUTED = colors.HexColor("#71717a")
STRIPE = colors.HexColor("#fafafa")

# Same JetBrains Mono the site itself uses (see base.html / style.css).
FONT_DIR = Path(__file__).parent / "fonts"
FONT = "JetBrainsMono"
FONT_BOLD = "JetBrainsMono-Bold"
pdfmetrics.registerFont(TTFont(FONT, FONT_DIR / "JetBrainsMono-Regular.ttf"))
pdfmetrics.registerFont(TTFont(FONT_BOLD, FONT_DIR / "JetBrainsMono-Bold.ttf"))
pdfmetrics.registerFontFamily(FONT, normal=FONT, bold=FONT_BOLD)

_STYLES = getSampleStyleSheet()
TITLE = ParagraphStyle(
    "PlanTitle", parent=_STYLES["Title"], fontName=FONT_BOLD, textColor=ACCENT, fontSize=22, spaceAfter=2
)
SUBTITLE = ParagraphStyle(
    "PlanSubtitle", parent=_STYLES["Normal"], fontName=FONT, textColor=MUTED, fontSize=11
)
HEADING = ParagraphStyle(
    "SectionHeading", parent=_STYLES["Heading2"], fontName=FONT_BOLD, textColor=ACCENT, fontSize=13,
    spaceBefore=18, spaceAfter=6,
)
BODY = ParagraphStyle("Body", parent=_STYLES["Normal"], fontName=FONT, fontSize=10, leading=14)
HEADER_CELL = ParagraphStyle("HeaderCell", parent=BODY, textColor=colors.white, fontName=FONT_BOLD)


def _esc(text: str) -> str:
    return xml_escape(text or "")


def _cell(text: str, style=BODY) -> Paragraph:
    return Paragraph(_esc(text), style)


def _table(header: list[str], rows: list[list[str]], col_widths: list[float]) -> Table:
    data = [[Paragraph(h, HEADER_CELL) for h in header]]
    data += [[_cell(v) for v in row] for row in rows]
    table = Table(data, colWidths=col_widths, hAlign="LEFT")
    table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), ACCENT),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, STRIPE]),
        ("GRID", (0, 0), (-1, -1), 0.5, LINE),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("TOPPADDING", (0, 0), (-1, -1), 6),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
        ("LEFTPADDING", (0, 0), (-1, -1), 8),
    ]))
    return table


def build(plan: dict, game_name: str, roster: list[dict]) -> bytes:
    """Render a plan as a printable PDF: game night, roster, notes, chores, food."""
    buffer = io.BytesIO()
    doc = SimpleDocTemplate(
        buffer, pagesize=LETTER,
        topMargin=0.75 * inch, bottomMargin=0.75 * inch,
        leftMargin=0.75 * inch, rightMargin=0.75 * inch,
        title=f"{game_name} plan",
    )

    when = plan["planned_on"] or "Date TBD"
    if plan.get("planned_at"):
        when += f" at {plan['planned_at']}"

    story = [
        Paragraph(_esc(game_name), TITLE),
        Paragraph(_esc(when), SUBTITLE),
        Spacer(1, 10),
    ]

    story.append(Paragraph("Players", HEADING))
    if roster:
        rows = [[r["display"], "Yes" if r["invited"] else "", "Yes" if r["confirmed"] else ""] for r in roster]
        story.append(_table(["Player", "Invited", "Confirmed"], rows, [3.2 * inch, 1.2 * inch, 1.2 * inch]))
    else:
        story.append(Paragraph("No players invited yet.", BODY))

    if plan.get("notes"):
        story.append(Paragraph("Notes", HEADING))
        story.append(Paragraph(_esc(plan["notes"]).replace("\n", "<br/>"), BODY))

    if plan.get("chores"):
        story.append(Paragraph("Chores", HEADING))
        rows = [[row.get("Chore", ""), row.get("Who", "")] for row in plan["chores"]]
        story.append(_table(["Chore", "Who"], rows, [3.2 * inch, 2.4 * inch]))

    if plan.get("food"):
        story.append(Paragraph("Food", HEADING))
        items = "<br/>".join(f"• {_esc(row.get('Item', ''))}" for row in plan["food"])
        story.append(Paragraph(items, BODY))

    doc.build(story)
    return buffer.getvalue()
