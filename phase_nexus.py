"""Read-only Nexus checks (Databricks SQL) for batch ids and worksheet ids.

Authentication mirrors the coacervation site: the signed-in user's forwarded
token (``X-Databricks-Access-Token``) when present, otherwise
``DATABRICKS_ACCESS_TOKEN`` from ``.env``. Nothing is ever written to Nexus.
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import pandas as pd

try:
    from databricks import sql as _dbsql
except Exception:  # pragma: no cover - package missing
    _dbsql = None

try:
    from dotenv import load_dotenv
except Exception:  # pragma: no cover
    def load_dotenv(*_a, **_k):  # type: ignore
        return False

NEXUS = "cdl_beauty_prod.silver_nexus"
MAX_IDS = 60
# Non-secret defaults, identical to build-config.yaml (the deployed app gets them as env vars).
DEFAULT_HOST = "adb-7620231096555687.7.azuredatabricks.net"
DEFAULT_HTTP_PATH = "/sql/1.0/warehouses/dafdca59f4814dd3"


def _token() -> str | None:
    from flask import has_request_context, request

    if has_request_context():
        token = request.headers.get("X-Databricks-Access-Token")
        if token:
            return token
    for folder in (Path.cwd(), Path(__file__).resolve().parent):
        env = folder / ".env"
        if env.exists():
            load_dotenv(env, override=True)
    return os.getenv("DATABRICKS_ACCESS_TOKEN") or os.getenv("DATABRICKS_TOKEN") or None


def status() -> dict[str, Any]:
    """Readiness without opening a connection."""
    host = os.getenv("DATABRICKS_SERVER_HOSTNAME") or DEFAULT_HOST
    path = os.getenv("DATABRICKS_HTTP_PATH") or DEFAULT_HTTP_PATH
    token = bool(_token())
    return {"package_installed": _dbsql is not None, "token_configured": token,
            "server_hostname": host or "", "http_path": path or "",
            "ready": bool(_dbsql is not None and host and path and token)}


def _connect():
    state = status()
    if not state["package_installed"]:
        raise RuntimeError("databricks-sql-connector is not installed.")
    if not (state["server_hostname"] and state["http_path"]):
        raise RuntimeError("Databricks hostname / HTTP path are not configured.")
    if not state["token_configured"]:
        raise RuntimeError("No Databricks token. Add DATABRICKS_ACCESS_TOKEN to .env "
                           "(local) or sign in through BeautyFast.")
    return _dbsql.connect(
        server_hostname=state["server_hostname"], http_path=state["http_path"],
        access_token=_token(), _retry_stop_after_attempts_count=3,
        user_agent_entry="Phase-Diagram-Platform", session_configuration={"ansi_mode": "true"})


def _sql_in(values: list[str]) -> str:
    return "', '".join(v.replace("'", "''") for v in values)


def verify(batch_ids: list[str], worksheet_id: str = "") -> dict[str, Any]:
    """Check each batch id (and optionally a worksheet id) exists in Nexus."""
    ids = sorted({str(b).strip().upper() for b in batch_ids if str(b).strip()})
    worksheet_id = str(worksheet_id or "").strip()
    if not ids and not worksheet_id:
        return {"ok": False, "error": "Nothing to verify."}
    if len(ids) > MAX_IDS:
        return {"ok": False, "error": f"Verify at most {MAX_IDS} ids at a time."}
    out: dict[str, Any] = {"ok": True, "batches": {}, "worksheet": None}
    conn = _connect()
    try:
        if ids:
            df = pd.read_sql(
                f"SELECT s_batchid, batchdesc FROM {NEXUS}.nexus_batch_dim "
                f"WHERE s_batchid IN ('{_sql_in(ids)}')", conn)
            found = {str(r["s_batchid"]).upper(): ("" if pd.isna(r["batchdesc"]) else str(r["batchdesc"]))
                     for r in df.to_dict("records")}
            out["batches"] = {i: {"found": i in found, "description": found.get(i, "")} for i in ids}
        if worksheet_id:
            ws = pd.read_sql(
                f"SELECT worksheetid, FIRST(worksheetdesc) AS description, "
                f"FIRST(worksheetstatus) AS status FROM {NEXUS}.nexus_worksheet_dim "
                f"WHERE worksheetid = '{_sql_in([worksheet_id])}' GROUP BY worksheetid", conn)
            out["worksheet"] = ({"id": worksheet_id, "found": True,
                                 "description": "" if pd.isna(ws.iloc[0]["description"]) else str(ws.iloc[0]["description"]),
                                 "status": "" if pd.isna(ws.iloc[0]["status"]) else str(ws.iloc[0]["status"])}
                                if not ws.empty else {"id": worksheet_id, "found": False})
    finally:
        try:
            conn.close()
        except Exception:  # noqa: BLE001
            pass
    return out
