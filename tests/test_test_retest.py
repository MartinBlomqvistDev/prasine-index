"""Tests for scripts/test_retest.py, the judge's test-retest.

No test sends anything: the Batches API is a fake that records each call, and
the reports and saved inputs are small files written to a temporary folder.
"""

from __future__ import annotations

import asyncio
import json
import subprocess
import sys
import uuid
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import anthropic
import pytest

from agents.judge_agent import JudgeAgent, JudgeInput, judge_request_params
from core.aggregate import aggregate_claim_scores
from core.pipeline import PipelineResult
from models.claim import Claim, ClaimCategory, SourceType
from models.company import Company, CompanyContext
from models.evidence import Evidence, EvidenceSource, EvidenceType, VerificationResult
from models.score import GreenwashingScore, ScoreVerdict

_ROOT = Path(__file__).parent.parent
_FIXTURES = Path(__file__).parent / "fixtures"
sys.path.insert(0, str(_ROOT / "scripts"))

import test_retest as tr  # noqa: E402

_VERIFIED_AT = datetime(2026, 11, 6, 17, 0, tzinfo=UTC)
_COMPANY = Company(name="Acme AB", country="SE", sector="Steel")
_TRACE = uuid.uuid4()
_TEXTS = {
    1: "We will reach net zero across all our operations by 2045, with a plan for every site.",
    2: "Our steel had 25 percent lower emissions per tonne in 2025 than in 2018, as verified.",
    3: "Our packaging is fully recyclable in every market where we sell our consumer products.",
}


# ---------------------------------------------------------------------------
# Fixtures: a published company with three claims and its saved inputs
# ---------------------------------------------------------------------------


def _input(number: int, summary: str = "The source document states the figure.") -> JudgeInput:
    claim = Claim(
        trace_id=_TRACE,
        company_id=_COMPANY.id,
        source_url="https://example.com/report.pdf",
        source_type=SourceType.ANNUAL_REPORT,
        raw_text=_TEXTS[number],
        claim_category=ClaimCategory.NET_ZERO_TARGET if number == 1 else ClaimCategory.OTHER,
    )
    evidence = Evidence(
        claim_id=claim.id,
        trace_id=_TRACE,
        source=EvidenceSource.SOURCE_DOCUMENT,
        evidence_type=EvidenceType.SELF_REPORTED_EMISSIONS,
        source_url="https://example.com/report.pdf",
        raw_data={},
        summary=summary,
        data_year=2025,
        supports_claim=None,
        confidence=0.7,
    )
    return JudgeInput(
        claim=claim,
        context=CompanyContext(company=_COMPANY),
        verification=VerificationResult(
            claim_id=claim.id,
            trace_id=_TRACE,
            evidence=[evidence],
            verified_at=_VERIFIED_AT,
            overall_assessment="Records gathered.",
        ),
    )


INPUTS = {n: _input(n) for n in _TEXTS}


def _claim_report(number: int, score: int) -> str:
    return (
        "## Acme AB: Claim Assessment\n"
        f"**Finding: x** | Score: {score}/100 (range: 10–60) | Confidence: 70%\n"
        f"*Assessed: 2026-11-06 | Prasine Index | Trace ID: {_TRACE}*\n\n"
        "### The Claim\n"
        f'> "{_TEXTS[number]}"\n'
        "*Source: annual report*\n"
    )


def _company_report() -> str:
    return (
        "## Acme AB: Company Assessment (2 claims)\n\n"
        "**Overall Score: 47/100** (confidence-weighted mean)  \n"
        "**Finding:** Not fully supported  \n\n"
        "| # | Score | Finding | Claim |\n"
        "|---|-------|---------|-------|\n"
        f"| 1 | 47/100 | Not fully supported | {_TEXTS[1][:40]}… |\n"
        f"| 2 | 30/100 | Not covered by public records | {_TEXTS[2][:40]}… |\n\n"
        "A third claim is left out of this table: “Our packaging is fully recyclable in "
        "every market where we sell our consumer products.” Scored as written, the claim "
        "came to 62.\n"
    )


@pytest.fixture
def published(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Write the reports and saved inputs, and point the script at them.

    Claim 2 is held twice: the original run, whose claim report shows 35, and a
    re-run on a corrected record that saved its score, 30, the published one.
    """
    reports = tmp_path / "reports"
    reports.mkdir()
    (reports / "acme-ab.md").write_text(_company_report(), encoding="utf-8")
    (reports / "acme-ab-manifest.json").write_text(json.dumps({"code_commit": "abc1234"}), "utf-8")
    for number, score in ((1, 47), (2, 35), (3, 62)):
        (reports / f"acme-ab-{number}.md").write_text(_claim_report(number, score), "utf-8")

    inputs = tmp_path / "judge_inputs"
    for folder in tr.RUN_FOLDERS:
        (inputs / folder).mkdir(parents=True)
    for judge_input in INPUTS.values():
        (inputs / "run5" / f"{judge_input.claim.id}.json").write_text(
            judge_input.model_dump_json(), encoding="utf-8"
        )
    corrected = _input(2, "The corrected record.")
    corrected = corrected.model_copy(
        update={"claim": INPUTS[2].claim, "verification": corrected.verification}
    )
    (inputs / "rescore1112" / f"acme-claim2-{INPUTS[2].claim.id}.json").write_text(
        corrected.model_dump_json(), encoding="utf-8"
    )
    (inputs / "rescore1112" / "acme-claim2-run1.json").write_text(
        json.dumps(
            {
                "score": {
                    "claim_id": str(INPUTS[2].claim.id),
                    "score": 30.0,
                    "scored_at": "2026-11-12T13:44:17Z",
                }
            }
        ),
        encoding="utf-8",
    )
    (inputs / "rescore1112" / "acme-claim2-run2.json").write_text(
        json.dumps(
            {
                "score": {
                    "claim_id": str(INPUTS[2].claim.id),
                    "score": 44.0,
                    "scored_at": "2026-11-12T13:45:17Z",
                }
            }
        ),
        encoding="utf-8",
    )

    monkeypatch.setattr(tr, "REPORTS_DIR", reports)
    monkeypatch.setattr(tr, "OUTPUT_ROOT", tmp_path / "out")
    monkeypatch.setattr(tr, "_head_commit", lambda: "head123")
    monkeypatch.setattr(tr, "_dirty_paths", lambda: [])
    monkeypatch.setattr(tr, "check_prompt_from_commit", _system_prompt_changed)
    return inputs


def _system_prompt_changed(commit: str, entries: list[tr.ManifestEntry]) -> tr.PromptCheck:
    """Stand in for a commit whose system prompt differs from HEAD's and nothing else."""
    return tr.PromptCheck(
        commit=commit,
        system_identical=False,
        system_diff=["-old", "+new"],
        tool_identical=True,
        messages_identical=len(entries),
        messages_differing={},
        other_system_prompt="old",
    )


# ---------------------------------------------------------------------------
# A fake Batches API
# ---------------------------------------------------------------------------


def _verdict(score: float, pledge: bool = False) -> dict[str, Any]:
    return {
        "score": score,
        "score_breakdown": {"SUBSTANTIATION_FAILURE": score},
        "verdict": "MISLEADING_CLAIM",
        "contradicting_evidence": [],
        "claim_is_pledge": pledge,
        "top_band_basis": "NONE",
        "reasoning": "The source document was read.",
        "confidence": 0.7,
        "score_low": max(score - 10, 0),
        "score_high": score + 5,
    }


def _message(
    content: list[dict[str, Any]],
    stop_reason: str = "tool_use",
    usage: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return {
        "id": "msg_1",
        "type": "message",
        "role": "assistant",
        "model": "claude-opus-5-5",
        "content": content,
        "stop_reason": stop_reason,
        "stop_sequence": None,
        "usage": usage
        or {
            "input_tokens": 1000,
            "output_tokens": 2000,
            "cache_read_input_tokens": 4000,
            "cache_creation_input_tokens": 0,
            "cache_creation": {"ephemeral_5m_input_tokens": 0, "ephemeral_1h_input_tokens": 0},
        },
    }


def _succeeded(cid: str, score: float, pledge: bool = False) -> dict[str, Any]:
    tool = {"type": "tool_use", "id": "toolu_1", "name": "produce_verdict"}
    return {
        "custom_id": cid,
        "result": {
            "type": "succeeded",
            "message": _message([{**tool, "input": _verdict(score, pledge)}]),
        },
    }


def _errored(cid: str) -> dict[str, Any]:
    return {
        "custom_id": cid,
        "result": {
            "type": "errored",
            "error": {"type": "error", "error": {"type": "overloaded_error", "message": "busy"}},
        },
    }


class FakeBatches:
    """Records every call; returns scripted results."""

    def __init__(
        self, results: list[dict[str, Any]] | None = None, score_all: float | None = None
    ) -> None:
        self.calls: list[str] = []
        self.created: list[dict[str, Any]] = []
        self.results_data = results or []
        # When set, every created request comes back succeeded with this score.
        self.score_all = score_all
        self.rule_existed_at_create: bool | None = None
        self.rule_path: Path | None = None

    def create(self, *, requests: Any) -> Any:
        self.calls.append("create")
        self.created = list(requests)
        if self.rule_path is not None:
            self.rule_existed_at_create = self.rule_path.exists()
        return anthropic.types.messages.MessageBatch.model_construct(id="msgbatch_test")

    def retrieve(self, message_batch_id: str) -> Any:
        self.calls.append("retrieve")
        counts = MagicMock(processing=0, succeeded=1, errored=0, canceled=0, expired=0)
        return MagicMock(processing_status="ended", request_counts=counts)

    def results(self, message_batch_id: str) -> Any:
        self.calls.append("results")
        if self.score_all is not None:
            self.results_data = [_succeeded(r["custom_id"], self.score_all) for r in self.created]
        return [
            anthropic.types.messages.MessageBatchIndividualResponse.model_validate(r)
            for r in self.results_data
        ]


def _args(inputs: Path, *argv: str) -> Any:
    args = tr.build_parser().parse_args(["run", "--label", "t", *argv])
    args.inputs_root = inputs
    return args


def _never() -> Any:
    raise AssertionError("the API was contacted without --submit")


# ---------------------------------------------------------------------------
# Request parity with the live judge
# ---------------------------------------------------------------------------


class TestRequestParity:
    """A batch request is the live judge's request, without the refusal fallback."""

    async def test_batch_params_equal_live_request(self) -> None:
        tool = {"type": "tool_use", "id": "toolu_1", "name": "produce_verdict", "input": {}}
        live = anthropic.types.Message.model_validate(_message([tool]))
        client = MagicMock()
        client.messages.create = AsyncMock(return_value=live)
        agent = JudgeAgent(client=client, model_id=tr.JUDGE_MODEL)
        await agent._call_llm(INPUTS[1])
        sent = dict(client.messages.create.call_args.kwargs)

        batch = tr.batch_request(INPUTS[1], str(INPUTS[1].claim.id), 1)

        assert sent.pop("extra_body") == {"fallbacks": "default"}
        assert sent.pop("extra_headers") == {"anthropic-beta": "server-side-fallback-2026-07-01"}
        assert batch["params"] == sent
        assert "fallbacks" not in batch["params"]
        assert batch["params"]["output_config"] == {"effort": "high"}
        assert batch["params"]["system"][0]["cache_control"] == {"type": "ephemeral", "ttl": "1h"}
        assert batch["params"]["max_tokens"] == 16000
        assert batch["params"]["model"] == "claude-opus-5-5"
        assert "thinking" not in batch["params"]

    def test_system_prompt_from_a_commit_replaces_only_its_text(self) -> None:
        head = tr.batch_request(INPUTS[1], "c", 1)
        other = tr.batch_request(INPUTS[1], "c", 1, system_prompt="Another prompt.")
        assert other["params"]["system"] == [
            {**head["params"]["system"][0], "text": "Another prompt."}
        ]
        assert {k: v for k, v in other["params"].items() if k != "system"} == {
            k: v for k, v in head["params"].items() if k != "system"
        }

    def test_live_request_equals_the_golden_request_of_45fede7(self) -> None:
        # The golden file holds the messages.create kwargs, fallback fields aside,
        # that the judge at 45fede7 (before judge_request_params) built for the
        # synthetic input next to it. The live judge must still build exactly these.
        saved = (_FIXTURES / "judge_request_input.json").read_text(encoding="utf-8")
        judge_input = JudgeInput.model_validate_json(saved)
        golden = json.loads((_FIXTURES / "judge_request_45fede7.json").read_text("utf-8"))
        tool = {"type": "tool_use", "id": "toolu_1", "name": "produce_verdict", "input": {}}
        client = MagicMock()
        client.messages.create = AsyncMock(
            return_value=anthropic.types.Message.model_validate(_message([tool]))
        )
        agent = JudgeAgent(client=client, model_id="claude-opus-5-5")
        asyncio.run(agent._call_llm(judge_input))
        sent = dict(client.messages.create.call_args.kwargs)
        sent.pop("extra_body")
        sent.pop("extra_headers")
        assert json.loads(json.dumps(sent)) == golden

    def test_refactor_renders_as_the_committed_judge(self, tmp_path: Path) -> None:
        # The code at 45fede7, the last commit before judge_request_params, run
        # from a git archive, builds the same request as the working tree.
        found = subprocess.run(
            ["git", "cat-file", "-e", "45fede7^{commit}"], capture_output=True, check=False
        )
        if found.returncode != 0:
            pytest.skip("commit 45fede7 is not in this clone; CI checks out a single commit")
        entry = tr.ManifestEntry(
            claim_id="c1",
            company_slug="acme-ab",
            company_name="Acme AB",
            claim_number=1,
            trace_id=str(_TRACE),
            published_score=47,
            published_band=ScoreVerdict.MISLEADING_CLAIM,
            judged_on=date(2026, 11, 6),
            input_path="",
            run_folder="run5",
            verified_by="test",
        )
        saved = tmp_path / "input.json"
        saved.write_text(INPUTS[1].model_dump_json(), encoding="utf-8")
        entry = entry.model_copy(update={"input_path": str(saved)})
        check = tr.check_prompt_from_commit("45fede7", [entry])
        assert check.system_identical and check.rest_identical

    def test_compare_flags_a_differing_user_message(self) -> None:
        head = {"system": "S", "tool": {"name": "t"}, "messages": {"a": "x", "b": "y"}}
        other = {
            "system": "S2",
            "tool": {"name": "t", "cache_control": {"type": "ephemeral"}},
            "messages": {"a": "x", "b": "z"},
        }
        check = tr.compare_rendered("old", other, head)
        assert not check.system_identical
        assert check.tool_identical
        assert check.messages_identical == 1
        assert list(check.messages_differing) == ["b"]
        assert not check.rest_identical


# ---------------------------------------------------------------------------
# Manifest
# ---------------------------------------------------------------------------


class TestManifest:
    def test_every_published_claim_matched_once(self, published: Path) -> None:
        manifest = tr.build_manifest(published)
        assert manifest.unmatched == []
        assert [e.claim_number for e in manifest.entries] == [1, 2, 3]
        assert [e.published_score for e in manifest.entries] == [47, 30, 62]

    def test_duplicate_runs_take_the_one_that_produced_the_published_score(
        self, published: Path
    ) -> None:
        entry = tr.build_manifest(published).entries[1]
        assert entry.run_folder == "rescore1112"
        assert entry.judged_on == date(2026, 11, 12)
        assert entry.run_code_commit is None
        assert "acme-claim2-run1.json" in entry.verified_by
        assert "not run5/" in entry.verified_by

    def test_original_run_is_verified_by_its_claim_report(self, published: Path) -> None:
        entry = tr.build_manifest(published).entries[0]
        assert entry.run_folder == "run5"
        assert entry.run_code_commit == "abc1234"
        assert entry.judged_on == date(2026, 11, 6)

    def test_claim_left_out_of_the_table_is_kept_and_marked(self, published: Path) -> None:
        entry = tr.build_manifest(published).entries[2]
        assert not entry.counted_in_company
        assert entry.published_band == ScoreVerdict.LIKELY_GREENWASHING

    def test_no_input_with_the_published_score_is_unmatched(self, published: Path) -> None:
        # Without the re-run's saved score, neither copy of claim 2 is tied to 30.
        (published / "rescore1112" / "acme-claim2-run1.json").unlink()
        manifest = tr.build_manifest(published)
        assert [(m.claim_number, len(m.candidates)) for m in manifest.unmatched] == [(2, 2)]
        assert 2 not in [e.claim_number for e in manifest.entries]

    def test_claim_text_with_corrected_typography_still_matches(self, published: Path) -> None:
        report = tr.REPORTS_DIR / "acme-ab-1.md"
        text = report.read_text(encoding="utf-8").replace("every site", "every  sit e")
        report.write_text(text, encoding="utf-8")
        entry = tr.build_manifest(published).entries[0]
        assert "typography" in entry.verified_by

    def test_pilot_spreads_across_companies(self) -> None:
        def entry(slug: str, n: int) -> tr.ManifestEntry:
            return tr.ManifestEntry(
                claim_id=f"{slug}{n}",
                company_slug=slug,
                company_name=slug,
                claim_number=n,
                trace_id="t",
                published_score=10,
                published_band=ScoreVerdict.SUBSTANTIATED_CLAIM,
                judged_on=date(2026, 11, 6),
                input_path="",
                run_folder="run5",
                verified_by="test",
            )

        entries = [entry(s, n) for s in ("a", "b", "c") for n in (1, 2, 3)]
        # Each company starts one claim further in, so the pilot holds claim 1 of
        # a, claim 2 of b and claim 3 of c before it returns to a.
        assert [e.claim_id for e in tr.select_pilot(entries, 4)] == ["a1", "b2", "c3", "a2"]
        assert tr.select_pilot(entries, 9) == tr.select_pilot(list(reversed(entries)), 9)


# ---------------------------------------------------------------------------
# The --submit guard, the budget and the stability rule
# ---------------------------------------------------------------------------


class TestSubmitGuard:
    def test_pilot_without_submit_sends_nothing(
        self, published: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        assert tr.run(_args(published, "--pilot", "2"), batches_factory=_never) == 0
        assert "Nothing sent" in capsys.readouterr().out
        assert not (tr.OUTPUT_ROOT / "t").exists()

    def test_resume_without_submit_contacts_nothing(self, published: Path) -> None:
        assert tr.run(_args(published, "--resume", "msgbatch_x"), batches_factory=_never) == 0

    def test_full_run_needs_a_stability_rule(self, published: Path) -> None:
        args = _args(published, "--max-usd", "10", "--submit")
        assert tr.run(args, batches_factory=_never) == 2

    def test_full_run_needs_a_saved_pilot(self, published: Path) -> None:
        args = _args(published, "--stability-rule", "no-change", "--max-usd", "10", "--submit")
        assert tr.run(args, batches_factory=_never) == 2
        assert not (tr.OUTPUT_ROOT / "t" / "stability_rule.json").exists()

    def _pilot(self, mean: float | None, sha: str) -> None:
        path = tr.OUTPUT_ROOT / "t" / "pilot" / "cost.json"
        path.parent.mkdir(parents=True)
        cost = {
            "batch_id": "msgbatch_pilot",
            "model": "claude-opus-5-5",
            "system_prompt_sha": sha,
            "mean_cost_usd": mean,
            "mean_cost_no_cache_reads_usd": None if mean is None else mean * 1.05,
            "max_cost_no_cache_reads_usd": None if mean is None else mean * 1.1,
            "theoretical_max_cost_usd": None if mean is None else mean * 3,
        }
        path.write_text(json.dumps(cost), encoding="utf-8")

    def _sha(self) -> str:
        return tr.system_prompt_sha(tr.batch_request(INPUTS[1], "c", 1))

    def test_budget_refuses_a_run_projected_above_it(self, published: Path) -> None:
        # The bound is the most expensive call, 3 claims x 5 runs x 1.10 = 16.50 USD,
        # though the mean projects 15.75 USD.
        self._pilot(1.0, self._sha())
        args = _args(published, "--stability-rule", "no-change", "--max-usd", "16", "--submit")
        assert tr.run(args, batches_factory=_never) == 2
        assert not (tr.OUTPUT_ROOT / "t" / "stability_rule.json").exists()

    def test_budget_prints_the_theoretical_maximum(
        self, published: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        self._pilot(1.0, self._sha())
        args = _args(published, "--stability-rule", "no-change", "--max-usd", "17")
        assert tr.run(args, batches_factory=_never) == 0
        out = capsys.readouterr().out
        assert "16.50 USD at its most expensive call" in out
        assert "Theoretical maximum, every call using max_tokens=16000 of output: 45.00" in out

    def test_pilot_without_a_successful_call_is_refused(
        self, published: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        self._pilot(None, self._sha())
        args = _args(published, "--stability-rule", "no-change", "--max-usd", "16", "--submit")
        assert tr.run(args, batches_factory=_never) == 2
        assert "has no successful call" in capsys.readouterr().out

    def test_dirty_tree_is_refused_before_anything_is_sent(
        self, published: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        monkeypatch.setattr(tr, "_dirty_paths", lambda: [" M agents/judge_agent.py"])
        assert tr.run(_args(published, "--pilot", "2", "--submit"), batches_factory=_never) == 2
        assert "agents/judge_agent.py" in capsys.readouterr().out
        assert not (tr.OUTPUT_ROOT / "t").exists()

    def test_head_commit_is_the_full_sha(self) -> None:
        sha = tr._head_commit()
        assert len(sha) == 40
        assert all(c in "0123456789abcdef" for c in sha)

    def test_pilot_submit_writes_cost_and_projection(
        self, published: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        fake = FakeBatches(score_all=30)
        args = _args(published, "--pilot", "2", "--submit")
        assert tr.run(args, batches_factory=lambda: fake, sleep=lambda _s: None) == 0
        assert fake.calls == ["create", "retrieve", "results"]
        assert len(fake.created) == 2
        pilot = tr.OUTPUT_ROOT / "t" / "pilot"
        cost = json.loads((pilot / "cost.json").read_text(encoding="utf-8"))
        # Each fake call: 1000 input, 2000 output and 4000 cache-read tokens.
        per_call = (1000 * 4 + 2000 * 20 + 4000 * 0.2) / 1_000_000 * 0.5
        no_reads = per_call + 4000 * (8 - 0.2) / 1_000_000 * 0.5
        theoretical = (1000 * 4 + 4000 * 8 + 16000 * 20) / 1_000_000 * 0.5
        assert cost["billed_calls"] == 2
        assert cost["failed"] == 0
        assert cost["total_cost_usd"] == pytest.approx(2 * per_call)
        assert cost["mean_cost_usd"] == pytest.approx(per_call)
        assert cost["max_cost_no_cache_reads_usd"] == pytest.approx(no_reads)
        assert cost["theoretical_max_cost_usd"] == pytest.approx(theoretical)
        out = capsys.readouterr().out
        # 3 claims x 5 runs = 15 calls in the full run.
        assert f"Full run of 15 calls: {per_call * 15:.2f} USD at the mean" in out
        assert f"{no_reads * 15:.2f} USD at the most expensive call" in out
        assert f"max_tokens=16000 of output: {theoretical * 15:.2f} USD" in out
        batch = json.loads((pilot / "batch.json").read_text(encoding="utf-8"))
        assert batch["pilot"] is True
        assert batch["dirty"] is False
        assert batch["head_commit"] == "head123"
        assert "No stability rule: this is a pilot." in (pilot / "summary.md").read_text("utf-8")

    def test_pilot_with_another_system_prompt_is_refused(self, published: Path) -> None:
        self._pilot(0.01, "0000")
        args = _args(published, "--stability-rule", "no-change", "--max-usd", "16", "--submit")
        assert tr.run(args, batches_factory=_never) == 2

    def test_rule_is_on_disk_before_the_batch_is_sent(self, published: Path) -> None:
        self._pilot(0.01, self._sha())
        fake = FakeBatches()
        fake.rule_path = tr.OUTPUT_ROOT / "t" / "stability_rule.json"
        args = _args(
            published, "--stability-rule", "max-one-off", "--max-usd", "1", "--submit", "--no-wait"
        )
        assert tr.run(args, batches_factory=lambda: fake) == 0
        assert fake.calls == ["create"]
        assert fake.rule_existed_at_create is True
        rule = json.loads(fake.rule_path.read_text(encoding="utf-8"))
        assert rule["rule"] == "max-one-off"
        assert "1 of the 5 runs" in rule["description"]
        assert datetime.fromisoformat(rule["fixed_at"]).tzinfo is not None
        batch = json.loads((tr.OUTPUT_ROOT / "t" / "batch.json").read_text(encoding="utf-8"))
        assert batch["batch_id"] == "msgbatch_test"
        assert batch["dirty"] is False
        # Claims 1 and 3 name commit abc1234, whose system prompt differs; claim 2
        # was scored again later and names no commit.
        assert {k: v for k, v in batch["request_vs_published"].items() if k != "by_commit"} == {
            "claims": 3,
            "checked": 2,
            "differ": 2,
            "no_commit": 1,
            "not_rendered": 0,
        }
        assert len(fake.created) == 15
        assert fake.created[0]["custom_id"].endswith("-r1")


# ---------------------------------------------------------------------------
# Costs
# ---------------------------------------------------------------------------


class TestCost:
    def test_call_cost_at_batch_prices(self) -> None:
        usage = anthropic.types.Usage.model_validate(
            {
                "input_tokens": 1000,
                "output_tokens": 2000,
                "cache_read_input_tokens": 4000,
                "cache_creation_input_tokens": 600,
                "cache_creation": {
                    "ephemeral_5m_input_tokens": 100,
                    "ephemeral_1h_input_tokens": 500,
                },
            }
        )
        cost, write_5m, write_1h = tr.call_cost(usage)
        full = (1000 * 4 + 2000 * 20 + 4000 * 0.2 + 100 * 5 + 500 * 8) / 1_000_000
        assert cost == pytest.approx(full * 0.5)
        assert (write_5m, write_1h) == (100, 500)

    def test_unsplit_cache_writes_count_at_the_one_hour_price(self) -> None:
        usage = anthropic.types.Usage.model_validate(
            {"input_tokens": 0, "output_tokens": 0, "cache_creation_input_tokens": 1_000_000}
        )
        assert tr.call_cost(usage) == (pytest.approx(4.0), 0, 1_000_000)

    def test_pilot_cost_and_projection(self) -> None:
        inputs = {str(INPUTS[1].claim.id): INPUTS[1]}
        cid = str(INPUTS[1].claim.id)
        raw = [_succeeded(f"{cid}-r1", 30), _errored(f"{cid}-r2")]
        rows = tr.parse_results(raw, [f"{cid}-r1", f"{cid}-r2"], inputs)
        batch = {
            "batch_id": "b",
            "model": "claude-opus-5-5",
            "system_prompt_sha": "s",
            "max_tokens": 16000,
        }
        cost = tr.pilot_cost(rows, batch)
        per_call = (1000 * 4 + 2000 * 20 + 4000 * 0.2) / 1_000_000 * 0.5
        assert cost["billed_calls"] == 1
        assert cost["failed"] == 1
        assert cost["mean_cost_usd"] == pytest.approx(per_call)
        no_reads = per_call + 4000 * (8 - 0.2) / 1_000_000 * 0.5
        assert cost["mean_cost_no_cache_reads_usd"] == pytest.approx(no_reads)
        assert cost["tokens"]["cache_read_input_tokens"] == 4000
        assert cost["max_cost_no_cache_reads_usd"] == pytest.approx(no_reads)
        theoretical = (1000 * 4 + 4000 * 8 + 16000 * 20) / 1_000_000 * 0.5
        assert cost["theoretical_max_cost_usd"] == pytest.approx(theoretical)
        assert tr.projected_cost(cost, 245) == (
            pytest.approx(per_call * 245),
            pytest.approx(no_reads * 245),
            pytest.approx(theoretical * 245),
        )

    def test_budget_bound_is_the_most_expensive_call(self) -> None:
        def row(n: int, cache_read: int) -> tr.ResultRow:
            return tr.ResultRow(
                custom_id=f"c-r{n}",
                claim_id="c",
                run=n,
                status="succeeded",
                served_model="claude-opus-5-5",
                input_tokens=1000,
                output_tokens=1000,
                cache_read_input_tokens=cache_read,
                cost_usd=0.0,
            )

        batch = {"batch_id": "b", "model": "claude-opus-5-5", "system_prompt_sha": "s"}
        cost = tr.pilot_cost([row(1, 0), row(2, 10_000)], {**batch, "max_tokens": 16000})
        repriced = 10_000 * (8 - 0.2) / 1_000_000 * 0.5
        assert cost["max_cost_no_cache_reads_usd"] == pytest.approx(repriced)
        assert cost["mean_cost_no_cache_reads_usd"] == pytest.approx(repriced / 2)


# ---------------------------------------------------------------------------
# Results and analysis
# ---------------------------------------------------------------------------


def _entry(manifest: tr.Manifest, number: int) -> tr.ManifestEntry:
    return next(e for e in manifest.entries if e.claim_number == number)


class TestFailedResults:
    def test_failures_are_kept_with_their_reason(self) -> None:
        cid = str(INPUTS[2].claim.id)
        text_only = {
            "custom_id": f"{cid}-r2",
            "result": {
                "type": "succeeded",
                "message": _message([{"type": "text", "text": "No tool."}], "end_turn"),
            },
        }
        truncated = {
            "custom_id": f"{cid}-r3",
            "result": {
                "type": "succeeded",
                "message": _message([{"type": "text", "text": "..."}], "max_tokens"),
            },
        }
        broken = _succeeded(f"{cid}-r4", 30)
        del broken["result"]["message"]["content"][0]["input"]["reasoning"]
        raw = [_errored(f"{cid}-r1"), text_only, truncated, broken]
        requested = [f"{cid}-r{n}" for n in range(1, 6)]
        rows = tr.parse_results(raw, requested, {cid: INPUTS[2]})
        assert [r.status for r in rows] == ["failed"] * 5
        reasons = [r.failure or "" for r in rows]
        assert reasons[0].startswith("errored: overloaded_error")
        assert "without calling the verdict tool" in reasons[1]
        assert "max_tokens" in reasons[2]
        assert reasons[3].startswith("unparseable")
        assert reasons[4] == "no result in the batch for this request"
        # A billed call that failed still counts toward the cost.
        assert rows[1].cost_usd > 0

    def test_score_goes_through_the_judges_caps(self) -> None:
        # No claim-level record contradicts claim 2, so a 75 is capped at 60.
        cid = str(INPUTS[2].claim.id)
        row = tr.parse_results([_succeeded(f"{cid}-r1", 75)], [f"{cid}-r1"], {cid: INPUTS[2]})[0]
        assert row.score == 60
        assert row.band == ScoreVerdict.MISLEADING_CLAIM


class TestAnalysis:
    def test_spread_modal_band_and_rules(self, published: Path) -> None:
        entry = _entry(tr.build_manifest(published), 1)
        cid = entry.claim_id

        def rows(*scores: float | None) -> list[tr.ResultRow]:
            return [
                tr.ResultRow(
                    custom_id=f"{cid}-r{i}",
                    claim_id=cid,
                    run=i,
                    status="failed" if s is None else "succeeded",
                    score=s,
                )
                for i, s in enumerate(scores, 1)
            ]

        stable = tr.claim_stability(entry, rows(44, 47, 50, 52, 58), 5, "no-change")
        assert (stable.spread, stable.bands, stable.rule) == (14, 1, "met")
        assert stable.modal_band == ScoreVerdict.MISLEADING_CLAIM
        assert stable.modal_share == 1.0

        one_off = rows(44, 47, 50, 62, 58)
        assert tr.claim_stability(entry, one_off, 5, "max-one-off").rule == "met"
        assert tr.claim_stability(entry, one_off, 5, "no-change").rule == "not met"
        assert tr.claim_stability(entry, one_off, 5, "max-one-off").modal_share == 0.8

        with_failure = rows(44, 47, None, 52, 58)
        assert tr.claim_stability(entry, with_failure, 5, "no-change").rule == "incomplete"
        assert tr.claim_stability(entry, with_failure, 5, "max-one-off").rule == "met"
        assert tr.claim_stability(entry, rows(44, 62, None, 70, 58), 5, "max-one-off").rule == (
            "not met"
        )

    def test_company_band_per_run_uses_core_aggregate(self, published: Path) -> None:
        manifest = tr.build_manifest(published)
        inputs = {e.claim_id: tr.load_input(e) for e in manifest.entries}
        c1, c2, c3 = (_entry(manifest, n).claim_id for n in (1, 2, 3))
        raw = [
            _succeeded(f"{c1}-r1", 47, pledge=True),
            _succeeded(f"{c2}-r1", 30),
            _succeeded(f"{c3}-r1", 90),
            _succeeded(f"{c1}-r2", 47, pledge=True),
        ]
        requested = [f"{c}-r{n}" for c in (c1, c2, c3) for n in (1, 2)]
        rows = tr.parse_results(raw, requested, inputs)
        runs = tr.company_runs(manifest.entries, rows, inputs, 2)["acme-ab"]

        by_key = {(r.claim_id, r.run): r for r in rows}
        expected = aggregate_claim_scores(
            "Acme AB",
            _COMPANY.id,
            [
                PipelineResult(
                    claim=inputs[c].claim,
                    score=GreenwashingScore.model_validate(by_key[(c, 1)].score_record),
                    report_markdown="",
                )
                for c in (c1, c2)
            ],
        )
        # Claim 3 is left out of the company score, as published, despite its 60.
        assert (runs[0].score, runs[0].band) == (expected.score, expected.verdict)
        assert runs[1].band is None
        assert runs[1].missing == [2]


class TestResume:
    def _submitted(self, published: Path) -> FakeBatches:
        manifest = tr.build_manifest(published)
        cids = [e.claim_id for e in manifest.entries]
        results = [_succeeded(f"{c}-r{n}", 30) for c in cids for n in (1, 2)]
        results[0] = _errored(results[0]["custom_id"])
        out = tr.OUTPUT_ROOT / "t"
        out.mkdir(parents=True)
        batch = {
            "batch_id": "msgbatch_test",
            "submitted_at": "2026-12-10T12:00:00+00:00",
            "custom_ids": [f"{c}-r{n}" for c in cids for n in (1, 2)],
            "pilot": False,
            "runs": 2,
            "model": "claude-opus-5-5",
            "max_tokens": 16000,
            "system_prompt_source": "the code at HEAD (head123)",
            "system_prompt_sha": "s",
            "head_commit": "head123",
        }
        (out / "batch.json").write_text(json.dumps(batch), encoding="utf-8")
        rule = {"rule": "no-change", "description": "d", "runs": 2, "fixed_at": "2026-12-10"}
        (out / "stability_rule.json").write_text(json.dumps(rule), encoding="utf-8")
        return FakeBatches(results)

    def test_resume_collects_without_creating(self, published: Path) -> None:
        fake = self._submitted(published)
        args = _args(published, "--runs", "2", "--resume", "msgbatch_test", "--submit")
        assert tr.run(args, batches_factory=lambda: fake, sleep=lambda _s: None) == 0
        assert fake.calls == ["retrieve", "results"]
        out = tr.OUTPUT_ROOT / "t"
        assert len((out / "raw_results.jsonl").read_text(encoding="utf-8").splitlines()) == 6
        summary = (out / "summary.md").read_text(encoding="utf-8")
        assert "Failed or unparseable: 1" in summary
        assert "errored: overloaded_error" in summary
        assert "not computed: claim(s) 1 failed" in summary
        csv_lines = (out / "scores.csv").read_text(encoding="utf-8").splitlines()
        assert csv_lines[0].endswith("run_1,run_2")
        assert csv_lines[1].endswith("failed,30")

    def test_resume_of_another_batch_is_refused(self, published: Path) -> None:
        fake = self._submitted(published)
        args = _args(published, "--runs", "2", "--resume", "msgbatch_other", "--submit")
        assert tr.run(args, batches_factory=lambda: fake) == 2
        assert fake.calls == []

    def test_resume_without_batch_json_is_refused(self, published: Path) -> None:
        args = _args(published, "--runs", "2", "--resume", "msgbatch_test", "--submit")
        assert tr.run(args, batches_factory=_never) == 2
        assert not (tr.OUTPUT_ROOT / "t" / "batch.json").exists()

    def test_full_run_without_a_rule_on_disk_says_so(self, published: Path) -> None:
        fake = self._submitted(published)
        (tr.OUTPUT_ROOT / "t" / "stability_rule.json").unlink()
        args = _args(published, "--runs", "2", "--resume", "msgbatch_test", "--submit")
        assert tr.run(args, batches_factory=lambda: fake, sleep=lambda _s: None) == 0
        summary = (tr.OUTPUT_ROOT / "t" / "summary.md").read_text(encoding="utf-8")
        assert "this is a pilot" not in summary
        assert "No stability rule was found on disk for this full run" in summary
        assert "Stability rule met" not in summary

    def test_summary_states_how_many_requests_differ_from_the_published(
        self, published: Path
    ) -> None:
        fake = self._submitted(published)
        batch_path = tr.OUTPUT_ROOT / "t" / "batch.json"
        batch = json.loads(batch_path.read_text(encoding="utf-8"))
        batch["request_vs_published"] = {
            "claims": 3,
            "checked": 2,
            "differ": 2,
            "no_commit": 1,
            "not_rendered": 0,
            "by_commit": {},
        }
        batch_path.write_text(json.dumps(batch), encoding="utf-8")
        args = _args(published, "--runs", "2", "--resume", "msgbatch_test", "--submit")
        assert tr.run(args, batches_factory=lambda: fake, sleep=lambda _s: None) == 0
        summary = (tr.OUTPUT_ROOT / "t" / "summary.md").read_text(encoding="utf-8")
        assert "differs from the one that produced the published score for 2 of 3 claims" in (
            summary
        )
        assert "1 scored again later name no commit" in summary
        assert "The published column is not a run of this judge." in summary

    def test_analyze_rebuilds_the_summary_offline(self, published: Path) -> None:
        fake = self._submitted(published)
        args = _args(published, "--runs", "2", "--resume", "msgbatch_test", "--submit")
        tr.run(args, batches_factory=lambda: fake, sleep=lambda _s: None)
        (tr.OUTPUT_ROOT / "t" / "summary.md").unlink()
        tr.main(["analyze", "--label", "t"])
        assert (tr.OUTPUT_ROOT / "t" / "summary.md").exists()


def test_judge_request_params_is_what_the_live_judge_builds() -> None:
    params = judge_request_params(INPUTS[3], "claude-opus-5-5", 16000)
    assert params["messages"][0]["content"].startswith("# CLAIM UNDER ASSESSMENT")
    assert params["tools"][0]["name"] == "produce_verdict"
