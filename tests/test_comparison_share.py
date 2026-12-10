"""Tests for the share at which a step in a series changes a comparison sum.

The company record says a comparison sum is not like for like only when the
installations with a step between the comparison year and the last three years
carry at least a tenth of the comparison year's or of the last year's sum. These
tests sit just under, at and just over that tenth.
"""

from __future__ import annotations

import uuid

import pytest

from core.company_record import _emissions
from models.evidence import Evidence, EvidenceSource, EvidenceType


def _installation(installation_id: str, series: dict[int, float]) -> Evidence:
    history = [{"year": year, "verifiedEmissions": value} for year, value in series.items()]
    return Evidence(
        claim_id=uuid.uuid4(),
        trace_id=uuid.uuid4(),
        source=EvidenceSource.EU_ETS,
        evidence_type=EvidenceType.VERIFIED_EMISSIONS,
        source_url="https://example.org/record",
        raw_data={"installation_id": installation_id, "verified_emissions": history},
        summary=f"ETS {installation_id}",
        data_year=2025,
        supports_claim=None,
        confidence=0.9,
    )


def _line(stepped_after: float) -> str:
    # IE_1 steps up between 2022 and 2023; IE_2 is steady at 9,000 t. IE_1's share of
    # the 2025 sum is stepped_after / (stepped_after + 9000), and of the 2022 sum far less.
    stepped = {2022: 50.0, 2023: stepped_after, 2024: stepped_after, 2025: stepped_after}
    steady = dict.fromkeys((2022, 2023, 2024, 2025), 9000.0)
    return _emissions([_installation("IE_1", stepped), _installation("IE_2", steady)])


class TestTenth:
    @pytest.mark.parametrize(
        ("stepped_after", "caveat"),
        [
            (999.0, False),  # 999 / 9,999: just under a tenth
            (1000.0, True),  # 1,000 / 10,000: a tenth exactly
            (1001.0, True),  # 1,001 / 10,001: just over a tenth
        ],
    )
    def test_last_year_share(self, stepped_after: float, caveat: bool) -> None:
        line = _line(stepped_after)
        assert ("like-for-like" in line) is caveat
        assert "IE_1 between 2022 and 2023" in line

    @pytest.mark.parametrize(
        ("before", "caveat"),
        [(999.0, False), (1001.0, True)],
    )
    def test_comparison_year_share(self, before: float, caveat: bool) -> None:
        # IE_1 steps down by more than half after 2022, so the 2022 share decides.
        stepped = {2022: before, 2023: 100.0, 2024: 100.0, 2025: 100.0}
        steady = dict.fromkeys((2022, 2023, 2024, 2025), 9000.0)
        line = _emissions([_installation("IE_1", stepped), _installation("IE_2", steady)])
        assert ("like-for-like" in line) is caveat
