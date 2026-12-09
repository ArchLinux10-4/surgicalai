"""
DataLab configuration + feature flag.

The kill switch is read from the `datalab_enabled` setting (DB), falling back to
the DATALAB_ENABLED environment variable. Default is ON unless explicitly
disabled (`false`/`0`). No redeploy needed to flip it.
"""
from __future__ import annotations

import os

# Hard limits (v1). Conservative on purpose — guards Railway memory + Postgres.
MAX_UPLOAD_BYTES = 15 * 1024 * 1024          # 15 MB raw spreadsheet/csv
MAX_ROWS_PROFILE_SAMPLE = 50                 # rows sent to Claude as a sample
MAX_SHEETS = 50                              # hard cap on sheets per workbook
MAX_VERSIONS_PER_FILE = 25                   # version-chain safety cap
SESSION_ARTIFACT_BUDGET_BYTES = 120 * 1024 * 1024  # per-session stored bytes
MAX_CELL_CHARS = 32767
MAX_SHEET_ROWS = 200_000
MAX_SHEET_COLS = 512
MAX_TOTAL_CELLS = 2_000_000
TRANSFORM_TIMEOUT_SEC = 25                   # wall-clock cap for a transform
TRANSFORM_MAX_MEM_MB = 512                   # memory cap for transform subprocess

# Spreadsheet / tabular mime + extension detection.
SPREADSHEET_EXTENSIONS = {".xlsx", ".xls", ".xlsm", ".csv", ".tsv"}
SPREADSHEET_MIMES = {
    "text/csv",
    "text/tab-separated-values",
    "application/vnd.ms-excel",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "application/vnd.ms-excel.sheet.macroEnabled.12",
}


def datalab_enabled() -> bool:
    """
    True unless explicitly disabled. Reads the DB setting first (live toggle),
    then DATALAB_ENABLED. Env `false`/`0`/`off` is the emergency kill switch.
    """
    try:
        from database import get_setting  # local import: avoid import cycle
        val = (get_setting("datalab_enabled", "") or "").strip().lower()
        if val in ("0", "false", "no", "off"):
            return False
        if val in ("1", "true", "yes", "on"):
            return True
    except Exception:
        pass
    env = os.getenv("DATALAB_ENABLED", "").strip().lower()
    if env in ("0", "false", "no", "off"):
        return False
    return True


def is_spreadsheet(filename: str, mime: str = "") -> bool:
    """Detect whether an upload belongs to the data lane."""
    name = (filename or "").lower()
    ext = name[name.rfind("."):] if "." in name else ""
    if ext in SPREADSHEET_EXTENSIONS:
        return True
    return (mime or "").lower().split(";")[0].strip() in SPREADSHEET_MIMES
