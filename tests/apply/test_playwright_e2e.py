"""Playwright Chromium end-to-end tests against local HTML mock-form fixtures."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
import respx
from playwright.async_api import async_playwright

from openhire_apply.ats.generic import GenericFormAdapter
from openhire_apply.cli import main as cli_main
from openhire_apply.models import (
    ApplyContext,
    AttemptStatus,
    CandidateJob,
    CandidateProfile,
    FieldType,
    RunMode,
)
from openhire_apply.runner import inspect_url, run_job_application
from openhire_apply.safety_gates import SubmitBlockedError
from openhire_apply.state_db import ApplyStateDB


def _mock_ollama_high_confidence() -> None:
    respx.post("http://localhost:11434/api/chat").mock(
        return_value=httpx.Response(
            200,
            json={
                "message": {
                    "content": json.dumps(
                        {
                            "value": "I built OpenHire Discovery in Python and want to contribute to Acme Labs backend APIs.",
                            "matched_option": None,
                            "confidence": 0.94,
                            "needs_human": False,
                            "reasoning": "Grounded in candidate project_highlights.",
                        }
                    )
                }
            },
        )
    )


@respx.mock
async def test_dry_run_e2e_all_widgets_autoparse_conditional_and_no_submit(
    fixtures_dir: Path,
    sample_profile: CandidateProfile,
    temp_state_db: ApplyStateDB,
    tmp_path: Path,
) -> None:
    _mock_ollama_high_confidence()
    # Pre-seed answer bank for non-profile checkboxes / date
    temp_state_db.upsert_answer("Available Start Date", "2026-06-01", scope="global")
    temp_state_db.upsert_answer("Preferred Work Cities", "Bengaluru, Remote", scope="global")
    temp_state_db.upsert_answer("I confirm all details are accurate", "Yes", scope="global")

    form_url = (fixtures_dir / "full_application_form.html").resolve().as_uri()
    job = CandidateJob(
        job_url=form_url,
        application_url=form_url,
        ats_platform="generic",
        company_name="Acme Labs",
        job_title="Backend Engineer Intern",
        matched_track="backend_intern",
    )

    artifacts_dir = tmp_path / "artifacts"
    audit = await run_job_application(
        job,
        mode=RunMode.DRY_RUN,
        profile=sample_profile,
        state_db=temp_state_db,
        allow_live_submit=False,
        headless=True,
        artifacts_dir=artifacts_dir,
        applied_jobs_path=temp_state_db.applied_jobs_path,
        browser_profile_dir=None,
        jitter_min_ms=0,
        jitter_max_ms=0,
        resume_settle_ms=150,
    )

    assert audit.status == AttemptStatus.DRY_RUN_PASSED
    assert audit.submit_button_found is True
    assert audit.submit_clicked is False
    assert audit.captcha_detected is False
    assert audit.gate_report is not None and audit.gate_report.all_passed is True

    # Screenshot and HTML/JSON Fill Audit reports created
    assert audit.screenshot_path is not None and Path(audit.screenshot_path).is_file()
    assert audit.audit_html_path is not None and Path(audit.audit_html_path).is_file()
    assert audit.audit_json_path is not None and Path(audit.audit_json_path).is_file()

    html_report = Path(audit.audit_html_path).read_text(encoding="utf-8")
    assert "data:image/png;base64," in html_report

    # Resume auto-parse overwrite was corrected, conditional Current City revealed & filled,
    # custom combobox filled, radio/checkboxes filled.
    by_label = {entry.field_label: entry for entry in audit.fields}
    assert by_label["Full Name"].filled_value == "Aarav Sharma"
    assert by_label["Full Name"].was_auto_parsed is True
    assert by_label["Email Address"].filled_value == "aarav.sharma@example.com"
    assert by_label["Phone Number"].filled_value == "9876543210"
    assert by_label["LinkedIn URL"].filled_value == "https://linkedin.com/in/example"
    assert by_label["GitHub URL"].filled_value == "https://github.com/example"
    assert by_label["Willing to Relocate"].filled_value == "Yes"
    assert by_label["Notice Period"].filled_value == "Immediate"
    assert by_label["Are you legally authorized to work in India?"].filled_value == "Yes"
    assert "Current City" in by_label
    assert by_label["Current City"].filled_value == "Bengaluru"
    assert by_label["Why do you want to join this role?"].resolution_tier.value == "llm"

    # applied_jobs.txt MUST NOT be written in dry-run
    assert not temp_state_db.applied_jobs_path.exists()

    # Verify DB row persisted
    db_row = temp_state_db.get_attempt(audit.attempt_id)  # type: ignore[arg-type]
    assert db_row is not None and db_row["status"] == "dry_run_passed"


async def test_dry_run_browser_never_fires_submit_even_if_click_submit_called(
    fixtures_dir: Path,
    sample_profile: CandidateProfile,
) -> None:
    form_url = (fixtures_dir / "full_application_form.html").resolve().as_uri()
    adapter = GenericFormAdapter()
    job = CandidateJob(job_url=form_url, application_url=form_url)
    ctx = ApplyContext(mode=RunMode.DRY_RUN, allow_live_submit=False, profile=sample_profile, candidate_job=job)

    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=True)
        page = await browser.new_page()
        try:
            await adapter.open_form(page, form_url)
            await adapter.highlight_submit_blocked(page)
            badge_text = await page.locator("#openhire-dry-run-badge").text_content()
            assert badge_text == "DRY RUN — SUBMIT BLOCKED"
            with pytest.raises(SubmitBlockedError):
                await adapter.click_submit(page, ctx)
            submit_count = await page.evaluate("() => window.__submitCount")
            assert submit_count == 0
        finally:
            await browser.close()


async def test_captcha_sensitive_and_conditional_notice_period_blocking(
    fixtures_dir: Path,
    sample_profile: CandidateProfile,
    temp_state_db: ApplyStateDB,
    tmp_path: Path,
) -> None:
    # Configure 30-day notice period so "Are you currently serving a notice period?" -> "Yes"
    # and conditional "Notice period (days)" gets revealed and filled with "30"!
    profile_with_notice = sample_profile.model_copy(deep=True)
    profile_with_notice.employment_preferences.notice_period_days = 30
    profile_with_notice.employment_preferences.immediate_joiner = False

    form_url = (fixtures_dir / "captcha_and_sensitive_form.html").resolve().as_uri()
    job = CandidateJob(
        job_url=form_url,
        application_url=form_url,
        ats_platform="generic",
        company_name="SecureCorp",
        job_title="Junior Backend Engineer",
    )

    audit = await run_job_application(
        job,
        mode=RunMode.AUTO_SUBMIT,
        profile=profile_with_notice,
        state_db=temp_state_db,
        allow_live_submit=True,
        headless=True,
        artifacts_dir=tmp_path / "artifacts",
        applied_jobs_path=temp_state_db.applied_jobs_path,
        browser_profile_dir=None,
        jitter_min_ms=0,
        jitter_max_ms=0,
        resume_settle_ms=100,
    )

    assert audit.captcha_detected is True
    assert audit.submit_clicked is False
    assert audit.status == AttemptStatus.PAUSED_NEEDS_VERIFICATION
    assert audit.gate_report is not None and audit.gate_report.all_passed is False

    by_label = {e.field_label: e for e in audit.fields}
    assert by_label["Are you currently serving a notice period?"].filled_value == "Yes"
    assert "Notice period (days)" in by_label
    assert by_label["Notice period (days)"].filled_value == "30"
    assert by_label["Enter your PAN card number"].needs_human is True
    assert not temp_state_db.applied_jobs_path.exists()


@respx.mock
async def test_auto_submit_e2e_with_all_gates_passing(
    fixtures_dir: Path,
    sample_profile: CandidateProfile,
    temp_state_db: ApplyStateDB,
    tmp_path: Path,
) -> None:
    _mock_ollama_high_confidence()
    temp_state_db.upsert_answer("Available Start Date", "2026-06-01", scope="global")
    temp_state_db.upsert_answer("Preferred Work Cities", "Bengaluru, Remote", scope="global")
    temp_state_db.upsert_answer("I confirm all details are accurate", "Yes", scope="global")

    form_url = (fixtures_dir / "full_application_form.html").resolve().as_uri()
    job = CandidateJob(
        job_url=form_url,
        application_url=form_url,
        ats_platform="generic",
        company_name="Acme Labs",
        job_title="Backend Engineer Intern",
        matched_track="backend_intern",
    )

    audit = await run_job_application(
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

    assert audit.status == AttemptStatus.SUBMITTED
    assert audit.submit_clicked is True
    assert audit.confirmation_text is not None
    assert "Thank you for applying" in audit.confirmation_text

    # Closed-loop feedback synced URL to applied_jobs.txt
    assert temp_state_db.applied_jobs_path.is_file()
    assert form_url in temp_state_db.applied_jobs_path.read_text(encoding="utf-8")


async def test_verify_confirmation_rejects_client_validation_error(fixtures_dir: Path) -> None:
    err_url = (fixtures_dir / "validation_error_form.html").resolve().as_uri()
    adapter = GenericFormAdapter()
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=True)
        page = await browser.new_page()
        try:
            await adapter.open_form(page, err_url)
            await page.locator("#submit-btn").click()
            ok, msg = await adapter.verify_confirmation(page)
            assert ok is False
            assert "Invalid phone format" in msg
        finally:
            await browser.close()


async def test_inspect_url_extracts_all_visible_fields(fixtures_dir: Path) -> None:
    form_url = (fixtures_dir / "full_application_form.html").resolve().as_uri()
    fields = await inspect_url(form_url, headless=True)
    types = {f.field_type for f in fields}
    assert FieldType.FILE in types
    assert FieldType.TEXT in types
    assert FieldType.EMAIL in types
    assert FieldType.TEL in types
    assert FieldType.URL in types
    assert FieldType.NUMBER in types
    assert FieldType.DATE in types
    assert FieldType.SELECT_NATIVE in types
    assert FieldType.COMBOBOX_CUSTOM in types
    assert FieldType.RADIO_GROUP in types
    assert FieldType.CHECKBOX_GROUP in types
    assert FieldType.CHECKBOX_SINGLE in types
    assert FieldType.TEXTAREA in types
    # Conditional field is hidden initially
    assert all(f.label != "Current City" for f in fields)


def test_cli_auto_submit_requires_confirm_flag_and_answer_bank_commands(
    tmp_path: Path,
    capsys,
) -> None:
    db_path = tmp_path / "cli_state.db"
    rc_blocked = cli_main(["auto-submit", "--source", "https://example.com/job"])
    assert rc_blocked == 2

    rc_add = cli_main(
        [
            "answer-bank",
            "--state-db",
            str(db_path),
            "add",
            "--question",
            "Expected notice?",
            "--answer",
            "Immediate",
        ]
    )
    assert rc_add == 0
    capsys.readouterr()

    rc_list = cli_main(["answer-bank", "--state-db", str(db_path), "list"])
    assert rc_list == 0
    captured = capsys.readouterr().out
    data = json.loads(captured)
    assert len(data) == 1
    assert data[0]["answer_value"] == "Immediate"

    rc_del = cli_main(
        ["answer-bank", "--state-db", str(db_path), "delete", "--id", str(data[0]["id"])]
    )
    assert rc_del == 0


@respx.mock
def test_cli_dry_run_produces_screenshot_and_html_report(
    fixtures_dir: Path,
    sample_resume_pdf: Path,
    tmp_path: Path,
    capsys,
) -> None:
    _mock_ollama_high_confidence()
    import yaml

    example_cfg = Path(__file__).resolve().parents[2] / "config" / "candidate_profile.example.yaml"
    raw = yaml.safe_load(example_cfg.read_text(encoding="utf-8"))
    raw["resumes"]["default"] = str(sample_resume_pdf)
    profile_path = tmp_path / "profile.yaml"
    profile_path.write_text(yaml.safe_dump(raw), encoding="utf-8")

    db_path = tmp_path / "apply_state.db"
    applied_path = tmp_path / "applied_jobs.txt"
    artifacts_dir = tmp_path / "artifacts"
    form_url = (fixtures_dir / "full_application_form.html").resolve().as_uri()

    rc = cli_main(
        [
            "dry-run",
            "--source",
            form_url,
            "--profile",
            str(profile_path),
            "--state-db",
            str(db_path),
            "--applied-jobs",
            str(applied_path),
            "--artifacts-dir",
            str(artifacts_dir),
            "--browser-profile",
            "none",
            "--headless",
        ]
    )
    assert rc == 0
    out = capsys.readouterr().out
    assert "mode=dry-run" in out
    assert "submit_clicked=False" in out
    assert list(artifacts_dir.glob("dry_run_*.png"))
    assert list(artifacts_dir.glob("dry_run_*.html"))
    assert list(artifacts_dir.glob("dry_run_*.json"))

