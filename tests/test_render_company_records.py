"""Tests for the date a rebuilt company record is dated from.

scripts/render_company_records.py rebuilds the Company Record of a stored
assessment. The five-year window on enforcement findings must be dated from the
stored assessment, read from the canonical report, never from the day of the
rebuild.
"""

from __future__ import annotations

import sys
from datetime import date
from pathlib import Path

import pytest

_ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(_ROOT / "scripts"))

from render_company_records import assessed_on  # noqa: E402

_REPORTS = _ROOT / "docs" / "reports"


def _canonical_reports() -> list[Path]:
    """Return the canonical company reports: not the claim pages, manifests or licence."""
    return [
        path
        for path in sorted(_REPORTS.glob("*.md"))
        if path.name != "LICENSE.md" and not path.stem.rsplit("-", 1)[-1].isdigit()
    ]


class TestAssessedOn:
    def test_reads_the_assessed_line(self) -> None:
        markdown = "# Report\n\n*Assessed: 2026-11-06 | Prasine Index | Trace ID: abc*\n"
        assert assessed_on(markdown) == date(2026, 11, 6)

    def test_a_report_without_the_line_is_refused(self) -> None:
        with pytest.raises(ValueError, match="no 'Assessed:' line"):
            assessed_on("# Report\n")

    def test_a_line_without_a_date_is_refused(self) -> None:
        with pytest.raises(ValueError, match="no ISO date"):
            assessed_on("*Assessed: [DATE] | Prasine Index | Trace ID: abc*")

    @pytest.mark.parametrize("path", _canonical_reports(), ids=lambda p: p.stem)
    def test_every_published_report_has_a_date(self, path: Path) -> None:
        assert isinstance(assessed_on(path.read_text(encoding="utf-8")), date)
