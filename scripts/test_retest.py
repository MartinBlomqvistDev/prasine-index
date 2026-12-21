"""Test-retest of the judge: score each published claim's saved input again, several times.

The published scores of version 2 came from single judge calls. This script
sends the saved judge input of every published claim to the judge N times
(default 5) through the Message Batches API, at half the price of single
calls, and reports how stable each claim's score and band is, and how stable
each company's band is when its claims are aggregated with the published rule
(core/aggregate.py).

Nothing is sent without --submit. Without it every command prints what it
would send and stops. Martin starts paid runs himself. With it, the script
refuses while agents/, core/, models/, ingest/ or this script differ from
HEAD, because a run records HEAD as the code that built its requests.

    # Which saved input produced each published score (reads files only)
    python scripts/test_retest.py manifest

    # Does the judge request built at HEAD differ from the one built at a commit?
    python scripts/test_retest.py compare-prompt fb80d86

    # Pilot: K requests spread across companies, then the measured cost
    python scripts/test_retest.py run --label tr1 --pilot 10 --submit

    # Full run: the stability rule is written to disk before the batch is sent
    python scripts/test_retest.py run --label tr1 --runs 5 \\
        --stability-rule max-one-off --max-usd 25 --submit

    # Collect a batch submitted earlier, or analyse saved results again
    python scripts/test_retest.py run --label tr1 --resume msgbatch_... --submit
    python scripts/test_retest.py analyze --label tr1

Outputs go to logs/test_retest/<label>/ (logs/ is gitignored).
"""

from __future__ import annotations

import argparse
import csv
import difflib
import hashlib
import inspect
import io
import json
import re
import subprocess
import sys
import tarfile
import tempfile
import time
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Sequence
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any, Literal, Protocol, cast

sys.path.insert(0, str(Path(__file__).parent.parent))

import anthropic
from pydantic import BaseModel, ConfigDict, Field

from agents.judge_agent import (
    JudgeAgent,
    JudgeInput,
    judge_request_params,
    verdict_from_response,
)
from core.aggregate import aggregate_claim_scores
from core.pipeline import PipelineConfig, PipelineResult
from core.retry import ExtractionError, LLMError
from models.score import (
    GreenwashingScore,
    ScoreVerdict,
    finding_label,
    verdict_for_score,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
REPORTS_DIR = REPO_ROOT / "docs" / "reports"
OUTPUT_ROOT = REPO_ROOT / "logs" / "test_retest"

# The four folders that hold the judge inputs of the published scores: the run of
# 6 November 2026 (run5), the Ryanair run later that day (run5b), the two claims
# scored again on corrected records on 12 November (rescore1112) and the IKEA run
# of 12 to 13 November (ikea1113).
RUN_FOLDERS: tuple[str, ...] = ("run5", "run5b", "rescore1112", "ikea1113")

# The judge as the pipeline runs it: the model PipelineConfig names and the
# JudgeAgent's own output limit, read from the code rather than copied.
JUDGE_MODEL: str = PipelineConfig.model_fields["judge_model"].default
JUDGE_MAX_TOKENS: int = inspect.signature(JudgeAgent.__init__).parameters["max_tokens"].default

DEFAULT_RUNS = 5


class Prices(BaseModel):
    """List prices in USD per million tokens, before the batch discount."""

    model_config = ConfigDict(frozen=True)

    input: float
    output: float
    cache_read: float
    cache_write_5m: float
    cache_write_1h: float


# The repo has no price table, so these come from the claude-api skill bundled
# with Claude Code 2.1.341, read on 2026-12-10: shared/models.md gives
# claude-opus-5-5 at $4 input, $20 output and $0.20 for cache reads;
# shared/prompt-caching.md, "Economics", prices cache writes at 1.25 times the
# input price for the five-minute lifetime and 2 times for one hour;
# shared/cost-optimization.md, section 2.5, says the Batches API costs 50% of
# every token in the request, cache reads and writes included.
# claude-opus-5-6 has the same prices, by the pricing page of the Claude API
# documentation read on 2026-12-21.
PRICES: dict[str, Prices] = {
    "claude-opus-5-6": Prices(
        input=4.0, output=20.0, cache_read=0.20, cache_write_5m=5.0, cache_write_1h=8.0
    ),
    "claude-opus-5-5": Prices(
        input=4.0, output=20.0, cache_read=0.20, cache_write_5m=5.0, cache_write_1h=8.0
    ),
}
BATCH_DISCOUNT = 0.5

STABILITY_RULES: dict[str, tuple[int, str]] = {
    "max-one-off": (
        1,
        "at most 1 of the N runs of a claim falls in a band other than its modal band",
    ),
    "no-change": (0, "every run of a claim falls in the same band"),
}

_LABEL = re.compile(r"^[A-Za-z0-9_-]{1,40}$")


# ---------------------------------------------------------------------------
# Contracts
# ---------------------------------------------------------------------------


class ManifestEntry(BaseModel):
    """One published claim, tied to the saved judge input that produced its score.

    Attributes:
        claim_id: The claim's id, as in the saved input.
        company_slug: The report slug, as in docs/reports/<slug>.md.
        company_name: The company as the published report names it.
        claim_number: The claim's number in the published report.
        trace_id: The trace id the published claim report shows.
        published_score: The published score.
        published_band: The band of the published score.
        counted_in_company: False for a claim the published report lists but
            leaves out of the company score.
        judged_on: The date of the judge call that produced the published score.
        input_path: The saved judge input.
        run_folder: The folder of judge_inputs the input is in.
        run_code_commit: The code commit the company's published manifest names,
            when the score is from that run; None for a claim scored again later.
        verified_by: How the input was tied to the published score.
    """

    model_config = ConfigDict(frozen=True)

    claim_id: str
    company_slug: str
    company_name: str
    claim_number: int
    trace_id: str
    published_score: float
    published_band: ScoreVerdict
    counted_in_company: bool = True
    judged_on: date
    input_path: str
    run_folder: str
    run_code_commit: str | None = None
    verified_by: str


class UnmatchedClaim(BaseModel):
    """A published claim that could not be tied to exactly one saved input."""

    model_config = ConfigDict(frozen=True)

    company_slug: str
    claim_number: int
    reason: str
    candidates: list[str] = Field(default_factory=list)


class PublishedCompany(BaseModel):
    """The company-level result as published."""

    model_config = ConfigDict(frozen=True)

    slug: str
    name: str
    score: float
    finding: str
    table_claims: int


class Manifest(BaseModel):
    """Every published claim and the saved input that produced its score."""

    built_at: datetime
    inputs_root: str
    entries: list[ManifestEntry]
    unmatched: list[UnmatchedClaim]
    companies: list[PublishedCompany]


class ResultRow(BaseModel):
    """One batch result, parsed with the judge's own code.

    A failed or unparseable result is kept with the reason; it is never dropped.

    Attributes:
        custom_id: The request's custom_id.
        claim_id: The claim the request scored.
        run: The run number of the request.
        status: Whether the result was parsed into a score.
        failure: Why the result failed, for a failed row.
        score: The score after the judge's caps.
        score_low: The low end of the judge's range.
        score_high: The high end of the judge's range.
        confidence: The judge's confidence.
        band: The band of the score.
        claim_is_pledge: Whether the judge read the claim as a pledge.
        served_model: The model that answered; None when no message came back.
        stop_reason: The message's stop reason.
        input_tokens: Uncached input tokens billed.
        output_tokens: Output tokens billed, thinking included.
        cache_read_input_tokens: Input tokens read from the cache.
        cache_write_5m_input_tokens: Input tokens written to the five-minute cache.
        cache_write_1h_input_tokens: Input tokens written to the one-hour cache.
        cost_usd: The call's cost at batch prices.
        score_record: The full GreenwashingScore, as JSON.
    """

    custom_id: str
    claim_id: str
    run: int
    status: Literal["succeeded", "failed"]
    failure: str | None = None
    score: float | None = None
    score_low: float | None = None
    score_high: float | None = None
    confidence: float | None = None
    band: ScoreVerdict | None = None
    claim_is_pledge: bool | None = None
    served_model: str | None = None
    stop_reason: str | None = None
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_input_tokens: int = 0
    cache_write_5m_input_tokens: int = 0
    cache_write_1h_input_tokens: int = 0
    cost_usd: float = 0.0
    score_record: dict[str, Any] | None = None


class BatchesAPI(Protocol):
    """The part of ``client.messages.batches`` this script uses."""

    def create(self, *, requests: Iterable[Any]) -> Any:
        """Create a batch."""
        ...

    def retrieve(self, message_batch_id: str) -> Any:
        """Return the batch's status."""
        ...

    def results(self, message_batch_id: str) -> Iterable[Any]:
        """Return the batch's results, one per request."""
        ...


# ---------------------------------------------------------------------------
# Manifest: which saved input produced each published score
# ---------------------------------------------------------------------------

_HEADER = re.compile(r"^## (.+): Company Assessment \((\d+) claims\)", re.MULTILINE)
_OVERALL = re.compile(r"^\*\*Overall Score: (\d+)/100\*\*", re.MULTILINE)
_FINDING = re.compile(r"^\*\*Finding:\*\* (.+?)\s*$", re.MULTILINE)
_TABLE_ROW = re.compile(r"^\| (\d+) \| (\d+)/100 \| ([^|]+?) \| (.+) \|\s*$", re.MULTILINE)
_CLAIM_SCORE = re.compile(r"\| Score: (\d+)/100")
_TRACE = re.compile(r"Trace ID: ([0-9a-f-]{36})")
_ASSESSED = re.compile(r"\*Assessed: (\d{4}-\d{2}-\d{2})")


def _normal(text: str) -> str:
    """Collapse whitespace, so that a quotation and its source compare equal."""
    return " ".join(text.split())


# A published claim text matches a saved input when the two are this similar. The
# published reports carry typography corrections ("relat- ed" became "related",
# straight quotes became curly ones), so exact equality is too strict; the claims
# of one company are far apart (below 0.5 in the published set), so a match must
# also stand clear of every other claim of the run.
_SAME_CLAIM = 0.95
_OTHER_CLAIM = 0.8


def _similarity(a: str, b: str) -> float:
    """Return how alike two texts are, from 0 to 1."""
    return difflib.SequenceMatcher(None, a, b, autojunk=False).ratio()


def _claim_quote(report: str) -> str:
    """Return the claim text quoted under "### The Claim" in a claim report."""
    lines = report.splitlines()
    start = lines.index("### The Claim") + 1
    quoted = []
    for line in lines[start:]:
        if not line.startswith(">"):
            break
        quoted.append(line[1:].strip())
    text = _normal(" ".join(quoted))
    return text[1:-1] if text.startswith('"') and text.endswith('"') else text


class _SavedInput(BaseModel):
    """A saved judge input in one of the run folders, with the fields used to match it."""

    folder: str
    path: Path
    claim_id: str
    trace_id: str
    raw_text: str


class _RecordedScore(BaseModel):
    """A score a re-run saved next to its inputs, with the claim and time it was scored."""

    folder: str
    path: Path
    claim_id: str
    score: float
    scored_at: datetime


def _scan_inputs(inputs_root: Path) -> tuple[list[_SavedInput], list[_RecordedScore]]:
    """Read every saved judge input, and every saved score of a re-run, in the run folders."""
    inputs: list[_SavedInput] = []
    recorded: list[_RecordedScore] = []
    for folder in RUN_FOLDERS:
        for path in sorted((inputs_root / folder).glob("*.json")):
            data = json.loads(path.read_text(encoding="utf-8"))
            if "claim" in data and "verification" in data:
                inputs.append(
                    _SavedInput(
                        folder=folder,
                        path=path,
                        claim_id=data["claim"]["id"],
                        trace_id=data["claim"]["trace_id"],
                        raw_text=data["claim"]["raw_text"],
                    )
                )
            elif isinstance(data.get("score"), dict) and "claim_id" in data["score"]:
                score = data["score"]
                recorded.append(
                    _RecordedScore(
                        folder=folder,
                        path=path,
                        claim_id=score["claim_id"],
                        score=score["score"],
                        scored_at=score["scored_at"],
                    )
                )
    return inputs, recorded


def _company_slugs(reports_dir: Path) -> list[str]:
    """Return the slugs of the published company reports."""
    return sorted(
        path.stem
        for path in reports_dir.glob("*.md")
        if path.name != "LICENSE.md" and not path.stem.rsplit("-", 1)[-1].isdigit()
    )


def build_manifest(inputs_root: Path, reports_dir: Path | None = None) -> Manifest:
    """Tie each published claim to exactly one saved judge input and its published score.

    The published score is the company report's table (or, for a claim the report
    leaves out of its table, the claim report confirmed by the company report's
    note). A claim report gives the trace id and the claim text, which select the
    saved inputs. Where several saved inputs hold the same claim, the one that
    produced the published score is taken: a re-run's own saved score must equal
    the published score, and an input of the original run must have the score its
    claim report shows. Anything that does not resolve to one input is listed as
    unmatched.

    Args:
        inputs_root: The judge_inputs folder that holds RUN_FOLDERS.
        reports_dir: The published reports; docs/reports by default.

    Returns:
        The manifest. Nothing is written.
    """
    reports_dir = reports_dir or REPORTS_DIR
    inputs, recorded = _scan_inputs(inputs_root)
    entries: list[ManifestEntry] = []
    unmatched: list[UnmatchedClaim] = []
    companies: list[PublishedCompany] = []

    for slug in _company_slugs(reports_dir):
        company_report = (reports_dir / f"{slug}.md").read_text(encoding="utf-8")
        header = _HEADER.search(company_report)
        overall = _OVERALL.search(company_report)
        finding = _FINDING.search(company_report)
        if header is None or overall is None or finding is None:
            raise ValueError(f"{slug}.md: no company header, overall score or finding")
        rows = {int(m[1]): (float(m[2]), m[3], m[4]) for m in _TABLE_ROW.finditer(company_report)}
        companies.append(
            PublishedCompany(
                slug=slug,
                name=header[1],
                score=float(overall[1]),
                finding=finding[1],
                table_claims=len(rows),
            )
        )
        manifest_path = reports_dir / f"{slug}-manifest.json"
        commit = (
            json.loads(manifest_path.read_text(encoding="utf-8")).get("code_commit")
            if manifest_path.exists()
            else None
        )

        numbers = sorted(
            int(path.stem.rsplit("-", 1)[1]) for path in reports_dir.glob(f"{slug}-[0-9]*.md")
        )
        for number in sorted(set(numbers) | set(rows)):
            claim_path = reports_dir / f"{slug}-{number}.md"
            if not claim_path.exists():
                unmatched.append(
                    UnmatchedClaim(
                        company_slug=slug,
                        claim_number=number,
                        reason=f"no claim report {claim_path.name}",
                    )
                )
                continue
            claim_report = claim_path.read_text(encoding="utf-8")
            trace = _TRACE.search(claim_report)
            report_score = _CLAIM_SCORE.search(claim_report)
            assessed = _ASSESSED.search(claim_report)
            if trace is None or report_score is None or assessed is None:
                raise ValueError(f"{claim_path.name}: no trace id, score or assessment date")
            text = _claim_quote(claim_report)

            if number in rows:
                published, label, table_text = rows[number]
                counted = True
                shown = _normal(table_text).rstrip("\u2026").strip()
                if _similarity(shown, text[: len(shown)]) < _SAME_CLAIM:
                    unmatched.append(
                        UnmatchedClaim(
                            company_slug=slug,
                            claim_number=number,
                            reason=(
                                f"row {number} of {slug}.md quotes another claim than {claim_path.name}"
                            ),
                        )
                    )
                    continue
                if label != finding_label(verdict_for_score(published)):
                    raise ValueError(
                        f"{slug}.md row {number}: finding {label!r} does not fit score"
                    )
            else:
                # A claim the company report leaves out of its table must be named in
                # the report, with the score its claim report shows.
                published = float(report_score[1])
                counted = False
                quoted = any(
                    len(sentence) >= 40 and sentence in _normal(company_report)
                    for sentence in re.split(r"(?<=[.!?])\s+", text)
                )
                if not (quoted and f"came to {published:.0f}" in company_report):
                    unmatched.append(
                        UnmatchedClaim(
                            company_slug=slug,
                            claim_number=number,
                            reason=(
                                f"{claim_path.name} is not in the table of {slug}.md and the "
                                "report does not quote it with its score"
                            ),
                        )
                    )
                    continue

            same_trace = [saved for saved in inputs if saved.trace_id == trace[1]]
            alike = {saved.path: _similarity(_normal(saved.raw_text), text) for saved in same_trace}
            candidates = [saved for saved in same_trace if alike[saved.path] >= _SAME_CLAIM]
            names = [f"{c.folder}/{c.path.name}" for c in candidates]
            if not candidates:
                unmatched.append(
                    UnmatchedClaim(
                        company_slug=slug,
                        claim_number=number,
                        reason=f"no saved input with trace {trace[1]} and this claim text",
                    )
                )
                continue
            claim_ids = {c.claim_id for c in candidates}
            near_others = [
                f"{s.folder}/{s.path.name}"
                for s in same_trace
                if s.claim_id not in claim_ids and alike[s.path] >= _OTHER_CLAIM
            ]
            if len(claim_ids) > 1 or near_others:
                unmatched.append(
                    UnmatchedClaim(
                        company_slug=slug,
                        claim_number=number,
                        reason="more than one claim of the run is close to this claim text",
                        candidates=names + near_others,
                    )
                )
                continue
            match = min(alike[c.path] for c in candidates)

            verified: list[tuple[_SavedInput, date, str, str | None]] = []
            for saved in candidates:
                own = [
                    r for r in recorded if r.folder == saved.folder and r.claim_id == saved.claim_id
                ]
                if own:
                    hits = [r for r in own if r.score == published]
                    if hits:
                        verified.append(
                            (
                                saved,
                                hits[0].scored_at.date(),
                                f"{saved.folder}/{hits[0].path.name} records score "
                                f"{hits[0].score:.0f} for this input",
                                None,
                            )
                        )
                elif float(report_score[1]) == published:
                    verified.append(
                        (
                            saved,
                            date.fromisoformat(assessed[1]),
                            f"{claim_path.name} shows score {published:.0f}, assessed {assessed[1]}",
                            commit,
                        )
                    )
            if len(verified) != 1:
                unmatched.append(
                    UnmatchedClaim(
                        company_slug=slug,
                        claim_number=number,
                        reason=(
                            f"{len(verified)} of {len(candidates)} saved inputs are tied to the "
                            f"published score {published:.0f}"
                        ),
                        candidates=names,
                    )
                )
                continue
            saved, judged_on, how, run_commit = verified[0]
            if match < 1.0:
                how += (
                    f"; the published claim text differs from the saved one only in "
                    f"typography ({match:.1%} alike)"
                )
            if len(candidates) > 1:
                others = ", ".join(n for n in names if n != f"{saved.folder}/{saved.path.name}")
                how += f"; not {others}, which did not produce the published score"
            entries.append(
                ManifestEntry(
                    claim_id=saved.claim_id,
                    company_slug=slug,
                    company_name=header[1],
                    claim_number=number,
                    trace_id=trace[1],
                    published_score=published,
                    published_band=verdict_for_score(published),
                    counted_in_company=counted,
                    judged_on=judged_on,
                    input_path=str(saved.path),
                    run_folder=saved.folder,
                    run_code_commit=run_commit,
                    verified_by=how,
                )
            )

    return Manifest(
        built_at=datetime.now(UTC),
        inputs_root=str(inputs_root),
        entries=entries,
        unmatched=unmatched,
        companies=companies,
    )


def manifest_summary(manifest: Manifest) -> str:
    """Describe the manifest's counts, per company and per run folder."""
    per_company = Counter(e.company_slug for e in manifest.entries)
    per_folder = Counter(e.run_folder for e in manifest.entries)
    lines = [
        f"{len(manifest.entries)} claims matched across {len(per_company)} companies; "
        f"{len(manifest.unmatched)} unmatched.",
        "Per company: " + ", ".join(f"{s} {n}" for s, n in sorted(per_company.items())),
        "Per run folder: " + ", ".join(f"{f} {n}" for f, n in sorted(per_folder.items())),
    ]
    left_out = [e for e in manifest.entries if not e.counted_in_company]
    for entry in left_out:
        lines.append(
            f"Left out of the company score as published: {entry.company_slug} claim "
            f"{entry.claim_number} (published {entry.published_score:.0f})."
        )
    for entry in manifest.entries:
        if "; not " in entry.verified_by:
            lines.append(
                f"Several runs hold {entry.company_slug} claim {entry.claim_number}: "
                f"{entry.verified_by}."
            )
    for miss in manifest.unmatched:
        lines.append(
            f"UNMATCHED {miss.company_slug} claim {miss.claim_number}: {miss.reason}"
            + (f" ({', '.join(miss.candidates)})" if miss.candidates else "")
        )
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Requests
# ---------------------------------------------------------------------------


def load_input(entry: ManifestEntry) -> JudgeInput:
    """Load a manifest entry's saved judge input."""
    return JudgeInput.model_validate_json(Path(entry.input_path).read_text(encoding="utf-8"))


def custom_id(claim_id: str, run: int) -> str:
    """Return the batch custom_id for one run of one claim."""
    return f"{claim_id}-r{run}"


def parse_custom_id(value: str) -> tuple[str, int]:
    """Return the claim id and run number a custom_id was built from."""
    claim_id, run = value.rsplit("-r", 1)
    return claim_id, int(run)


def batch_request(
    judge_input: JudgeInput,
    claim_id: str,
    run: int,
    system_prompt: str | None = None,
    model: str = JUDGE_MODEL,
    max_tokens: int = JUDGE_MAX_TOKENS,
) -> dict[str, Any]:
    """Return one Message Batches request: the live judge's request for this claim.

    The params are exactly what the live judge sends to ``messages.create``
    (agents.judge_agent.judge_request_params), except the server-side refusal
    fallback, which the live judge adds as ``extra_body`` and ``extra_headers``:
    the Batches API does not accept ``fallbacks``. A refusal therefore comes
    back as a failed result here instead of being answered by another model.

    Args:
        judge_input: The saved judge input.
        claim_id: The claim's id, for the custom_id.
        run: The run number, for the custom_id.
        system_prompt: A judge system prompt to use instead of HEAD's, already
            checked by :py:func:`check_prompt_from_commit`.
        model: The judge model.
        max_tokens: The output limit.

    Returns:
        A dict with ``custom_id`` and ``params``.
    """
    params = judge_request_params(judge_input, model, max_tokens)
    if system_prompt is not None:
        params["system"] = [{**params["system"][0], "text": system_prompt}]
    return {"custom_id": custom_id(claim_id, run), "params": params}


def system_prompt_sha(request: dict[str, Any]) -> str:
    """Return a short hash of a request's system prompt text, to tie a pilot to a full run."""
    text = request["params"]["system"][0]["text"]
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def select_pilot(entries: Sequence[ManifestEntry], k: int) -> list[ManifestEntry]:
    """Return k claims spread across companies and across claim positions.

    The companies are taken in turn, in slug order. Each company's claims are
    ordered by claim number and rotated by the company's place in that order,
    so the first company starts at its first claim, the second at its second,
    and so on: the pilot does not hold only the first claim of each company,
    and the same manifest always gives the same pilot.
    """
    by_company: dict[str, list[ManifestEntry]] = defaultdict(list)
    for entry in sorted(entries, key=lambda e: (e.company_slug, e.claim_number)):
        by_company[entry.company_slug].append(entry)
    rotated = []
    for index, slug in enumerate(sorted(by_company)):
        claims = by_company[slug]
        shift = index % len(claims)
        rotated.append(claims[shift:] + claims[:shift])
    chosen: list[ManifestEntry] = []
    depth = 0
    while len(chosen) < k and any(depth < len(v) for v in rotated):
        for claims in rotated:
            if depth < len(claims) and len(chosen) < k:
                chosen.append(claims[depth])
        depth += 1
    return chosen


# ---------------------------------------------------------------------------
# The judge request at another commit
# ---------------------------------------------------------------------------

_RENDERER = """
import json, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from agents import judge_agent as j
pairs = json.loads(Path(sys.argv[2]).read_text(encoding="utf-8"))
out = {"system": j._SYSTEM_PROMPT, "tool": j._JUDGE_TOOL, "messages": {}}
for claim_id, path in pairs:
    judge_input = j.JudgeInput.model_validate_json(Path(path).read_text(encoding="utf-8"))
    out["messages"][claim_id] = j._build_judge_prompt(judge_input)
Path(sys.argv[3]).write_text(json.dumps(out), encoding="utf-8")
"""


def _strip_cache_markers(tool: dict[str, Any]) -> dict[str, Any]:
    """Drop cache markers, which change billing but not what the model reads."""
    return {k: v for k, v in tool.items() if k != "cache_control"}


def render_at_commit(commit: str, entries: Sequence[ManifestEntry]) -> dict[str, Any]:
    """Render the judge's system prompt, tool and user messages with the code of a commit.

    The commit's agents/, core/, models/ and ingest/ are extracted to a temporary
    folder with ``git archive`` and run in a separate interpreter, so the code at
    HEAD is not touched. Nothing is sent to the API.

    Before bfee559, the five-year window on enforcement findings compared calendar
    years with today's date; rendering in December 2026 gives the same result as
    rendering in November 2026, the year of every published run.

    Args:
        commit: A commit the repository knows.
        entries: The claims whose user messages to render.

    Returns:
        ``{"system": str, "tool": dict, "messages": {claim_id: str}}``.
    """
    archive = subprocess.run(
        ["git", "archive", "--format=tar", commit, "agents", "core", "models", "ingest"],
        cwd=REPO_ROOT,
        capture_output=True,
        check=True,
    ).stdout
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp) / "tree"
        with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
            tar.extractall(root, filter="data")
        pairs = Path(tmp) / "inputs.json"
        pairs.write_text(json.dumps([[e.claim_id, e.input_path] for e in entries]), "utf-8")
        renderer = Path(tmp) / "render.py"
        renderer.write_text(_RENDERER, encoding="utf-8")
        out = Path(tmp) / "out.json"
        subprocess.run(
            [sys.executable, "-I", str(renderer), str(root), str(pairs), str(out)],
            cwd=tmp,
            capture_output=True,
            check=True,
        )
        rendered: dict[str, Any] = json.loads(out.read_text(encoding="utf-8"))
    return rendered


def render_at_head(entries: Sequence[ManifestEntry]) -> dict[str, Any]:
    """Render the judge's system prompt, tool and user messages with the code at HEAD."""
    messages: dict[str, str] = {}
    system = tool = None
    for entry in entries:
        params = judge_request_params(load_input(entry), JUDGE_MODEL, JUDGE_MAX_TOKENS)
        system = params["system"][0]["text"]
        tool = params["tools"][0]
        messages[entry.claim_id] = params["messages"][0]["content"]
    return {"system": system, "tool": tool, "messages": messages}


class PromptCheck(BaseModel):
    """How the judge request built at a commit differs from the one built at HEAD.

    Attributes:
        commit: The commit compared with HEAD.
        system_identical: Whether the two system prompts are the same text.
        system_diff: A unified diff of the system prompts, empty when identical.
        tool_identical: Whether the tool definitions match, cache markers aside.
        messages_identical: How many user messages render the same at both.
        messages_differing: A diff of each user message that differs, by claim id.
        other_system_prompt: The system prompt at the commit.
    """

    commit: str
    system_identical: bool
    system_diff: list[str]
    tool_identical: bool
    messages_identical: int
    messages_differing: dict[str, list[str]]
    other_system_prompt: str

    @property
    def rest_identical(self) -> bool:
        """Whether everything but the system prompt renders identically."""
        return self.tool_identical and not self.messages_differing


def compare_rendered(commit: str, other: dict[str, Any], head: dict[str, Any]) -> PromptCheck:
    """Compare two renderings of the judge request, part by part."""

    def diff(a: str, b: str) -> list[str]:
        return list(
            difflib.unified_diff(a.splitlines(), b.splitlines(), commit, "HEAD", lineterm="", n=0)
        )

    differing = {
        claim_id: diff(other["messages"][claim_id], text)
        for claim_id, text in head["messages"].items()
        if other["messages"].get(claim_id) != text
    }
    return PromptCheck(
        commit=commit,
        system_identical=other["system"] == head["system"],
        system_diff=diff(other["system"], head["system"]),
        tool_identical=_strip_cache_markers(other["tool"]) == _strip_cache_markers(head["tool"]),
        messages_identical=len(head["messages"]) - len(differing),
        messages_differing=differing,
        other_system_prompt=other["system"],
    )


def check_prompt_from_commit(commit: str, entries: Sequence[ManifestEntry]) -> PromptCheck:
    """Render the judge request at a commit and at HEAD, for these claims, and compare."""
    return compare_rendered(commit, render_at_commit(commit, entries), render_at_head(entries))


def prompt_check_report(check: PromptCheck, entries: Sequence[ManifestEntry]) -> str:
    """Describe a prompt check in plain text."""
    names = {e.claim_id: f"{e.company_slug} claim {e.claim_number}" for e in entries}
    lines = [
        f"Judge request at {check.commit} against HEAD, for {len(entries)} claims.",
        f"System prompt: {'identical' if check.system_identical else 'differs'}.",
        *check.system_diff,
        "Tool definition (cache markers aside): "
        + ("identical." if check.tool_identical else "differs."),
        f"User messages: {check.messages_identical} identical, "
        f"{len(check.messages_differing)} differ.",
    ]
    for claim_id, lines_diff in check.messages_differing.items():
        lines.append(f"  {names.get(claim_id, claim_id)} ({claim_id}):")
        lines.extend(f"    {line}" for line in lines_diff if not line.startswith(("---", "+++")))
    lines.append(
        "The system prompt of this commit can replace HEAD's for these claims."
        if check.rest_identical
        else "The rest of the request differs, so this commit's system prompt cannot be used "
        "with HEAD's request: the run would mix two versions of the judge."
    )
    return "\n".join(lines)


def check_against_published(
    entries: Sequence[ManifestEntry], system_prompt: str | None = None
) -> dict[str, Any]:
    """Count the claims whose request here differs from the one behind the published score.

    Each claim is checked against the code commit its published manifest names
    (``run_code_commit``) with :py:func:`check_prompt_from_commit`. A claim
    scored again later names no commit and is counted as not checked, as is a
    claim whose commit cannot be rendered. Nothing is sent to the API.

    Args:
        entries: The claims of the run.
        system_prompt: The system prompt the run sends instead of HEAD's, if any.

    Returns:
        The counts, and per commit the claims checked and how many differ.
    """
    by_commit: dict[str, list[ManifestEntry]] = defaultdict(list)
    no_commit = 0
    for entry in entries:
        if entry.run_code_commit is None:
            no_commit += 1
        else:
            by_commit[entry.run_code_commit].append(entry)
    per_commit: dict[str, dict[str, Any]] = {}
    for commit, group in sorted(by_commit.items()):
        try:
            check = check_prompt_from_commit(commit, group)
        except subprocess.CalledProcessError:
            per_commit[commit] = {"claims": len(group), "rendered": False, "differ": None}
            continue
        system_same = (
            check.other_system_prompt == system_prompt
            if system_prompt is not None
            else check.system_identical
        )
        differ = sum(
            not system_same or not check.tool_identical or e.claim_id in check.messages_differing
            for e in group
        )
        per_commit[commit] = {
            "claims": len(group),
            "rendered": True,
            "differ": differ,
            "system_prompt_differs": not system_same,
            "tool_differs": not check.tool_identical,
            "user_messages_differ": len(check.messages_differing),
        }
    checked = sum(c["claims"] for c in per_commit.values() if c["rendered"])
    return {
        "claims": len(entries),
        "checked": checked,
        "differ": sum(c["differ"] for c in per_commit.values() if c["rendered"]),
        "no_commit": no_commit,
        "not_rendered": sum(c["claims"] for c in per_commit.values() if not c["rendered"]),
        "by_commit": per_commit,
    }


# ---------------------------------------------------------------------------
# Results
# ---------------------------------------------------------------------------


def call_cost(usage: anthropic.types.Usage, model: str = JUDGE_MODEL) -> tuple[float, int, int]:
    """Return the batch cost of one call in USD, and its 5-minute and 1-hour cache writes.

    When the response gives no split of its cache writes by lifetime, they are
    counted at the one-hour price, the lifetime the judge's request asks for.
    """
    prices = PRICES[model]
    written = usage.cache_creation_input_tokens or 0
    if usage.cache_creation is not None:
        write_5m = usage.cache_creation.ephemeral_5m_input_tokens
        write_1h = usage.cache_creation.ephemeral_1h_input_tokens
    else:
        write_5m, write_1h = 0, written
    full = (
        usage.input_tokens * prices.input
        + usage.output_tokens * prices.output
        + (usage.cache_read_input_tokens or 0) * prices.cache_read
        + write_5m * prices.cache_write_5m
        + write_1h * prices.cache_write_1h
    ) / 1_000_000
    return full * BATCH_DISCOUNT, write_5m, write_1h


def parse_result(
    raw: dict[str, Any],
    judge_input: JudgeInput,
    model: str = JUDGE_MODEL,
    max_tokens: int = JUDGE_MAX_TOKENS,
) -> ResultRow:
    """Parse one raw batch result with the judge's own reading and band rules.

    Args:
        raw: One result as returned by the Batches API, as JSON.
        judge_input: The saved input the request was built from.
        model: The model the request was sent to.
        max_tokens: The output limit the request set.

    Returns:
        A succeeded row with the score, or a failed row with the reason.
    """
    claim_id, run = parse_custom_id(raw["custom_id"])
    row: dict[str, Any] = {"custom_id": raw["custom_id"], "claim_id": claim_id, "run": run}
    result = raw.get("result") or {}
    kind = result.get("type")
    if kind != "succeeded":
        error = (result.get("error") or {}).get("error") or {}
        detail = f": {error.get('type')}: {error.get('message')}" if error else ""
        return ResultRow(**row, status="failed", failure=f"{kind}{detail}")

    message = anthropic.types.Message.model_validate(result["message"])
    cost, write_5m, write_1h = call_cost(message.usage, model)
    row |= {
        "served_model": message.model,
        "stop_reason": message.stop_reason,
        "input_tokens": message.usage.input_tokens,
        "output_tokens": message.usage.output_tokens,
        "cache_read_input_tokens": message.usage.cache_read_input_tokens or 0,
        "cache_write_5m_input_tokens": write_5m,
        "cache_write_1h_input_tokens": write_1h,
        "cost_usd": cost,
    }
    try:
        verdict = verdict_from_response(message, model, max_tokens)
    except LLMError as exc:
        return ResultRow(**row, status="failed", failure=exc.message)
    if verdict is None:
        # The live judge asks once more when the model answers in text; a batch
        # request is sent once, so this counts as a failed result.
        return ResultRow(
            **row, status="failed", failure="answered without calling the verdict tool"
        )
    # The judge's own band rules and caps. The client is never used here.
    agent = JudgeAgent(client=cast("anthropic.AsyncAnthropic", None), model_id=model)
    try:
        score = agent._build_score(verdict, judge_input)
    except ExtractionError as exc:
        return ResultRow(**row, status="failed", failure=f"unparseable: {exc.message}")
    return ResultRow(
        **row,
        status="succeeded",
        score=score.score,
        score_low=score.score_low,
        score_high=score.score_high,
        confidence=score.confidence,
        band=score.verdict,
        claim_is_pledge=score.claim_is_pledge,
        score_record=score.model_dump(mode="json"),
    )


def parse_results(
    raw_results: Sequence[dict[str, Any]],
    requested: Sequence[str],
    inputs: dict[str, JudgeInput],
) -> list[ResultRow]:
    """Parse every result, and add a failed row for each request with no result."""
    rows = [parse_result(raw, inputs[parse_custom_id(raw["custom_id"])[0]]) for raw in raw_results]
    seen = {row.custom_id for row in rows}
    for cid in requested:
        if cid not in seen:
            claim_id, run = parse_custom_id(cid)
            rows.append(
                ResultRow(
                    custom_id=cid,
                    claim_id=claim_id,
                    run=run,
                    status="failed",
                    failure="no result in the batch for this request",
                )
            )
    return sorted(rows, key=lambda r: (r.claim_id, r.run))


# ---------------------------------------------------------------------------
# Analysis
# ---------------------------------------------------------------------------


class ClaimStability(BaseModel):
    """How one claim's runs compare.

    Attributes:
        entry: The claim, as the manifest holds it.
        scores: The score of each run in order, None for a failed run.
        spread: The highest score minus the lowest; None when every run failed.
        modal_band: The most frequent band; of two equally frequent, the lower.
        modal_share: The share of successful runs in the modal band.
        bands: How many bands the successful runs fall in.
        failures: How many runs failed.
        rule: Whether the claim meets the stability rule, cannot be decided
            because of failed runs, or was run without a rule.
    """

    entry: ManifestEntry
    scores: list[float | None]
    spread: float | None
    modal_band: ScoreVerdict | None
    modal_share: float | None
    bands: int
    failures: int
    rule: Literal["met", "not met", "incomplete", "no rule"]


class CompanyRun(BaseModel):
    """A company's aggregate in one run, or why it could not be computed.

    Attributes:
        run: The run number.
        score: The company score from core/aggregate.py; None when not computed.
        band: The band of the company score; None when not computed.
        missing: The numbers of the counted claims that failed in this run.
    """

    run: int
    score: float | None
    band: ScoreVerdict | None
    missing: list[int] = Field(default_factory=list)


_BAND_ORDER = list(ScoreVerdict)


def claim_stability(
    entry: ManifestEntry, rows: Sequence[ResultRow], runs: int, rule: str | None
) -> ClaimStability:
    """Summarise one claim's runs: spread, modal band, share in it, and the stability rule."""
    by_run = {row.run: row for row in rows}
    scores = [
        by_run[r].score if r in by_run and by_run[r].status == "succeeded" else None
        for r in range(1, runs + 1)
    ]
    done = [s for s in scores if s is not None]
    failures = runs - len(done)
    if not done:
        return ClaimStability(
            entry=entry,
            scores=scores,
            spread=None,
            modal_band=None,
            modal_share=None,
            bands=0,
            failures=failures,
            rule="incomplete" if rule else "no rule",
        )
    counts = Counter(verdict_for_score(s) for s in done)
    # The most frequent band; of two equally frequent, the lower one.
    modal = max(counts, key=lambda band: (counts[band], -_BAND_ORDER.index(band)))
    outside = len(done) - counts[modal]
    verdict: Literal["met", "not met", "incomplete", "no rule"] = "no rule"
    if rule is not None:
        allowed = STABILITY_RULES[rule][0]
        if outside > allowed:
            verdict = "not met"
        elif outside + failures <= allowed:
            verdict = "met"
        else:
            verdict = "incomplete"
    return ClaimStability(
        entry=entry,
        scores=scores,
        spread=max(done) - min(done),
        modal_band=modal,
        modal_share=counts[modal] / len(done),
        bands=len(counts),
        failures=failures,
        rule=verdict,
    )


def company_runs(
    entries: Sequence[ManifestEntry],
    rows: Sequence[ResultRow],
    inputs: dict[str, JudgeInput],
    runs: int,
) -> dict[str, list[CompanyRun]]:
    """Aggregate each company's claims in each run with core.aggregate, as published.

    Claims the published report leaves out of the company score are left out
    here too. A run in which any counted claim failed has no company score; the
    claims that failed are named.
    """
    by_key = {(row.claim_id, row.run): row for row in rows}
    out: dict[str, list[CompanyRun]] = {}
    slugs = sorted({e.company_slug for e in entries})
    for slug in slugs:
        counted = [e for e in entries if e.company_slug == slug and e.counted_in_company]
        per_run: list[CompanyRun] = []
        for run in range(1, runs + 1):
            results: list[PipelineResult] = []
            missing: list[int] = []
            for entry in counted:
                row = by_key.get((entry.claim_id, run))
                if row is None or row.status != "succeeded" or row.score_record is None:
                    missing.append(entry.claim_number)
                    continue
                judge_input = inputs[entry.claim_id]
                results.append(
                    PipelineResult(
                        claim=judge_input.claim,
                        score=GreenwashingScore.model_validate(row.score_record),
                        report_markdown="",
                        evidence=judge_input.verification.evidence,
                        assessed_on=judge_input.verification.verified_at.date(),
                    )
                )
            if missing or not results:
                per_run.append(CompanyRun(run=run, score=None, band=None, missing=missing))
                continue
            company = aggregate_claim_scores(
                counted[0].company_name, inputs[counted[0].claim_id].context.company.id, results
            )
            per_run.append(CompanyRun(run=run, score=company.score, band=company.verdict))
        out[slug] = per_run
    return out


def _fmt(value: float | None) -> str:
    """Format a score for a table: the whole number, or "failed" for a failed run."""
    return "failed" if value is None else f"{value:.0f}"


def _published_comparison(counts: dict[str, Any] | None) -> list[str]:
    """Describe how the requests of the run compare with those behind the published scores."""
    if counts is None:
        return [
            "This run did not check its requests against the ones that produced the published "
            "scores. The published column is not a run of this judge.",
            "",
        ]
    text = (
        f"The request sent here differs from the one that produced the published score for "
        f"{counts['differ']} of {counts['claims']} claims, checked against the code commit "
        f"each published report names ({counts['checked']} claims checked"
    )
    if counts["no_commit"]:
        text += f"; {counts['no_commit']} scored again later name no commit and are not checked"
    if counts["not_rendered"]:
        text += f"; {counts['not_rendered']} name a commit that could not be rendered"
    text += "). The published column is not a run of this judge."
    return [text, ""]


def write_outputs(
    out_dir: Path,
    manifest: Manifest,
    rows: Sequence[ResultRow],
    runs: int,
    rule: dict[str, Any] | None,
    batch: dict[str, Any],
    inputs: dict[str, JudgeInput],
) -> str:
    """Write the parsed rows, the claim-by-run CSV and the markdown summary.

    Returns:
        The markdown summary.
    """
    requested = {parse_custom_id(cid)[0] for cid in batch["custom_ids"]}
    entries = [e for e in manifest.entries if e.claim_id in requested]
    by_claim: dict[str, list[ResultRow]] = defaultdict(list)
    for row in rows:
        by_claim[row.claim_id].append(row)
    rule_name = rule["rule"] if rule else None
    claims = [
        claim_stability(e, by_claim[e.claim_id], runs, rule_name)
        for e in sorted(entries, key=lambda e: (e.company_slug, e.claim_number))
    ]

    with (out_dir / "rows.jsonl").open("w", encoding="utf-8") as fh:
        for row in rows:
            fh.write(row.model_dump_json() + "\n")
    with (out_dir / "scores.csv").open("w", encoding="utf-8", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(
            [
                "company",
                "claim_number",
                "claim_id",
                "published_score",
                "published_band",
                "published_judged_on",
                *(f"run_{r}" for r in range(1, runs + 1)),
            ]
        )
        for c in claims:
            writer.writerow(
                [
                    c.entry.company_slug,
                    c.entry.claim_number,
                    c.entry.claim_id,
                    f"{c.entry.published_score:.0f}",
                    finding_label(c.entry.published_band),
                    c.entry.judged_on.isoformat(),
                    *(_fmt(s) for s in c.scores),
                ]
            )

    succeeded = [r for r in rows if r.status == "succeeded"]
    failed = [r for r in rows if r.status == "failed"]
    one_band = [c for c in claims if c.bands == 1 and c.failures == 0]
    crossing = [c for c in claims if c.bands > 1]
    widest = max(
        (c for c in claims if c.spread is not None), key=lambda c: c.spread or 0.0, default=None
    )
    cost = sum(r.cost_usd for r in rows)

    companies = company_runs(entries, rows, inputs, runs) if not batch.get("pilot") else {}
    published = {c.slug: c for c in manifest.companies}
    dates = sorted({e.judged_on.isoformat() for e in entries})

    md: list[str] = [f"# Judge test-retest: {out_dir.name}", ""]
    md += [
        f"Batch {batch['batch_id']}, submitted {batch['submitted_at']}. Model {batch['model']}, "
        f"effort high, output limit {batch['max_tokens']} tokens. {runs} run(s) of each of "
        f"{len(entries)} claims.",
        "",
        f"Judge system prompt: {batch['system_prompt_source']} "
        f"(sha256 {batch['system_prompt_sha']}). The rest of each request is built by the "
        f"code at {batch['head_commit']}.",
        "",
    ]
    if rule:
        md += [
            f"Stability rule, written to disk at {rule['fixed_at']} before the batch was "
            f"sent: {rule['rule']}, {rule['description']}.",
            "",
        ]
    elif batch.get("pilot"):
        md += ["No stability rule: this is a pilot.", ""]
    else:
        md += [
            "No stability rule was found on disk for this full run (stability_rule.json), "
            "so no claim is tallied against one.",
            "",
        ]
    md += [
        "## Totals",
        "",
        f"- Requests: {len(rows)}. Succeeded and parsed: {len(succeeded)}. "
        f"Failed or unparseable: {len(failed)}, listed below.",
        f"- Claims with every run in one band: {len(one_band)} of {len(claims)}.",
        f"- Claims whose runs cross a band boundary: {len(crossing)} of {len(claims)}.",
    ]
    if widest is not None:
        md.append(
            f"- Largest spread: {widest.spread:.0f} points, {widest.entry.company_name} "
            f"claim {widest.entry.claim_number}."
        )
    if rule:
        tally = Counter(c.rule for c in claims)
        md.append(
            f"- Stability rule met: {tally['met']} claims; not met: {tally['not met']}; "
            f"not decidable because of failed runs: {tally['incomplete']}."
        )
    if companies:
        steady = [
            s
            for s, cr in companies.items()
            if all(r.band is not None for r in cr) and len({r.band for r in cr}) == 1
        ]
        md.append(
            f"- Companies with the same band in every run: {len(steady)} of {len(companies)}."
        )
    md += [f"- Measured cost of these calls at batch prices: {cost:.2f} USD.", ""]

    md += [
        "## Claims",
        "",
        "The published score is the one shown on the site, from the judge as it was on "
        f"the date given ({', '.join(dates)}). It is for reference: this run sends each "
        "claim's saved input to the judge as described above.",
        "",
        *_published_comparison(batch.get("request_vs_published")),
    ]
    md += [
        "| Company | # | Scores by run | Spread | Modal band | Share in modal band | Rule | Published (judge of date) |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for c in claims:
        md.append(
            f"| {c.entry.company_name} | {c.entry.claim_number}"
            f"{'' if c.entry.counted_in_company else ' (not counted)'} | "
            f"{', '.join(_fmt(s) for s in c.scores)} | "
            f"{'' if c.spread is None else f'{c.spread:.0f}'} | "
            f"{'' if c.modal_band is None else finding_label(c.modal_band)} | "
            f"{'' if c.modal_share is None else f'{c.modal_share:.0%}'} | {c.rule} | "
            f"{c.entry.published_score:.0f}, {finding_label(c.entry.published_band)} "
            f"({c.entry.judged_on.isoformat()}) |"
        )
    md.append("")

    if companies:
        md += [
            "## Companies",
            "",
            "Each run's company score is computed from that run's claim scores with "
            "core/aggregate.py, the rule the published scores use. Claims the published "
            "report leaves out of the company score are left out here too.",
            "",
            "| Company | Band by run (score) | Same band in every run | Published |",
            "|---|---|---|---|",
        ]
        for slug, per_run in companies.items():
            cells = [
                f"{finding_label(r.band)} ({r.score:.0f})"
                if r.band is not None and r.score is not None
                else f"not computed: claim(s) {', '.join(map(str, r.missing))} failed"
                for r in per_run
            ]
            complete = all(r.band is not None for r in per_run)
            same = (
                "yes"
                if complete and len({r.band for r in per_run}) == 1
                else (
                    "no"
                    if len({r.band for r in per_run if r.band is not None}) > 1
                    else "undecided"
                )
            )
            pub = published[slug]
            md.append(
                f"| {pub.name} | {'; '.join(cells)} | {same} | {pub.score:.0f}, {pub.finding} |"
            )
        md.append("")

    md += ["## Failed or unparseable results", ""]
    if failed:
        names = {e.claim_id: f"{e.company_name} claim {e.claim_number}" for e in entries}
        md += [f"- {names.get(r.claim_id, r.claim_id)}, run {r.run}: {r.failure}" for r in failed]
    else:
        md.append("None.")
    md += [
        "",
        "## Notes",
        "",
        "- A batch request is sent once. The live judge sends a request again when the "
        "model answers without the verdict tool, and lets another model answer a refused "
        "request (server-side fallback, which the Batches API does not accept). Both "
        "count as failed results here.",
        "- Each result is read and capped by the judge's own code at "
        f"{batch['head_commit']} (agents/judge_agent.py), the same code that reads a "
        "live answer.",
        "",
    ]
    summary = "\n".join(md)
    (out_dir / "summary.md").write_text(summary, encoding="utf-8")
    return summary


# ---------------------------------------------------------------------------
# Batches
# ---------------------------------------------------------------------------


def _now() -> str:
    """Return the current UTC time as an ISO 8601 string, to the second."""
    return datetime.now(UTC).isoformat(timespec="seconds")


def _head_commit() -> str:
    """Return the full sha of HEAD, the code a run records as its provenance."""
    return subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=REPO_ROOT, capture_output=True, text=True, check=True
    ).stdout.strip()


# The paths whose code builds, reads or scores a request. A run records HEAD as
# its code, so none of them may differ from HEAD when a batch is sent.
PROVENANCE_PATHS: tuple[str, ...] = ("agents", "core", "models", "ingest", "scripts/test_retest.py")


def _dirty_paths() -> list[str]:
    """Return the lines git status prints for changed or untracked provenance paths."""
    out = subprocess.run(
        ["git", "status", "--porcelain", "--", *PROVENANCE_PATHS],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    return [line for line in out.splitlines() if line.strip()]


def submit_batch(
    batches: BatchesAPI, requests: Sequence[dict[str, Any]], out_dir: Path, meta: dict[str, Any]
) -> dict[str, Any]:
    """Create the batch and save its id at once, before anything else can fail.

    Returns:
        The batch record written to batch.json.
    """
    created = batches.create(requests=requests)
    record = {
        "batch_id": created.id,
        "submitted_at": _now(),
        "custom_ids": [r["custom_id"] for r in requests],
        **meta,
    }
    (out_dir / "batch.json").write_text(json.dumps(record, indent=2), encoding="utf-8")
    print(f"Submitted batch {created.id}; saved to {out_dir / 'batch.json'}")
    return record


def wait_for_batch(
    batches: BatchesAPI,
    batch_id: str,
    poll_seconds: float,
    sleep: Callable[[float], None] = time.sleep,
) -> None:
    """Poll until the batch has ended, printing its counts."""
    while True:
        status = batches.retrieve(batch_id)
        counts = status.request_counts
        print(
            f"{_now()} {batch_id}: {status.processing_status}; processing {counts.processing}, "
            f"succeeded {counts.succeeded}, errored {counts.errored}, "
            f"canceled {counts.canceled}, expired {counts.expired}"
        )
        if status.processing_status == "ended":
            return
        sleep(poll_seconds)


def fetch_results(batches: BatchesAPI, batch_id: str, out_dir: Path) -> list[dict[str, Any]]:
    """Download every result and write it, unparsed, to raw_results.jsonl."""
    raw = [result.model_dump(mode="json") for result in batches.results(batch_id)]
    with (out_dir / "raw_results.jsonl").open("w", encoding="utf-8") as fh:
        for item in raw:
            fh.write(json.dumps(item) + "\n")
    return raw


def pilot_cost(rows: Sequence[ResultRow], batch: dict[str, Any]) -> dict[str, Any]:
    """Measure what the pilot's calls cost, and bound what a call of a full run can cost.

    The no-cache-read figures count every prompt token a call read from the
    cache as a one-hour cache write instead: a full run whose calls miss the
    cache costs this much. A budget is checked against the pilot's most
    expensive call priced that way, not its mean. The theoretical maximum
    prices the pilot's largest prompt, with no cache read, and an answer that
    uses every token of ``max_tokens``.
    """
    billed = [r for r in rows if r.served_model is not None]
    prices = PRICES[batch["model"]]
    total = sum(r.cost_usd for r in billed)

    def no_reads(r: ResultRow) -> float:
        return (
            r.cost_usd
            + r.cache_read_input_tokens
            * (prices.cache_write_1h - prices.cache_read)
            / 1_000_000
            * BATCH_DISCOUNT
        )

    def prompt_no_reads(r: ResultRow) -> float:
        return no_reads(r) - r.output_tokens * prices.output / 1_000_000 * BATCH_DISCOUNT

    full_output = batch["max_tokens"] * prices.output / 1_000_000 * BATCH_DISCOUNT
    return {
        "batch_id": batch["batch_id"],
        "model": batch["model"],
        "system_prompt_sha": batch["system_prompt_sha"],
        "max_tokens": batch["max_tokens"],
        "requests": len(rows),
        "billed_calls": len(billed),
        "failed": sum(r.status == "failed" for r in rows),
        "total_cost_usd": total,
        "mean_cost_usd": total / len(billed) if billed else None,
        "mean_cost_no_cache_reads_usd": (
            sum(no_reads(r) for r in billed) / len(billed) if billed else None
        ),
        "max_cost_no_cache_reads_usd": max((no_reads(r) for r in billed), default=None),
        "theoretical_max_cost_usd": (
            max(prompt_no_reads(r) for r in billed) + full_output if billed else None
        ),
        "tokens": {
            key: sum(getattr(r, key) for r in billed)
            for key in (
                "input_tokens",
                "output_tokens",
                "cache_read_input_tokens",
                "cache_write_5m_input_tokens",
                "cache_write_1h_input_tokens",
            )
        },
    }


def projected_cost(pilot: dict[str, Any], calls: int) -> tuple[float, float, float]:
    """Project a run of this many calls from a pilot's cost.json.

    Returns:
        The mean measured cost, the budget bound (the pilot's most expensive call
        with no cache read) and the theoretical maximum (every call using
        ``max_tokens`` of output), each times the number of calls.
    """
    return (
        pilot["mean_cost_usd"] * calls,
        pilot["max_cost_no_cache_reads_usd"] * calls,
        pilot["theoretical_max_cost_usd"] * calls,
    )


# ---------------------------------------------------------------------------
# Commands
# ---------------------------------------------------------------------------


def _default_inputs_root() -> Path:
    """Return logs/judge_inputs of the main checkout, which a worktree does not have."""
    common = subprocess.run(
        ["git", "rev-parse", "--path-format=absolute", "--git-common-dir"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    return Path(common).parent / "logs" / "judge_inputs"


def _load_manifest(inputs_root: Path) -> Manifest:
    """Build the manifest, and stop if any published claim matches no single saved input."""
    manifest = build_manifest(inputs_root)
    if manifest.unmatched:
        raise SystemExit(
            "Some published claims match no single saved input; fix this first:\n"
            + manifest_summary(manifest)
        )
    return manifest


def cmd_manifest(args: argparse.Namespace) -> None:
    """Build the manifest, print its counts and write it."""
    manifest = build_manifest(args.inputs_root)
    print(manifest_summary(manifest))
    out = args.out or OUTPUT_ROOT / "manifest.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(manifest.model_dump_json(indent=2), encoding="utf-8")
    print(f"Wrote {out}")


def cmd_compare_prompt(args: argparse.Namespace) -> None:
    """Compare the judge request built at a commit with the one built at HEAD."""
    manifest = _load_manifest(args.inputs_root)
    check = check_prompt_from_commit(args.commit, manifest.entries)
    report = prompt_check_report(check, manifest.entries)
    print(report)
    out = OUTPUT_ROOT / "prompt_checks" / f"{args.commit}.txt"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(report + "\n", encoding="utf-8")
    print(f"Wrote {out}")


def run(
    args: argparse.Namespace,
    batches_factory: Callable[[], BatchesAPI] | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> int:
    """Plan, submit or collect a pilot or a full run.

    Args:
        args: The parsed ``run`` arguments.
        batches_factory: Returns the Batches API to use; called only with --submit.
            Defaults to the Anthropic client, after loading .env.
        sleep: Waits between polls.

    Returns:
        The process exit status.
    """
    if not _LABEL.match(args.label):
        print("--label may hold letters, digits, - and _ only.")
        return 2
    out_dir = OUTPUT_ROOT / args.label / ("pilot" if args.pilot else "")
    manifest = _load_manifest(args.inputs_root)
    full = not args.pilot
    runs = args.runs if full else 1

    entries = manifest.entries if full else select_pilot(manifest.entries, args.pilot)
    inputs = {e.claim_id: load_input(e) for e in manifest.entries}

    head = _head_commit()
    system_prompt: str | None = None
    source = f"the code at HEAD ({head})"
    if args.system_prompt_from:
        check = check_prompt_from_commit(args.system_prompt_from, manifest.entries)
        print(prompt_check_report(check, manifest.entries))
        if not check.rest_identical:
            return 2
        system_prompt = check.other_system_prompt
        source = f"taken from commit {args.system_prompt_from}"

    requests = [
        batch_request(inputs[e.claim_id], e.claim_id, index, system_prompt)
        for e in entries
        for index in range(1, runs + 1)
    ]
    meta: dict[str, Any] = {
        "pilot": not full,
        "runs": runs,
        "model": JUDGE_MODEL,
        "max_tokens": JUDGE_MAX_TOKENS,
        "system_prompt_source": source,
        "system_prompt_sha": system_prompt_sha(requests[0]),
        "head_commit": head,
        # A batch is sent only when the provenance paths match HEAD (checked below).
        "dirty": False,
    }

    rule_path = out_dir / "stability_rule.json"
    pilot_path = OUTPUT_ROOT / args.label / "pilot" / "cost.json"
    if full and not args.resume:
        if args.stability_rule is None:
            print("A full run needs --stability-rule, fixed before any result exists.")
            return 2
        if args.max_usd is None or not pilot_path.exists():
            print(f"A full run needs --max-usd and a saved pilot ({pilot_path}).")
            return 2
        pilot = json.loads(pilot_path.read_text(encoding="utf-8"))
        if (pilot["model"], pilot["system_prompt_sha"]) != (
            meta["model"],
            meta["system_prompt_sha"],
        ):
            print("The saved pilot used another model or system prompt; run a new pilot.")
            return 2
        if pilot.get("mean_cost_usd") is None:
            print(
                f"Refused: the saved pilot {pilot['batch_id']} has no successful call, so "
                "there is no cost to project from; run a new pilot."
            )
            return 2
        if (
            pilot.get("max_cost_no_cache_reads_usd") is None
            or pilot.get("theoretical_max_cost_usd") is None
        ):
            print("Refused: the saved pilot records no per-call maximum; run a new pilot.")
            return 2
        measured, bound, theoretical = projected_cost(pilot, len(requests))
        print(
            f"Projected cost of {len(requests)} calls from pilot {pilot['batch_id']}: "
            f"{measured:.2f} USD at the pilot's mean; {bound:.2f} USD at its most expensive "
            "call with no cache read, the figure checked against --max-usd.\n"
            f"Theoretical maximum, every call using max_tokens={JUDGE_MAX_TOKENS} of output: "
            f"{theoretical:.2f} USD."
        )
        if bound > args.max_usd:
            print(f"Refused: {bound:.2f} USD is above --max-usd {args.max_usd:.2f}.")
            return 2

    if not args.resume:
        meta["request_vs_published"] = check_against_published(entries, system_prompt)
        counts = meta["request_vs_published"]
        print(
            f"Request against the one behind the published score: differs for "
            f"{counts['differ']} of {counts['claims']} claims ({counts['checked']} checked, "
            f"{counts['no_commit']} with no commit, {counts['not_rendered']} not rendered)."
        )

    print(
        f"{'Pilot' if args.pilot else 'Full run'}: {len(requests)} requests, {len(entries)} claims, "
        f"{runs} run(s) each; model {JUDGE_MODEL}, max_tokens {JUDGE_MAX_TOKENS}, effort high; "
        f"system prompt {source}, sha256 {meta['system_prompt_sha']}. Output: {out_dir}"
    )
    if not args.submit:
        sizes = [len(r["params"]["messages"][0]["content"]) for r in requests]
        print(
            f"User messages {min(sizes):,} to {max(sizes):,} characters. "
            f"First custom_ids: {', '.join(r['custom_id'] for r in requests[:3])}."
        )
        print("Nothing sent. Add --submit to send the batch.")
        return 0

    dirty = _dirty_paths()
    if dirty:
        print(
            "Refused: the code a run records as HEAD differs from HEAD. Commit or discard "
            "these first:\n" + "\n".join(f"  {line}" for line in dirty)
        )
        return 2

    rule: dict[str, Any] | None = None
    batch_path = out_dir / "batch.json"
    if args.resume and not batch_path.exists():
        print(
            f"Refused: {batch_path} is missing, so the requests and code of batch "
            f"{args.resume} are not known."
        )
        return 2
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "manifest.json").write_text(manifest.model_dump_json(indent=2), encoding="utf-8")
    if args.resume:
        batch = json.loads(batch_path.read_text(encoding="utf-8"))
        if batch["batch_id"] != args.resume:
            print(f"{batch_path} holds batch {batch['batch_id']}, not {args.resume}.")
            return 2
    else:
        if batch_path.exists():
            print(f"{batch_path} exists: collect that batch with --resume.")
            return 2
        if full:
            description = STABILITY_RULES[args.stability_rule][1].replace("N", str(runs))
            new_rule = {"rule": args.stability_rule, "description": description, "runs": runs}
            if rule_path.exists():
                rule = json.loads(rule_path.read_text(encoding="utf-8"))
                if {k: rule[k] for k in new_rule} != new_rule:
                    print(f"{rule_path} already fixes another rule; it is not changed.")
                    return 2
            else:
                rule = {**new_rule, "fixed_at": _now()}
                rule_path.write_text(json.dumps(rule, indent=2), encoding="utf-8")
        batches = (batches_factory or _anthropic_batches)()
        batch = submit_batch(batches, requests, out_dir, meta)
        if args.no_wait:
            print(f"Not waiting. Collect later with --resume {batch['batch_id']} --submit.")
            return 0
    if rule is None and rule_path.exists():
        rule = json.loads(rule_path.read_text(encoding="utf-8"))

    batches = (batches_factory or _anthropic_batches)()
    wait_for_batch(batches, batch["batch_id"], args.poll_seconds, sleep)
    raw = fetch_results(batches, batch["batch_id"], out_dir)
    rows = parse_results(raw, batch["custom_ids"], inputs)
    summary = write_outputs(out_dir, manifest, rows, batch["runs"], rule, batch, inputs)
    if not full:
        cost = pilot_cost(rows, batch)
        (out_dir / "cost.json").write_text(json.dumps(cost, indent=2), encoding="utf-8")
        calls = len(manifest.entries) * args.runs
        print(
            f"Pilot: {cost['billed_calls']} billed calls, {cost['failed']} failed, "
            f"{cost['total_cost_usd']:.4f} USD.\nTokens: {cost['tokens']}."
        )
        if cost["mean_cost_usd"] is None:
            print("No call of the pilot was billed, so no full run can be projected from it.")
        else:
            measured, bound, theoretical = projected_cost(cost, calls)
            print(
                f"Per call: {cost['mean_cost_usd']:.4f} USD mean, "
                f"{cost['max_cost_no_cache_reads_usd']:.4f} USD for the most expensive call "
                "with no cache read.\n"
                f"Full run of {calls} calls: {measured:.2f} USD at the mean; {bound:.2f} USD "
                "at the most expensive call with no cache read, the figure checked against "
                f"--max-usd.\nTheoretical maximum, every call using max_tokens="
                f"{cost['max_tokens']} of output: {theoretical:.2f} USD."
            )
    print(summary)
    return 0


def _anthropic_batches() -> BatchesAPI:
    """Return the Batches API of a client with the key from .env. The key is never printed."""
    from dotenv import load_dotenv

    load_dotenv(REPO_ROOT / ".env")
    load_dotenv(_default_inputs_root().parent.parent / ".env")
    return cast("BatchesAPI", anthropic.Anthropic().messages.batches)


def cmd_analyze(args: argparse.Namespace) -> None:
    """Parse saved raw results and write the summary again. Reads files only."""
    out_dir = OUTPUT_ROOT / args.label / ("pilot" if args.pilot else "")
    manifest = Manifest.model_validate_json((out_dir / "manifest.json").read_text(encoding="utf-8"))
    batch = json.loads((out_dir / "batch.json").read_text(encoding="utf-8"))
    rule_path = out_dir / "stability_rule.json"
    rule = json.loads(rule_path.read_text(encoding="utf-8")) if rule_path.exists() else None
    raw = [
        json.loads(line)
        for line in (out_dir / "raw_results.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    inputs = {e.claim_id: load_input(e) for e in manifest.entries}
    rows = parse_results(raw, batch["custom_ids"], inputs)
    print(write_outputs(out_dir, manifest, rows, batch["runs"], rule, batch, inputs))


def build_parser() -> argparse.ArgumentParser:
    """Return the command-line parser."""
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)

    def inputs_root(p: argparse.ArgumentParser) -> None:
        p.add_argument(
            "--inputs-root",
            type=Path,
            default=None,
            help="Folder holding run5, run5b, rescore1112 and ikea1113 "
            "(default: logs/judge_inputs of the main checkout)",
        )

    p_manifest = sub.add_parser("manifest", help="Tie each published claim to its saved input")
    inputs_root(p_manifest)
    p_manifest.add_argument("--out", type=Path, default=None, help="Where to write the manifest")

    p_compare = sub.add_parser("compare-prompt", help="Compare the judge request at a commit")
    inputs_root(p_compare)
    p_compare.add_argument("commit", help="A commit, such as fb80d86")

    p_run = sub.add_parser("run", help="Plan, submit or collect a pilot or a full run")
    inputs_root(p_run)
    p_run.add_argument("--label", required=True, help="Output folder name under logs/test_retest")
    p_run.add_argument("--runs", type=int, default=DEFAULT_RUNS, help="Runs per claim")
    p_run.add_argument("--pilot", type=int, default=None, metavar="K", help="Pilot of K requests")
    p_run.add_argument("--stability-rule", choices=sorted(STABILITY_RULES), default=None)
    p_run.add_argument("--max-usd", type=float, default=None, help="Budget for a full run")
    p_run.add_argument("--system-prompt-from", default=None, metavar="COMMIT")
    p_run.add_argument("--resume", default=None, metavar="BATCH_ID", help="Collect this batch")
    p_run.add_argument("--no-wait", action="store_true", help="Submit and exit")
    p_run.add_argument("--poll-seconds", type=float, default=60.0)
    p_run.add_argument(
        "--submit",
        action="store_true",
        help="Contact the API: send the batch, or with --resume collect it",
    )

    p_analyze = sub.add_parser("analyze", help="Write the summary again from saved results")
    p_analyze.add_argument("--label", required=True)
    p_analyze.add_argument("--pilot", action="store_true", help="Analyse the pilot")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Parse the arguments and run the command."""
    args = build_parser().parse_args(argv)
    if getattr(args, "inputs_root", None) is None and args.command != "analyze":
        args.inputs_root = _default_inputs_root()
    if args.command == "manifest":
        cmd_manifest(args)
    elif args.command == "compare-prompt":
        cmd_compare_prompt(args)
    elif args.command == "run":
        if args.runs < 1 or (args.pilot is not None and args.pilot < 1):
            print("--runs and --pilot must be at least 1.")
            return 2
        return run(args)
    else:
        cmd_analyze(args)
    return 0


if __name__ == "__main__":
    sys.exit(main())
