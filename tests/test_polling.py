from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone

import httpx

from openhire.ats import LeverAdapter
from openhire.database import Database
from openhire.models import BoardStatus, CandidateBoard, CompanyBoard
from openhire.polling import PollingEngine

UTC = timezone.utc
T0 = datetime(2026, 1, 1, 10, 0, tzinfo=UTC)


def create_board(
    db: Database,
    identifier: str = "acme",
    *,
    platform: str = "lever",
    status: BoardStatus = BoardStatus.ACTIVE,
) -> CompanyBoard:
    board_url = f"https://jobs.lever.co/{identifier}"
    board_id = db.upsert_candidate_board(
        CandidateBoard(
            ats_platform=platform,
            board_identifier=identifier,
            candidate_url=board_url,
            discovery_source="unit_test",
            source_url=board_url,
            discovered_at=datetime(2025, 12, 1, tzinfo=UTC),
        )
    )
    db.update_board_validation(
        board_id,
        status,
        validated_at=datetime(2025, 12, 2, tzinfo=UTC),
    )
    board = db.get_board(board_id)
    assert board is not None
    return board


def lever_job(
    job_id: str,
    title: str,
    *,
    location: str = "Remote",
    description: str | None = None,
) -> dict:
    return {
        "id": job_id,
        "text": title,
        "categories": {"location": location, "commitment": "Full-time"},
        "descriptionPlain": description or f"{title} description",
        "hostedUrl": f"https://jobs.lever.co/acme/{job_id}",
        "applyUrl": f"https://jobs.lever.co/acme/{job_id}/apply",
        "workplaceType": "remote",
        "createdAt": 1710000000123,
    }


def build_engine(
    db: Database,
    *,
    max_retries: int = 0,
    per_host_concurrency: int = 2,
    max_concurrency: int = 8,
    **overrides,
) -> PollingEngine:
    adapter = LeverAdapter(
        timeout=2.0,
        max_retries=max_retries,
        backoff_base=0.0,
        backoff_max=0.0,
        jitter=0.0,
    )
    options = {
        "adapters": {"lever": adapter},
        "timeout": 2.0,
        "max_concurrency": max_concurrency,
        "per_host_concurrency": per_host_concurrency,
        "max_retries": max_retries,
        "backoff_base": 0.0,
        "backoff_max": 0.0,
        "jitter": 0.0,
        "active_interval_hours": 6.0,
        "normal_interval_hours": 24.0,
        "empty_interval_hours": 60.0,
        "failure_backoff_base_hours": 6.0,
        "failure_backoff_max_hours": 168.0,
        "failure_jitter_hours": 0.0,
    }
    options.update(overrides)
    return PollingEngine(db, **options)


def static_handler(payload: object, status_code: int = 200):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status_code, json=payload)

    return handler


async def test_two_polls_are_idempotent_and_advance_last_seen() -> None:
    db = Database(":memory:")
    try:
        board = create_board(db)
        payload = [
            lever_job("job-1", "Backend Engineer"),
            lever_job("job-2", "Product Designer"),
        ]
        engine = build_engine(db, max_retries=0)
        transport = httpx.MockTransport(static_handler(payload))

        async with httpx.AsyncClient(transport=transport) as client:
            first = await engine.poll_boards([board], now=T0, client=client)
            assert first.boards_polled == 1
            assert first.boards_succeeded == 1
            assert first.new_jobs == 2
            assert first.updated_jobs == 0
            assert db.count_jobs() == 2

            before = {
                job.external_job_id: job
                for job in db.list_jobs(company_board_id=board.id)
            }
            first_discovered = before["job-1"].first_discovered_at
            assert first_discovered is not None

            later = T0 + timedelta(hours=1)
            second = await engine.poll_boards([board], now=later, client=client)

        assert second.new_jobs == 0
        assert second.updated_jobs == 0
        assert second.unchanged_jobs == 2
        assert second.unobserved_jobs == 0
        assert db.count_jobs() == 2

        after = {
            job.external_job_id: job
            for job in db.list_jobs(company_board_id=board.id)
        }
        assert len(after) == 2
        assert set(after) == {"job-1", "job-2"}
        assert after["job-1"].first_discovered_at == first_discovered
        assert after["job-1"].last_seen_at == later

        # Every polling run is retained in search history.
        runs = db.list_search_runs()
        assert len(runs) == 2
        assert all(run.search_type == "polling" for run in runs)
        assert runs[-1].boards_polled == 1
        assert runs[-1].new_jobs_found == 0

        # A new-jobs poll schedules the recent-activity interval, and a steady
        # poll schedules the normal active interval.
        refreshed = db.get_board(board.id)
        assert refreshed is not None
        assert refreshed.board_status is BoardStatus.ACTIVE
        assert refreshed.next_poll_at == later + timedelta(hours=24)
        assert refreshed.consecutive_failures == 0

        assert (
            db.select_boards_due_for_polling(now=later + timedelta(minutes=30))
            == []
        )
        due = db.select_boards_due_for_polling(now=later + timedelta(hours=25))
        assert [candidate.id for candidate in due] == [board.id]
    finally:
        db.close()


async def test_changed_new_and_disappeared_jobs_are_handled_incrementally() -> None:
    db = Database(":memory:")
    try:
        board = create_board(db)
        state = {
            "payload": [
                lever_job("job-a", "Backend Engineer", location="Bengaluru"),
                lever_job("job-b", "QA Engineer", location="Remote"),
            ]
        }

        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json=state["payload"])

        engine = build_engine(db)
        transport = httpx.MockTransport(handler)

        async with httpx.AsyncClient(transport=transport) as client:
            await engine.poll_boards([board], now=T0, client=client)
            original_a = db.get_job_by_external_id(board.id, "job-a")
            original_b = db.get_job_by_external_id(board.id, "job-b")
            assert original_a is not None and original_b is not None
            first_discovered_a = original_a.first_discovered_at
            b_last_seen = original_b.last_seen_at

            # Second poll: job-a changes, job-c is new, job-b disappears.
            state["payload"] = [
                lever_job(
                    "job-a",
                    "Senior Backend Engineer",
                    location="Remote",
                    description="Updated and expanded responsibilities",
                ),
                lever_job("job-c", "Data Engineer", location="Berlin"),
            ]
            t1 = T0 + timedelta(hours=1)
            second = await engine.poll_boards([board], now=t1, client=client)

            assert second.new_jobs == 1
            assert second.updated_jobs == 1
            assert second.unobserved_jobs == 1
            assert second.unchanged_jobs == 0
            assert db.count_jobs() == 3

            updated_a = db.get_job_by_external_id(board.id, "job-a")
            missing_b = db.get_job_by_external_id(board.id, "job-b")
            assert updated_a is not None and missing_b is not None
            assert updated_a.job_title == "Senior Backend Engineer"
            assert updated_a.description == "Updated and expanded responsibilities"
            assert updated_a.locations == ["Remote"]
            assert updated_a.first_discovered_at == first_discovered_a
            assert updated_a.last_seen_at == t1

            # A single missed poll must never close the job.
            assert missing_b.job_status != "closed"
            assert missing_b.last_seen_at == b_last_seen
            assert missing_b.raw_data is not None
            assert missing_b.raw_data["_openhire_poll"]["missed_polls"] == 1

            # Third poll without changes keeps the job open and increments the
            # missed counter rather than deleting or closing it.
            t2 = T0 + timedelta(hours=2)
            third = await engine.poll_boards([board], now=t2, client=client)
            assert third.new_jobs == 0
            assert third.updated_jobs == 0
            assert third.unchanged_jobs == 2
            assert third.unobserved_jobs == 1
            still_missing_b = db.get_job_by_external_id(board.id, "job-b")
            assert still_missing_b is not None
            assert still_missing_b.job_status != "closed"
            assert (
                still_missing_b.raw_data["_openhire_poll"]["missed_polls"] == 2
            )

            # Reappearance resets the unobserved counter and advances last-seen.
            state["payload"] = [
                lever_job(
                    "job-a",
                    "Senior Backend Engineer",
                    location="Remote",
                    description="Updated and expanded responsibilities",
                ),
                lever_job("job-b", "QA Engineer", location="Remote"),
                lever_job("job-c", "Data Engineer", location="Berlin"),
            ]
            t3 = T0 + timedelta(hours=3)
            fourth = await engine.poll_boards([board], now=t3, client=client)
            assert fourth.new_jobs == 0
            assert fourth.updated_jobs == 0
            assert fourth.unchanged_jobs == 3
            assert fourth.unobserved_jobs == 0

            reappeared_b = db.get_job_by_external_id(board.id, "job-b")
            assert reappeared_b is not None
            assert reappeared_b.last_seen_at == t3
            assert reappeared_b.raw_data["_openhire_poll"]["missed_polls"] == 0
            assert "reappeared_at" in reappeared_b.raw_data["_openhire_poll"]

        rows = db.list_jobs(company_board_id=board.id)
        identities = [job.external_job_id for job in rows]
        assert len(rows) == 3
        assert sorted(identities) == ["job-a", "job-b", "job-c"]
        assert len(set(identities)) == len(identities)
    finally:
        db.close()


async def test_empty_board_schedules_longer_interval() -> None:
    db = Database(":memory:")
    try:
        board = create_board(db)
        engine = build_engine(db)
        transport = httpx.MockTransport(static_handler([]))

        async with httpx.AsyncClient(transport=transport) as client:
            report = await engine.poll_boards([board], now=T0, client=client)

        result = report.results[0]
        assert result.board_status is BoardStatus.EMPTY
        assert result.jobs_retrieved == 0
        assert result.error is None

        refreshed = db.get_board(board.id)
        assert refreshed is not None
        assert refreshed.board_status is BoardStatus.EMPTY
        assert refreshed.next_poll_at == T0 + timedelta(hours=60)
        assert refreshed.consecutive_failures == 0
    finally:
        db.close()


async def test_one_failed_board_does_not_abort_the_run() -> None:
    db = Database(":memory:")
    try:
        failing = create_board(db, "board-1")
        healthy = create_board(db, "board-2")

        def handler(request: httpx.Request) -> httpx.Response:
            if "board-1" in str(request.url):
                return httpx.Response(500)
            return httpx.Response(
                200, json=[lever_job("job-1", "Backend Engineer")]
            )

        engine = build_engine(db)
        transport = httpx.MockTransport(handler)

        async with httpx.AsyncClient(transport=transport) as client:
            report = await engine.poll_boards(
                [failing, healthy], now=T0, client=client
            )

            assert report.boards_polled == 2
            assert report.boards_succeeded == 1
            assert report.boards_failed == 1
            assert report.new_jobs == 1

            failed_result = next(
                result
                for result in report.results
                if result.board_id == failing.id
            )
            healthy_result = next(
                result
                for result in report.results
                if result.board_id == healthy.id
            )
            assert failed_result.board_status is (
                BoardStatus.TEMPORARILY_UNAVAILABLE
            )
            assert failed_result.error is not None
            assert failed_result.next_poll_at == T0 + timedelta(hours=6)
            assert healthy_result.board_status is BoardStatus.ACTIVE

            # The healthy board's jobs were persisted despite the other failure.
            assert db.count_jobs(company_board_id=healthy.id) == 1

            run = db.list_search_runs()[-1]
            assert run.status == "completed_with_errors"
            assert run.failed_requests == 1
            assert run.boards_polled == 2

            failed_board = db.get_board(failing.id)
            assert failed_board is not None
            assert failed_board.board_status is (
                BoardStatus.TEMPORARILY_UNAVAILABLE
            )
            assert failed_board.consecutive_failures == 1
            assert failed_board.last_polled_at == T0

            # A repeated failure increases exponential backoff.
            later = T0 + timedelta(hours=7)
            refreshed = db.get_board(failing.id)
            assert refreshed is not None
            second = await engine.poll_boards(
                [refreshed], now=later, client=client
            )
            assert second.boards_failed == 1
            assert second.results[0].next_poll_at == later + timedelta(hours=12)

            failed_board = db.get_board(failing.id)
            assert failed_board is not None
            assert failed_board.consecutive_failures == 2
    finally:
        db.close()


async def test_invalid_board_is_not_polled_again() -> None:
    db = Database(":memory:")
    try:
        board = create_board(db)
        engine = build_engine(db)
        transport = httpx.MockTransport(static_handler({}, status_code=404))

        async with httpx.AsyncClient(transport=transport) as client:
            report = await engine.poll_boards([board], now=T0, client=client)

        result = report.results[0]
        assert result.board_status is BoardStatus.INVALID
        assert result.error is not None

        refreshed = db.get_board(board.id)
        assert refreshed is not None
        assert refreshed.board_status is BoardStatus.INVALID
        assert refreshed.consecutive_failures == 1

        # Invalid boards leave the pollable set, so future scheduled runs skip
        # them automatically.
        assert (
            db.select_boards_due_for_polling(now=T0 + timedelta(days=30)) == []
        )
    finally:
        db.close()


async def test_rate_limited_board_is_classified_and_rescheduled() -> None:
    db = Database(":memory:")
    try:
        board = create_board(db)
        engine = build_engine(db)
        transport = httpx.MockTransport(
            static_handler({}, status_code=429)
        )

        async with httpx.AsyncClient(transport=transport) as client:
            report = await engine.poll_boards([board], now=T0, client=client)

        result = report.results[0]
        assert result.board_status is BoardStatus.RATE_LIMITED
        assert result.http_status == 429
        assert result.next_poll_at == T0 + timedelta(hours=6)

        refreshed = db.get_board(board.id)
        assert refreshed is not None
        assert refreshed.board_status is BoardStatus.RATE_LIMITED
        assert refreshed.consecutive_failures == 1
    finally:
        db.close()


async def test_per_host_concurrency_is_bounded() -> None:
    db = Database(":memory:")
    try:
        boards = [
            create_board(db, f"board-{index}") for index in range(4)
        ]
        active = 0
        peak = 0

        async def handler(request: httpx.Request) -> httpx.Response:
            nonlocal active, peak
            active += 1
            peak = max(peak, active)
            await asyncio.sleep(0.02)
            active -= 1
            return httpx.Response(
                200, json=[lever_job("job-1", "Backend Engineer")]
            )

        engine = build_engine(
            db, max_concurrency=8, per_host_concurrency=2
        )
        transport = httpx.MockTransport(handler)

        async with httpx.AsyncClient(transport=transport) as client:
            report = await engine.poll_boards(boards, now=T0, client=client)

        assert report.boards_succeeded == 4
        assert peak <= 2
        assert peak >= 2
        assert db.count_jobs() == 4
    finally:
        db.close()


async def test_unexpected_adapter_exception_is_isolated() -> None:
    db = Database(":memory:")
    try:
        broken = create_board(db, "broken")
        healthy = create_board(db, "healthy")

        class FlakyAdapter(LeverAdapter):
            async def fetch_jobs(self, board, *, client=None):
                if board.board_identifier == "broken":
                    raise RuntimeError("adapter exploded")
                return await super().fetch_jobs(board, client=client)

        adapter = FlakyAdapter(
            timeout=2.0,
            max_retries=0,
            backoff_base=0.0,
            backoff_max=0.0,
            jitter=0.0,
        )
        engine = build_engine(db, adapters={"lever": adapter})
        transport = httpx.MockTransport(
            static_handler([lever_job("job-1", "Backend Engineer")])
        )

        async with httpx.AsyncClient(transport=transport) as client:
            report = await engine.poll_boards(
                [broken, healthy], now=T0, client=client
            )

        assert report.boards_failed == 1
        assert report.boards_succeeded == 1
        failed = next(
            result for result in report.results if result.board_id == broken.id
        )
        assert failed.board_status is BoardStatus.TEMPORARILY_UNAVAILABLE
        assert "adapter exploded" in (failed.error or "")
        assert db.count_jobs(company_board_id=healthy.id) == 1
        polled_job = db.list_jobs(company_board_id=healthy.id)[0]
        assert polled_job.job_status == "active"
    finally:
        db.close()


async def test_two_tier_regional_polling_schedules_and_tags_metadata() -> None:
    db = Database(":memory:")
    try:
        india_board = create_board(db, "india-co")
        global_board = create_board(db, "global-co")
        other_board = create_board(db, "berlin-co")
        france_board = create_board(db, "france-co")
        empty_board = create_board(db, "empty-co")

        payloads = {
            "india-co": [lever_job("j1", "Backend Engineer", location="Bengaluru, India")],
            "global-co": [lever_job("j2", "Python Engineer", location="Remote, Global")],
            "berlin-co": [lever_job("j3", "Backend Engineer", location="Berlin, Germany")],
            "france-co": [lever_job("j4", "Engineer", location="Anywhere in France")],
            "empty-co": [],
        }

        def handler(request: httpx.Request) -> httpx.Response:
            slug = request.url.path.rsplit("/", 1)[-1]
            return httpx.Response(200, json=payloads[slug])

        engine = build_engine(
            db,
            active_interval_hours=12.0,
            normal_interval_hours=24.0,
            non_priority_interval_hours=168.0,
            empty_interval_hours=60.0,
            priority_regions=["India", "Bengaluru", "Remote", "Remote Global"],
        )
        transport = httpx.MockTransport(handler)
        async with httpx.AsyncClient(transport=transport) as client:
            report = await engine.poll_boards(
                [india_board, global_board, other_board, france_board, empty_board],
                now=T0,
                client=client,
            )

        by_ident = {res.board_identifier: res for res in report.results}
        assert by_ident["india-co"].poll_tier == "target_region"
        assert by_ident["global-co"].poll_tier == "target_region"
        assert by_ident["berlin-co"].poll_tier == "other_region"
        assert by_ident["france-co"].poll_tier == "other_region"
        assert by_ident["empty-co"].poll_tier == "empty"
        assert report.tier_counts == {
            "target_region": 2,
            "other_region": 2,
            "empty": 1,
        }

        assert db.get_board(india_board.id).next_poll_at == T0 + timedelta(hours=12)
        assert db.get_board(india_board.id).metadata.get("poll_tier") == "target_region"
        assert db.get_board(global_board.id).next_poll_at == T0 + timedelta(hours=12)
        assert db.get_board(other_board.id).next_poll_at == T0 + timedelta(hours=168)
        assert db.get_board(other_board.id).metadata.get("poll_tier") == "other_region"
        assert db.get_board(france_board.id).next_poll_at == T0 + timedelta(hours=168)
        assert db.get_board(empty_board.id).next_poll_at == T0 + timedelta(hours=60)
        assert db.get_board(empty_board.id).metadata.get("poll_tier") == "empty"
    finally:
        db.close()
