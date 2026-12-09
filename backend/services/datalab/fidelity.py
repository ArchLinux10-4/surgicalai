"""Classify xlsx package risk before openpyxl save (lossy edit detection)."""
from __future__ import annotations

import io
import zipfile
from dataclasses import dataclass, field
from typing import List


@dataclass
class FidelityReport:
    safe: bool = True
    lossy: bool = False
    features: List[str] = field(default_factory=list)

    def would_lose(self) -> List[str]:
        return list(self.features)


_RISK_PARTS = (
    ("xl/charts/", "charts"),
    ("xl/drawings/", "drawings"),
    ("xl/pivotTables/", "pivot tables"),
    ("xl/pivotCache/", "pivot caches"),
    ("xl/slicers/", "slicers"),
    ("xl/timelines/", "timelines"),
    ("xl/externalLinks/", "external links"),
    ("xl/workbook.xml", "workbook metadata"),
    ("vbaProject.bin", "VBA macros"),
    ("xl/comments", "comments"),
    ("xl/printerSettings/", "printer settings"),
    ("xl/calcChain.xml", "calc chain"),
)


def fidelity_preflight(raw: bytes) -> FidelityReport:
    report = FidelityReport()
    if not raw or raw[:2] != b"PK":
        return report
    try:
        zf = zipfile.ZipFile(io.BytesIO(raw))
    except zipfile.BadZipFile:
        return report
    names = [n.replace("\\", "/") for n in zf.namelist()]
    zf.close()
    seen = set()
    for part, label in _RISK_PARTS:
        for n in names:
            if part in n and label not in seen:
                seen.add(label)
                report.features.append(label)
    if any("pivot" in f for f in report.features):
        report.lossy = True
    if "VBA macros" in report.features:
        report.lossy = True
    if "external links" in report.features:
        report.lossy = True
    if "charts" in report.features or "drawings" in report.features:
        report.lossy = True
    if report.lossy:
        report.safe = False
    return report