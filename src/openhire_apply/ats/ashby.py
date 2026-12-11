"""Ashby ATS application adapter."""

from __future__ import annotations

import asyncio

from urllib.parse import urlparse

from playwright.async_api import Frame, Page

from .base import BaseApplyAdapter


class AshbyApplyAdapter(BaseApplyAdapter):
    """Thin ATS adapter for Ashby portals (``jobs.ashbyhq.com/{org}/{job_id}/application``)."""

    ats_name = "ashby"

    async def open_form(self, page: Page, url: str) -> Page | Frame:
        target_url = url
        parsed = urlparse(url)
        orig_parts = [p for p in parsed.path.split("/") if p]
        if (
            url.startswith(("http://", "https://"))
            and "ashbyhq.com" in parsed.netloc.casefold()
            and len(orig_parts) == 2
        ):
            target_url = f"{url.rstrip('/')}/application"

        resp = await page.goto(target_url, wait_until="domcontentloaded", timeout=15000)
        self._closed_reason = await self.detect_closed_job(
            page, status_code=resp.status if resp else None
        )
        if self._closed_reason:
            return page

        # Detect redirect back to board root (e.g. /org) when original URL had a job ID
        cur_parts = [p for p in urlparse(page.url).path.split("/") if p]
        if len(orig_parts) >= 2 and len(cur_parts) <= 1 and "ashbyhq.com" in page.url.casefold():
            self._closed_reason = "Redirected to Ashby board root (job closed or removed)"
            return page

        try:
            await page.wait_for_load_state("networkidle", timeout=5000)
        except Exception:
            pass
        try:
            await page.wait_for_selector(
                "input:not([type='hidden']), textarea, [role='combobox'], button[type='submit'], "
                "button:has-text('Apply for this Job'), a:has-text('Apply for this Job'), "
                "[data-testid='application-submitted']",
                timeout=10000,
            )
        except Exception:
            pass
        await asyncio.sleep(0.2)
        self._closed_reason = await self.detect_closed_job(page)
        if self._closed_reason:
            return page

        has_form = await page.evaluate(
            """() => {
              const els = Array.from(document.querySelectorAll("input:not([type='hidden']), textarea, [role='combobox']"));
              return els.some(el => {
                const st = window.getComputedStyle(el);
                const r = el.getBoundingClientRect();
                return st.display !== "none" && st.visibility !== "hidden" && (r.width > 0 || r.height > 0);
              });
            }"""
        )
        if not has_form:
            apply_tab = page.locator(
                "button:has-text('Apply for this Job'), a:has-text('Apply for this Job'), "
                "a[href*='/application'], button:has-text('Apply')"
            ).first
            if await apply_tab.count() > 0 and await apply_tab.is_visible():
                try:
                    await apply_tab.click(timeout=4000)
                    await page.wait_for_selector(
                        "input:not([type='hidden']), textarea, [role='combobox'], button[type='submit']",
                        timeout=10000,
                    )
                except Exception:
                    pass
        return page

    async def verify_confirmation(self, page: Page) -> tuple[bool, str]:
        ok, msg = await super().verify_confirmation(page)
        if ok or msg.startswith("Validation errors:"):
            return ok, msg
        res = await page.evaluate(
            r"""() => {
              const conf = document.querySelector("[data-testid='application-submitted'], [data-confirmation], .ashby-confirmation");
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
              return { ok: false, text: "No Ashby confirmation detected" };
            }"""
        )
        return bool(res["ok"]), str(res["text"])
