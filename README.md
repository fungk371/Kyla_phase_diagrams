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
