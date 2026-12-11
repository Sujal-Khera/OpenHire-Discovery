"""Tests for Tier-1 ATS adapters (keka, zohorecruit, ashby, lever) and router."""

from __future__ import annotations

from pathlib import Path

import pytest
from openpyxl import Workbook
from playwright.async_api import async_playwright

from openhire_apply.ats import (
    AshbyApplyAdapter,
    GenericFormAdapter,
    KekaApplyAdapter,
    LeverApplyAdapter,
    ZohoRecruitApplyAdapter,
    get_adapter,
)
from openhire_apply.models import AttemptStatus, CandidateJob, CandidateProfile, RunMode
from openhire_apply.queue_loader import load_from_excel
from openhire_apply.runner import run_job_application
from openhire_apply.state_db import ApplyStateDB


@pytest.mark.parametrize(
    ("ats_platform", "url", "expected_cls"),
    [
        ("keka", "", KekaApplyAdapter),
        ("zohorecruit", "", ZohoRecruitApplyAdapter),
        ("ashby", "", AshbyApplyAdapter),
        ("lever", "", LeverApplyAdapter),
        ("", "https://acme.keka.com/careers/jobdetails/123", KekaApplyAdapter),
        ("generic", "https://acme.zohorecruit.in/jobs/Careers/456", ZohoRecruitApplyAdapter),
        ("", "https://careers.zohorecruit.com/jobs/Careers/789", ZohoRecruitApplyAdapter),
        ("unknown", "https://jobs.ashbyhq.com/acme/abc-123", AshbyApplyAdapter),
        ("", "https://jobs.lever.co/acme/def-456/apply", LeverApplyAdapter),
        ("generic", "https://company.example.com/apply", GenericFormAdapter),
    ],
)
def test_get_adapter_routing_by_name_and_url(
    ats_platform: str,
    url: str,
    expected_cls: type,
) -> None:
    adapter = get_adapter(ats_platform, url)
    assert isinstance(adapter, expected_cls)


async def test_keka_dry_run_e2e_apply_now_and_autoparse_override(
    fixtures_dir: Path,
    sample_profile: CandidateProfile,
    temp_state_db: ApplyStateDB,
    tmp_path: Path,
) -> None:
    url = (fixtures_dir / "keka_form.html").resolve().as_uri()
    job = CandidateJob(
        job_url=url,
        application_url=url,
        ats_platform="keka",
        company_name="FinTech India",
        job_title="Junior Backend Engineer",
        matched_track="junior_backend",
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
    assert audit.screenshot_path is not None and Path(audit.screenshot_path).is_file()
    assert audit.audit_html_path is not None and Path(audit.audit_html_path).is_file()

    by_label = {e.field_label: e for e in audit.fields}
    assert by_label["Full Name"].filled_value == "Aarav Sharma"
    assert by_label["Full Name"].was_auto_parsed is True
    assert by_label["Email Address"].filled_value == "aarav.sharma@example.com"
    assert by_label["Total Experience (Years)"].filled_value == "0"
    assert by_label["Current CTC (INR)"].filled_value == "0"
    assert by_label["Expected CTC (INR)"].filled_value == "800000"
    assert by_label["Notice Period"].filled_value == "Immediate"
    assert by_label["Willing to Relocate"].filled_value == "Yes"
    assert by_label["Are you legally authorized to work in India?"].filled_value == "Yes"


async def test_ashby_dry_run_e2e_yesno_button_pairs_and_combobox(
    fixtures_dir: Path,
    sample_profile: CandidateProfile,
    temp_state_db: ApplyStateDB,
    tmp_path: Path,
) -> None:
    temp_state_db.upsert_answer("Preferred Work Cities", "Bengaluru, Remote", scope="global")
    url = (fixtures_dir / "ashby_form.html").resolve().as_uri()
    job = CandidateJob(
        job_url=url,
        application_url=url,
        ats_platform="ashby",
        company_name="Ashby Org",
        job_title="Junior Backend Engineer",
        matched_track="junior_backend",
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
    assert by_label["Current Location"].filled_value == "Bengaluru"
    assert by_label["Are you legally authorized to work in India?"].filled_value == "Yes"
    assert by_label["Do you require US/EU visa sponsorship?"].filled_value == "Yes"
    assert by_label["Preferred Work Cities"].filled_value == "Bengaluru, Remote"


async def test_lever_dry_run_e2e_resume_override_and_custom_cards(
    fixtures_dir: Path,
    sample_profile: CandidateProfile,
    temp_state_db: ApplyStateDB,
    tmp_path: Path,
) -> None:
    temp_state_db.upsert_answer("How did you hear about us?", "Company Career Page", scope="global")
    url = (fixtures_dir / "lever_form.html").resolve().as_uri()
    job = CandidateJob(
        job_url=url,
        application_url=url,
        ats_platform="lever",
        company_name="Lever Demo",
        job_title="Backend Engineer",
        matched_track="junior_backend",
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
    assert audit.screenshot_path is not None and Path(audit.screenshot_path).is_file()
    assert audit.audit_html_path is not None and Path(audit.audit_html_path).is_file()

    by_label = {e.field_label: e for e in audit.fields}
    assert by_label["Full name"].filled_value == "Aarav Sharma"
    assert by_label["Full name"].was_auto_parsed is True
    assert by_label["Email"].filled_value == "aarav.sharma@example.com"
    assert by_label["Phone"].filled_value == "9876543210"
    assert by_label["LinkedIn URL"].filled_value == "https://linkedin.com/in/example"
    assert by_label["GitHub URL"].filled_value == "https://github.com/example"
    assert by_label["Portfolio URL"].filled_value == "https://example.dev"
    assert by_label["Years of Experience"].filled_value == "0"
    assert by_label["How did you hear about us?"].filled_value == "Company Career Page"


async def test_zohorecruit_dry_run_and_captcha_blocks_auto_submit(
    fixtures_dir: Path,
    sample_profile: CandidateProfile,
    temp_state_db: ApplyStateDB,
    tmp_path: Path,
) -> None:
    url = (fixtures_dir / "zohorecruit_form.html").resolve().as_uri()
    job = CandidateJob(
        job_url=url,
        application_url=url,
        ats_platform="zohorecruit",
        company_name="Zoho Corp",
        job_title="Python Data Engineer",
        matched_track="data_etl_engineer",
    )

    dry_audit = await run_job_application(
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
    assert dry_audit.captcha_detected is True
    assert dry_audit.submit_clicked is False
    assert dry_audit.status == AttemptStatus.DRY_RUN_INCOMPLETE
    assert dry_audit.screenshot_path is not None and Path(dry_audit.screenshot_path).is_file()
    assert dry_audit.audit_html_path is not None and Path(dry_audit.audit_html_path).is_file()

    by_label = {e.field_label: e for e in dry_audit.fields}
    assert by_label["First Name"].filled_value == "Aarav"
    assert by_label["First Name"].was_auto_parsed is True
    assert by_label["Email"].filled_value == "aarav.sharma@example.com"

    # Attempted auto-submit must pause on CAPTCHA and never click Submit
    auto_audit = await run_job_application(
        job,
        mode=RunMode.AUTO_SUBMIT,
        profile=sample_profile,
        state_db=temp_state_db,
        allow_live_submit=True,
        headless=True,
        artifacts_dir=tmp_path / "artifacts",
        applied_jobs_path=temp_state_db.applied_jobs_path,
        browser_profile_dir=None,
        jitter_min_ms=0,
        jitter_max_ms=0,
        resume_settle_ms=150,
    )
    assert auto_audit.captcha_detected is True
    assert auto_audit.submit_clicked is False
    assert auto_audit.status == AttemptStatus.PAUSED_NEEDS_VERIFICATION
    assert not temp_state_db.applied_jobs_path.exists()


async def test_lever_thanks_url_verify_confirmation() -> None:
    adapter = LeverApplyAdapter()
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=True)
        page = await browser.new_page()
        try:
            await page.route(
                "https://jobs.lever.co/acme/123/thanks",
                lambda route: route.fulfill(status=200, content_type="text/html", body="<html><body>Done</body></html>"),
            )
            await page.goto("https://jobs.lever.co/acme/123/thanks")
            ok, msg = await adapter.verify_confirmation(page)
            assert ok is True
            assert "/thanks" in msg
        finally:
            await browser.close()


def test_per_ats_limit_selects_one_job_per_tier1_platform(
    tmp_path: Path, temp_state_db: ApplyStateDB
) -> None:
    xlsx_path = tmp_path / "multi_ats.xlsx"
    wb = Workbook()
    ws = wb.active
    ws.title = "Relevant Jobs"
    ws.append(
        [
            "Company Name",
            "ATS Platform",
            "Job Title",
            "Job Posting URL",
            "Application URL",
            "Match Score",
            "Matched Track",
        ]
    )
    for ats_name, score in (
        ("keka", 0.92),
        ("keka", 0.85),
        ("zohorecruit", 0.90),
        ("zohorecruit", 0.82),
        ("ashby", 0.89),
        ("lever", 0.87),
    ):
        ws.append(
            [
                f"Co-{ats_name}",
                ats_name,
                "Backend Engineer",
                f"https://example.com/{ats_name}/{score}",
                f"https://example.com/{ats_name}/{score}",
                score,
                "junior_backend",
            ]
        )
    wb.save(xlsx_path)

    selected = load_from_excel(
        xlsx_path,
        ats=["keka", "zohorecruit", "ashby", "lever"],
        per_ats_limit=1,
        state_db=temp_state_db,
    )
    assert len(selected) == 4
    assert {j.ats_platform for j in selected} == {"keka", "zohorecruit", "ashby", "lever"}
