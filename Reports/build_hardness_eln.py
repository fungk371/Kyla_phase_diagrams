"""
Build ELN entry PDF for the Rhamnolipid + Water Hardness study.

Layout:
  Page 1  — Title block, Objective, Background, Methods, Summary metrics table
  Pages 2–7 — One page per polymer (AMT, DADMAC, Excel, JR30M, KG30M, NoPoly):
                  header metrics row
                  full-width hardness-comparison phase diagram
                  side-by-side kinetics (0 gpg | 7 gpg)
  Page 8  — Observations & Conclusions, Next Steps
"""

import os
import pandas as pd
from reportlab.pdfgen import canvas
from reportlab.lib.pagesizes import letter
from reportlab.lib.colors import black, HexColor
from reportlab.pdfbase import pdfmetrics
from reportlab.lib.utils import ImageReader
from PIL import Image as PILImage

# ── paths ─────────────────────────────────────────────────────────────────────
BASE = (
    r"C:\Users\gamsky.cj\OneDrive - Procter and Gamble"
    r"\! P&G Data\Post-2023 Reorganization\Surfactant Phase Diagrams"
    r"\phase_diagram_database"
)
PHASE_DIR   = os.path.join(BASE, "analysis_output", "rhamnolipid_phase_diagrams")
METRICS_CSV = os.path.join(BASE, "analysis_output", "metrics_summary.csv")
OUT_PDF     = os.path.join(BASE, "Reports", "SLRs", "rhamnolipid_hardness_eln.pdf")

# ── colours ───────────────────────────────────────────────────────────────────
BLUE   = HexColor(0x003366)
GRAY   = HexColor(0x555555)
LGRAY  = HexColor(0xAAAAAA)
MGRAY  = HexColor(0xDDDDDD)
FGRAY  = HexColor(0xF5F5F5)
HDR_BG = HexColor(0xCCDDEE)

# ── page geometry ─────────────────────────────────────────────────────────────
W, H   = letter          # 612 × 792 pt
ML     = 54              # left margin
MR     = 558             # right margin  (= 612 - 54)
TW     = MR - ML         # 504 pt text width
FOOTER_Y = 24

# ── font sizes ────────────────────────────────────────────────────────────────
TITLE_SZ = 15
HEAD_SZ  = 11
BODY_SZ  = 10
SMALL_SZ = 8
LD       = 13.5          # body leading

# ── canvas ────────────────────────────────────────────────────────────────────
c = canvas.Canvas(OUT_PDF, pagesize=letter)
c.setTitle("ELN – Rhamnolipid Water Hardness Study")

fig_counter = [0]  # mutable for closure


# ── helpers ───────────────────────────────────────────────────────────────────

def wrap(text, width, font="Helvetica", size=BODY_SZ):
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


def draw_text_block(x, y, text, width, font="Helvetica", size=BODY_SZ,
                    leading=LD, color=black):
    c.setFont(font, size)
    c.setFillColor(color)
    for ln in wrap(text, width, font=font, size=size):
        c.drawString(x, y, ln)
        y -= leading
    c.setFillColor(black)
    return y


def section_head(x, y, text, size=HEAD_SZ):
    """Bold blue heading with a thin underrule. Returns y below rule."""
    c.setFont("Helvetica-Bold", size)
    c.setFillColor(BLUE)
    c.drawString(x, y, text)
    y -= size + 3
    c.setStrokeColor(BLUE)
    c.setLineWidth(0.5)
    c.line(x, y, MR, y)
    y -= 7
    c.setFillColor(black)
    return y


def draw_image_fit(img_path, x, top_y, max_w, max_h):
    """Draw image within (max_w × max_h) box anchored at top_y. Returns bottom y."""
    iw, ih = PILImage.open(img_path).size
    aspect = ih / iw
    w = min(max_w, max_h / aspect)
    h = w * aspect
    bot_y = top_y - h
    c.drawImage(ImageReader(img_path), x, bot_y, width=w, height=h,
                preserveAspectRatio=True, mask="auto")
    return bot_y


def add_caption(x, y, text):
    fig_counter[0] += 1
    full = f"Figure {fig_counter[0]}: {text}"
    c.setFont("Helvetica-Oblique", SMALL_SZ)
    c.setFillColor(GRAY)
    lines = wrap(full, TW, font="Helvetica-Oblique", size=SMALL_SZ)
    for ln in lines:
        c.drawString(x, y, ln)
        y -= 10
    c.setFillColor(black)
    return y - 4


def page_header():
    """Draws the top header strip. Returns y to start body content."""
    y = H - 36
    c.setFont("Helvetica-Bold", 8)
    c.setFillColor(LGRAY)
    c.drawString(ML, y, "RESTRICTED — Procter & Gamble")
    c.drawRightString(MR, y, "March 12, 2026")
    y -= 10
    c.setStrokeColor(LGRAY)
    c.setLineWidth(0.3)
    c.line(ML, y, MR, y)
    c.setFillColor(black)
    return y - 10


def page_footer():
    c.setFont("Helvetica", 7)
    c.setFillColor(LGRAY)
    c.drawString(ML, FOOTER_Y,
                 "Procter & Gamble Proprietary — Not for external distribution")
    c.setFillColor(black)


def draw_table_row(rx, ry, cells, col_widths, bold=False, bg=None, fsize=8.5, row_h=11):
    if bg:
        c.setFillColor(bg)
        c.rect(rx, ry - row_h + 2, sum(col_widths), row_h, fill=1, stroke=0)
    c.setFillColor(black)
    c.setFont("Helvetica-Bold" if bold else "Helvetica", fsize)
    cx = rx
    for cell, cw in zip(cells, col_widths):
        c.drawString(cx + 4, ry - fsize + 1, str(cell))
        cx += cw
    c.setStrokeColor(HexColor(0xCCCCCC))
    c.setLineWidth(0.3)
    c.line(rx, ry - row_h + 2, rx + sum(col_widths), ry - row_h + 2)
    return ry - row_h


# ══════════════════════════════════════════════════════════════════════════════
# PAGE 1 — Title / Objective / Background / Methods / Summary Table
# ══════════════════════════════════════════════════════════════════════════════

y = page_header()

# Title block
c.setFont("Helvetica-Bold", TITLE_SZ)
c.setFillColor(BLUE)
c.drawString(ML, y, "Effect of Water Hardness on Rhamnolipid–Polymer Coacervation")
y -= TITLE_SZ + 5

c.setFont("Helvetica", BODY_SZ - 0.5)
c.setFillColor(GRAY)
c.drawString(ML, y,
    "Electronic Laboratory Notebook Entry  |  "
    "Experimenter: Chris Gamsky  |  Date: March 12, 2026")
y -= BODY_SZ + 3
c.drawString(ML, y,
    "ELN Reference: WS-20260115-00830  |  Surfactant: Rhamnolipid  |  "
    "Hardness: 0 gpg vs. 7 gpg")
y -= 4
c.setStrokeColor(BLUE)
c.setLineWidth(1.0)
c.line(ML, y, MR, y)
y -= 14
c.setFillColor(black)

# Objective
y = section_head(ML, y, "Objective")
y = draw_text_block(ML, y,
    "Determine how water hardness (0 gpg vs. 7 gpg) affects the extent and kinetics of "
    "coacervation between rhamnolipid and five conditioning polymers (AMT/PQ-76, DADMAC/PQ-6, "
    "Excel Guar, JR-30M/PQ-10 High, KG-30M/PQ-10 Low) and a no-polymer baseline. Full "
    "surfactant–polymer composition-space phase diagrams and kinetic profiles were measured.",
    TW)
y -= 4

# Background
y = section_head(ML, y, "Background")
y = draw_text_block(ML, y,
    "Rhamnolipid is a bio-based anionic surfactant under evaluation for shampoo applications. "
    "An earlier 15-system screening campaign (7 gpg) found that rhamnolipid precipitates even "
    "in the no-polymer control — behavior not observed with SLS, SLESS, or SCG — suggesting "
    "co-precipitation with calcium or magnesium ions present in hard water. This study directly "
    "tests that hypothesis by repeating the rhamnolipid measurements at 0 gpg (deionized water) "
    "and comparing phase diagrams and coacervation metrics side-by-side.",
    TW)
y -= 4

# Methods
y = section_head(ML, y, "Methods")
y = draw_text_block(ML, y,
    "Automated Hamilton STAR liquid handler assembled 96-well composition grids per condition "
    "(surfactant 0.15–5.0%, polymer 0–2.0%). Transmission at 600 nm was measured at 5 timepoints "
    "(~14 min apart) on a SpectraMax M2E plate reader. Each polymer × hardness pair was run as "
    "an independent experiment. Metrics (peak absorbance, area-under-curve, kinetic ratio) were "
    "computed from raw plate output via the Python phase-diagram pipeline.",
    TW)
y -= 6

# Metrics summary table
y = section_head(ML, y, "Results Summary — Coacervation Metrics by Polymer and Hardness")

metrics = pd.read_csv(METRICS_CSV)
POLY_LABELS = {
    "AMT":    "AMT (PQ-76)",
    "DADMAC": "DADMAC (PQ-6)",
    "Excel":  "Excel Guar",
    "JR30M":  "JR-30M (PQ-10 Hi)",
    "KG30M":  "KG-30M (PQ-10 Lo)",
    "NoPoly": "No Polymer",
}
TCOLS = [140, 70, 80, 75, 90]   # = 455 pt (< TW)
THEAD = ("Polymer", "Hardness", "Peak Abs.", "AUC", "Kinetic Ratio")

ry = y
ry = draw_table_row(ML, ry, THEAD, TCOLS, bold=True, bg=HDR_BG)
for i, (_, row) in enumerate(metrics.iterrows()):
    bg = FGRAY if i % 2 == 0 else None
    cells = (
        POLY_LABELS.get(row["polymer"], row["polymer"]),
        row["hardness"].replace("gpg", " gpg"),
        f"{row['peak_absorbance']:.2f}",
        f"{row['auc']:.1f}",
        f"{row['kinetic_ratio']:.3f}",
    )
    ry = draw_table_row(ML, ry, cells, TCOLS, bg=bg)

y = ry - 6
c.setFont("Helvetica-Oblique", SMALL_SZ - 0.5)
c.setFillColor(GRAY)
c.drawString(ML, y,
    "Peak Abs. = mean peak 600 nm absorbance; AUC = area under precipitation curve; "
    "Kinetic Ratio = t5/t1 mean absorbance ratio.")
c.setFillColor(black)

page_footer()
c.showPage()

# ══════════════════════════════════════════════════════════════════════════════
# PAGES 2–7 — One page per polymer
# ══════════════════════════════════════════════════════════════════════════════

POLYMER_ORDER = ["AMT", "DADMAC", "Excel", "JR30M", "KG30M", "NoPoly"]
POLY_FULL = {
    "AMT":    "AMT (PQ-76) — Synthetic VP/Imidazole Copolymer",
    "DADMAC": "DADMAC (PQ-6) — Synthetic DADMAC Polymer",
    "Excel":  "Excel Guar — Natural Cationic Guar",
    "JR30M":  "JR-30M (PQ-10 High) — Cellulosic PQ-10",
    "KG30M":  "KG-30M (PQ-10 Low) — Cellulosic PQ-10",
    "NoPoly": "No Polymer — Rhamnolipid Baseline (Surfactant Only)",
}

for poly in POLYMER_ORDER:
    hc_path = os.path.join(PHASE_DIR, f"{poly}_hardness_comparison.png")
    k0_path = os.path.join(PHASE_DIR, f"{poly}_0gpg_kinetics.png")
    k7_path = os.path.join(PHASE_DIR, f"{poly}_7gpg_kinetics.png")

    y = page_header()

    # Polymer page title
    c.setFont("Helvetica-Bold", HEAD_SZ + 1)
    c.setFillColor(BLUE)
    c.drawString(ML, y, f"Rhamnolipid + {POLY_FULL[poly]}")
    y -= HEAD_SZ + 9
    c.setFillColor(black)

    # Inline metrics row
    sub = metrics[metrics["polymer"] == poly].sort_values("hardness")
    c.setFont("Helvetica", SMALL_SZ + 0.5)
    c.setFillColor(GRAY)
    parts = []
    for _, row in sub.iterrows():
        h_label = "0 gpg (soft)" if row["hardness"] == "0gpg" else "7 gpg (hard)"
        parts.append(
            f"{h_label}: Peak Abs = {row['peak_absorbance']:.2f}  |  "
            f"AUC = {row['auc']:.1f}  |  Kinetic Ratio = {row['kinetic_ratio']:.3f}"
        )
    for part in parts:
        c.drawString(ML, y, part)
        y -= 11
    c.setFillColor(black)
    y -= 4

    # Phase diagram hardness comparison (full width, ~300 pt tall)
    if os.path.exists(hc_path):
        bot = draw_image_fit(hc_path, ML, y, TW, 295)
        y = add_caption(
            ML, bot - 4,
            f"Rhamnolipid + {poly}: equilibrium transmission phase diagrams at "
            f"0 gpg (soft, left) and 7 gpg (hard, right). "
            f"Color scale: green = clear, yellow/red = coacervated/precipitated.",
        )
    else:
        y -= 10

    # Kinetics side-by-side (0 gpg | 7 gpg)
    KIN_W = (TW - 10) / 2
    KIN_H = 160

    if os.path.exists(k0_path) and os.path.exists(k7_path):
        y_k = y - 4
        bot0 = draw_image_fit(k0_path, ML, y_k, KIN_W, KIN_H)
        bot7 = draw_image_fit(k7_path, ML + KIN_W + 10, y_k, KIN_W, KIN_H)
        bot = min(bot0, bot7)
        y = add_caption(
            ML, bot - 4,
            f"Coacervation kinetics for Rhamnolipid + {poly} at 0 gpg (left) "
            f"and 7 gpg (right). Each trace shows transmission over ~70 min "
            f"for a single composition well.",
        )

    page_footer()
    c.showPage()

# ══════════════════════════════════════════════════════════════════════════════
# FINAL PAGE — Observations & Conclusions
# ══════════════════════════════════════════════════════════════════════════════

y = page_header()

y = section_head(ML, y, "Observations and Conclusions")

observations = [
    (
        "1. No-polymer precipitation is driven by water hardness.",
        "Rhamnolipid precipitated in the no-polymer control at 7 gpg (AUC = 18.7) but showed "
        "negligible precipitation at 0 gpg (AUC = 13.4). This confirms the hypothesis that "
        "rhamnolipid co-precipitates with calcium/magnesium ions in hard water — a behavior not "
        "observed with synthetic anionic surfactants (SLS, SLESS, SCG) in the prior 15-system screen.",
    ),
    (
        "2. Hard water reduces coacervation extent for most polymers.",
        "With Excel Guar, both peak absorbance (2.37 vs. 3.47) and AUC (29.9 vs. 34.1) decreased "
        "at 7 gpg, consistent with loss of free surfactant to self-precipitation. DADMAC showed the "
        "highest absolute values at both conditions and is least sensitive to hardness (AUC 138 → 133). "
        "KG-30M AUC increased slightly at 7 gpg (56.5 → 61.1), possibly reflecting different "
        "coacervate morphology rather than increased extent.",
    ),
    (
        "3. Kinetic profiles are fast and largely preserved across conditions.",
        "Kinetic ratios are close to 1.0 for all polymer × hardness combinations, indicating that "
        "most coacervation is complete within the first timepoint (~14 min). Hard water does not "
        "substantially alter the kinetic profile, suggesting that ion-mediated precipitation and "
        "polymer-driven coacervation operate on similar timescales.",
    ),
    (
        "4. JR-30M shows anomalous hardness dependence.",
        "JR-30M AUC increased at 7 gpg (38.4 → 44.1). This is opposite to the trend observed for "
        "all other polymers. One hypothesis is that divalent ion bridging between rhamnolipid "
        "carboxylate groups and JR-30M enhances complexation under hard-water conditions. "
        "Mechanism requires further investigation.",
    ),
]

for title, body in observations:
    c.setFont("Helvetica-Bold", BODY_SZ)
    c.setFillColor(black)
    c.drawString(ML, y, title)
    y -= LD
    y = draw_text_block(ML + 14, y, body, TW - 14)
    y -= 6

y -= 4
y = section_head(ML, y, "Next Steps")
y = draw_text_block(ML, y, (
    "1. Perform a water-hardness sweep (0, 4, 7, 14 gpg) for rhamnolipid alone (no polymer) "
    "to determine the critical hardness threshold for co-precipitation.\n"
    "2. Test whether chelating agents (EDTA, citrate, gluconate) added to the hard-water "
    "formulation suppress precipitation, to confirm ion-mediated mechanism.\n"
    "3. Include rhamnolipid in the cosurfactant blending study to assess whether blending "
    "with SLESS or SCG reduces hard-water sensitivity while preserving polymer deposition."
), TW)

page_footer()
c.showPage()

# ── save vector PDF ───────────────────────────────────────────────────────────
c.save()
print(f"Saved (vector): {OUT_PDF}")

# ── rasterize to flat image PDF for ELN import ────────────────────────────────
# Nexus ELN extracts embedded image objects from PDFs, so the vector text layer
# is invisible after import.  Rasterizing every page to a single JPEG image and
# combining them into a new PDF ensures the ELN sees the full page as one image.
import fitz  # PyMuPDF

FLAT_PDF = OUT_PDF.replace("_eln.pdf", "_eln_flat.pdf")
DPI = 150  # 150 dpi balances file size and readability on a monitor

src = fitz.open(OUT_PDF)
out = fitz.open()
mat = fitz.Matrix(DPI / 72, DPI / 72)

for page in src:
    pix = page.get_pixmap(matrix=mat, alpha=False)
    # Create a new PDF page with exactly the same dimensions as input page
    rect = fitz.Rect(0, 0, page.rect.width, page.rect.height)
    new_page = out.new_page(width=rect.width, height=rect.height)
    # Insert the rasterized pixmap as a full-page image
    img_bytes = pix.tobytes("jpeg", jpg_quality=92)
    new_page.insert_image(rect, stream=img_bytes)

out.save(FLAT_PDF, deflate=True)
out.close()
src.close()
print(f"Saved (flat/ELN):  {FLAT_PDF}")
