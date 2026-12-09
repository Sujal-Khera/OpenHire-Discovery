from __future__ import annotations

from datetime import datetime, timezone

import pytest
from openpyxl import load_workbook

from openhire.database import Database
from openhire.excel_exporter import (
    COMPANIES_DISCOVERED_HEADERS,
    COMPANIES_DISCOVERED_SHEET,
    EXTRACTION_ISSUES_HEADERS,
    EXTRACTION_ISSUES_SHEET,
    RELEVANT_JOBS_HEADERS,
    RELEVANT_JOBS_SHEET,
    SEARCH_LOG_HEADERS,
    SEARCH_LOG_SHEET,
    ExcelExporter,
)
from openhire.models import (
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
T0 = datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)
T1 = datetime(2026, 1, 2, 3, 4, 12, tzinfo=UTC)
_GENERATE_APPLICATION_URL = object()


def make_board(
    db: Database,
    identifier: str,
    *,
    platform: str = "lever",
    status: BoardStatus = BoardStatus.ACTIVE,
    company_name: str = "Acme",
    company_website: str | None = "https://acme.example",
    metadata: dict | None = None,
) -> int:
    board_url = f"https://jobs.lever.co/{identifier}"
    board_id = db.upsert_candidate_board(
        CandidateBoard(
            ats_platform=platform,
            board_identifier=identifier,
            candidate_url=board_url,
            discovery_source="unit_test",
            source_url=board_url,
            discovered_at=T0,
            metadata=metadata or {},
        )
    )
    db.update_board_validation(
        board_id,
        status,
        company_name=company_name,
        company_website=company_website,
        metadata=metadata or {},
        validated_at=T0,
    )
    return board_id


def add_job(
    db: Database,
    board_id: int,
    external_id: str,
    *,
    title: str = "Backend Developer Intern",
    description: str | None = "Build APIs with Python and SQL.",
    locations: list[str] | None = None,
    application_url: str | None | object = _GENERATE_APPLICATION_URL,
    application_status: ApplicationLinkStatus = ApplicationLinkStatus.VERIFIED,
    category: MatchCategory = MatchCategory.STRONG_MATCH,
    score: float = 0.91,
    reason: str = "Strong match: title, location, and skills agree.",
) -> int:
    job_id = db.upsert_job(
        NormalizedJob(
            company_board_id=board_id,
            external_job_id=external_id,
            job_title=title,
            summary="Short summary",
            description=description,
            locations=locations or ["Bengaluru, India"],
            skills=["Python", "SQL"],
            employment_type="Internship",
            work_mode="Hybrid",
            job_posting_url=f"https://jobs.lever.co/acme/{external_id}",
            application_url=(
                f"https://jobs.lever.co/acme/{external_id}/apply"
                if application_url is _GENERATE_APPLICATION_URL
                else application_url
            ),
            application_status=application_status,
            job_status="open",
            date_posted=T0,
            first_discovered_at=T0,
        )
    )
    db.update_job_match(
        job_id,
        MatchResult(category=category, score=score, reason=reason),
    )
    return job_id


@pytest.fixture()
def populated_db(tmp_path):
    db = Database(tmp_path / "openhire.db")
    try:
        board_id = make_board(db, "acme")
        add_job(db, board_id, "job-strong")

        add_job(
            db,
            board_id,
            "job-unresolved",
            title="Backend Engineering Intern",
            description="",
            application_url=None,
            application_status=ApplicationLinkStatus.UNRESOLVED,
            category=MatchCategory.POSSIBLE_MATCH,
            score=0.61,
            reason="Possible match with an unresolved application link.",
        )

        add_job(
            db,
            board_id,
            "job-weak",
            title="Data Entry Assistant",
            category=MatchCategory.WEAK_MATCH,
            score=0.33,
        )
        add_job(
            db,
            board_id,
            "job-not-relevant",
            title="Warehouse Operator",
            category=MatchCategory.NOT_RELEVANT,
            score=0.0,
        )

        make_board(
            db,
            "gone",
            platform="ashby",
            status=BoardStatus.INVALID,
            company_name="Gone Inc",
            company_website=None,
            metadata={"error": "HTTP 404 from the ATS board endpoint"},
        )

        db.record_search_run(
            SearchRun(
                search_type="search",
                search_profile=SearchProfile(
                    role="Backend Developer Intern",
                    locations=["India"],
                    skills=["Python"],
                ),
                discovery_source="sqlite_registry",
                ats_platform="lever,ashby",
                started_at=T0,
                completed_at=T1,
                candidate_boards_found=2,
                boards_validated=2,
                boards_polled=1,
                jobs_retrieved=4,
                new_jobs_found=1,
                relevant_jobs_found=2,
                application_links_verified=1,
                unresolved_links=1,
                failed_requests=0,
                status="completed",
            )
        )
        yield db
    finally:
        db.close()


PROFILE = SearchProfile(
    role="Backend Developer Intern",
    locations=["India"],
    skills=["Python", "SQL"],
)


def export_workbook(populated_db, tmp_path, *, profile=PROFILE, output=None):
    exporter = ExcelExporter(
        populated_db, minimum_category=MatchCategory.POSSIBLE_MATCH
    )
    path = exporter.export(
        profile=profile, output_path=output or tmp_path / "OpenHire_test.xlsx"
    )
    return path, load_workbook(path)


def header_values(worksheet) -> tuple[str, ...]:
    return tuple(cell.value for cell in worksheet[1])


def test_workbook_contains_exactly_the_four_required_sheets(
    populated_db, tmp_path
) -> None:
    _, workbook = export_workbook(populated_db, tmp_path)

    assert workbook.sheetnames == [
        RELEVANT_JOBS_SHEET,
        COMPANIES_DISCOVERED_SHEET,
        SEARCH_LOG_SHEET,
        EXTRACTION_ISSUES_SHEET,
    ]


@pytest.mark.parametrize(
    ("sheet_name", "expected_headers"),
    [
        (RELEVANT_JOBS_SHEET, RELEVANT_JOBS_HEADERS),
        (COMPANIES_DISCOVERED_SHEET, COMPANIES_DISCOVERED_HEADERS),
        (SEARCH_LOG_SHEET, SEARCH_LOG_HEADERS),
        (EXTRACTION_ISSUES_SHEET, EXTRACTION_ISSUES_HEADERS),
    ],
)
def test_each_sheet_has_the_exact_required_headers(
    populated_db, tmp_path, sheet_name, expected_headers
) -> None:
    _, workbook = export_workbook(populated_db, tmp_path)

    worksheet = workbook[sheet_name]
    assert header_values(worksheet) == expected_headers
    assert len(expected_headers) == {
        RELEVANT_JOBS_SHEET: 25,
        COMPANIES_DISCOVERED_SHEET: 11,
        SEARCH_LOG_SHEET: 13,
        EXTRACTION_ISSUES_SHEET: 8,
    }[sheet_name]


def test_relevant_jobs_only_contains_exportable_matches(
    populated_db, tmp_path
) -> None:
    _, workbook = export_workbook(populated_db, tmp_path)
    worksheet = workbook[RELEVANT_JOBS_SHEET]

    titles = [row[3] for row in worksheet.iter_rows(min_row=2, values_only=True)]
    categories = [
        row[18] for row in worksheet.iter_rows(min_row=2, values_only=True)
    ]

    assert titles == ["Backend Developer Intern", "Backend Engineering Intern"]
    assert categories == ["strong_match", "possible_match"]
    assert "Warehouse Operator" not in titles


def test_relevant_jobs_has_no_duplicate_job_rows(populated_db, tmp_path) -> None:
    _, workbook = export_workbook(populated_db, tmp_path)
    worksheet = workbook[RELEVANT_JOBS_SHEET]

    identities = [
        (row[0], row[3], row[10])
        for row in worksheet.iter_rows(min_row=2, values_only=True)
    ]

    assert len(identities) == len(set(identities))


def test_both_urls_are_clickable_and_unresolved_links_are_transparent(
    populated_db, tmp_path
) -> None:
    _, workbook = export_workbook(populated_db, tmp_path)
    worksheet = workbook[RELEVANT_JOBS_SHEET]

    strong_row = next(
        row
        for row in range(2, worksheet.max_row + 1)
        if worksheet.cell(row=row, column=4).value
        == "Backend Developer Intern"
    )
    posting_cell = worksheet.cell(row=strong_row, column=11)
    application_cell = worksheet.cell(row=strong_row, column=12)

    assert posting_cell.value == "https://jobs.lever.co/acme/job-strong"
    assert posting_cell.hyperlink is not None
    assert posting_cell.hyperlink.target == posting_cell.value
    assert posting_cell.font.underline == "single"

    assert application_cell.value == (
        "https://jobs.lever.co/acme/job-strong/apply"
    )
    assert application_cell.hyperlink is not None
    assert application_cell.hyperlink.target == application_cell.value

    unresolved_row = next(
        row
        for row in range(2, worksheet.max_row + 1)
        if worksheet.cell(row=row, column=4).value
        == "Backend Engineering Intern"
    )
    assert worksheet.cell(row=unresolved_row, column=12).value in (None, "")
    assert (
        worksheet.cell(row=unresolved_row, column=13).value == "unresolved"
    )


def test_descriptions_are_wrapped_and_dates_are_formatted(
    populated_db, tmp_path
) -> None:
    _, workbook = export_workbook(populated_db, tmp_path)
    worksheet = workbook[RELEVANT_JOBS_SHEET]

    description_cell = worksheet.cell(row=2, column=9)
    assert description_cell.alignment.wrap_text is True
    assert description_cell.value == "Build APIs with Python and SQL."

    date_cell = worksheet.cell(row=2, column=15)
    assert isinstance(date_cell.value, datetime)
    assert date_cell.number_format == "yyyy-mm-dd hh:mm:ss"
    assert worksheet.cell(row=2, column=16).number_format == "yyyy-mm-dd hh:mm:ss"


@pytest.mark.parametrize(
    "sheet_name",
    [
        RELEVANT_JOBS_SHEET,
        COMPANIES_DISCOVERED_SHEET,
        SEARCH_LOG_SHEET,
        EXTRACTION_ISSUES_SHEET,
    ],
)
def test_all_sheets_freeze_headers_and_define_filters(
    populated_db, tmp_path, sheet_name
) -> None:
    _, workbook = export_workbook(populated_db, tmp_path)
    worksheet = workbook[sheet_name]

    assert worksheet.freeze_panes == "A2"
    assert worksheet.auto_filter.ref is not None
    assert worksheet.auto_filter.ref.startswith("A1:")


def test_companies_discovered_contains_registry_and_relevant_counts(
    populated_db, tmp_path
) -> None:
    _, workbook = export_workbook(populated_db, tmp_path)
    worksheet = workbook[COMPANIES_DISCOVERED_SHEET]

    rows = list(worksheet.iter_rows(min_row=2, values_only=True))
    by_company = {row[0]: row for row in rows}

    assert set(by_company) == {"Acme", "Gone Inc"}
    assert by_company["Acme"][2] == "lever"
    assert by_company["Acme"][9] == "active"
    assert by_company["Acme"][10] == 2
    assert by_company["Gone Inc"][2] == "ashby"
    assert by_company["Gone Inc"][9] == "invalid"

    website_cell = worksheet.cell(row=2, column=2)
    assert website_cell.hyperlink is not None
    assert website_cell.hyperlink.target == "https://acme.example"

    board_url_cell = worksheet.cell(row=2, column=5)
    assert board_url_cell.hyperlink is not None


def test_search_log_contains_persisted_run_history(populated_db, tmp_path) -> None:
    _, workbook = export_workbook(populated_db, tmp_path)
    worksheet = workbook[SEARCH_LOG_SHEET]

    rows = list(worksheet.iter_rows(min_row=2, values_only=True))
    assert len(rows) == 1
    run_id, search_type, profile, source, ats, candidates, validated, polled = rows[0][:8]
    jobs, new_jobs, relevant, duration, status = rows[0][8:]

    assert run_id == 1
    assert search_type == "search"
    assert '"role": "Backend Developer Intern"' in profile
    assert source == "sqlite_registry"
    assert ats == "lever,ashby"
    assert (candidates, validated, polled) == (2, 2, 1)
    assert (jobs, new_jobs, relevant) == (4, 1, 2)
    assert duration == "7.00s"
    assert status == "completed"


def test_extraction_issues_include_failed_boards_missing_descriptions_and_links(
    populated_db, tmp_path
) -> None:
    _, workbook = export_workbook(populated_db, tmp_path)
    worksheet = workbook[EXTRACTION_ISSUES_SHEET]

    rows = list(worksheet.iter_rows(min_row=2, values_only=True))
    stages = {row[4] for row in rows}
    error_types = {row[5] for row in rows}

    assert "validation" in stages
    assert "extraction" in stages
    assert "application_link" in stages
    assert "invalid" in error_types
    assert "missing_description" in error_types
    assert "unresolved" in error_types
    assert any(row[0] == "Gone Inc" for row in rows)


def test_default_filename_matches_section_11_5_pattern(populated_db, tmp_path) -> None:
    exporter = ExcelExporter(populated_db)

    path = exporter.resolve_output_path(
        None, profile=PROFILE, today=datetime(2026, 3, 4, tzinfo=UTC)
    )

    assert path.name == (
        "OpenHire_Backend_Developer_Intern_India_2026-03-04.xlsx"
    )


def test_explicit_output_path_is_preserved(populated_db, tmp_path) -> None:
    target = tmp_path / "custom" / "my-results.xlsx"
    exporter = ExcelExporter(populated_db)

    path = exporter.export(profile=PROFILE, output_path=target)

    assert path == target
    assert target.exists()


def test_extraction_issues_excludes_unchecked_non_relevant_jobs(tmp_path) -> None:
    db = Database(tmp_path / "issues.db")
    try:
        board_id = make_board(db, "acme", company_name="")
        # Unchecked non-relevant job with application_status='unresolved' (like
        # newly polled Lever/Ashby jobs that never matched the search profile).
        add_job(
            db,
            board_id,
            "unchecked-non-relevant",
            title="Account Executive",
            application_url="https://jobs.lever.co/acme/ae/apply",
            application_status=ApplicationLinkStatus.UNRESOLVED,
            category=MatchCategory.NOT_RELEVANT,
            score=0.0,
        )
        # Checked relevant job whose link failed verification.
        checked_failed_id = add_job(
            db,
            board_id,
            "checked-failed",
            title="Backend Developer Intern",
            application_url="https://jobs.lever.co/acme/broken/apply",
            application_status=ApplicationLinkStatus.INCONCLUSIVE,
            category=MatchCategory.STRONG_MATCH,
            score=0.9,
        )
        from openhire.models import ApplicationLinkCheck

        db.update_job_application_check(
            checked_failed_id,
            ApplicationLinkCheck(
                job_posting_url="https://jobs.lever.co/acme/checked-failed",
                application_url="https://jobs.lever.co/acme/broken/apply",
                application_status=ApplicationLinkStatus.INCONCLUSIVE,
                verification_status="inconclusive",
                http_status=503,
            ),
        )

        exporter = ExcelExporter(db, minimum_category=MatchCategory.POSSIBLE_MATCH)
        path = exporter.export(profile=PROFILE, output_path=tmp_path / "out.xlsx")
        workbook = load_workbook(path)
        issue_rows = list(
            workbook[EXTRACTION_ISSUES_SHEET].iter_rows(min_row=2, values_only=True)
        )
        titles = [row[2] for row in issue_rows]
        assert "Account Executive" not in titles
        assert "Backend Developer Intern" in titles

        # When company_name is blank, exporter falls back to board_identifier.
        company_rows = list(
            workbook[COMPANIES_DISCOVERED_SHEET].iter_rows(min_row=2, values_only=True)
        )
        assert company_rows[0][0] == "acme"
    finally:
        db.close()


def test_export_excludes_pending_boards_dedupes_cross_ats_and_writes_track(tmp_path) -> None:
    db = Database(tmp_path / "bloat.db")
    try:
        lever_id = make_board(db, "acme", platform="lever", company_name="Acme Labs")
        gh_id = make_board(db, "acme-gh", platform="greenhouse", company_name="Acme Labs")
        make_board(db, "pending-co", platform="ashby", status=BoardStatus.PENDING_VALIDATION, company_name="Pending Co")

        add_job(
            db,
            lever_id,
            "l1",
            title="Backend Developer Intern",
            description="Build APIs in Python and FastAPI.",
            locations=["Bengaluru, India"],
            score=0.92,
            reason="[Track: Backend Developer Intern] Strong match: title matched",
        )
        # Cross-ATS mirror of the same posting should be deduplicated cleanly.
        add_job(
            db,
            gh_id,
            "g1",
            title="Backend Developer Intern",
            description="Build APIs in Python and FastAPI.",
            locations=["Bengaluru, India"],
            score=0.80,
            reason="[Track: Backend Developer Intern] Strong match: mirror",
        )

        exporter = ExcelExporter(db, minimum_category=MatchCategory.POSSIBLE_MATCH)
        path = exporter.export(profile=PROFILE, output_path=tmp_path / "deduped.xlsx")
        wb = load_workbook(path)

        rel_rows = list(wb[RELEVANT_JOBS_SHEET].iter_rows(min_row=2, values_only=True))
        assert len(rel_rows) == 1
        assert rel_rows[0][20] == "Backend Developer Intern"
        assert rel_rows[0][7]  # Job Summary populated
        assert "Python" in rel_rows[0][9]  # Required Skills populated

        comp_names = [r[0] for r in wb[COMPANIES_DISCOVERED_SHEET].iter_rows(min_row=2, values_only=True)]
        assert "Pending Co" not in comp_names

        with_pending = exporter.export(
            profile=PROFILE,
            output_path=tmp_path / "with-pending.xlsx",
            include_pending_boards=True,
        )
        wb_pending = load_workbook(with_pending)
        comp_names_pending = [
            r[0] for r in wb_pending[COMPANIES_DISCOVERED_SHEET].iter_rows(min_row=2, values_only=True)
        ]
        assert "Pending Co" in comp_names_pending
    finally:
        db.close()


def test_export_v3_columns_delta_filter_ignored_urls_and_lazy_issues(tmp_path) -> None:
    from datetime import timedelta
    from openhire.models import utc_now

    db = Database(tmp_path / "v3export.db")
    try:
        sr_id = make_board(db, "sr-co", platform="smartrecruiters", company_name="SR Co")
        ashby_id = make_board(db, "ash-co", platform="ashby", company_name="Ash Co")

        now = utc_now()
        applied_url = "https://jobs.ashbyhq.com/ash-co/applied-1"
        fresh_job = db.upsert_job(
            NormalizedJob(
                company_board_id=ashby_id,
                external_job_id="fresh-1",
                job_title="Backend Developer Intern",
                description="Build Python FastAPI APIs.",
                locations=["Bengaluru, India"],
                job_posting_url="https://jobs.ashbyhq.com/ash-co/fresh-1",
                application_url="https://jobs.ashbyhq.com/ash-co/fresh-1/application",
                date_posted=now - timedelta(days=3),
                match_score=0.90,
                match_category=MatchCategory.STRONG_MATCH,
                match_reason="[Track: Backend Intern] Strong match [LLM strong_yes: Clear fit.]",
                raw_data={
                    "compensation": {"compensationTierSummary": "INR 10 - 15 LPA"},
                    "_openhire_llm_judge": {"verdict": "strong_yes", "reason": "Clear fit."},
                },
            ),
            seen_at=now - timedelta(days=2),
        )
        # Update first_discovered_at cleanly for fresh vs old test
        db.upsert_job(
            NormalizedJob(
                company_board_id=ashby_id,
                external_job_id="applied-1",
                job_title="Backend Engineer Intern",
                description="Python SQL.",
                locations=["Bengaluru, India"],
                job_posting_url=applied_url,
                application_url=applied_url + "/application",
                match_score=0.88,
                match_category=MatchCategory.STRONG_MATCH,
                match_reason="Strong match",
            ),
            seen_at=now,
        )
        old_id = db.upsert_job(
            NormalizedJob(
                company_board_id=ashby_id,
                external_job_id="old-1",
                job_title="Python Developer Intern",
                description="Python SQL.",
                locations=["Bengaluru, India"],
                job_posting_url="https://jobs.ashbyhq.com/ash-co/old-1",
                date_posted=now - timedelta(days=30),
                match_score=0.84,
                match_category=MatchCategory.STRONG_MATCH,
                match_reason="Strong match",
            ),
            seen_at=now - timedelta(days=20),
        )
        # Backdate first_discovered_at explicitly for old-1
        db.conn.execute(
            "UPDATE jobs SET first_discovered_at = ? WHERE id = ?",
            ((now - timedelta(days=20)).isoformat(), old_id),
        )
        db.conn.commit()

        # Non-relevant SmartRecruiters lazy_list_only item should NOT pollute Extraction Issues.
        db.upsert_job(
            NormalizedJob(
                company_board_id=sr_id,
                external_job_id="sr-lazy",
                job_title="US Marketing Role",
                description=None,
                locations=["Austin, TX"],
                job_posting_url="https://jobs.smartrecruiters.com/sr-co/sr-lazy",
                extraction_method="lazy_list_only",
                match_score=0.0,
                match_category=MatchCategory.NOT_RELEVANT,
                match_reason="Not relevant",
            )
        )

        exporter = ExcelExporter(db, minimum_category=MatchCategory.POSSIBLE_MATCH)
        path = exporter.export(
            profile=PROFILE,
            output_path=tmp_path / "v3.xlsx",
            only_new=True,
            since_days=7,
            ignored_urls={applied_url},
        )
        wb = load_workbook(path)
        rel_rows = list(wb[RELEVANT_JOBS_SHEET].iter_rows(min_row=2, values_only=True))
        assert [r[3] for r in rel_rows] == ["Backend Developer Intern"]
        assert rel_rows[0][21] >= 2  # Posted Age (Days)
        assert rel_rows[0][22] == "Yes"  # Is New (<=7d)
        assert rel_rows[0][23] == "INR 10 - 15 LPA"  # Compensation
        assert "strong_yes" in str(rel_rows[0][24])  # LLM Verdict

        issues_rows = list(wb[EXTRACTION_ISSUES_SHEET].iter_rows(min_row=2, values_only=True))
        assert not any(r[3] == "https://jobs.smartrecruiters.com/sr-co/sr-lazy" for r in issues_rows)
        assert fresh_job > 0
    finally:
        db.close()
