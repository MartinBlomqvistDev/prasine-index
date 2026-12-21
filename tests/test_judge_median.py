"""Tests for version 3's judge rule: the median of several runs, scored in batches.

Covers core/judge_median.py, the run collection in scripts/judge_batch.py, the
verification sources a run can leave out, and the pipeline's stop before the
judge.
"""

from __future__ import annotations

import sys
import uuid
from pathlib import Path

import pytest

from agents.verification_agent import _ALL_NODE_NAMES, _build_verification_graph
from core.judge_median import JudgedClaim, judge_trace, median_run
from core.pipeline import Pipeline, PipelineConfig
from models.score import GreenwashingScore, verdict_for_score

sys.path.insert(0, str(Path(__file__).parent.parent / "scripts"))

import judge_batch
from test_retest import ResultRow

_CLAIM = uuid.uuid4()
_COMPANY = uuid.uuid4()
_TRACE = uuid.uuid4()


def _score(value: float) -> GreenwashingScore:
    return GreenwashingScore(
        claim_id=_CLAIM,
        company_id=_COMPANY,
        trace_id=_TRACE,
        score=value,
        verdict=verdict_for_score(value),
        reasoning=f"reasoning for {value}",
        confidence=0.7,
        judge_model_id="claude-opus-5-5",
    )


class TestMedianRun:
    def test_odd_count_takes_the_middle_score(self) -> None:
        runs = [(1, _score(30)), (2, _score(50)), (3, _score(40)), (4, _score(10)), (5, _score(45))]
        assert median_run(runs) == 3

    def test_even_count_takes_the_lower_middle(self) -> None:
        runs = [(1, _score(30)), (2, _score(50)), (3, _score(40)), (4, _score(10))]
        assert median_run(runs) == 1

    def test_tied_scores_take_the_earliest_run(self) -> None:
        # The December test-retest of H&M's claims: 16, 21, 16, 21, 21.
        runs = [(1, _score(16)), (2, _score(21)), (3, _score(16)), (4, _score(21)), (5, _score(21))]
        assert median_run(runs) == 2

    def test_too_few_runs_get_no_score(self) -> None:
        with pytest.raises(ValueError, match="at least 3"):
            median_run([(1, _score(20)), (2, _score(30))])


class TestJudgedClaim:
    def test_chosen_is_the_whole_run(self) -> None:
        judged = JudgedClaim(
            claim_id=str(_CLAIM),
            runs={1: _score(20), 2: _score(44), 3: _score(46)},
            chosen_run=2,
            judge_model="claude-opus-5-5",
            batch_ids=["msgbatch_x"],
            code_commit="abc",
        )
        assert judged.chosen.reasoning == "reasoning for 44"
        restored = JudgedClaim.model_validate_json(judged.model_dump_json())
        assert restored.chosen.score == 44

    def test_trace_records_every_run(self) -> None:
        judged = JudgedClaim(
            claim_id=str(_CLAIM),
            runs={1: _score(20), 2: _score(44), 3: _score(46)},
            chosen_run=2,
            judge_model="claude-opus-5-5",
            batch_ids=["msgbatch_x"],
            code_commit="abc",
        )
        trace = judge_trace(judged, _TRACE)
        assert trace.metadata["run_scores"] == {"1": 20, "2": 44, "3": 46}
        assert trace.metadata["chosen_run"] == 2
        assert trace.claim_id == _CLAIM


def _row(run: int, value: float | None) -> ResultRow:
    if value is None:
        return ResultRow(
            custom_id=f"{_CLAIM}-r{run}",
            claim_id=str(_CLAIM),
            run=run,
            status="failed",
            failure="errored",
        )
    return ResultRow(
        custom_id=f"{_CLAIM}-r{run}",
        claim_id=str(_CLAIM),
        run=run,
        status="succeeded",
        score=value,
        score_record=_score(value).model_dump(mode="json"),
    )


class TestCollect:
    def test_failed_runs_are_kept_apart(self) -> None:
        scored, failed = judge_batch.collect([_row(1, 30), _row(2, None), _row(3, 40)])
        assert sorted(scored[str(_CLAIM)]) == [1, 3]
        assert failed[str(_CLAIM)] == {2: "errored"}

    def test_claim_with_too_few_runs_is_reported(self) -> None:
        scored, failed = judge_batch.collect([_row(1, 30), _row(2, None), _row(3, None)])
        judged, short = judge_batch.judged_claims([str(_CLAIM)], scored, failed, ["b"], "c")
        assert judged == []
        assert short == [str(_CLAIM)]

    def test_median_of_scored_runs(self) -> None:
        rows = [_row(1, 30), _row(2, 50), _row(3, None), _row(4, 40), _row(5, 45)]
        scored, failed = judge_batch.collect(rows)
        judged, short = judge_batch.judged_claims([str(_CLAIM)], scored, failed, ["b"], "c")
        assert short == []
        assert judged[0].chosen.score == 40
        assert judged[0].failures == {3: "errored"}


class TestSkippedSources:
    def test_skipped_node_is_not_in_the_graph(self) -> None:
        graph = _build_verification_graph(anthropic_client=None, skip=frozenset({"fetch_tpi"}))  # type: ignore[arg-type]
        assert "fetch_tpi" not in graph.nodes
        assert "fetch_sbti" in graph.nodes

    def test_unknown_node_name_is_refused(self) -> None:
        with pytest.raises(ValueError, match="fetch_tpl"):
            _build_verification_graph(anthropic_client=None, skip=frozenset({"fetch_tpl"}))  # type: ignore[arg-type]

    def test_every_node_name_can_be_skipped(self) -> None:
        graph = _build_verification_graph(
            anthropic_client=None, skip=frozenset(_ALL_NODE_NAMES[:-1])
        )  # type: ignore[arg-type]
        assert _ALL_NODE_NAMES[-1] in graph.nodes


class TestStopBeforeJudge:
    def test_needs_a_folder_for_the_inputs(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.delenv("PRASINE_JUDGE_INPUTS", raising=False)
        with pytest.raises(ValueError, match="PRASINE_JUDGE_INPUTS"):
            Pipeline(config=PipelineConfig(stop_before_judge=True))
