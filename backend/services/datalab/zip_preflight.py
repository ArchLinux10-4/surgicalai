"""XLSX/OOXML zip safety checks before openpyxl touches the archive."""
from __future__ import annotations

import io
import zipfile
from typing import List

MAX_ZIP_ENTRIES = 500
MAX_UNCOMPRESSED_BYTES = 80 * 1024 * 1024
MAX_COMPRESSION_RATIO = 100


class ZipPreflightError(ValueError):
    pass


def _bad_path(name: str) -> bool:
    n = (name or "").replace("\\", "/")
    if n.startswith("/") or ".." in n.split("/"):
        return True
    return False


def preflight_zip(raw: bytes) -> None:
    """Reject hostile zip payloads. Raises ZipPreflightError on failure."""
    if not raw or len(raw) < 4:
        raise ZipPreflightError("empty or invalid archive")
    if not raw[:2] == b"PK":
        return  # not a zip (csv path)
    try:
        zf = zipfile.ZipFile(io.BytesIO(raw))
    except zipfile.BadZipFile as e:
        raise ZipPreflightError(f"invalid zip: {e}") from e
    entries: List[zipfile.ZipInfo] = zf.infolist()
    if len(entries) > MAX_ZIP_ENTRIES:
        raise ZipPreflightError(f"too many zip entries ({len(entries)} > {MAX_ZIP_ENTRIES})")
    total_uncompressed = 0
    nested = {".zip", ".7z", ".rar", ".tar", ".gz"}
    for info in entries:
        if _bad_path(info.filename):
            raise ZipPreflightError(f"unsafe zip path: {info.filename!r}")
        ext = info.filename.lower().rsplit(".", 1)[-1] if "." in info.filename else ""
        if f".{ext}" in nested and info.filename.lower() != "mimetype":
            raise ZipPreflightError(f"nested archive not allowed: {info.filename}")
        total_uncompressed += int(info.file_size or 0)
        if total_uncompressed > MAX_UNCOMPRESSED_BYTES:
            raise ZipPreflightError("uncompressed size exceeds cap")
        if info.compress_size and info.compress_size > 0:
            ratio = (info.file_size or 0) / info.compress_size
            if ratio > MAX_COMPRESSION_RATIO:
                raise ZipPreflightError("compression ratio exceeds cap (possible zip bomb)")
    zf.close()