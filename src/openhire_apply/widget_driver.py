"""Resilient human-paced Playwright widget driver for standard and custom ATS controls."""

from __future__ import annotations

import asyncio
import difflib
import random
import re
from pathlib import Path
from typing import Iterable

from playwright.async_api import Frame, Locator, Page

from .models import FieldType, FormField, format_date_string, parse_date_string

_TRUTHY = {"true", "yes", "1", "on", "checked", "agree", "i agree"}
_FALSY = {"false", "no", "0", "off", "unchecked"}

_CITY_ALIAS_GROUPS: tuple[tuple[str, ...], ...] = (
    ("bengaluru", "bangalore", "blr"),
    ("gurugram", "gurgaon"),
    ("mumbai", "navi mumbai", "bombay"),
    ("delhi", "new delhi", "ncr", "delhi ncr", "noida"),
    ("hyderabad", "hyd"),
    ("chennai", "madras"),
    ("pune",),
    ("kolkata", "calcutta"),
    ("san francisco", "sf", "bay area", "san jose", "palo alto", "mountain view"),
    ("new york", "nyc", "new york city", "manhattan", "brooklyn"),
    ("seattle", "bellevue", "redmond"),
    ("austin",),
    ("boston", "cambridge"),
    ("chicago",),
    ("los angeles", "la"),
    ("london", "greater london"),
    ("berlin",),
    ("munich", "muenchen"),
    ("amsterdam",),
    ("dublin",),
    ("paris",),
    ("zurich",),
    ("toronto", "gta"),
    ("vancouver",),
    ("singapore",),
    ("sydney",),
    ("melbourne",),
    (
        "remote",
        "remote global",
        "worldwide",
        "any",
        "anywhere",
        "anywhere in india",
        "pan india",
        "remote us",
        "remote eu",
        "work from home",
        "wfh",
    ),
)


def match_city_option(preferred_cities: Iterable[str], options: Iterable[str]) -> str | None:
    """Match the first preferred city (or known regional alias) against ``options``."""
    opts = [opt for opt in options if opt and opt.strip()]
    if not opts:
        return None
    for city in preferred_cities:
        city_norm = _norm(city)
        if not city_norm:
            continue
        direct = match_best_option(city, opts)
        if direct:
            return direct
        for group in _CITY_ALIAS_GROUPS:
            if city_norm in group:
                for alias in group:
                    aliased = match_best_option(alias, opts)
                    if aliased:
                        return aliased
    return None


def _norm(text: str | None) -> str:
    return re.sub(r"\s+", " ", (text or "").strip()).casefold()


def match_best_option(target_value: str, options: Iterable[str]) -> str | None:
    """Return the best matching option string using exact, prefix, substring, or fuzzy match."""
    opts = [opt for opt in options if opt and opt.strip()]
    if not opts:
        return None
    target_norm = _norm(target_value)
    if not target_norm:
        return None

    for opt in opts:
        if _norm(opt) == target_norm:
            return opt

    for opt in opts:
        if _norm(opt).startswith(target_norm) or target_norm.startswith(_norm(opt)):
            return opt

    for opt in opts:
        if target_norm in _norm(opt) or _norm(opt) in target_norm:
            return opt

    best_opt: str | None = None
    best_ratio = 0.0
    for opt in opts:
        ratio = difflib.SequenceMatcher(None, target_norm, _norm(opt)).ratio()
        if ratio > best_ratio:
            best_ratio = ratio
            best_opt = opt
    return best_opt if best_ratio >= 0.55 else None


class WidgetDriver:
    """Drives form inputs, native selects, custom comboboxes, radios, checkboxes, and uploads."""

    def __init__(self, *, jitter_min_ms: int = 50, jitter_max_ms: int = 180) -> None:
        self.jitter_min_ms = max(0, jitter_min_ms)
        self.jitter_max_ms = max(self.jitter_min_ms, jitter_max_ms)

    async def _pause(self) -> None:
        if self.jitter_max_ms <= 0:
            return
        delay_ms = random.randint(self.jitter_min_ms, self.jitter_max_ms)
        if delay_ms > 0:
            await asyncio.sleep(delay_ms / 1000.0)

    def _typing_delay_ms(self) -> int:
        if self.jitter_max_ms <= 0:
            return 0
        # Per-keystroke delay capped reasonably while keeping configurable jitter
        return max(10, min(self.jitter_min_ms, 60))

    async def upload_resume_first(
        self,
        target: Page | Frame,
        file_path: str | Path,
        *,
        settle_ms: int = 2500,
    ) -> bool:
        """Upload the resume PDF to the first resume/file input and wait for auto-parse settle."""
        resume = Path(file_path)
        if not resume.is_file():
            raise FileNotFoundError(f"Resume PDF not found: {resume}")

        file_inputs = target.locator("input[type='file']")
        count = await file_inputs.count()
        if count == 0:
            return False

        chosen = None
        fallback_non_optional = None
        for idx in range(count):
            candidate = file_inputs.nth(idx)
            attrs = " ".join(
                filter(
                    None,
                    [
                        await candidate.get_attribute("id"),
                        await candidate.get_attribute("name"),
                        await candidate.get_attribute("aria-label"),
                    ],
                )
            ).casefold()
            is_optional_doc = any(tok in attrs for tok in ("additional", "cover", "other", "supporting", "certificate"))
            if ("resume" in attrs or "cv" in attrs) and not is_optional_doc:
                chosen = candidate
                break
            if fallback_non_optional is None and not is_optional_doc:
                fallback_non_optional = candidate
        if chosen is None:
            chosen = fallback_non_optional or file_inputs.first

        await chosen.set_input_files(str(resume.resolve()), timeout=4000)
        await chosen.dispatch_event("change")
        await self.wait_for_resume_parse_settle(target, max_wait_ms=settle_ms)
        return True

    async def wait_for_resume_parse_settle(
        self,
        target: Page | Frame,
        *,
        max_wait_ms: int = 8000,
    ) -> None:
        """Wait for ATS resume auto-parsing (spinners + DOM field additions/updates) to settle."""
        if max_wait_ms <= 0:
            return
        if max_wait_ms <= 500:
            await asyncio.sleep(max_wait_ms / 1000.0)
            return

        async def _snapshot() -> tuple[bool, int, str]:
            try:
                data = await target.evaluate(
                    """() => {
                      const busySel = ".spinner, .keka-spinner, .resume-upload-working, .resume-parsing, [class*='parsing' i], [aria-busy='true']";
                      const busy = Array.from(document.querySelectorAll(busySel)).some(el => {
                        const st = window.getComputedStyle(el);
                        return st.display !== "none" && st.visibility !== "hidden";
                      });
                      const controls = Array.from(document.querySelectorAll("input:not([type='hidden']):not([type='file']), textarea, select"));
                      const vals = controls.map(el => (el.value || "").trim()).filter(Boolean).join("|");
                      return { busy, count: controls.length, vals };
                    }"""
                )
                return bool(data["busy"]), int(data["count"]), str(data["vals"])
            except Exception:
                return False, 0, ""

        loop = asyncio.get_running_loop()
        start = loop.time()
        deadline = start + (max_wait_ms / 1000.0)
        _, prev_count, prev_vals = await _snapshot()
        saw_mutation = False
        quiet_since = start

        # Initial grace period for upload XHR to start
        await asyncio.sleep(min(1.2, max_wait_ms / 1000.0))

        while loop.time() < deadline:
            busy, count, vals = await _snapshot()
            now = loop.time()
            if count != prev_count or vals != prev_vals:
                saw_mutation = True
                prev_count = count
                prev_vals = vals
                quiet_since = now
            elif not busy:
                if saw_mutation and (now - quiet_since) >= 1.5:
                    break
                if not saw_mutation and (now - start) >= min(5.0, max_wait_ms / 1000.0):
                    break
            await asyncio.sleep(0.3)

    async def discover_combobox_options(
        self, target: Page | Frame, field: FormField
    ) -> list[str]:
        """Open a custom combobox trigger briefly to inspect visible listbox options, then close."""
        if field.options:
            return field.options
        trigger = target.locator(field.selector).first
        if await trigger.count() == 0:
            return []

        try:
            await trigger.click(timeout=4000)
        except Exception:
            return []
        await asyncio.sleep(0.1)
        options = await self._read_visible_options(target, field.selector)
        # Close popup cleanly without mutating selection
        try:
            await trigger.press("Escape", timeout=2000)
        except Exception:
            pass
        return options

    async def _read_visible_options(
        self, target: Page | Frame, trigger_selector: str
    ) -> list[str]:
        return await target.evaluate(
            """(sel) => {
              const opts = [];
              const trigger = document.querySelector(sel);
              const lbId = trigger?.getAttribute("aria-controls") || trigger?.getAttribute("aria-owns");
              const containers = [];
              if (lbId) {
                const lb = document.getElementById(lbId);
                if (lb) containers.push(lb);
              }
              const wrapper = trigger?.closest("lyte-dropdown, [class*='select'], [data-combobox-wrapper], .combobox-wrapper, .field, .form-group");
              if (wrapper) containers.push(wrapper);
              containers.push(document);

              const seen = new Set();
              for (const root of containers) {
                const items = root.querySelectorAll("[role='option'], .select__option, [data-option], lyte-drop-item, .lyteDropItem");
                for (const item of items) {
                  const st = window.getComputedStyle(item);
                  if (st.display === "none" || st.visibility === "hidden") continue;
                  const rect = item.getBoundingClientRect();
                  if (rect.width === 0 && rect.height === 0) continue;
                  const txt = (item.textContent || "").replace(/\\s+/g, " ").trim();
                  if (txt && !seen.has(txt)) {
                    seen.add(txt);
                    opts.push(txt);
                  }
                }
                if (opts.length > 0) break;
              }
              return opts;
            }""",
            trigger_selector,
        )

    async def fill_field(
        self,
        target: Page | Frame,
        field: FormField,
        value: str | list[str] | bool,
    ) -> bool:
        """Fill a single normalized form field with appropriate widget protocol."""
        await self._pause()
        ftype = field.field_type

        if ftype == FieldType.DATE:
            return await self.fill_date_field(target, field, str(value))

        if ftype in (
            FieldType.TEXT,
            FieldType.EMAIL,
            FieldType.TEL,
            FieldType.NUMBER,
            FieldType.URL,
            FieldType.TEXTAREA,
        ):
            return await self._fill_text_like(target, field.selector, str(value))

        if ftype == FieldType.FILE:
            path = Path(str(value))
            if not path.is_file():
                return False
            loc = target.locator(field.selector).first
            await loc.set_input_files(str(path.resolve()))
            await loc.dispatch_event("change")
            return True

        if ftype == FieldType.SELECT_NATIVE:
            return await self._fill_native_select(target, field, str(value))

        if ftype == FieldType.COMBOBOX_CUSTOM:
            return await self._fill_custom_combobox(target, field, str(value))

        if ftype == FieldType.RADIO_GROUP:
            return await self._fill_radio_group(target, field, str(value))

        if ftype == FieldType.CHECKBOX_SINGLE:
            return await self._fill_checkbox_single(target, field, value)

        if ftype == FieldType.CHECKBOX_GROUP:
            values = value if isinstance(value, list) else [v.strip() for v in str(value).split(",") if v.strip()]
            return await self._fill_checkbox_group(target, field, values)

        return False

    async def _fill_text_like(
        self,
        target: Page | Frame,
        selector: str,
        text: str,
        *,
        dismiss_popup: bool = False,
    ) -> bool:
        loc = target.locator(selector).first
        if await loc.count() == 0:
            return False
        if await loc.is_disabled() or not await loc.is_editable():
            try:
                cur = (await loc.input_value()).strip()
                return bool(cur)
            except Exception:
                return False
        try:
            await loc.click(timeout=4000)
            await loc.fill("", timeout=4000)
            delay = self._typing_delay_ms()
            if delay > 0 and len(text) <= 120:
                await loc.type(text, delay=delay, timeout=4000)
            else:
                await loc.fill(text, timeout=4000)
            await loc.dispatch_event("change")
            if dismiss_popup:
                await self._dismiss_calendar_popover(target, loc)
            await loc.dispatch_event("blur")
            return True
        except Exception:
            return False

    async def _dismiss_calendar_popover(
        self, target: Page | Frame, loc: Locator
    ) -> None:
        try:
            await loc.press("Escape", timeout=1500)
        except Exception:
            pass
        try:
            await target.evaluate(
                """() => {
                  if (document.activeElement && typeof document.activeElement.blur === "function") {
                    document.activeElement.blur();
                  }
                  const calSel = ".datepicker, .flatpickr-calendar, .react-datepicker, .mat-calendar, ngb-datepicker, lyte-calendar, .calendar-popup, [data-calendar-popup]";
                  const hasOpen = Array.from(document.querySelectorAll(calSel)).some(el => {
                    const st = window.getComputedStyle(el);
                    const r = el.getBoundingClientRect();
                    return st.display !== "none" && st.visibility !== "hidden" && (r.width > 0 || r.height > 0);
                  });
                  if (hasOpen) {
                    const neutral = document.querySelector("h1, h2, .form-title, body");
                    if (neutral) neutral.dispatchEvent(new MouseEvent("mousedown", { bubbles: true }));
                    if (neutral && typeof neutral.click === "function") neutral.click();
                  }
                }"""
            )
        except Exception:
            pass

    async def fill_date_field(
        self, target: Page | Frame, field: FormField, value: str
    ) -> bool:
        """3-step progressive datepicker fill: native date -> editable text -> readonly calendar UI."""
        loc = target.locator(field.selector).first
        if await loc.count() == 0:
            return False

        dt = parse_date_string(value)
        raw_type = (field.raw_input_type or "").casefold()
        if not raw_type:
            try:
                raw_type = (await loc.get_attribute("type") or "text").casefold()
            except Exception:
                raw_type = "text"

        is_readonly = bool(field.is_readonly)
        if not is_readonly:
            try:
                is_readonly = not await loc.is_editable()
            except Exception:
                is_readonly = True

        # Step 1: Native <input type="date"> strictly expects YYYY-MM-DD
        if raw_type == "date" and not is_readonly:
            iso_val = dt.strftime("%Y-%m-%d") if dt is not None else value.strip()
            try:
                await loc.fill(iso_val, timeout=4000)
                await loc.dispatch_event("input")
                await loc.dispatch_event("change")
                if (await loc.input_value(timeout=1500)).strip():
                    return True
            except Exception:
                pass

        # Step 2: Editable text date input
        if not is_readonly:
            hint = " ".join(
                filter(None, [field.date_format, field.placeholder, field.label])
            ).casefold()
            fmt = "dmy"
            if "dd mmm yyyy" in hint:
                fmt = "d_mmm_yyyy"
            elif "mm/dd/yyyy" in hint:
                fmt = "mdy"
            elif "mm-dd-yyyy" in hint:
                fmt = "mdy_dash"
            elif "dd-mm-yyyy" in hint:
                fmt = "dmy_dash"
            elif "yyyy-mm-dd" in hint:
                fmt = "iso"
            formatted = format_date_string(value, fmt) if dt is not None else value.strip()
            try:
                await loc.click(timeout=4000)
                await loc.press("Control+a", timeout=1500)
                await loc.fill(formatted, timeout=4000)
                await loc.dispatch_event("input")
                await loc.dispatch_event("change")
                await loc.dispatch_event("blur")
                await self._dismiss_calendar_popover(target, loc)
                if (await loc.input_value(timeout=1500)).strip():
                    return True
            except Exception:
                pass

        # Step 3: Readonly / calendar-popup datepicker UI (bounded <= 4s)
        if dt is None:
            return False
        return await self._pick_from_calendar_popover(
            target, loc, year=dt.year, month=dt.month, day=dt.day, timeout_sec=4.0
        )

    async def _pick_from_calendar_popover(
        self,
        target: Page | Frame,
        loc: Locator,
        *,
        year: int,
        month: int,
        day: int,
        timeout_sec: float = 4.0,
    ) -> bool:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout_sec
        try:
            await loc.click(timeout=2500)
        except Exception:
            return False
        await asyncio.sleep(0.15)

        month_names = (
            "january", "february", "march", "april", "may", "june",
            "july", "august", "september", "october", "november", "december",
        )
        month_abbrs = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")
        target_month_name = month_names[month - 1]
        target_month_abbr = month_abbrs[month - 1]

        try:
            picked = await asyncio.wait_for(
                target.evaluate(
                    """({year, month, day, monthName, monthAbbr}) => {
                      const calSel = ".datepicker, .flatpickr-calendar, .react-datepicker, .mat-calendar, ngb-datepicker, lyte-calendar, .calendar-popup, [data-calendar-popup], [role='dialog'], [role='grid']";
                      const cals = Array.from(document.querySelectorAll(calSel)).filter(el => {
                        const st = window.getComputedStyle(el);
                        const r = el.getBoundingClientRect();
                        return st.display !== "none" && st.visibility !== "hidden" && (r.width > 0 || r.height > 0);
                      });
                      const cal = cals[cals.length - 1];
                      if (!cal) return false;

                      // 1. Year selection
                      const yearSel = cal.querySelector("select[data-year], .react-datepicker__year-select, select[aria-label*='year' i], select.year-select, select[name*='year' i]");
                      if (yearSel) {
                        const yOpt = Array.from(yearSel.options).find(o => o.value === String(year) || o.text.trim() === String(year));
                        if (yOpt) {
                          yearSel.value = yOpt.value;
                          yearSel.dispatchEvent(new Event("change", { bubbles: true }));
                        }
                      } else {
                        const yearInp = cal.querySelector(".numInput.cur-year, input[aria-label*='year' i]");
                        if (yearInp) {
                          yearInp.value = String(year);
                          yearInp.dispatchEvent(new Event("input", { bubbles: true }));
                          yearInp.dispatchEvent(new Event("change", { bubbles: true }));
                        }
                      }

                      // 2. Month selection
                      const monthSel = cal.querySelector("select[data-month], .react-datepicker__month-select, .flatpickr-monthDropdown-months, select[aria-label*='month' i], select.month-select, select[name*='month' i]");
                      if (monthSel) {
                        const opts = Array.from(monthSel.options);
                        const mOpt = opts.find(o => {
                          const txt = o.text.trim().toLowerCase();
                          const val = o.value.trim().toLowerCase();
                          return txt.includes(monthName) || txt.startsWith(monthAbbr) || val === String(month) || val === String(month - 1);
                        });
                        if (mOpt) {
                          monthSel.value = mOpt.value;
                          monthSel.dispatchEvent(new Event("change", { bubbles: true }));
                        }
                      }

                      // 3. Day cell selection
                      const dayNodes = Array.from(cal.querySelectorAll("[data-day], [role='gridcell'], td.day, .flatpickr-day, .react-datepicker__day, .mat-calendar-body-cell, .calendar-day, button"));
                      const targetDay = dayNodes.find(el => {
                        if (el.disabled || el.getAttribute("aria-disabled") === "true") return false;
                        if (el.classList.contains("outside-month") || el.classList.contains("prev-month") || el.classList.contains("next-month") || el.classList.contains("disabled")) return false;
                        const st = window.getComputedStyle(el);
                        if (st.display === "none" || st.visibility === "hidden") return false;
                        const dd = el.getAttribute("data-day");
                        if (dd && dd.trim() === String(day)) return true;
                        const txt = (el.textContent || "").trim();
                        return txt === String(day);
                      });
                      if (!targetDay) return false;
                      targetDay.click();
                      return true;
                    }""",
                    {
                        "year": year,
                        "month": month,
                        "day": day,
                        "monthName": target_month_name,
                        "monthAbbr": target_month_abbr,
                    },
                ),
                timeout=max(0.5, deadline - loop.time()),
            )
            if picked:
                await asyncio.sleep(0.1)
                val_after = (await loc.input_value(timeout=1500)).strip()
                if val_after:
                    await self._dismiss_calendar_popover(target, loc)
                    return True
        except Exception:
            pass

        await self._dismiss_calendar_popover(target, loc)
        return False

    async def _fill_native_select(
        self, target: Page | Frame, field: FormField, value: str
    ) -> bool:
        if field.current_value is not None and _norm(str(field.current_value)) == _norm(value):
            return True
        loc = target.locator(field.selector).first
        if await loc.count() == 0:
            return False
        matched = match_best_option(value, field.options) or value
        try:
            await loc.select_option(label=matched, timeout=4000)
            await loc.dispatch_event("change")
            return True
        except Exception:
            try:
                await loc.select_option(value=matched, timeout=4000)
                await loc.dispatch_event("change")
                return True
            except Exception:
                return False

    async def _fill_custom_combobox(
        self, target: Page | Frame, field: FormField, value: str
    ) -> bool:
        if field.current_value is not None and _norm(str(field.current_value)) == _norm(value):
            return True
        trigger = target.locator(field.selector).first
        if await trigger.count() == 0:
            return False

        try:
            await trigger.click(timeout=4000)
        except Exception:
            return False
        await asyncio.sleep(0.08)

        # Type query prefix if trigger is an input or contains a searchable input
        tag_name = await trigger.evaluate("el => el.tagName.toLowerCase()")
        if tag_name == "input":
            try:
                await trigger.fill("", timeout=3000)
                prefix = value[: min(16, len(value))]
                await trigger.type(prefix, delay=self._typing_delay_ms(), timeout=3000)
            except Exception:
                pass
            await asyncio.sleep(0.08)

        visible_opts = await self._read_visible_options(target, field.selector)
        if not visible_opts and tag_name == "input":
            # Clear search prefix in case strict prefix hid options
            try:
                await trigger.fill("", timeout=3000)
            except Exception:
                pass
            await asyncio.sleep(0.08)
            visible_opts = await self._read_visible_options(target, field.selector)

        pool = visible_opts or field.options
        matched = match_best_option(value, pool)
        if not matched:
            try:
                await trigger.press("Escape", timeout=2000)
            except Exception:
                pass
            return False

        clicked = await target.evaluate(
            """({sel, targetText}) => {
              const norm = s => (s || "").replace(/\\s+/g, " ").trim().toLowerCase();
              const wanted = norm(targetText);
              const trigger = document.querySelector(sel);
              const lbId = trigger?.getAttribute("aria-controls") || trigger?.getAttribute("aria-owns");
              const roots = [];
              if (lbId) {
                const lb = document.getElementById(lbId);
                if (lb) roots.push(lb);
              }
              const wrapper = trigger?.closest("lyte-dropdown, [class*='select'], [data-combobox-wrapper], .combobox-wrapper, .field, .form-group");
              if (wrapper) roots.push(wrapper);
              roots.push(document);

              for (const root of roots) {
                const items = Array.from(root.querySelectorAll("[role='option'], .select__option, [data-option], lyte-drop-item, .lyteDropItem"));
                const visible = items.filter(el => {
                  const st = window.getComputedStyle(el);
                  const r = el.getBoundingClientRect();
                  return st.display !== "none" && st.visibility !== "hidden" && (r.width > 0 || r.height > 0);
                });
                const exact = visible.find(el => norm(el.textContent) === wanted);
                const pick = exact || visible.find(el => norm(el.textContent).includes(wanted));
                if (pick) {
                  pick.click();
                  return true;
                }
              }
              return false;
            }""",
            {"sel": field.selector, "targetText": matched},
        )
        if not clicked:
            await trigger.press("Enter")
        await asyncio.sleep(0.08)
        return bool(clicked)

    async def _fill_radio_group(
        self, target: Page | Frame, field: FormField, value: str
    ) -> bool:
        matched = match_best_option(value, field.options) or value
        ok = await target.evaluate(
            """({sel, targetText}) => {
              const norm = s => (s || "").replace(/\\s+/g, " ").trim().toLowerCase();
              const wanted = norm(targetText);
              const inputs = Array.from(document.querySelectorAll(sel));
              const radios = inputs.length && inputs[0].type === "radio"
                ? inputs
                : Array.from(document.querySelector(sel)?.querySelectorAll("input[type='radio']") || []);

              function optText(r) {
                if (r.id) {
                  const l = document.querySelector(`label[for="${CSS.escape(r.id)}"]`);
                  if (l) return norm(l.textContent);
                }
                const enc = r.closest("label");
                if (enc) {
                  const c = enc.cloneNode(true);
                  c.querySelectorAll("input").forEach(n => n.remove());
                  return norm(c.textContent);
                }
                return norm(r.getAttribute("aria-label") || r.value);
              }

              const match = radios.find(r => optText(r) === wanted) || radios.find(r => optText(r).includes(wanted));
              if (match) {
                match.click();
                if (!match.checked) {
                  match.checked = true;
                  match.dispatchEvent(new Event("change", { bubbles: true }));
                }
                return true;
              }
              const container = document.querySelector(sel);
              const btns = container
                ? Array.from(container.querySelectorAll("button, [role='radio']"))
                : inputs.filter(el => el.tagName === "BUTTON" || el.getAttribute("role") === "radio");
              const btnMatch = btns.find(b => norm(b.textContent) === wanted) || btns.find(b => norm(b.textContent).includes(wanted));
              if (!btnMatch) return false;
              btnMatch.click();
              return true;
            }""",
            {"sel": field.selector, "targetText": matched},
        )
        return bool(ok)

    async def _fill_checkbox_single(
        self, target: Page | Frame, field: FormField, value: str | list[str] | bool
    ) -> bool:
        loc = target.locator(field.selector).first
        if await loc.count() == 0:
            return False
        if isinstance(value, bool):
            desired = value
        else:
            norm_v = _norm(str(value))
            if norm_v in _FALSY:
                desired = False
            elif norm_v in _TRUTHY or (field.options and _norm(field.options[0]) == norm_v):
                desired = True
            else:
                desired = bool(norm_v)
        if desired:
            await loc.check()
        else:
            await loc.uncheck()
        await loc.dispatch_event("change")
        return True

    async def _fill_checkbox_group(
        self, target: Page | Frame, field: FormField, values: list[str]
    ) -> bool:
        matched_targets = [match_best_option(v, field.options) or v for v in values]
        ok = await target.evaluate(
            """({sel, targets}) => {
              const norm = s => (s || "").replace(/\\s+/g, " ").trim().toLowerCase();
              const wantedSet = new Set(targets.map(norm));
              const inputs = Array.from(document.querySelectorAll(sel));
              const boxes = inputs.length && inputs[0].type === "checkbox"
                ? inputs
                : Array.from(document.querySelector(sel)?.querySelectorAll("input[type='checkbox']") || []);

              function optText(c) {
                if (c.id) {
                  const l = document.querySelector(`label[for="${CSS.escape(c.id)}"]`);
                  if (l) return norm(l.textContent);
                }
                const enc = c.closest("label");
                if (enc) {
                  const clone = enc.cloneNode(true);
                  clone.querySelectorAll("input").forEach(n => n.remove());
                  return norm(clone.textContent);
                }
                return norm(c.getAttribute("aria-label") || c.value);
              }

              let anyMatched = false;
              for (const box of boxes) {
                const txt = optText(box);
                const shouldCheck = wantedSet.has(txt);
                if (shouldCheck) {
                  anyMatched = true;
                  if (!box.checked) {
                    box.click();
                    if (!box.checked) {
                      box.checked = true;
                      box.dispatchEvent(new Event("change", { bubbles: true }));
                    }
                  }
                }
              }
              return anyMatched;
            }""",
            {"sel": field.selector, "targets": matched_targets},
        )
        return bool(ok)
