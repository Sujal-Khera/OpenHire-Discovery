"""5 Pre-Flight Safety Gates and SubmitBlockedError hard guard."""

from __future__ import annotations

from pathlib import Path

from .models import (
    CandidateJob,
    FieldAuditEntry,
    FieldType,
    FormField,
    ResolutionTier,
    SafetyGateReport,
    SafetyGateResult,
)
from .state_db import ApplyStateDB


class SubmitBlockedError(RuntimeError):
    """Raised when live form submission is attempted outside permitted auto-submit gates."""


def evaluate_safety_gates(
    *,
    fields: list[FormField],
    audits: list[FieldAuditEntry],
    job: CandidateJob,
    captcha_detected: bool,
    state_db: ApplyStateDB | None = None,
    applied_jobs_path: str | Path | None = None,
    confidence_threshold: float = 0.85,
    resume_attached: bool | None = None,
) -> SafetyGateReport:
    """Evaluate all 5 mandatory Pre-Flight Safety Gates before live submission."""
    gates: list[SafetyGateResult] = []

    # Gate 1: Zero unfilled required fields remaining after conditional re-scan
    unfilled_required = [
        f.label for f in fields if f.is_visible and f.required and not f.is_filled()
    ]
    gates.append(
        SafetyGateResult(
            gate_name="zero_unfilled_required",
            passed=len(unfilled_required) == 0,
            reason=(
                "All required fields are filled"
                if not unfilled_required
                else f"Unfilled required fields: {', '.join(unfilled_required)}"
            ),
            details={"unfilled_required": unfilled_required},
        )
    )

    # Gate 2: Zero needs_human flags and confidence >= threshold (default 0.85)
    flagged_human = [a.field_label for a in audits if a.needs_human]
    low_conf = [
        f"{a.field_label} ({a.confidence:.2f})"
        for a in audits
        if (
            (a.required or (a.filled_value is not None and str(a.filled_value).strip() != ""))
            and a.resolution_tier != ResolutionTier.UNFILLED
            and a.confidence < confidence_threshold
        )
    ]
    gate2_passed = len(flagged_human) == 0 and len(low_conf) == 0
    gate2_reasons: list[str] = []
    if flagged_human:
        gate2_reasons.append(f"needs_human fields: {', '.join(flagged_human)}")
    if low_conf:
        gate2_reasons.append(f"low confidence (<{confidence_threshold}): {', '.join(low_conf)}")
    gates.append(
        SafetyGateResult(
            gate_name="zero_needs_human_and_low_confidence",
            passed=gate2_passed,
            reason="Zero needs_human flags and all confidences meet threshold"
            if gate2_passed
            else "; ".join(gate2_reasons),
            details={"needs_human": flagged_human, "low_confidence": low_conf},
        )
    )

    # Gate 3: Resume PDF verified attached in the DOM
    file_fields = [f for f in fields if f.field_type == FieldType.FILE]
    if resume_attached is not None:
        attached = bool(resume_attached)
    elif file_fields:
        attached = any(f.is_filled() for f in file_fields)
    else:
        attached = False
    gates.append(
        SafetyGateResult(
            gate_name="resume_verified_attached",
            passed=attached,
            reason="Resume file verified attached"
            if attached
            else "No attached resume file verified in DOM",
            details={"file_fields": [f.label for f in file_fields]},
        )
    )

    # Gate 4: Duplicate guard cleared (apply_state.db + applied_jobs.txt)
    is_dup = False
    if state_db is not None:
        is_dup = state_db.is_duplicate_submission(
            job.job_url,
            job.application_url,
            job.company_name,
            job.job_title,
            applied_jobs_path=applied_jobs_path,
        )
    gates.append(
        SafetyGateResult(
            gate_name="duplicate_guard_cleared",
            passed=not is_dup,
            reason="Duplicate guard cleared"
            if not is_dup
            else "Job already recorded as submitted in apply_state.db or applied_jobs.txt",
            details={"duplicate_detected": is_dup},
        )
    )

    # Gate 5: No active CAPTCHA / Turnstile / reCAPTCHA / hCaptcha widget detected
    gates.append(
        SafetyGateResult(
            gate_name="no_active_captcha",
            passed=not captcha_detected,
            reason="No active CAPTCHA detected"
            if not captcha_detected
            else "Active CAPTCHA/anti-bot widget detected on form",
            details={"captcha_detected": captcha_detected},
        )
    )

    return SafetyGateReport(
        all_passed=all(g.passed for g in gates),
        gates=gates,
    )
