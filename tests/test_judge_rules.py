"""Tests for the band rules the judge's score is held to.

The judge reports which records contradict a claim, which decisions found the
same claim misleading, and what a top-band score rests on;
:py:func:`agents.judge_agent.score_cap` then applies the rules in code. These
tests pin the failures found in November 2026 and the rule that replaced them:
a company-level rating cannot lift an ordinary claim, but the records that
measure a climate pledge's integrity count against the pledge.

Every test runs at a fixed assessment date, so that none depends on the day the
suite is run.
"""

from __future__ import annotations

import uuid
from datetime import date
from typing import Any

import pytest

from agents.judge_agent import score_cap
from core.evidence_scope import can_be_pledge, is_claim_level, is_recent_finding, record_scope
from models.claim import Claim, ClaimCategory, SourceType
from models.evidence import Evidence, EvidenceSource, EvidenceType


def _evidence(source: EvidenceSource, evidence_type: EvidenceType, **raw: Any) -> Evidence:
    return Evidence(
        claim_id=uuid.uuid4(),
        trace_id=uuid.uuid4(),
        source=source,
        evidence_type=evidence_type,
        source_url="https://example.org/record",
        raw_data=raw,
        summary="A record.",
        data_year=2025,
        supports_claim=None,
        confidence=0.9,
    )


def _claim(text: str, category: ClaimCategory) -> Claim:
    return Claim(
        trace_id=uuid.uuid4(),
        company_id=uuid.uuid4(),
        source_url="https://example.com/claims",
        source_type=SourceType.WEBSITE,
        raw_text=text,
        claim_category=category,
    )


EU_ETS = _evidence(EvidenceSource.EU_ETS, EvidenceType.VERIFIED_EMISSIONS)
LOBBY_MAP = _evidence(EvidenceSource.LOBBY_MAP, EvidenceType.LOBBYING_RECORD, performance_band="D")
SOURCE_DOCUMENT = _evidence(EvidenceSource.SOURCE_DOCUMENT, EvidenceType.SELF_REPORTED_EMISSIONS)
RECENT_FINDING = _evidence(
    EvidenceSource.ENFORCEMENT,
    EvidenceType.ENFORCEMENT_RULING,
    ruling_type="BANNED",
    decision_date="2024-04-09",
)
OLD_FINDING = _evidence(
    EvidenceSource.ENFORCEMENT,
    EvidenceType.ENFORCEMENT_RULING,
    ruling_type="BANNED",
    decision_date="2020-02-05",
)
COMMITMENTS = _evidence(
    EvidenceSource.ENFORCEMENT,
    EvidenceType.ENFORCEMENT_RULING,
    ruling_type="COMMITMENTS",
    decision_date="2025-11-06",
)
EVIDENCE = [EU_ETS, LOBBY_MAP, SOURCE_DOCUMENT, RECENT_FINDING, OLD_FINDING, COMMITMENTS]

PLEDGE = _claim("We will reach net zero by 2050.", ClaimCategory.NET_ZERO_TARGET)
PRODUCT = _claim("Our new packaging is fully recyclable.", ClaimCategory.CIRCULAR_ECONOMY)

# The date the published version 2 assessments were run.
ASSESSED_ON = date(2026, 11, 6)


def _cap(claim: Claim, **verdict: Any) -> float:
    return score_cap(verdict, EVIDENCE, claim, ASSESSED_ON)[0]


def _cap_with(records: list[Evidence], claim: Claim, **verdict: Any) -> float:
    return score_cap(verdict, records, claim, ASSESSED_ON)[0]


def _lobbymap(band: str) -> Evidence:
    return _evidence(EvidenceSource.LOBBY_MAP, EvidenceType.LOBBYING_RECORD, performance_band=band)


def _finding(decided: str) -> Evidence:
    return _evidence(
        EvidenceSource.ENFORCEMENT,
        EvidenceType.ENFORCEMENT_RULING,
        ruling_type="CONFIRMED_MISLEADING",
        decision_date=decided,
    )


NATIONAL_TOTAL = _evidence(
    EvidenceSource.CLIMATE_TRACE,
    EvidenceType.STATISTICAL,
    gadm_id="SWE",
    type="country_aggregate",
    total_mt_co2e=40.0,
)
INSTALLATIONS = _evidence(
    EvidenceSource.CLIMATE_TRACE,
    EvidenceType.VERIFIED_EMISSIONS,
    gadm_id="SWE",
    company="SSAB",
    installations_found=2,
)


class TestPledges:
    def test_paris_wording_makes_a_pledge(self) -> None:
        claim = _claim("Our strategy is aligned with the Paris Agreement.", ClaimCategory.OTHER)
        assert can_be_pledge(claim)
        assert not can_be_pledge(PRODUCT)

    def test_lobbying_counts_against_a_pledge(self) -> None:
        verdict = {"contradicting_evidence": [2], "claim_is_pledge": True}
        assert _cap(PLEDGE, top_band_basis="NONE", **verdict) == 80.0

    def test_lobbying_is_context_when_the_judge_finds_no_pledge(self) -> None:
        verdict = {"contradicting_evidence": [2], "claim_is_pledge": False}
        assert _cap(PLEDGE, top_band_basis="NONE", **verdict) == 60.0

    def test_the_judge_cannot_make_any_claim_a_pledge(self) -> None:
        verdict = {"contradicting_evidence": [2], "claim_is_pledge": True}
        assert _cap(PRODUCT, top_band_basis="NONE", **verdict) == 60.0

    def test_lobbying_is_context_for_another_claim(self) -> None:
        assert _cap(PRODUCT, contradicting_evidence=[2], top_band_basis="NONE") == 60.0

    def test_lobbying_never_opens_the_top_band(self) -> None:
        verdict = {
            "contradicting_evidence": [2],
            "claim_is_pledge": True,
            "top_band_basis": "OFFICIAL_RECORD",
            "top_band_evidence": [2],
        }
        assert _cap(PLEDGE, **verdict) == 80.0


class TestDecisions:
    def test_recent_finding_on_the_same_claim_counts(self) -> None:
        verdict = {"contradicting_evidence": [], "same_claim_decisions": [4]}
        assert _cap(PRODUCT, top_band_basis="NONE", **verdict) == 80.0

    def test_finding_older_than_five_years_does_not(self) -> None:
        verdict = {"contradicting_evidence": [], "same_claim_decisions": [5]}
        assert _cap(PRODUCT, top_band_basis="NONE", **verdict) == 60.0

    def test_commitments_are_not_a_finding(self) -> None:
        verdict = {"contradicting_evidence": [6], "same_claim_decisions": [6]}
        assert _cap(PRODUCT, top_band_basis="NONE", **verdict) == 60.0

    def test_a_finding_not_named_as_the_same_claim_is_context(self) -> None:
        assert _cap(PRODUCT, contradicting_evidence=[4], top_band_basis="NONE") == 60.0


class TestTopBand:
    def test_claim_level_contradiction_without_basis_stops_at_80(self) -> None:
        assert _cap(PRODUCT, contradicting_evidence=[3], top_band_basis="NONE") == 80.0

    def test_official_record_opens_the_top_band(self) -> None:
        verdict = {
            "contradicting_evidence": [1],
            "top_band_basis": "OFFICIAL_RECORD",
            "top_band_evidence": [1],
        }
        assert _cap(PRODUCT, **verdict) == 100.0

    def test_the_company_document_cannot_be_the_official_record(self) -> None:
        verdict = {
            "contradicting_evidence": [3],
            "top_band_basis": "OFFICIAL_RECORD",
            "top_band_evidence": [3],
        }
        assert _cap(PRODUCT, **verdict) == 80.0

    def test_invalid_record_numbers_are_ignored(self) -> None:
        verdict = {"contradicting_evidence": [0, 99, True, "1"], "top_band_basis": "NONE"}
        assert _cap(PRODUCT, **verdict) == 60.0


class TestRecordScope:
    def test_labels(self) -> None:
        assert record_scope(EU_ETS) == "claim-level"
        assert record_scope(LOBBY_MAP, PRODUCT) == "company-level"
        assert record_scope(_lobbymap("D"), PLEDGE).startswith("integrity criterion")
        assert record_scope(OLD_FINDING, None, ASSESSED_ON) == (
            "enforcement record, context (BANNED)"
        )
        assert record_scope(RECENT_FINDING, None, ASSESSED_ON).startswith("enforcement finding")

    def test_national_total_is_context(self) -> None:
        assert record_scope(NATIONAL_TOTAL, PRODUCT) == "company-level"
        assert record_scope(INSTALLATIONS, PRODUCT) == "claim-level"

    def test_lobbymap_above_d_is_context_for_a_pledge(self) -> None:
        assert record_scope(_lobbymap("D+"), PLEDGE) == "company-level"


class TestNationalTotals:
    """A Climate TRACE country aggregate describes a country, never the claim."""

    def test_a_national_total_alone_keeps_the_cap_at_60(self) -> None:
        records = [NATIONAL_TOTAL]
        assert not is_claim_level(NATIONAL_TOTAL, PRODUCT)
        assert (
            _cap_with(records, PRODUCT, contradicting_evidence=[1], top_band_basis="NONE") == 60.0
        )

    def test_a_national_total_does_not_count_for_a_pledge_either(self) -> None:
        verdict = {"contradicting_evidence": [1], "claim_is_pledge": True}
        assert _cap_with([NATIONAL_TOTAL], PLEDGE, top_band_basis="NONE", **verdict) == 60.0

    def test_installation_estimates_still_count(self) -> None:
        records = [NATIONAL_TOTAL, INSTALLATIONS]
        assert is_claim_level(INSTALLATIONS, PRODUCT)
        assert (
            _cap_with(records, PRODUCT, contradicting_evidence=[2], top_band_basis="NONE") == 80.0
        )


class TestAssetTrackers:
    """GOGET, GCPT and EGT records count against a pledge and are context for other claims."""

    @pytest.mark.parametrize(
        "source", [EvidenceSource.GOGET, EvidenceSource.GCPT, EvidenceSource.EGT]
    )
    def test_count_against_a_pledge(self, source: EvidenceSource) -> None:
        records = [_evidence(source, EvidenceType.STATISTICAL, assets_in_development=2)]
        verdict = {"contradicting_evidence": [1], "claim_is_pledge": True}
        assert _cap_with(records, PLEDGE, top_band_basis="NONE", **verdict) == 80.0
        assert record_scope(records[0], PLEDGE).startswith("integrity criterion")

    @pytest.mark.parametrize(
        "source", [EvidenceSource.GOGET, EvidenceSource.GCPT, EvidenceSource.EGT]
    )
    def test_are_context_for_a_claim_that_is_not_a_pledge(self, source: EvidenceSource) -> None:
        records = [_evidence(source, EvidenceType.STATISTICAL, assets_in_development=2)]
        assert (
            _cap_with(records, PRODUCT, contradicting_evidence=[1], top_band_basis="NONE") == 60.0
        )
        assert record_scope(records[0], PRODUCT) == "company-level"

    @pytest.mark.parametrize(
        "source", [EvidenceSource.GOGET, EvidenceSource.GCPT, EvidenceSource.EGT]
    )
    def test_are_context_when_the_judge_finds_no_pledge(self, source: EvidenceSource) -> None:
        records = [_evidence(source, EvidenceType.STATISTICAL, assets_in_development=2)]
        verdict = {"contradicting_evidence": [1], "claim_is_pledge": False}
        assert _cap_with(records, PLEDGE, top_band_basis="NONE", **verdict) == 60.0


class TestLobbyMapBands:
    """LobbyMap counts against a pledge only at band D or lower."""

    @pytest.mark.parametrize("band", ["D", "D-", "E+", "E", "E-", "F", "d", " D "])
    def test_d_or_lower_counts(self, band: str) -> None:
        verdict = {"contradicting_evidence": [1], "claim_is_pledge": True}
        assert _cap_with([_lobbymap(band)], PLEDGE, top_band_basis="NONE", **verdict) == 80.0

    @pytest.mark.parametrize("band", ["D+", "C", "B", "A", ""])
    def test_above_d_does_not(self, band: str) -> None:
        verdict = {"contradicting_evidence": [1], "claim_is_pledge": True}
        assert _cap_with([_lobbymap(band)], PLEDGE, top_band_basis="NONE", **verdict) == 60.0

    def test_the_score_column_is_read_when_the_band_is_empty(self) -> None:
        record = _evidence(
            EvidenceSource.LOBBY_MAP, EvidenceType.LOBBYING_RECORD, performance_band="", score="E"
        )
        assert is_claim_level(record, PLEDGE, pledge=True)


class TestFiveYearWindow:
    """A finding counts when it is at most five years older than the assessment date."""

    @pytest.mark.parametrize(
        ("decided", "counts"),
        [
            ("2021-11-06", True),
            ("2021-11-05", False),
            ("2021-12-31", True),
            ("2021-01-01", False),
            ("2026-11-06", True),
            # A year alone is read as 1 January, the earliest date it can stand for.
            ("2022", True),
            ("2021", False),
            ("", False),
            ("unknown", False),
        ],
    )
    def test_full_dates_against_the_assessment_date(self, decided: str, counts: bool) -> None:
        assert is_recent_finding(_finding(decided), ASSESSED_ON) is counts

    def test_the_window_moves_with_the_assessment_date(self) -> None:
        finding = _finding("2021-08-26")
        assert is_recent_finding(finding, date(2026, 8, 26))
        assert not is_recent_finding(finding, date(2026, 8, 27))

    def test_a_leap_day_assessment(self) -> None:
        assert is_recent_finding(_finding("2023-02-28"), date(2028, 2, 29))
        assert not is_recent_finding(_finding("2023-02-27"), date(2028, 2, 29))

    def test_the_cap_follows_the_assessment_date(self) -> None:
        records = [_finding("2021-09-28")]
        verdict = {
            "contradicting_evidence": [],
            "same_claim_decisions": [1],
            "top_band_basis": "NONE",
        }
        assert score_cap(verdict, records, PRODUCT, date(2026, 9, 28))[0] == 80.0
        assert score_cap(verdict, records, PRODUCT, date(2026, 9, 29))[0] == 60.0
