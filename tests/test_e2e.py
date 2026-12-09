"""Deterministic end-to-end test for the complete V1 pipeline.

The test drives the real orchestrator and every production component:

    harvest -> live board validation -> poll -> match -> verify -> export

All outbound HTTP is intercepted with recorded fixtures in
``tests/fixtures/e2e`` so the test is deterministic, offline, and fast. Nothing
about the submitted counts is stubbed: discovery, validation, normalization,
incremental persistence, matching, link classification, and Excel generation all
run through their real code paths.
"""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import respx
from openpyxl import load_workbook

from openhire.database import Database
from openhire.harvesting import HarvestReport, harvest_all
from openhire.models import (
    ApplicationLinkStatus,
    BoardStatus,
    MatchCategory,
    SearchProfile,
)
from openhire.orchestrator import Orchestrator

FIXTURES = Path(__file__).parent / "fixtures" / "e2e"

CC_COLLINFO = "https://index.commoncrawl.org/collinfo.json"
CC_INDEX = "https://cc.test/CC-TEST-index"
WAYBACK_CDX = "https://web.archive.org/cdx/search/cdx"

LEVER_API = "https://api.lever.co/v0/postings/backendco?mode=json"
LEVER_GONE_API = "https://api.lever.co/v0/postings/goneco?mode=json"
GREENHOUSE_API = (
    "https://boards-api.greenhouse.io/v1/boards/dataco/jobs?content=true"
)
ASHBY_API = "https://api.ashbyhq.com/posting-api/job-board/cloudco"

LEVER_APPLY = "https://jobs.lever.co/backendco/lev-backend-intern/apply"
GREENHOUSE_APPLY = "https://boards.greenhouse.io/dataco/jobs/201"
ASHBY_APPLY = (
    "https://jobs.ashbyhq.com/cloudco/ash-backend-intern/application"
)

CORE_TABLES = {"company_boards", "jobs", "search_runs"}


def _json(name: str) -> object:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def _text(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


def _settings(output_dir: Path) -> dict:
    """Settings with retries and delays disabled for a fast, offline test."""

    return {
        "http": {
            "timeout_seconds": 5,
            "max_connections": 8,
            "max_connections_per_host": 2,
            "max_retries": 0,
            "backoff_base_seconds": 0.0,
            "backoff_max_seconds": 0.0,
            "jitter_seconds": 0.0,
            "follow_redirects": True,
        },
        "discovery": {
            "sources": {
                "common_crawl": True,
                "wayback": True,
                "github": True,
            }
        },
        "validation": {
            "timeout_seconds": 5,
            "max_concurrency": 4,
            "per_host_concurrency": 2,
            "max_retries": 0,
            "backoff_base_seconds": 0.0,
            "backoff_max_seconds": 0.0,
            "jitter_seconds": 0.0,
            "follow_redirects": True,
        },
        "polling": {
            "max_boards_per_run": 50,
            "per_host_concurrency": 2,
            "active_interval_hours": 12,
            "normal_interval_hours": 24,
            "empty_interval_hours": 60,
        },
        "matching": {"minimum_export_category": "possible_match"},
        "application_links": {
            "verification_method": "httpx",
            "timeout_seconds": 5,
            "max_retries": 0,
            "follow_redirects": True,
        },
        "export": {
            "output_dir": str(output_dir),
            "filename_pattern": "OpenHire_{role}_{location}_{date}.xlsx",
        },
        "llm_judge": {"enabled": False},
    }


async def _recorded_harvest(
    *, platforms, sources, settings
) -> HarvestReport:
    """Run real harvesting with zero delays against recorded HTTP fixtures."""

    return await harvest_all(
        platforms=platforms,
        sources=sources,
        settings=settings,
        github_seed_sources=[str(FIXTURES / "github_seeds.txt")],
        common_crawl_max_collections=1,
        common_crawl_max_records=20,
        common_crawl_max_pages=1,
        wayback_max_records=20,
        wayback_max_pages=1,
        wayback_page_size=20,
        request_delay_seconds=0.0,
        timeout=5.0,
        max_retries=0,
    )


def _register_fixtures() -> None:
    respx.get(CC_COLLINFO).mock(
        return_value=httpx.Response(
            200, json=[{"id": "CC-TEST", "cdx-api": CC_INDEX}]
        )
    )
    respx.get(CC_INDEX).mock(
        return_value=httpx.Response(
            200, text=_text("common_crawl_index.jsonl")
        )
    )
    respx.get(WAYBACK_CDX).mock(
        return_value=httpx.Response(200, json=_json("wayback_cdx.json"))
    )

    respx.get(LEVER_API).mock(
        return_value=httpx.Response(200, json=_json("lever_jobs.json"))
    )
    respx.get(LEVER_GONE_API).mock(return_value=httpx.Response(404))
    respx.get(GREENHOUSE_API).mock(
        return_value=httpx.Response(200, json=_json("greenhouse_jobs.json"))
    )
    respx.get(ASHBY_API).mock(
        return_value=httpx.Response(200, json=_json("ashby_jobs.json"))
    )
    respx.get(f"{ASHBY_API}?includeCompensation=true").mock(
        return_value=httpx.Response(200, json=_json("ashby_jobs.json"))
    )

    respx.get(LEVER_APPLY).mock(
        return_value=httpx.Response(200, text=_text("lever_apply.html"))
    )
    respx.get(GREENHOUSE_APPLY).mock(
        return_value=httpx.Response(200, text=_text("greenhouse_apply.html"))
    )
    respx.get(ASHBY_APPLY).mock(
        return_value=httpx.Response(200, text=_text("ashby_apply.html"))
    )


@respx.mock
async def test_full_pipeline_from_harvest_to_excel(tmp_path: Path) -> None:
    _register_fixtures()
    db = Database(":memory:")
    try:
        orchestrator = Orchestrator(
            db,
            _settings(tmp_path / "output"),
            harvest_runner=_recorded_harvest,
        )

        # 1. Harvest from three independent sources and validate live boards.
        harvest = await orchestrator.harvest(
            platforms=["lever", "greenhouse", "ashby"]
        )

        assert harvest.candidates_found == 4
        assert harvest.candidates_persisted == 4
        assert harvest.candidates_validated == 4
        assert harvest.validation_status_counts == {"active": 3, "invalid": 1}
        assert harvest.registry_boards == 4
        assert harvest.registry_active_boards == 3
        assert harvest.registry_empty_boards == 0
        assert harvest.errors == {}
        assert harvest.status == "completed"

        lever_board = db.get_board_by_identifier("lever", "backendco")
        greenhouse_board = db.get_board_by_identifier("greenhouse", "dataco")
        ashby_board = db.get_board_by_identifier("ashby", "cloudco")
        gone_board = db.get_board_by_identifier("lever", "goneco")

        assert lever_board is not None
        assert greenhouse_board is not None
        assert ashby_board is not None
        assert gone_board is not None

        assert lever_board.board_status is BoardStatus.ACTIVE
        assert greenhouse_board.board_status is BoardStatus.ACTIVE
        assert ashby_board.board_status is BoardStatus.ACTIVE
        assert gone_board.board_status is BoardStatus.INVALID

        # Provenance is preserved and every source contributes a board.
        sources = {
            lever_board.discovery_source,
            greenhouse_board.discovery_source,
            ashby_board.discovery_source,
        }
        assert sources == {"common_crawl", "wayback", "github"}
        assert lever_board.metadata.get("provenance")
        assert gone_board.metadata.get("error")

        # 2. Poll the validated boards and persist normalized jobs.
        poll = await orchestrator.poll(
            platforms=["lever", "greenhouse", "ashby"]
        )

        assert poll.selected_boards == 3
        assert poll.report.boards_polled == 3
        assert poll.report.boards_failed == 0
        assert poll.report.jobs_retrieved == 4
        assert poll.report.new_jobs == 4
        assert poll.status == "completed"
        assert db.count_jobs() == 4

        # A second forced poll is incremental: no duplicate jobs appear.
        second_poll = await orchestrator.poll(
            platforms=["lever", "greenhouse", "ashby"], force=True
        )
        assert second_poll.report.new_jobs == 0
        assert second_poll.report.unchanged_jobs == 4
        assert db.count_jobs() == 4

        # 3. Match, verify application links, and export the workbook.
        profile = SearchProfile(
            role="Backend Developer Intern",
            locations=["India"],
            skills=["Python", "FastAPI", "SQL", "REST APIs"],
            employment_types=["Internship"],
        )
        output_path = tmp_path / "OpenHire_Backend_Developer_Intern_India.xlsx"

        result = await orchestrator.search(
            profile,
            platforms=["lever", "greenhouse", "ashby"],
            verify_links=True,
            output_path=output_path,
        )

        assert result.boards_considered == 4
        assert result.jobs_considered == 4
        assert result.match_counts["strong_match"] == 3
        assert result.match_counts["not_relevant"] == 1
        assert result.relevant_jobs == 3
        assert result.application_links_checked == 3
        assert result.application_link_status_counts == {
            "verified": 2,
            "same_page_application": 1,
        }
        assert result.unresolved_links == 0
        assert result.failed_requests == 0
        assert result.status == "completed"

        # Jobs are persisted with matching and verification state.
        lever_job = db.get_job_by_external_id(
            lever_board.id, "lev-backend-intern"
        )
        greenhouse_job = db.get_job_by_external_id(greenhouse_board.id, "201")
        ashby_job = db.get_job_by_external_id(
            ashby_board.id, "ash-backend-intern"
        )
        assert lever_job is not None
        assert greenhouse_job is not None
        assert ashby_job is not None

        assert lever_job.match_category is MatchCategory.STRONG_MATCH
        assert lever_job.application_status is ApplicationLinkStatus.VERIFIED
        assert greenhouse_job.application_status is (
            ApplicationLinkStatus.SAME_PAGE_APPLICATION
        )
        assert ashby_job.application_status is ApplicationLinkStatus.VERIFIED
        assert lever_job.last_verified_at is not None

        jobs = db.list_jobs()
        assert len(jobs) == 4
        assert all((job.description or "").strip() for job in jobs)
        assert all((job.application_url or "").strip() for job in jobs)

        # 4. The workbook contains exactly the four required worksheets.
        workbook_path = Path(result.output_path)
        assert workbook_path.exists()
        workbook = load_workbook(workbook_path)
        assert workbook.sheetnames == [
            "Relevant Jobs",
            "Companies Discovered",
            "Search Log",
            "Extraction Issues",
        ]

        relevant_rows = list(
            workbook["Relevant Jobs"].iter_rows(min_row=2, values_only=True)
        )
        assert len(relevant_rows) == 3
        assert {row[3] for row in relevant_rows} == {
            "Backend Developer Intern",
            "Backend Engineering Intern",
        }
        assert {row[12] for row in relevant_rows} == {
            "verified",
            "same_page_application",
        }
        assert all((row[8] or "").strip() for row in relevant_rows)
        assert all((row[10] or "").strip() for row in relevant_rows)
        assert all((row[11] or "").strip() for row in relevant_rows)

        company_rows = list(
            workbook["Companies Discovered"].iter_rows(
                min_row=2, values_only=True
            )
        )
        assert len(company_rows) == 4
        assert {row[9] for row in company_rows} == {"active", "invalid"}

        search_log = list(
            workbook["Search Log"].iter_rows(min_row=2, values_only=True)
        )
        assert len(search_log) >= 4
        assert {row[1] for row in search_log} == {
            "harvest",
            "polling",
            "search",
        }

        issue_rows = list(
            workbook["Extraction Issues"].iter_rows(
                min_row=2, values_only=True
            )
        )
        assert any(row[0] == "goneco" for row in issue_rows)

        # 5. The persistent schema remains exactly the three V1 core tables.
        tables = {
            row[0]
            for row in db.conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        }
        assert tables - {"sqlite_sequence"} == CORE_TABLES

        # 6. Employment-type filtering rejects Internship roles when only Full-time is requested.
        fulltime_only = SearchProfile(
            role="Backend Developer Intern",
            locations=["India"],
            skills=["Python", "FastAPI", "SQL", "REST APIs"],
            employment_types=["Full-time"],
        )
        ft_result = await orchestrator.search(
            fulltime_only,
            platforms=["lever", "greenhouse", "ashby"],
            verify_links=False,
            output_path=tmp_path / "fulltime_only.xlsx",
        )
        assert ft_result.relevant_jobs == 0
    finally:
        db.close()
