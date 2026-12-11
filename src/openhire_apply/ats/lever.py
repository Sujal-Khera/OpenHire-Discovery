"""Lever ATS application adapter."""

from __future__ import annotations

import asyncio
from pathlib import Path

from playwright.async_api import Frame, Page

from ..widget_driver import WidgetDriver
from .base import BaseApplyAdapter


class LeverApplyAdapter(BaseApplyAdapter):
    """Thin ATS adapter for Lever portals (``jobs.lever.co/{company}/{id}/apply``)."""

    ats_name = "lever"

    async def open_form(self, page: Page, url: str) -> Page | Frame:
        target_url = url
        if (
            url.startswith(("http://", "https://"))
            and "lever.co" in url.casefold()
            and not url.rstrip("/").casefold().endswith("/apply")
        ):
            target_url = f"{url.rstrip('/')}/apply"

        resp = await page.goto(target_url, wait_until="domcontentloaded", timeout=15000)
        self._closed_reason = await self.detect_closed_job(
            page, status_code=resp.status if resp else None
        )
        if self._closed_reason:
            return page
        await asyncio.sleep(0.1)

        has_form = await page.evaluate(
            """() => {
              const els = Array.from(document.querySelectorAll("input[name='resume'], input[type='file'], input[name='name'], form input:not([type='hidden'])"));
              return els.some(el => {
                const st = window.getComputedStyle(el);
                const r = el.getBoundingClientRect();
                return st.display !== "none" && st.visibility !== "hidden" && (r.width > 0 || r.height > 0);
              });
            }"""
        )
        if not has_form:
            apply_link = page.locator(
                "a:has-text('Apply for this job'), button:has-text('Apply for this job'), .postings-btn"
            ).first
            if await apply_link.count() > 0 and await apply_link.is_visible():
                await apply_link.click()
                try:
                    await page.wait_for_selector(
                        "input[name='resume'], input[name='name'], form input:not([type='hidden'])",
                        timeout=4000,
                    )
                except Exception:
                    pass
        return page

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
        lever_resume = target.locator("input[name='resume'][type='file'], input[type='file']").first
        if await lever_resume.count() == 0:
            return await driver.upload_resume_first(target, resume_path, settle_ms=settle_ms)

        await lever_resume.set_input_files(str(resume_path.resolve()), timeout=4000)
        await lever_resume.dispatch_event("change")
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
              const byId = document.querySelector("#btn-submit");
              if (byId && isVisible(byId)) return "#btn-submit";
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
        if "/thanks" in page.url.casefold():
            return True, f"Redirected to Lever confirmation URL: {page.url}"
        res = await page.evaluate(
            r"""() => {
              const conf = document.querySelector("[data-qa='application-confirmation'], .posting-confirmation, [data-confirmation]");
              if (conf) {
                const st = window.getComputedStyle(conf);
                if (st.display !== "none" && st.visibility !== "hidden") {
                  return { ok: true, text: (conf.textContent || "").replace(/\s+/g, " ").trim() };
                }
              }
              const txt = (document.body.innerText || "").replace(/\s+/g, " ").trim();
              if (/(application submitted|thank you|we have received your application)/i.test(txt)) {
                return { ok: true, text: txt.slice(0, 300) };
              }
              return { ok: false, text: "No Lever confirmation detected" };
            }"""
        )
        return bool(res["ok"]), str(res["text"])
