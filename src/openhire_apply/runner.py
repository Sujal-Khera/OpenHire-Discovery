"""Orchestration runner for inspect, dry-run, assisted, and auto-submit modes."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Callable

from playwright.async_api import BrowserContext, Page, async_playwright

from .answer_resolver import AnswerResolver, DEFAULT_OLLAMA_ENDPOINT, DEFAULT_OLLAMA_MODEL
from .ats import get_adapter
from .audit_report import write_audit_reports
from .field_extractor import extract_form_fields
from .models import (
    ApplyContext,
    AttemptAudit,
    AttemptStatus,
    CandidateJob,
    CandidateProfile,
    FieldAuditEntry,
    FieldType,
    FormField,
    RunMode,
    utc_now,
)
from .safety_gates import evaluate_safety_gates
from .state_db import ApplyStateDB, DEFAULT_APPLIED_JOBS_PATH, DEFAULT_STATE_DB_PATH
from .widget_driver import WidgetDriver

DEFAULT_BROWSER_PROFILE_DIR = Path("data/browser_profile")
DEFAULT_ARTIFACTS_DIR = Path("artifacts")


def build_browser_launch_kwargs(*, headless: bool) -> dict[str, object]:
    """Build Playwright Chromium launch kwargs (full native window for headed sessions)."""
    if headless:
        return {
            "headless": True,
            "args": ["--disable-blink-features=AutomationControlled"],
            "no_viewport": False,
        }
    return {
        "headless": False,
        "args": [
            "--start-maximized",
            "--disable-blink-features=AutomationControlled",
        ],
        "no_viewport": True,
    }


async def _open_browser_context(
    pw,
    *,
    headless: bool,
    user_data_dir: Path | None,
) -> tuple[BrowserContext, Callable[[], object]]:
    launch_opts = build_browser_launch_kwargs(headless=headless)
    args = list(launch_opts["args"])  # type: ignore[arg-type]
    no_viewport = bool(launch_opts["no_viewport"])

    if user_data_dir is not None:
        user_data_dir.mkdir(parents=True, exist_ok=True)
        ctx_kwargs: dict[str, object] = {
            "headless": headless,
            "args": args,
        }
        if no_viewport:
            ctx_kwargs["no_viewport"] = True
        ctx = await pw.chromium.launch_persistent_context(
            str(user_data_dir),
            **ctx_kwargs,
        )

        async def _close() -> None:
            await ctx.close()

        return ctx, _close

    browser = await pw.chromium.launch(headless=headless, args=args)
    ctx = await browser.new_context(no_viewport=True) if no_viewport else await browser.new_context()

    async def _close() -> None:
        await ctx.close()
        await browser.close()

    return ctx, _close


async def inspect_url(
    url: str,
    *,
    ats_platform: str = "generic",
    headless: bool = True,
    user_data_dir: Path | None = None,
) -> list[FormField]:
    """Read-only DOM extraction of visible form fields for a URL."""
    adapter = get_adapter(ats_platform, url)
    async with async_playwright() as pw:
        browser_ctx, close_fn = await _open_browser_context(
            pw, headless=headless, user_data_dir=user_data_dir
        )
        try:
            page = browser_ctx.pages[0] if browser_ctx.pages else await browser_ctx.new_page()
            page.set_default_timeout(5000)
            target = await adapter.open_form(page, url)
            return await extract_form_fields(target)
        finally:
            await close_fn()


async def run_job_application(
    job: CandidateJob,
    *,
    mode: RunMode,
    profile: CandidateProfile,
    state_db: ApplyStateDB,
    allow_live_submit: bool = False,
    headless: bool | None = None,
    pause_for_review: bool = False,
    artifacts_dir: Path = DEFAULT_ARTIFACTS_DIR,
    applied_jobs_path: Path = DEFAULT_APPLIED_JOBS_PATH,
    browser_profile_dir: Path | None = DEFAULT_BROWSER_PROFILE_DIR,
    jitter_min_ms: int = 50,
    jitter_max_ms: int = 180,
    resume_settle_ms: int = 8000,
    ollama_endpoint: str = DEFAULT_OLLAMA_ENDPOINT,
    ollama_model: str = DEFAULT_OLLAMA_MODEL,
    assisted_prompt_fn: Callable[[AttemptAudit], str] | None = None,
) -> AttemptAudit:
    """Execute one job application flow according to ``mode`` and safety gates."""
    if mode != RunMode.AUTO_SUBMIT:
        allow_live_submit = False

    resolved_headless = headless if headless is not None else (mode == RunMode.INSPECT)
    resume_path = profile.resolve_resume_path(job.matched_track)
    attempt_id = state_db.create_attempt(job, mode, status=AttemptStatus.QUEUED)

    context = ApplyContext(
        mode=mode,
        allow_live_submit=allow_live_submit,
        profile=profile,
        candidate_job=job,
        attempt_id=attempt_id,
        resume_path=resume_path,
        artifacts_dir=artifacts_dir,
        applied_jobs_path=applied_jobs_path,
        jitter_min_ms=jitter_min_ms,
        jitter_max_ms=jitter_max_ms,
        resume_settle_ms=resume_settle_ms,
        headless=resolved_headless,
        pause_for_review=pause_for_review,
    )

    adapter = get_adapter(job.ats_platform, job.application_url)
    resolver = AnswerResolver(
        profile,
        state_db=state_db,
        ollama_endpoint=ollama_endpoint,
        ollama_model=ollama_model,
        resume_path=resume_path,
    )
    driver = WidgetDriver(jitter_min_ms=jitter_min_ms, jitter_max_ms=jitter_max_ms)

    artifacts_dir.mkdir(parents=True, exist_ok=True)
    mode_slug = "dry_run" if mode == RunMode.DRY_RUN else mode.value.replace("-", "_")
    screenshot_file = artifacts_dir / f"{mode_slug}_{attempt_id}.png"

    fields: list[FormField] = []
    audits: list[FieldAuditEntry] = []
    captcha_detected = False
    submit_found = False
    submit_clicked = False
    confirmation_text: str | None = None
    error_message: str | None = None
    user_quit = False
    status = AttemptStatus.FAILED
    gate_report = None

    async with async_playwright() as pw:
        browser_ctx, close_fn = await _open_browser_context(
            pw, headless=resolved_headless, user_data_dir=browser_profile_dir
        )
        try:
            page: Page = (
                browser_ctx.pages[0] if browser_ctx.pages else await browser_ctx.new_page()
            )
            page.set_default_timeout(5000)
            target = await adapter.open_form(page, job.application_url)

            closed_reason = getattr(adapter, "_closed_reason", None) or await adapter.detect_closed_job(page)
            if closed_reason:
                await page.screenshot(path=str(screenshot_file), full_page=False)
                status = AttemptStatus.CLOSED_OR_FILLED
                error_message = f"Closed/filled posting: {closed_reason}"
                return _finalize_attempt(
                    attempt_id=attempt_id,
                    job=job,
                    mode=mode,
                    status=status,
                    audits=audits,
                    gate_report=gate_report,
                    captcha_detected=captcha_detected,
                    submit_found=submit_found,
                    submit_clicked=submit_clicked,
                    screenshot_file=screenshot_file,
                    confirmation_text=confirmation_text,
                    error_message=error_message,
                    artifacts_dir=artifacts_dir,
                    applied_jobs_path=applied_jobs_path,
                    state_db=state_db,
                )
            elif mode == RunMode.INSPECT:
                fields = await extract_form_fields(target)
                status = AttemptStatus.DRY_RUN_PASSED
                audit = AttemptAudit(
                    attempt_id=attempt_id,
                    job=job,
                    mode=mode,
                    status=status,
                    fields=[
                        FieldAuditEntry(
                            attempt_id=attempt_id,
                            step_index=0,
                            field_id=f.field_id,
                            field_label=f.label,
                            field_type=f.field_type,
                            required=f.required,
                            options=f.options,
                            filled_value=str(f.current_value) if f.current_value is not None else None,
                        )
                        for f in fields
                    ],
                    completed_at=utc_now(),
                )
                return audit

            fields, audits, resume_attached = await adapter.fill_all_steps(
                target, context, resolver, driver
            )
            state_db.record_field_audits(attempt_id, audits)

            captcha_detected = await adapter.detect_captcha(target)
            submit_found = (await adapter.find_submit_button(target)) is not None

            gate_report = evaluate_safety_gates(
                fields=fields,
                audits=audits,
                job=job,
                captcha_detected=captcha_detected,
                state_db=state_db,
                applied_jobs_path=applied_jobs_path,
                confidence_threshold=profile.policies.llm_confidence_threshold,
                resume_attached=resume_attached,
            )

            if mode == RunMode.DRY_RUN:
                await adapter.highlight_submit_blocked(target)
                await page.screenshot(path=str(screenshot_file), full_page=True)
                status = (
                    AttemptStatus.DRY_RUN_PASSED
                    if gate_report.all_passed
                    else AttemptStatus.DRY_RUN_INCOMPLETE
                )
                if pause_for_review:
                    input("Dry-run complete. Inspect browser tab, then press Enter to close...")

            elif mode == RunMode.ASSISTED:
                # Zero DOM tampering in assisted mode: no badges, overlays, or submit blockers.
                await _scroll_form_gently(target, adapter)

                filled_count = sum(
                    1
                    for f in audits
                    if f.filled_value is not None and str(f.filled_value).strip() != ""
                )
                attention_fields = [
                    f.field_label
                    for f in audits
                    if f.needs_human
                    or (
                        f.required
                        and (f.filled_value is None or str(f.filled_value).strip() == "")
                    )
                ]
                print(
                    f"\n--- Assisted Co-Pilot Summary [{job.company_name or job.ats_platform} — {job.job_title or job.application_url}] ---"
                )
                print(f"Fields filled: {filled_count}/{len(audits)}")
                if attention_fields:
                    print(f"Needs attention / unfilled required: {', '.join(attention_fields)}")
                else:
                    print("Needs attention / unfilled required: None")
                print(f"CAPTCHA detected: {'Yes' if captcha_detected else 'No'}")

                prompt_fn = assisted_prompt_fn or (
                    lambda _a: input(
                        "Review in browser, solve any CAPTCHA, and click Submit yourself. "
                        "Then press: [d]one (submitted) / [k]ip (not submitted) / [q]uit: "
                    )
                )
                preview_audit = AttemptAudit(
                    attempt_id=attempt_id,
                    job=job,
                    mode=mode,
                    status=AttemptStatus.PAUSED_NEEDS_HUMAN,
                    fields=audits,
                    gate_report=gate_report,
                    captcha_detected=captcha_detected,
                    submit_button_found=submit_found,
                    submit_clicked=False,
                    screenshot_path=str(screenshot_file) if screenshot_file.exists() else None,
                )
                choice = prompt_fn(preview_audit).strip().casefold()
                if choice in ("d", "done"):
                    try:
                        updated_fields = await extract_form_fields(target)
                        _learn_human_answers(state_db, audits, updated_fields, job)
                    except Exception:
                        pass
                    try:
                        ok, conf_txt = await adapter.verify_confirmation(page)
                        confirmation_text = conf_txt if ok else "User confirmed manual submission"
                    except Exception:
                        confirmation_text = "User confirmed manual submission"
                    try:
                        await page.screenshot(path=str(screenshot_file), full_page=True)
                    except Exception:
                        pass
                    status = AttemptStatus.SUBMITTED
                elif choice in ("q", "quit"):
                    try:
                        await page.screenshot(path=str(screenshot_file), full_page=True)
                    except Exception:
                        pass
                    status = AttemptStatus.SKIPPED_BY_USER
                    user_quit = True
                else:
                    try:
                        await page.screenshot(path=str(screenshot_file), full_page=True)
                    except Exception:
                        pass
                    status = AttemptStatus.SKIPPED_BY_USER

            elif mode == RunMode.AUTO_SUBMIT:
                await page.screenshot(path=str(screenshot_file), full_page=True)
                if not gate_report.all_passed or not allow_live_submit:
                    status = (
                        AttemptStatus.PAUSED_NEEDS_VERIFICATION
                        if captcha_detected
                        else AttemptStatus.PAUSED_NEEDS_HUMAN
                    )
                    error_message = "; ".join(gate_report.blocking_reasons) or "Live submit not confirmed"
                else:
                    submit_clicked = await adapter.click_submit(
                        target, context, gate_report=gate_report
                    )
                    await asyncio.sleep(0.5)
                    await page.screenshot(path=str(screenshot_file), full_page=True)
                    ok, conf_txt = await adapter.verify_confirmation(page)
                    if ok:
                        status = AttemptStatus.SUBMITTED
                        confirmation_text = conf_txt
                    else:
                        status = AttemptStatus.FAILED
                        error_message = conf_txt

        except Exception as exc:
            status = AttemptStatus.FAILED
            error_message = str(exc)
        finally:
            await close_fn()

    return _finalize_attempt(
        attempt_id=attempt_id,
        job=job,
        mode=mode,
        status=status,
        audits=audits,
        gate_report=gate_report,
        captcha_detected=captcha_detected,
        submit_found=submit_found,
        submit_clicked=submit_clicked,
        screenshot_file=screenshot_file,
        confirmation_text=confirmation_text,
        error_message=error_message,
        user_quit=user_quit,
        artifacts_dir=artifacts_dir,
        applied_jobs_path=applied_jobs_path,
        state_db=state_db,
    )


def _finalize_attempt(
    *,
    attempt_id: int,
    job: CandidateJob,
    mode: RunMode,
    status: AttemptStatus,
    audits: list[FieldAuditEntry],
    gate_report,
    captcha_detected: bool,
    submit_found: bool,
    submit_clicked: bool,
    screenshot_file: Path,
    confirmation_text: str | None,
    error_message: str | None,
    user_quit: bool = False,
    artifacts_dir: Path,
    applied_jobs_path: Path,
    state_db: ApplyStateDB,
) -> AttemptAudit:
    audit = AttemptAudit(
        attempt_id=attempt_id,
        job=job,
        mode=mode,
        status=status,
        fields=audits,
        gate_report=gate_report,
        captcha_detected=captcha_detected,
        submit_button_found=submit_found,
        submit_clicked=submit_clicked,
        screenshot_path=str(screenshot_file) if screenshot_file.exists() else None,
        screenshots=[str(screenshot_file)] if screenshot_file.exists() else [],
        confirmation_text=confirmation_text,
        error_message=error_message,
        user_quit=user_quit,
        completed_at=utc_now(),
    )
    _, json_path = write_audit_reports(audit, artifacts_dir)
    state_db.update_attempt_status(
        attempt_id,
        status,
        screenshot_path=audit.screenshot_path,
        audit_json_path=str(json_path),
        confirmation_text=confirmation_text,
        error_message=error_message,
    )
    if status == AttemptStatus.SUBMITTED:
        state_db.sync_submitted_to_applied_file(job.job_url, applied_jobs_path=applied_jobs_path)
    return audit


async def _scroll_form_gently(target, adapter) -> None:
    """Smoothly bring the submit/form region into view without covering CAPTCHA modals."""
    try:
        sel = await adapter.find_submit_button(target)
        if sel:
            await target.evaluate(
                """(sel) => {
                  const btn = document.querySelector(sel);
                  if (btn && typeof btn.scrollIntoView === "function") {
                    btn.scrollIntoView({ behavior: "smooth", block: "nearest" });
                  }
                }""",
                sel,
            )
    except Exception:
        pass


def _learn_human_answers(
    state_db: ApplyStateDB,
    audits: list[FieldAuditEntry],
    updated_fields: list[FormField],
    job: CandidateJob,
) -> None:
    """Persist human-supplied or edited field values into ``answer_bank``."""
    audit_by_label = {a.field_label: a for a in audits}
    for fld in updated_fields:
        if fld.field_type == FieldType.FILE or not fld.is_filled():
            continue
        if "captcha" in fld.label.casefold() or (fld.name and "captcha" in fld.name.casefold()):
            continue
        prev = audit_by_label.get(fld.label)
        cur_str = (
            ", ".join(str(v) for v in fld.current_value)
            if isinstance(fld.current_value, list)
            else str(fld.current_value)
        )
        if prev is None or prev.needs_human or (prev.filled_value or "") != cur_str:
            state_db.upsert_answer(
                fld.label,
                cur_str,
                scope="global",
                field_type=fld.field_type.value,
                verified_by_human=True,
            )


async def run_batch(
    jobs: list[CandidateJob],
    *,
    mode: RunMode,
    profile: CandidateProfile,
    state_db: ApplyStateDB,
    allow_live_submit: bool = False,
    headless: bool | None = None,
    pause_for_review: bool = False,
    artifacts_dir: Path = DEFAULT_ARTIFACTS_DIR,
    applied_jobs_path: Path = DEFAULT_APPLIED_JOBS_PATH,
    browser_profile_dir: Path | None = DEFAULT_BROWSER_PROFILE_DIR,
    jitter_min_ms: int = 50,
    jitter_max_ms: int = 180,
    resume_settle_ms: int = 8000,
    ollama_endpoint: str = DEFAULT_OLLAMA_ENDPOINT,
    ollama_model: str = DEFAULT_OLLAMA_MODEL,
) -> list[AttemptAudit]:
    """Run up to ``policies.max_applications_per_run`` applications with pacing."""
    cap = max(1, int(profile.policies.max_applications_per_run))
    capped_jobs = jobs[:cap]
    audits: list[AttemptAudit] = []
    for idx, job in enumerate(capped_jobs):
        if idx > 0 and mode == RunMode.AUTO_SUBMIT and profile.policies.min_delay_between_submits_sec > 0:
            await asyncio.sleep(profile.policies.min_delay_between_submits_sec)
        audit = await run_job_application(
            job,
            mode=mode,
            profile=profile,
            state_db=state_db,
            allow_live_submit=allow_live_submit,
            headless=headless,
            pause_for_review=pause_for_review,
            artifacts_dir=artifacts_dir,
            applied_jobs_path=applied_jobs_path,
            browser_profile_dir=browser_profile_dir,
            jitter_min_ms=jitter_min_ms,
            jitter_max_ms=jitter_max_ms,
            resume_settle_ms=resume_settle_ms,
            ollama_endpoint=ollama_endpoint,
            ollama_model=ollama_model,
        )
        audits.append(audit)
        if audit.user_quit:
            break
    return audits
