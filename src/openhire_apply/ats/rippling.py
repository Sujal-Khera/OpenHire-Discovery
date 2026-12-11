"""Rippling ATS application adapter."""

from __future__ import annotations

import asyncio

from playwright.async_api import Frame, Page

from .base import BaseApplyAdapter


class RipplingApplyAdapter(BaseApplyAdapter):
    """Thin ATS adapter for Rippling portals (``ats.rippling.com/.../jobs/...``)."""

    ats_name = "rippling"

    async def open_form(self, page: Page, url: str) -> Page | Frame:
        resp = await page.goto(url, wait_until="domcontentloaded", timeout=15000)
        self._closed_reason = await self.detect_closed_job(
            page, status_code=resp.status if resp else None
        )
        if self._closed_reason:
            return page

        try:
            await page.wait_for_selector(
                "input[type='file'], form input:not([type='hidden']), [role='combobox'], "
                "button:has-text('Apply'), a:has-text('Apply')",
                timeout=5000,
            )
        except Exception:
            pass
        await asyncio.sleep(0.15)
        self._closed_reason = await self.detect_closed_job(page)
        if self._closed_reason:
            return page

        has_form = await page.evaluate(
            """() => {
              const els = Array.from(document.querySelectorAll("input[type='file'], input[type='email'], form input:not([type='hidden'])"));
              return els.some(el => {
                const st = window.getComputedStyle(el);
                const r = el.getBoundingClientRect();
                return st.display !== "none" && st.visibility !== "hidden" && (r.width > 0 || r.height > 0);
              });
            }"""
        )
        if not has_form:
            apply_btn = page.locator(
                "button:has-text('Apply now'), a:has-text('Apply now'), "
                "button:has-text('Apply'), a:has-text('Apply')"
            ).first
            if await apply_btn.count() > 0 and await apply_btn.is_visible():
                try:
                    await apply_btn.click(timeout=4000)
                    await page.wait_for_selector(
                        "input[type='file'], input[type='email'], form input:not([type='hidden'])",
                        timeout=5000,
                    )
                except Exception:
                    pass
                await asyncio.sleep(0.3)
        return page

    async def advance_next_step(self, target: Page | Frame) -> bool:
        next_btn = target.locator(
            "button:has-text('Continue'), button:has-text('Next')"
        ).first
        if await next_btn.count() == 0:
            return False
        try:
            if not await next_btn.is_visible() or await next_btn.is_disabled():
                return False
            await next_btn.click(timeout=4000)
            await asyncio.sleep(0.4)
            return True
        except Exception:
            return False

    async def verify_confirmation(self, page: Page) -> tuple[bool, str]:
        ok, msg = await super().verify_confirmation(page)
        if ok or msg.startswith("Validation errors:"):
            return ok, msg
        res = await page.evaluate(
            r"""() => {
              const conf = document.querySelector("[data-testid='application-confirmation'], [data-confirmation]");
              if (conf) {
                const st = window.getComputedStyle(conf);
                if (st.display !== "none" && st.visibility !== "hidden") {
                  return { ok: true, text: (conf.textContent || "").replace(/\s+/g, " ").trim() };
                }
              }
              const txt = (document.body.innerText || "").replace(/\s+/g, " ").trim();
              if (/(application submitted|thank you for applying|we have received your application)/i.test(txt)) {
                return { ok: true, text: txt.slice(0, 300) };
              }
              return { ok: false, text: "No Rippling confirmation detected" };
            }"""
        )
        return bool(res["ok"]), str(res["text"])
