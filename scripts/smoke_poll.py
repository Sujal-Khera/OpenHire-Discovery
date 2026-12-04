"""Bounded live double-poll smoke test for Batch 3 (ATS adapters + polling).

The script selects up to ``--max-boards`` currently active boards from the
persistent registry, polls them twice in a row through the real public ATS APIs,
and reports incremental metrics from SQLite. It does not create any tables
beyond the three V1 tables.

Example::

    python scripts/smoke_poll.py --max-boards 8

Exit code is non-zero if too few boards were polled successfully, if duplicate
job rows exist, or if a first-run job's ``first_discovered_at`` changed.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = PROJECT_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from openhire.database import Database  # noqa: E402
from openhire.harvesting import load_settings  # noqa: E402
from openhire.models import BoardStatus, CompanyBoard, utc_now  # noqa: E402
from openhire.polling import PollingEngine, PollRunReport  # noqa: E402

UTC = timezone.utc
PLATFORM_ORDER = ("lever", "greenhouse", "ashby")
POLLABLE = (
    BoardStatus.ACTIVE,
    BoardStatus.EMPTY,
    BoardStatus.TEMPORARILY_UNAVAILABLE,
    BoardStatus.RATE_LIMITED,
)


def select_active_boards(
    boards: Iterable[CompanyBoard], max_boards: int
) -> list[CompanyBoard]:
    """Choose a balanced sample across platforms, preserving registry order."""

    buckets: dict[str, list[CompanyBoard]] = defaultdict(list)
    for board in boards:
        if board.board_status is BoardStatus.ACTIVE:
            buckets[board.ats_platform.lower()].append(board)

    selected: list[CompanyBoard] = []
    while len(selected) < max_boards and any(buckets.values()):
        for platform in PLATFORM_ORDER:
            if len(selected) >= max_boards:
                break
            if buckets.get(platform):
                selected.append(buckets[platform].pop(0))
    return selected


def job_metrics(db: Database) -> dict[str, Any]:
    row = db.conn.execute(
        """
        SELECT
            COUNT(*) AS total,
            COUNT(DISTINCT company_board_id || '|' || external_job_id) AS unique_rows
        FROM jobs
        """
    ).fetchone()
    total = int(row["total"])
    unique_rows = int(row["unique_rows"])
    by_platform = {
        str(item["ats_platform"]): int(item["count"])
        for item in db.conn.execute(
            """
            SELECT b.ats_platform, COUNT(*) AS count
            FROM jobs j
            JOIN company_boards b ON b.id = j.company_board_id
            GROUP BY b.ats_platform
            ORDER BY b.ats_platform
            """
        ).fetchall()
    }
    return {
        "total_jobs": total,
        "unique_job_rows": unique_rows,
        "duplicate_rows": total - unique_rows,
        "jobs_by_platform": by_platform,
    }


def report_summary(report: PollRunReport) -> dict[str, Any]:
    status_counts = Counter(
        result.board_status.value for result in report.results
    )
    platform_counts = Counter(
        result.ats_platform for result in report.results
    )
    summary = report.to_dict()
    summary["status_counts"] = dict(status_counts)
    summary["boards_by_platform"] = dict(platform_counts)
    summary["failures"] = [
        {
            "board": f"{result.ats_platform}/{result.board_identifier}",
            "status": result.board_status.value,
            "http_status": result.http_status,
            "error": result.error,
        }
        for result in report.results
        if result.error is not None
    ]
    return summary


def sample_first_discovered(db: Database) -> dict[str, Any] | None:
    row = db.conn.execute(
        """
        SELECT id, company_board_id, external_job_id, first_discovered_at
        FROM jobs
        ORDER BY id ASC
        LIMIT 1
        """
    ).fetchone()
    return dict(row) if row is not None else None


async def run(args: argparse.Namespace) -> int:
    settings = load_settings(PROJECT_ROOT / "config" / "settings.yaml")
    database_path = Path(args.db)
    if not database_path.is_absolute():
        database_path = PROJECT_ROOT / database_path

    db = Database(database_path)
    try:
        selected = select_active_boards(
            db.list_boards(status=BoardStatus.ACTIVE), args.max_boards
        )
        if not selected:
            print(
                "FAIL: no active boards are available in the registry.",
                file=sys.stderr,
            )
            return 1

        print(
            f"Selected {len(selected)} active board(s) for live double polling:"
        )
        for board in selected:
            print(
                f"  {board.ats_platform:10s} {board.board_identifier} "
                f"({board.board_url})"
            )

        before = job_metrics(db)
        runs_before = len(db.list_search_runs())
        print("\nJobs before polling")
        print(json.dumps(before, indent=2))

        engine = PollingEngine(
            db,
            settings=settings,
            max_concurrency=args.max_concurrency,
            per_host_concurrency=args.per_host_concurrency,
            max_retries=args.max_retries,
            timeout=args.timeout,
        )

        first = await engine.poll_boards(selected)
        print("\nPoll run 1")
        print(json.dumps(report_summary(first), indent=2))

        # Poll the boards that succeeded on run 1. Failed boards keep their
        # backoff schedule and are not hammered again immediately.
        successful_ids = {
            result.board_id for result in first.results if result.succeeded
        }
        second_boards = [
            refreshed
            for board_id in successful_ids
            if (refreshed := db.get_board(board_id)) is not None
            and refreshed.board_status in POLLABLE
        ]
        if not second_boards:
            print(
                "FAIL: no board succeeded in the first poll run.",
                file=sys.stderr,
            )
            return 1

        sample_before = sample_first_discovered(db)
        # Ensure last_seen_at can actually advance at SQLite's second precision.
        await asyncio.sleep(args.poll_gap_seconds)

        second = await engine.poll_boards(second_boards)
        print("\nPoll run 2")
        print(json.dumps(report_summary(second), indent=2))

        after = job_metrics(db)
        runs_after = len(db.list_search_runs())
        sample_after = sample_first_discovered(db)

        first_discovered_preserved = True
        if sample_before is not None:
            row = db.conn.execute(
                "SELECT first_discovered_at FROM jobs WHERE id = ?",
                (sample_before["id"],),
            ).fetchone()
            first_discovered_preserved = (
                row is not None
                and row["first_discovered_at"]
                == sample_before["first_discovered_at"]
            )

        final = {
            "database": str(database_path),
            "boards_selected": len(selected),
            "boards_polled_run_1": first.boards_polled,
            "boards_succeeded_run_1": first.boards_succeeded,
            "boards_polled_run_2": second.boards_polled,
            "boards_succeeded_run_2": second.boards_succeeded,
            "poll_1": {
                "jobs_retrieved": first.jobs_retrieved,
                "new_jobs": first.new_jobs,
                "updated_jobs": first.updated_jobs,
                "unobserved_jobs": first.unobserved_jobs,
            },
            "poll_2": {
                "jobs_retrieved": second.jobs_retrieved,
                "new_jobs": second.new_jobs,
                "updated_jobs": second.updated_jobs,
                "unobserved_jobs": second.unobserved_jobs,
            },
            "jobs_before": before,
            "jobs_after": after,
            "search_runs_before": runs_before,
            "search_runs_after": runs_after,
            "search_runs_added": runs_after - runs_before,
            "sample_first_discovered_preserved": first_discovered_preserved,
            "completed_at": utc_now().isoformat(),
        }
        print("\nIncremental double-poll summary")
        print(json.dumps(final, indent=2))

        if first.boards_succeeded < args.minimum_boards:
            print(
                f"FAIL: {first.boards_succeeded} boards succeeded; "
                f"minimum is {args.minimum_boards}.",
                file=sys.stderr,
            )
            return 1
        if after["duplicate_rows"] != 0:
            print(
                f"FAIL: {after['duplicate_rows']} duplicate job rows found.",
                file=sys.stderr,
            )
            return 1
        if not first_discovered_preserved:
            print(
                "FAIL: first_discovered_at changed across polls.",
                file=sys.stderr,
            )
            return 1
        if sample_after is None and after["total_jobs"] > 0:
            print("FAIL: jobs disappeared unexpectedly.", file=sys.stderr)
            return 1

        print(
            "PASS: double polling is incremental with zero duplicate job rows "
            f"({first.jobs_retrieved} then {second.jobs_retrieved} jobs retrieved; "
            f"{after['total_jobs']} unique rows)."
        )
        return 0
    finally:
        db.close()


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--db",
        default="data/openhire.db",
        help="SQLite database path (default: data/openhire.db)",
    )
    parser.add_argument("--max-boards", type=int, default=8)
    parser.add_argument("--minimum-boards", type=int, default=5)
    parser.add_argument("--max-concurrency", type=int, default=6)
    parser.add_argument("--per-host-concurrency", type=int, default=2)
    parser.add_argument("--max-retries", type=int, default=2)
    parser.add_argument("--timeout", type=float, default=30.0)
    parser.add_argument("--poll-gap-seconds", type=float, default=1.2)
    return parser.parse_args()


if __name__ == "__main__":
    raise SystemExit(asyncio.run(run(parse_args())))
