"""Run the holdout against regulator decisions, as validation/HOLDOUT_PROTOCOL.md fixes it.

Three steps, each its own command:

    # 1. Extract and verify every case's claim; stop before the judge
    python scripts/run_holdout.py prepare

    # 2. Judge every saved input five times and keep the median run
    python scripts/judge_batch.py logs/holdout/inputs --runs 5 --max-usd 20 --submit

    # 3. Score every case and write the result
    python scripts/run_holdout.py report

The claim is the decision's quotation, unchanged, and the company the name in the
decision, registered as any new company is (country "EU", sector "Corporate").
The source document step and the TPI source are off. The case's source URL is a
placeholder, so that no step and no prompt carries the decision's address.
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import json
import math
import sys
import uuid
from collections import Counter
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import yaml  # type: ignore[import-untyped]
from dotenv import load_dotenv

_ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(_ROOT))
sys.path.insert(0, str(_ROOT / "scripts"))
load_dotenv(_ROOT / ".env")

from run_assessment import _ensure_company, _prepare_folder  # noqa: E402

from agents.extraction_agent import ExtractionInput  # noqa: E402
from core.database import init_db, teardown_db  # noqa: E402
from core.judge_median import JudgedClaim  # noqa: E402
from core.pipeline import Pipeline, PipelineConfig  # noqa: E402
from ingest import edgar  # noqa: E402
from models.claim import SourceType  # noqa: E402
from models.score import finding_label, verdict_for_score  # noqa: E402

CASES = _ROOT / "validation" / "holdout_cases.yaml"
WORK = _ROOT / "logs" / "holdout"
INPUTS = WORK / "inputs"
CASE_CLAIMS = WORK / "case_claims.json"
RESULTS_MD = _ROOT / "validation" / "holdout_results.md"
RESULTS_CSV = _ROOT / "validation" / "holdout_results.csv"

SKIP = frozenset({"fetch_tpi", "fetch_source_document"})
UPHELD = {"upheld", "partly upheld"}
NOT_UPHELD = {"not upheld"}


def load_cases(path: Path = CASES) -> list[dict[str, Any]]:
    """Return the cases, checking that each has what the protocol needs.

    Args:
        path: The case list.

    Returns:
        The cases, in file order.

    Raises:
        SystemExit: If a case lacks a field, repeats an id or has an unknown outcome.
    """
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    cases = data["cases"] if isinstance(data, dict) else data
    seen: set[str] = set()
    for case in cases:
        for field in ("id", "company", "claim_verbatim", "outcome"):
            if not str(case.get(field) or "").strip():
                raise SystemExit(f"Case {case.get('id')!r} has no {field}")
        if case["id"] in seen:
            raise SystemExit(f"Case id {case['id']} appears twice")
        seen.add(case["id"])
        if outcome(case) not in UPHELD | NOT_UPHELD:
            raise SystemExit(f"Case {case['id']} has outcome {case['outcome']!r}")
    return list(cases)


def outcome(case: dict[str, Any]) -> str:
    """Return the decision's outcome in lower case with single spaces."""
    return " ".join(str(case["outcome"]).replace("_", " ").lower().split())


def agrees(case_outcome: str, score: float) -> bool:
    """Apply the protocol's agreement rule."""
    return score >= 41 if case_outcome in UPHELD else score <= 40


def wilson(hits: int, n: int, z: float = 1.96) -> tuple[float, float]:
    """Return the 95 % Wilson interval of a proportion."""
    if n == 0:
        return (0.0, 0.0)
    p = hits / n
    centre = (p + z * z / (2 * n)) / (1 + z * z / n)
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / (1 + z * z / n)
    return (max(0.0, centre - half), min(1.0, centre + half))


async def prepare(cases: Sequence[dict[str, Any]], only: set[str] | None = None) -> None:
    """Extract and verify each case's claim and save its judge inputs.

    Args:
        cases: The cases.
        only: Case ids to prepare; the others are left as they are.
    """
    _prepare_folder(INPUTS)
    mapping: dict[str, Any] = (
        json.loads(CASE_CLAIMS.read_text(encoding="utf-8")) if CASE_CLAIMS.exists() else {}
    )
    await init_db()
    pipeline = Pipeline(
        config=PipelineConfig(
            skip_sources=SKIP,
            stop_before_judge=True,
            persist_claims=False,
            persist_traces=False,
        )
    )
    try:
        await edgar.preload()
        for case in cases:
            cid = str(case["id"])
            if (only is not None and cid not in only) or (only is None and cid in mapping):
                continue
            company_id = uuid.uuid5(uuid.NAMESPACE_DNS, str(case["company"]).lower())
            await _ensure_company(str(case["company"]), company_id)
            await pipeline.run_from_document(
                ExtractionInput(
                    trace_id=uuid.uuid4(),
                    company_id=company_id,
                    source_url=f"https://holdout.invalid/{cid}",
                    source_type=SourceType.WEBSITE,
                    raw_content=str(case["claim_verbatim"]),
                )
            )
            claim_ids = [str(saved.claim.id) for saved in pipeline.last_run_prepared]
            mapping[cid] = {
                "claim_ids": claim_ids,
                "failed": list(pipeline.last_run_failed_claims),
            }
            CASE_CLAIMS.write_text(json.dumps(mapping, indent=2), encoding="utf-8")
            print(f"{cid}: {len(claim_ids)} claim(s) prepared")
    finally:
        await pipeline.aclose()
        await teardown_db()


def case_rows(cases: Sequence[dict[str, Any]], mapping: dict[str, Any]) -> list[dict[str, Any]]:
    """Return one row per case with its score, band and agreement, or why it failed.

    Args:
        cases: The cases.
        mapping: Case id to the claim ids its prepare step saved.

    Returns:
        The rows, in case order.
    """
    rows: list[dict[str, Any]] = []
    for case in cases:
        cid = str(case["id"])
        row: dict[str, Any] = {
            "id": cid,
            "regulator": case.get("regulator", ""),
            "reference": case.get("case_ref", ""),
            "decision_date": str(case.get("decision_date", "")),
            "company": case["company"],
            "outcome": outcome(case),
            "url": case.get("decision_url", ""),
            "score": None,
            "band": "",
            "agrees": None,
            "parts": 0,
            "failure": "",
        }
        entry = mapping.get(cid)
        if entry is None:
            row["failure"] = "not prepared"
        elif not entry["claim_ids"]:
            row["failure"] = "no claim extracted" if not entry["failed"] else "pipeline error"
        else:
            scores = []
            for claim_id in entry["claim_ids"]:
                judged = INPUTS / f"{claim_id}.judged.json"
                if judged.exists():
                    claim = JudgedClaim.model_validate_json(judged.read_text(encoding="utf-8"))
                    scores.append(claim.chosen.score)
            if not scores:
                row["failure"] = "fewer than three scored judge runs"
            else:
                top = max(scores)
                row.update(
                    score=top,
                    band=finding_label(verdict_for_score(top)),
                    agrees=agrees(row["outcome"], top),
                    parts=len(scores),
                )
        rows.append(row)
    return rows


def write_report(rows: list[dict[str, Any]], cost_usd: float | None) -> str:
    """Write the result table and summary as the protocol lists them; return the summary."""
    scored = [r for r in rows if r["score"] is not None]
    hits = sum(1 for r in scored if r["agrees"])
    low, high = wilson(hits, len(scored))
    lines = [
        "# Holdout against regulator decisions: result",
        "",
        "Run under validation/HOLDOUT_PROTOCOL.md.",
        "",
        f"Cases: {len(rows)}. Scored: {len(scored)}. Failed: {len(rows) - len(scored)}.",
        "",
        f"Agreement: {hits} of {len(scored)}"
        + (
            f" ({hits / len(scored):.0%}, 95 % Wilson interval {low:.0%} to {high:.0%})."
            if scored
            else "."
        ),
    ]
    for label, group in (("Upheld or partly upheld", UPHELD), ("Not upheld", NOT_UPHELD)):
        part = [r for r in scored if r["outcome"] in group]
        part_hits = sum(1 for r in part if r["agrees"])
        plow, phigh = wilson(part_hits, len(part))
        lines.append(
            f"- {label}: {part_hits} of {len(part)}"
            + (f" ({part_hits / len(part):.0%}, {plow:.0%} to {phigh:.0%})" if part else "")
        )
    covered = sum(1 for r in scored if r["outcome"] in UPHELD and 21 <= r["score"] <= 40)
    lines += [
        f"- Upheld cases scoring 21 to 40 (Not covered by public records): {covered}",
        "",
    ]
    failures = Counter(r["failure"] for r in rows if r["failure"])
    if failures:
        lines.append("Failures: " + "; ".join(f"{why} ({n})" for why, n in failures.items()))
        lines.append("")
    if cost_usd is not None:
        lines += [f"Judge cost through the Batches API: {cost_usd:.2f} USD.", ""]
    lines += [
        "| Case | Regulator | Company | Outcome | Score | Band | Agrees |",
        "|---|---|---|---|---|---|---|",
    ]
    for r in rows:
        score = "" if r["score"] is None else f"{r['score']:.0f}"
        agree = {True: "yes", False: "no", None: r["failure"]}[r["agrees"]]
        lines.append(
            f"| {r['id']} | {r['regulator']} | {r['company']} | {r['outcome']} "
            f"| {score} | {r['band']} | {agree} |"
        )
    RESULTS_MD.write_text("\n".join(lines) + "\n", encoding="utf-8")
    with RESULTS_CSV.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0].keys()))
        writer.writeheader()
        writer.writerows(rows)
    return "\n".join(lines[:12])


def main(argv: Sequence[str] | None = None) -> int:
    """Parse the arguments and run one step."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("step", choices=["prepare", "report"])
    parser.add_argument("--only", nargs="*", default=None, help="Case ids to prepare again")
    args = parser.parse_args(argv)
    cases = load_cases()
    if args.step == "prepare":
        asyncio.run(prepare(cases, set(args.only) if args.only is not None else None))
        return 0
    mapping = json.loads(CASE_CLAIMS.read_text(encoding="utf-8"))
    summary_path = INPUTS / "judge_batch_summary.json"
    cost = (
        json.loads(summary_path.read_text(encoding="utf-8"))["cost_usd"]
        if summary_path.exists()
        else None
    )
    print(write_report(case_rows(cases, mapping), cost))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
