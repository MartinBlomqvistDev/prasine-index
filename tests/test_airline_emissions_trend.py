"""Tests for how the EU ETS record states an airline's trend across the pandemic years."""

from __future__ import annotations

import uuid

import pytest

from ingest import eu_ets
from models.claim import Claim, ClaimCategory, SourceType

_HISTORY = [
    (2012, 3_600_000.0),
    (2013, 2_000_000.0),
    (2014, 2_050_000.0),
    (2015, 2_100_000.0),
    (2016, 2_100_000.0),
    (2017, 2_150_000.0),
    (2018, 2_200_000.0),
    (2019, 2_200_000.0),
    (2020, 700_000.0),
    (2021, 750_000.0),
    (2022, 1_300_000.0),
    (2023, 1_600_000.0),
    (2024, 1_700_000.0),
    (2025, 1_800_000.0),
]


def _summary(monkeypatch: pytest.MonkeyPatch, history: list[tuple[int, float]], air: bool) -> str:
    monkeypatch.setattr(eu_ets, "_is_aircraft", lambda _id: air)
    monkeypatch.setattr(eu_ets, "_operator_name", lambda _id: "")
    claim = Claim(
        company_id=uuid.uuid4(),
        trace_id=uuid.uuid4(),
        raw_text="Net zero by 2050",
        claim_category=ClaimCategory.NET_ZERO_TARGET,
        source_type=SourceType.WEBSITE,
        source_url="https://example.com",
    )
    evidence = eu_ets._build_evidence(claim, "SE_1", history)
    assert evidence is not None
    return evidence.summary


def test_airline_trend_leaves_the_pandemic_years_out(monkeypatch: pytest.MonkeyPatch) -> None:
    summary = _summary(monkeypatch, _HISTORY, air=True)
    assert "down 10% from 2013 to 2025" in summary
    assert "2020 and 2021 are left out of the trend" in summary
    assert "2019: 2,200,000 tCO2e" in summary
    assert "2020: 700,000 tCO2e" in summary


def test_airline_with_pandemic_years_only_keeps_them(monkeypatch: pytest.MonkeyPatch) -> None:
    summary = _summary(monkeypatch, [(2020, 100.0), (2021, 110.0)], air=True)
    assert "up 10% from 2020 to 2021" in summary
    assert "left out" not in summary


def test_an_installation_keeps_every_year_in_its_trend(monkeypatch: pytest.MonkeyPatch) -> None:
    summary = _summary(monkeypatch, _HISTORY, air=False)
    assert "left out of the trend" not in summary
    assert "from 2022 to 2025" in summary


def test_the_2012_figure_is_explained_by_what_the_system_covered(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    air = _summary(monkeypatch, _HISTORY, air=True)
    assert "in 2012 the system covered more flights" in air
    assert "narrower reporting scope" not in air
    even = [(year, 100.0) for year in range(2012, 2026)]
    assert "narrower reporting scope" in _summary(monkeypatch, even, air=False)


def test_a_shortened_history_is_not_called_full(monkeypatch: pytest.MonkeyPatch) -> None:
    assert "Full history: 2012" in _summary(monkeypatch, _HISTORY, air=True)
    shortened = _summary(monkeypatch, _HISTORY, air=False)
    assert "Selected years: 2012" in shortened
    assert "Full history" not in shortened
