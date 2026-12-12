"""Build the Logithon export-intelligence pitch deck.

Run from the project root with: python generate_ppt.py
Requires python-pptx (python -m pip install python-pptx).
"""

from pathlib import Path

from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.enum.shapes import MSO_CONNECTOR, MSO_SHAPE
from pptx.enum.text import MSO_ANCHOR, PP_ALIGN
from pptx.util import Inches, Pt


OUT = Path(__file__).resolve().with_name("Logithon_Pitch.pptx")
SLIDE_W, SLIDE_H = 13.333, 7.5
FONT = "Segoe UI"

BG = RGBColor(13, 20, 33)
PANEL = RGBColor(20, 31, 46)
PANEL_ALT = RGBColor(24, 38, 53)
WHITE = RGBColor(255, 255, 255)
BODY = RGBColor(200, 200, 200)
MUTED = RGBColor(132, 151, 168)
TEAL = RGBColor(0, 212, 170)
TEAL_SOFT = RGBColor(90, 232, 202)
RED = RGBColor(235, 117, 117)
RULE = RGBColor(47, 66, 83)


def add_rect(slide, x, y, w, h, fill, line=None, rounded=False):
    shape_type = MSO_SHAPE.ROUNDED_RECTANGLE if rounded else MSO_SHAPE.RECTANGLE
    shape = slide.shapes.add_shape(shape_type, Inches(x), Inches(y), Inches(w), Inches(h))
    shape.fill.solid()
    shape.fill.fore_color.rgb = fill
    shape.line.color.rgb = line or fill
    if rounded:
        shape.adjustments[0] = 0.08
    return shape


def add_line(slide, x1, y1, x2, y2, color=RULE, width=1.0):
    line = slide.shapes.add_connector(
        MSO_CONNECTOR.STRAIGHT, Inches(x1), Inches(y1), Inches(x2), Inches(y2)
    )
    line.line.color.rgb = color
    line.line.width = Pt(width)
    return line


def add_text(slide, text, x, y, w, h, size, color=BODY, bold=False,
             font=FONT, align=PP_ALIGN.LEFT, valign=MSO_ANCHOR.TOP,
             margin=0, italic=False, char_spacing=None):
    box = slide.shapes.add_textbox(Inches(x), Inches(y), Inches(w), Inches(h))
    tf = box.text_frame
    tf.clear()
    tf.word_wrap = True
    tf.margin_left = tf.margin_right = Inches(margin)
    tf.margin_top = tf.margin_bottom = Inches(margin)
    tf.vertical_anchor = valign
    p = tf.paragraphs[0]
    p.alignment = align
    p.space_before = Pt(0)
    p.space_after = Pt(0)
    p.line_spacing = 1.15
    run = p.add_run()
    run.text = text
    run.font.name = font
    run.font.size = Pt(size)
    run.font.bold = bold
    run.font.italic = italic
    run.font.color.rgb = color
    if char_spacing is not None:
        run._r.get_or_add_rPr().set("spc", str(char_spacing))
    return box


def add_rich_text(slide, parts, x, y, w, h, size=20, color=BODY,
                  bold=False, valign=MSO_ANCHOR.MIDDLE):
    box = slide.shapes.add_textbox(Inches(x), Inches(y), Inches(w), Inches(h))
    tf = box.text_frame
    tf.clear()
    tf.word_wrap = True
    tf.margin_left = tf.margin_right = Inches(0)
    tf.margin_top = tf.margin_bottom = Inches(0)
    tf.vertical_anchor = valign
    paragraph = tf.paragraphs[0]
    paragraph.space_after = Pt(0)
    paragraph.line_spacing = 1.12
    for text, run_color, run_bold in parts:
        run = paragraph.add_run()
        run.text = text
        run.font.name = FONT
        run.font.size = Pt(size)
        run.font.color.rgb = run_color or color
        run.font.bold = run_bold if run_bold is not None else bold
    return box


def add_header(slide, kicker, title, slide_no):
    add_text(slide, kicker.upper(), 0.78, 0.40, 8.5, 0.25, 10, TEAL, bold=True)
    add_text(slide, title, 0.78, 0.79, 11.9, 0.68, 36, WHITE, bold=True)
    add_line(slide, 0.78, 1.67, 12.55, 1.67, RULE, 0.8)
    add_footer(slide, slide_no)


def add_footer(slide, slide_no):
    add_line(slide, 0.78, 7.08, 12.55, 7.08, RULE, 0.7)
    add_text(slide, "LOGITHON   /   EXPORT INTELLIGENCE", 0.80, 7.15, 5.4, 0.18,
             8.5, MUTED, bold=True)
    add_text(slide, f"{slide_no:02d}   /   06", 11.62, 7.14, 0.9, 0.2,
             9, TEAL, bold=True, align=PP_ALIGN.RIGHT)


def new_slide(prs):
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    slide.background.fill.solid()
    slide.background.fill.fore_color.rgb = BG
    return slide


def add_bullet_row(slide, y, text, number=None, accent=TEAL):
    add_rect(slide, 0.88, y + 0.17, 0.10, 0.10, accent, accent, rounded=True)
    if number:
        add_text(slide, number, 1.20, y + 0.03, 1.58, 0.52, 24, accent, bold=True)
        text_x, text_w = 2.90, 9.2
    else:
        text_x, text_w = 1.28, 10.9
    add_text(slide, text, text_x, y, text_w, 0.88, 20, BODY)


def add_source_line(slide, x, y, sources):
    """Add a small, clickable source line. sources is [(label, URL), ...]."""
    box = slide.shapes.add_textbox(Inches(x), Inches(y), Inches(11.7), Inches(0.24))
    tf = box.text_frame
    tf.clear()
    tf.word_wrap = False
    tf.margin_left = tf.margin_right = tf.margin_top = tf.margin_bottom = 0
    p = tf.paragraphs[0]
    p.space_after = Pt(0)
    p.add_run().text = "SOURCES  "
    for idx, (label, url) in enumerate(sources):
        if idx:
            separator = p.add_run()
            separator.text = "   /   "
            separator.font.name = FONT
            separator.font.size = Pt(9)
            separator.font.color.rgb = MUTED
        run = p.add_run()
        run.text = label
        run.hyperlink.address = url
        run.font.name = FONT
        run.font.size = Pt(9)
        run.font.color.rgb = TEAL_SOFT
        run.font.underline = True
    for run in p.runs:
        if run.text == "SOURCES  ":
            run.font.name = FONT
            run.font.size = Pt(9)
            run.font.bold = True
            run.font.color.rgb = MUTED


def add_cover_art(slide):
    """Editable route-and-globe illustration for the cover."""
    cx, cy = 10.46, 4.28
    for diameter, color, width in [(3.34, TEAL, 1.5), (2.46, RGBColor(38, 108, 109), 0.9),
                                   (1.58, RGBColor(38, 75, 91), 0.8)]:
        ring = slide.shapes.add_shape(
            MSO_SHAPE.OVAL, Inches(cx - diameter / 2), Inches(cy - diameter / 2),
            Inches(diameter), Inches(diameter)
        )
        ring.fill.background()
        ring.line.color.rgb = color
        ring.line.width = Pt(width)
    add_line(slide, cx - 1.56, cy, cx + 1.56, cy, RGBColor(38, 75, 91), 0.7)
    add_line(slide, cx, cy - 1.56, cx, cy + 1.56, RGBColor(38, 75, 91), 0.7)
    add_line(slide, 9.08, 3.32, 10.09, 4.07, TEAL, 1.5)
    add_line(slide, 10.09, 4.07, 11.64, 3.48, TEAL_SOFT, 1.5)
    add_line(slide, 10.09, 4.07, 11.31, 5.31, RGBColor(54, 131, 129), 1.0)
    for x, y, d, color in [(9.00, 3.24, .16, TEAL_SOFT), (10.01, 3.99, .17, TEAL),
                           (11.56, 3.40, .16, TEAL_SOFT), (11.23, 5.23, .15, TEAL)]:
        dot = slide.shapes.add_shape(MSO_SHAPE.OVAL, Inches(x), Inches(y), Inches(d), Inches(d))
        dot.fill.solid()
        dot.fill.fore_color.rgb = color
        dot.line.color.rgb = color
    add_text(slide, "INDIA", 8.65, 5.56, 1.1, 0.22, 9, MUTED, bold=True)
    add_text(slide, "GLOBAL MARKETS", 10.67, 5.56, 2.0, 0.22, 9, MUTED, bold=True)


def build_deck():
    prs = Presentation()
    prs.slide_width = Inches(SLIDE_W)
    prs.slide_height = Inches(SLIDE_H)
    prs.core_properties.title = "AI-Powered Export Intelligence"
    prs.core_properties.subject = "Logithon pitch deck"
    prs.core_properties.author = "Logithon"
    prs.core_properties.keywords = "Logithon, exports, MSME, compliance, AI"

    # Slide 1: Title and problem
    slide = new_slide(prs)
    add_text(slide, "LOGITHON     /     EXPORT INTELLIGENCE", 0.82, 0.62, 7.8, 0.25,
             10, TEAL, bold=True)
    add_text(slide, "AI-Powered Export Intelligence", 0.82, 1.28, 11.7, 0.82,
             36, WHITE, bold=True)
    add_text(slide, "Solving the Documentation & Compliance Maze for Indian MSMEs",
             0.85, 2.18, 10.7, 0.58, 20, TEAL_SOFT)
    add_line(slide, 0.85, 2.98, 7.65, 2.98, RULE, 1.0)
    add_text(slide, "THE PROBLEM", 0.85, 3.24, 2.3, 0.25, 10, TEAL, bold=True)
    add_text(
        slide,
        "First-time exporters must identify the right classification, documents, destination rules and applicable support schemes. That research spans multiple portals and depends on product details that are easy to miss. For small teams, the process can make a first shipment difficult to plan with confidence.",
        0.85, 3.66, 7.25, 2.27, 20, BODY,
    )
    add_cover_art(slide)
    add_footer(slide, 1)

    # Slide 2: Evidence
    slide = new_slide(prs)
    add_header(slide, "01   /   The evidence", "The Data Shows a Real Bottleneck", 2)
    add_bullet_row(
        slide, 2.02,
        "MSMEs account for 31.1% of India’s GDP and 48.58% of exports, according to the Economic Survey 2025–26.",
        "31.1%",
    )
    add_line(slide, 1.18, 3.02, 12.48, 3.02)
    add_bullet_row(
        slide, 3.25,
        "In a DGFT trade-finance study, more than 70% of exporters cited knowledge, documentation or operating-capacity gaps as barriers linked to rejected applications.",
        ">70%",
    )
    add_line(slide, 1.18, 4.32, 12.48, 4.32)
    add_bullet_row(
        slide, 4.56,
        "FISME estimated that manual compliance consumes almost one-fifth of exporter time, as reported by The Economic Times.",
        "~1/5",
    )
    add_source_line(slide, 0.82, 6.63, [
        ("Economic Survey 2025–26 (PIB)", "https://www.pib.gov.in/PressReleaseIframePage.aspx?PRID=2219984&lang=2&reg=48"),
        ("DGFT Trade Finance Study", "https://content.dgft.gov.in/Website/DGFT_Trade_Finance_Study%20Report_Submission.pdf"),
        ("The Economic Times", "https://economictimes.indiatimes.com/small-biz/sme-sector/indias-2-trillion-export-dream-has-a-paperwork-problem/articleshow/128701271.cms"),
    ])

    # Slide 3: Cost of the problem
    slide = new_slide(prs)
    add_header(slide, "02   /   The cost", "Compliance Friction Has a Measurable Cost", 3)
    add_bullet_row(
        slide, 2.00,
        "Time: FISME estimates that manual compliance takes almost one-fifth of an exporter’s time.",
        "TIME",
    )
    add_line(slide, 1.18, 3.04, 12.48, 3.04)
    add_bullet_row(
        slide, 3.27,
        "Cash flow: FIEO estimates cited by The Economic Times put working capital blocked by GST refund delays at ₹25,000–30,000 crore annually.",
        "₹25–30k cr",
    )
    add_line(slide, 1.18, 4.40, 12.48, 4.40)
    add_bullet_row(
        slide, 4.63,
        "Incentives: RoDTEP rates and value caps are tariff-item specific. The latest located extension covers exports only through 31 March 2026, so current availability must be checked.",
        "HS-level",
    )
    add_source_line(slide, 0.82, 6.63, [
        ("The Economic Times / FIEO", "https://economictimes.indiatimes.com/small-biz/sme-sector/indias-2-trillion-export-dream-has-a-paperwork-problem/articleshow/128701271.cms"),
        ("DGFT Trade Finance Study", "https://content.dgft.gov.in/Website/DGFT_Trade_Finance_Study%20Report_Submission.pdf"),
        ("DGFT RoDTEP Notification 35/2025", "https://content.dgft.gov.in/Website/dgftprod/db50a756-d982-4b1d-8176-f778190613d7/RODTEP%20NOTIFICATION%2030.09.2025-ENGLISH%20%281%29.pdf"),
    ])

    # Slide 4: Solution
    slide = new_slide(prs)
    add_header(slide, "03   /   The solution", "Your AI-Powered Export Co-Pilot", 4)
    add_rect(slide, 0.82, 2.08, 11.70, 3.96, PANEL, RULE, rounded=True)
    add_text(
        slide,
        "Logithon helps structure a first export review. Enter what you sell and where it is going. The assistant returns a preliminary classification, a document checklist and a destination-market summary linked to indexed source records. It also surfaces support-scheme references for further review. The route map uses reference coordinates and demo shipment statuses; it is not connected to carrier or GPS data.",
        1.20, 2.47, 10.92, 2.33, 20, BODY,
    )
    labels = [("01", "PRODUCT DETAILS"), ("02", "SOURCE-LINKED BRIEF"), ("03", "EXPORTER REVIEW")]
    starts = [1.22, 5.10, 9.02]
    for idx, (number, label) in enumerate(labels):
        x = starts[idx]
        add_text(slide, number, x, 5.29, 0.48, 0.34, 16, TEAL, bold=True)
        add_text(slide, label, x + 0.56, 5.31, 2.86, 0.31, 11, WHITE, bold=True)
        if idx < 2:
            add_line(slide, x + 3.45, 5.46, x + 3.80, 5.46, TEAL, 1.2)

    # Slide 5: Before vs. after
    slide = new_slide(prs)
    add_header(slide, "04   /   The change", "From Scattered Research to a Traceable First Brief", 5)
    add_rect(slide, 0.84, 2.02, 5.62, 4.50, PANEL, RULE, rounded=True)
    add_rect(slide, 6.86, 2.02, 5.62, 4.50, PANEL_ALT, RGBColor(0, 112, 93), rounded=True)
    add_text(slide, "BEFORE", 1.20, 2.40, 3.6, 0.35, 14, RGBColor(188, 149, 149), bold=True)
    add_text(slide, "AFTER", 7.22, 2.40, 3.6, 0.35, 14, TEAL, bold=True)
    before = [
        "Research across multiple portals",
        "Manual compliance takes close to one-fifth of exporter time",
        "Documentation gaps can hinder trade-finance applications",
    ]
    after = [
        "Preliminary AI review organized by product and market",
        "Source-linked checklist and compliance references",
        "Stage timings, token counts and estimated cost for review",
    ]
    for idx, text in enumerate(before):
        y = 3.02 + idx * 1.02
        add_rect(slide, 1.22, y + 0.11, 0.08, 0.08, RED, RED, rounded=True)
        add_text(slide, text, 1.48, y, 4.56, 0.76, 20, BODY)
        if idx < 2:
            add_line(slide, 1.22, y + 0.86, 6.04, y + 0.86)
    for idx, text in enumerate(after):
        y = 3.02 + idx * 1.02
        add_rect(slide, 7.24, y + 0.11, 0.08, 0.08, TEAL, TEAL, rounded=True)
        add_text(slide, text, 7.50, y, 4.56, 0.76, 20, BODY)
        if idx < 2:
            add_line(slide, 7.24, y + 0.86, 12.06, y + 0.86, RGBColor(0, 112, 93))
    add_text(slide, "PROTOTYPE OUTPUTS", 7.24, 6.65, 2.6, 0.2, 8.5, MUTED, bold=True)

    # Slide 6: Team
    slide = new_slide(prs)
    add_header(slide, "05   /   The team", "Built for Speed, Engineered for Trust", 6)
    add_text(
        slide,
        "A lean hackathon team combined full-stack engineering, AI integration and data observability to build a working prototype in a 24-hour sprint. The system pairs model output with source references, request-level traces and explicit uncertainty so reviewers can see what it knows and what needs verification.",
        0.88, 2.17, 8.05, 2.74, 20, BODY,
    )
    add_rect(slide, 9.55, 2.10, 2.72, 2.45, PANEL, RGBColor(0, 112, 93), rounded=True)
    add_text(slide, "24", 9.85, 2.46, 2.10, 0.85, 54, TEAL, bold=True, align=PP_ALIGN.CENTER)
    add_text(slide, "HOUR HACKATHON BUILD", 9.83, 3.47, 2.16, 0.38,
             10, WHITE, bold=True, align=PP_ALIGN.CENTER)
    add_text(slide, "Working prototype", 9.83, 3.92, 2.16, 0.24,
             10, MUTED, align=PP_ALIGN.CENTER)
    add_line(slide, 0.88, 5.47, 12.40, 5.47)
    proof_points = ["Source references", "OpenTelemetry traces", "Uncertainty in the UI"]
    for idx, label in enumerate(proof_points):
        x = 0.92 + idx * 3.91
        add_text(slide, f"0{idx + 1}", x, 5.83, 0.44, 0.36, 18, TEAL, bold=True)
        add_text(slide, label, x + 0.55, 5.86, 3.1, 0.42, 15, WHITE, bold=True)

    if len(prs.slides) != 6:
        raise RuntimeError(f"Expected exactly 6 slides, created {len(prs.slides)}")
    prs.save(OUT)
    return OUT


if __name__ == "__main__":
    output = build_deck()
    print(f"Created {output}")
