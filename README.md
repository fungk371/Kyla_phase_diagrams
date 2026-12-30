# Coacervation Phase Diagrams

Plan, run, upload and analyze coacervation phase-diagram experiments (Hamilton STAR + plate reader).
A phase diagram maps transmission (%T) over any two factors that were varied: surfactant, co-surfactant,
polymer, additive / salt, water hardness, pH, or anything stored in the optional `factors_json` column.
Low %T means turbid (coacervated / precipitated).

## Who can do what

- **Guide** and **Analyze**: every signed-in P&G user (viewer).
- **Manage data** (Plan, Prepare stocks, Upload results, Library, Experimental sets, Data & Nexus): the method owner only.
  Everyone can still filter and group by experimental set on the Analyze tab.

Set in `build-config.yaml`: `PHASE_ADMINS` (comma-separated emails, default `fung.k.1@pg.com`) and `PHASE_VIEWERS`
(`*` = all signed-in users, `` = admins only, or a list of emails). Running locally counts as owner. Rules are in `phase_access.py`.

## Analyze tab

Tick experiments, choose the two factors for the map axes, and **Build report**:

- plain-language summary (headline, what organises the response, timing, how to read it)
- phase maps with the clear/turbid line and the % of wells precipitated
- ranking table (precipitated %, strength, mean %T, t95) with CSV download
- dilution-curve analogues (fixed ratios traced through each map)
- kinetics (plate-average %T over time, t95)
- **Download report (.docx)**: everything above in one Word file

### Three variables (2D or 3D)

A plate varies two factors (surfactant x polymer). A third variable is a setting that is fixed on each plate but differs
between the ticked experiments, for example **co-surfactant share** (0 / 25 / 50 % of the surfactant), pH or water hardness.
Analyze offers every such setting under **Third variable** (co-surfactant share is chosen automatically when present). **Map view**:
Auto (2D maps, plus 3D when a third variable is set), 2D only, or 3D only. The 3D view stacks one %T map per level of the third
variable (one figure per polymer / pH / water combination) and the summary adds an "Effect of ..." line. Code: `phase_report.series_factors`,
`render_stack3d`. The co-surfactant share is derived as `cosurfactant_pct / (surfactant_pct + cosurfactant_pct)`; the surfactant axis is the
primary surfactant (e.g. rhamnolipid) and the co-surfactant follows from the share.

### Reads without a volumes sheet

Upload results > source **No sheet: standard 16 x 12 grid** stores plate-reader reads when the Excel sheet is not to hand: the default
design (16 log-spaced surfactant levels 0.14-5 %, 12 polymer levels 0.004-0.1 %, 250 uL) gives every well's composition, and file names like
`20260306 Rham_CAPB_75_25_AMT_7gpg` pre-fill surfactant, co-surfactant, share, polymer and water. The order of levels along the plate differs
between method versions (polymer or surfactant changing fastest), so it is detected from the data (a real phase map is smooth) and written to
the experiment's record. Stock volumes and batch ids stay empty; code in `phase_grid.py`.

Definitions follow the technical report: a well is precipitated below 75 %T; strength is the mean of 100 - %T over
precipitated wells; t95 is the first read where plate-average %T reaches 95 % of its final value.

## Experimental sets and close-out

Manage data > **Experimental sets** groups experiments by the question they answer. Each set has a name, purpose,
objective, notes, outcome, Nexus worksheet and its experiments (an experiment can be in several sets). The first run
creates four sets, including **Phase 1: single surfactant x polymer (20 pairs)**, purpose *Role of Coacervates in Wet
Conditioning*. Sets are stored in `phase_sets.json` (private, kept in BeautyFast storage; code in `phase_sets.py`).

**Close out** builds one zip to attach to the Nexus worksheet: Word report (with the set's purpose and objective),
Excel workbook (set details, ranking, experiments, wells at the analysed read), plots (PNG), CSV of every read and a
README. **Check set in Nexus** verifies the worksheet and all stock batch IDs; **Mark set as closed** records the date.

## What to run next (beta), difference map, run quality

- **What to run next** (Analyze): inside each map, the compositions that would pin the clear/turbid boundary down best, plus a
  zoomed range to send to the Plan tab; across a set, the polymer x surfactant pairs that behave unlike the rest and predictions
  (with error bars) for missing pairs. Logic and the reasons it improves with more data are in `phase_next.py`.
- **Difference map** (Analyze, tick two experiments): where one forms more coacervate than the other (`phase_report.build_difference`).
- **Run quality** (Manage data > Library): 0-100 score per plate and a list of missing details; tests and failed runs can be
  **archived** (hidden, never deleted). Scores also appear in the ranking and the Word report (`phase_quality.py`).
- **Performance link** (Manage data > Experimental sets, step 4): upload PTL wet friction (or any result) per pair to compare it
  with coacervation, polymer identity and surfactant identity (H2 vs H1), included in the close-out report (`phase_perf.py`).
- Reports print an **Analysis settings** block (date, axes, thresholds, site version) so they can be reproduced.

## Naming standard

Experiments are named `<surfactant system> x <polymer>`, e.g. `SLS x N3196` or `8/7/2 SLE3S SLS CAPB x JR30M`.
No dates, pH, water or notes in the name: they go in the description (run date, surfactant blend, polymer, pH, water,
reads, notes, previous name). A repeat of the same composition is called `(run 2)`. The Library tab shows the
standard and can check / apply it to every experiment (`phase_naming.py`); the Plan tab fills it in for new plans, and
uploaded experiments are named this way automatically. Old names are kept in each description.

## Run locally

```
pip install -r requirements.txt
python app.py        # http://localhost:5003
```

Data lives in `phase_diagrams.db` and a few `phase_*.json` files next to `app.py`. They are git-ignored.
Copy `.env.example` to `.env` for the two header chips (never commit `.env`):

- **Nexus**: `DATABRICKS_ACCESS_TOKEN` (local only). On BeautyFast the signed-in user's Databricks connection is used instead.
- **Cloud storage**: `BLOB_SAS_URL` + `AZURE_BLOB_CONTAINER_NAME` locally. On BeautyFast, `bf storage create` provides the
  storage automatically (`AZURE_STORAGE_CONNECTION_STRING` + `BEAUTYFAST_STORAGE_CONTAINER`).

## Publish on BeautyFast

1. `bf login`, then `bf storage create` (private storage for the database and experiment metadata).
2. Seed the storage once with your local data: `python -c "from dotenv import load_dotenv; load_dotenv(); import phase_storage; phase_storage.seed_storage()"`.
3. Commit, push, then `bf deploy`.

## Tests

```
python -m pytest -q
```

The Plan and Prepare tabs are still written for a surfactant x polymer design. The Analyze tab works for any factors.
