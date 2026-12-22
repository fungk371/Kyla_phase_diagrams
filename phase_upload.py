"""Reading files and zip folders that come off the lab computer.

A lab download is usually a zip (or a folder) of plate-reader ``.txt`` files, sometimes with the
Excel volumes workbook that was run. ``save_uploads`` flattens everything into one scratch folder
(zips are expanded safely), ``scan`` groups the ``.txt`` files into experiments and suggests where
each group belongs: a new experiment, or more reads for an experiment that is already stored.
"""
from __future__ import annotations

import difflib
import io
import re
import shutil
import tempfile
import time
import uuid
import zipfile
from pathlib import Path

import openpyxl

# "<experiment name> 17.01247 097-192.txt"  ->  name, read time (min), first well of the plate half
READ_RE = re.compile(r"^(?P<base>.*?)[\s_]*(?P<t>\d+\.\d+)[\s_]+(?P<a>\d{3})-(?P<b>\d{3})\.txt$", re.I)
MAX_FILES = 5000
MAX_BYTES = 600 * 1024 * 1024
SESSION_ROOT = Path(tempfile.gettempdir()) / "phase_upload_sessions"
SESSION_TTL_S = 4 * 3600


class UploadError(ValueError):
    pass


def new_session() -> tuple[str, Path]:
    SESSION_ROOT.mkdir(parents=True, exist_ok=True)
    cutoff = time.time() - SESSION_TTL_S
    for old in SESSION_ROOT.iterdir():
        if old.is_dir() and old.stat().st_mtime < cutoff:
            shutil.rmtree(old, ignore_errors=True)
    token = uuid.uuid4().hex
    folder = SESSION_ROOT / token
    folder.mkdir()
    return token, folder


def session_dir(token: str) -> Path:
    if not re.fullmatch(r"[0-9a-f]{32}", str(token or "")):
        raise UploadError("Unknown upload session. Please scan the files again.")
    folder = SESSION_ROOT / token
    if not folder.is_dir():
        raise UploadError("The upload session expired. Please scan the files again.")
    return folder


def _clean(name: str) -> str:
    base = Path(str(name).replace("\\", "/")).name
    if not base or base.startswith(("~$", ".")) or ".." in base:
        return ""
    return base


class _Budget:
    def __init__(self):
        self.files = 0
        self.bytes = 0

    def add(self, size: int):
        self.files += 1
        self.bytes += size
        if self.files > MAX_FILES or self.bytes > MAX_BYTES:
            raise UploadError("That upload is too large. Send it in smaller batches.")


def _unique(dest: Path, name: str, folder_hint: str) -> Path:
    path = dest / name
    if path.exists() and folder_hint:
        path = dest / f"{folder_hint} - {name}"
    stem, suffix, i = path.stem, path.suffix, 2
    while path.exists():
        path = dest / f"{stem} ({i}){suffix}"
        i += 1
    return path


def _expand_zip(source, dest: Path, budget: _Budget, notes: list[str], depth: int = 0) -> None:
    try:
        archive = zipfile.ZipFile(source)
    except zipfile.BadZipFile:
        raise UploadError("One of the .zip files could not be opened (it may be damaged).") from None
    with archive:
        for info in archive.infolist():
            parts = [p for p in info.filename.replace("\\", "/").split("/") if p]
            if info.is_dir() or not parts or "__MACOSX" in parts:
                continue
            name = _clean(parts[-1])
            if not name:
                continue
            budget.add(info.file_size)
            data = archive.read(info)
            if name.lower().endswith(".zip"):
                if depth < 2:
                    _expand_zip(io.BytesIO(data), dest, budget, notes, depth + 1)
                else:
                    notes.append(f"Skipped nested zip {name} (too deeply nested).")
                continue
            _unique(dest, name, parts[-2] if len(parts) > 1 else "").write_bytes(data)


def save_uploads(uploads, dest: Path) -> list[str]:
    """Save loose files and expand zips into ``dest`` (flat). Returns notes for the user."""
    notes: list[str] = []
    budget = _Budget()
    for upload in uploads:
        name = _clean(getattr(upload, "filename", "") or "")
        if not name:
            continue
        if name.lower().endswith(".zip"):
            _expand_zip(upload.stream, dest, budget, notes)
            continue
        data = upload.stream.read()
        budget.add(len(data))
        _unique(dest, name, "").write_bytes(data)
    return notes


# --------------------------------------------------------------------------- #
# classification
# --------------------------------------------------------------------------- #
def norm(text: str) -> str:
    """Comparable form of a name: lowercase letters and digits only, without filler words."""
    text = re.sub(r"\.(xlsx|xlsm|txt)$", "", str(text or ""), flags=re.I).lower()
    text = re.sub(r"phase\s*diagram|volumes?", "", text)
    return re.sub(r"[^a-z0-9]", "", text)


def similarity(a: str, b: str) -> float:
    a, b = norm(a), norm(b)
    if not a or not b:
        return 0.0
    if a == b or (len(min(a, b, key=len)) >= 8 and (a in b or b in a)):
        return 1.0
    return difflib.SequenceMatcher(None, a, b).ratio()


def best_match(name: str, candidates: dict[str, str], threshold: float = 0.6) -> str:
    """candidates: id -> label. Returns the best id (or '')."""
    best, best_score = "", threshold
    for cid, label in candidates.items():
        score = max(similarity(name, cid), similarity(name, label))
        if score > best_score:
            best, best_score = cid, score
    return best


def is_design_workbook(path: Path) -> bool:
    try:
        wb = openpyxl.load_workbook(path, read_only=True)
        names = {s.lower() for s in wb.sheetnames}
        wb.close()
        return {"volumes", "test solutions"} <= names
    except Exception:  # noqa: BLE001 - damaged or not a real workbook
        return False


def workbook_summary(path: Path) -> dict:
    """Stock concentrations / ids / names from the Test Solutions sheet (used to find the matching plan)."""
    out = {"conc": {}, "ids": {}, "desc": {}}
    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    sheet = next(wb[n] for n in wb.sheetnames if n.lower() == "test solutions")
    for row in sheet.iter_rows(min_row=2, values_only=True):
        if row and row[0]:
            key = str(row[0]).strip()
            out["ids"][key] = re.sub(r"\.0$", "", str(row[1]).strip()) if row[1] not in (None, "") else ""
            out["desc"][key] = str(row[2] or "").strip()
            try:
                out["conc"][key] = float(row[3])
            except (TypeError, ValueError):
                pass
    wb.close()
    return out


def scan(folder: Path) -> dict:
    """Find design workbooks and group plate-reader files into experiments."""
    workbooks, groups, ignored = [], {}, []
    for path in sorted(folder.iterdir()):
        if not path.is_file():
            continue
        ext = path.suffix.lower()
        if ext in (".xlsx", ".xlsm"):
            (workbooks if is_design_workbook(path) else ignored).append(path.name)
        elif ext == ".txt":
            found = READ_RE.match(path.name)
            if not found:
                ignored.append(path.name)
                continue
            key = found.group("base").strip(" -_") or path.stem
            g = groups.setdefault(key, {"key": key, "files": [], "timepoints": set(), "plates": set()})
            g["files"].append(path.name)
            g["timepoints"].add(float(found.group("t")))
            g["plates"].add(1 if int(found.group("a")) <= 96 else 2)
        else:
            ignored.append(path.name)
    for g in groups.values():
        g["timepoints"] = sorted(g["timepoints"])
        g["plates"] = sorted(g["plates"])
    return {"workbooks": workbooks, "groups": list(groups.values()), "ignored": ignored}
