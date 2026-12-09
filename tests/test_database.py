from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

from openhire.database import Database
from openhire.models import (
    ApplicationLinkCheck,
    ApplicationLinkStatus,
    BoardStatus,
    CandidateBoard,
    MatchCategory,
    MatchResult,
    NormalizedJob,
    SearchProfile,
    SearchRun,
)

UTC = timezone.utc


@pytest.fixture()
def db(tmp_path):
    database = Database(tmp_path / "openhire.db")
    try:
        yield database
    finally:
        database.close()


def create_board(
    db: Database,
    identifier: str,
    *,
    status: BoardStatus | None = None,
    discovered_at: datetime | None = None,
) -> int:
    board_id = db.upsert_candidate_board(
        CandidateBoard(
            ats_platform="lever",
            board_identifier=identifier,
            candidate_url=f"https://jobs.lever.co/{identifier}",
            discovery_source="unit_test",
            discovered_at=discovered_at,
        )
    )
    if status is not None and status is not BoardStatus.PENDING_VALIDATION:
        db.update_board_validation(board_id, status)
    return board_id


def test_schema_creates_exactly_the_three_v1_tables(db: Database) -> None:
    tables = {
        row["name"]
        for row in db.conn.execute(
            """
            SELECT name
            FROM sqlite_master
            WHERE type = 'table' AND name NOT LIKE 'sqlite_%'
            """
        )
    }
    assert tables == {"company_boards", "jobs", "search_runs"}

    board_columns = {
        row["name"]
        for row in db.conn.execute("PRAGMA table_info(company_boards)")
    }
    assert board_columns == {
        "id",
        "ats_platform",
        "board_identifier",
        "board_url",
        "company_name",
        "company_website",
        "discovery_source",
        "source_url",
        "source_timestamp",
        "board_status",
        "first_discovered_at",
        "last_validated_at",
        "last_polled_at",
        "next_poll_at",
        "consecutive_failures",
        "metadata_json",
    }

    job_columns = {
        row["name"] for row in db.conn.execute("PRAGMA table_info(jobs)")
    }
    assert {
        "company_board_id",
        "external_job_id",
        "job_title",
        "locations_json",
        "skills_json",
        "application_status",
        "first_discovered_at",
        "last_seen_at",
    } <= job_columns

    foreign_keys = db.conn.execute("PRAGMA foreign_key_list(jobs)").fetchall()
    assert any(
        row["table"] == "company_boards" and row["from"] == "company_board_id"
        for row in foreign_keys
    )


def test_board_deduplication_constraint_and_candidate_upsert(db: Database) -> None:
    discovered_at = datetime(2026, 1, 1, 9, 30, tzinfo=UTC)
    board_id = create_board(
        db, "acme", discovered_at=discovered_at
    )

    initial = db.get_board(board_id)
    assert initial is not None
    assert initial.board_status is BoardStatus.PENDING_VALIDATION
    assert initial.first_discovered_at == discovered_at
    assert initial.discovery_source == "unit_test"

    validated_at = datetime(2026, 1, 2, 10, 0, tzinfo=UTC)
    db.update_board_validation(
        board_id,
        BoardStatus.ACTIVE,
        company_name="Acme Labs",
        company_website="https://acme.example",
        validated_at=validated_at,
    )

    # A repeated candidate from another source must enrich, not duplicate or
    # reset, the existing validated board.
    repeated_id = db.upsert_candidate_board(
        CandidateBoard(
            ats_platform="lever",
            board_identifier="acme",
            candidate_url="https://jobs.lever.co/acme?ref=wayback",
            discovery_source="wayback",
            source_url="https://web.archive.org/example",
            source_timestamp=datetime(2025, 12, 1, tzinfo=UTC),
            discovered_at=datetime(2026, 2, 1, tzinfo=UTC),
        )
    )

    assert repeated_id == board_id
    assert db.count_boards() == 1

    board = db.get_board(board_id)
    assert board is not None
    assert board.board_status is BoardStatus.ACTIVE
    assert board.company_name == "Acme Labs"
    assert board.company_website == "https://acme.example"
    assert board.first_discovered_at == discovered_at
    assert board.last_validated_at == validated_at
    # Provenance from the original discovery is retained.
    assert board.discovery_source == "unit_test"

    with pytest.raises(sqlite3.IntegrityError):
        db.conn.execute(
            """
            INSERT INTO company_boards (ats_platform, board_identifier, board_url)
            VALUES ('lever', 'acme', 'https://jobs.lever.co/acme')
            """
        )
    db.conn.rollback()


def test_job_upsert_is_incremental_and_preserves_first_discovery(db: Database) -> None:
    board_id = create_board(db, "incremental", status=BoardStatus.ACTIVE)
    first_seen = datetime(2026, 1, 10, 8, 0, tzinfo=UTC)
    second_seen = datetime(2026, 1, 11, 8, 0, tzinfo=UTC)

    job_id = db.upsert_job(
        NormalizedJob(
            company_board_id=board_id,
            external_job_id="job-123",
            job_title="Backend Developer Intern",
            description="Original description",
            locations=["Remote"],
            skills=["Python"],
            application_url="https://jobs.lever.co/incremental/job-123/apply",
            application_status=ApplicationLinkStatus.VERIFIED,
            first_discovered_at=first_seen,
            last_seen_at=first_seen,
        )
    )

    updated_id = db.upsert_job(
        NormalizedJob(
            company_board_id=board_id,
            external_job_id="job-123",
            job_title="Backend Developer Intern",
            description="Updated description",
            locations=["Bengaluru", "Remote"],
            skills=["Python", "SQL"],
            application_url="https://jobs.lever.co/incremental/job-123/apply-v2",
            last_seen_at=second_seen,
        )
    )

    assert updated_id == job_id
    assert db.count_jobs(company_board_id=board_id) == 1

    job = db.get_job(job_id)
    assert job is not None
    assert job.first_discovered_at == first_seen
    assert job.last_seen_at == second_seen
    assert job.description == "Updated description"
    assert job.locations == ["Bengaluru", "Remote"]
    assert job.skills == ["Python", "SQL"]
    assert (
        job.application_url
        == "https://jobs.lever.co/incremental/job-123/apply-v2"
    )
    # A default unresolved status from a later poll must not erase verification.
    assert job.application_status is ApplicationLinkStatus.VERIFIED

    with pytest.raises(sqlite3.IntegrityError):
        db.conn.execute(
            """
            INSERT INTO jobs (
                company_board_id, external_job_id, job_title
            ) VALUES (?, 'job-123', 'Duplicate')
            """,
            (board_id,),
        )
    db.conn.rollback()


def test_job_upsert_generates_stable_fallback_identity(db: Database) -> None:
    board_id = create_board(db, "fallback", status=BoardStatus.ACTIVE)

    first_id = db.upsert_job(
        NormalizedJob(
            company_board_id=board_id,
            job_title="Data Engineering Intern",
            locations=["Remote"],
            job_posting_url="https://jobs.lever.co/fallback/data-intern",
        )
    )
    second_id = db.upsert_job(
        NormalizedJob(
            company_board_id=board_id,
            job_title="Data Engineering Intern",
            locations=["Remote"],
            job_posting_url="https://jobs.lever.co/fallback/data-intern",
        )
    )

    assert first_id == second_id
    assert db.count_jobs(company_board_id=board_id) == 1


def test_select_boards_due_for_polling(db: Database) -> None:
    now = datetime(2026, 3, 1, 12, 0, tzinfo=UTC)

    never_polled = create_board(db, "never-polled", status=BoardStatus.ACTIVE)
    due = create_board(db, "due-board", status=BoardStatus.ACTIVE)
    future = create_board(db, "future-board", status=BoardStatus.ACTIVE)
    invalid = create_board(db, "invalid-board", status=BoardStatus.INVALID)
    empty = create_board(db, "empty-board", status=BoardStatus.EMPTY)
    unavailable = create_board(
        db, "unavailable-board", status=BoardStatus.TEMPORARILY_UNAVAILABLE
    )

    db.update_board_polling_state(
        due,
        status=BoardStatus.ACTIVE,
        last_polled_at=now - timedelta(days=1),
        next_poll_at=now - timedelta(minutes=5),
    )
    db.update_board_polling_state(
        future,
        status=BoardStatus.ACTIVE,
        last_polled_at=now - timedelta(hours=1),
        next_poll_at=now + timedelta(hours=6),
    )
    db.update_board_polling_state(
        invalid,
        status=BoardStatus.INVALID,
        last_polled_at=now - timedelta(days=1),
        next_poll_at=now - timedelta(hours=1),
    )
    db.update_board_polling_state(
        empty,
        status=BoardStatus.EMPTY,
        last_polled_at=now - timedelta(days=2),
        next_poll_at=now - timedelta(hours=2),
    )
    db.update_board_polling_state(
        unavailable,
        status=BoardStatus.TEMPORARILY_UNAVAILABLE,
        last_polled_at=now - timedelta(hours=12),
        next_poll_at=now - timedelta(hours=1),
    )

    due_boards = db.select_boards_due_for_polling(now=now)
    due_identifiers = {board.board_identifier for board in due_boards}

    assert due_identifiers == {
        "never-polled",
        "due-board",
        "empty-board",
        "unavailable-board",
    }
    assert future not in {board.id for board in due_boards}
    assert invalid not in {board.id for board in due_boards}

    limited = db.select_boards_due_for_polling(now=now, limit=2)
    assert len(limited) == 2

    invalid_only = db.select_boards_due_for_polling(
        now=now, statuses=[BoardStatus.INVALID]
    )
    assert {board.board_identifier for board in invalid_only} == {"invalid-board"}


def test_polling_failure_counters_reset_on_success(db: Database) -> None:
    board_id = create_board(db, "flaky", status=BoardStatus.ACTIVE)

    db.record_board_poll(board_id, status=BoardStatus.RATE_LIMITED, failed=True)
    db.record_board_poll(
        board_id, status=BoardStatus.TEMPORARILY_UNAVAILABLE, failed=True
    )

    failed = db.get_board(board_id)
    assert failed is not None
    assert failed.consecutive_failures == 2

    db.record_board_poll(board_id, status=BoardStatus.ACTIVE, failed=False)

    recovered = db.get_board(board_id)
    assert recovered is not None
    assert recovered.consecutive_failures == 0
    assert recovered.last_polled_at is not None


def test_application_check_and_match_updates(db: Database) -> None:
    board_id = create_board(db, "enrichment", status=BoardStatus.ACTIVE)
    job_id = db.upsert_job(
        NormalizedJob(
            company_board_id=board_id,
            external_job_id="enrich-1",
            job_title="Platform Intern",
            job_posting_url="https://jobs.lever.co/enrichment/enrich-1",
            application_url="https://jobs.lever.co/enrichment/enrich-1/apply",
        )
    )

    checked_at = datetime(2026, 4, 1, 12, 0, tzinfo=UTC)
    db.update_job_application_check(
        job_id,
        ApplicationLinkCheck(
            job_posting_url="https://jobs.lever.co/enrichment/enrich-1",
            application_url="https://jobs.lever.co/enrichment/enrich-1/apply",
            application_status=ApplicationLinkStatus.VERIFIED,
            verification_status="verified",
            http_status=200,
            final_url="https://jobs.lever.co/enrichment/enrich-1/apply?redirected=1",
            verified_at=checked_at,
        ),
    )
    db.update_job_match(
        job_id,
        MatchResult(
            category=MatchCategory.STRONG_MATCH,
            reason="Title and all required skills matched",
            score=0.94,
            matched_skills=["Python", "SQL"],
        ),
    )

    job = db.get_job(job_id)
    assert job is not None
    assert job.application_status is ApplicationLinkStatus.VERIFIED
    assert job.http_status == 200
    assert job.final_application_url.endswith("redirected=1")
    assert job.last_verified_at == checked_at
    assert job.match_category is MatchCategory.STRONG_MATCH
    assert job.match_score == pytest.approx(0.94)
    assert job.match_reason == "Title and all required skills matched"


def test_record_and_read_search_run(db: Database) -> None:
    started_at = datetime(2026, 5, 1, 10, 0, tzinfo=UTC)
    completed_at = datetime(2026, 5, 1, 10, 5, tzinfo=UTC)

    run_id = db.record_search_run(
        SearchRun(
            search_type="search",
            search_profile=SearchProfile(
                role="Backend Developer Intern",
                locations=["India", "Remote"],
                skills=["Python", "SQL"],
            ),
            discovery_source="common_crawl",
            ats_platform="lever",
            started_at=started_at,
            completed_at=completed_at,
            candidate_boards_found=12,
            boards_validated=8,
            boards_polled=7,
            jobs_retrieved=40,
            new_jobs_found=5,
            relevant_jobs_found=2,
            application_links_verified=2,
            unresolved_links=0,
            failed_requests=1,
            status="completed",
            summary={"export_path": "output/OpenHire_test.xlsx"},
        )
    )

    run = db.get_search_run(run_id)
    assert run is not None
    assert run.search_type == "search"
    assert run.started_at == started_at
    assert run.completed_at == completed_at
    assert run.candidate_boards_found == 12
    assert run.relevant_jobs_found == 2
    assert isinstance(run.search_profile, SearchProfile)
    assert run.search_profile.role == "Backend Developer Intern"
    assert run.summary == {"export_path": "output/OpenHire_test.xlsx"}

    runs = db.list_search_runs()
    assert [item.id for item in runs] == [run_id]


def test_update_job_matches_batch_and_list_jobs_without_raw_data(db: Database) -> None:
    board_id = create_board(db, "batch-match", status=BoardStatus.ACTIVE)
    j1 = db.upsert_job(
        NormalizedJob(
            company_board_id=board_id,
            external_job_id="b1",
            job_title="Backend Developer Intern",
            raw_data={"original": True},
        )
    )
    j2 = db.upsert_job(
        NormalizedJob(
            company_board_id=board_id,
            external_job_id="b2",
            job_title="Sales Manager",
            raw_data={"original": "sales"},
        )
    )

    assert db.update_job_matches_batch([]) == 0

    updated = db.update_job_matches_batch(
        [
            (
                j1,
                MatchResult(
                    category=MatchCategory.STRONG_MATCH,
                    score=0.91,
                    reason="Strong match: all cues matched",
                ),
            ),
            (
                j2,
                MatchResult(
                    category=MatchCategory.NOT_RELEVANT,
                    score=0.0,
                    reason="Not relevant: excluded keyword",
                ),
            ),
        ]
    )
    assert updated == 2

    loaded_j1 = db.get_job(j1)
    loaded_j2 = db.get_job(j2)
    assert loaded_j1 is not None and loaded_j1.match_category is MatchCategory.STRONG_MATCH
    assert loaded_j1.match_score == pytest.approx(0.91)
    assert loaded_j1.raw_data == {"original": True}
    assert loaded_j2 is not None and loaded_j2.match_category is MatchCategory.NOT_RELEVANT
    assert loaded_j2.match_score == 0.0

    lightweight = db.list_jobs(include_raw_data=False)
    assert len(lightweight) == 2
    assert all(item.raw_data is None for item in lightweight)
    assert db.get_jobs_raw_data([j1]) == {j1: {"original": True}}

    # Diff-only persistence skips identical rows.
    assert (
        db.update_job_matches_batch(
            [
                (
                    j1,
                    MatchResult(
                        category=MatchCategory.STRONG_MATCH,
                        score=0.91,
                        reason="Strong match: all cues matched",
                    ),
                ),
                (
                    j2,
                    MatchResult(
                        category=MatchCategory.NOT_RELEVANT,
                        score=0.0,
                        reason="Not relevant: excluded keyword",
                    ),
                ),
            ]
        )
        == 0
    )


def test_case_insensitive_board_dedup_and_merge_cleanup(db: Database) -> None:
    first_id = create_board(db, "ElevenLabs", status=BoardStatus.ACTIVE)
    second_id = db.upsert_candidate_board(
        CandidateBoard(
            ats_platform="lever",
            board_identifier="elevenlabs",
            candidate_url="https://jobs.lever.co/elevenlabs",
            discovery_source="github",
        )
    )
    assert first_id == second_id
    assert db.count_boards() == 1
    assert db.get_board(first_id).board_identifier == "elevenlabs"

    # Simulate legacy SQLite duplicates inserted bypassing upsert_candidate_board.
    with db.conn:
        db.conn.execute(
            """
            INSERT INTO company_boards (ats_platform, board_identifier, board_url, board_status)
            VALUES ('ashby', 'M-KOPA', 'https://jobs.ashbyhq.com/M-KOPA', 'pending_validation'),
                   ('ashby', 'm-kopa', 'https://jobs.ashbyhq.com/m-kopa', 'active')
            """
        )
    mk_pending = db.conn.execute(
        "SELECT id FROM company_boards WHERE board_identifier = 'M-KOPA'"
    ).fetchone()[0]
    mk_active = db.conn.execute(
        "SELECT id FROM company_boards WHERE board_identifier = 'm-kopa'"
    ).fetchone()[0]
    db.upsert_job(
        NormalizedJob(
            company_board_id=mk_pending,
            external_job_id="mk-1",
            job_title="Python Developer",
        )
    )
    db.upsert_job(
        NormalizedJob(
            company_board_id=mk_active,
            external_job_id="mk-2",
            job_title="Backend Engineer",
        )
    )

    merged = db.merge_case_duplicate_boards()
    assert merged == 1
    assert db.get_board(mk_pending) is None
    assert db.count_jobs(company_board_id=mk_active) == 2


def test_list_boards_stratified_rotates_across_alphabet_and_platforms() -> None:
    db = Database(":memory:")
    try:
        for slug in ("alpha", "beta", "gamma", "zeta"):
            db.upsert_candidate_board(
                CandidateBoard(
                    ats_platform="lever",
                    board_identifier=slug,
                    candidate_url=f"https://jobs.lever.co/{slug}",
                    discovery_source="test",
                )
            )
        for slug in ("acme", "delta", "omega"):
            db.upsert_candidate_board(
                CandidateBoard(
                    ats_platform="greenhouse",
                    board_identifier=slug,
                    candidate_url=f"https://boards.greenhouse.io/{slug}",
                    discovery_source="test",
                )
            )
        sample = db.list_boards_stratified(status=BoardStatus.PENDING_VALIDATION, limit=4)
        assert len(sample) == 4
        # Stratified round-robin must not be stuck solely on 'a'/'b' identifiers.
        assert any(b.board_identifier in {"gamma", "zeta", "delta", "omega"} for b in sample)
    finally:
        db.close()


def test_merge_case_duplicate_boards_handles_smartrecruiters_canonical_casing(tmp_path) -> None:
    from openhire.models import CompanyBoard

    db_path = tmp_path / "sr_dup.db"
    db = Database(db_path)
    try:
        id_canva = db.upsert_candidate_board(
            CompanyBoard(
                ats_platform="smartrecruiters",
                board_identifier="Canva",
                board_url="https://jobs.smartrecruiters.com/Canva",
                company_name="Canva",
                board_status=BoardStatus.ACTIVE,
            )
        )
        id_lower = db.upsert_candidate_board(
            CompanyBoard(
                ats_platform="smartrecruiters",
                board_identifier="canva",
                board_url="https://jobs.smartrecruiters.com/canva",
                company_name="Canva",
                board_status=BoardStatus.ACTIVE,
            )
        )
        assert id_canva != id_lower
        db.upsert_job(
            NormalizedJob(
                company_board_id=id_canva,
                external_job_id="job-1",
                job_title="Backend Engineer",
                raw_data={"company": {"identifier": "Canva", "name": "Canva"}},
            )
        )
        db.upsert_job(
            NormalizedJob(
                company_board_id=id_lower,
                external_job_id="job-1",
                job_title="Backend Engineer",
            )
        )
        db.upsert_job(
            NormalizedJob(
                company_board_id=id_lower,
                external_job_id="job-2",
                job_title="Data Engineer",
            )
        )

        merged = db.merge_case_duplicate_boards()
        assert merged == 1
        kept = db.get_board(id_canva)
        assert kept is not None
        assert kept.board_identifier == "Canva"
        assert db.get_board(id_lower) is None
        assert db.count_jobs(company_board_id=id_canva) == 2
    finally:
        db.close()
