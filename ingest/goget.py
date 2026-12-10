"""Global Oil and Gas Extraction Tracker (GOGET) ingest module for the Prasine Index.

Loads the GEM Global Oil and Gas Extraction Tracker Excel file: facility-level
data on oil and gas extraction fields worldwide, including operator/owner
attribution and development status.

Complementary to the Urgewald GOGEL (company-level O&G expansion screening):
GOGEL provides the company-level screen used by financial institutions; GOGET
provides facility-level evidence with named fields and specific statuses,
making it a more specific record of new supply than the company-level screen.

Oil and gas fields in development (status "in-development", or "discovered"
without being long stalled) are records of new fossil fuel supply. For a climate
pledge they count against the pledge under the UN High-Level Expert Group's
criterion on new fossil fuel supply (HLEG_FOSSIL_SUPPLY in core/evidence_scope.py).
GOGET is in INTEGRITY_SOURCES there: it counts only for a pledge and is context
for any other claim, including one about the same fields.

Status values:
  operating: currently producing
  in-development: FID taken, under construction or commissioning
  discovered: discovered, no final investment decision recorded
  mothballed: paused, not yet abandoned
  decommissioning: actively being wound down
  abandoned: development abandoned

Record logic:
  in-development → supports_claim=False, confidence=0.87
    (FID taken, capital committed to new fossil fuel extraction)
  discovered (pre-FID) → supports_claim=False, confidence=0.72
    (a discovery with no investment decision for more than STALLED_YEARS is
    listed as stalled and not counted as new supply)
  decommissioning only → supports_claim=True, confidence=0.55
  operating only → supports_claim=None, confidence=0.60

Data file: data/Global-Oil-and-Gas-Extraction-Tracker-March-2026.xlsx
Refresh: scripts/refresh_goget.py (manual: form + reCAPTCHA required)
Coverage: Global oil & gas fields, March 2026 release
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from core.logger import get_logger
from ingest.egt import STALLED_YEARS
from ingest.name_matching import contains_name, fold_name, names_overlap
from models.claim import Claim
from models.evidence import Evidence, EvidenceSource, EvidenceType

__all__ = ["fetch_goget_data"]

logger = get_logger(__name__)

_XLSX_PATH = (
    Path(__file__).parent.parent / "data" / "Global-Oil-and-Gas-Extraction-Tracker-March-2026.xlsx"
)

_DEVELOPING_STATUSES = {"in-development"}
_DISCOVERED_STATUSES = {"discovered"}
_OPERATING_STATUSES = {"operating"}
_EXITING_STATUSES = {"decommissioning", "abandoned"}
# The year of the tracker's data, from its file name.
_DATA_YEAR = int(re.findall(r"20\d\d", _XLSX_PATH.name)[-1])


def _year(value: Any) -> int | None:
    """Return a year from a spreadsheet cell, or None when the cell gives none."""
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return None


class _GOGETField:
    __slots__ = (
        "country",
        "discovery_year",
        "fid_year",
        "fuel_type",
        "name",
        "owner_raw",
        "parent_raw",
        "status",
        "status_year",
    )

    def __init__(self, row: dict[str, Any]) -> None:
        self.name = str(row.get("Unit Name", "") or "").strip()
        self.country = str(row.get("Country/Area", "") or "").strip()
        self.fuel_type = str(row.get("Fuel type", "") or "").strip()
        self.status = str(row.get("Status", "") or "").strip().lower()
        self.owner_raw = str(row.get("Owner(s)", "") or "").strip()
        self.parent_raw = str(row.get("Parent(s)", "") or "").strip()
        self.discovery_year = _year(row.get("Discovery year"))
        self.status_year = _year(row.get("Status year"))
        self.fid_year = _year(row.get("FID Year"))

    @property
    def is_stalled_discovery(self) -> bool:
        """Discovered more than STALLED_YEARS before the data with no investment decision."""
        found = self.discovery_year or self.status_year
        return (
            self.is_discovered
            and self.fid_year is None
            and found is not None
            and _DATA_YEAR - found > STALLED_YEARS
        )

    def described(self) -> str:
        """Name the field with its country, the year it was found and its parents' shares."""
        details = [
            self.country if self.country.lower() not in self.name.lower() else "",
            f"discovered {self.discovery_year}" if self.discovery_year else "",
            f"parents: {self.parent_raw}" if self.parent_raw else "",
        ]
        return f"{self.name} ({'; '.join(d for d in details if d)})"

    @property
    def is_developing(self) -> bool:
        return self.status in _DEVELOPING_STATUSES

    @property
    def is_discovered(self) -> bool:
        return self.status in _DISCOVERED_STATUSES

    @property
    def is_operating(self) -> bool:
        return self.status in _OPERATING_STATUSES

    @property
    def is_exiting(self) -> bool:
        return self.status in _EXITING_STATUSES

    def owner_names(self) -> list[str]:
        raw = self.parent_raw or self.owner_raw
        if not raw or raw.lower() in ("various", "unknown", ""):
            return []
        parts = re.split(r"[;,]", raw)
        names = []
        for part in parts:
            name = re.sub(r"\s*\(\d+(?:\.\d+)?%?\)", "", part).strip()
            if name and name.lower() not in ("various", "unknown"):
                names.append(name)
        return names


_fields: list[_GOGETField] | None = None


def _load() -> list[_GOGETField]:
    global _fields
    if _fields is not None:
        return _fields

    if not _XLSX_PATH.exists():
        logger.warning(
            f"GOGET Excel not found at {_XLSX_PATH}. "
            "Download from globalenergymonitor.org/projects/global-oil-gas-extraction-tracker/download-data/",
            extra={"operation": "goget_xlsx_missing"},
        )
        _fields = []
        return _fields

    try:
        import openpyxl
    except ImportError:
        logger.warning(
            "openpyxl not installed: cannot load GOGET data.",
            extra={"operation": "goget_openpyxl_missing"},
        )
        _fields = []
        return _fields

    try:
        wb = openpyxl.load_workbook(_XLSX_PATH, read_only=True, data_only=True)
        sheet_name = (
            "Field-level main data"
            if "Field-level main data" in wb.sheetnames
            else wb.sheetnames[0]
        )
        ws = wb[sheet_name]

        rows = ws.iter_rows(values_only=True)
        headers = [str(h or "").strip() for h in next(rows)]

        fields: list[_GOGETField] = []
        for row in rows:
            if len(row) < 3:
                continue
            r = dict(zip(headers, row, strict=False))
            field = _GOGETField(r)
            if field.name:
                fields.append(field)

        wb.close()
        _fields = fields
        logger.info(
            f"GOGET: loaded {len(_fields)} extraction fields",
            extra={"operation": "goget_loaded"},
        )
    except Exception as exc:
        logger.warning(
            f"GOGET Excel load failed: {exc}",
            extra={"operation": "goget_load_error"},
        )
        _fields = []

    return _fields


def _normalise(name: str) -> str:
    # Folded, so "BP P.L.C." in the tracker and "BP plc" compare equal.
    return fold_name(name)


def _owner_matches(company_norm: str, owner_name: str) -> bool:
    own_norm = _normalise(owner_name)
    if names_overlap(company_norm, own_norm):
        return True
    company_first = company_norm.split()[0] if company_norm.split() else company_norm
    return len(company_first) >= 4 and contains_name(own_norm, company_first)


async def fetch_goget_data(claim: Claim, company: object) -> list[Evidence]:
    """Return GOGET oil and gas field evidence for a company.

    Finds all extraction fields operated or owned by the company and reports
    development pipeline, operating fields, and decommissioning activity.
    For a climate pledge, a field in development counts against the pledge as
    new fossil fuel supply. For any other claim, including one about the same
    fields, it is context (INTEGRITY_SOURCES in core/evidence_scope.py).

    Args:
        claim: The claim under assessment.
        company: The Company instance. Typed loosely to avoid circular import.

    Returns:
        A single-element list with Evidence, or empty if the company has no
        fields in the GOGET or the data file is unavailable.
    """
    company_name: str = getattr(company, "name", "")
    company_norm = _normalise(company_name)

    fields = _load()
    if not fields:
        return []

    matched: list[_GOGETField] = []
    for field in fields:
        for owner in field.owner_names():
            if _owner_matches(company_norm, owner):
                matched.append(field)
                break

    if not matched:
        logger.info(
            f"GOGET: no fields matched for {company_name!r}",
            extra={"operation": "goget_no_match", "company": company_name},
        )
        return []

    developing = [f for f in matched if f.is_developing]
    # A discovery left without an investment decision for more than STALLED_YEARS is
    # context, as a proposal stalled that long is: it is not counted as new supply.
    stalled = [f for f in matched if f.is_stalled_discovery]
    discovered = [f for f in matched if f.is_discovered and not f.is_stalled_discovery]
    operating = [f for f in matched if f.is_operating]
    exiting = [f for f in matched if f.is_exiting]

    if developing:
        supports_claim: bool | None = False
        confidence = 0.87
    elif discovered:
        supports_claim = False
        confidence = 0.72
    elif exiting and not developing and not discovered:
        supports_claim = True
        confidence = 0.55
    else:
        supports_claim = None
        confidence = 0.60

    countries = {f.country for f in matched if f.country}
    fuels: dict[str, int] = {}
    for f in matched:
        if f.fuel_type:
            fuels[f.fuel_type] = fuels.get(f.fuel_type, 0) + 1
    fuel_text = ", ".join(
        f"{n} {fuel}" for fuel, n in sorted(fuels.items(), key=lambda item: -item[1])
    )

    lines: list[str] = [
        f"Global Oil and Gas Extraction Tracker (Global Energy Monitor, March 2026): "
        f"{company_name} is named as a parent company of "
        f"{len(matched)} oil and gas {'field' if len(matched) == 1 else 'fields'} in "
        f"{len(countries)} {'country' if len(countries) == 1 else 'countries'}"
        + (f" (by fuel: {fuel_text})." if fuel_text else ".")
    ]

    if developing:
        dev_names = "; ".join(
            f"{f.name} ("
            + ", ".join(
                part
                for part in (
                    f.country if f.country.lower() not in f.name.lower() else "",
                    f.fuel_type,
                )
                if part
            )
            + ")"
            for f in developing[:5]
        )
        lines.append(
            f"In development: {len(developing)} {'field' if len(developing) == 1 else 'fields'} "
            f"with a final investment decision: {dev_names}."
        )

    if discovered:
        lines.append(
            f"Discovered: {len(discovered)} {'field' if len(discovered) == 1 else 'fields'} "
            "with no final investment decision recorded: "
            + "; ".join(f.described() for f in discovered[:3])
            + (f"; and {len(discovered) - 3} more" if len(discovered) > 3 else "")
            + "."
        )
    if stalled:
        lines.append(
            f"{len(stalled)} {'field' if len(stalled) == 1 else 'fields'} discovered "
            f"more than {STALLED_YEARS} years before these data with no final investment "
            "decision recorded, so not counted as new fossil fuel supply: "
            + "; ".join(f.described() for f in stalled[:3])
            + (f"; and {len(stalled) - 3} more" if len(stalled) > 3 else "")
            + "."
        )

    if operating:
        lines.append(
            f"Operating: {len(operating)} {'field' if len(operating) == 1 else 'fields'} producing."
        )

    if exiting:
        lines.append(
            f"Decommissioning or abandoned: {len(exiting)} "
            f"{'field' if len(exiting) == 1 else 'fields'}."
        )
    listed = set(developing) | set(discovered) | set(stalled) | set(operating) | set(exiting)
    others: dict[str, int] = {}
    for f in matched:
        if f not in listed:
            others[f.status or "not given"] = others.get(f.status or "not given", 0) + 1
    if others:
        lines.append(
            "Other statuses: " + ", ".join(f"{n} {s}" for s, n in sorted(others.items())) + "."
        )

    summary = " ".join(lines)

    logger.info(
        f"GOGET: {company_name!r}, {len(developing)} developing, "
        f"{len(discovered)} discovered, {len(operating)} operating",
        extra={"operation": "goget_match", "company": company_name},
    )

    raw_data: dict[str, Any] = {
        "company": company_name,
        "total_fields": len(matched),
        "developing": len(developing),
        "discovered": len(discovered),
        "stalled_discoveries": len(stalled),
        "operating": len(operating),
        "exiting": len(exiting),
        "developing_fields": [
            {"name": f.name, "country": f.country, "fuel_type": f.fuel_type}
            for f in developing[:10]
        ],
    }

    return [
        Evidence(
            claim_id=claim.id,
            trace_id=claim.trace_id,
            source=EvidenceSource.GOGET,
            evidence_type=EvidenceType.VERIFIED_EMISSIONS,
            source_url="https://globalenergymonitor.org/projects/global-oil-gas-extraction-tracker/",
            raw_data=raw_data,
            summary=summary,
            data_year=2026,
            supports_claim=supports_claim,
            confidence=confidence,
        )
    ]
