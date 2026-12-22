"""
Build surfactant_phase_diagrams_3_26.pdf matching the format of pH in plates 6_25.pdf.

Layout (ReportLab coords: origin bottom-left, y increases upward):
  Page: 612 x 792 pt (letter), 36 pt margins all sides.
  Header (full width): y ~756-672
  Summary/Key Findings (full width): y ~672-570  ← newspaper lede
  Two-column body (y ~560-46):
    Left  (x=36,  w=258): Workflow Efficiency → Experiment → Next Steps
    Right (x=302, w=274): Figure (~225pt tall) + caption + Ranking text below
"""

from reportlab.pdfgen import canvas
from reportlab.lib.pagesizes import letter
from reportlab.lib.colors import black, HexColor
from reportlab.pdfbase import pdfmetrics
from reportlab.lib.utils import ImageReader
from PIL import Image as PILImage
import os

# ── paths ──────────────────────────────────────────────────────────────────────
SLR_DIR  = r"C:\Users\gamsky.cj\OneDrive - Procter and Gamble\! P&G Data\Post-2023 Reorganization\Surfactant Phase Diagrams\phase_diagram_database\Reports\SLRs"
FIG_PATH = r"C:\Users\gamsky.cj\OneDrive - Procter and Gamble\! P&G Data\Post-2023 Reorganization\Surfactant Phase Diagrams\phase_diagram_database\Reports\single_surfactant_7gpg_report\figures\contours_KG30M.png"
OUT_PDF  = os.path.join(SLR_DIR, "surfactant_phase_diagrams_3_26.pdf")

# ── colours ────────────────────────────────────────────────────────────────────
GRAY = HexColor(0x706F6F)

# ── page geometry ──────────────────────────────────────────────────────────────
W, H      = letter        # 612 × 792
ML, MR    = 36, 576       # left / right margin x
TW        = MR - ML       # 540 pt full text width
RCOL_X    = 302
RCOL_W    = MR - RCOL_X   # 274 pt
LCOL_W    = RCOL_X - ML - 8  # ~258 pt
FOOTER_Y  = 36

# ── font sizes & leading ───────────────────────────────────────────────────────
SZ   = 9.5   # body text
LD   = 12.5  # body leading
SZS  = 9.0   # secondary/caption text
LDS  = 11.5  # secondary leading

# ── canvas ────────────────────────────────────────────────────────────────────
c = canvas.Canvas(OUT_PDF, pagesize=letter)
c.setTitle("P&G Smart Learning Report \u2013 Surfactant Phase Diagrams")

# ── helpers ───────────────────────────────────────────────────────────────────
def wrap(text, width, font="Helvetica", size=SZ):
    """Word-wrap text into lines no wider than `width` pts."""
    lines = []
    for para in text.split("\n"):
        words = para.split()
        if not words:
            lines.append("")
            continue
        cur = ""
        for w in words:
            test = (cur + " " + w).strip()
            if pdfmetrics.stringWidth(test, font, size) <= width:
                cur = test
            else:
                if cur:
                    lines.append(cur)
                cur = w
        if cur:
            lines.append(cur)
    return lines

def section(x, y, col_w, title, body, size=SZ, leading=LD):
    """Draw bold title on its own line, then wrapped body. Returns new y."""
    c.setFillColor(black)
    c.setFont("Helvetica-Bold", size)
    c.drawString(x, y, title)
    y -= leading
    c.setFont("Helvetica", size)
    for ln in wrap(body, col_w, size=size):
        c.drawString(x, y, ln)
        y -= leading
    return y - 4

def inline_section(x, y, col_w, title, body, size=SZ, leading=LD):
    """Bold label flush with first line of body text. Returns new y."""
    c.setFillColor(black)
    label_w = pdfmetrics.stringWidth(title, "Helvetica-Bold", size)
    body_lines = wrap(body, col_w - label_w, size=size)
    # first line: label + start of body
    c.setFont("Helvetica-Bold", size)
    c.drawString(x, y, title)
    if body_lines:
        c.setFont("Helvetica", size)
        c.drawString(x + label_w, y, body_lines[0])
        y -= leading
        for ln in body_lines[1:]:
            c.drawString(x, y, ln)
            y -= leading
    return y - 4

# ══════════════════════════════════════════════════════════════════════════════
# HEADER
# ══════════════════════════════════════════════════════════════════════════════
y = H - 36

# RESTRICTED
c.setFont("Helvetica-Bold", 8)
c.setFillColor(black)
c.drawString(ML, y, "RESTRICTED")
y -= 12

# Title centred bold 12 pt
title_str = "P&G Smart Learning Report\u2014Global Beauty Care"
c.setFont("Helvetica-Bold", 12)
c.drawString((W - pdfmetrics.stringWidth(title_str, "Helvetica-Bold", 12)) / 2, y, title_str)
y -= 12

# Subtitle centred gray 10 pt
sub_str = "NORTH AMERICA | MBC | BEAUTY | ANALYTICAL"
c.setFont("Helvetica", 10)
c.setFillColor(GRAY)
c.drawString((W - pdfmetrics.stringWidth(sub_str, "Helvetica", 10)) / 2, y, sub_str)
y -= 16

# Horizontal rule
c.setFillColor(black)
c.setStrokeColor(black)
c.setLineWidth(0.5)
c.line(ML, y, MR, y)
y -= 11

# Author / Report Date row
c.setFont("Helvetica-Bold", 10); c.setFillColor(black)
c.drawString(ML, y, "Author")
c.setFont("Helvetica", 10); c.setFillColor(GRAY)
c.drawString(ML + pdfmetrics.stringWidth("Author", "Helvetica-Bold", 10), y,
             ": Chris Gamsky, Sumanth Jamadagni, Debora Chang, Heather Thomas")
dl = "Report Date"; dv = ": March 2026"
dlw = pdfmetrics.stringWidth(dl, "Helvetica-Bold", 10)
dvw = pdfmetrics.stringWidth(dv, "Helvetica", 10)
c.setFont("Helvetica-Bold", 10); c.setFillColor(black)
c.drawString(MR - dlw - dvw, y, dl)
c.setFont("Helvetica", 10); c.setFillColor(GRAY)
c.drawString(MR - dvw, y, dv)
y -= 13

# Title row
c.setFont("Helvetica-Bold", 10); c.setFillColor(black)
c.drawString(ML, y, "Title")
c.setFont("Helvetica", 10)
c.drawString(ML + pdfmetrics.stringWidth("Title", "Helvetica-Bold", 10), y,
             ": Automated Surfactant\u2013Polymer Phase Diagrams for Shampoo Coacervation")
y -= 16

# ══════════════════════════════════════════════════════════════════════════════
# SUMMARY  (newspaper lede: key findings first)  — full width
# ══════════════════════════════════════════════════════════════════════════════
LEDE = (
    "Surfactant\u2013polymer coacervation governs the deposition of conditioning agents and scalp care "
    "actives in shampoo systems, yet the composition\u2013structure space is too large to explore manually "
    "and no quantitative phase-diagram database existed internally. This campaign was initiated to "
    "generate the fundamental data needed to better formulate with new surfactant systems and to "
    "provide high-resolution datasets that can anchor predictive coacervation models. A first automated "
    "screen at 7 gpg hard water profiled 15 surfactant\u2013polymer combinations across the full "
    "composition space with kinetic resolution previously unachievable at P&G; key results are "
    "summarized in the table and discussion below."
)

y = inline_section(ML, y, TW, "Summary:  ", LEDE, size=SZ, leading=LD)

# ══════════════════════════════════════════════════════════════════════════════
# TWO-COLUMN BODY
# ══════════════════════════════════════════════════════════════════════════════
TWO_COL_TOP = y     # save top of two-column region

# ── figure geometry (right column) ────────────────────────────────────────────
img_px_w, img_px_h = PILImage.open(FIG_PATH).size
aspect  = img_px_h / img_px_w
fig_w   = RCOL_W           # 274 pt
fig_h   = fig_w * aspect   # ~225 pt
fig_top = TWO_COL_TOP
fig_bot = fig_top - fig_h  # bottom of image in RL coords

# Draw figure
c.drawImage(ImageReader(FIG_PATH), RCOL_X, fig_bot,
            width=fig_w, height=fig_h, preserveAspectRatio=True, mask="auto")

# Caption — 12 pt gap below image bottom
cap_y = fig_bot - 12
c.setFillColor(black)
c.setFont("Helvetica-Bold", 8)
cap_label = "Figure 1: "
clw = pdfmetrics.stringWidth(cap_label, "Helvetica-Bold", 8)
c.drawString(RCOL_X, cap_y, cap_label)
cap_text = (
    "KG30M (Guar HP-45) equilibrium transmission contour maps at 7 gpg hard water. "
    "Shared 0\u2013100% T color scale: green\u2009=\u2009clear; yellow/red\u2009=\u2009coacervated. "
    "Panels (clockwise from top-left): Rhamnolipid, SCG, SLS, SLESS."
)
c.setFont("Helvetica", 8)
cap_lines = wrap(cap_text, RCOL_W - clw, font="Helvetica", size=8)
for i, ln in enumerate(cap_lines):
    x_ln = RCOL_X + clw if i == 0 else RCOL_X
    c.drawString(x_ln, cap_y, ln)
    cap_y -= 10

# ── Ranking table below caption (right column) ────────────────────────────────
# Columns: Surfactant | Polymer | Precip. % | t95 (min)
# Sorted descending by precipitated-well fraction
TABLE_DATA = [
    # (surfactant, polymer, precip_pct, t95_min, footnote)
    ("SCG",          "DADMAC",  "100%",   "54*",   True),
    ("Rhamnolipid",  "KG30M",   "91.7%",  "1.5",   False),
    ("Rhamnolipid",  "Excel",   "69.3%",  "1.5",   False),
    ("SLESS",        "DADMAC",  "69.3%",  "1.5",   False),
    ("SLS",          "DADMAC",  "58.3%",  "9.1",   False),
    ("SCG",          "KG30M",   "35.4%",  "1.5",   False),
    ("Rhamnolipid",  "NoPoly",  "26.6%",  "1.5",   False),
    ("SLESS",        "KG30M",   "20.3%",  "16.5",  False),
    ("SCG",          "Excel",   "18.8%",  "32",    False),
    ("SLESS",        "Excel",   "10.4%",  "24.2",  False),
    ("SCG",          "AMT",     "4.2%",   "9.2",   False),
    ("SLESS",        "AMT",     "3.6%",   "9.0",   False),
    ("SLS",          "KG30M",   "3.6%",   "1.5",   False),
    ("SLS",          "Excel",   "1.6%",   "1.5",   False),
    ("SLS",          "AMT",     "0.5%",   "1.5",   False),
]
THEAD = ("Surfactant", "Polymer", "Precip.", "t95 (min)")

TSZ   = 7.0    # table font size
TROW  = 8.5   # row height
TPAD  = 3      # left cell padding
# column widths must sum to RCOL_W (274)
TCOLS = [88, 66, 60, 60]   # = 274
LIGHT_GRAY = HexColor(0xF0F0F0)

ry = cap_y - 8

# Section title
c.setFillColor(black)
c.setFont("Helvetica-Bold", SZS)
c.drawString(RCOL_X, ry, "Coacervation Summary (7 gpg, equilibrium):")
ry -= 10

# Draw table
def draw_table_row(rx, ry, cells, col_widths, bold=False, bg=None):
    row_h = TROW
    if bg:
        c.setFillColor(bg)
        c.rect(rx, ry - row_h + 2, sum(col_widths), row_h, fill=1, stroke=0)
    c.setFillColor(black)
    fn = "Helvetica-Bold" if bold else "Helvetica"
    c.setFont(fn, TSZ)
    cx = rx
    for cell, cw in zip(cells, col_widths):
        c.drawString(cx + TPAD, ry - TSZ + 1, str(cell))
        cx += cw
    # bottom rule
    c.setStrokeColor(HexColor(0xCCCCCC))
    c.setLineWidth(0.3)
    c.line(rx, ry - row_h + 2, rx + sum(col_widths), ry - row_h + 2)
    return ry - row_h

# Header row (gray background)
ry = draw_table_row(RCOL_X, ry, THEAD, TCOLS, bold=True, bg=HexColor(0xDDDDDD))

# Data rows (alternating light background)
for i, (surf, poly, pct, t95, fn) in enumerate(TABLE_DATA):
    bg = LIGHT_GRAY if i % 2 == 0 else None
    label = pct + ("*" if fn else "")
    ry = draw_table_row(RCOL_X, ry, (surf, poly, pct, t95), TCOLS, bg=bg)

# Footnote
ry -= TROW + 2
c.setFont("Helvetica", 7)
c.setFillColor(HexColor(0x444444))
c.drawString(RCOL_X, ry, "*SCG-DADMAC t95 = 54 min (not fully equilibrated at 46-min cutoff)")

# ── Next Steps in right column below table, using the available whitespace ──
ry -= 14
section(RCOL_X, ry, RCOL_W, "Next Steps:",
    "(1) Rhamnolipid precipitated in the no-polymer control, suggesting co-precipitation "
    "with hardness ions; a follow-up will sweep water hardness levels to test this. "
    "(2) Localized contour-map artifacts suggest foam adhesion during dispensing; "
    "Hamilton liquid-class parameters will be refined. "
    "(3) A follow-up study will generate phase diagrams for representative "
    "surfactant:co-surfactant blends to characterize how blend composition affects "
    "coacervation.",
    size=SZS, leading=LDS)

# ── LEFT COLUMN ───────────────────────────────────────────────────────────────
ly = TWO_COL_TOP

ly = section(ML, ly, LCOL_W, "Workflow Efficiency:",
    "Generating a complete surfactant\u2013polymer phase diagram once required hours "
    "of manual pipetting and days of ad-hoc data processing. The Hamilton STAR liquid "
    "handler now assembles a 192-well composition grid in under 60 minutes. Transmission "
    "at 600 nm is measured at 10 timepoints (~7 min apart) on a SpectraMax M2E "
    "plate reader, capturing full coacervation kinetics in a single ~70-minute run. "
    "A Python database pipeline\u2014developed with GitHub Copilot in VS Code\u2014"
    "automates data ingestion, metric computation, figure generation, and LaTeX report "
    "compilation from raw plate-reader output. A full 15-system technical report was "
    "produced programmatically with no manual data handling.")

ly = section(ML, ly, LCOL_W, "Experiment:",
    "Fifteen systems were tested at 7 gpg hard water. Rhamnolipid was paired with "
    "two cationic polymers (Excel and KG30M). Three anionic surfactants\u2014SCG "
    "(AMISOFT CS-11), SLESS (Empicol SDD/O), and SLS\u2014were each screened against "
    "four cationic polymers: DADMAC (Merquat 740), AMT (AM Triquat), KG30M, and Excel. "
    "All surfactant and polymer stocks were aqueous premixes supplied by formulation partners "
    "(details: WS-20260115-00830).")

ly = section(ML, ly, LCOL_W, "Key Results:",
    "Rhamnolipid is the strongest coacervation driver tested: 91.7% precipitated wells "
    "paired with KG30M and 69.3% with Excel, both with near-instantaneous onset "
    "(t95 = 1.5 min), indicating broad composition-space reactivity and fast kinetics. "
    "Among cationic polymers, DADMAC is the most broadly reactive\u2014forming substantial "
    "coacervate with SCG (100%), SLESS (69%), and SLS (58%)\u2014while AMT is essentially "
    "inert (<5% for all three anionic surfactants). KG30M and Excel show intermediate "
    "reactivity, selectively co-precipitating with SCG and SLESS but not SLS. "
    "Coacervation kinetics span more than 30-fold across systems (t95 = 1.5\u201354 min); "
    "SCG\u2013DADMAC, the highest-precipitating anionic system, requires 54 min to reach "
    "equilibrium, suggesting a slow nucleation mechanism distinct from the fast "
    "electrostatic driven coacervation seen with Rhamnolipid. Single-timepoint screening "
    "would therefore systematically misrank systems with slower onset. Notably, "
    "Rhamnolipid produced 26.6% precipitated wells even without polymer, suggesting "
    "partial self-aggregation or co-precipitation with hardness ions.")

# ── NEXT STEPS now in right column above — nothing needed full-width ──────────

# ══════════════════════════════════════════════════════════════════════════════
# FOOTER
# ══════════════════════════════════════════════════════════════════════════════
c.setStrokeColor(black)
c.setLineWidth(0.5)
c.line(ML, FOOTER_Y + 8, MR, FOOTER_Y + 8)
c.setFont("Helvetica", 7)
c.setFillColor(GRAY)
footer_l = "Procter & Gamble Proprietary Information \u2013 Property of Procter & Gamble"
footer_r = "March 2026"
c.drawString(ML, FOOTER_Y, footer_l)
c.drawString(MR - pdfmetrics.stringWidth(footer_r, "Helvetica", 7), FOOTER_Y, footer_r)

c.save()
print(f"Saved: {OUT_PDF}")
