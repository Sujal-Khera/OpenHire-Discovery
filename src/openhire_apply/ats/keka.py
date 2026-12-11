"""Keka ATS application adapter."""

from __future__ import annotations

import asyncio
from pathlib import Path

from playwright.async_api import Frame, Page

from ..widget_driver import WidgetDriver
from .base import BaseApplyAdapter


class KekaApplyAdapter(BaseApplyAdapter):
    """Thin ATS adapter for Keka career portals (``/careers/jobdetails/{id}``)."""

    ats_name = "keka"

    async def open_form(self, page: Page, url: str) -> Page | Frame:
        resp = await page.goto(url, wait_until="domcontentloaded", timeout=15000)
        self._closed_reason = await self.detect_closed_job(
            page, status_code=resp.status if resp else None
        )
        if self._closed_reason:
            return page

        try:
            await page.wait_for_load_state("networkidle", timeout=2500)
        except Exception:
            pass
        await asyncio.sleep(0.1)

        self._closed_reason = await self.detect_closed_job(page)
        if self._closed_reason:
            return page

        has_form = await self._has_visible_form_controls(page)
        if not has_form:
            apply_btn = page.locator(
                "button:has-text('Apply Now'), a:has-text('Apply Now'), "
                "button:has-text('Apply'), a:has-text('Apply')"
            ).first
            if await apply_btn.count() > 0 and await apply_btn.is_visible():
                try:
                    await apply_btn.click(timeout=4000)
                    await page.wait_for_selector(
                        "input[type='file'], form input:not([type='hidden']), [role='combobox']",
                        timeout=4000,
                    )
                except Exception:
                    pass
        return page

    async def _has_visible_form_controls(self, page: Page) -> bool:
        return bool(
            await page.evaluate(
                """() => {
                  const els = Array.from(document.querySelectorAll("input[type='file'], form input:not([type='hidden']), form select, form textarea"));
                  return els.some(el => {
                    const st = window.getComputedStyle(el);
                    const r = el.getBoundingClientRect();
                    return st.display !== "none" && st.visibility !== "hidden" && (r.width > 0 || r.height > 0);
                  });
                }"""
            )
        )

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
        uploaded = await driver.upload_resume_first(target, resume_path, settle_ms=0)
        if not uploaded:
            return False
        await driver.wait_for_resume_parse_settle(target, max_wait_ms=settle_ms)
        return True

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
                if (el.getAttribute("data-testid")) return `[data-testid="${CSS.escape(el.getAttribute("data-testid"))}"]`;
                const tag = el.tagName.toLowerCase();
                if (el.getAttribute("type")) return `${tag}[type="${CSS.escape(el.getAttribute("type"))}"]`;
                return tag;
              }
              const explicit = Array.from(document.querySelectorAll("button[type='submit'], input[type='submit']")).filter(isVisible);
              if (explicit.length > 0) return buildSel(explicit[0]);
              const btns = Array.from(document.querySelectorAll("button")).filter(isVisible);
              const match = btns.find(b => /\bsubmit(\s+application)?\b/i.test((b.textContent || "").trim()));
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
              const banner = document.querySelector(".toast-success, .alert-success, .keka-confirmation, [data-confirmation]");
              if (banner) {
                const st = window.getComputedStyle(banner);
                if (st.display !== "none" && st.visibility !== "hidden") {
                  return { ok: true, text: (banner.textContent || "").replace(/\s+/g, " ").trim() };
                }
              }
              const txt = (document.body.innerText || "").replace(/\s+/g, " ").trim();
              if (/(application submitted|thank you for applying|successfully applied)/i.test(txt)) {
                return { ok: true, text: txt.slice(0, 300) };
              }
              return { ok: false, text: "No Keka confirmation detected" };
            }"""
        )
        return bool(res["ok"]), str(res["text"])
