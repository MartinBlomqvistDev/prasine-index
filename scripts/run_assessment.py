"""Run the Prasine Index pipeline against a real company claim.

Usage: fetch the page automatically (recommended):
    python scripts/run_assessment.py --company "Shell plc" \\
        --url "https://shell.com/sustainability"

Usage: provide claim text directly:
    python scripts/run_assessment.py --company "Shell plc" \\
        --claim "Shell is on track to become net-zero by 2050" \\
        --url "https://shell.com/sustainability"

Usage: refresh all data sources first (downloads fresh SBTi, LobbyMap,
         CA100+, EUTL, E-PRTR, GCEL, Fossil Finance before running):
    python scripts/run_assessment.py --company "Shell plc" \\
        --url "https://shell.com/sustainability" --refresh-data

When --claim is omitted the pipeline fetches --url and extracts its full text.
Saves a markdown report to docs/reports/<slug>.md and prints the verdict.
Costs ~$0.05 per run on Haiku defaults.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import sys
import uuid
import warnings
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

warnings.filterwarnings("ignore", message="Core Pydantic V1 functionality")
warnings.filterwarnings("ignore", category=UserWarning, module="langchain_core")
warnings.filterwarnings(
    "ignore", message="Workbook contains no default style", category=UserWarning, module="openpyxl"
)

sys.path.insert(0, str(Path(__file__).parent.parent))

from dotenv import load_dotenv  # noqa: E402

load_dotenv()

from sqlalchemy import text  # noqa: E402

from agents.extraction_agent import ExtractionInput  # noqa: E402
from agents.judge_agent import JudgeInput  # noqa: E402
from core.aggregate import aggregate_claim_scores  # noqa: E402
from core.company_record import render_company_record  # noqa: E402
from core.data_manifest import build_manifest, manifest_to_markdown  # noqa: E402
from core.database import get_session, init_db, teardown_db  # noqa: E402
from core.judge_median import JudgedClaim, judge_trace  # noqa: E402
from core.model_requests import usage_summary  # noqa: E402
from core.pipeline import Pipeline, PipelineConfig, PipelineResult  # noqa: E402
from ingest import edgar  # noqa: E402
from models.claim import Claim, ClaimStatus, source_type_for_url  # noqa: E402
from models.company_score import CompanyScore  # noqa: E402
from models.score import finding_label  # noqa: E402

_REPORTS_DIR = Path(__file__).parent.parent / "docs" / "reports"
_SCRIPTS_DIR = Path(__file__).parent


def _slug(name: str) -> str:
    import unicodedata

    # NFKD decomposes å/ä/ö/é but NOT ø/æ/ß: those are distinct letters,
    # not letter+diacritic, and would be silently dropped by the ascii
    # encode below ("Ørsted" → "rsted"). Map them explicitly first.
    for src, dst in (("ø", "o"), ("Ø", "O"), ("æ", "ae"), ("Æ", "Ae"), ("ß", "ss")):
        name = name.replace(src, dst)
    normalized = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode("ascii")
    return re.sub(r"[^a-z0-9]+", "-", normalized.lower()).strip("-")


def _refresh_data() -> None:
    """Download fresh copies of all bulk data sources."""
    import importlib.util

    refresh_scripts = [
        "refresh_sbti.py",
        "refresh_lobbymap.py",
        "refresh_ca100.py",
        "refresh_eutl.py",
        "refresh_eprtr.py",
        "refresh_gcel.py",
        "refresh_fossil_finance.py",
        "refresh_eu_innovation_fund.py",
        "refresh_gogel.py",
        "refresh_eea_national.py",
        "refresh_eu_transparency_register.py",
        "refresh_gcpt.py",
        "refresh_egt.py",
        "refresh_goget.py",
    ]

    for script_name in refresh_scripts:
        script_path = _SCRIPTS_DIR / script_name
        if not script_path.exists():
            print(f"  [skip] {script_name} not found")
            continue

        print(f"\n--- {script_name} ---")
        spec = importlib.util.spec_from_file_location("_refresh", script_path)
        if spec is None or spec.loader is None:
            print(f"  [skip] could not load {script_name}")
            continue

        module = importlib.util.module_from_spec(spec)
        try:
            spec.loader.exec_module(module)
            # Each refresh script exposes a main download function with a predictable name.
            for fn_name in (
                "download_sbti",
                "download_lobbymap_csv",
                "download_ca100_csv",
                "main",
                "download_bocc_csv",
                "download_gcel_csv",
            ):
                fn = getattr(module, fn_name, None)
                if fn is not None:
                    fn()
                    break
        except SystemExit:
            pass  # refresh scripts call sys.exit(0) on success
        except Exception as exc:
            print(f"  [warn] {script_name} failed: {exc}")


_COUNT_WORDS = {2: "two", 3: "three"}


def _aggregate_label(n: int) -> str:
    """Describe the company score as core/aggregate.py computes it."""
    if n == 1:
        return "(the score of the single claim)"
    top = min(n, 3)
    return f"(confidence-weighted mean of the {_COUNT_WORDS[top]} highest-scoring of {n} claims)"


def _score_label(company_score: CompanyScore) -> str:
    """Name what produced the company score: the mean, or the floor it was raised to."""
    # A pledge stated in several claims enters once, so fewer claims compete for the mean.
    label = _aggregate_label(company_score.claim_count - company_score.pledges_counted_once)
    once = (
        f"; a pledge stated in more than one of the {company_score.claim_count} claims counts once"
        if company_score.pledges_counted_once
        else ""
    )
    if company_score.floor_applied and company_score.mean_score is not None:
        mean = label.strip("()")
        return (
            f"(raised to {company_score.score:.0f}, the lower bound of the band of the "
            f"highest-scoring claim; the {mean[0].lower()}{mean[1:]} is "
            f"{company_score.mean_score:.0f}{once})"
        )
    return f"{label[:-1]}{once})"


def _preview(text: str, limit: int = 160) -> str:
    """Shorten a claim at a word boundary, marking any cut with an ellipsis."""
    flat = " ".join(text.split())
    if len(flat) <= limit:
        return flat
    cut = flat[:limit].rsplit(" ", 1)[0].rstrip(",;:")
    return f"{cut}…"


def _build_aggregate_header(
    company_name: str,
    company_score: CompanyScore,
    results: list[PipelineResult],
    failed_claims: list[str] | None = None,
    persist_failures: int = 0,
    company_record: str = "",
) -> str:
    n = company_score.claim_count
    lines = [
        f"## {company_name}: Company Assessment ({n} claim{'s' if n != 1 else ''})",
        "",
        f"**Overall Score: {company_score.score:.0f}/100** {_score_label(company_score)}  ",
        f"**Score range:** {company_score.score_low:.0f}–{company_score.score_high:.0f} "
        "(the same mean, over the judge's low and high estimate for each claim)  ",
        f"**Finding:** {finding_label(company_score.verdict)}  ",
        f"**Confidence:** {company_score.confidence:.0%}",
    ]
    if failed_claims:
        lines.append(
            f"\n*{len(failed_claims)} additional claim(s) could not be completed "
            "and are excluded from this assessment.*"
        )
    if persist_failures:
        lines.append(
            f"\n*{persist_failures} database persistence operation(s) failed during "
            "this run, the published report is complete but the stored audit trail "
            "may be partial.*"
        )
    lines += [
        "",
        "| # | Score | Finding | Claim |",
        "|---|-------|---------|-------|",
    ]
    for i, claim in enumerate(company_score.claims, start=1):
        preview = _preview(claim.claim_text).replace("|", "/")
        lines.append(
            f"| {i} | {claim.score:.0f}/100 | {finding_label(claim.verdict)} | {preview} |"
        )

    if company_record:
        lines += ["", "### Company Record", "", company_record]

    best_score = max(r.score.score for r in results)
    lines += [
        "",
        "---",
        "",
        f"*Detailed assessment of the highest-scoring claim "
        f"(score: {best_score:.0f}/100) follows.*",
        "",
        "---",
        "",
    ]
    return "\n".join(lines)


async def _ensure_company(company_name: str, company_id: uuid.UUID) -> None:
    async with get_session() as session:
        await session.execute(
            text("""
                INSERT INTO companies (id, name, country, sector)
                VALUES (:id, :name, 'EU', 'Corporate')
                ON CONFLICT (id) DO NOTHING
            """),
            {"id": str(company_id), "name": company_name},
        )
        await session.commit()


def _write_outputs(
    company_name: str,
    display_name: str | None,
    company_id: uuid.UUID,
    results: list[PipelineResult],
    pipeline: Pipeline,
    not_counted: frozenset[int] = frozenset(),
    skip_sources: frozenset[str] = frozenset(),
) -> None:
    """Write each claim's report, the canonical company report and the data manifest.

    Args:
        company_name: The registered name, which names the files.
        display_name: The name the report gives the company, when it differs.
        company_id: The company's id.
        results: The claims' results, in the order they are numbered.
        pipeline: The pipeline that ran, for its failure counts.
        not_counted: Numbers of claims that get a report of their own but stay out
            of the company's score and table, such as a claim that rests on a
            misprint in the source.
        skip_sources: The sources the run left out, which the report names.
    """
    _REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    slug = _slug(company_name)

    # Files from an earlier run with more claims would sit beside this run's under
    # the same names, so they are removed first.
    for old in _REPORTS_DIR.glob(f"{slug}-*.md"):
        number = old.stem.removeprefix(f"{slug}-")
        if number.isdigit() and int(number) > len(results):
            old.unlink()

    # Print per-claim verdicts; write each to its own numbered file.
    for i, r in enumerate(results, start=1):
        out_path = _REPORTS_DIR / f"{slug}-{i}.md"
        out_path.write_text(r.report_markdown or "No report generated.", encoding="utf-8")
        print(f"\n{'-' * 60}")
        print(f"Claim {i}/{len(results)} -- {company_name}")
        print(f"  Verdict : {r.score.verdict.value}")
        print(f"  Score   : {r.score.score:.0f}/100")
        print(f"  Text    : {(r.claim.raw_text or '')[:120]}")
        print(f"  Report  : {out_path}")
        print(f"{'-' * 60}\n")

    # Aggregate all claims into a company-level score.
    if not_counted - set(range(1, len(results) + 1)):
        raise SystemExit(f"--not-counted names a claim outside 1 to {len(results)}")
    results = [r for i, r in enumerate(results, start=1) if i not in not_counted]
    company_score = aggregate_claim_scores(company_name, company_id, results)
    n = company_score.claim_count - company_score.pledges_counted_once
    print(f"\n{'=' * 60}")
    print(f"Company Assessment -- {company_name}")
    print(f"  Overall score : {company_score.score:.0f}/100  {_aggregate_label(n)}")
    print(f"  Score range   : {company_score.score_low:.0f}-{company_score.score_high:.0f}")
    print(f"  Verdict       : {company_score.verdict.value}")
    print(f"{'=' * 60}\n")

    # Write the canonical report: aggregate header + highest-scoring claim detail + manifest.
    if pipeline.last_run_failed_claims:
        print(f"WARNING: {len(pipeline.last_run_failed_claims)} claim(s) failed mid-pipeline:")
        for failed in pipeline.last_run_failed_claims:
            print(f"  - {failed}")
    if pipeline.last_run_persist_failures:
        print(
            f"WARNING: {pipeline.last_run_persist_failures} persistence operation(s) "
            "failed, audit trail may be partial."
        )

    best = max(results, key=lambda r: r.score.score)
    best_path = _REPORTS_DIR / f"{slug}.md"
    header = _build_aggregate_header(
        display_name or company_name,
        company_score,
        results,
        failed_claims=pipeline.last_run_failed_claims,
        persist_failures=pipeline.last_run_persist_failures,
        # The date of the claim shown in full, whose report carries the
        # "Assessed:" line; scripts/render_company_records.py reads it back.
        company_record=render_company_record(
            (e for r in results for e in r.evidence),
            assessed_on=best.assessed_on,
            tpi_read="fetch_tpi" not in skip_sources,
        ),
    )
    # A fetch node is named after its source, as in fetch_tpi.
    manifest = build_manifest({name.removeprefix("fetch_") for name in skip_sources})
    manifest_path = _REPORTS_DIR / f"{slug}-manifest.json"
    manifest_path.write_text(manifest.to_json(), encoding="utf-8")
    canonical = (
        header
        + (best.report_markdown or "")
        + "\n\n---\n\n"
        + manifest_to_markdown(manifest)
        + "\n"
    )
    best_path.write_text(canonical, encoding="utf-8")
    print(
        f"Canonical report ({company_score.claim_count} claims, "
        f"aggregate score {company_score.score:.0f}/100): {best_path}"
    )
    print(f"Data manifest: {manifest_path}")


_ORDER_FILE = "claims.txt"


def _prepare_folder(inputs_dir: Path) -> None:
    """Create the folder the prepare stage saves judge inputs to, and point the pipeline at it."""
    inputs_dir.mkdir(parents=True, exist_ok=True)
    os.environ["PRASINE_JUDGE_INPUTS"] = str(inputs_dir)


async def _finish(
    company_name: str,
    display_name: str | None,
    report_model: str,
    inputs_dir: Path,
    skip_sources: frozenset[str],
    not_counted: frozenset[int] = frozenset(),
) -> None:
    """Write the reports of a prepared run from the median runs scripts/judge_batch.py chose.

    Args:
        company_name: The registered name, as in the prepare stage.
        display_name: The name the report gives the company, when it differs.
        report_model: The report model.
        inputs_dir: The folder the prepare stage saved its inputs to.
        skip_sources: The sources the prepare stage left out, for the record.
        not_counted: Numbers of claims to leave out of the company's score.
    """
    order = (inputs_dir / _ORDER_FILE).read_text(encoding="utf-8").split()
    judged: list[tuple[JudgeInput, JudgedClaim]] = []
    left_out: list[str] = []
    for claim_id in order:
        judge_input = JudgeInput.model_validate_json(
            (inputs_dir / f"{claim_id}.json").read_text(encoding="utf-8")
        )
        judged_file = inputs_dir / f"{claim_id}.judged.json"
        if not judged_file.exists():
            print(f"  no judged runs for claim {claim_id}; it is left out")
            left_out.append((judge_input.claim.raw_text or "")[:120])
            continue
        judged.append(
            (judge_input, JudgedClaim.model_validate_json(judged_file.read_text(encoding="utf-8")))
        )
    if not judged:
        raise SystemExit(f"No judged claims in {inputs_dir}")

    await init_db()
    company_id = uuid.uuid5(uuid.NAMESPACE_DNS, company_name.lower())
    pipeline = Pipeline(
        config=PipelineConfig(
            report_model=report_model, display_name=display_name, skip_sources=skip_sources
        )
    )
    # A claim the judge could not score is disclosed in the report like a failed claim.
    pipeline.last_run_failed_claims.extend(left_out)
    try:
        results: list[PipelineResult] = []
        for judge_input, claim in judged:
            result = await pipeline.finish_claim(
                judge_input, claim.chosen, judge_trace(claim, judge_input.claim.trace_id)
            )
            if result is not None:
                results.append(result)
        if not results:
            print("Every report failed.")
            return
        if not_counted and len(results) != len(order):
            raise SystemExit("--not-counted needs every claim of the run to have a report")
        _write_outputs(
            company_name, display_name, company_id, results, pipeline, not_counted, skip_sources
        )
    finally:
        await pipeline.aclose()
        await teardown_db()


def _repeat_claims(manifest_path: Path, slug: str, company_id: uuid.UUID) -> list[Claim]:
    """Return new claims that repeat the published claims of one company, in their order.

    The claim manifest (scripts/test_retest.py manifest) matches every published
    claim to the judge input it was scored from. Each repeat keeps the earlier
    claim's text, source and category and names it in ``previous_claim_id``.

    Args:
        manifest_path: The claim manifest.
        slug: The company's report slug.
        company_id: The company's id, which every repeated claim must carry.

    Returns:
        The new claims, numbered as the published ones.
    """
    entries = json.loads(manifest_path.read_text(encoding="utf-8"))["entries"]
    chosen = sorted(
        (e for e in entries if e["company_slug"] == slug), key=lambda e: e["claim_number"]
    )
    if not chosen:
        raise SystemExit(f"No published claims for {slug} in {manifest_path}")
    claims: list[Claim] = []
    for entry in chosen:
        saved = JudgeInput.model_validate_json(
            Path(entry["input_path"]).read_text(encoding="utf-8")
        ).claim
        if saved.company_id != company_id:
            raise SystemExit(f"Claim {saved.id} belongs to another company id")
        claims.append(
            Claim(
                company_id=company_id,
                source_url=saved.source_url,
                source_type=saved.source_type,
                raw_text=saved.raw_text,
                normalised_text=saved.normalised_text,
                claim_category=saved.claim_category,
                page_reference=saved.page_reference,
                publication_date=saved.publication_date,
                status=ClaimStatus.DETECTED,
                is_repeat=True,
                previous_claim_id=saved.id,
            )
        )
    return claims


async def run(
    company_name: str,
    source_url: str,
    claim_text: str | None = None,
    max_claims: int = 7,
    judge_model: str = "claude-opus-5-6",
    report_model: str = "claude-sonnet-5-5",
    dry_run: bool = False,
    extract_only: bool = False,
    display_name: str | None = None,
    stage: str = "live",
    inputs_dir: Path | None = None,
    skip_sources: frozenset[str] = frozenset(),
    repeat_from: Path | None = None,
    not_counted: frozenset[int] = frozenset(),
) -> None:
    if stage == "finish":
        if inputs_dir is None:
            raise SystemExit("--stage finish needs --inputs-dir")
        await _finish(
            company_name, display_name, report_model, inputs_dir, skip_sources, not_counted
        )
        return
    if stage == "prepare":
        if inputs_dir is None:
            raise SystemExit("--stage prepare needs --inputs-dir")
        _prepare_folder(inputs_dir)
    if dry_run:
        print("Prasine Index: Dry Run")
        print(f"  Company     : {company_name}")
        print(f"  URL         : {source_url}")
        print(f"  Claim       : {claim_text or '(discover from URL)'}")
        print(f"  Max claims  : {max_claims}")
        print(f"  Judge model : {judge_model}")
        print("  Cost        : $0.00 (no tokens spent)")
        print("\nRe-run without --dry-run to run the full pipeline.")
        return

    if extract_only:
        print("Prasine Index: Claim Extraction Preview")
        print(f"  Company : {company_name}")
        print(f"  URL     : {source_url}")
        print("  Cost    : ~$0.01 (Haiku extraction only; no verification or scoring)\n")
        await init_db()
        company_id = uuid.uuid5(uuid.NAMESPACE_DNS, company_name.lower())
        pipeline = Pipeline(config=PipelineConfig())
        try:
            claims = await pipeline.preview_claims_from_url(
                company_id, source_url, max_claims=max_claims
            )
        finally:
            await pipeline.aclose()
            await teardown_db()
        if not claims:
            print("No claims extracted, page may be JS-rendered or contain no green claims.")
            return
        print(f"{len(claims)} claim(s) extracted:\n")
        for i, claim in enumerate(claims, start=1):
            text_preview = (claim.raw_text or "")[:200].replace("\n", " ")
            print(f"  {i}. {text_preview}")
            print(f"     Source: {claim.source_url}")
            print()
        print("Re-run without --extract-only to run the full pipeline.")
        return

    await init_db()

    company_id = uuid.uuid5(uuid.NAMESPACE_DNS, company_name.lower())
    await _ensure_company(company_name, company_id)

    pipeline = Pipeline(
        config=PipelineConfig(
            judge_model=judge_model,
            report_model=report_model,
            display_name=display_name,
            skip_sources=skip_sources,
            stop_before_judge=stage == "prepare",
        )
    )

    try:
        await edgar.preload()
        if repeat_from is not None:
            claims = _repeat_claims(repeat_from, _slug(company_name), company_id)
            print(f"Repeating {len(claims)} published claims from {repeat_from}")
            results = await pipeline.run_claims(claims)
        elif claim_text:
            print(f"Using provided claim text ({len(claim_text)} chars)")
            extraction_input = ExtractionInput(
                trace_id=uuid.uuid4(),
                company_id=company_id,
                source_url=source_url,
                source_type=source_type_for_url(source_url),
                raw_content=claim_text,
            )
            results = await pipeline.run_from_document(extraction_input)
        else:
            print(
                f"Prasine Index: Full Assessment\n"
                f"  Company     : {company_name}\n"
                f"  URL         : {source_url}\n"
                f"  Max claims  : {max_claims}\n"
                f"  Judge model : {judge_model}\n"
                f"  Report model: {report_model}\n"
            )
            results = await pipeline.run_from_url(company_id, source_url, max_claims=max_claims)

        if stage == "prepare":
            assert inputs_dir is not None
            order = [str(saved.claim.id) for saved in pipeline.last_run_prepared]
            (inputs_dir / _ORDER_FILE).write_text("\n".join(order) + "\n", encoding="utf-8")
            print(f"Saved {len(order)} judge inputs to {inputs_dir}.")
            for failed in pipeline.last_run_failed_claims:
                print(f"  failed before the judge: {failed}")
            print("Next: scripts/judge_batch.py, then --stage finish.")
            return

        if not results:
            print("No claims extracted, the page may be JS-rendered or contain no green claims.")
            return

        _write_outputs(
            company_name,
            display_name,
            company_id,
            results,
            pipeline,
            skip_sources=skip_sources,
        )

    finally:
        summary = usage_summary()
        if summary:
            print(f"\nPrompt cache, by agent:\n{summary}")
        await pipeline.aclose()
        await teardown_db()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="Run Prasine Index pipeline on a company sustainability page."
    )
    parser.add_argument("--company", required=True, help="Company name")
    parser.add_argument(
        "--url",
        required=True,
        help="Source URL, fetched automatically if --claim is omitted",
    )
    parser.add_argument(
        "--claim",
        default=None,
        help="Claim text to assess. If omitted, the URL is fetched and its full text assessed.",
    )
    parser.add_argument(
        "--refresh-data",
        action="store_true",
        help="Download fresh SBTi, LobbyMap, CA100+, EUTL, E-PRTR, GCEL, and Fossil Finance "
        "data before running the assessment.",
    )
    parser.add_argument(
        "--max-claims",
        type=int,
        default=7,
        help="Ceiling on claims sent through the full pipeline (verification + judge + report). "
        "Extraction targets a larger candidate pool and deduplicates before this cap is applied "
        "Actual Opus calls may be fewer. Cost: ~$0.17/claim. Default: 7.",
    )
    parser.add_argument(
        "--judge-model",
        default="claude-opus-5-6",
        help="Anthropic model ID for the Judge Agent. Default: claude-opus-5-6. "
        "Do not downgrade without running eval; the judge's output is published.",
    )
    parser.add_argument(
        "--report-model",
        default="claude-sonnet-5-5",
        help="Anthropic model ID for the Report Agent. Default: claude-sonnet-5-5 "
        "(template-following task; half the price of Opus).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print what would be assessed without spending any tokens.",
    )
    parser.add_argument(
        "--extract-only",
        action="store_true",
        help="Fetch the URL and extract claims (~$0.01 Haiku) without running "
        "verification, judge, or report. Use this to preview discovered claims "
        "before committing to a full Opus run.",
    )
    parser.add_argument(
        "--display-name",
        default=None,
        help="The name the report gives the company, when it differs from --company, "
        "the registered name the data sources are matched on and the report file is named by.",
    )
    parser.add_argument(
        "--local-copy",
        default=None,
        help="A local copy (PDF or HTML) of the document at --url, downloaded by a person "
        "because the site refuses automated requests. It is read in place of the fetch; "
        "the report still cites --url.",
    )
    parser.add_argument(
        "--stage",
        choices=["live", "prepare", "finish"],
        default="live",
        help="live: judge each claim once in the run. prepare: save each claim's judge input "
        "to --inputs-dir and stop before the judge. finish: write the reports from the median "
        "runs scripts/judge_batch.py chose.",
    )
    parser.add_argument(
        "--inputs-dir",
        type=Path,
        default=None,
        help="The folder of judge inputs for --stage prepare and finish.",
    )
    parser.add_argument(
        "--skip-source",
        action="append",
        default=[],
        help="A verification node to leave out, such as fetch_tpi. May be repeated.",
    )
    parser.add_argument(
        "--repeat-from",
        type=Path,
        default=None,
        help="Claim manifest from scripts/test_retest.py manifest: assess the company's "
        "published claims again instead of extracting new ones.",
    )
    parser.add_argument(
        "--not-counted",
        type=int,
        action="append",
        default=[],
        help="With --stage finish: number of a claim to leave out of the company's score and "
        "table. It still gets its own report. May be repeated.",
    )
    args = parser.parse_args()

    if args.local_copy:
        from core.local_copies import register_copy

        register_copy(args.url, Path(args.local_copy))

    if args.refresh_data:
        print("Refreshing data sources...\n")
        _refresh_data()
        print("\nData refresh complete.\n")

    asyncio.run(
        run(
            args.company,
            args.url,
            args.claim,
            args.max_claims,
            args.judge_model,
            args.report_model,
            dry_run=args.dry_run,
            extract_only=args.extract_only,
            display_name=args.display_name,
            stage=args.stage,
            inputs_dir=args.inputs_dir,
            skip_sources=frozenset(args.skip_source),
            repeat_from=args.repeat_from,
            not_counted=frozenset(args.not_counted),
        )
    )
