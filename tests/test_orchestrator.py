from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

from openpyxl import load_workbook

from openhire.board_validator import BoardValidationResult
from openhire.database import Database
from openhire.harvesting import HarvestReport, HarvestSourceResult
from openhire.models import (
    ApplicationLinkCheck,
    ApplicationLinkStatus,
    BoardStatus,
    CandidateBoard,
    MatchCategory,
    NormalizedJob,
    SearchProfile,
    utc_now,
)
from openhire.orchestrator import Orchestrator
from openhire.polling import BoardPollResult, PollRunReport

UTC = timezone.utc
T0 = datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)
T1 = datetime(2026, 1, 2, 3, 4, 12, tzinfo=UTC)


def make_candidate(
    identifier: str,
    *,
    platform: str = "lever",
    source: str = "common_crawl",
) -> CandidateBoard:
    return CandidateBoard(
        ats_platform=platform,
        board_identifier=identifier,
        candidate_url=f"https://jobs.lever.co/{identifier}",
        discovery_source=source,
        source_url=f"https://jobs.lever.co/{identifier}",
        discovered_at=T0,
    )


def create_board(
    db: Database,
    identifier: str,
    *,
    platform: str = "lever",
    status: BoardStatus = BoardStatus.ACTIVE,
    next_poll_at: datetime | None = None,
) -> int:
    board_id = db.upsert_candidate_board(
        CandidateBoard(
            ats_platform=platform,
            board_identifier=identifier,
            candidate_url=f"https://jobs.lever.co/{identifier}",
            discovery_source="unit_test",
            discovered_at=T0,
        )
    )
    db.update_board_validation(board_id, status, validated_at=T0)
    if next_poll_at is not None:
        db.update_board_polling_state(
            board_id, last_polled_at=T0, next_poll_at=next_poll_at
        )
    return board_id


def add_job(
    db: Database,
    board_id: int,
    external_id: str,
    *,
    title: str,
    description: str,
    locations: list[str],
    employment_type: str = "Internship",
    skills: list[str] | None = None,
) -> int:
    return db.upsert_job(
        NormalizedJob(
            company_board_id=board_id,
            external_job_id=external_id,
            job_title=title,
            description=description,
            locations=locations,
            employment_type=employment_type,
            skills=skills or [],
            job_posting_url=f"https://jobs.lever.co/acme/{external_id}",
            application_url=f"https://jobs.lever.co/acme/{external_id}/apply",
            job_status="open",
            first_discovered_at=T0,
        )
    )


class FakeHarvestRunner:
    def __init__(self, report: HarvestReport) -> None:
        self.report = report
        self.calls: list[dict] = []

    async def __call__(self, **kwargs):
        self.calls.append(kwargs)
        return self.report


class FakeValidator:
    def __init__(self, results: list[BoardValidationResult]) -> None:
        self.results = results
        self.seen: list[CandidateBoard] = []

    async def validate_candidates(self, candidates):
        self.seen = list(candidates)
        selected = {
            (candidate.ats_platform, candidate.board_identifier)
            for candidate in self.seen
        }
        return [
            result
            for result in self.results
            if (
                result.candidate.ats_platform,
                result.candidate.board_identifier,
            )
            in selected
        ]


class FakePollingEngine:
    max_boards_per_run = 10

    def __init__(self) -> None:
        self.calls: list[list] = []

    async def poll_boards(self, boards, **_kwargs):
        board_list = list(boards)
        self.calls.append(board_list)
        results = [
            BoardPollResult(
                board_id=board.id or 0,
                ats_platform=board.ats_platform,
                board_identifier=board.board_identifier,
                board_status=BoardStatus.ACTIVE,
                http_status=200,
                jobs_retrieved=2,
                new_jobs=1,
            )
            for board in board_list
        ]
        return PollRunReport(
            started_at=T0,
            completed_at=T1,
            results=results,
            search_run_id=123,
        )


class FakeLinkVerifier:
    def __init__(self) -> None:
        self.calls: list[tuple[str | None, list[NormalizedJob]]] = []

    async def verify_jobs(
        self, jobs, *, ats_platform=None, raw_jobs=None, client=None
    ):
        job_list = list(jobs)
        self.calls.append((ats_platform, job_list))
        return [
            ApplicationLinkCheck(
                job_posting_url=job.job_posting_url,
                application_url=job.application_url,
                application_status=ApplicationLinkStatus.VERIFIED,
                verification_status="verified",
                http_status=200,
                final_url=job.application_url,
                verified_at=T1,
            )
            for job in job_list
        ]


async def test_harvest_persists_validated_boards_and_a_search_run() -> None:
    db = Database(":memory:")
    try:
        acme = make_candidate("acme")
        gone = make_candidate("gone", platform="ashby", source="wayback")
        report = HarvestReport(
            source_results=[
                HarvestSourceResult(
                    source_name="common_crawl",
                    candidates=[acme],
                    records_seen=4,
                ),
                HarvestSourceResult(
                    source_name="wayback",
                    candidates=[gone],
                    records_seen=2,
                ),
            ],
            candidates=[acme, gone],
            started_at=T0,
            completed_at=T1,
        )
        results = [
            BoardValidationResult(
                candidate=acme,
                board_status=BoardStatus.ACTIVE,
                validated_at=T1,
                board_url=acme.candidate_url,
                http_status=200,
                job_count=3,
                company_name="Acme",
            ),
            BoardValidationResult(
                candidate=gone,
                board_status=BoardStatus.INVALID,
                validated_at=T1,
                board_url=gone.candidate_url,
                http_status=404,
                error="HTTP 404",
            ),
        ]
        runner = FakeHarvestRunner(report)
        validator = FakeValidator(results)
        orchestrator = Orchestrator(
            db,
            {"discovery": {"sources": {"common_crawl": True, "wayback": True}}},
            harvest_runner=runner,
            board_validator=validator,
        )

        outcome = await orchestrator.harvest(
            platforms=["lever", "ashby"], limit=2
        )

        assert runner.calls
        assert runner.calls[0]["platforms"] == ("lever", "ashby")
        assert len(validator.seen) == 2
        assert outcome.candidates_found == 2
        assert outcome.candidates_persisted == 2
        assert outcome.candidates_validated == 2
        assert outcome.validation_status_counts == {"active": 1, "invalid": 1}
        assert outcome.registry_boards == 2
        assert outcome.registry_active_boards == 1
        assert outcome.run_id == 1

        persisted = db.get_board_by_identifier("lever", "acme")
        assert persisted is not None
        assert persisted.board_status is BoardStatus.ACTIVE
        assert persisted.company_name == "Acme"
        assert persisted.metadata.get("error") is None

        failed = db.get_board_by_identifier("ashby", "gone")
        assert failed is not None
        assert failed.board_status is BoardStatus.INVALID
        assert failed.metadata.get("error") == "HTTP 404"

        run = db.get_search_run(outcome.run_id)
        assert run is not None
        assert run.search_type == "harvest"
        assert run.candidate_boards_found == 2
        assert run.boards_validated == 2
        assert run.status == "completed"
    finally:
        db.close()


async def test_harvest_limit_bounds_validation_but_keeps_provenance() -> None:
    db = Database(":memory:")
    try:
        first = make_candidate("first", platform="lever")
        second = make_candidate("second", platform="greenhouse")
        report = HarvestReport(
            source_results=[
                HarvestSourceResult(
                    source_name="common_crawl",
                    candidates=[first, second],
                    records_seen=2,
                )
            ],
            candidates=[first, second],
            started_at=T0,
            completed_at=T1,
        )
        validator = FakeValidator(
            [
                BoardValidationResult(
                    candidate=first,
                    board_status=BoardStatus.ACTIVE,
                    validated_at=T1,
                    board_url=first.candidate_url,
                )
            ]
        )
        orchestrator = Orchestrator(
            db,
            {},
            harvest_runner=FakeHarvestRunner(report),
            board_validator=validator,
        )

        outcome = await orchestrator.harvest(limit=1)

        assert len(validator.seen) == 1
        assert outcome.candidates_persisted == 2
        assert outcome.candidates_validated == 1
        pending = db.get_board_by_identifier("greenhouse", "second")
        assert pending is not None
        assert pending.board_status is BoardStatus.PENDING_VALIDATION
    finally:
        db.close()


async def test_poll_filters_due_boards_by_platform_and_supports_force() -> None:
    db = Database(":memory:")
    try:
        lever_due = create_board(db, "lever-due", platform="lever")
        ashby_due = create_board(db, "ashby-due", platform="ashby")
        lever_future = create_board(
            db,
            "lever-future",
            platform="lever",
            next_poll_at=utc_now() + timedelta(days=2),
        )
        engine = FakePollingEngine()
        orchestrator = Orchestrator(db, {}, polling_engine=engine)

        due = await orchestrator.poll(platforms=["lever"])

        assert [board.id for board in engine.calls[-1]] == [lever_due]
        assert due.selected_boards == 1
        assert due.report.boards_polled == 1
        assert due.report.jobs_retrieved == 2
        assert due.run_id == 123
        assert due.status == "completed"

        forced = await orchestrator.poll(platforms=["lever"], force=True)

        assert {board.id for board in engine.calls[-1]} == {
            lever_due,
            lever_future,
        }
        assert forced.selected_boards == 2
        assert forced.force is True

        limited = await orchestrator.poll(
            platforms=["lever", "ashby"], force=True, limit=1
        )
        assert limited.selected_boards == 1
        assert engine.calls[-1][0].id in {lever_due, lever_future, ashby_due}
    finally:
        db.close()


async def test_search_matches_verifies_persists_and_exports(
    tmp_path,
) -> None:
    db = Database(":memory:")
    try:
        board_id = create_board(db, "acme")
        strong_id = add_job(
            db,
            board_id,
            "strong",
            title="Backend Developer Intern",
            description=(
                "Build backend APIs with Python, FastAPI, SQL and REST APIs. "
                "Work with databases, microservices, and server-side systems."
            ),
            locations=["Bengaluru, India"],
            skills=["Python", "SQL"],
        )
        unrelated_id = add_job(
            db,
            board_id,
            "unrelated",
            title="Warehouse Operator",
            description="Lift boxes and move pallets in a warehouse.",
            locations=["Bengaluru, India"],
        )
        verifier = FakeLinkVerifier()
        output_dir = tmp_path / "output"
        orchestrator = Orchestrator(
            db,
            {
                "matching": {"minimum_export_category": "possible_match"},
                "export": {
                    "output_dir": str(output_dir),
                    "filename_pattern": "OpenHire_{role}_{location}_{date}.xlsx",
                },
            },
            link_verifier=verifier,
        )
        profile = SearchProfile(
            role="Backend Developer Intern",
            alternative_titles=["Backend Engineering Intern"],
            locations=["India", "Bengaluru", "Remote"],
            skills=["Python", "FastAPI", "SQL", "REST APIs"],
            employment_types=["Internship", "Full-time"],
        )

        outcome = await orchestrator.search(
            profile,
            platforms=["lever"],
            verify_links=True,
            output_path=tmp_path / "results.xlsx",
        )

        assert outcome.jobs_considered == 2
        assert outcome.relevant_jobs == 1
        assert outcome.match_counts["strong_match"] == 1
        assert outcome.match_counts["not_relevant"] == 1
        assert outcome.application_links_checked == 1
        assert outcome.unresolved_links == 0
        assert Path(outcome.output_path).exists()
        assert len(verifier.calls) == 1
        assert verifier.calls[0][0] == "lever"

        strong_job = db.get_job(strong_id)
        unrelated_job = db.get_job(unrelated_id)
        assert strong_job is not None
        assert unrelated_job is not None
        assert strong_job.match_category is MatchCategory.STRONG_MATCH
        assert strong_job.application_status is ApplicationLinkStatus.VERIFIED
        assert strong_job.last_verified_at is not None
        assert unrelated_job.match_category is MatchCategory.NOT_RELEVANT

        run = db.get_search_run(outcome.run_id)
        assert run is not None
        assert run.search_type == "search"
        assert run.jobs_retrieved == 2
        assert run.relevant_jobs_found == 1
        assert run.application_links_verified == 1
        assert run.unresolved_links == 0
        assert run.status == "completed"

        workbook = load_workbook(outcome.output_path)
        relevant_rows = list(
            workbook["Relevant Jobs"].iter_rows(min_row=2, values_only=True)
        )
        assert len(relevant_rows) == 1
        assert relevant_rows[0][3] == "Backend Developer Intern"
        assert relevant_rows[0][12] == "verified"
        assert len(workbook["Search Log"]["A"]) >= 2
    finally:
        db.close()


async def test_search_can_skip_link_verification_and_still_exports(
    tmp_path,
) -> None:
    db = Database(":memory:")
    try:
        board_id = create_board(db, "acme")
        add_job(
            db,
            board_id,
            "strong",
            title="Backend Developer Intern",
            description=(
                "Build backend APIs with Python, FastAPI, SQL and REST APIs. "
                "Work with databases, microservices, and server-side systems."
            ),
            locations=["Bengaluru, India"],
            skills=["Python", "SQL"],
        )
        verifier = FakeLinkVerifier()
        orchestrator = Orchestrator(
            db,
            {
                "matching": {"minimum_export_category": "possible_match"},
                "export": {"output_dir": str(tmp_path / "output")},
            },
            link_verifier=verifier,
        )
        profile = SearchProfile(
            role="Backend Developer Intern",
            locations=["India", "Bengaluru"],
            skills=["Python", "FastAPI", "SQL", "REST APIs"],
            employment_types=["Internship"],
        )

        outcome = await orchestrator.search(
            profile,
            platforms=["lever"],
            verify_links=False,
            output_path=tmp_path / "no-verify.xlsx",
        )

        assert verifier.calls == []
        assert outcome.application_links_checked == 0
        assert Path(outcome.output_path).exists()
        run = db.get_search_run(outcome.run_id)
        assert run is not None
        assert run.application_links_verified == 0
    finally:
        db.close()


async def test_harvest_rejects_invalid_slugs_before_persistence_or_validation() -> None:
    db = Database(":memory:")
    try:
        valid = make_candidate("acme", platform="lever")
        junk = make_candidate("11:11Media", platform="lever")
        report = HarvestReport(
            source_results=[
                HarvestSourceResult(
                    source_name="wayback",
                    candidates=[valid, junk],
                    records_seen=2,
                )
            ],
            candidates=[valid, junk],
            started_at=T0,
            completed_at=T1,
        )
        validator = FakeValidator(
            [
                BoardValidationResult(
                    candidate=valid,
                    board_status=BoardStatus.ACTIVE,
                    validated_at=T1,
                    board_url=valid.candidate_url,
                )
            ]
        )
        orchestrator = Orchestrator(
            db,
            {},
            harvest_runner=FakeHarvestRunner(report),
            board_validator=validator,
        )

        outcome = await orchestrator.harvest()

        assert [c.board_identifier for c in validator.seen] == ["acme"]
        assert outcome.candidates_persisted == 1
        assert outcome.candidates_validated == 1
        assert db.get_board_by_identifier("lever", "11:11Media") is None
    finally:
        db.close()


async def test_harvest_rotates_prefix_cursor_across_runs() -> None:
    db = Database(":memory:")
    try:
        report1 = HarvestReport(
            source_results=[
                HarvestSourceResult(
                    source_name="common_crawl",
                    prefixes_used=["a", "e"],
                    next_prefix_cursor=1,
                ),
                HarvestSourceResult(
                    source_name="wayback",
                    prefixes_used=["a", "e"],
                    next_prefix_cursor=1,
                ),
            ],
            candidates=[],
            started_at=T0,
            completed_at=T1,
        )
        runner = FakeHarvestRunner(report1)
        orchestrator = Orchestrator(
            db,
            {"discovery": {"sources": {"common_crawl": True, "wayback": True}}},
            harvest_runner=runner,
            board_validator=FakeValidator([]),
        )

        res1 = await orchestrator.harvest()
        assert res1.prefixes_used == {"common_crawl": ["a", "e"], "wayback": ["a", "e"]}
        assert res1.next_prefix_cursor == {"common_crawl": 1, "wayback": 1}

        await orchestrator.harvest()
        second_settings = runner.calls[1]["settings"]
        assert second_settings["discovery"]["common_crawl"]["prefix_cursor"] == 1
        assert second_settings["discovery"]["wayback"]["prefix_cursor"] == 1
    finally:
        db.close()


async def test_harvest_prioritizes_unvalidated_candidates_over_already_validated() -> None:
    db = Database(":memory:")
    try:
        create_board(db, "old-active", platform="ashby", status=BoardStatus.ACTIVE)

        old = make_candidate("old-active", platform="ashby", source="common_crawl")
        new_lever = make_candidate("new-lever", platform="lever", source="github")
        new_gh = make_candidate("new-gh", platform="greenhouse", source="github")

        report = HarvestReport(
            source_results=[
                HarvestSourceResult(source_name="github", candidates=[new_lever, new_gh]),
                HarvestSourceResult(source_name="common_crawl", candidates=[old]),
            ],
            candidates=[old, new_lever, new_gh],
            started_at=T0,
            completed_at=T1,
        )
        validator = FakeValidator(
            [
                BoardValidationResult(
                    candidate=new_lever,
                    board_status=BoardStatus.ACTIVE,
                    validated_at=T1,
                    board_url=new_lever.candidate_url,
                ),
                BoardValidationResult(
                    candidate=new_gh,
                    board_status=BoardStatus.ACTIVE,
                    validated_at=T1,
                    board_url=new_gh.candidate_url,
                ),
            ]
        )
        orchestrator = Orchestrator(
            db,
            {"discovery": {"sources": {"github": True, "common_crawl": True}}},
            harvest_runner=FakeHarvestRunner(report),
            board_validator=validator,
        )

        outcome = await orchestrator.harvest(limit=2)

        assert {c.board_identifier for c in validator.seen} == {"new-lever", "new-gh"}
        assert outcome.candidates_validated == 2
    finally:
        db.close()


async def test_multi_track_user_profile_search_keeps_best_track_and_dedupes_export(
    tmp_path,
) -> None:
    from openhire.models import load_user_profile

    db = Database(":memory:")
    try:
        board_id = create_board(db, "sarvam", platform="lever")
        intern_id = add_job(
            db,
            board_id,
            "intern-1",
            title="Backend Developer Intern",
            description="We are looking for a summer intern to build Python, FastAPI, SQL, and REST APIs.",
            locations=["Bengaluru, India"],
            employment_type=None,
        )
        ai_id = add_job(
            db,
            board_id,
            "ai-1",
            title="AI Engineer",
            description="Build generative AI agents with PyTorch, Python, FastAPI, and REST APIs.",
            locations=["Hyderabad, India"],
            employment_type="Full-time",
        )
        senior_id = add_job(
            db,
            board_id,
            "senior-1",
            title="Senior Backend Engineer",
            description="Build Python and PyTorch systems.",
            locations=["Bengaluru, India"],
            employment_type="Full-time",
        )

        profile_cfg = load_user_profile("config/user_profile.yaml")
        orchestrator = Orchestrator(
            db,
            {"matching": {"minimum_export_category": "possible_match"}},
            link_verifier=FakeLinkVerifier(),
        )

        result = await orchestrator.search(
            profile_cfg,
            platforms=["lever"],
            verify_links=False,
            output_path=tmp_path / "multi-track.xlsx",
        )

        assert result.relevant_jobs == 2
        assert "Backend Developer Intern" in result.matched_by_track
        assert "AI / ML Python Engineer" in result.matched_by_track

        intern_job = db.get_job(intern_id)
        ai_job = db.get_job(ai_id)
        senior_job = db.get_job(senior_id)
        assert intern_job is not None and "[Track: Backend Developer Intern]" in (intern_job.match_reason or "")
        assert intern_job.summary is not None
        assert "Python" in intern_job.skills
        assert ai_job is not None and "[Track: AI / ML Python Engineer]" in (ai_job.match_reason or "")
        assert senior_job is not None and senior_job.match_category is MatchCategory.NOT_RELEVANT

        wb = load_workbook(result.output_path)
        rel_rows = list(wb["Relevant Jobs"].iter_rows(min_row=2, values_only=True))
        assert len(rel_rows) == 2
        assert {row[20] for row in rel_rows} == {
            "Backend Developer Intern",
            "AI / ML Python Engineer",
        }
    finally:
        db.close()


async def test_harvest_validate_pending_only_skips_upstream_and_interleaves() -> None:
    db = Database(":memory:")
    try:
        db.upsert_candidate_board(make_candidate("pend-lev-1", platform="lever"))
        db.upsert_candidate_board(make_candidate("pend-lev-2", platform="lever"))
        db.upsert_candidate_board(make_candidate("pend-gh-1", platform="greenhouse"))
        db.upsert_candidate_board(make_candidate("pend-ash-1", platform="ashby"))
        create_board(db, "already-active", platform="lever", status=BoardStatus.ACTIVE)

        called = False

        async def exploding_harvester(**_kwargs):
            nonlocal called
            called = True
            raise AssertionError("harvest_runner should not be called")

        candidates = [
            make_candidate("pend-lev-1", platform="lever"),
            make_candidate("pend-gh-1", platform="greenhouse"),
            make_candidate("pend-ash-1", platform="ashby"),
        ]
        validator = FakeValidator(
            [
                BoardValidationResult(
                    candidate=c,
                    board_status=BoardStatus.ACTIVE,
                    validated_at=T1,
                    board_url=c.candidate_url,
                )
                for c in candidates
            ]
        )
        orchestrator = Orchestrator(
            db,
            {},
            harvest_runner=exploding_harvester,
            board_validator=validator,
        )

        outcome = await orchestrator.harvest(validate_pending_only=True, limit=3)

        assert called is False
        assert {c.ats_platform for c in validator.seen} == {"lever", "greenhouse", "ashby"}
        assert outcome.candidates_found == 4
        assert outcome.candidates_persisted == 0
        assert outcome.candidates_validated == 3
        assert outcome.sources == ("sqlite_backlog",)
        assert outcome.registry_active_boards == 4
        assert db.get_board_by_identifier("lever", "pend-lev-2").board_status is BoardStatus.PENDING_VALIDATION
    finally:
        db.close()


async def test_poll_filters_by_regional_tier() -> None:
    db = Database(":memory:")
    try:
        t1_id = create_board(db, "tier1", platform="lever", status=BoardStatus.ACTIVE)
        t2_id = create_board(db, "tier2", platform="lever", status=BoardStatus.ACTIVE)
        unclassified_id = create_board(db, "fresh", platform="lever", status=BoardStatus.ACTIVE)

        db.update_board_polling_state(
            t1_id,
            last_polled_at=T0 - timedelta(days=2),
            next_poll_at=T0,
            metadata={"poll_tier": "target_region"},
        )
        db.update_board_polling_state(
            t2_id,
            last_polled_at=T0 - timedelta(days=8),
            next_poll_at=T0,
            metadata={"poll_tier": "other_region"},
        )

        engine = FakePollingEngine()
        orchestrator = Orchestrator(db, {}, polling_engine=engine)

        target_res = await orchestrator.poll(tier="target")
        assert target_res.tier == "target"
        assert {b.board_identifier for b in engine.calls[-1]} == {"tier1", "fresh"}

        all_res = await orchestrator.poll(tier="all")
        assert all_res.tier == "all"
        assert {b.board_identifier for b in engine.calls[-1]} == {"tier1", "tier2", "fresh"}
    finally:
        db.close()


async def test_harvest_persists_wayback_resume_keys_for_next_run() -> None:
    db = Database(":memory:")
    try:
        from openhire.harvesting import HarvestReport, HarvestSourceResult

        seen_settings: list[dict] = []

        async def fake_harvester(*, platforms, sources, settings):
            seen_settings.append(settings)
            return HarvestReport(
                source_results=[
                    HarvestSourceResult(
                        source_name="wayback",
                        candidates=[],
                        next_resume_keys={"*.keka.com/careers*": "NEXT_RK_2"},
                    )
                ],
                candidates=[],
            )

        orch = Orchestrator(
            db,
            {},
            harvest_runner=fake_harvester,
            board_validator=FakeValidator([]),
        )
        await orch.harvest(platforms=["keka"])
        await orch.harvest(platforms=["keka"])
        assert seen_settings[1]["discovery"]["wayback"]["resume_keys"] == {
            "*.keka.com/careers*": "NEXT_RK_2"
        }
    finally:
        db.close()


async def test_startup_jobs_excluded_by_default_and_registers_when_opted_in(tmp_path) -> None:
    from openhire.discovery import DEFAULT_PLATFORMS
    from openhire.orchestrator import _normalize_platforms

    assert "startup_jobs" not in DEFAULT_PLATFORMS
    assert "startup_jobs" not in _normalize_platforms(None)
    assert "startup_jobs" in _normalize_platforms(["lever", "startup_jobs"])

    db = Database(tmp_path / "sj.db")
    try:
        orch = Orchestrator(db, {})
        # Explicit opt-in registers the virtual startup_jobs board even in backlog/poll flows.
        await orch.poll(platforms=["startup_jobs"], limit=0)
        boards = db.list_boards(ats_platform="startup_jobs")
        assert len(boards) == 1
        assert boards[0].board_identifier == "engineering"
    finally:
        db.close()
