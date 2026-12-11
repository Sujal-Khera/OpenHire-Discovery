"""Base ATS adapter contract with hard SubmitBlockedError safety guard."""

from __future__ import annotations

from abc import ABC, abstractmethod
from pathlib import Path

from playwright.async_api import Frame, Page

from ..answer_resolver import AnswerResolver
from ..field_extractor import extract_form_fields
from ..models import (
    ApplyContext,
    FieldAuditEntry,
    FieldType,
    FormField,
    ResolutionTier,
    RunMode,
    SafetyGateReport,
)
from ..safety_gates import SubmitBlockedError
from ..widget_driver import WidgetDriver, match_best_option

_MAX_CONDITIONAL_PASSES = 3

_CAPTCHA_SELECTORS: tuple[str, ...] = (
    "iframe[src*='recaptcha']",
    "iframe[src*='google.com/recaptcha']",
    "iframe[src*='hcaptcha']",
    "iframe[src*='turnstile']",
    "iframe[src*='challenges.cloudflare.com']",
    ".g-recaptcha",
    ".h-captcha",
    ".cf-turnstile",
    "[data-sitekey]",
    "input[name*='captcha' i]",
    "input[id*='captcha' i]",
    "img[src*='captcha' i]",
)


class BaseApplyAdapter(ABC):
    """Abstract base class for ATS application adapters."""

    ats_name: str = "base"

    def __init__(self) -> None:
        self._closed_reason: str | None = None

    @abstractmethod
    async def open_form(self, page: Page, url: str) -> Page | Frame:
        """Navigate to ``url`` and return the active Page or Frame containing the form."""

    async def detect_closed_job(
        self, page: Page, *, status_code: int | None = None
    ) -> str | None:
        """Fast-fail detector for closed, expired, or filled job postings."""
        if status_code in (404, 410):
            return f"HTTP {status_code} (job posting not found or gone)"
        try:
            reason = await page.evaluate(
                r"""() => {
                  const phrases = [
                    "no longer accepting applications",
                    "position has been filled",
                    "position is filled",
                    "job is closed",
                    "this job is no longer available",
                    "job posting has expired",
                    "applications are closed",
                    "listing has expired",
                    "job not found",
                    "this position is no longer open",
                    "we're no longer accepting",
                    "no longer open for applications"
                  ];
                  const banner = document.querySelector(".closed-job, .job-closed, .zr-job-closed, [data-qa='job-closed'], .posting-closed");
                  if (banner) {
                    const st = window.getComputedStyle(banner);
                    if (st.display !== "none" && st.visibility !== "hidden") {
                      const bt = (banner.textContent || "").replace(/\s+/g, " ").trim();
                      if (bt) return bt.slice(0, 160);
                    }
                  }
                  const hasApplyOrForm = Array.from(
                    document.querySelectorAll("input[type='file'], form input:not([type='hidden']), button, a")
                  ).some(el => {
                    const st = window.getComputedStyle(el);
                    if (st.display === "none" || st.visibility === "hidden") return false;
                    const r = el.getBoundingClientRect();
                    if (r.width === 0 && r.height === 0) return false;
                    if (el.tagName === "INPUT" || el.tagName === "FORM") return true;
                    return /\b(apply(\s+now|\s+for\s+this\s+job)?|i'?m\s+interested|submit\s+application)\b/i.test((el.textContent || "").trim());
                  });
                  const bodyTxt = (document.body?.innerText || "").replace(/\s+/g, " ").trim();
                  const low = bodyTxt.toLowerCase();
                  for (const phrase of phrases) {
                    if (low.includes(phrase)) {
                      if (!hasApplyOrForm || phrase === "no longer accepting applications" || phrase === "job not found") {
                        return phrase;
                      }
                    }
                  }
                  return null;
                }"""
            )
            return str(reason) if reason else None
        except Exception:
            return None

    async def upload_resume_first(
        self,
        target: Page | Frame,
        resume_path: Path | None,
        driver: WidgetDriver,
        *,
        settle_ms: int = 2500,
    ) -> bool:
        """Upload the candidate's resume PDF first and wait for ATS auto-parsing."""
        if resume_path is None or not resume_path.is_file():
            return False
        return await driver.upload_resume_first(target, resume_path, settle_ms=settle_ms)

    async def fill_step(
        self,
        target: Page | Frame,
        context: ApplyContext,
        resolver: AnswerResolver,
        driver: WidgetDriver,
        *,
        step_index: int = 0,
        upload_resume: bool = True,
    ) -> tuple[list[FormField], list[FieldAuditEntry], bool]:
        """Execute resume-first upload, 3-tier resolution, widget fill, and conditional re-scans.

        Returns ``(final_fields, audit_entries, resume_attached)``.
        """
        resume_attached = False
        if upload_resume and context.resume_path is not None:
            resume_attached = await self.upload_resume_first(
                target,
                context.resume_path,
                driver,
                settle_ms=context.resume_settle_ms,
            )

        audit_by_key: dict[str, FieldAuditEntry] = {}
        processed_keys: set[str] = set()

        for pass_idx in range(1 + _MAX_CONDITIONAL_PASSES):
            fields = await extract_form_fields(target)
            if not fields:
                break

            candidates_this_pass: list[FormField] = []
            for fld in fields:
                key = f"{fld.selector}::{fld.label}"
                if pass_idx == 0:
                    candidates_this_pass.append(fld)
                else:
                    if key not in processed_keys or (fld.required and not fld.is_filled()):
                        candidates_this_pass.append(fld)

            if pass_idx > 0 and not candidates_this_pass:
                break

            made_progress = False
            for fld in candidates_this_pass:
                key = f"{fld.selector}::{fld.label}"
                processed_keys.add(key)

                if "captcha" in fld.label.casefold() or (fld.name and "captcha" in fld.name.casefold()):
                    audit_by_key[key] = FieldAuditEntry(
                        attempt_id=context.attempt_id,
                        step_index=step_index,
                        field_id=fld.field_id,
                        field_label=fld.label,
                        field_type=fld.field_type,
                        required=fld.required,
                        options=fld.options,
                        filled_value=None,
                        resolution_tier=ResolutionTier.UNFILLED,
                        confidence=0.0,
                        needs_human=True,
                        reasoning="CAPTCHA input requires human verification",
                    )
                    continue

                if fld.field_type == FieldType.FILE:
                    if fld.is_filled():
                        resume_attached = True
                        audit_by_key[key] = FieldAuditEntry(
                            attempt_id=context.attempt_id,
                            step_index=step_index,
                            field_id=fld.field_id,
                            field_label=fld.label,
                            field_type=fld.field_type,
                            required=fld.required,
                            options=fld.options,
                            filled_value=str(fld.current_value),
                            resolution_tier=ResolutionTier.PROFILE,
                            confidence=1.0,
                            needs_human=False,
                            reasoning="Resume file verified attached",
                        )
                    else:
                        res = await resolver.resolve_field(fld, context.candidate_job)
                        if res.tier == ResolutionTier.UNFILLED and not fld.required:
                            audit_by_key[key] = FieldAuditEntry(
                                attempt_id=context.attempt_id,
                                step_index=step_index,
                                field_id=fld.field_id,
                                field_label=fld.label,
                                field_type=fld.field_type,
                                required=fld.required,
                                options=fld.options,
                                filled_value=None,
                                resolution_tier=ResolutionTier.UNFILLED,
                                confidence=1.0,
                                needs_human=False,
                                reasoning="Optional document upload skipped",
                            )
                            continue
                        filled_ok = False
                        if not res.needs_human and res.effective_value is not None:
                            filled_ok = await driver.fill_field(target, fld, res.effective_value)
                            if filled_ok:
                                resume_attached = True
                                made_progress = True
                        audit_by_key[key] = FieldAuditEntry(
                            attempt_id=context.attempt_id,
                            step_index=step_index,
                            field_id=fld.field_id,
                            field_label=fld.label,
                            field_type=fld.field_type,
                            required=fld.required,
                            options=fld.options,
                            filled_value=str(res.effective_value) if filled_ok else None,
                            resolution_tier=res.tier if filled_ok else ResolutionTier.UNFILLED,
                            confidence=res.confidence if filled_ok else 0.0,
                            needs_human=res.needs_human or (fld.required and not filled_ok),
                            reasoning=res.reasoning,
                        )
                    continue

                # Discover custom combobox options dynamically before resolution
                if fld.field_type == FieldType.COMBOBOX_CUSTOM and not fld.options:
                    discovered = await driver.discover_combobox_options(target, fld)
                    if discovered:
                        fld = fld.model_copy(update={"options": discovered})

                was_auto_parsed = fld.is_filled()
                res = await resolver.resolve_field(fld, context.candidate_job)

                # Decide whether to fill/override:
                # - Always fill if currently empty and resolver produced a valid answer.
                # - If auto-parsed by resume upload, verify/override when Tier 1/2 disagrees.
                filled_value_str: str | None = (
                    ", ".join(fld.current_value)
                    if isinstance(fld.current_value, list)
                    else (str(fld.current_value) if fld.current_value is not None else None)
                )
                filled_ok = False
                if not res.needs_human and res.effective_value is not None:
                    target_val = res.effective_value
                    should_write = not was_auto_parsed
                    if was_auto_parsed and res.tier in (ResolutionTier.PROFILE, ResolutionTier.ANSWER_BANK):
                        if str(filled_value_str if filled_value_str is not None else "").strip().casefold() != str(target_val).strip().casefold():
                            should_write = True
                        else:
                            filled_ok = True
                    if should_write:
                        filled_ok = await driver.fill_field(target, fld, target_val)
                        if filled_ok:
                            made_progress = True
                            filled_value_str = (
                                ", ".join(str(x) for x in target_val)
                                if isinstance(target_val, list)
                                else str(target_val)
                            )

                effective_tier = res.tier if (filled_ok or was_auto_parsed) else ResolutionTier.UNFILLED
                date_failed = fld.field_type == FieldType.DATE and not (filled_ok or was_auto_parsed) and not res.needs_human and res.effective_value is not None
                needs_human = res.needs_human or date_failed or (fld.required and not (filled_ok or was_auto_parsed))

                audit_by_key[key] = FieldAuditEntry(
                    attempt_id=context.attempt_id,
                    step_index=step_index,
                    field_id=fld.field_id,
                    field_label=fld.label,
                    field_type=fld.field_type,
                    required=fld.required,
                    options=fld.options,
                    filled_value=filled_value_str,
                    resolution_tier=effective_tier,
                    confidence=res.confidence if (filled_ok or was_auto_parsed) else res.confidence,
                    needs_human=needs_human,
                    reasoning=(
                        f"{res.reasoning} (auto-parsed verified)"
                        if was_auto_parsed and filled_ok
                        else res.reasoning
                    ).strip(),
                    was_auto_parsed=was_auto_parsed,
                )

            if pass_idx > 0 and not made_progress:
                break

        final_fields = await extract_form_fields(target)
        for fld in final_fields:
            if fld.field_type == FieldType.FILE and fld.is_filled():
                resume_attached = True
        return final_fields, list(audit_by_key.values()), resume_attached

    async def advance_next_step(self, target: Page | Frame) -> bool:
        """Advance multi-step wizards (SmartRecruiters, Rippling) to the next step.

        Default single-page adapters return False.
        """
        return False

    async def fill_all_steps(
        self,
        target: Page | Frame,
        context: ApplyContext,
        resolver: AnswerResolver,
        driver: WidgetDriver,
        *,
        max_steps: int = 6,
    ) -> tuple[list[FormField], list[FieldAuditEntry], bool]:
        """Run ``fill_step`` across 1 or more wizard steps without ever clicking Submit."""
        latest_fields, all_audits, resume_attached = await self.fill_step(
            target, context, resolver, driver, step_index=0, upload_resume=True
        )
        for step_index in range(1, max_steps):
            advanced = await self.advance_next_step(target)
            if not advanced:
                break
            step_fields, step_audits, step_resume = await self.fill_step(
                target,
                context,
                resolver,
                driver,
                step_index=step_index,
                upload_resume=not resume_attached,
            )
            if step_fields:
                latest_fields = step_fields
            all_audits.extend(step_audits)
            if step_resume:
                resume_attached = True
        return latest_fields, all_audits, resume_attached

    async def detect_captcha(self, target: Page | Frame) -> bool:
        """Detect active reCAPTCHA, hCaptcha, or Cloudflare Turnstile widgets."""
        selector_union = ", ".join(_CAPTCHA_SELECTORS)
        return bool(
            await target.evaluate(
                """(sel) => {
                  const nodes = Array.from(document.querySelectorAll(sel));
                  return nodes.some(el => {
                    const st = window.getComputedStyle(el);
                    if (st.display === "none" || st.visibility === "hidden") return false;
                    return true;
                  });
                }""",
                selector_union,
            )
        )

    async def find_submit_button(self, target: Page | Frame) -> str | None:
        """Return a unique CSS selector for the visible Submit button, or None."""
        return await target.evaluate(
            r"""() => {
              function isVisible(el) {
                const st = window.getComputedStyle(el);
                if (st.display === "none" || st.visibility === "hidden") return false;
                const r = el.getBoundingClientRect();
                return r.width > 0 && r.height > 0;
              }
              function buildSel(el) {
                if (el.id) return `#${CSS.escape(el.id)}`;
                if (el.getAttribute("data-testid")) return `[data-testid="${CSS.escape(el.getAttribute("data-testid"))}"]`;
                const tag = el.tagName.toLowerCase();
                if (el.getAttribute("type")) return `${tag}[type="${CSS.escape(el.getAttribute("type"))}"]`;
                return tag;
              }
              const explicit = Array.from(document.querySelectorAll("button[type='submit'], input[type='submit']")).filter(isVisible);
              if (explicit.length > 0) return buildSel(explicit[0]);
              const buttons = Array.from(document.querySelectorAll("button, a[role='button']")).filter(isVisible);
              const match = buttons.find(b => /\b(submit|apply(\s+now)?|send\s+application)\b/i.test((b.textContent || "").trim()));
              return match ? buildSel(match) : null;
            }"""
        )

    async def highlight_submit_blocked(self, target: Page | Frame) -> bool:
        """Draw a dashed highlight border and floating 'DRY RUN — SUBMIT BLOCKED' badge around Submit."""
        sel = await self.find_submit_button(target)
        if not sel:
            return False
        await target.evaluate(
            """(sel) => {
              const btn = document.querySelector(sel);
              if (!btn) return;
              btn.style.outline = "3px dashed #dc2626";
              btn.style.outlineOffset = "4px";
              btn.style.boxShadow = "0 0 0 6px rgba(22, 163, 74, 0.25)";
              const existing = document.getElementById("openhire-dry-run-badge");
              if (existing) existing.remove();
              const badge = document.createElement("div");
              badge.id = "openhire-dry-run-badge";
              badge.textContent = "DRY RUN — SUBMIT BLOCKED";
              badge.style.cssText = [
                "position: fixed",
                "top: 12px",
                "right: 12px",
                "z-index: 2147483647",
                "background: #dc2626",
                "color: #ffffff",
                "border: 2px dashed #22c55e",
                "padding: 8px 14px",
                "border-radius: 8px",
                "font-family: monospace",
                "font-weight: 700",
                "font-size: 13px",
                "box-shadow: 0 4px 12px rgba(0,0,0,0.25)"
              ].join(";");
              document.body.appendChild(badge);
            }""",
            sel,
        )
        return True

    async def click_submit(
        self,
        target: Page | Frame,
        context: ApplyContext,
        gate_report: SafetyGateReport | None = None,
    ) -> bool:
        """Hard-guarded submit click. Always raises SubmitBlockedError outside confirmed auto-submit."""
        if context.mode != RunMode.AUTO_SUBMIT or not context.allow_live_submit:
            raise SubmitBlockedError(
                "Live submission blocked outside --mode auto-submit --confirm-live-submit"
            )
        if gate_report is not None and not gate_report.all_passed:
            raise SubmitBlockedError(
                "Live submission blocked by pre-flight safety gates: "
                + "; ".join(gate_report.blocking_reasons)
            )
        sel = await self.find_submit_button(target)
        if not sel:
            raise SubmitBlockedError("Submit button not found on page")
        await target.locator(sel).first.click()
        return True

    async def verify_confirmation(self, page: Page) -> tuple[bool, str]:
        """Verify explicit submission confirmation and reject silent client-side validation errors."""
        result = await page.evaluate(
            r"""() => {
              const errNodes = Array.from(document.querySelectorAll(".error, [aria-invalid='true'], .field-error"));
              const visibleErrs = errNodes.filter(el => {
                const st = window.getComputedStyle(el);
                return st.display !== "none" && st.visibility !== "hidden" && (el.textContent || "").trim().length > 0;
              }).map(el => (el.textContent || "").trim());
              if (visibleErrs.length > 0) {
                return { ok: false, text: "Validation errors: " + visibleErrs.join("; ") };
              }
              const confEl = document.querySelector("[data-confirmation], .confirmation, .thank-you, #confirmation");
              if (confEl) {
                const st = window.getComputedStyle(confEl);
                if (st.display !== "none" && st.visibility !== "hidden") {
                  return { ok: true, text: (confEl.textContent || "").replace(/\s+/g, " ").trim() };
                }
              }
              const bodyTxt = (document.body.innerText || "").replace(/\s+/g, " ").trim();
              if (/(thank you for applying|application (has been )?(received|submitted)|successfully submitted)/i.test(bodyTxt)) {
                return { ok: true, text: bodyTxt.slice(0, 300) };
              }
              return { ok: false, text: "No explicit confirmation detected" };
            }"""
        )
        return bool(result["ok"]), str(result["text"])
