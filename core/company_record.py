"""The company record: what a company does, set beside what it claims.

The record lists the evidence that describes a company as a whole: its lobbying,
its fossil fuel supply, its verified emissions, its targets, investors'
assessments and enforcement decisions. Each line states what its source says,
and the record is built in code from the evidence of a run, with no model
involved.

It opens with two of the practices that the UN High-Level Expert Group on
net-zero commitments says a credible climate pledge rules out, new fossil fuel supply and
lobbying against climate policy, and states what the records show on each. It
gives no score.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from datetime import date
from itertools import pairwise

from core.evidence_scope import (
    HLEG_FOSSIL_SUPPLY,
    HLEG_LOBBYING,
    HLEG_URL,
    LOBBYMAP_OBSTRUCTIVE_BANDS,
    is_recent_finding,
)
from ingest.ca100 import describe_indicators
from ingest.coal_exit import _EXPANDING_VALUES as _GCEL_EXPANDING
from ingest.gogel import _EXPANDING_VALUES as _GOGEL_EXPANDING
from ingest.lobby_map import engagement_text
from ingest.sbti import describe_targets
from models.evidence import Evidence, EvidenceSource

__all__ = [
    "LOBBYMAP_CREDITED",
    "SBTI_FULL_NAME",
    "TPI_ATTRIBUTION",
    "TPI_MQ_ATTRIBUTION",
    "render_company_record",
    "tpi_attribution",
]

# The source credits the data providers ask for. TPI's terms of use
# (transitionpathwayinitiative.org/use-of-the-centre-s-data, updated November 2026)
# give the attribution statement and the longer one for Management Quality data.
TPI_ATTRIBUTION = (
    "Data sourced from TPI Global Climate Transition Centre at the London School of "
    "Economics and Political Science"
)
TPI_NOT_READ = "The Transition Pathway Initiative's assessments were not used for this assessment."
TPI_MQ_ATTRIBUTION = f"{TPI_ATTRIBUTION}, provided by LSEG, TPI's Data Partner"
# InfluenceMap's terms ask that "InfluenceMap.org" be credited as the source of LobbyMap
# data; the SBTi's ask that the "Science Based Targets initiative" be credited.
LOBBYMAP_CREDITED = "LobbyMap (InfluenceMap.org)"
SBTI_FULL_NAME = "Science Based Targets initiative (SBTi)"


def tpi_attribution(raw_data: Mapping[str, object]) -> str:
    """Return the attribution TPI's terms ask for, as a sentence.

    A record with a Management Quality level carries Management Quality data, which
    takes the longer statement naming LSEG.

    Args:
        raw_data: The TPI record's raw data, with its "mq_level" when assessed.

    Returns:
        The attribution statement ending in a full stop.
    """
    has_mq = bool(str(raw_data.get("mq_level") or "").strip())
    return f"{TPI_MQ_ATTRIBUTION if has_mq else TPI_ATTRIBUTION}."


# LobbyMap's bands from A+ to B, a score above 75%, which it describes as "broad support
# for science-aligned policy for delivering the Paris Agreement's goal".
_SUPPORTIVE_BANDS = frozenset({"a+", "a", "a-", "b+", "b"})

_OUTCOMES = {
    "BANNED": "complaint upheld",
    "CONFIRMED_MISLEADING": "decision against the marketing",
    "FINED": "fine imposed",
    "COMMITMENTS": "commitments to change practices; no finding of a breach and no fine",
    "WARNING": "guidance or warning",
    "INVESTIGATION": "case opened, no outcome recorded",
    "NOT_UPHELD": "not upheld",
    "ANNULLED": "decision annulled on appeal",
}

_TRACKERS = (
    (
        EvidenceSource.GOGET,
        "developing",
        "Global Oil and Gas Extraction Tracker",
        "field(s) in development",
    ),
    (EvidenceSource.GCPT, "expanding_units", "Global Coal Plant Tracker", "unit(s) in development"),
    (
        EvidenceSource.EGT,
        "expanding",
        "Europe Gas Tracker",
        "asset(s) proposed, announced or under construction",
    ),
)


def _first(evidence: list[Evidence], source: EvidenceSource) -> Evidence | None:
    return next((e for e in evidence if e.source == source), None)


def _unique(evidence: Iterable[Evidence]) -> list[Evidence]:
    """Drop repeats: every claim in a run carries the same company-level records."""
    seen: set[tuple[str, str]] = set()
    unique = []
    for e in evidence:
        key = (e.source.value, e.summary)
        if key not in seen:
            seen.add(key)
            unique.append(e)
    return unique


def _assets(record: Evidence) -> str:
    """Name up to three tracker assets, with the company's share where given."""
    named = []
    for asset in (record.raw_data.get("expanding_assets") or [])[:3]:
        status = str(asset.get("status") or "").replace("-", " ")
        share = asset.get("share")
        detail = ", ".join(filter(None, (status, f"share {share}" if share else "")))
        named.append(f"{asset.get('name')} ({detail})" if detail else str(asset.get("name")))
    return f": {'; '.join(named)}" if named else ""


def _tonnes(value: float) -> str:
    """Print emissions in megatonnes from one megatonne, in tonnes below it."""
    if value >= 1_000_000:
        return f"{value / 1e6:,.2f} Mt"
    return f"{value:,.0f} t"


def _cite(record: Evidence) -> str:
    return f" ({record.source_url})" if record.source_url else ""


def _lobbying(evidence: list[Evidence]) -> tuple[str, str]:
    """Return the record line and the finding on the lobbying practice."""
    record = _first(evidence, EvidenceSource.LOBBY_MAP)
    band = str(record.raw_data.get("performance_band") or "").strip() if record else ""
    if record is None or not band:
        return "No LobbyMap rating for this company.", "LobbyMap has no rating for the company"
    year = record.raw_data.get("year")
    retrieved = record.raw_data.get("retrieved")
    when = f" ({year})" if year else f" (as of {retrieved})" if retrieved else ""
    intensity = engagement_text(record.raw_data.get("active_engagement"), subject="it")
    intensity = f" {intensity[:-1]}" if intensity else ""
    if band.lower() in LOBBYMAP_OBSTRUCTIVE_BANDS:
        line = (
            f"LobbyMap band {band}{when}, within the range it defines as obstructive "
            f"(D and below, a score under 50%).{intensity}{_cite(record)}."
        )
        return (
            line,
            f"LobbyMap rates the company's climate policy engagement {band}, within the range it "
            "defines as obstructive",
        )
    if band.lower() in _SUPPORTIVE_BANDS:
        # LobbyMap's own reading of its top bands (README_LobbyMap.txt, Performance Band).
        line = (
            f"LobbyMap band {band}{when}, within the range it describes as broad support for "
            f"science-aligned policy (A+ to B, a score above 75%).{intensity}{_cite(record)}."
        )
        return (
            line,
            f"LobbyMap rates the company's climate policy engagement {band}, within the range "
            "it describes as broad support for science-aligned policy",
        )
    line = (
        f"LobbyMap band {band}{when}, outside the range it defines as obstructive "
        f"(D and below, a score under 50%).{intensity}{_cite(record)}."
    )
    return (
        line,
        f"LobbyMap rates the company's climate policy engagement {band}, outside the range it "
        "defines as obstructive",
    )


def _joined(names: list[str]) -> str:
    """Join names as in "A, B and C"."""
    return names[0] if len(names) == 1 else f"{', '.join(names[:-1])} and {names[-1]}"


def _record_verb(names: list[str]) -> str:
    return "records" if len(names) == 1 else "record"


# A coal plant burns fuel and supplies none. It bears on a pledge because the expert
# group's recommendations for businesses include ending coal plants by 2030 in OECD
# countries and by 2040 elsewhere (Integrity Matters, p. 24).
_COAL_POWER = (
    "coal power expansion, which the expert group's recommendations for businesses include "
    "ending (Integrity Matters, p. 24)"
)

_GCEL = "Global Coal Exit List"


def _coal_listing(mining: bool, power: bool) -> str:
    """Name the kinds of expansion the Global Coal Exit List records for a company."""
    kinds = [kind for kind, listed in (("mining", mining), ("power", power)) if listed]
    return " and ".join(f"coal {kind} expansion" for kind in kinds)


def _fossil_supply(evidence: list[Evidence]) -> tuple[str, str]:
    """Return the record line and the finding on new fossil fuel supply.

    Upstream and mining expansion, and the LNG terminals and gas pipelines that the
    lists and trackers record, are new fossil fuel supply. Coal power expansion is
    named apart from it, as what the expert group's recommendations for businesses
    include ending.
    """
    lines: list[str] = []
    # The lists and trackers that record new fossil fuel supply, and coal power expansion.
    supply: list[str] = []
    coal_power: list[str] = []
    # Set when a list or tracker records expansion that does not count as new supply.
    not_counted = False

    for source, upstream_key, power_key, values, name in (
        (
            EvidenceSource.GOGEL,
            "upstream_expansion",
            "lng_expansion",
            _GOGEL_EXPANDING,
            "Global Oil and Gas Exit List",
        ),
        (
            EvidenceSource.COAL_EXIT,
            "mining_expansion",
            "power_expansion",
            _GCEL_EXPANDING,
            _GCEL,
        ),
    ):
        record = _first(evidence, source)
        if record is None:
            continue
        first = str(record.raw_data.get(upstream_key) or "").lower().strip()
        second = str(record.raw_data.get(power_key) or "").lower().strip()
        if record.raw_data.get("lng_counted") is False and first not in values:
            not_counted = True
            lines.append(
                f"{name}: listed for LNG capacity under development that matches a proposal "
                f"more than ten years old, so it is not counted as new supply{_cite(record)}."
            )
        elif source == EvidenceSource.COAL_EXIT and (first in values or second in values):
            # The coal list's mining expansion is new supply; its power expansion is coal
            # power, named apart.
            if first in values:
                supply.append(name)
            if second in values:
                coal_power.append(name)
            listing = _coal_listing(first in values, second in values)
            lines.append(f"{name}: listed for {listing}{_cite(record)}.")
        elif first in values or second in values:
            supply.append(name)
            lines.append(f"{name}: listed as expanding{_cite(record)}.")
        else:
            lines.append(f"{name}: listed, with no expansion recorded{_cite(record)}.")

    for source, field, name, noun in _TRACKERS:
        record = _first(evidence, source)
        count = record.raw_data.get(field) if record else None
        if record is not None and isinstance(count, int) and count > 0:
            (coal_power if source == EvidenceSource.GCPT else supply).append(name)
            plural = noun.replace("(s)", "" if count == 1 else "s")
            lines.append(f"{name}: {count} {plural}{_assets(record)}{_cite(record)}.")
        stalled = record.raw_data.get("stalled_assets") if record else None
        if record is not None and stalled:
            not_counted = True
            listed = "; ".join(
                f"{asset.get('name')} (proposed in {asset.get('proposal_year')})"
                for asset in stalled[:3]
            )
            one = len(stalled) == 1
            lines.append(
                f"{name}: {len(stalled)} {'proposal' if one else 'proposals'} still at the "
                f"proposal stage more than ten years later, which {'is' if one else 'are'} "
                f"not counted as new supply: {listed}{_cite(record)}."
            )

    if not lines:
        line = "Not listed in the fossil fuel exit lists or in development in the asset trackers."
        return (
            line,
            "neither the fossil fuel exit lists nor the asset trackers record it as expanding supply",
        )
    record_line = " ".join(lines)
    if supply == coal_power == [_GCEL]:
        # One list records both kinds of expansion, so the finding says which is which.
        power = _COAL_POWER
    elif coal_power:
        power = f"the {_joined(coal_power)} {_record_verb(coal_power)} {_COAL_POWER}"
    else:
        power = ""
    if supply:
        # The coal list records power expansion too, so its supply is named as mining.
        finding = (
            f"the {_GCEL} records coal mining expansion, which is new fossil fuel supply"
            if supply == [_GCEL]
            else f"the {_joined(supply)} {_record_verb(supply)} new fossil fuel supply"
        )
        return record_line, f"{finding}, and {power}" if power else finding
    if not_counted and coal_power:
        return record_line, (
            "no record shows new fossil fuel supply that counts, as the supply expansion "
            f"listed matches proposals more than ten years old; {power}"
        )
    if not_counted:
        return record_line, (
            "no record shows new fossil fuel supply that counts; the expansion listed "
            "matches proposals more than ten years old"
        )
    if coal_power:
        return record_line, f"no record shows new fossil fuel supply; {power}"
    return record_line, "the exit lists record no expansion"


_PANDEMIC_YEARS = frozenset({2020, 2021})

# The part of a sum that installations with a step must carry before the step is said
# to change a comparison: a tenth.
_MATERIAL_SHARE = 0.1

# An installation and the years between which its series changes by more than half.
_Break = tuple[str, list[tuple[int, int]]]


def _named(installations: list[str]) -> str:
    """Name up to three installations and count the rest, as the break note does."""
    if len(installations) <= 3:
        return _joined(installations)
    return f"{', '.join(installations[:3])} and {len(installations) - 3} more"


def _not_like_for_like(before: list[_Break], common: list[int]) -> str:
    """Return the clause on a comparison sum taken before steps in some series.

    Args:
        before: The installations with a step between the comparison year and the
            last three years, each with all of its steps.
        common: The last three years in which every installation reported. A
            comparison year exists only when there are more than three such years.

    Returns:
        The clause that follows the comparison sum, or an empty string.
    """
    if not before:
        return ""
    steps = sum(len(pairs) for _installation, pairs in before)
    return (
        f"; that sum includes {_named([installation for installation, _pairs in before])} "
        f"before the {'step' if steps == 1 else 'steps'} of more than half in "
        f"{'its' if len(before) == 1 else 'their'} series described below, so it is not a "
        f"like-for-like comparison with {common[0]} to {common[-1]}"
    )


def _one_per_installation(records: list[Evidence]) -> list[Evidence]:
    """Keep one record of each installation, the one with the longest series.

    The claims of a run can word the same installation's record differently, which
    :py:func:`_unique` does not see as a repeat, and its emissions would be summed twice.
    """

    def years(record: Evidence) -> int:
        return len(record.raw_data.get("verified_emissions") or [])

    kept: dict[str, Evidence] = {}
    for number, record in enumerate(records):
        key = str(record.raw_data.get("installation_id") or f"unnamed {number}")
        if key not in kept or years(record) > years(kept[key]):
            kept[key] = record
    return list(kept.values())


def _emissions(evidence: list[Evidence]) -> str:
    """Return the verified emissions line, with a longer view and any breaks in a series."""
    records = _one_per_installation([e for e in evidence if e.source == EvidenceSource.EU_ETS])
    if not records:
        return "No EU ETS installations mapped for this assessment."
    noun = (
        "aircraft operator"
        if all(e.raw_data.get("aircraft_operator") for e in records)
        else "installation"
    )
    histories: list[tuple[str, dict[int, float]]] = []
    for record in records:
        history: dict[int, float] = {}
        for row in record.raw_data.get("verified_emissions") or []:
            year, value = row.get("year"), row.get("verifiedEmissions")
            if isinstance(year, int) and isinstance(value, int | float):
                history[year] = float(value)
        if history:
            histories.append((str(record.raw_data.get("installation_id") or ""), history))
    if not histories:
        return f"EU ETS: {_installations(len(records), noun)}, no verified emissions read."
    # An installation that no longer reports would end the comparison in its last year,
    # so it is left out of the sums and named.
    latest = max(max(h) for _, h in histories)
    ended = [(installation, max(h)) for installation, h in histories if max(h) < latest]
    histories = [(installation, h) for installation, h in histories if max(h) == latest]
    left_out = ""
    if ended:
        first, last = min(year for _, year in ended), max(year for _, year in ended)
        when = f"for {first}" if first == last else f"between {first} and {last}"
        left_out = (
            f" Left out of the sums: {_named([installation for installation, _year in ended])}, "
            f"which last reported {when}."
        )
    # Only years in which every mapped installation reported, so that an
    # installation joining the scheme does not read as a change in emissions.
    every = sorted(set.intersection(*(set(h) for _, h in histories)))
    common = every[-3:]
    if not common:
        return (
            f"EU ETS: {_installations(len(histories), noun)}, with no year in which all of them "
            f"report verified emissions.{left_out}"
        )

    def total(year: int) -> str:
        return f"{_tonnes(sum(h[year] for _, h in histories))} CO2e in {year}"

    count = len(histories)
    line = (
        f"EU ETS verified emissions for {count} {noun}{'' if count == 1 else 's'} mapped to the "
        f"company by name, which may not be all of its {noun}s: "
        f"{'; '.join(total(year) for year in reversed(common))}.{left_out}"
    )
    # A longer view, so that three years are not read alone. The pandemic years are no
    # base: flights and output fell for a year, which says nothing about the trend.
    earlier = [
        year
        for year in every
        if common[-1] - 10 <= year < common[0] and year not in _PANDEMIC_YEARS
    ]
    # A step of more than half in one installation's series can come from a change in
    # what it covers as well as from a change in its emissions; steps into and out of
    # the pandemic years are left aside.
    tested = [
        year
        for year in every
        if year >= (earlier[0] if earlier else common[0]) and year not in _PANDEMIC_YEARS
    ]
    breaks: list[_Break] = []
    for installation, h in histories:
        steps = [
            (first, second)
            for first, second in pairwise(tested)
            if h[first] and (h[second] > h[first] * 1.5 or h[second] < h[first] * 0.5)
        ]
        if steps:
            breaks.append((installation, steps))
    # The comparison sum holds an installation as it was before a step that falls between
    # the comparison year and the last three years. Those installations are listed first,
    # so that the note below describes the ones the comparison names.
    before = [b for b in breaks if earlier and any(second <= common[0] for _, second in b[1])]
    # Such a step changes the comparison only when those installations carry a material
    # part of the sums compared: a tenth of the comparison year's or of the last year's.
    if before:
        named = {installation for installation, _pairs in before}

        def share(year: int) -> float:
            whole = sum(h[year] for _, h in histories)
            part = sum(h[year] for installation, h in histories if installation in named)
            return part / whole if whole else 0.0

        if max(share(earlier[0]), share(common[-1])) < _MATERIAL_SHARE:
            before = []
    breaks.sort(key=lambda b: b not in before)
    if earlier:
        line += f" For comparison, {total(earlier[0])}{_not_like_for_like(before, common)}."
    if breaks:
        more = f"; and {len(breaks) - 3} more" if len(breaks) > 3 else ""
        line += (
            " The series change by more than half for "
            + "; ".join(
                f"{installation} "
                + " and ".join(f"between {first} and {second}" for first, second in pairs)
                for installation, pairs in breaks[:3]
            )
            + more
            + ": such a step can come from a closure, a change of fuel or a change in what "
            "an installation reports."
        )
    return line


def _installations(count: int, noun: str = "installation") -> str:
    """Write a count of mapped installations, as in "1 mapped installation"."""
    return f"{count} mapped {noun}{'' if count == 1 else 's'}"


def _targets(evidence: list[Evidence]) -> str:
    record = _first(evidence, EvidenceSource.SBTI)
    if record is None:
        return f"No {SBTI_FULL_NAME} record for this company."
    text = describe_targets(record.raw_data)
    # The register's own name opens the line, with the entry's name in brackets after it.
    if text.startswith("SBTi ("):
        return f"{SBTI_FULL_NAME} target register{text.removeprefix('SBTi')}"
    return text


def _investors(evidence: list[Evidence], tpi_read: bool = True) -> str:
    lines = []
    ca100 = _first(evidence, EvidenceSource.CA100)
    if ca100 is not None:
        lines.append(f"Climate Action 100+, {describe_indicators(ca100.raw_data)}")
    tpi = _first(evidence, EvidenceSource.TPI)
    if tpi is not None:
        raw = tpi.raw_data
        mq_dates = ", ".join(
            part
            for part in (
                f"assessed {raw['mq_assessed']}" if raw.get("mq_assessed") else "",
                f"published {raw['mq_published']}" if raw.get("mq_published") else "",
            )
            if part
        )
        cp_date = f" (assessed {raw['cp_assessed']})" if raw.get("cp_assessed") else ""
        level = str(raw.get("mq_level") or "")
        highest = ", the highest of TPI levels" if level == "5" else ""
        if any(raw.get(f"cp_alignment_{year}") for year in ("2030", "2035", "2050")):
            performance = (
                f"carbon performance against the {raw.get('sector')} benchmark{cp_date} "
                f"{raw.get('cp_alignment_2030') or 'not assessed'} for 2030, "
                f"{raw.get('cp_alignment_2035') or 'not assessed'} for 2035 and "
                f"{raw.get('cp_alignment_2050') or 'not assessed'} for 2050"
            )
            if raw.get("regional"):
                performance += f"; against TPI's regional benchmark ({raw['regional']})"
            if raw.get("subsectors"):
                performance += f"; against subsector benchmarks: {raw['subsectors']}"
        else:
            performance = "carbon performance not assessed by TPI"
        lines.append(
            f"TPI ({raw.get('sector')}): Management Quality Level "
            f"{level.replace('STAR', '*')} "
            f"({raw.get('mq_label')}{highest}{'; ' + mq_dates if mq_dates else ''}); "
            f"{performance}. {tpi_attribution(raw)}"
        )
    if not tpi_read:
        # A source left out of the run must not read as one that holds nothing.
        return f"{' '.join(lines) or 'No Climate Action 100+ assessment.'} {TPI_NOT_READ}"
    return " ".join(lines) or "No Climate Action 100+ or TPI assessment."


_FINDINGS = frozenset({"BANNED", "CONFIRMED_MISLEADING", "FINED"})

_NUMBERS = ("no", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten")


def _number(n: int) -> str:
    return _NUMBERS[n] if n < len(_NUMBERS) else str(n)


def _track_record(evidence: list[Evidence], assessed_on: date | None = None) -> str:
    """Return the track record point: a rating, then every enforcement record.

    The rating counts findings against the company's environmental marketing,
    meaning upheld complaints, findings of a breach and fines, and how recent
    they are, and then the records of commitments to change it. Warnings, open
    or closed cases without an outcome, complaints that were not upheld and
    annulled decisions are listed but are not findings.

    Args:
        evidence: The verification evidence from every claim in the run.
        assessed_on: The date of the assessment. A finding counts as recent when
            it is at most five years older than this date. Defaults to today,
            the date of a run in progress.
    """
    records = [e for e in evidence if e.source == EvidenceSource.ENFORCEMENT]
    if not records:
        return (
            "**Track record in Prasine's list: no decisions.** The list holds decisions on "
            "environmental marketing checked against the authority's own page; it has no "
            "entry for this company and is not a complete record."
        )

    findings = [e for e in records if e.raw_data.get("ruling_type") in _FINDINGS]
    commitments = [e for e in records if e.raw_data.get("ruling_type") == "COMMITMENTS"]
    recent = [e for e in findings if is_recent_finding(e, assessed_on)]
    counted = f"{_number(len(findings))} {'finding' if len(findings) == 1 else 'findings'}"
    if not findings:
        rating = "no findings against its environmental marketing"
    elif len(recent) == len(findings):
        rating = f"{counted} against its environmental marketing from the last five years"
    elif recent:
        rating = (
            f"{counted} against its environmental marketing, "
            f"{_number(len(recent))} of them from the last five years"
        )
    else:
        rating = f"{counted} against its environmental marketing, more than five years old"
    if commitments:
        rating += (
            f", and {_number(len(commitments))} "
            f"{'record' if len(commitments) == 1 else 'records'} of commitments to change it"
        )

    entries = []
    for record in sorted(
        records, key=lambda e: str(e.raw_data.get("decision_date", "")), reverse=True
    ):
        outcome = record.raw_data.get("outcome") or _OUTCOMES.get(
            str(record.raw_data.get("ruling_type")), "outcome not recorded"
        )
        body = f" ({record.raw_data['body']})" if record.raw_data.get("body") else ""
        entries.append(
            f"{record.raw_data.get('authority')}{body} {record.raw_data.get('case_reference')} "
            f"({record.raw_data.get('decision_date')}), {record.raw_data.get('party_as_named')}: "
            f"{outcome}{_cite(record)}"
        )
    return (
        f"**Track record in Prasine's list: {rating}.** {'; '.join(entries)}. The list holds "
        "decisions checked against the authority's own page and is not a complete record."
    )


def render_company_record(
    evidence: Iterable[Evidence], assessed_on: date | None = None, tpi_read: bool = True
) -> str:
    """Render the Company Record section of a company assessment.

    Args:
        evidence: The verification evidence from every claim in the run.
        assessed_on: The date of the assessment, for the five-year window on
            enforcement findings. Pass the stored date when rendering a stored
            assessment; defaults to today, the date of a run in progress.
        tpi_read: False when the run left out the Transition Pathway Initiative.

    Returns:
        The section body in Markdown.
    """
    records = _unique(evidence)
    lobbying_line, lobbying_finding = _lobbying(records)
    fossil_line, fossil_finding = _fossil_supply(records)

    lines = [
        "Records about the company as a whole, set beside its claims.",
        "",
        "**Integrity of a climate pledge.** The UN High-Level Expert Group on the Net Zero "
        "Emissions Commitments of Non-State Entities lists practices that a credible pledge "
        f"rules out (Integrity Matters, 2022, p. 7; {HLEG_URL}). Two of them are checked here: "
        f'"{HLEG_FOSSIL_SUPPLY}" "{HLEG_LOBBYING}" On the first, {fossil_finding}. '
        f"On the second, {lobbying_finding.replace('LobbyMap', LOBBYMAP_CREDITED, 1)}.",
        "",
        _track_record(records, assessed_on),
        "",
        f"- **Lobbying:** {lobbying_line}",
        f"- **New fossil fuel supply:** {fossil_line}",
        f"- **Verified emissions:** {_emissions(records)}",
        f"- **Targets:** {_targets(records)}",
        f"- **Investor assessments:** {_investors(records, tpi_read)}",
    ]
    return "\n".join(lines)
