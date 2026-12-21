"""Verification Agent for the Prasine Index pipeline.

Queries 21 independent data sources in parallel and aggregates results into a
VerificationResult passed to the Judge Agent.

Sources queried:
  Regulatory/verified emissions:
    EU ETS/EUTL, E-PRTR, Climate TRACE, EDGAR (JRC), EEA National, Eurostat
  Infrastructure expansion:
    GCPT (coal plants), EGT (Europe gas), GOGET (O&G extraction),
    GOGEL (O&G companies), GCEL (coal companies)
  Ratings and benchmarks:
    SBTi, CA100+, TPI, LobbyMap, CDP
  Finance and lobbying:
    Banking on Climate Chaos, EU Transparency Register, EUR-Lex
  Enforcement and public funding:
    Enforcement rulings, EU Innovation Fund

This is the one agent in the pipeline that uses LangGraph for orchestration:
the parallel fan-out to independent external APIs, combined with per-source
isolation and the need to aggregate partial results when one or more sources
fail, is exactly the class of problem that benefits from a state machine
framework.
"""

from __future__ import annotations

import asyncio
import functools
import operator
import time
from datetime import UTC, datetime
from typing import Annotated, Any, TypedDict, cast

import anthropic
from langgraph.graph import END, START, StateGraph
from pydantic import BaseModel, ConfigDict, Field

from core.logger import bind_trace_context, get_logger
from core.retry import DataSourceError, agent_error_boundary
from ingest.ca100 import fetch_ca100_data
from ingest.cdp import data_available as cdp_data_available
from ingest.cdp import fetch_cdp_data
from ingest.climate_trace import fetch_climate_trace_data
from ingest.coal_exit import fetch_coal_exit_data
from ingest.edgar import fetch_edgar_data
from ingest.eea_national import fetch_eea_national_data
from ingest.egt import fetch_egt_data
from ingest.enforcement import fetch_enforcement_data
from ingest.eprtr import fetch_eprtr_data
from ingest.eu_ets import fetch_eu_ets_data
from ingest.eu_innovation_fund import data_available, fetch_eu_innovation_fund_data
from ingest.eu_transparency_register import fetch_eu_transparency_register_data
from ingest.eurlex import fetch_eurlex_data
from ingest.eurostat import fetch_eurostat_data
from ingest.fossil_finance import fetch_fossil_finance_data
from ingest.gcpt import fetch_gcpt_data
from ingest.gogel import fetch_gogel_data
from ingest.goget import fetch_goget_data
from ingest.lobby_map import fetch_lobby_map_data
from ingest.sbti import fetch_sbti_data
from ingest.source_document import fetch_source_document_data
from ingest.tpi import fetch_tpi_data
from models.claim import Claim
from models.company import CompanyContext
from models.evidence import Evidence, EvidenceSource, VerificationResult
from models.trace import AgentName, AgentOutcome, AgentTrace

__all__ = [
    "VerificationAgent",
    "VerificationInput",
]

logger = get_logger(__name__)

_SLOW_NODE_THRESHOLD_S = 20.0
_NODE_HARD_TIMEOUT_S = 45.0
# The source document step downloads and reads the company's own document, which can be
# a report of several hundred pages, and then calls a model on it.
_SOURCE_DOCUMENT_TIMEOUT_S = 300.0


def _with_timing(node_name: str, fn: Any, timeout: float = _NODE_HARD_TIMEOUT_S) -> Any:
    """Wrap a LangGraph node with a slow-node warning and a hard timeout.

    A node that times out is tried once more before its source is recorded as a
    data gap, since a slow response from a public API is often a passing one.
    """

    async def _wrapped(state: VerificationState) -> dict[str, Any]:
        t0 = time.monotonic()
        try:
            try:
                result: dict[str, Any] = cast(
                    "dict[str, Any]",
                    await asyncio.wait_for(fn(state), timeout=timeout),
                )
            except TimeoutError:
                logger.warning(
                    f"RETRY: {node_name} exceeded {timeout:.0f}s, trying once more",
                    extra={"operation": "verification_node_retry", "node": node_name},
                )
                t0 = time.monotonic()
                result = cast(
                    "dict[str, Any]",
                    await asyncio.wait_for(fn(state), timeout=timeout),
                )
        except TimeoutError:
            logger.warning(
                f"TIMEOUT: {node_name} exceeded {timeout:.0f}s hard limit twice, "
                "skipping source, evidence marked as data gap",
                extra={
                    "operation": "verification_node_timeout",
                    "node": node_name,
                    "outcome": AgentOutcome.PARTIAL.value,
                },
            )
            return {
                "evidence": [],
                "data_gaps": [f"{node_name}: timed out after {_NODE_HARD_TIMEOUT_S:.0f}s"],
            }
        elapsed = time.monotonic() - t0
        if elapsed > _SLOW_NODE_THRESHOLD_S:
            logger.warning(
                f"PARTIAL: {node_name} took {elapsed:.1f}s "
                f"(threshold {_SLOW_NODE_THRESHOLD_S:.0f}s), "
                "evidence from this source may be incomplete",
                extra={
                    "operation": "verification_node_slow",
                    "node": node_name,
                    "duration_s": round(elapsed, 1),
                    "outcome": AgentOutcome.PARTIAL.value,
                },
            )
        return result

    return _wrapped


# ---------------------------------------------------------------------------
# LangGraph state
# ---------------------------------------------------------------------------


class VerificationState(TypedDict):
    """Mutable state threaded through the LangGraph verification graph.

    The ``evidence`` and ``data_gaps`` fields use ``Annotated`` with
    ``operator.add`` as the reducer. This means each parallel fetch node
    returns a partial list, and LangGraph's runtime merges all partial lists
    via concatenation; no node needs to know what the others returned.

    Attributes:
        claim: The claim under verification. Read-only across all nodes.
        context: Company context assembled by the Context Agent. Read-only.
        evidence: Evidence records accumulated across all fetch nodes.
            Each node appends its own records; LangGraph merges via operator.add.
        data_gaps: Source identifiers for which data retrieval failed.
            Each node appends its own failures; LangGraph merges via operator.add.
    """

    claim: Claim
    context: CompanyContext
    evidence: Annotated[list[Evidence], operator.add]
    data_gaps: Annotated[list[str], operator.add]


# ---------------------------------------------------------------------------
# I/O models
# ---------------------------------------------------------------------------


class VerificationInput(BaseModel):
    """Input contract for the Verification Agent.

    Produced by the pipeline orchestrator after the Context Agent completes.

    Attributes:
        claim: The claim to verify.
        context: Company context assembled by the Context Agent.
    """

    model_config = ConfigDict(from_attributes=True)

    claim: Claim = Field(..., description="The claim to verify against open data sources.")
    context: CompanyContext = Field(
        ..., description="Company context assembled by the Context Agent."
    )


# ---------------------------------------------------------------------------
# Graph node functions
# ---------------------------------------------------------------------------


async def _node_fetch_eu_ets(state: VerificationState) -> dict[str, Any]:
    """LangGraph node: fetch verified emissions data from the EU ETS EUTL.

    Queries the European Union Transaction Log for verified annual emissions
    data for all EU ETS installation IDs registered against this company.
    Returns partial state containing either the evidence record or a data gap
    entry if the upstream source is unavailable.

    Args:
        state: Current verification graph state.

    Returns:
        Partial state dict with ``evidence`` and ``data_gaps`` keys.
    """
    claim = state["claim"]
    context = state["context"]
    installation_ids = context.company.eu_ets_installation_ids

    if not installation_ids:
        logger.info(
            "EU ETS fetch skipped: no installation IDs mapped for company in Prasine registry",
            extra={"operation": "fetch_eu_ets_skipped"},
        )
        # CRITICAL wording: this is a Prasine data-mapping gap, NOT a statement
        # that the company has no EU ETS installations. Many emitters (e.g.
        # Ørsted's former DONG power plants) ARE in the EUTL but have not yet
        # been mapped here. Never let this become a false negative in a report.
        return {
            "evidence": [],
            "data_gaps": [
                f"{EvidenceSource.EU_ETS}: no installation IDs mapped for this company "
                "in Prasine's registry (mapping gap: NOT evidence the company lacks "
                "EU ETS installations)"
            ],
        }

    try:
        evidence = await fetch_eu_ets_data(
            claim=claim,
            installation_ids=installation_ids,
        )
        return {"evidence": evidence, "data_gaps": []}

    except DataSourceError as exc:
        logger.warning(
            f"EU ETS fetch failed: {exc.message}",
            extra={
                "operation": "fetch_eu_ets_failed",
                "error_type": type(exc).__name__,
                "http_status": exc.status_code,
                "source": EvidenceSource.EU_ETS.value,
            },
        )
        return {
            "evidence": [],
            "data_gaps": [f"{EvidenceSource.EU_ETS}: {exc.message}"],
        }
    except Exception as exc:
        logger.error(
            f"EU ETS fetch raised unexpected exception: {exc}",
            exc_info=True,
            extra={"operation": "fetch_eu_ets_error", "error_type": type(exc).__name__},
        )
        return {
            "evidence": [],
            "data_gaps": [f"{EvidenceSource.EU_ETS}: unexpected error: {type(exc).__name__}"],
        }


async def _node_fetch_cdp(state: VerificationState) -> dict[str, Any]:
    """LangGraph node: fetch self-reported climate data from the CDP open dataset.

    Queries the CDP (formerly Carbon Disclosure Project) open data export for
    the company's self-reported emissions, targets, and climate governance data.
    CDP data is self-reported and weighted accordingly by the Judge Agent.

    Args:
        state: Current verification graph state.

    Returns:
        Partial state dict with ``evidence`` and ``data_gaps`` keys.
    """
    claim = state["claim"]
    context = state["context"]

    try:
        evidence = await fetch_cdp_data(
            claim=claim,
            company=context.company,
        )
        gaps = (
            []
            if cdp_data_available()
            else [f"{EvidenceSource.CDP}: the CDP file was not available for this run"]
        )
        return {"evidence": evidence, "data_gaps": gaps}

    except DataSourceError as exc:
        logger.warning(
            f"CDP fetch failed: {exc.message}",
            extra={
                "operation": "fetch_cdp_failed",
                "error_type": type(exc).__name__,
                "source": EvidenceSource.CDP.value,
            },
        )
        return {
            "evidence": [],
            "data_gaps": [f"{EvidenceSource.CDP}: {exc.message}"],
        }
    except Exception as exc:
        logger.error(
            f"CDP fetch raised unexpected exception: {exc}",
            exc_info=True,
            extra={"operation": "fetch_cdp_error", "error_type": type(exc).__name__},
        )
        return {
            "evidence": [],
            "data_gaps": [f"{EvidenceSource.CDP}: unexpected error: {type(exc).__name__}"],
        }


async def _node_fetch_eurlex(state: VerificationState) -> dict[str, Any]:
    """LangGraph node: return the EU provisions relevant to the claim.

    Returns the embedded provisions of Directive (EU) 2024/825, the CSRD and
    the EU ETS Directive that apply to the claim's category, without a
    network call. Legislative records provide the regulatory framework within
    which claims are assessed.

    Args:
        state: Current verification graph state.

    Returns:
        Partial state dict with ``evidence`` and ``data_gaps`` keys.
    """
    claim = state["claim"]
    context = state["context"]

    try:
        evidence = await fetch_eurlex_data(
            claim=claim,
            company=context.company,
        )
        return {"evidence": evidence, "data_gaps": []}

    except DataSourceError as exc:
        logger.warning(
            f"EUR-Lex fetch failed: {exc.message}",
            extra={
                "operation": "fetch_eurlex_failed",
                "error_type": type(exc).__name__,
                "source": EvidenceSource.EUR_LEX.value,
            },
        )
        return {
            "evidence": [],
            "data_gaps": [f"{EvidenceSource.EUR_LEX}: {exc.message}"],
        }
    except Exception as exc:
        logger.error(
            f"EUR-Lex fetch raised unexpected exception: {exc}",
            exc_info=True,
            extra={"operation": "fetch_eurlex_error", "error_type": type(exc).__name__},
        )
        return {
            "evidence": [],
            "data_gaps": [f"{EvidenceSource.EUR_LEX}: unexpected error: {type(exc).__name__}"],
        }


async def _node_fetch_sbti(state: VerificationState) -> dict[str, Any]:
    """LangGraph node: fetch SBTi target validation data from the local bulk dataset.

    Queries the Science Based Targets initiative Companies Taking Action dataset
    for validated, committed, or removed near-term and net-zero targets. The SBTi
    target register is one of the official records (OFFICIAL_RECORD_SOURCES in
    core/evidence_scope.py); a removed target is a record against a claim that the
    company has a science-based target and is given high confidence.

    Args:
        state: Current verification graph state.

    Returns:
        Partial state dict with ``evidence`` and ``data_gaps`` keys.
    """
    claim = state["claim"]
    context = state["context"]

    try:
        evidence = await fetch_sbti_data(
            claim=claim,
            company=context.company,
        )
        return {"evidence": evidence, "data_gaps": []}

    except DataSourceError as exc:
        logger.warning(
            f"SBTi fetch failed: {exc.message}",
            extra={
                "operation": "fetch_sbti_failed",
                "error_type": type(exc).__name__,
                "source": EvidenceSource.SBTI.value,
            },
        )
        return {
            "evidence": [],
            "data_gaps": [f"{EvidenceSource.SBTI}: {exc.message}"],
        }
    except Exception as exc:
        logger.error(
            f"SBTi fetch raised unexpected exception: {exc}",
            exc_info=True,
            extra={"operation": "fetch_sbti_error", "error_type": type(exc).__name__},
        )
        return {
            "evidence": [],
            "data_gaps": [f"{EvidenceSource.SBTI}: unexpected error: {type(exc).__name__}"],
        }


async def _node_fetch_eprtr(state: VerificationState) -> dict[str, Any]:
    """LangGraph node: fetch E-PRTR non-CO2 GHG release data from the local bulk dataset.

    Queries the EEA European Pollutant Release and Transfer Register for the
    company's non-CO2 GHG releases to air (CH4, N2O, HFCs, etc.). This data
    complements EU ETS verified CO2 figures and catches industrial emissions
    not covered by the EU carbon market. E-PRTR is one of the official records
    (OFFICIAL_RECORD_SOURCES in core/evidence_scope.py) where its releases cover
    the same quantity, scope and period as the claim.

    Args:
        state: Current verification graph state.

    Returns:
        Partial state dict with ``evidence`` and ``data_gaps`` keys.
    """
    claim = state["claim"]
    context = state["context"]

    try:
        evidence = await fetch_eprtr_data(
            claim=claim,
            company=context.company,
        )
        return {"evidence": evidence, "data_gaps": []}

    except DataSourceError as exc:
        logger.warning(
            f"E-PRTR fetch failed: {exc.message}",
            extra={
                "operation": "fetch_eprtr_failed",
                "error_type": type(exc).__name__,
                "source": EvidenceSource.EPRTR.value,
            },
        )
        return {
            "evidence": [],
            "data_gaps": [f"{EvidenceSource.EPRTR}: {exc.message}"],
        }
    except Exception as exc:
        logger.error(
            f"E-PRTR fetch raised unexpected exception: {exc}",
            exc_info=True,
            extra={"operation": "fetch_eprtr_error", "error_type": type(exc).__name__},
        )
        return {
            "evidence": [],
            "data_gaps": [f"{EvidenceSource.EPRTR}: unexpected error: {type(exc).__name__}"],
        }


async def _node_fetch_ca100(state: VerificationState) -> dict[str, Any]:
    """LangGraph node: fetch CA100+ net-zero benchmark assessment.

    Queries the Climate Action 100+ Net Zero Company Benchmark, an investor-led
    assessment of the highest-emitting listed companies (ingest/ca100.py). For a
    climate pledge, the assessment is one of the integrity records that bear on
    it, in both directions (INTEGRITY_SOURCES in core/evidence_scope.py); for
    other claims it is context.

    Args:
        state: Current verification graph state.

    Returns:
        Partial state dict with ``evidence`` and ``data_gaps`` keys.
    """
    claim = state["claim"]
    context = state["context"]
    try:
        evidence = await fetch_ca100_data(claim=claim, company=context.company)
        return {"evidence": evidence, "data_gaps": []}
    except Exception as exc:
        logger.error(
            f"CA100+ fetch raised unexpected exception: {exc}",
            exc_info=True,
            extra={"operation": "fetch_ca100_error", "error_type": type(exc).__name__},
        )
        return {
            "evidence": [],
            "data_gaps": [f"{EvidenceSource.CA100}: unexpected error: {type(exc).__name__}"],
        }


async def _node_fetch_fossil_finance(state: VerificationState) -> dict[str, Any]:
    """LangGraph node: fetch Banking on Climate Chaos fossil financing record.

    Queries the fossil fuel financing database for banks and financial institutions.
    For a bank's climate pledge the financing is one of the integrity records that
    bear on it (INTEGRITY_SOURCES in core/evidence_scope.py); for other claims it
    is context.

    Args:
        state: Current verification graph state.

    Returns:
        Partial state dict with ``evidence`` and ``data_gaps`` keys.
    """
    claim = state["claim"]
    context = state["context"]
    try:
        evidence = await fetch_fossil_finance_data(claim=claim, company=context.company)
        return {"evidence": evidence, "data_gaps": []}
    except Exception as exc:
        logger.error(
            f"Fossil finance fetch raised unexpected exception: {exc}",
            exc_info=True,
            extra={"operation": "fetch_fossil_finance_error", "error_type": type(exc).__name__},
        )
        return {
            "evidence": [],
            "data_gaps": [
                f"{EvidenceSource.FOSSIL_FINANCE}: unexpected error: {type(exc).__name__}"
            ],
        }


async def _node_fetch_coal_exit(state: VerificationState) -> dict[str, Any]:
    """LangGraph node: check the Urgewald Global Coal Exit List (GCEL).

    Queries the GCEL for companies actively expanding coal capacity. For a
    climate pledge, a listing as a coal expander is one of the integrity records
    that bear on it (INTEGRITY_SOURCES in core/evidence_scope.py); for other
    claims it is context.

    Args:
        state: Current verification graph state.

    Returns:
        Partial state dict with ``evidence`` and ``data_gaps`` keys.
    """
    claim = state["claim"]
    context = state["context"]
    try:
        evidence = await fetch_coal_exit_data(claim=claim, company=context.company)
        return {"evidence": evidence, "data_gaps": []}
    except Exception as exc:
        logger.error(
            f"GCEL fetch raised unexpected exception: {exc}",
            exc_info=True,
            extra={"operation": "fetch_coal_exit_error", "error_type": type(exc).__name__},
        )
        return {
            "evidence": [],
            "data_gaps": [f"{EvidenceSource.COAL_EXIT}: unexpected error: {type(exc).__name__}"],
        }


async def _node_fetch_enforcement(state: VerificationState) -> dict[str, Any]:
    """LangGraph node: look up enforcement records for the company.

    Returns the verified records in :py:mod:`ingest.enforcement_records`:
    rulings, commitments, warnings and cases from advertising regulators,
    consumer authorities, courts and the European Commission, each with a
    verbatim quote from the official source. A record concerns earlier
    marketing unless the scoring rules establish that it concerns the claim
    under assessment.

    Args:
        state: Current verification graph state.

    Returns:
        Partial state dict with ``evidence`` and ``data_gaps`` keys.
    """
    claim = state["claim"]
    context = state["context"]

    try:
        evidence = await fetch_enforcement_data(
            claim=claim,
            company=context.company,
        )
        return {"evidence": evidence, "data_gaps": []}

    except Exception as exc:
        logger.error(
            f"Enforcement lookup raised unexpected exception: {exc}",
            exc_info=True,
            extra={"operation": "fetch_enforcement_error", "error_type": type(exc).__name__},
        )
        return {
            "evidence": [],
            "data_gaps": [f"{EvidenceSource.ENFORCEMENT}: unexpected error: {type(exc).__name__}"],
        }


async def _node_fetch_lobby_map(state: VerificationState) -> dict[str, Any]:
    """LangGraph node: fetch LobbyMap climate lobbying scores from the local dataset.

    Queries the LobbyMap Company Climate Policy Engagement database for the
    company's lobbying alignment score (A+ to F). For a climate pledge, a band of
    D or lower, the range LobbyMap defines as obstructive, counts against the
    pledge under the UN High-Level Expert Group's lobbying criterion
    (HLEG_LOBBYING in core/evidence_scope.py); for other claims the band is
    context.

    Args:
        state: Current verification graph state.

    Returns:
        Partial state dict with ``evidence`` and ``data_gaps`` keys.
    """
    claim = state["claim"]
    context = state["context"]

    try:
        evidence = await fetch_lobby_map_data(
            claim=claim,
            company=context.company,
        )
        return {"evidence": evidence, "data_gaps": []}

    except DataSourceError as exc:
        logger.warning(
            f"LobbyMap fetch failed: {exc.message}",
            extra={
                "operation": "fetch_lobbymap_failed",
                "error_type": type(exc).__name__,
                "source": EvidenceSource.LOBBY_MAP.value,
            },
        )
        return {
            "evidence": [],
            "data_gaps": [f"{EvidenceSource.LOBBY_MAP}: {exc.message}"],
        }
    except Exception as exc:
        logger.error(
            f"LobbyMap fetch raised unexpected exception: {exc}",
            exc_info=True,
            extra={"operation": "fetch_lobbymap_error", "error_type": type(exc).__name__},
        )
        return {
            "evidence": [],
            "data_gaps": [f"{EvidenceSource.LOBBY_MAP}: unexpected error: {type(exc).__name__}"],
        }


async def _node_fetch_eu_innovation_fund(state: VerificationState) -> dict[str, Any]:
    """LangGraph node: fetch EU Innovation Fund grant data.

    Queries the local EU Innovation Fund projects CSV for grants awarded to
    this company. An Innovation Fund grant indicates independent EC technical
    evaluation: partially mitigating evidence for CCS and clean-tech claims.

    Args:
        state: Current verification graph state.

    Returns:
        Partial state dict with ``evidence`` and ``data_gaps`` keys.
    """
    claim = state["claim"]
    context = state["context"]

    try:
        evidence = await fetch_eu_innovation_fund_data(
            claim=claim,
            company=context.company,
        )
        gaps = (
            []
            if data_available()
            else [
                f"{EvidenceSource.EU_INNOVATION_FUND}: the projects file was not available "
                "for this run, so no grants were checked"
            ]
        )
        return {"evidence": evidence, "data_gaps": gaps}

    except Exception as exc:
        logger.error(
            f"EU Innovation Fund fetch raised unexpected exception: {exc}",
            exc_info=True,
            extra={
                "operation": "fetch_eu_innovation_fund_error",
                "error_type": type(exc).__name__,
            },
        )
        return {
            "evidence": [],
            "data_gaps": [
                f"{EvidenceSource.EU_INNOVATION_FUND}: unexpected error: {type(exc).__name__}"
            ],
        }


async def _node_fetch_gogel(state: VerificationState) -> dict[str, Any]:
    """LangGraph node: fetch Global Oil and Gas Exit List data.

    Queries the local GOGEL CSV for oil and gas expansion data. For a climate
    pledge, a listing as an expander of upstream oil and gas is one of the
    integrity records that bear on it (INTEGRITY_SOURCES in
    core/evidence_scope.py); for other claims it is context.

    Args:
        state: Current verification graph state.

    Returns:
        Partial state dict with ``evidence`` and ``data_gaps`` keys.
    """
    claim = state["claim"]
    context = state["context"]

    try:
        evidence = await fetch_gogel_data(
            claim=claim,
            company=context.company,
        )
        return {"evidence": evidence, "data_gaps": []}

    except Exception as exc:
        logger.error(
            f"GOGEL fetch raised unexpected exception: {exc}",
            exc_info=True,
            extra={"operation": "fetch_gogel_error", "error_type": type(exc).__name__},
        )
        return {
            "evidence": [],
            "data_gaps": [f"{EvidenceSource.GOGEL}: unexpected error: {type(exc).__name__}"],
        }


async def _node_fetch_eurostat(state: VerificationState) -> dict[str, Any]:
    """LangGraph node: fetch Eurostat GHG sector breakdown for the company's country.

    Queries the Eurostat env_air_gge dataset for national and sector-level GHG
    totals. Provides official EU statistics context for validating sector-proportion
    and national-benchmark claims.

    Args:
        state: Current verification graph state.

    Returns:
        Partial state dict with ``evidence`` and ``data_gaps`` keys.
    """
    claim = state["claim"]
    context = state["context"]

    try:
        evidence = await fetch_eurostat_data(
            claim=claim,
            company=context.company,
        )
        return {"evidence": evidence, "data_gaps": []}

    except Exception as exc:
        logger.error(
            f"Eurostat fetch raised unexpected exception: {exc}",
            exc_info=True,
            extra={"operation": "fetch_eurostat_error", "error_type": type(exc).__name__},
        )
        return {
            "evidence": [],
            "data_gaps": [f"{EvidenceSource.EUROSTAT}: unexpected error: {type(exc).__name__}"],
        }


async def _node_fetch_eu_transparency_register(state: VerificationState) -> dict[str, Any]:
    """LangGraph node: fetch EU Transparency Register lobbying registration.

    Checks whether the company is registered as an EU lobbyist. A registration
    shows that the company engages EU institutions; the direction of that
    engagement comes from LobbyMap, and the judge treats the registration as
    context.

    Args:
        state: Current verification graph state.

    Returns:
        Partial state dict with ``evidence`` and ``data_gaps`` keys.
    """
    claim = state["claim"]
    context = state["context"]

    try:
        evidence = await fetch_eu_transparency_register_data(
            claim=claim,
            company=context.company,
        )
        return {"evidence": evidence, "data_gaps": []}

    except Exception as exc:
        logger.error(
            f"EU TR fetch raised unexpected exception: {exc}",
            exc_info=True,
            extra={"operation": "fetch_eu_tr_error", "error_type": type(exc).__name__},
        )
        return {
            "evidence": [],
            "data_gaps": [
                f"{EvidenceSource.EU_TRANSPARENCY_REGISTER}: unexpected error: {type(exc).__name__}"
            ],
        }


async def _node_fetch_eea_national(state: VerificationState) -> dict[str, Any]:
    """LangGraph node: fetch EEA national GHG emissions context.

    Queries the EEA national emissions inventory to provide country-level
    baseline data. Used to validate country-proportion claims and to give
    the Judge Agent context on the national emissions trajectory.

    Args:
        state: Current verification graph state.

    Returns:
        Partial state dict with ``evidence`` and ``data_gaps`` keys.
    """
    claim = state["claim"]
    context = state["context"]

    try:
        evidence = await fetch_eea_national_data(
            claim=claim,
            company=context.company,
        )
        return {"evidence": evidence, "data_gaps": []}

    except Exception as exc:
        logger.error(
            f"EEA national fetch raised unexpected exception: {exc}",
            exc_info=True,
            extra={"operation": "fetch_eea_national_error", "error_type": type(exc).__name__},
        )
        return {
            "evidence": [],
            "data_gaps": [f"{EvidenceSource.EEA_NATIONAL}: unexpected error: {type(exc).__name__}"],
        }


async def _node_fetch_edgar(state: VerificationState) -> dict[str, Any]:
    """LangGraph node: fetch EDGAR JRC national GHG totals and sector breakdown.

    Queries the JRC EDGAR 2025 dataset for the company's country. Provides
    the most recent (2024) independent national GHG estimate as context for
    validating sector-proportion and national-benchmark claims.

    Args:
        state: Current verification graph state.

    Returns:
        Partial state dict with ``evidence`` and ``data_gaps`` keys.
    """
    claim = state["claim"]
    context = state["context"]

    try:
        evidence = await fetch_edgar_data(claim=claim, company=context.company)
        return {"evidence": evidence, "data_gaps": []}

    except Exception as exc:
        logger.error(
            f"EDGAR fetch raised unexpected exception: {exc}",
            exc_info=True,
            extra={"operation": "fetch_edgar_error", "error_type": type(exc).__name__},
        )
        return {
            "evidence": [],
            "data_gaps": [f"{EvidenceSource.EDGAR}: unexpected error: {type(exc).__name__}"],
        }


async def _node_fetch_egt(state: VerificationState) -> dict[str, Any]:
    """LangGraph node: fetch Europe Gas Tracker infrastructure data.

    Checks whether the company owns European gas pipelines, LNG terminals, or
    gas plants in active development. For a climate pledge, pipelines and LNG
    terminals in development count against the pledge under the UN High-Level
    Expert Group's criterion on new fossil fuel supply (HLEG_FOSSIL_SUPPLY in
    core/evidence_scope.py); gas-fired power units do not supply fossil fuel and
    are context.

    Args:
        state: Current verification graph state.

    Returns:
        Partial state dict with ``evidence`` and ``data_gaps`` keys.
    """
    claim = state["claim"]
    context = state["context"]

    try:
        evidence = await fetch_egt_data(claim=claim, company=context.company)
        return {"evidence": evidence, "data_gaps": []}

    except Exception as exc:
        logger.error(
            f"EGT fetch raised unexpected exception: {exc}",
            exc_info=True,
            extra={"operation": "fetch_egt_error", "error_type": type(exc).__name__},
        )
        return {
            "evidence": [],
            "data_gaps": [f"{EvidenceSource.EGT}: unexpected error: {type(exc).__name__}"],
        }


async def _node_fetch_goget(state: VerificationState) -> dict[str, Any]:
    """LangGraph node: fetch Global Oil and Gas Extraction Tracker data.

    Checks whether the company owns O&G extraction fields in active development.
    For a climate pledge, a field in development counts against the pledge under
    the UN High-Level Expert Group's criterion on new fossil fuel supply
    (HLEG_FOSSIL_SUPPLY in core/evidence_scope.py). For any other claim,
    including one about the same fields, it is context (INTEGRITY_SOURCES).

    Args:
        state: Current verification graph state.

    Returns:
        Partial state dict with ``evidence`` and ``data_gaps`` keys.
    """
    claim = state["claim"]
    context = state["context"]

    try:
        evidence = await fetch_goget_data(claim=claim, company=context.company)
        return {"evidence": evidence, "data_gaps": []}

    except Exception as exc:
        logger.error(
            f"GOGET fetch raised unexpected exception: {exc}",
            exc_info=True,
            extra={"operation": "fetch_goget_error", "error_type": type(exc).__name__},
        )
        return {
            "evidence": [],
            "data_gaps": [f"{EvidenceSource.GOGET}: unexpected error: {type(exc).__name__}"],
        }


async def _node_fetch_gcpt(state: VerificationState) -> dict[str, Any]:
    """LangGraph node: fetch Global Coal Plant Tracker facility data.

    Checks whether the company owns coal units in active development
    (Announced through Construction). For a climate pledge, such units count
    against the pledge under the judge's band rules, since the UN High-Level
    Expert Group's recommendations for businesses include ending coal plants
    (Integrity Matters, p. 24). For any other claim, including one about the
    same units, they are context (INTEGRITY_SOURCES in core/evidence_scope.py).

    Args:
        state: Current verification graph state.

    Returns:
        Partial state dict with ``evidence`` and ``data_gaps`` keys.
    """
    claim = state["claim"]
    context = state["context"]

    try:
        evidence = await fetch_gcpt_data(claim=claim, company=context.company)
        return {"evidence": evidence, "data_gaps": []}

    except Exception as exc:
        logger.error(
            f"GCPT fetch raised unexpected exception: {exc}",
            exc_info=True,
            extra={"operation": "fetch_gcpt_error", "error_type": type(exc).__name__},
        )
        return {
            "evidence": [],
            "data_gaps": [f"{EvidenceSource.GCPT}: unexpected error: {type(exc).__name__}"],
        }


async def _node_fetch_tpi(state: VerificationState) -> dict[str, Any]:
    """LangGraph node: fetch TPI Management Quality and Carbon Performance assessment.

    Queries the TPI dataset for the company's MQ level and CP pathway alignment.
    For a climate pledge, the assessment is one of the integrity records that
    bear on it, in both directions (INTEGRITY_SOURCES in core/evidence_scope.py);
    for other claims it is context.

    Args:
        state: Current verification graph state.

    Returns:
        Partial state dict with ``evidence`` and ``data_gaps`` keys.
    """
    claim = state["claim"]
    context = state["context"]

    try:
        evidence = await fetch_tpi_data(claim=claim, company=context.company)
        return {"evidence": evidence, "data_gaps": []}

    except Exception as exc:
        logger.error(
            f"TPI fetch raised unexpected exception: {exc}",
            exc_info=True,
            extra={"operation": "fetch_tpi_error", "error_type": type(exc).__name__},
        )
        return {
            "evidence": [],
            "data_gaps": [f"{EvidenceSource.TPI}: unexpected error: {type(exc).__name__}"],
        }


async def _node_fetch_climate_trace(state: VerificationState) -> dict[str, Any]:
    """LangGraph node: fetch Climate TRACE independent emissions estimates.

    Queries the Climate TRACE v7 API for satellite/ML-derived emissions
    estimates independent of company self-reporting. The facility estimates are
    claim-level records (CLAIM_LEVEL_SOURCES in core/evidence_scope.py). Being
    estimates, they are not among the official records (OFFICIAL_RECORD_SOURCES).

    Args:
        state: Current verification graph state.

    Returns:
        Partial state dict with ``evidence`` and ``data_gaps`` keys.
    """
    claim = state["claim"]
    context = state["context"]

    try:
        evidence = await fetch_climate_trace_data(
            claim=claim,
            company=context.company,
        )
        return {"evidence": evidence, "data_gaps": []}

    except Exception as exc:
        logger.error(
            f"Climate TRACE fetch raised unexpected exception: {exc}",
            exc_info=True,
            extra={"operation": "fetch_climate_trace_error", "error_type": type(exc).__name__},
        )
        return {
            "evidence": [],
            "data_gaps": [
                f"{EvidenceSource.CLIMATE_TRACE}: unexpected error: {type(exc).__name__}"
            ],
        }


async def _node_fetch_source_document(
    state: VerificationState,
    client: anthropic.AsyncAnthropic,
) -> dict[str, Any]:
    """LangGraph node: fetch and analyse the claim's own source document.

    When the claim references a specific corporate document (sustainability
    report, annual report, IR page), fetches that document and extracts
    structured climate disclosures: emissions figures, baseline year, interim
    targets, certified removal plan. This is the most direct verification step:
    comparing the claim against the document it explicitly cites.

    Args:
        state: Current verification graph state.
        client: Shared Anthropic async client (injected via functools.partial).

    Returns:
        Partial state dict with ``evidence`` and ``data_gaps`` keys.
    """
    claim = state["claim"]

    try:
        evidence = await fetch_source_document_data(claim=claim, client=client)
        return {"evidence": evidence, "data_gaps": []}

    except DataSourceError as exc:
        logger.warning(
            f"Source document fetch failed: {exc.message}",
            extra={
                "operation": "fetch_source_document_failed",
                "error_type": type(exc).__name__,
                "source": EvidenceSource.SOURCE_DOCUMENT.value,
            },
        )
        return {
            "evidence": [],
            "data_gaps": [f"{EvidenceSource.SOURCE_DOCUMENT}: {exc.message}"],
        }
    except Exception as exc:
        logger.error(
            f"Source document fetch raised unexpected exception: {exc}",
            exc_info=True,
            extra={
                "operation": "fetch_source_document_error",
                "error_type": type(exc).__name__,
            },
        )
        return {
            "evidence": [],
            "data_gaps": [
                f"{EvidenceSource.SOURCE_DOCUMENT}: unexpected error: {type(exc).__name__}"
            ],
        }


async def _node_aggregate(state: VerificationState) -> dict[str, Any]:
    """LangGraph node: synthesise all evidence into an overall assessment.

    Runs after all parallel fetch nodes have completed. Receives the fully
    merged ``evidence`` and ``data_gaps`` lists and produces an
    ``overall_assessment`` string summarising what the collected evidence
    shows in aggregate. This summary is provided as context to the Judge
    Agent alongside the individual evidence records.

    The aggregate node does not call an LLM; the summary is constructed
    programmatically from the evidence records to keep this step fast and
    deterministic. The Judge Agent has the LLM reasoning step.

    Args:
        state: Final verification graph state with all evidence merged.

    Returns:
        Partial state dict (no-op; the state is complete at this point).
        The :py:class:`VerificationAgent` reads the final state directly
        to construct the :py:class:`~models.evidence.VerificationResult`.
    """
    evidence = state["evidence"]
    data_gaps = state["data_gaps"]

    supporting = sum(1 for e in evidence if e.supports_claim is True)
    contradicting = sum(1 for e in evidence if e.supports_claim is False)
    inconclusive = sum(1 for e in evidence if e.supports_claim is None)

    logger.info(
        f"Evidence aggregation complete: {len(evidence)} record(s), "
        f"{supporting} supporting, {contradicting} contradicting, "
        f"{inconclusive} inconclusive; {len(data_gaps)} data gap(s)",
        extra={
            "operation": "verification_aggregate",
            "outcome": AgentOutcome.SUCCESS.value if evidence else AgentOutcome.PARTIAL.value,
        },
    )

    # No state mutation needed: the agent reads the final state post-graph
    return {}


# ---------------------------------------------------------------------------
# Node registry: single source of truth for graph construction AND trace
# metadata, so the two can never drift apart (each node appears exactly once).
# fetch_source_document is registered separately in _build_verification_graph
# because it needs the shared Anthropic client injected via functools.partial.
# ---------------------------------------------------------------------------

_STATIC_NODES: list[tuple[str, Any]] = [
    ("fetch_eu_ets", _node_fetch_eu_ets),
    ("fetch_cdp", _node_fetch_cdp),
    ("fetch_sbti", _node_fetch_sbti),
    ("fetch_eprtr", _node_fetch_eprtr),
    ("fetch_lobby_map", _node_fetch_lobby_map),
    ("fetch_enforcement", _node_fetch_enforcement),
    ("fetch_ca100", _node_fetch_ca100),
    ("fetch_fossil_finance", _node_fetch_fossil_finance),
    ("fetch_coal_exit", _node_fetch_coal_exit),
    ("fetch_eurlex", _node_fetch_eurlex),
    ("fetch_eu_innovation_fund", _node_fetch_eu_innovation_fund),
    ("fetch_gogel", _node_fetch_gogel),
    ("fetch_eea_national", _node_fetch_eea_national),
    ("fetch_eu_transparency_register", _node_fetch_eu_transparency_register),
    ("fetch_eurostat", _node_fetch_eurostat),
    ("fetch_climate_trace", _node_fetch_climate_trace),
    ("fetch_tpi", _node_fetch_tpi),
    ("fetch_gcpt", _node_fetch_gcpt),
    ("fetch_egt", _node_fetch_egt),
    ("fetch_goget", _node_fetch_goget),
    ("fetch_edgar", _node_fetch_edgar),
]

_ALL_NODE_NAMES: list[str] = ["fetch_source_document"] + [name for name, _ in _STATIC_NODES]

# Human-readable source identifiers derived from the node names.
_SOURCES_QUERIED: list[str] = sorted(
    name.removeprefix("fetch_").upper() for name in _ALL_NODE_NAMES
)


# ---------------------------------------------------------------------------
# Graph construction
# ---------------------------------------------------------------------------


def _check_skipped(skip: frozenset[str]) -> None:
    """Refuse a skipped node name the graph does not have, so a typo cannot pass silently.

    Args:
        skip: Node names to leave out, such as ``fetch_tpi``.

    Raises:
        ValueError: If a name is not one of the graph's fetch nodes.
    """
    unknown = sorted(skip - set(_ALL_NODE_NAMES))
    if unknown:
        raise ValueError(f"Unknown verification nodes to skip: {', '.join(unknown)}")


def _build_verification_graph(
    anthropic_client: anthropic.AsyncAnthropic,
    skip: frozenset[str] = frozenset(),
) -> StateGraph[VerificationState]:
    """Construct the LangGraph StateGraph for parallel source verification.

    The graph fans out from START to six independent fetch nodes, each
    querying a different open data source. All six nodes converge at
    the ``aggregate`` node before reaching END.

    Because each fetch node returns a *partial* state update to the
    ``evidence`` and ``data_gaps`` lists (using ``operator.add`` reducers),
    LangGraph merges the partial results automatically as the parallel
    branches complete. No explicit synchronisation is required.

                                         START
        ↙  ↙  ↙  ↓  ↓  ↓  ↓  ↘  ↘  ↘  ↘  ↘  ↘  ↘  ↘
    ETS CDP SBTI EPRTR IM ENF CA100 FF GCEL EUR-LEX EIF GOGEL EEA EUTR ESTAT CT
        ↘  ↘  ↘  ↓  ↓  ↓  ↓  ↙  ↙  ↙  ↙  ↙  ↙  ↙  ↙
                        aggregate
                            ↓
                           END

    Args:
        anthropic_client: The client the source document node uses.
        skip: Fetch nodes to leave out of the graph, such as ``fetch_tpi``.

    Returns:
        An uncompiled :py:class:`~langgraph.graph.StateGraph` instance.
    """
    _check_skipped(skip)
    graph = StateGraph(VerificationState)

    if "fetch_source_document" not in skip:
        source_doc_node = _with_timing(
            "fetch_source_document",
            functools.partial(_node_fetch_source_document, client=anthropic_client),
            timeout=_SOURCE_DOCUMENT_TIMEOUT_S,
        )
        graph.add_node("fetch_source_document", source_doc_node)
    for name, fn in _STATIC_NODES:
        if name not in skip:
            graph.add_node(name, _with_timing(name, fn))
    graph.add_node("aggregate", _node_aggregate)

    # Fan out from START to all fetch nodes (LangGraph runs these in
    # parallel), then converge every fetch node on the aggregate step.
    for name in _ALL_NODE_NAMES:
        if name in skip:
            continue
        graph.add_edge(START, name)
        graph.add_edge(name, "aggregate")

    graph.add_edge("aggregate", END)

    return graph


# ---------------------------------------------------------------------------
# Agent
# ---------------------------------------------------------------------------


class VerificationAgent:
    """Verifies green claims against open data sources using a LangGraph graph.

    Orchestrates parallel queries to the sources listed in the module docstring
    via a LangGraph StateGraph where each data source is a dedicated node. The
    fan-out topology ensures all sources are queried concurrently; the
    ``operator.add`` reducer on the ``evidence`` list merges partial results
    as each node completes.

    LangGraph is used here, and only here in the pipeline, because this
    agent has exactly the characteristics that benefit from a framework:
    multiple independent tools, parallel execution, partial-failure tolerance,
    and state that accumulates across branches. The other agents are
    single-step LLM calls or pure database queries where a framework adds
    indirection without value.

    Attributes:
        _graph: The compiled LangGraph state graph.
    """

    def __init__(
        self,
        client: anthropic.AsyncAnthropic | None = None,
        skip: frozenset[str] = frozenset(),
    ) -> None:
        """Initialise the Verification Agent and compile the LangGraph graph.

        Args:
            client: Shared Anthropic async client. Used by the source document
                node to analyse fetched documents. Created internally if not
                provided (not recommended in production; pass the pipeline's
                shared client to avoid redundant connections).
            skip: Fetch nodes to leave out, such as ``fetch_tpi`` while a
                source's terms are being settled. The trace lists only the
                sources that were queried.
        """
        self._client = client or anthropic.AsyncAnthropic()
        self._graph = _build_verification_graph(self._client, skip).compile()
        self._sources_queried = sorted(
            name.removeprefix("fetch_").upper() for name in _ALL_NODE_NAMES if name not in skip
        )
        logger.info(
            "Verification graph compiled",
            extra={"operation": "verification_graph_compiled"},
        )

    async def run(self, input: VerificationInput) -> tuple[VerificationResult, AgentTrace]:
        """Run the parallel verification graph for the given claim.

        Invokes the compiled LangGraph graph with the initial state derived
        from the input, then reads the final merged state to construct a
        :py:class:`~models.evidence.VerificationResult`.

        Args:
            input: Validated verification input containing the claim and
                company context.

        Returns:
            A tuple of:
            - :py:class:`~models.evidence.VerificationResult`: All gathered
              evidence and the aggregate assessment narrative.
            - :py:class:`~models.trace.AgentTrace`: Execution trace for this
              agent step.
        """
        bind_trace_context(
            trace_id=input.claim.trace_id,
            claim_id=input.claim.id,
            agent_name=AgentName.VERIFICATION.value,
        )
        started_at = datetime.now(UTC)
        start_mono = time.monotonic()

        logger.info(
            "Verification started",
            extra={
                "operation": "verification_start",
                "company_id": str(input.context.company.id),
            },
        )

        result: VerificationResult | None = None
        outcome = AgentOutcome.SUCCESS

        async with agent_error_boundary(agent=AgentName.VERIFICATION.value, operation="run"):
            initial_state: VerificationState = {
                "claim": input.claim,
                "context": input.context,
                "evidence": [],
                "data_gaps": [],
            }

            final_state = cast("VerificationState", await self._graph.ainvoke(initial_state))

            evidence = final_state["evidence"]
            data_gaps = final_state["data_gaps"]

            if not evidence or data_gaps:
                outcome = AgentOutcome.PARTIAL

            overall_assessment = _build_assessment_summary(evidence, data_gaps)

            # Derive sources_queried from evidence that arrived + data_gaps that
            # mention a source name. This is honest: if EU ETS was skipped because
            # the company has no registered installations, it won't appear here.
            sources_with_evidence = {ev.source.value for ev in evidence}
            sources_with_gaps = {gap.split(":")[0].strip() for gap in data_gaps}
            sources_queried = sorted(sources_with_evidence | sources_with_gaps)

            result = VerificationResult(
                claim_id=input.claim.id,
                trace_id=input.claim.trace_id,
                evidence=evidence,
                overall_assessment=overall_assessment,
                data_gaps=data_gaps,
                sources_queried=sources_queried,
            )

        completed_at = datetime.now(UTC)
        duration_ms = int((time.monotonic() - start_mono) * 1000)

        trace = AgentTrace(
            trace_id=input.claim.trace_id,
            claim_id=input.claim.id,
            agent=AgentName.VERIFICATION,
            outcome=outcome,
            started_at=started_at,
            completed_at=completed_at,
            duration_ms=duration_ms,
            input_schema="agents.verification_agent.VerificationInput",
            output_schema="models.evidence.VerificationResult",
            metadata={
                "evidence_count": len(result.evidence) if result else 0,
                "data_gap_count": len(result.data_gaps) if result else 0,
                "sources_queried": self._sources_queried,
            },
        )

        assert result is not None
        return result, trace


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _build_assessment_summary(
    evidence: list[Evidence],
    data_gaps: list[str],
) -> str:
    """Construct a plain-text summary of the aggregated verification evidence.

    Produces a concise, structured summary suitable for inclusion in the
    Judge Agent's context. The summary describes the counts of supporting,
    contradicting, and inconclusive evidence records, and explicitly lists
    any data gaps so the Judge Agent can reflect on missing coverage.

    Args:
        evidence: All evidence records gathered during verification.
        data_gaps: Descriptions of sources that failed or returned no data.

    Returns:
        A plain-text assessment summary string.
    """
    if not evidence and not data_gaps:
        return "No evidence was gathered and no data sources were queried."

    supporting = [e for e in evidence if e.supports_claim is True]
    contradicting = [e for e in evidence if e.supports_claim is False]
    inconclusive = [e for e in evidence if e.supports_claim is None]

    lines: list[str] = [
        f"Verification retrieved {len(evidence)} evidence record(s) from "
        f"{len({e.source for e in evidence})} source(s).",
        f"  Supporting the claim:    {len(supporting)}",
        f"  Contradicting the claim: {len(contradicting)}",
        f"  Inconclusive:            {len(inconclusive)}",
    ]

    if contradicting:
        lines.append("Contradicting evidence summaries:")
        for e in contradicting:
            lines.append(f"  - [{e.source.value}] {e.summary}")

    if data_gaps:
        lines.append(f"{len(data_gaps)} data source(s) were unavailable:")
        for gap in data_gaps:
            lines.append(f"  - {gap}")

    return "\n".join(lines)
