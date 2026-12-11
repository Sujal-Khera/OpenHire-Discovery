"""Regression tests for compound Keka widgets, 0-falsy fixes, and closed-job fast-fail."""

from __future__ import annotations

import time
from pathlib import Path

from playwright.async_api import async_playwright

from openhire_apply.field_extractor import extract_form_fields
from openhire_apply.models import AttemptStatus, CandidateJob, CandidateProfile, RunMode
from openhire_apply.runner import run_job_application
from openhire_apply.state_db import ApplyStateDB


async def test_keka_compound_form_zero_values_gender_dob_location_and_attachment_safety(
    fixtures_dir: Path,
    sample_profile: CandidateProfile,
    temp_state_db: ApplyStateDB,
    tmp_path: Path,
) -> None:
    profile = sample_profile.model_copy(deep=True)
    profile.employment_preferences.experience_years = 0
    profile.employment_preferences.experience_months = 6
    profile.employment_preferences.current_ctc_inr = "0"
    profile.employment_preferences.expected_ctc_inr = "800000"
    profile.employment_preferences.notice_period_days = 0
    profile.employment_preferences.available_to_join_days = 0

    url = (fixtures_dir / "keka_compound_form.html").resolve().as_uri()
    job = CandidateJob(
        job_url=url,
        application_url=url,
        ats_platform="keka",
        company_name="Keka Test",
        job_title="Associate Software Engineer",
        matched_track="swe_fresher_generalist",
    )

    audit = await run_job_application(
        job,
        mode=RunMode.DRY_RUN,
        profile=profile,
        state_db=temp_state_db,
        headless=True,
        artifacts_dir=tmp_path / "artifacts",
        applied_jobs_path=temp_state_db.applied_jobs_path,
        browser_profile_dir=None,
        jitter_min_ms=0,
        jitter_max_ms=0,
        resume_settle_ms=100,
    )

    assert audit.status == AttemptStatus.DRY_RUN_PASSED
    assert audit.submit_clicked is False

    by_label = {e.field_label: e for e in audit.fields}
    assert by_label["Email"].filled_value == "aarav.sharma@example.com"
    assert by_label["Gender"].filled_value == "Male"
    assert by_label["Date of Birth"].filled_value == "15/05/2004"
    assert by_label["Experience - Years"].filled_value == "0"
    assert by_label["Experience - Months"].filled_value == "6"
    assert by_label["Current Salary - Currency"].filled_value == "INR"
    assert by_label["Current Salary - Amount"].filled_value == "0"
    assert by_label["Expected Salary - Currency"].filled_value == "INR"
    assert by_label["Expected Salary - Amount"].filled_value == "800000"
    assert by_label["Available To Join (in days)"].filled_value == "0"
    # Preferred Location matched Bengaluru -> Bangalore via India city aliases
    assert by_label["Preferred Location"].filled_value == "Bangalore"
    # Optional Additional Documents must NOT have resume uploaded
    assert by_label["Additional Documents"].filled_value is None


async def test_zohorecruit_closed_job_fast_fails_under_3_seconds(
    fixtures_dir: Path,
    sample_profile: CandidateProfile,
    temp_state_db: ApplyStateDB,
    tmp_path: Path,
) -> None:
    url = (fixtures_dir / "zohorecruit_closed_job.html").resolve().as_uri()
    job = CandidateJob(
        job_url=url,
        application_url=url,
        ats_platform="zohorecruit",
        company_name="Genzeon Global",
        job_title="Software Engineer",
    )

    t0 = time.monotonic()
    audit = await run_job_application(
        job,
        mode=RunMode.DRY_RUN,
        profile=sample_profile,
        state_db=temp_state_db,
        headless=True,
        artifacts_dir=tmp_path / "artifacts",
        applied_jobs_path=temp_state_db.applied_jobs_path,
        browser_profile_dir=None,
        jitter_min_ms=0,
        jitter_max_ms=0,
        resume_settle_ms=100,
    )
    elapsed = time.monotonic() - t0

    assert elapsed < 3.0
    assert audit.status == AttemptStatus.CLOSED_OR_FILLED
    assert audit.submit_clicked is False
    assert audit.error_message is not None
    assert "no longer accepting applications" in audit.error_message.lower()
