"""SmartRecruiters ATS multi-step wizard application adapter."""

from __future__ import annotations

import asyncio

from playwright.async_api import Frame, Page

from .base import BaseApplyAdapter


class SmartRecruitersApplyAdapter(BaseApplyAdapter):
    """Thin ATS adapter for SmartRecruiters multi-step application wizards."""

    ats_name = "smartrecruiters"

    def __init__(self) -> None:
        super().__init__()
        self._bot_blocked = False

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
                  for (const p of [
                    "this job is expired",
                    "job is no longer available",
                    "not accepting applications",
                    "we couldn't find the page"
                  ]) {
                    if (txt.includes(p)) return p;
                  }
                  return null;
                }"""
            )
            return str(extra) if extra else None
        except Exception:
            return None

    async def open_form(self, page: Page, url: str) -> Page | Frame:
        resp = await page.goto(url, wait_until="domcontentloaded", timeout=15000)
        self._bot_blocked = bool(resp is not None and resp.status == 403)
        self._closed_reason = await self.detect_closed_job(
            page, status_code=resp.status if resp else None
        )
        if self._closed_reason or self._bot_blocked:
            return page

        try:
            await page.wait_for_selector(
                "input[type='file'], form input:not([type='hidden']), oc-input, spl-input, "
                "[data-test='apply-button'], button:has-text('interested'), a:has-text('interested'), "
                "button:has-text('Apply now'), a:has-text('Apply now')",
                timeout=5000,
            )
        except Exception:
            pass
        await asyncio.sleep(0.15)
        self._closed_reason = await self.detect_closed_job(page)
        if self._closed_reason:
            return page

        has_form = await self._has_visible_controls(page)
        if not has_form:
            apply_btn = page.locator(
                "[data-test='apply-button'], button:has-text('interested'), a:has-text('interested'), "
                "button:has-text('Apply now'), a:has-text('Apply now')"
            ).first
            if await apply_btn.count() > 0 and await apply_btn.is_visible():
                try:
                    await apply_btn.click(timeout=4000)
                    await page.wait_for_selector(
                        "input[type='file'], form input:not([type='hidden']), oc-input, spl-input, [role='combobox']",
                        timeout=5000,
                    )
                except Exception:
                    pass
                await asyncio.sleep(0.2)
        return page

    async def _has_visible_controls(self, target: Page | Frame) -> bool:
        try:
            return bool(
                await target.evaluate(
                    """() => {
                      const els = Array.from(document.querySelectorAll("input[type='file'], form input:not([type='hidden']), oc-input, spl-input, [role='combobox']"));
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

    async def detect_captcha(self, target: Page | Frame) -> bool:
        if self._bot_blocked:
            return True
        return await super().detect_captcha(target)

    async def advance_next_step(self, target: Page | Frame) -> bool:
        next_btn = target.locator(
            "[data-test='footer-next-button'], button:has-text('Next'), button:has-text('Continue')"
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

    async def find_submit_button(self, target: Page | Frame) -> str | None:
        sel = await target.evaluate(
            r"""() => {
              function isVisible(el) {
                const st = window.getComputedStyle(el);
                if (st.display === "none" || st.visibility === "hidden") return false;
                const r = el.getBoundingClientRect();
                return r.width > 0 && r.height > 0;
              }
              const dt = document.querySelector("[data-test='footer-submit-button']");
              if (dt && isVisible(dt)) return "[data-test='footer-submit-button']";
              const btns = Array.from(document.querySelectorAll("button[type='submit'], input[type='submit'], button")).filter(isVisible);
              const match = btns.find(b => /\bsubmit(\s+application)?\b/i.test((b.textContent || b.value || "").trim()));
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
              const conf = document.querySelector("[data-test='application-confirmation'], [data-confirmation]");
              if (conf) {
                const st = window.getComputedStyle(conf);
                if (st.display !== "none" && st.visibility !== "hidden") {
                  return { ok: true, text: (conf.textContent || "").replace(/\s+/g, " ").trim() };
                }
              }
              const txt = (document.body.innerText || "").replace(/\s+/g, " ").trim();
              if (/(application submitted|thank you for applying|successfully submitted|we received your application)/i.test(txt)) {
                return { ok: true, text: txt.slice(0, 300) };
              }
              return { ok: false, text: "No SmartRecruiters confirmation detected" };
            }"""
        )
        return bool(res["ok"]), str(res["text"])
