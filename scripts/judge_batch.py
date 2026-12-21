"""Score saved judge inputs several times through the Message Batches API and keep the median run.

The judge step of version 3. An assessment run with ``--stage prepare`` saves
each claim's judge input to a folder and stops before the judge. This script
sends every input in that folder to the judge N times (default 5) as one batch,
at half the price of single calls, sends failed runs once more, and writes one
``<claim id>.judged.json`` per claim with every run and the run whose score is
the median (core/judge_median.py). ``--stage finish`` then writes the reports.

The requests are the live judge's own (agents.judge_agent.judge_request_params),
built at the commit the run records. Nothing is sent without --submit.

    # What would be sent, and what it would cost at most
    python scripts/judge_batch.py logs/v3/ssab-ab

    # Send it
    python scripts/judge_batch.py logs/v3/ssab-ab --runs 5 --max-usd 3 --submit

    # Collect a batch submitted earlier
    python scripts/judge_batch.py logs/v3/ssab-ab --resume msgbatch_... --submit
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import defaultdict
from collections.abc import Sequence
from pathlib import Path

_SCRIPTS = Path(__file__).parent
sys.path.insert(0, str(_SCRIPTS.parent))
sys.path.insert(0, str(_SCRIPTS))

from test_retest import (  # noqa: E402
    JUDGE_MODEL,
    BatchesAPI,
    ResultRow,
    _anthropic_batches,
    _head_commit,
    batch_request,
    fetch_results,
    parse_results,
    submit_batch,
    wait_for_batch,
)

from agents.judge_agent import JudgeInput  # noqa: E402
from core.judge_median import MIN_SCORED_RUNS, JudgedClaim, median_run  # noqa: E402
from models.score import GreenwashingScore  # noqa: E402

# The most one judge call cost at batch prices in the test-retest of 11 December
# 2026 was below this; the guard multiplies it by the number of calls.
MAX_USD_PER_CALL = 0.08
DEFAULT_RUNS = 5


def load_inputs(folder: Path) -> dict[str, JudgeInput]:
    """Return the saved judge inputs in a folder, by claim id.

    Args:
        folder: The folder a ``--stage prepare`` run saved its inputs to.

    Returns:
        The inputs, keyed by claim id.
    """
    inputs: dict[str, JudgeInput] = {}
    for path in sorted(folder.glob("*.json")):
        if path.name.endswith(".judged.json"):
            continue
        judge_input = JudgeInput.model_validate_json(path.read_text(encoding="utf-8"))
        inputs[str(judge_input.claim.id)] = judge_input
    return inputs


def judged_path(folder: Path, claim_id: str) -> Path:
    """Return where a claim's runs and chosen run are written."""
    return folder / f"{claim_id}.judged.json"


def pending(folder: Path, inputs: dict[str, JudgeInput]) -> list[str]:
    """Return the claims that have no judged file yet."""
    return [cid for cid in inputs if not judged_path(folder, cid).exists()]


def collect(
    rows: Sequence[ResultRow],
) -> tuple[dict[str, dict[int, GreenwashingScore]], dict[str, dict[int, str]]]:
    """Sort parsed batch results into scored runs and failed runs, per claim.

    Args:
        rows: Parsed results, one per request.

    Returns:
        The scored runs and the failure reasons, each keyed by claim id and run.
    """
    scored: dict[str, dict[int, GreenwashingScore]] = defaultdict(dict)
    failed: dict[str, dict[int, str]] = defaultdict(dict)
    for row in rows:
        if row.status == "succeeded" and row.score_record is not None:
            scored[row.claim_id][row.run] = GreenwashingScore.model_validate(row.score_record)
        else:
            failed[row.claim_id][row.run] = row.failure or "no score"
    return scored, failed


def judged_claims(
    claim_ids: Sequence[str],
    scored: dict[str, dict[int, GreenwashingScore]],
    failed: dict[str, dict[int, str]],
    batch_ids: list[str],
    commit: str,
) -> tuple[list[JudgedClaim], list[str]]:
    """Choose each claim's median run.

    Args:
        claim_ids: The claims sent.
        scored: Scored runs by claim.
        failed: Failed runs by claim, after the retry.
        batch_ids: The batches the runs came from.
        commit: The commit the requests were built at.

    Returns:
        The judged claims, and the ids of claims with too few scored runs.
    """
    judged: list[JudgedClaim] = []
    short: list[str] = []
    for cid in claim_ids:
        runs = scored.get(cid, {})
        if len(runs) < MIN_SCORED_RUNS:
            short.append(cid)
            continue
        judged.append(
            JudgedClaim(
                claim_id=cid,
                runs=dict(sorted(runs.items())),
                failures={run: why for run, why in failed.get(cid, {}).items() if run not in runs},
                chosen_run=median_run(list(runs.items())),
                judge_model=JUDGE_MODEL,
                batch_ids=batch_ids,
                code_commit=commit,
            )
        )
    return judged, short


def _send(
    batches: BatchesAPI,
    requests: list[dict[str, object]],
    out_dir: Path,
    inputs: dict[str, JudgeInput],
    meta: dict[str, object],
    resume: str | None,
    poll_seconds: float,
) -> tuple[list[ResultRow], str]:
    """Submit (or resume) one batch, wait for it and parse every result."""
    out_dir.mkdir(parents=True, exist_ok=True)
    if resume:
        batch_id = resume
    else:
        batch_id = submit_batch(batches, requests, out_dir, meta)["batch_id"]
    wait_for_batch(batches, batch_id, poll_seconds)
    raw = fetch_results(batches, batch_id, out_dir)
    rows = parse_results(raw, [str(r["custom_id"]) for r in requests], inputs)
    return rows, batch_id


def run(
    folder: Path,
    runs: int,
    max_usd: float,
    submit: bool,
    resume: str | None = None,
    poll_seconds: float = 60.0,
    batches: BatchesAPI | None = None,
) -> int:
    """Score every pending input in the folder N times and write each claim's median run.

    Args:
        folder: The folder of saved judge inputs.
        runs: Runs per claim.
        max_usd: Refuse to send when the worst-case cost is above this.
        submit: Send the batch; without it, only print what would be sent.
        resume: The id of a batch submitted earlier, to collect instead of sending.
        poll_seconds: Seconds between status checks.
        batches: The Batches API, for tests.

    Returns:
        A process exit code.
    """
    inputs = load_inputs(folder)
    todo = pending(folder, inputs)
    calls = len(todo) * runs
    worst = calls * MAX_USD_PER_CALL
    print(f"{folder}: {len(inputs)} inputs, {len(todo)} not yet judged, {calls} calls")
    print(f"Worst-case cost at batch prices: {worst:.2f} USD (limit {max_usd:.2f})")
    if not todo:
        return 0
    if worst > max_usd and not resume:
        print("Refused: the worst-case cost is above --max-usd.")
        return 1
    if not submit:
        print("Nothing sent. Add --submit to send.")
        return 0

    batches = batches or _anthropic_batches()
    commit = _head_commit()
    requests = [batch_request(inputs[cid], cid, run) for cid in todo for run in range(1, runs + 1)]
    meta: dict[str, object] = {"runs": runs, "claims": len(todo), "code_commit": commit}
    rows, first_id = _send(
        batches, requests, folder / "batch-1", inputs, meta, resume, poll_seconds
    )
    batch_ids = [first_id]
    scored, failed = collect(rows)
    rows2: list[ResultRow] = []

    retry = [
        batch_request(inputs[cid], cid, run)
        for cid, runs_failed in failed.items()
        for run in runs_failed
    ]
    if retry:
        print(f"Sending {len(retry)} failed runs once more.")
        rows2, second_id = _send(
            batches, retry, folder / "batch-2", inputs, {**meta, "retry": True}, None, poll_seconds
        )
        batch_ids.append(second_id)
        scored2, failed2 = collect(rows2)
        for cid, got in scored2.items():
            scored[cid].update(got)
            for run in got:
                failed[cid].pop(run, None)
        for cid, why in failed2.items():
            failed[cid].update(why)

    judged, short = judged_claims(todo, scored, failed, batch_ids, commit)
    for claim in judged:
        judged_path(folder, claim.claim_id).write_text(claim.model_dump_json(indent=2), "utf-8")
        scores = ", ".join(f"{s.score:.0f}" for s in claim.runs.values())
        print(
            f"  {claim.claim_id}: runs {scores}; median run {claim.chosen_run}, "
            f"score {claim.chosen.score:.0f}"
        )
    cost = sum(r.cost_usd for r in [*rows, *rows2])
    summary = {
        "claims_judged": len(judged),
        "claims_without_score": short,
        "batch_ids": batch_ids,
        "cost_usd": round(cost, 4),
        "code_commit": commit,
    }
    (folder / "judge_batch_summary.json").write_text(json.dumps(summary, indent=2), "utf-8")
    print(f"Judged {len(judged)} claims; {len(short)} without enough runs; cost {cost:.2f} USD")
    return 0 if not short else 2


def main(argv: Sequence[str] | None = None) -> int:
    """Parse the arguments and run."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("folder", type=Path, help="Folder of saved judge inputs")
    parser.add_argument("--runs", type=int, default=DEFAULT_RUNS)
    parser.add_argument("--max-usd", type=float, default=5.0)
    parser.add_argument("--submit", action="store_true")
    parser.add_argument("--resume", default=None, help="Collect this batch instead of sending")
    parser.add_argument("--poll-seconds", type=float, default=60.0)
    args = parser.parse_args(argv)
    return run(args.folder, args.runs, args.max_usd, args.submit, args.resume, args.poll_seconds)


if __name__ == "__main__":
    raise SystemExit(main())
