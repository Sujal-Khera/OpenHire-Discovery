"""Recruitee ATS application adapter."""

from __future__ import annotations

import asyncio

from playwright.async_api import Frame, Page

from .base import BaseApplyAdapter


class RecruiteeApplyAdapter(BaseApplyAdapter):
    """Thin ATS adapter for Recruitee portals (``{slug}.recruitee.com/o/{slug}/c/new``)."""

    ats_name = "recruitee"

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
                  if (txt.includes("offer is no longer available")) {
                    return "offer is no longer available";
                  }
                  return null;
                }"""
            )
            return str(extra) if extra else None
        except Exception:
            return None

    async def open_form(self, page: Page, url: str) -> Page | Frame:
        target_url = url
        if (
            url.startswith(("http://", "https://"))
            and "recruitee.com/o/" in url.casefold()
            and not url.rstrip("/").casefold().endswith("/c/new")
        ):
            target_url = f"{url.rstrip('/')}/c/new"

        resp = await page.goto(target_url, wait_until="domcontentloaded", timeout=15000)
        self._closed_reason = await self.detect_closed_job(
            page, status_code=resp.status if resp else None
        )
        if self._closed_reason:
            return page

        try:
            await page.wait_for_selector(
                "input[type='file'], form input:not([type='hidden']), "
                "button:has-text('Apply for this job'), a:has-text('Apply for this job')",
                timeout=4000,
            )
        except Exception:
            pass
        await asyncio.sleep(0.1)

        has_form = await page.evaluate(
            """() => {
              const els = Array.from(document.querySelectorAll("input[type='file'], form input:not([type='hidden'])"));
              return els.some(el => {
                const st = window.getComputedStyle(el);
                const r = el.getBoundingClientRect();
                return st.display !== "none" && st.visibility !== "hidden" && (r.width > 0 || r.height > 0);
              });
            }"""
        )
        if not has_form:
            apply_btn = page.locator(
                "button:has-text('Apply for this job'), a:has-text('Apply for this job'), a[href*='/c/new']"
            ).first
            if await apply_btn.count() > 0 and await apply_btn.is_visible():
                try:
                    await apply_btn.click(timeout=4000)
                    await page.wait_for_selector(
                        "input[type='file'], form input:not([type='hidden'])",
                        timeout=4000,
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
              const conf = document.querySelector("[data-confirmation], .confirmation, .c-thank-you");
              if (conf) {
                const st = window.getComputedStyle(conf);
                if (st.display !== "none" && st.visibility !== "hidden") {
                  return { ok: true, text: (conf.textContent || "").replace(/\s+/g, " ").trim() };
                }
              }
              const txt = (document.body.innerText || "").replace(/\s+/g, " ").trim();
              if (/(application (has been )?(sent|submitted|received)|thank you for applying)/i.test(txt)) {
                return { ok: true, text: txt.slice(0, 300) };
              }
              return { ok: false, text: "No Recruitee confirmation detected" };
            }"""
        )
        return bool(res["ok"]), str(res["text"])
