"""The median of several judge runs, the rule version 3 scores each claim by.

Version 2 published one judge call per claim. A test-retest on 11 December
2026 found that four of eight companies changed band between repeated runs on
the same records, so version 3 scores every claim five times and keeps the run
whose score is the median. The whole run is kept, its explanation included, so
the published reasoning always argues for the published score.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from datetime import UTC, datetime

from pydantic import BaseModel, ConfigDict, Field

from models.score import GreenwashingScore
from models.trace import AgentName, AgentOutcome, AgentTrace

MIN_SCORED_RUNS = 3
"""A claim with fewer scored runs than this gets no score."""


class JudgedClaim(BaseModel):
    """Every scored run of one claim and the run chosen as its score.

    Attributes:
        claim_id: The claim.
        runs: The scored runs, by run number.
        failures: Run numbers that returned no score, with the reason.
        chosen_run: The run whose score is the median.
        judge_model: The model that scored the runs.
        batch_ids: The Message Batches the runs came from.
        code_commit: The commit whose judge request was sent.
    """

    model_config = ConfigDict(frozen=True)

    claim_id: str
    runs: dict[int, GreenwashingScore]
    failures: dict[int, str] = Field(default_factory=dict)
    chosen_run: int
    judge_model: str
    batch_ids: list[str]
    code_commit: str

    @property
    def chosen(self) -> GreenwashingScore:
        """The score of the chosen run."""
        return self.runs[self.chosen_run]


def median_run(scored: Sequence[tuple[int, GreenwashingScore]]) -> int:
    """Return the run whose score is the median.

    With an even number of runs the lower of the two middle runs is taken, the
    reading less unfavourable to the company. Among runs with the same score
    the earliest run is taken, so the choice never depends on order of arrival.

    Args:
        scored: Pairs of run number and score.

    Returns:
        The chosen run number.

    Raises:
        ValueError: If fewer than :py:data:`MIN_SCORED_RUNS` runs were scored.
    """
    if len(scored) < MIN_SCORED_RUNS:
        raise ValueError(f"{len(scored)} scored runs; at least {MIN_SCORED_RUNS} are needed")
    ordered = sorted(scored, key=lambda pair: (pair[1].score, pair[0]))
    return ordered[(len(ordered) - 1) // 2][0]


def judge_trace(judged: JudgedClaim, trace_id: uuid.UUID) -> AgentTrace:
    """Return the judge step's trace for a claim scored in batches.

    Args:
        judged: The claim's runs and the chosen run.
        trace_id: The claim's trace id.

    Returns:
        A trace that records every run's score and which run was chosen.
    """
    now = datetime.now(UTC)
    chosen = judged.chosen
    return AgentTrace(
        trace_id=trace_id,
        claim_id=chosen.claim_id,
        agent=AgentName.JUDGE,
        outcome=AgentOutcome.SUCCESS,
        started_at=now,
        completed_at=now,
        input_schema="agents.judge_agent.JudgeInput",
        output_schema="models.score.GreenwashingScore",
        llm_model_id=judged.judge_model,
        metadata={
            "score": chosen.score,
            "verdict": chosen.verdict.value,
            "confidence": chosen.confidence,
            "rule": f"median of {len(judged.runs)} runs",
            "run_scores": {str(run): s.score for run, s in sorted(judged.runs.items())},
            "chosen_run": judged.chosen_run,
            "batch_ids": judged.batch_ids,
        },
    )
