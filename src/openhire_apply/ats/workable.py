"""Workable ATS application adapter."""

from __future__ import annotations

import asyncio

from playwright.async_api import Frame, Page

from .base import BaseApplyAdapter


class WorkableApplyAdapter(BaseApplyAdapter):
    """Thin ATS adapter for Workable portals (``/j/{shortcode}/apply``)."""

    ats_name = "workable"

    async def open_form(self, page: Page, url: str) -> Page | Frame:
        target_url = url
        if (
            url.startswith(("http://", "https://"))
            and "workable.com/j/" in url.casefold()
            and not url.rstrip("/").casefold().endswith("/apply")
        ):
            target_url = f"{url.rstrip('/')}/apply"

        resp = await page.goto(target_url, wait_until="domcontentloaded", timeout=15000)
        self._closed_reason = await self.detect_closed_job(
            page, status_code=resp.status if resp else None
        )
        if self._closed_reason:
            return page

        try:
            await page.wait_for_selector(
                "[data-ui='application-form'], input[type='file'], input[name='firstname'], "
                "form input:not([type='hidden']), [data-ui='apply-button'], button:has-text('Apply for this job')",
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
              const els = Array.from(document.querySelectorAll("[data-ui='application-form'] input:not([type='hidden']), input[type='file'], form input:not([type='hidden'])"));
              return els.some(el => {
                const st = window.getComputedStyle(el);
                const r = el.getBoundingClientRect();
                return st.display !== "none" && st.visibility !== "hidden" && (r.width > 0 || r.height > 0);
              });
            }"""
        )
        if not has_form:
            apply_btn = page.locator(
                "[data-ui='apply-button'], button:has-text('Apply for this job'), a:has-text('Apply for this job')"
            ).first
            if await apply_btn.count() > 0 and await apply_btn.is_visible():
                try:
                    await apply_btn.click(timeout=4000)
                    await page.wait_for_selector(
                        "[data-ui='application-form'], input[type='file'], form input:not([type='hidden'])",
                        timeout=5000,
                    )
                except Exception:
                    pass

        # Dismiss Workable cookie consent overlay if present so top form inputs stay clickable
        cookie_btn = page.locator(
            "[data-ui='cookie-consent-accept'], [data-ui='cookie-consent-decline'], "
            "button:has-text('Accept all'), button:has-text('Decline all')"
        ).first
        if await cookie_btn.count() > 0:
            try:
                if await cookie_btn.is_visible():
                    await cookie_btn.click(timeout=2000)
                    await asyncio.sleep(0.2)
            except Exception:
                pass
        return page

    async def verify_confirmation(self, page: Page) -> tuple[bool, str]:
        ok, msg = await super().verify_confirmation(page)
        if ok or msg.startswith("Validation errors:"):
            return ok, msg
        res = await page.evaluate(
            r"""() => {
              const conf = document.querySelector("[data-ui='application-confirmation'], [data-confirmation]");
              if (conf) {
                const st = window.getComputedStyle(conf);
                if (st.display !== "none" && st.visibility !== "hidden") {
                  return { ok: true, text: (conf.textContent || "").replace(/\s+/g, " ").trim() };
                }
              }
              const txt = (document.body.innerText || "").replace(/\s+/g, " ").trim();
              if (/(application has been submitted|thank you for applying|successfully submitted)/i.test(txt)) {
                return { ok: true, text: txt.slice(0, 300) };
              }
              return { ok: false, text: "No Workable confirmation detected" };
            }"""
        )
        return bool(res["ok"]), str(res["text"])
