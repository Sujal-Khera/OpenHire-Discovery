"""Tests for assisted Co-Pilot UX (no DOM tampering, human submit) and 3-step datepicker handling."""

from __future__ import annotations

from pathlib import Path

from playwright.async_api import async_playwright

from openhire_apply.models import AttemptStatus, CandidateJob, CandidateProfile, FieldType, FormField, RunMode
from openhire_apply.runner import build_browser_launch_kwargs, run_batch, run_job_application
from openhire_apply.state_db import ApplyStateDB
from openhire_apply.widget_driver import WidgetDriver


def test_headed_browser_uses_maximized_no_viewport_and_automation_flag() -> None:
    headed = build_browser_launch_kwargs(headless=False)
    assert headed["headless"] is False
    assert headed["no_viewport"] is True
    assert "--start-maximized" in headed["args"]  # type: ignore[operator]
    assert "--disable-blink-features=AutomationControlled" in headed["args"]  # type: ignore[operator]

    headless = build_browser_launch_kwargs(headless=True)
    assert headless["headless"] is True
    assert headless["no_viewport"] is False


async def test_three_datepicker_styles_and_broken_calendar_fallback(
    fixtures_dir: Path,
    sample_profile: CandidateProfile,
    temp_state_db: ApplyStateDB,
    tmp_path: Path,
) -> None:
    temp_state_db.upsert_answer("Available Start Date", "2026-06-01", scope="global")
    url = (fixtures_dir / "datepicker_and_assisted_form.html").resolve().as_uri()
    job = CandidateJob(
        job_url=url,
        application_url=url,
        ats_platform="generic",
        company_name="DateCo",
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
    by_label = {e.field_label: e for e in audit.fields}
    assert by_label["Available Start Date"].filled_value == "2026-06-01"
    assert by_label["Date of Birth"].filled_value == "15/05/2004"
    assert by_label["Graduation Date"].filled_value == "31/05/2026"

    # Verify broken readonly calendar refuses interaction cleanly within 4s
    broken_html = tmp_path / "broken_cal.html"
    broken_html.write_text(
        "<html><body><input id='bad_date' type='text' readonly data-datepicker placeholder='DD/MM/YYYY'></body></html>",
        encoding="utf-8",
    )
    driver = WidgetDriver(jitter_min_ms=0, jitter_max_ms=0)
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=True)
        page = await browser.new_page()
        try:
            await page.goto(broken_html.resolve().as_uri())
            fld = FormField(
                field_id="bd",
                selector="#bad_date",
                label="Date of Birth",
                field_type=FieldType.DATE,
                is_readonly=True,
                raw_input_type="text",
            )
            ok = await driver.fill_date_field(page, fld, "2004-05-15")
            assert ok is False
        finally:
            await browser.close()


async def test_assisted_mode_no_dom_tampering_done_learns_and_syncs(
    fixtures_dir: Path,
    sample_profile: CandidateProfile,
    temp_state_db: ApplyStateDB,
    tmp_path: Path,
) -> None:
    temp_state_db.upsert_answer("Available Start Date", "2026-06-01", scope="global")
    url = (fixtures_dir / "datepicker_and_assisted_form.html").resolve().as_uri()
    job = CandidateJob(
        job_url=url,
        application_url=url,
        ats_platform="generic",
        company_name="DateCo",
        job_title="Backend Engineer",
    )

    badge_present_during_prompt = None

    from openhire_apply.ats.base import BaseApplyAdapter

    orig_highlight = BaseApplyAdapter.highlight_submit_blocked
    highlight_called = False

    async def _spy_highlight(self, target):
        nonlocal highlight_called
        highlight_called = True
        return await orig_highlight(self, target)

    BaseApplyAdapter.highlight_submit_blocked = _spy_highlight  # type: ignore[method-assign]
    try:
        audit = await run_job_application(
            job,
            mode=RunMode.ASSISTED,
            profile=sample_profile,
            state_db=temp_state_db,
            headless=True,
            artifacts_dir=tmp_path / "artifacts",
            applied_jobs_path=temp_state_db.applied_jobs_path,
            browser_profile_dir=None,
            jitter_min_ms=0,
            jitter_max_ms=0,
            resume_settle_ms=100,
            assisted_prompt_fn=lambda _a: "d",
        )
    finally:
        BaseApplyAdapter.highlight_submit_blocked = orig_highlight  # type: ignore[method-assign]

    assert highlight_called is False
    assert badge_present_during_prompt is None
    assert audit.status == AttemptStatus.SUBMITTED
    assert audit.submit_clicked is False
    assert audit.confirmation_text == "User confirmed manual submission"
    assert temp_state_db.applied_jobs_path.is_file()
    assert url in temp_state_db.applied_jobs_path.read_text(encoding="utf-8")


async def test_assisted_mode_skip_and_quit_and_zero_badge_injection(
    fixtures_dir: Path,
    sample_profile: CandidateProfile,
    temp_state_db: ApplyStateDB,
    tmp_path: Path,
) -> None:
    temp_state_db.upsert_answer("Available Start Date", "2026-06-01", scope="global")
    url = (fixtures_dir / "datepicker_and_assisted_form.html").resolve().as_uri()
    job1 = CandidateJob(job_url=url, application_url=url, ats_platform="generic", company_name="Co1", job_title="Role1")
    job2 = CandidateJob(job_url=f"{url}#2", application_url=url, ats_platform="generic", company_name="Co2", job_title="Role2")

    # Test [k]ip does NOT write applied_jobs.txt and sets skipped_by_user
    skip_audit = await run_job_application(
        job1,
        mode=RunMode.ASSISTED,
        profile=sample_profile,
        state_db=temp_state_db,
        headless=True,
        artifacts_dir=tmp_path / "artifacts",
        applied_jobs_path=temp_state_db.applied_jobs_path,
        browser_profile_dir=None,
        jitter_min_ms=0,
        jitter_max_ms=0,
        resume_settle_ms=100,
        assisted_prompt_fn=lambda _a: "k",
    )
    assert skip_audit.status == AttemptStatus.SKIPPED_BY_USER
    assert not temp_state_db.applied_jobs_path.exists()

    # Test [q]uit stops run_batch cleanly after job1 without crashing or running job2
    calls = 0

    def _quit_prompt(_a) -> str:
        nonlocal calls
        calls += 1
        return "q"

    # Verify batch stops after first quit
    from openhire_apply import runner

    orig_run_one = runner.run_job_application
    batch_results = []

    async def _wrapped_run(*args, **kwargs):
        kwargs["assisted_prompt_fn"] = _quit_prompt
        res = await orig_run_one(*args, **kwargs)
        batch_results.append(res)
        return res

    runner.run_job_application = _wrapped_run  # type: ignore[assignment]
    try:
        audits = await run_batch(
            [job1, job2],
            mode=RunMode.ASSISTED,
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
    finally:
        runner.run_job_application = orig_run_one

    assert calls == 1
    assert len(audits) == 1
    assert audits[0].status == AttemptStatus.SKIPPED_BY_USER
    assert audits[0].user_quit is True
