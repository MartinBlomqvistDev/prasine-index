"""Build a content-hash manifest of all local bulk data files.

Records which version of each data source was active at the time of a
pipeline run, enabling verdict reconstruction and audit trail. Used by
scripts/run_assessment.py (to append the manifest to each report) and by
scripts/detect_changes.py (to diff against a later refresh).
"""

from __future__ import annotations

import glob
import hashlib
import json
import subprocess
from collections.abc import Collection
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from ingest.eea_national import _EEA_CSV
from ingest.egt import _XLSX_PATH as _EGT_XLSX
from ingest.gcpt import _XLSX_PATH as _GCPT_XLSX
from ingest.goget import _XLSX_PATH as _GOGET_XLSX

__all__ = ["DataManifest", "build_manifest", "load_manifest", "manifest_to_markdown"]

_PROJECT_ROOT = Path(__file__).parent.parent
_DATA_DIR = _PROJECT_ROOT / "data"


def _exact(key: str, path: Path) -> tuple[str, Path, str]:
    """Return a manifest entry that matches exactly the file an ingest module reads."""
    return (key, path.parent, glob.escape(path.name))


# Each entry: (key, base_dir, glob_pattern).
# base_dir is _DATA_DIR for everything in data/, _PROJECT_ROOT for EUTL
# (which lives in EUTL24/ at the project root, downloaded by refresh_eutl.py).
# Large files are hashed too: ~2s per 500 MB file, acceptable at run time.
_PATTERNS: list[tuple[str, Path, str]] = [
    ("sbti", _DATA_DIR, "sbti_companies*"),
    ("lobbymap", _DATA_DIR, "lobbymap_companies.csv"),
    # ca100: the CSV that scripts/refresh_ca100.py writes and ingest/ca100.py reads.
    ("ca100", _DATA_DIR, "ca100_companies.csv"),
    ("eprtr", _DATA_DIR, "eprtr_releases.csv"),
    # fossil_finance: ingest reads fossil_finance_banks.csv (banking data).
    # Expansion_Company_List_BOCC_*.xlsx is a different dataset (expansion cos).
    ("fossil_finance", _DATA_DIR, "fossil_finance_banks.csv"),
    ("gcel", _DATA_DIR, "gcel_companies.csv"),
    ("gogel", _DATA_DIR, "gogel_companies.csv"),
    ("tpi", _DATA_DIR, "tpi_companies.csv"),
    # eea_national, gcpt, egt and goget_tracker: the exact file the ingest module
    # reads, so that a newer download beside it is not hashed in its place.
    _exact("eea_national", _EEA_CSV),
    ("eu_innovation_fund", _DATA_DIR, "eu_innovation_fund_projects.csv"),
    ("eu_transparency_register", _DATA_DIR, "EU_Transparency register_searchExport.xlsx"),
    _exact("gcpt", _GCPT_XLSX),
    _exact("egt", _EGT_XLSX),
    _exact("goget_tracker", _GOGET_XLSX),
    ("edgar_jrc", _DATA_DIR, "JRC/EDGAR_2025_GHG_booklet_2025.xlsx"),
    # eutl: daily snapshot lives outside data/ in EUTL24/ at project root.
    ("eutl", _PROJECT_ROOT, "EUTL24/operators_yearly_activity_daily.csv"),
    # eutl_operators: the installation and account holder names that ingest/eu_ets.py
    # prints beside each installation, from the same snapshot.
    ("eutl_operators", _PROJECT_ROOT, "EUTL24/operators_daily.csv"),
]

# The name each source has in the reports, by manifest key.
_PUBLIC_NAMES = {
    "sbti": "SBTi target register",
    "lobbymap": "LobbyMap",
    "ca100": "Climate Action 100+",
    "eprtr": "E-PRTR",
    "fossil_finance": "Banking on Climate Chaos",
    "gcel": "Global Coal Exit List",
    "gogel": "Global Oil and Gas Exit List",
    "tpi": "Transition Pathway Initiative",
    "eea_national": "EEA national greenhouse gas inventories",
    "eu_innovation_fund": "EU Innovation Fund",
    "eu_transparency_register": "EU Transparency Register",
    "gcpt": "Global Coal Plant Tracker",
    "egt": "Europe Gas Tracker",
    "goget_tracker": "Global Oil and Gas Extraction Tracker",
    "edgar_jrc": "EDGAR (JRC)",
    "eutl": "EU ETS (EU Transaction Log)",
    "eutl_operators": "EU ETS installation and account holder names (EU Transaction Log)",
}


# How a report writes a source that has no hash.
_STATUS = {"not_present": "*not present*", "not_used": "*not used*"}


@dataclass
class DataManifest:
    """Snapshot of local bulk data file hashes at a given point in time.

    Attributes:
        generated_at: UTC timestamp when the manifest was built.
        sources: Maps source key to SHA-256 hex digest (first 16 chars),
                 "not_present" if the expected file was not found, or
                 "not_used" if the run left the source out.
        code_commit: The commit of the code that ran, with "+changes" when the
                 pipeline code differed from it, or "" if unknown.
    """

    generated_at: datetime
    sources: dict[str, str] = field(default_factory=dict)
    code_commit: str = ""

    def to_json(self) -> str:
        """Serialise to a compact JSON string."""
        return json.dumps(
            {
                "generated_at": self.generated_at.isoformat(),
                "code_commit": self.code_commit,
                "sources": self.sources,
            },
            indent=2,
        )


def _sha256_prefix(path: Path, prefix_len: int = 16) -> str:
    """Return the first *prefix_len* hex chars of the SHA-256 of *path*."""
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()[:prefix_len]


def build_manifest(not_used: Collection[str] = ()) -> DataManifest:
    """Scan local data files and compute a SHA-256-based manifest.

    Args:
        not_used: Keys of sources the run left out, whose files may still be on disk.

    Returns:
        A :py:class:`DataManifest` with hashes for all found files.
    """
    sources: dict[str, str] = {}
    for key, base_dir, pattern in _PATTERNS:
        if key in not_used:
            sources[key] = "not_used"
            continue
        matches = sorted(base_dir.glob(pattern))
        if not matches:
            sources[key] = "not_present"
        else:
            # If a pattern matches more than one file, take the newest. The GEM
            # trackers and the EEA inventory are pinned by _exact to the file their
            # ingest reads, so this applies only to the remaining wildcard entries.
            path = max(matches, key=lambda p: p.stat().st_mtime)
            sources[key] = _sha256_prefix(path)
    return DataManifest(generated_at=datetime.now(UTC), sources=sources, code_commit=_commit())


def _commit() -> str:
    """Return the commit of the code that runs, so that a report can be tied to it.

    The reports a run writes change the working tree, so only the pipeline code is
    checked for changes against the commit.
    """
    root = Path(__file__).parent.parent
    try:
        head = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=root,
            capture_output=True,
            text=True,
            check=True,
            timeout=10,
        ).stdout.strip()
        changed = subprocess.run(
            [
                "git",
                "diff",
                "--quiet",
                "HEAD",
                "--",
                "agents",
                "core",
                "ingest",
                "models",
                "scripts",
            ],
            cwd=root,
            capture_output=True,
            timeout=10,
        ).returncode
    except (OSError, subprocess.SubprocessError):
        return ""
    return f"{head}+changes" if changed else head


def manifest_to_markdown(manifest: DataManifest) -> str:
    """Format the manifest as a Markdown section for inclusion in reports.

    Args:
        manifest: The manifest to format.

    Returns:
        A Markdown string starting with ``### Data Manifest``.
    """
    ts = manifest.generated_at.strftime("%Y-%m-%d %H:%M UTC")
    lines = [
        "### Data Manifest",
        "",
        f"*Sources active at assessment time, {ts}*"
        + (f"; code at commit {manifest.code_commit}" if manifest.code_commit else ""),
        "",
        "| Source | SHA-256 (16 hex) |",
        "| ------ | ---------------- |",
    ]
    for key, sha in manifest.sources.items():
        status = _STATUS.get(sha, f"`{sha}`")
        lines.append(f"| {_PUBLIC_NAMES.get(key, key)} | {status} |")
    return "\n".join(lines)


def load_manifest(path: Path) -> DataManifest | None:
    """Load a manifest previously saved as JSON.

    Args:
        path: Path to the JSON manifest file.

    Returns:
        A :py:class:`DataManifest`, or ``None`` if the file does not exist.
    """
    if not path.exists():
        return None
    raw = json.loads(path.read_text(encoding="utf-8"))
    return DataManifest(
        generated_at=datetime.fromisoformat(raw["generated_at"]),
        sources=raw["sources"],
        code_commit=str(raw.get("code_commit", "")),
    )
