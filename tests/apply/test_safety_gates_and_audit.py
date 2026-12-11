"""Tests for the 5 Pre-Flight Safety Gates, SubmitBlockedError, and HTML/JSON audit reports."""

from __future__ import annotations

from pathlib import Path

import pytest

from openhire_apply.ats.generic import GenericFormAdapter
from openhire_apply.audit_report import write_audit_reports
from openhire_apply.models import (
    ApplyContext,
    AttemptAudit,
    AttemptStatus,
    CandidateJob,
    CandidateProfile,
    FieldAuditEntry,
    FieldType,
    FormField,
    ResolutionTier,
    RunMode,
)
from openhire_apply.safety_gates import SubmitBlockedError, evaluate_safety_gates
from openhire_apply.state_db import ApplyStateDB


def _base_job() -> CandidateJob:
    return CandidateJob(
        job_url="https://example.com/jobs/42",
        application_url="https://example.com/jobs/42/apply",
        ats_platform="generic",
        company_name="Acme",
        job_title="Backend Intern",
    )


def _passing_fields_and_audits() -> tuple[list[FormField], list[FieldAuditEntry]]:
    fields = [
        FormField(
            field_id="resume",
            selector="#resume",
            label="Resume",
            field_type=FieldType.FILE,
            required=True,
            current_value="aarav_resume.pdf",
        ),
        FormField(
            field_id="name",
            selector="#name",
            label="Full Name",
            field_type=FieldType.TEXT,
            required=True,
            current_value="Aarav Sharma",
        ),
    ]
    audits = [
        FieldAuditEntry(
            attempt_id=1,
            field_label="Resume",
            field_type=FieldType.FILE,
            required=True,
            filled_value="aarav_resume.pdf",
            resolution_tier=ResolutionTier.PROFILE,
            confidence=1.0,
            needs_human=False,
        ),
        FieldAuditEntry(
            attempt_id=1,
            field_label="Full Name",
            field_type=FieldType.TEXT,
            required=True,
            filled_value="Aarav Sharma",
            resolution_tier=ResolutionTier.PROFILE,
            confidence=1.0,
            needs_human=False,
        ),
    ]
    return fields, audits


def test_all_five_safety_gates(temp_state_db: ApplyStateDB) -> None:
    job = _base_job()
    fields, audits = _passing_fields_and_audits()

    # Happy path: all 5 pass
    ok_report = evaluate_safety_gates(
        fields=fields,
        audits=audits,
        job=job,
        captcha_detected=False,
        state_db=temp_state_db,
        confidence_threshold=0.85,
    )
    assert ok_report.all_passed is True
    assert len(ok_report.gates) == 5

    # Gate 1 fail: unfilled required
    fields_missing = list(fields) + [
        FormField(
            field_id="phone",
            selector="#phone",
            label="Phone",
            field_type=FieldType.TEL,
            required=True,
            current_value=None,
        )
    ]
    r1 = evaluate_safety_gates(
        fields=fields_missing,
        audits=audits,
        job=job,
        captcha_detected=False,
        state_db=temp_state_db,
    )
    assert r1.all_passed is False
    assert r1.gates[0].passed is False

    # Gate 2 fail: low confidence or needs_human
    audits_low = list(audits) + [
        FieldAuditEntry(
            field_label="Essay",
            field_type=FieldType.TEXTAREA,
            required=True,
            filled_value="Draft",
            resolution_tier=ResolutionTier.LLM,
            confidence=0.70,
            needs_human=True,
        )
    ]
    r2 = evaluate_safety_gates(
        fields=fields,
        audits=audits_low,
        job=job,
        captcha_detected=False,
        state_db=temp_state_db,
    )
    assert r2.all_passed is False
    assert r2.gates[1].passed is False

    # Gate 3 fail: resume not attached
    r3 = evaluate_safety_gates(
        fields=fields,
        audits=audits,
        job=job,
        captcha_detected=False,
        state_db=temp_state_db,
        resume_attached=False,
    )
    assert r3.all_passed is False
    assert r3.gates[2].passed is False

    # Gate 4 fail: duplicate in applied_jobs.txt
    temp_state_db.applied_jobs_path.write_text(f"{job.job_url}\n", encoding="utf-8")
    r4 = evaluate_safety_gates(
        fields=fields,
        audits=audits,
        job=job,
        captcha_detected=False,
        state_db=temp_state_db,
    )
    assert r4.all_passed is False
    assert r4.gates[3].passed is False
    temp_state_db.applied_jobs_path.unlink()

    # Gate 5 fail: CAPTCHA detected
    r5 = evaluate_safety_gates(
        fields=fields,
        audits=audits,
        job=job,
        captcha_detected=True,
        state_db=temp_state_db,
    )
    assert r5.all_passed is False
    assert r5.gates[4].passed is False


@pytest.mark.parametrize(
    ("mode", "allow_live"),
    [
        (RunMode.INSPECT, False),
        (RunMode.INSPECT, True),
        (RunMode.DRY_RUN, False),
        (RunMode.DRY_RUN, True),
        (RunMode.ASSISTED, False),
        (RunMode.ASSISTED, True),
        (RunMode.AUTO_SUBMIT, False),
    ],
)
async def test_click_submit_hard_guard_raises_submit_blocked_error(
    sample_profile: CandidateProfile,
    mode: RunMode,
    allow_live: bool,
) -> None:
    adapter = GenericFormAdapter()
    ctx = ApplyContext(
        mode=mode,
        allow_live_submit=allow_live,
        profile=sample_profile,
        candidate_job=_base_job(),
    )
    with pytest.raises(SubmitBlockedError):
        await adapter.click_submit(None, ctx)  # type: ignore[arg-type]


def test_audit_report_writes_html_and_json_with_embedded_screenshot(tmp_path: Path) -> None:
    shot = tmp_path / "dry_run_7.png"
    # Tiny 1x1 valid PNG bytes
    shot.write_bytes(
        b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
        b"\x08\x06\x00\x00\x00\x1f\x15c4\x00\x00\x00\nIDATx\x9cc\x00\x01\x00\x00"
        b"\x05\x00\x01\r\n-\xb4\x00\x00\x00\x00IEND\xaeB`\x82"
    )
    fields, audits = _passing_fields_and_audits()
    gate_report = evaluate_safety_gates(
        fields=fields,
        audits=audits,
        job=_base_job(),
        captcha_detected=False,
    )
    audit = AttemptAudit(
        attempt_id=7,
        job=_base_job(),
        mode=RunMode.DRY_RUN,
        status=AttemptStatus.DRY_RUN_PASSED,
        fields=audits,
        gate_report=gate_report,
        submit_button_found=True,
        submit_clicked=False,
        screenshot_path=str(shot),
        screenshots=[str(shot)],
    )
    html_path, json_path = write_audit_reports(audit, tmp_path)
    assert html_path.name == "dry_run_7.html"
    assert json_path.name == "dry_run_7.json"
    html_text = html_path.read_text(encoding="utf-8")
    assert "OpenHire Apply — Fill Audit Report" in html_text
    assert "data:image/png;base64," in html_text
    assert "Aarav Sharma" in html_text
    assert '"submit_clicked": false' in json_path.read_text(encoding="utf-8")
