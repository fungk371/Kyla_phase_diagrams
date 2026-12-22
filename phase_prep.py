"""Stock-solution preparation sheets for phase-diagram experiments.

A preparation sheet is a small chain of stocks. Each stock is either
  * "raw":    made from one or more raw materials (each with its own as-received active %), topped up with water, or
  * "dilute": made by diluting another stock in the sheet (e.g. 7.5% from the 15% stock).
Each stock says how much solution the experiment needs. The calculator works backwards, so a parent stock's batch also covers
what its dilutions draw from it, and it adds up the raw materials to weigh out. Everything is w/w, in grams.
Actual weights (what was really weighed) give the actual %, and dilutions below that stock are recalculated from it.
"""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

import phase_planner as planner

PREPS_PATH = Path("phase_preps.json")
KINDS = ("raw", "dilute")
PLAN_ROLES = ("AS1", "AS2", "PS1", "PS2")


def _num(value, label: str, minimum: float | None = None, default: float | None = None) -> float:
    if value in (None, ""):
        if default is None:
            raise ValueError(f"{label} is required.")
        return default
    try:
        out = float(value)
    except (TypeError, ValueError):
        raise ValueError(f"{label} must be a number.") from None
    if minimum is not None and out < minimum:
        raise ValueError(f"{label} must be at least {minimum:g}.")
    return out


def _order(stocks: list[dict]) -> list[dict]:
    """Parents before children; reject unknown parents, duplicates and cycles."""
    ids = [s["id"] for s in stocks]
    if len(set(ids)) != len(ids):
        raise ValueError("Each stock needs its own id.")
    by_id = {s["id"]: s for s in stocks}
    done: list[dict] = []
    seen: set[str] = set()

    def visit(stock: dict, trail: tuple[str, ...]) -> None:
        if stock["id"] in seen:
            return
        if stock["id"] in trail:
            raise ValueError("Stocks cannot be made from each other in a loop.")
        if stock["kind"] == "dilute":
            parent = by_id.get(stock["parent"])
            if parent is None:
                raise ValueError(f"{stock['name']}: pick the stock it is diluted from.")
            visit(parent, trail + (stock["id"],))
        seen.add(stock["id"])
        done.append(stock)

    for stock in stocks:
        visit(stock, ())
    return done


def _clean(spec: dict) -> list[dict]:
    rows = []
    for i, raw in enumerate(spec.get("stocks") or [], 1):
        sid = str(raw.get("id") or f"S{i}").strip()
        name = str(raw.get("name") or sid).strip()
        kind = raw.get("kind", "raw")
        if kind not in KINDS:
            raise ValueError(f"{name}: kind must be raw or dilute.")
        stock = {"id": sid, "name": name, "kind": kind, "batch_id": str(raw.get("batch_id") or "").strip(),
                 "note": str(raw.get("note") or "").strip(), "actual": raw.get("actual") or {},
                 "role": raw.get("role") if raw.get("role") in PLAN_ROLES else ""}
        density = _num(raw.get("density"), f"{name}: density", 0.1, 1.0)
        stock["density"] = density
        if raw.get("needed_g") not in (None, ""):
            need = _num(raw.get("needed_g"), f"{name}: amount needed", 0)
        else:
            need = _num(raw.get("needed_mL"), f"{name}: volume needed", 0, 0.0) * density
        stock["own_need_g"] = need
        if kind == "dilute":
            stock["parent"] = str(raw.get("parent") or "").strip()
            stock["target_pct"] = _num(raw.get("target_pct"), f"{name}: target %", 1e-9)
        else:
            comps = []
            for c in raw.get("components") or []:
                comps.append({"name": str(c.get("name") or "Material").strip(),
                              "batch_id": str(c.get("batch_id") or "").strip(),
                              "raw_active_pct": _num(c.get("raw_active_pct"), f"{name}: as-received active %", 1e-9),
                              "target_pct": _num(c.get("target_pct"), f"{name}: target active %", 1e-9)})
            if not comps:
                raise ValueError(f"{name}: add at least one raw material.")
            stock["components"] = comps
            stock["target_pct"] = sum(c["target_pct"] for c in comps)
        rows.append(stock)
    if not rows:
        raise ValueError("Add at least one stock.")
    return _order(rows)


def _actual(stock: dict, parent_pct: float | None) -> dict | None:
    """Actual % from the weights typed in after weighing (None if none entered).

    Weigh-first: if only the stock (or the single raw material) is weighed and the water is left blank, the water to add is
    worked out so the target % is hit exactly, whatever was weighed (same as the lab's Polymer Dilution Calculator).
    """
    act = stock["actual"]
    water = act.get("water_g")
    target = stock["target_pct"]
    if stock["kind"] == "dilute":
        grams = act.get("parent_g")
        if grams in (None, ""):
            return None
        grams = float(grams)
        if water in (None, ""):
            if not parent_pct or grams <= 0:
                return None
            add = grams * (parent_pct / target - 1)
            return {"total_g": grams + add, "pct": target, "water_to_add_g": add}
        water = float(water)
        total = grams + water
        return {"total_g": total, "pct": parent_pct * grams / total} if total > 0 and parent_pct else None
    weights = act.get("components") or []
    if len(stock["components"]) == 1 and weights and weights[0] not in (None, "") and water in (None, ""):
        grams = float(weights[0])
        add = grams * (stock["components"][0]["raw_active_pct"] / target - 1)
        return {"total_g": grams + add, "pct": target, "water_to_add_g": add} if grams > 0 and add >= 0 else None
    if not weights or water in (None, "") or any(w in (None, "") for w in weights):
        return None
    weights = [float(w) for w in weights]
    total = sum(weights) + float(water)
    if total <= 0:
        return None
    pct = sum(c["raw_active_pct"] * w for c, w in zip(stock["components"], weights)) / total
    return {"total_g": total, "pct": pct}


def prep_sheet(spec: dict) -> dict:
    stocks = _clean(spec)
    overage = _num(spec.get("overage_pct"), "Overage %", 0, 0.0)
    by_id = {s["id"]: s for s in stocks}
    warnings: list[str] = []

    # forward: the concentration each stock really has (actual if weighed, else target)
    for s in stocks:
        parent_pct = by_id[s["parent"]]["pct"] if s["kind"] == "dilute" else None
        if s["kind"] == "dilute" and s["target_pct"] > parent_pct * (1 + 1e-9):
            raise ValueError(f"{s['name']}: target {s['target_pct']:g}% is stronger than "
                             f"{by_id[s['parent']]['name']} ({parent_pct:.4g}%).")
        s["actual_result"] = _actual(s, parent_pct)
        s["pct"] = s["actual_result"]["pct"] if s["actual_result"] else s["target_pct"]
        s["pct_source"] = "actual" if s["actual_result"] else "target"
        s["draw_g"] = 0.0

    # backward: how much of each stock to make, children first
    out = {}
    for s in reversed(stocks):
        required = s["own_need_g"] * (1 + overage / 100) + s["draw_g"]
        s["required_g"] = required
        if s["kind"] == "dilute":
            parent = by_id[s["parent"]]
            parent_g = required * s["target_pct"] / parent["pct"]
            parent["draw_g"] += parent_g
            lines = [{"material": parent["name"], "grams": parent_g, "kind": "stock", "batch_id": parent["batch_id"]}]
            water = required - parent_g
        else:
            lines = [{"material": c["name"], "grams": required * c["target_pct"] / c["raw_active_pct"],
                      "kind": "raw", "raw_active_pct": c["raw_active_pct"], "batch_id": c["batch_id"]} for c in s["components"]]
            water = required - sum(l["grams"] for l in lines)
            if water < -1e-9:
                raise ValueError(f"{s['name']}: the raw materials add up to more than the batch. "
                                 "Use more concentrated materials or a lower target.")
        out[s["id"]] = (lines, max(water, 0.0))

    result_stocks, raw_totals = [], {}
    for s in stocks:  # preparation order: parents first
        lines, water = out[s["id"]]
        for l in lines:
            if l["kind"] == "raw":
                raw_totals[l["material"]] = raw_totals.get(l["material"], 0.0) + l["grams"]
        made = s["actual_result"]["total_g"] if s["actual_result"] else None
        if made is not None and made + 1e-9 < s["required_g"]:
            warnings.append(f"{s['name']}: made {made:.2f} g but {s['required_g']:.2f} g is needed.")
        add = s["actual_result"].get("water_to_add_g") if s["actual_result"] else None
        result_stocks.append({
            "id": s["id"], "name": s["name"], "kind": s["kind"], "parent": s.get("parent", ""), "role": s["role"],
            "batch_id": s["batch_id"], "note": s["note"],
            "target_pct": round(s["target_pct"], 6), "pct": round(s["pct"], 6), "pct_source": s["pct_source"],
            "own_need_g": round(s["own_need_g"], 3), "draw_g": round(s["draw_g"], 3), "required_g": round(s["required_g"], 3),
            "volume_mL": round(s["required_g"] / s["density"], 2),
            "lines": [{**l, "grams": round(l["grams"], 3)} for l in lines], "water_g": round(water, 3),
            "water_to_add_g": None if add is None else round(add, 3),
            "actual_total_g": None if made is None else round(made, 3),
            "actual_pct": None if made is None else round(s["actual_result"]["pct"], 4),
        })
    plan_values = {s["role"]: {"pct": round(s["pct"], 5), "batch_id": s["batch_id"], "name": s["name"]} for s in result_stocks if s["role"]}
    return {"stocks": result_stocks, "raw_totals": [{"material": k, "grams": round(v, 3)} for k, v in raw_totals.items()],
            "plan_values": plan_values, "warnings": warnings, "overage_pct": overage}


NEXUS_COLUMNS = ("Solution", "Role in plan", "Target %", "Actual % (exact)", "Ingredient", "Ingredient batch ID", "Grams used",
                 "Total made (g)", "New batch ID (FIS / Nexus)", "Notes")


def nexus_csv(name: str, sheet: dict, prepared_by: str = "") -> str:
    """One row per ingredient of every solution, ready to copy into FIS/Nexus as a consumable.

    Grams are what was actually weighed when typed in (water-to-add for weigh-first), otherwise the planned amount.
    The 'New batch ID' column is left blank to fill in with the ID FIS/Nexus returns, then paste it back into the Prepare tab.
    """
    def q(v):
        return '"' + str(v).replace('"', '""') + '"'
    rows = [[q(f"Solution records: {name}" + (f" - prepared by {prepared_by}" if prepared_by else ""))], [q(c) for c in NEXUS_COLUMNS]]
    for s in sheet["stocks"]:
        first = True
        water = s["water_to_add_g"] if s["water_to_add_g"] is not None else s["water_g"]
        total = s["actual_total_g"] if s["actual_total_g"] is not None else s["required_g"]
        pct = s["actual_pct"] if s["actual_pct"] is not None else s["target_pct"]
        for l in s["lines"] + [{"material": "Water", "grams": water, "batch_id": "", "kind": "water"}]:
            rows.append([q(s["name"] if first else ""), q(s["role"] if first else ""), q(f"{s['target_pct']:g}" if first else ""),
                         q(f"{pct:.4f}" if first else ""), q(l["material"]), q(l.get("batch_id", "")), q(f"{l['grams']:.3f}"),
                         q(f"{total:.3f}" if first else ""), q(s["batch_id"] if first else ""), q(s["note"] if first else "")])
            first = False
    return "\r\n".join(",".join(r) for r in rows) + "\r\n"


def sheet_csv(name: str, sheet: dict) -> str:
    """Printable weighing sheet: one block per stock in preparation order, with blank 'actual' columns to fill in."""
    def q(v):
        return '"' + str(v).replace('"', '""') + '"'
    rows = [[q(f"Stock preparation: {name}")], [], [q(c) for c in ("Step", "Stock", "Target %", "Batch (g)", "Add", "Planned (g)", "Actual (g)")]]
    for i, s in enumerate(sheet["stocks"], 1):
        first = True
        items = [(l["material"], l["grams"]) for l in s["lines"]] + [("Water", s["water_g"])]
        for material, grams in items:
            rows.append([q(i if first else ""), q(s["name"] if first else ""), q(f"{s['target_pct']:g}" if first else ""),
                         q(f"{s['required_g']:.2f}" if first else ""), q(material), q(f"{grams:.3f}"), q("")])
            first = False
        if s["batch_id"]:
            rows.append([q(""), q(f"Batch ID: {s['batch_id']}")])
    rows += [[], [q("Raw materials to weigh (all stocks)")]]
    rows += [[q(r["material"]), q(f"{r['grams']:.3f} g")] for r in sheet["raw_totals"]]
    return "\r\n".join(",".join(r) for r in rows) + "\r\n"


def spec_from_plan(plan_spec: dict, plan: dict, raw_active_pct: float = 100.0) -> dict:
    """Starting preparation sheet for a planned experiment: surfactant stocks, polymer parent solution and its dilutions."""
    stocks_pct = plan["stocks"]
    plan_spec = plan.get("spec") or plan_spec      # the planner's spec has the defaults filled in
    prep = plan["prep"]
    need = lambda key: round(prep.get(key, {}).get("total_uL", 0) / 1000, 3)
    stocks = []
    surf = plan_spec.get("surf_name") or "Surfactant"
    poly = plan_spec.get("poly_name") or "Polymer"
    if stocks_pct.get("AS2"):
        stocks.append({"id": "AS2", "role": "AS2", "name": f"{stocks_pct['AS2']:g}% active {surf}", "kind": "raw",
                       "components": [{"name": surf, "raw_active_pct": raw_active_pct, "target_pct": stocks_pct["AS2"]}],
                       "needed_mL": need("AS2"), "batch_id": plan["ids"].get("AS2", "")})
        if stocks_pct.get("AS1"):
            stocks.append({"id": "AS1", "role": "AS1", "name": f"{stocks_pct['AS1']:g}% {surf} (dilution of AS2)", "kind": "dilute", "parent": "AS2",
                           "target_pct": stocks_pct["AS1"], "needed_mL": need("AS1"), "batch_id": plan["ids"].get("AS1", "")})
    parent = plan_spec.get("poly_parent_pct")
    if (stocks_pct.get("PS1") or stocks_pct.get("PS2")) and parent:
        stocks.append({"id": "PSP", "name": f"{float(parent):g}% {poly} solution", "kind": "raw",
                       "components": [{"name": poly, "raw_active_pct": 100.0, "target_pct": float(parent)}], "needed_mL": 0})
        for key in ("PS2", "PS1"):
            if stocks_pct.get(key):
                stocks.append({"id": key, "role": key, "name": f"{stocks_pct[key]:g}% {poly} ({key})", "kind": "dilute", "parent": "PSP",
                               "target_pct": stocks_pct[key], "needed_mL": need(key), "batch_id": plan["ids"].get(key, "")})
    return {"name": plan_spec.get("experiment_name") or "", "overage_pct": plan_spec.get("overage_pct", 20), "stocks": stocks}


# ---- saved preparation sheets -------------------------------------------- #
def _load() -> dict:
    try:
        data = json.loads(PREPS_PATH.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_prep(spec: dict, prep_id: str = "", plan_id: str = "", notes: str = "") -> dict:
    preps = _load()
    now = datetime.now().strftime("%Y-%m-%d %H:%M")
    prep_id = prep_id.strip()
    if not prep_id:
        base = "PREP-" + datetime.now().strftime("%Y%m%d-%H%M%S")
        prep_id, n = base, 1
        while prep_id in preps:
            n += 1
            prep_id = f"{base}-{n}"
    old = preps.get(prep_id, {})
    preps[prep_id] = {"prep_id": prep_id, "name": str(spec.get("name") or prep_id), "created": old.get("created", now),
                      "updated": now, "plan_id": plan_id.strip(), "notes": notes.strip(), "spec": spec}
    PREPS_PATH.write_text(json.dumps(preps, indent=2), encoding="utf-8")
    return preps[prep_id]


def list_preps() -> list[dict]:
    rows = [{k: p.get(k, "") for k in ("prep_id", "name", "created", "updated", "plan_id")} for p in _load().values()]
    return sorted(rows, key=lambda p: p["created"], reverse=True)


def get_prep(prep_id: str) -> dict | None:
    return _load().get(prep_id)


def delete_prep(prep_id: str) -> bool:
    preps = _load()
    if preps.pop(prep_id, None) is None:
        return False
    PREPS_PATH.write_text(json.dumps(preps, indent=2), encoding="utf-8")
    return True
