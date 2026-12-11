"""Greenhouse ATS application adapter."""

from __future__ import annotations

import asyncio
from pathlib import Path
from urllib.parse import urlparse

from playwright.async_api import Frame, Page

from ..answer_resolver import AnswerResolver
from ..models import ApplyContext, FieldAuditEntry, FormField
from ..widget_driver import WidgetDriver
from .base import BaseApplyAdapter


class GreenhouseApplyAdapter(BaseApplyAdapter):
    """Thin ATS adapter for Greenhouse boards and custom-domain ``?gh_jid=`` iframes."""

    ats_name = "greenhouse"

    async def detect_closed_job(
        self, page: Page, *, status_code: int | None = None
    ) -> str | None:
        base_reason = await super().detect_closed_job(page, status_code=status_code)
        if base_reason:
            return base_reason
        try:
            extra = await page.evaluate(
                r"""() => {
                  const txt = (document.body?.innerText || "").replace(/\s+/g, " ").trim().toLowerCase();
                  const phrases = [
                    "couldn't find that page",
                    "sorry, we couldn't find that",
                    "the job you're looking for is no longer open",
                    "we couldn't find the job"
                  ];
                  for (const p of phrases) {
                    if (txt.includes(p)) return p;
                  }
                  return null;
                }"""
            )
            return str(extra) if extra else None
        except Exception:
            return None

    async def open_form(self, page: Page, url: str) -> Page | Frame:
        orig_parts = [p for p in urlparse(url).path.split("/") if p]
        resp = await page.goto(url, wait_until="domcontentloaded", timeout=15000)
        self._closed_reason = await self.detect_closed_job(
            page, status_code=resp.status if resp else None
        )
        if self._closed_reason:
            return page

        cur_parts = [p for p in urlparse(page.url).path.split("/") if p]
        if (
            "greenhouse.io" in page.url.casefold()
            and "jobs" in orig_parts
            and "jobs" not in cur_parts
            and len(cur_parts) <= 1
        ):
            self._closed_reason = "Redirected to Greenhouse board root (job closed or removed)"
            return page

        try:
            await page.wait_for_selector(
                "#grnhse_iframe, iframe[src*='greenhouse'], #application_form, "
                "input[type='file'], form input:not([type='hidden']), "
                "button:has-text('Apply'), a:has-text('Apply')",
                timeout=5000,
            )
        except Exception:
            pass
        await asyncio.sleep(0.15)

        # Check embedded ?gh_jid= iframe
        iframe_loc = page.locator("#grnhse_iframe, iframe[src*='greenhouse']").first
        if await iframe_loc.count() > 0:
            try:
                handle = await iframe_loc.element_handle(timeout=3000)
                if handle is not None:
                    frame = await handle.content_frame()
                    if frame is not None:
                        try:
                            await frame.wait_for_selector(
                                "input[type='file'], input:not([type='hidden']), [role='combobox']",
                                timeout=5000,
                            )
                        except Exception:
                            pass
                        return frame
            except Exception:
                pass

        has_form = await self._has_visible_form_controls(page)
        if not has_form:
            apply_btn = page.locator(
                "button:has-text('Apply for this job'), a:has-text('Apply for this job'), "
                "#apply_button, button:has-text('Apply'), a:has-text('Apply')"
            ).first
            if await apply_btn.count() > 0 and await apply_btn.is_visible():
                try:
                    await apply_btn.click(timeout=4000)
                    await page.wait_for_selector(
                        "#application_form, input[type='file'], form input:not([type='hidden']), [role='combobox']",
                        timeout=5000,
                    )
                except Exception:
                    pass
        return page

    async def _has_visible_form_controls(self, target: Page | Frame) -> bool:
        try:
            return bool(
                await target.evaluate(
                    """() => {
                      const els = Array.from(document.querySelectorAll("#application_form input:not([type='hidden']), input[type='file'], form input:not([type='hidden']), [role='combobox']"));
                      return els.some(el => {
                        const st = window.getComputedStyle(el);
                        const r = el.getBoundingClientRect();
                        return st.display !== "none" && st.visibility !== "hidden" && (r.width > 0 || r.height > 0);
                      });
                    }"""
                )
            )
        except Exception:
            return False

    async def upload_resume_first(
        self,
        target: Page | Frame,
        resume_path: Path | None,
        driver: WidgetDriver,
        *,
        settle_ms: int = 8000,
    ) -> bool:
        if resume_path is None or not resume_path.is_file():
            return False
        gh_resume = target.locator(
            "#resume, input[type='file'][name*='resume' i], input[type='file']"
        ).first
        if await gh_resume.count() > 0:
            try:
                await gh_resume.set_input_files(str(resume_path.resolve()), timeout=4000)
                await gh_resume.dispatch_event("change")
                await driver.wait_for_resume_parse_settle(target, max_wait_ms=settle_ms)
                return True
            except Exception:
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
        fields, audits, resume_attached = await super().fill_step(
            target,
            context,
            resolver,
            driver,
            step_index=step_index,
            upload_resume=upload_resume,
        )
        # Ensure Greenhouse intl-tel-input country dropdown never stays open over React-Select fields
        try:
            await target.evaluate(
                """() => {
                  const iti = document.querySelector(".iti__country-list:not(.iti__hide)");
                  if (iti && document.activeElement) document.activeElement.blur();
                }"""
            )
        except Exception:
            pass
        return fields, audits, resume_attached

    async def detect_security_code_prompt(self, target: Page | Frame) -> bool:
        """Detect Greenhouse's 8-character email security code challenge."""
        try:
            return bool(
                await target.evaluate(
                    r"""() => {
                      const el = document.querySelector("#security_code, input[name*='security_code' i], input[name*='verification_code' i]");
                      if (el) {
                        const r = el.getBoundingClientRect();
                        const st = window.getComputedStyle(el);
                        if (st.display !== "none" && st.visibility !== "hidden" && r.width > 0 && r.height > 0) return true;
                      }
                      const txt = (document.body?.innerText || "").toLowerCase();
                      return txt.includes("8-character") || (txt.includes("verification code") && txt.includes("email"));
                    }"""
                )
            )
        except Exception:
            return False

    async def detect_captcha(self, target: Page | Frame) -> bool:
        if await super().detect_captcha(target):
            return True
        return await self.detect_security_code_prompt(target)

    async def find_submit_button(self, target: Page | Frame) -> str | None:
        sel = await target.evaluate(
            r"""() => {
              function isVisible(el) {
                const st = window.getComputedStyle(el);
                if (st.display === "none" || st.visibility === "hidden") return false;
                const r = el.getBoundingClientRect();
                return r.width > 0 && r.height > 0;
              }
              const byId = document.querySelector("#submit_app");
              if (byId && isVisible(byId)) return "#submit_app";
              const btns = Array.from(document.querySelectorAll("button[type='submit'], input[type='submit'], button")).filter(isVisible);
              const match = btns.find(b => /\bsubmit\s+application\b/i.test((b.textContent || b.value || "").trim()));
              if (!match) return null;
              if (match.id) return `#${CSS.escape(match.id)}`;
              return match.tagName.toLowerCase() + (match.type ? `[type="${CSS.escape(match.type)}"]` : "");
            }"""
        )
        return sel or await super().find_submit_button(target)

    async def verify_confirmation(self, page: Page) -> tuple[bool, str]:
        ok, msg = await super().verify_confirmation(page)
        if ok or msg.startswith("Validation errors:"):
            return ok, msg
        res = await page.evaluate(
            r"""() => {
              const conf = document.querySelector("#application_confirmation, [data-confirmation]");
              if (conf) {
                const st = window.getComputedStyle(conf);
                if (st.display !== "none" && st.visibility !== "hidden") {
                  return { ok: true, text: (conf.textContent || "").replace(/\s+/g, " ").trim() };
                }
              }
              const txt = (document.body.innerText || "").replace(/\s+/g, " ").trim();
              if (/(thank you for applying|your application has been submitted|application received)/i.test(txt)) {
                return { ok: true, text: txt.slice(0, 300) };
              }
              return { ok: false, text: "No Greenhouse confirmation detected" };
            }"""
        )
        return bool(res["ok"]), str(res["text"])
