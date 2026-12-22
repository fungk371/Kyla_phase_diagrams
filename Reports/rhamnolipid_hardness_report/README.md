# Rhamnolipid Water-Hardness Technical Report

Generated from `data/phase_diagrams.db` by `Reports/build_rhamnolipid_hardness_report.py`.

## Build

```powershell
cd Reports/rhamnolipid_hardness_report
pdflatex -interaction=nonstopmode -halt-on-error main.tex
biber main
pdflatex -interaction=nonstopmode -halt-on-error main.tex
pdflatex -interaction=nonstopmode -halt-on-error main.tex
```
