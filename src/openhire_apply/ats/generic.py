"""Generic HTML/SPA form adapter used in Phase 1 and as fallback for custom portals."""

from __future__ import annotations

from playwright.async_api import Frame, Page

from .base import BaseApplyAdapter


class GenericFormAdapter(BaseApplyAdapter):
    """Concrete Phase-1 adapter driving standard HTML and custom ARIA forms."""

    ats_name = "generic"

    async def open_form(self, page: Page, url: str) -> Page | Frame:
        resp = await page.goto(url, wait_until="domcontentloaded", timeout=15000)
        self._closed_reason = await self.detect_closed_job(
            page, status_code=resp.status if resp else None
        )
        return page
