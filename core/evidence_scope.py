"""What an evidence record can speak to: one specific claim, or the company as a whole.

A verified emissions record for the installations a claim is about can show that
claim to be true or false. A lobbying rating, an investor benchmark or a list of
expanding companies usually describes the company as a whole and is context for
any one claim.

Climate pledges are the exception. A net-zero target, a carbon-neutrality claim
or a science-based target is a commitment about the whole company, and the UN
High-Level Expert Group on net-zero commitments set out what such a pledge must
include: no new fossil fuel supply and no lobbying against climate policy. For a
pledge, the records that measure those two things are evidence about the claim
itself.

Lobbying counts against a pledge only when the company's LobbyMap band is D or
lower, the range LobbyMap defines as obstructive. The asset trackers of oil and
gas fields, coal plants and gas infrastructure count only for a pledge.

A national total describes a country. The Climate TRACE country aggregate is
one, so it is never evidence about a single claim.

Enforcement decisions are reported with their quotations. A decision counts as
evidence about a claim only when the judge identifies it as a finding on the
same claim, or materially identical wording, at most five years older than the
date of the assessment.

The judge's band rules and the published evidence list both rest on these
distinctions, so they are defined once, here.
"""

from __future__ import annotations

from datetime import date

from models.claim import Claim, ClaimCategory
from models.evidence import Evidence, EvidenceSource

__all__ = [
    "CLAIM_LEVEL_SOURCES",
    "FINDING_OUTCOMES",
    "HLEG_CITATION",
    "HLEG_FOSSIL_SUPPLY",
    "HLEG_LOBBYING",
    "HLEG_URL",
    "INTEGRITY_SOURCES",
    "LOBBYMAP_OBSTRUCTIVE_BANDS",
    "OFFICIAL_RECORD_SOURCES",
    "can_be_pledge",
    "is_claim_level",
    "is_national_total",
    "is_recent_finding",
    "record_scope",
]

# Sources whose records can speak to one specific claim. A Climate TRACE country
# aggregate is the exception: it is a national total (see is_national_total).
CLAIM_LEVEL_SOURCES = frozenset(
    {
        EvidenceSource.EU_ETS,
        EvidenceSource.EPRTR,
        EvidenceSource.CLIMATE_TRACE,
        EvidenceSource.SBTI,
        EvidenceSource.SOURCE_DOCUMENT,
    }
)

# Official records that can show a claim to be false outright.
OFFICIAL_RECORD_SOURCES = frozenset(
    {EvidenceSource.EU_ETS, EvidenceSource.EPRTR, EvidenceSource.SBTI}
)

# Company records that measure what a climate pledge must include: new fossil
# fuel supply (exit lists and the asset trackers of fields, coal plants, LNG
# terminals and pipelines), lobbying, and investors' assessments of the pledge
# itself. They count only for a pledge.
INTEGRITY_SOURCES = frozenset(
    {
        EvidenceSource.LOBBY_MAP,
        EvidenceSource.GOGEL,
        EvidenceSource.COAL_EXIT,
        EvidenceSource.CA100,
        EvidenceSource.TPI,
        EvidenceSource.FOSSIL_FINANCE,
        EvidenceSource.GOGET,
        EvidenceSource.GCPT,
        EvidenceSource.EGT,
    }
)

# LobbyMap bands of D or lower: LobbyMap defines grades from D to F, below 50%, as
# increasingly obstructive climate policy engagement. D+ is 50-55% and not in that
# range. Lowercase; the one definition, used by ingest/lobby_map.py and
# core/company_record.py.
LOBBYMAP_OBSTRUCTIVE_BANDS = frozenset({"d", "d-", "e+", "e", "e-", "f+", "f", "f-"})

# Enforcement outcomes that are findings against the advertising itself.
FINDING_OUTCOMES = frozenset({"BANNED", "CONFIRMED_MISLEADING", "FINED"})

# A finding on the same claim counts when it is at most five years older than the
# date of the assessment.
FINDING_MAX_AGE_YEARS = 5

_PLEDGE_CATEGORIES = frozenset(
    {
        ClaimCategory.NET_ZERO_TARGET,
        ClaimCategory.CARBON_NEUTRAL,
        ClaimCategory.SCIENCE_BASED_TARGETS,
    }
)

_PLEDGE_TERMS = (
    "net zero",
    "net-zero",
    "netzero",
    "carbon neutral",
    "carbon-neutral",
    "climate neutral",
    "climate-neutral",
    "paris agreement",
    "paris-aligned",
    "paris aligned",
    "1.5°c",
    "1.5 °c",
    "1.5c",
    "1.5 degrees",
)

HLEG_CITATION = (
    "UN High-Level Expert Group on the Net Zero Emissions Commitments of Non-State "
    "Entities, Integrity Matters: Net Zero Commitments by Businesses, Financial "
    "Institutions, Cities and Regions (2022), p. 7"
)
HLEG_URL = "https://www.un.org/sites/un2.un.org/files/high-levelexpertgroupupdate7.pdf"
HLEG_FOSSIL_SUPPLY = (
    "Non-state actors cannot claim to be net zero while continuing to build or invest "
    "in new fossil fuel supply."
)
HLEG_LOBBYING = (
    "Non-state actors cannot lobby to undermine ambitious government climate policies "
    "either directly or through trade associations or other bodies."
)


def can_be_pledge(claim: Claim | None) -> bool:
    """Return whether a claim could be a company-wide climate pledge.

    This is the precondition: a net-zero, carbon-neutrality or science-based
    target claim, or one that names net zero, climate neutrality, the Paris
    Agreement or 1.5°C. Whether the claim's central statement is in fact a
    pledge, and not a statement of fact that mentions one, is the judge's call.
    """
    if claim is None:
        return False
    if claim.claim_category in _PLEDGE_CATEGORIES:
        return True
    text = claim.raw_text.lower()
    return any(term in text for term in _PLEDGE_TERMS)


def _decision_date(value: object) -> date | None:
    """Return the date of a decision given as YYYY-MM-DD or as a year alone.

    A year alone is read as 1 January of that year, the earliest date it can
    stand for, so that a decision counts only when it is certain to fall within
    the window.
    """
    text = str(value or "").strip()
    if len(text) == 4 and text.isdigit():
        return date(int(text), 1, 1)
    try:
        return date.fromisoformat(text[:10])
    except ValueError:
        return None


def _years_before(day: date, years: int) -> date:
    """Return the same calendar day *years* earlier; 29 February becomes 28 February."""
    try:
        return day.replace(year=day.year - years)
    except ValueError:
        return day.replace(year=day.year - years, day=28)


def is_recent_finding(evidence: Evidence, assessed_on: date | None = None) -> bool:
    """Return whether an enforcement record is a finding from the last five years.

    Args:
        evidence: The record.
        assessed_on: The date of the assessment. A decision counts when it is at
            most five years older than this date. Defaults to today, the date of
            a run in progress.
    """
    if evidence.source != EvidenceSource.ENFORCEMENT:
        return False
    if evidence.raw_data.get("ruling_type") not in FINDING_OUTCOMES:
        return False
    decided = _decision_date(evidence.raw_data.get("decision_date"))
    if decided is None:
        return False
    on = assessed_on or date.today()
    return decided >= _years_before(on, FINDING_MAX_AGE_YEARS)


def is_national_total(evidence: Evidence) -> bool:
    """Return whether a record from a claim-level source is a national total.

    Climate TRACE gives both estimates for individual installations and a
    country aggregate. The aggregate, marked ``type: country_aggregate`` by
    ingest/climate_trace.py, describes the country and never one claim.
    """
    return (
        evidence.source == EvidenceSource.CLIMATE_TRACE
        and evidence.raw_data.get("type") == "country_aggregate"
    )


def _lobbymap_obstructive(evidence: Evidence) -> bool:
    """Return whether a LobbyMap record gives a band of D or lower.

    The band is read as ingest/lobby_map.py reads it: the performance band, or
    the score column when the band is empty.
    """
    raw = evidence.raw_data.get("performance_band") or evidence.raw_data.get("score") or ""
    return str(raw).strip().lower() in LOBBYMAP_OBSTRUCTIVE_BANDS


def _can_count_for_pledge(evidence: Evidence) -> bool:
    """Return whether an integrity record can count for a pledge at all.

    A LobbyMap record counts against a pledge only at band D or lower; at any
    other band it is context.
    """
    if evidence.source == EvidenceSource.LOBBY_MAP:
        return _lobbymap_obstructive(evidence)
    return evidence.source in INTEGRITY_SOURCES


def is_claim_level(evidence: Evidence, claim: Claim | None = None, pledge: bool = False) -> bool:
    """Return whether a record can speak to this specific claim.

    Args:
        evidence: The record.
        claim: The claim under assessment.
        pledge: Whether the judge found the claim's central statement to be a
            pledge. Integrity records count only for a pledge, and only for a
            claim that can be one.

    Enforcement records are never claim-level by source alone; a finding on the
    same claim is admitted separately, by the judge naming it. A national total
    is never claim-level.
    """
    if evidence.source in CLAIM_LEVEL_SOURCES:
        return not is_national_total(evidence)
    return _can_count_for_pledge(evidence) and pledge and can_be_pledge(claim)


def record_scope(
    evidence: Evidence, claim: Claim | None = None, assessed_on: date | None = None
) -> str:
    """Describe what a record can speak to, for prompts and logs.

    Args:
        evidence: The record.
        claim: The claim under assessment.
        assessed_on: The date of the assessment, for the five-year window on
            enforcement findings. Defaults to today.
    """
    if evidence.source == EvidenceSource.ENFORCEMENT:
        outcome = evidence.raw_data.get("ruling_type", "unknown")
        if is_recent_finding(evidence, assessed_on):
            return f"enforcement finding from the last five years ({outcome})"
        return f"enforcement record, context ({outcome})"
    if evidence.source in CLAIM_LEVEL_SOURCES and not is_national_total(evidence):
        return "claim-level"
    if _can_count_for_pledge(evidence) and can_be_pledge(claim):
        return "integrity criterion, counts if the claim is a pledge"
    return "company-level"
