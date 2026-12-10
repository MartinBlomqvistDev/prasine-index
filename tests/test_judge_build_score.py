"""Tests for JudgeAgent._build_score: the code that applies the caps to the judge's score.

The judge's tool input is turned into a published score here. Each test feeds a
verdict and checks the score, the range and the note the reasoning carries when a
cap applies. The client is a mock and is never called: no network, no API calls.
The assessment date comes from the verification record, fixed in every test.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any
from unittest.mock import MagicMock

from agents.judge_agent import JudgeAgent, JudgeInput
from models.claim import Claim, ClaimCategory, SourceType
from models.company import Company, CompanyContext
from models.evidence import Evidence, EvidenceSource, EvidenceType, VerificationResult
from models.score import GreenwashingScore, ScoreCategory, ScoreVerdict

_ASSESSED_AT = datetime(2026, 11, 6, 12, 0, tzinfo=UTC)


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


EU_ETS = _evidence(EvidenceSource.EU_ETS, EvidenceType.VERIFIED_EMISSIONS)
SOURCE_DOCUMENT = _evidence(EvidenceSource.SOURCE_DOCUMENT, EvidenceType.SELF_REPORTED_EMISSIONS)
LOBBY_MAP = _evidence(EvidenceSource.LOBBY_MAP, EvidenceType.LOBBYING_RECORD, performance_band="D")
NATIONAL_TOTAL = _evidence(
    EvidenceSource.CLIMATE_TRACE, EvidenceType.STATISTICAL, type="country_aggregate"
)
FINDING = _evidence(
    EvidenceSource.ENFORCEMENT,
    EvidenceType.ENFORCEMENT_RULING,
    ruling_type="BANNED",
    decision_date="2021-11-06",
)
OLDER_FINDING = _evidence(
    EvidenceSource.ENFORCEMENT,
    EvidenceType.ENFORCEMENT_RULING,
    ruling_type="BANNED",
    decision_date="2021-11-05",
)
# Numbered 1 to 6 in the prompt, in this order.
EVIDENCE = [EU_ETS, SOURCE_DOCUMENT, LOBBY_MAP, NATIONAL_TOTAL, FINDING, OLDER_FINDING]


def _input(text: str, category: ClaimCategory) -> JudgeInput:
    company = Company(name="Example AB", country="SE", sector="Steel")
    claim = Claim(
        trace_id=uuid.uuid4(),
        company_id=company.id,
        source_url="https://example.com/claims",
        source_type=SourceType.WEBSITE,
        raw_text=text,
        claim_category=category,
    )
    return JudgeInput(
        claim=claim,
        context=CompanyContext(company=company),
        verification=VerificationResult(
            claim_id=claim.id,
            trace_id=claim.trace_id,
            evidence=EVIDENCE,
            verified_at=_ASSESSED_AT,
            overall_assessment="Records gathered.",
        ),
    )


PRODUCT = _input("Our steel has 25% lower emissions than in 2018.", ClaimCategory.OTHER)
PLEDGE = _input("We will reach net zero by 2045.", ClaimCategory.NET_ZERO_TARGET)


def _score(input: JudgeInput = PRODUCT, **verdict: Any) -> GreenwashingScore:
    tool_input: dict[str, Any] = {
        "reasoning": "The records were read.",
        "confidence": 0.8,
        "top_band_basis": "NONE",
        **verdict,
    }
    agent = JudgeAgent(client=MagicMock(), model_id="claude-test")
    return agent._build_score(tool_input, input)


class TestCompanyLevelCap:
    """Without a claim-level record against the claim, the score stops at 60."""

    def test_caps_at_60_and_says_why(self) -> None:
        score = _score(score=75, score_low=65, score_high=85, contradicting_evidence=[3])
        assert score.score == 60.0
        assert score.verdict == ScoreVerdict.MISLEADING_CLAIM
        assert score.reasoning.endswith(
            "Under the band rules this score is capped at 60, because no claim-level record "
            "contradicts the claim. The reading above argued for 75."
        )
        assert score.score_low == 60.0
        assert score.score_high == 60.0
        assert score.contradicting_evidence_ids == []

    def test_a_national_total_alone_keeps_the_cap_at_60(self) -> None:
        score = _score(score=70, contradicting_evidence=[4])
        assert score.score == 60.0
        assert score.contradicting_evidence_ids == []

    def test_a_score_under_the_cap_has_no_note(self) -> None:
        score = _score(score=55, contradicting_evidence=[3])
        assert score.score == 55.0
        assert score.reasoning == "The records were read."


class TestTopBandCap:
    """Without an official record that shows the claim to be false, the score stops at 80."""

    def test_no_basis_caps_at_80(self) -> None:
        score = _score(score=90, contradicting_evidence=[1])
        assert score.score == 80.0
        assert score.verdict == ScoreVerdict.LIKELY_GREENWASHING
        assert "because no official record shows the claim to be false" in score.reasoning
        assert score.contradicting_evidence_ids == [EU_ETS.id]

    def test_a_basis_without_an_official_record_caps_at_80(self) -> None:
        score = _score(
            score=90,
            contradicting_evidence=[2],
            top_band_basis="OFFICIAL_RECORD",
            top_band_evidence=[2],
        )
        assert score.score == 80.0
        assert "because the top-band basis cites no official record" in score.reasoning

    def test_an_official_record_opens_the_top_band(self) -> None:
        score = _score(
            score=90,
            score_high=95,
            contradicting_evidence=[1],
            top_band_basis="OFFICIAL_RECORD",
            top_band_evidence=[1],
        )
        assert score.score == 90.0
        assert score.score_high == 95.0
        assert score.verdict == ScoreVerdict.CONFIRMED_GREENWASHING
        assert "capped" not in score.reasoning

    def test_lobbying_lifts_a_pledge_to_80_and_no_further(self) -> None:
        score = _score(PLEDGE, score=88, contradicting_evidence=[3], claim_is_pledge=True)
        assert score.score == 80.0
        assert score.claim_is_pledge
        assert score.contradicting_evidence_ids == [LOBBY_MAP.id]


class TestSameClaimDecisions:
    """The five-year window is measured from the date the evidence was gathered."""

    def test_a_finding_five_years_old_counts(self) -> None:
        score = _score(
            score=70,
            contradicting_evidence=[],
            same_claim_decisions=[5],
            score_breakdown={ScoreCategory.PRIOR_VIOLATIONS.value: 70},
        )
        assert score.score == 70.0
        assert score.contradicting_evidence_ids == [FINDING.id]
        assert ScoreCategory.PRIOR_VIOLATIONS.value in score.score_breakdown

    def test_a_finding_one_day_older_does_not(self) -> None:
        score = _score(
            score=70,
            contradicting_evidence=[],
            same_claim_decisions=[6],
            score_breakdown={ScoreCategory.PRIOR_VIOLATIONS.value: 70},
        )
        assert score.score == 60.0
        assert score.contradicting_evidence_ids == []
        assert ScoreCategory.PRIOR_VIOLATIONS.value not in score.score_breakdown


class TestRange:
    def test_a_low_estimate_of_zero_is_kept(self) -> None:
        score = _score(score=5, score_low=0, score_high=10, supporting_evidence=[1])
        assert score.score_low == 0.0
        assert score.score_high == 10.0
        assert score.supporting_evidence_ids == [EU_ETS.id]

    def test_the_score_is_rounded_half_up_once(self) -> None:
        assert _score(score=60.5, contradicting_evidence=[1]).score == 61.0

    def test_lobbying_dimension_is_dropped_for_a_claim_that_is_not_a_pledge(self) -> None:
        score = _score(
            score=50,
            contradicting_evidence=[3],
            score_breakdown={ScoreCategory.LOBBYING_CONTRADICTION.value: 70},
        )
        assert score.score_breakdown == {}
