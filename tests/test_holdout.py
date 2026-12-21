"""Tests for the holdout's agreement rule and its case scoring (scripts/run_holdout.py)."""

from __future__ import annotations

import sys
import uuid
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent / "scripts"))

import run_holdout as rh

from core.judge_median import JudgedClaim
from models.score import GreenwashingScore, verdict_for_score


class TestAgreementRule:
    @pytest.mark.parametrize(
        ("outcome", "score", "expected"),
        [
            ("upheld", 41, True),
            ("upheld", 40, False),
            ("partly upheld", 55, True),
            ("not upheld", 40, True),
            ("not upheld", 41, False),
            ("not upheld", 0, True),
        ],
    )
    def test_threshold(self, outcome: str, score: float, expected: bool) -> None:
        assert rh.agrees(outcome, score) is expected

    def test_outcome_is_normalised(self) -> None:
        assert rh.outcome({"outcome": "Partly_Upheld"}) == "partly upheld"
        assert rh.outcome({"outcome": "Not  upheld"}) == "not upheld"


class TestWilson:
    def test_known_interval(self) -> None:
        low, high = rh.wilson(30, 50)
        assert round(low, 3) == 0.462
        assert round(high, 3) == 0.724

    def test_empty(self) -> None:
        assert rh.wilson(0, 0) == (0.0, 0.0)


def _judged(claim_id: uuid.UUID, score: float) -> JudgedClaim:
    def s(v: float) -> GreenwashingScore:
        return GreenwashingScore(
            claim_id=claim_id,
            company_id=uuid.uuid4(),
            trace_id=uuid.uuid4(),
            score=v,
            verdict=verdict_for_score(v),
            reasoning="r",
            confidence=0.5,
            judge_model_id="claude-opus-5-5",
        )

    return JudgedClaim(
        claim_id=str(claim_id),
        runs={1: s(score), 2: s(score), 3: s(score)},
        chosen_run=1,
        judge_model="claude-opus-5-5",
        batch_ids=["b"],
        code_commit="c",
    )


class TestCaseRows:
    def test_split_claim_takes_the_highest_part(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(rh, "INPUTS", tmp_path)
        a, b = uuid.uuid4(), uuid.uuid4()
        (tmp_path / f"{a}.judged.json").write_text(_judged(a, 30).model_dump_json())
        (tmp_path / f"{b}.judged.json").write_text(_judged(b, 52).model_dump_json())
        cases = [{"id": "X1", "company": "Co", "claim_verbatim": "c", "outcome": "upheld"}]
        mapping = {"X1": {"claim_ids": [str(a), str(b)], "failed": []}}
        row = rh.case_rows(cases, mapping)[0]
        assert row["score"] == 52
        assert row["parts"] == 2
        assert row["agrees"] is True

    def test_failures_are_named(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(rh, "INPUTS", tmp_path)
        cases = [
            {"id": "A", "company": "Co", "claim_verbatim": "c", "outcome": "upheld"},
            {"id": "B", "company": "Co", "claim_verbatim": "c", "outcome": "not upheld"},
            {"id": "C", "company": "Co", "claim_verbatim": "c", "outcome": "not upheld"},
        ]
        mapping = {
            "A": {"claim_ids": [], "failed": []},
            "B": {"claim_ids": [str(uuid.uuid4())], "failed": []},
        }
        rows = rh.case_rows(cases, mapping)
        assert [r["failure"] for r in rows] == [
            "no claim extracted",
            "fewer than three scored judge runs",
            "not prepared",
        ]
