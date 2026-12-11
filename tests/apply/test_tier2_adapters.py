"""Tests for all 5 Tier-2 ATS adapters (greenhouse, smartrecruiters, workable, rippling, recruitee) and 9-ATS router."""

from __future__ import annotations

from pathlib import Path

import pytest
from playwright.async_api import async_playwright

from openhire_apply.ats import (
    AshbyApplyAdapter,
    GenericFormAdapter,
    GreenhouseApplyAdapter,
    KekaApplyAdapter,
    LeverApplyAdapter,
    RecruiteeApplyAdapter,
    RipplingApplyAdapter,
    SmartRecruitersApplyAdapter,
    WorkableApplyAdapter,
    ZohoRecruitApplyAdapter,
    get_adapter,
)
from openhire_apply.models import AttemptStatus, CandidateJob, CandidateProfile, RunMode
from openhire_apply.runner import run_job_application
from openhire_apply.state_db import ApplyStateDB


@pytest.mark.parametrize(
    ("ats_platform", "url", "expected_cls"),
    [
        ("keka", "", KekaApplyAdapter),
        ("zohorecruit", "", ZohoRecruitApplyAdapter),
        ("ashby", "", AshbyApplyAdapter),
        ("lever", "", LeverApplyAdapter),
        ("greenhouse", "", GreenhouseApplyAdapter),
        ("smartrecruiters", "", SmartRecruitersApplyAdapter),
        ("workable", "", WorkableApplyAdapter),
        ("rippling", "", RipplingApplyAdapter),
        ("recruitee", "", RecruiteeApplyAdapter),
        ("", "https://job-boards.greenhouse.io/karya/jobs/123", GreenhouseApplyAdapter),
        ("generic", "https://rubrik.com/careers?gh_jid=999", GreenhouseApplyAdapter),
        ("", "https://jobs.smartrecruiters.com/NielsenIQ/123?oga=true", SmartRecruitersApplyAdapter),
        ("", "https://apply.workable.com/j/BA848A8DD3/apply", WorkableApplyAdapter),
        ("", "https://ats.rippling.com/forbes-advisor/jobs/477", RipplingApplyAdapter),
        ("", "https://acme.recruitee.com/o/backend/c/new", RecruiteeApplyAdapter),
        ("generic", "https://unknown.example.com/apply", GenericFormAdapter),
    ],
)
def test_nine_ats_router_by_name_and_url(
    ats_platform: str,
    url: str,
    expected_cls: type,
) -> None:
    assert isinstance(get_adapter(ats_platform, url), expected_cls)


async def test_greenhouse_dry_run_react_select_eeo_and_otp_detection(
    fixtures_dir: Path,
    sample_profile: CandidateProfile,
    temp_state_db: ApplyStateDB,
    tmp_path: Path,
) -> None:
    profile_no_gender = sample_profile.model_copy(deep=True)
    url = (fixtures_dir / "greenhouse_form.html").resolve().as_uri()
    job = CandidateJob(
        job_url=url,
        application_url=url,
        ats_platform="greenhouse",
        company_name="GH Demo",
        job_title="Backend Engineer",
    )
    audit = await run_job_application(
        job,
        mode=RunMode.DRY_RUN,
        profile=profile_no_gender,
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
    assert audit.captcha_detected is False
    assert audit.screenshot_path is not None and Path(audit.screenshot_path).is_file()
    assert audit.audit_html_path is not None and Path(audit.audit_html_path).is_file()

    by_label = {e.field_label: e for e in audit.fields}
    assert by_label["First Name"].filled_value == "Aarav"
    assert by_label["Last Name"].filled_value == "Sharma"
    assert by_label["Are you legally authorized to work in India?"].filled_value == "Yes"
    assert by_label["Are you Hispanic/Latino?"].filled_value == "Decline to self-identify"
    assert by_label["Veteran Status"].filled_value == "I do not wish to answer"

    # With 8-char security code visible (?otp=1) -> captcha_detected=True
    otp_url = f"{url}?otp=1"
    otp_job = job.model_copy(update={"job_url": otp_url, "application_url": otp_url})
    otp_audit = await run_job_application(
        otp_job,
        mode=RunMode.DRY_RUN,
        profile=profile_no_gender,
        state_db=temp_state_db,
        headless=True,
        artifacts_dir=tmp_path / "artifacts",
        applied_jobs_path=temp_state_db.applied_jobs_path,
        browser_profile_dir=None,
        jitter_min_ms=0,
        jitter_max_ms=0,
        resume_settle_ms=100,
    )
    assert otp_audit.captcha_detected is True
    assert otp_audit.submit_clicked is False
    assert otp_audit.status == AttemptStatus.DRY_RUN_INCOMPLETE


async def test_greenhouse_iframe_and_closed_fast_fail() -> None:
    adapter = GreenhouseApplyAdapter()
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=True)
        page = await browser.new_page()
        try:
            await page.route(
                "https://boards.greenhouse.io/closedco/jobs/999",
                lambda r: r.fulfill(status=404, content_type="text/html", body="<h1>Sorry, we couldn't find that page</h1>"),
            )
            await adapter.open_form(page, "https://boards.greenhouse.io/closedco/jobs/999")
            assert adapter._closed_reason is not None
        finally:
            await browser.close()


async def test_smartrecruiters_multi_step_wizard_shadow_dom_and_privacy(
    fixtures_dir: Path,
    sample_profile: CandidateProfile,
    temp_state_db: ApplyStateDB,
    tmp_path: Path,
) -> None:
    url = (fixtures_dir / "smartrecruiters_wizard.html").resolve().as_uri()
    job = CandidateJob(
        job_url=url,
        application_url=url,
        ats_platform="smartrecruiters",
        company_name="SR Demo",
        job_title="Software Engineer",
    )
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
        resume_settle_ms=150,
    )
    assert audit.status == AttemptStatus.DRY_RUN_PASSED
    assert audit.submit_clicked is False
    assert audit.submit_button_found is True
    by_label = {e.field_label: e for e in audit.fields}
    assert by_label["First Name"].filled_value == "Aarav"
    assert by_label["Email"].filled_value == "aarav.sharma@example.com"
    assert by_label["Years of Experience"].filled_value == "0"
    assert by_label["I have read and agree to the Privacy Notice"].filled_value == "True"


@pytest.mark.parametrize(
    ("ats_name", "fixture_file", "expected_fields"),
    [
        ("workable", "workable_form.html", {"First name": "Aarav", "Date of Birth": "15/05/2004"}),
        ("rippling", "rippling_form.html", {"Full Name": "Aarav Sharma", "Willing to relocate?": "Yes", "Date of Birth": "2004-05-15"}),
        ("recruitee", "recruitee_form.html", {"Full Name": "Aarav Sharma", "GitHub URL": "https://github.com/example", "Date of Birth": "15/05/2004"}),
    ],
)
async def test_workable_rippling_recruitee_dry_run_e2e(
    fixtures_dir: Path,
    sample_profile: CandidateProfile,
    temp_state_db: ApplyStateDB,
    tmp_path: Path,
    ats_name: str,
    fixture_file: str,
    expected_fields: dict[str, str],
) -> None:
    url = (fixtures_dir / fixture_file).resolve().as_uri()
    job = CandidateJob(
        job_url=url,
        application_url=url,
        ats_platform=ats_name,
        company_name=f"{ats_name.title()} Demo",
        job_title="Backend Engineer",
    )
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
    assert audit.status == AttemptStatus.DRY_RUN_PASSED
    assert audit.submit_clicked is False
    assert audit.screenshot_path is not None and Path(audit.screenshot_path).is_file()
    assert audit.audit_html_path is not None and Path(audit.audit_html_path).is_file()
    by_label = {e.field_label: e for e in audit.fields}
    for k, v in expected_fields.items():
        assert by_label[k].filled_value == v
