"""Zoho Recruit ATS application adapter."""

from __future__ import annotations

import asyncio
from pathlib import Path

from playwright.async_api import Frame, Page

from ..widget_driver import WidgetDriver
from .base import BaseApplyAdapter

_ZOHO_CAPTCHA_SELECTORS: tuple[str, ...] = (
    "#captcha",
    "img[src*='captcha' i]",
    "input[name*='captcha' i]",
    "input[id*='captcha' i]",
    ".zr-captcha",
    "[data-zoho-captcha]",
)


class ZohoRecruitApplyAdapter(BaseApplyAdapter):
    """Thin ATS adapter for Zoho Recruit portals (``/jobs/Careers/{id}``)."""

    ats_name = "zohorecruit"

    async def open_form(self, page: Page, url: str) -> Page | Frame:
        resp = await page.goto(url, wait_until="domcontentloaded", timeout=15000)
        if "accounts.zoho." in page.url.casefold():
            self._closed_reason = "Login required (redirected to Zoho Accounts sign-in)"
            return page
        self._closed_reason = await self.detect_closed_job(
            page, status_code=resp.status if resp else None
        )
        if self._closed_reason:
            return page
        await asyncio.sleep(0.1)

        has_form = await self._has_visible_form_controls(page)
        if not has_form:
            interested_btn = page.locator(
                "button:has-text('interested'), a:has-text('interested'), "
                "input[value*='interested' i], button:has-text('Apply Now'), a:has-text('Apply Now'), "
                "button:has-text('Apply here'), a:has-text('Apply here'), "
                "button:has-text('Apply'), a:has-text('Apply')"
            ).first
            if await interested_btn.count() > 0 and await interested_btn.is_visible():
                try:
                    await interested_btn.click(timeout=4000)
                    await page.wait_for_selector(
                        "crux-text-component, lyte-input, lyte-dropdown, "
                        "input[type='file'], form input:not([type='hidden'])",
                        timeout=5000,
                    )
                except Exception:
                    pass
                await asyncio.sleep(0.2)

        if "accounts.zoho." in page.url.casefold():
            self._closed_reason = "Login required (redirected to Zoho Accounts sign-in)"
            return page

        # Support iframe-embedded Zoho Recruit candidate forms
        if not await self._has_visible_form_controls(page):
            for frame in page.frames:
                if frame == page.main_frame:
                    continue
                if "zohorecruit" in (frame.url or "").casefold():
                    if await self._has_visible_form_controls(frame):
                        return frame
        return page

    async def _has_visible_form_controls(self, target: Page | Frame) -> bool:
        try:
            return bool(
                await target.evaluate(
                    """() => {
                      const els = Array.from(document.querySelectorAll("crux-text-component, lyte-input, lyte-dropdown, input[type='file'], form input:not([type='hidden'])"));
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
        # Zoho Recruit often labels the autofill CV upload specifically
        zoho_file = target.locator(
            "input[type='file'][name*='resume' i], input[type='file'][name*='cv' i], "
            ".zr-cv-upload input[type='file'], input[type='file']"
        ).first
        if await zoho_file.count() > 0:
            try:
                await zoho_file.set_input_files(str(resume_path.resolve()), timeout=4000)
                await zoho_file.dispatch_event("change")
                await driver.wait_for_resume_parse_settle(target, max_wait_ms=settle_ms)
                return True
            except Exception:
                return False
        return await driver.upload_resume_first(target, resume_path, settle_ms=settle_ms)

    async def detect_captcha(self, target: Page | Frame) -> bool:
        if await super().detect_captcha(target):
            return True
        sel_union = ", ".join(_ZOHO_CAPTCHA_SELECTORS)
        return bool(
            await target.evaluate(
                """(sel) => {
                  return Array.from(document.querySelectorAll(sel)).some(el => {
                    const st = window.getComputedStyle(el);
                    if (st.display === "none" || st.visibility === "hidden") return false;
                    const r = el.getBoundingClientRect();
                    return r.width > 0 || r.height > 0;
                  });
                }""",
                sel_union,
            )
        )

    async def find_submit_button(self, target: Page | Frame) -> str | None:
        sel = await target.evaluate(
            r"""() => {
              function isVisible(el) {
                const st = window.getComputedStyle(el);
                if (st.display === "none" || st.visibility === "hidden") return false;
                const r = el.getBoundingClientRect();
                return r.width > 0 && r.height > 0;
              }
              function buildSel(el) {
                if (el.id) return `#${CSS.escape(el.id)}`;
                const tag = el.tagName.toLowerCase();
                if (el.getAttribute("type")) return `${tag}[type="${CSS.escape(el.getAttribute("type"))}"]`;
                return tag;
              }
              const candidates = Array.from(document.querySelectorAll("button[type='submit'], input[type='submit'], button")).filter(isVisible);
              const match = candidates.find(el => /\bsubmit\s+application\b/i.test((el.textContent || el.value || "").trim()));
              return match ? buildSel(match) : null;
            }"""
        )
        return sel or await super().find_submit_button(target)

    async def verify_confirmation(self, page: Page) -> tuple[bool, str]:
        ok, msg = await super().verify_confirmation(page)
        if ok or msg.startswith("Validation errors:"):
            return ok, msg
        res = await page.evaluate(
            r"""() => {
              const conf = document.querySelector("#thankyou, .zr-confirmation, [data-confirmation]");
              if (conf) {
                const st = window.getComputedStyle(conf);
                if (st.display !== "none" && st.visibility !== "hidden") {
                  return { ok: true, text: (conf.textContent || "").replace(/\s+/g, " ").trim() };
                }
              }
              const txt = (document.body.innerText || "").replace(/\s+/g, " ").trim();
              if (/(application (has been )?(submitted|received)|thank you for applying|successfully submitted)/i.test(txt)) {
                return { ok: true, text: txt.slice(0, 300) };
              }
              return { ok: false, text: "No Zoho Recruit confirmation detected" };
            }"""
        )
        return bool(res["ok"]), str(res["text"])
