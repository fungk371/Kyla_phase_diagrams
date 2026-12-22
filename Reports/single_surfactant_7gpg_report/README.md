# Single-Surfactant 7 gpg Technical Report

This package was generated from the SQLite database in `data/phase_diagrams.db`.

## Contents

- `main.tex`: main LaTeX source
- `figures/`: regenerated contour and kinetics figures
- `tables/`: condensed LaTeX tables used by the report
- `data/`: CSV exports backing the tables

## Build

If a TeX distribution is installed, compile with:

```powershell
pdflatex -interaction=nonstopmode -halt-on-error main.tex
pdflatex -interaction=nonstopmode -halt-on-error main.tex
```

No local `pdflatex` executable was detected when this package was generated, so compilation may need to be done on a machine with a TeX distribution installed.
