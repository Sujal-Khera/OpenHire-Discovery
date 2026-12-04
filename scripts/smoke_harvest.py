"""Bounded live smoke test for Batch 2 (harvest + live validation).

This script is deliberately small and polite:

* It harvests a bounded sample from Common Crawl and Wayback.
* It validates at most ``--max-candidates`` deduplicated candidates.
* It persists harvested boards and validation results to ``data/openhire.db``.
* It prints per-source and per-status counts.

Example::

    python scripts/smoke_harvest.py --max-candidates 30

The script exits non-zero when fewer than ``--minimum-active`` unique boards are
validated, so it can be used as a manual acceptance check.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = PROJECT_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from openhire.board_validator import BoardValidator  # noqa: E402
from openhire.database import Database  # noqa: E402
from openhire.discovery import classify_candidate_url  # noqa: E402
from openhire.harvesting import HarvestReport, load_settings, harvest_all  # noqa: E402
from openhire.models import (  # noqa: E402
    BoardStatus,
    CandidateBoard,
    SearchRun,
)

UTC = timezone.utc
PLATFORM_ORDER = ("lever", "greenhouse", "ashby")


def _aware_timestamp(candidate: CandidateBoard) -> float:
    value = candidate.source_timestamp or candidate.discovered_at
    if value is None:
        return float("-inf")
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.timestamp()


def _is_board_level(candidate: CandidateBoard) -> bool:
    if not candidate.source_url:
        return False
    info = classify_candidate_url(candidate.source_url)
    return info.classification.value == "company_board"


def _provenance_count(candidate: CandidateBoard) -> int:
    provenance = candidate.metadata.get("provenance")
    return len(provenance) if isinstance(provenance, list) else 0


def select_candidates(
    candidates: Iterable[CandidateBoard], max_candidates: int
) -> list[CandidateBoard]:
    """Choose a balanced sample across platforms, preferring reliable records."""

    buckets: dict[str, list[CandidateBoard]] = defaultdict(list)
    for candidate in candidates:
        buckets[candidate.ats_platform].append(candidate)

    for bucket in buckets.values():
        bucket.sort(
            key=lambda candidate: (
                _provenance_count(candidate),
                _is_board_level(candidate),
                _aware_timestamp(candidate),
            ),
            reverse=True,
        )

    selected: list[CandidateBoard] = []
    while len(selected) < max_candidates and any(buckets.values()):
        for platform in PLATFORM_ORDER:
            if len(selected) >= max_candidates:
                break
            if buckets.get(platform):
                selected.append(buckets[platform].pop(0))
    return selected


def persist_results(
    database: Database,
    report: HarvestReport,
    validation_results: list,
) -> None:
    """Persist harvested candidates, validation results, and a search-run record."""

    # Store every harvested candidate so provenance survives even when the
    # bounded validation sample does not include it.
    for candidate in report.candidates:
        database.upsert_candidate_board(candidate)

    for result in validation_results:
        board_id = database.upsert_candidate_board(result.candidate)
        metadata = dict(result.candidate.metadata)
        metadata.update(result.metadata)
        database.update_board_validation(
            board_id,
            result.board_status,
            company_name=result.company_name,
            metadata=metadata,
            validated_at=result.validated_at,
        )

    status_counts = Counter(
        result.board_status.value for result in validation_results
    )
    active_by_platform = Counter(
        result.ats_platform
        for result in validation_results
        if result.board_status is BoardStatus.ACTIVE
    )

    database.record_search_run(
        SearchRun(
            search_type="initial_harvest_smoke",
            discovery_source="+".join(report.candidates_by_source),
            started_at=report.started_at,
            completed_at=report.completed_at,
            candidate_boards_found=report.candidate_count,
            boards_validated=len(validation_results),
            failed_requests=len(report.errors),
            status="completed",
            summary={
                "candidates_by_source": report.candidates_by_source,
                "records_by_source": report.records_by_source,
                "errors": report.errors,
                "selected_candidates": len(validation_results),
                "status_counts": dict(status_counts),
                "active_by_platform": dict(active_by_platform),
            },
        )
    )


async def run(args: argparse.Namespace) -> int:
    settings_path = PROJECT_ROOT / "config" / "settings.yaml"
    settings = load_settings(settings_path)

    started = datetime.now(UTC)
    print(
        "Harvesting bounded candidates from Common Crawl + Wayback "
        f"(cc_records={args.common_crawl_records}, "
        f"wayback_records={args.wayback_records})..."
    )
    report = await harvest_all(
        platforms=PLATFORM_ORDER,
        sources=("common_crawl", "wayback", "github"),
        settings=settings,
        common_crawl_max_collections=args.common_crawl_collections,
        common_crawl_max_records=args.common_crawl_records,
        common_crawl_max_pages=1,
        wayback_max_records=args.wayback_records,
        wayback_max_pages=args.wayback_pages,
        wayback_page_size=args.wayback_page_size,
        wayback_from_timestamp=args.wayback_from_timestamp,
        request_delay_seconds=args.request_delay,
        timeout=args.timeout,
        max_retries=args.max_retries,
    )

    print("\nHarvest summary")
    print(json.dumps(report.to_dict(), indent=2))

    selected = select_candidates(report.candidates, args.max_candidates)
    print(f"\nSelected {len(selected)} candidates for live validation:")
    selected_counts = Counter(candidate.ats_platform for candidate in selected)
    print(json.dumps(dict(selected_counts), indent=2))

    validator = BoardValidator(
        timeout=args.validation_timeout,
        max_concurrency=args.max_concurrency,
        per_host_concurrency=args.per_host_concurrency,
        max_retries=args.validation_retries,
        backoff_base=1.0,
        backoff_max=30.0,
        jitter=0.25,
        user_agent=settings.get("http", {}).get(
            "user_agent", "OpenHireDiscovery/0.1"
        ),
    )
    validation_results = await validator.validate_candidates(selected)

    status_counts = Counter(
        result.board_status.value for result in validation_results
    )
    active_by_platform = Counter(
        result.ats_platform
        for result in validation_results
        if result.board_status is BoardStatus.ACTIVE
    )

    print("\nValidation summary")
    print(json.dumps(dict(status_counts), indent=2))
    print("Active boards by platform")
    print(json.dumps(dict(active_by_platform), indent=2))

    database_path = Path(args.db)
    if not database_path.is_absolute():
        database_path = PROJECT_ROOT / database_path
    database = Database(database_path)
    try:
        persist_results(database, report, validation_results)
        board_count = database.count_boards()
        active_count = database.count_boards(status=BoardStatus.ACTIVE)
    finally:
        database.close()

    completed = datetime.now(UTC)
    active_total = sum(active_by_platform.values())
    print(
        f"\nPersisted to {database_path} "
        f"(boards={board_count}, active={active_count}) "
        f"in {(completed - started).total_seconds():.1f}s"
    )

    if active_total < args.minimum_active:
        print(
            f"FAIL: validated {active_total} active boards; "
            f"minimum is {args.minimum_active}.",
            file=sys.stderr,
        )
        return 1

    print(
        f"PASS: validated {active_total} unique active boards across "
        f"{len(active_by_platform)} platform(s)."
    )
    return 0


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--db",
        default="data/openhire.db",
        help="SQLite database path (default: data/openhire.db)",
    )
    parser.add_argument("--max-candidates", type=int, default=30)
    parser.add_argument("--minimum-active", type=int, default=10)
    parser.add_argument("--common-crawl-collections", type=int, default=2)
    parser.add_argument("--common-crawl-records", type=int, default=40)
    parser.add_argument("--wayback-records", type=int, default=40)
    parser.add_argument("--wayback-pages", type=int, default=2)
    parser.add_argument("--wayback-page-size", type=int, default=40)
    parser.add_argument("--wayback-from-timestamp", default="20240101")
    parser.add_argument("--request-delay", type=float, default=0.5)
    parser.add_argument("--timeout", type=float, default=60.0)
    parser.add_argument("--max-retries", type=int, default=1)
    parser.add_argument("--validation-timeout", type=float, default=20.0)
    parser.add_argument("--validation-retries", type=int, default=2)
    parser.add_argument("--max-concurrency", type=int, default=6)
    parser.add_argument("--per-host-concurrency", type=int, default=2)
    return parser.parse_args()


if __name__ == "__main__":
    raise SystemExit(asyncio.run(run(parse_args())))
