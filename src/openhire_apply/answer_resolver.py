"""3-Tier dynamic field answer resolver (Profile -> Answer Bank -> Local Ollama)."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

import httpx

from .models import (
    CandidateJob,
    CandidateProfile,
    FieldResolution,
    FieldResolutionLLM,
    FieldType,
    FormField,
    ResolutionTier,
    format_date_string,
)
from .state_db import ApplyStateDB
from .widget_driver import match_best_option, match_city_option

DEFAULT_OLLAMA_ENDPOINT = "http://localhost:11434"
DEFAULT_OLLAMA_MODEL = "qwen3.5:2b"


def _country_tokens(label: str) -> set[str]:
    norm = re.sub(r"[^a-z0-9]+", " ", label.casefold()).strip()
    if norm in {"us", "u s", "usa", "united states", "united states of america"}:
        return {"us", "usa", "united states"}
    if norm in {"uk", "u k", "united kingdom", "great britain"}:
        return {"uk", "united kingdom", "great britain"}
    if norm in {"eu", "europe", "european union", "eea"}:
        return {"eu", "europe", "european union"}
    if norm == "india":
        return {"india", "in"}
    return {norm} if norm else set()


def _country_list_matches(configured: list[str], targets: set[str]) -> bool:
    for item in configured:
        if _country_tokens(item) & targets:
            return True
    return False

# Sensitive / unconfigured fields that must NEVER be fabricated by an LLM.
_SENSITIVE_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\bpan\b(\s*(card|number|no|id))?", re.I), "PAN card/number requires human input"),
    (re.compile(r"\baadh?aar\b", re.I), "Aadhaar number requires human input"),
    (re.compile(r"\bpassport\b", re.I), "Passport details require human input"),
    (re.compile(r"\b(ssn|social\s+security)\b", re.I), "SSN requires human input"),
    (
        re.compile(r"\b(reference|referee)\b.*\b(phone|mobile|contact|number|email)\b", re.I),
        "Reference contact details require human input",
    ),
    (
        re.compile(r"\b(salary\s*slip|pay\s*slip|payslip|offer\s*letter|relieving\s*letter|bank\s*(account|statement)|ifsc)\b", re.I),
        "Sensitive compensation/bank document requires human input",
    ),
    (
        re.compile(r"\b(leetcode|hackerrank|codeforces|codechef|kaggle|coding\s*(profile|test|link|url))\b", re.I),
        "Unconfigured coding profile link requires human input",
    ),
    (
        re.compile(r"\b(non[- ]?compete|bond\s+agreement|arbitration|legal\s+attestation|criminal\s+conviction|felony)\b", re.I),
        "Legal/non-compete attestation requires human review",
    ),
    (re.compile(r"\bcaptcha\b", re.I), "CAPTCHA verification requires human input"),
)

_EEO_DECLINE_PHRASES: tuple[str, ...] = (
    "decline to self-identify",
    "decline to self identify",
    "prefer not to say",
    "prefer not to answer",
    "do not wish to answer",
    "decline to answer",
    "i don't wish to answer",
    "choose not to disclose",
    "prefer not to disclose",
    "decline",
)


def detect_sensitive_field(label: str) -> str | None:
    """Return a reason string if ``label`` asks for sensitive/unconfigured data."""
    text = (label or "").strip()
    if not text:
        return None
    for pattern, reason in _SENSITIVE_PATTERNS:
        if pattern.search(text):
            return reason
    return None


def _match_bool_option(flag: bool, options: list[str]) -> str | None:
    if not options:
        return "Yes" if flag else "No"
    preferred = ["Yes", "True", "I do", "Authorized"] if flag else ["No", "False", "I do not"]
    for cand in preferred:
        matched = match_best_option(cand, options)
        if matched:
            return matched
    return None


def _match_eeo_decline(options: list[str]) -> str | None:
    if not options:
        return "Decline to answer"
    for phrase in _EEO_DECLINE_PHRASES:
        matched = match_best_option(phrase, options)
        if matched:
            return matched
    return None


def infer_date_format(field: FormField) -> str:
    """Infer target date format string from DOM input type, data-format, placeholder, and label."""
    if (field.raw_input_type or "").casefold() == "date" and not field.is_readonly:
        return "iso"
    hint = " ".join(
        filter(None, [field.date_format, field.placeholder, field.label])
    ).casefold()
    if "dd mmm yyyy" in hint:
        return "d_mmm_yyyy"
    if "mm/dd/yyyy" in hint:
        return "mdy"
    if "mm-dd-yyyy" in hint:
        return "mdy_dash"
    if "dd-mm-yyyy" in hint:
        return "dmy_dash"
    if "yyyy-mm-dd" in hint:
        return "iso"
    if "dd/mm/yyyy" in hint:
        return "dmy"
    return "dmy"


def _inr_to_lpa(raw_inr: str | int) -> str:
    try:
        val = float(str(raw_inr).replace(",", "").strip())
    except ValueError:
        return str(raw_inr)
    lpa = val / 100_000.0
    if lpa.is_integer():
        return str(int(lpa))
    return f"{lpa:.2f}".rstrip("0").rstrip(".")


def _match_numeric_option(num_val: float | int, options: list[str], *, unit: str = "") -> str | None:
    if not options:
        return str(num_val)
    target_str = str(int(num_val) if float(num_val).is_integer() else num_val)
    # Exact or unit-prefixed match first
    singular_unit = unit.rstrip("s") if unit else ""
    for opt in options:
        low = opt.casefold().strip()
        if low == target_str or (
            unit and low in (f"{target_str} {unit}", f"{target_str} {singular_unit}")
        ):
            return opt
    if float(num_val) == 0:
        for opt in options:
            low = opt.casefold()
            if any(
                tok in low
                for tok in (
                    "immediate",
                    "fresher",
                    "0-1",
                    "0 - 1",
                    "less than 1",
                    "< 1",
                    "0 year",
                    "0 month",
                    "0 day",
                )
            ):
                return opt
    for opt in options:
        m = re.match(r"^\s*(\d+(?:\.\d+)?)\s*[-–]\s*(\d+(?:\.\d+)?)", opt)
        if m:
            lo, hi = float(m.group(1)), float(m.group(2))
            if lo <= float(num_val) <= hi:
                return opt
    return match_best_option(target_str, options)


class AnswerResolver:
    """3-Tier field answer resolver: Profile -> Answer Bank -> Local Ollama."""

    def __init__(
        self,
        profile: CandidateProfile,
        state_db: ApplyStateDB | None = None,
        *,
        ollama_endpoint: str | None = None,
        ollama_model: str | None = None,
        ollama_timeout_sec: float = 5.0,
        max_llm_calls: int = 12,
        resume_path: Path | None = None,
    ) -> None:
        self.profile = profile
        self.state_db = state_db
        resolved_endpoint = (
            ollama_endpoint
            or os.environ.get("OPENHIRE_OLLAMA_ENDPOINT", "").strip()
            or profile.policies.ollama_endpoint.strip()
            or DEFAULT_OLLAMA_ENDPOINT
        )
        resolved_model = (
            ollama_model
            or os.environ.get("OPENHIRE_OLLAMA_MODEL", "").strip()
            or profile.policies.ollama_model.strip()
            or DEFAULT_OLLAMA_MODEL
        )
        self.ollama_endpoint = resolved_endpoint.rstrip("/")
        self.ollama_model = resolved_model
        self.ollama_timeout_sec = ollama_timeout_sec
        self.max_llm_calls = max_llm_calls
        self.resume_path = resume_path
        self._llm_calls_made = 0
        self._ollama_offline = False

    async def resolve_field(
        self,
        field: FormField,
        job: CandidateJob,
        *,
        http_client: httpx.AsyncClient | None = None,
    ) -> FieldResolution:
        """Resolve a single ``FormField`` through Tiers 1 -> 2 -> 3."""
        # Tier 1: Deterministic Profile Rules
        tier1 = self._resolve_tier1_profile(field, job)
        if tier1 is not None:
            return tier1

        # Tier 2: Learned Answer Bank (company-scoped first, then global)
        tier2 = self._resolve_tier2_answer_bank(field, job)
        if tier2 is not None:
            return tier2

        # Optional non-resume file slots (e.g. Additional Documents, Cover Letter) never block
        if field.field_type == FieldType.FILE and not field.required:
            return FieldResolution(
                field_id=field.field_id,
                field_label=field.label,
                field_type=field.field_type,
                value=None,
                matched_option=None,
                tier=ResolutionTier.UNFILLED,
                confidence=1.0,
                needs_human=False,
                reasoning="Optional document slot skipped",
            )

        # Mandatory Anti-Hallucination Guard before LLM invocation
        sensitive_reason = detect_sensitive_field(field.label)
        if sensitive_reason is not None:
            return FieldResolution(
                field_id=field.field_id,
                field_label=field.label,
                field_type=field.field_type,
                value=None,
                matched_option=None,
                tier=ResolutionTier.UNFILLED,
                confidence=0.0,
                needs_human=True,
                reasoning=sensitive_reason,
            )

        # Skip Tier 3 LLM for optional non-textarea CRM fields (e.g. Middle Name, Skype ID)
        if not field.required and field.field_type != FieldType.TEXTAREA:
            return FieldResolution(
                field_id=field.field_id,
                field_label=field.label,
                field_type=field.field_type,
                value=None,
                matched_option=None,
                tier=ResolutionTier.UNFILLED,
                confidence=1.0,
                needs_human=False,
                reasoning="Optional non-textarea field skipped without LLM",
            )

        # Tier 3: Local Ollama Grounded Resolver
        return await self._resolve_tier3_ollama(field, job, http_client=http_client)

    def _resolve_tier1_profile(
        self, field: FormField, job: CandidateJob
    ) -> FieldResolution | None:
        label = (field.label or "").strip()
        low = re.sub(r"\s+", " ", label.casefold())
        ident = self.profile.identity
        links = self.profile.links
        edu = self.profile.education
        emp = self.profile.employment_preferences
        pol = self.profile.policies
        opts = field.options

        def _done(
            raw_val: str | bool | None,
            source_key: str,
            *,
            matched_opt: str | None = None,
        ) -> FieldResolution | None:
            if raw_val is None or (isinstance(raw_val, str) and not raw_val.strip()):
                return None
            if opts and field.field_type in (
                FieldType.SELECT_NATIVE,
                FieldType.COMBOBOX_CUSTOM,
                FieldType.RADIO_GROUP,
            ):
                chosen = matched_opt or match_best_option(str(raw_val), opts)
                if not chosen:
                    return None
                return FieldResolution(
                    field_id=field.field_id,
                    field_label=field.label,
                    field_type=field.field_type,
                    value=chosen,
                    matched_option=chosen,
                    tier=ResolutionTier.PROFILE,
                    confidence=1.0,
                    needs_human=False,
                    reasoning=f"Matched profile.{source_key} to option {chosen!r}",
                    source_key=source_key,
                )
            return FieldResolution(
                field_id=field.field_id,
                field_label=field.label,
                field_type=field.field_type,
                value=raw_val,
                matched_option=matched_opt,
                tier=ResolutionTier.PROFILE,
                confidence=1.0,
                needs_human=False,
                reasoning=f"Deterministic profile rule: {source_key}",
                source_key=source_key,
            )

        # File upload (Resume / CV) — never upload resume into optional Additional Documents / Cover Letter slots
        if field.field_type == FieldType.FILE:
            is_optional_doc = bool(
                re.search(r"\b(additional|other|supporting|cover\s*letter|certificate)\b", low)
            )
            if not is_optional_doc and re.search(r"\b(resume|cv|curriculum\s+vitae)\b", low):
                resolved_resume = self.resume_path or self.profile.resolve_resume_path(
                    job.matched_track
                )
                if resolved_resume is not None:
                    return _done(str(resolved_resume), "resumes")
            return None

        # Identity: Name (check first/last before full)
        if re.search(r"\b(first\s*name|given\s*name)\b", low):
            return _done(ident.first_name, "identity.first_name")
        if re.search(r"\b(last\s*name|family\s*name|surname)\b", low):
            return _done(ident.last_name, "identity.last_name")
        if re.search(r"\b(full\s*name|your\s*name|candidate\s*name|^name$)\b", low):
            full = ident.full_name or f"{ident.first_name} {ident.last_name}".strip()
            return _done(full, "identity.full_name")

        # Email
        if field.field_type == FieldType.EMAIL or re.search(r"\b(e-?mail)\b", low):
            return _done(ident.email, "identity.email")

        # Country code vs phone
        if re.search(r"\b(country\s*code|dial\s*code|isd\s*code|phone\s*code)\b", low):
            return _done(ident.country_code, "identity.country_code")
        if field.field_type == FieldType.TEL or re.search(
            r"\b(phone|mobile|contact\s*number|whatsapp|telephone)\b", low
        ):
            if not re.search(r"\b(reference|referee|emergency)\b", low):
                return _done(ident.phone, "identity.phone")

        # Links
        if re.search(r"\blinkedin\b", low):
            return _done(links.linkedin, "links.linkedin")
        if re.search(r"\bgithub\b", low):
            return _done(links.github, "links.github")
        if re.search(r"\b(portfolio|personal\s*(website|site|url)|website)\b", low):
            if not re.search(r"\bcompany\b", low):
                return _done(links.portfolio, "links.portfolio")

        # Date of Birth
        if re.search(r"\b(date\s*of\s*birth|dob|birth\s*date)\b", low):
            if ident.date_of_birth:
                dob_val = ident.format_dob(infer_date_format(field))
                return _done(dob_val, "identity.date_of_birth")
            return None

        # Gender (prefer identity.gender when configured, else EEO opt-out)
        if re.search(r"\b(gender|sex)\b", low):
            if ident.gender.strip():
                return _done(ident.gender.strip(), "identity.gender")
            if pol.auto_fill_eeo == "decline_to_answer":
                matched = _match_eeo_decline(opts)
                if matched:
                    return _done(matched, "policies.auto_fill_eeo", matched_opt=matched)
            return None

        # Preferred Location (ordered preferred_cities + India city aliases)
        if re.search(
            r"\b(preferred\s*(work\s*)?location|location\s*preference|preferred\s*city|work\s*location)\b",
            low,
        ):
            if emp.preferred_cities:
                if opts:
                    matched_city = match_city_option(emp.preferred_cities, opts)
                    if matched_city:
                        return _done(
                            matched_city,
                            "employment_preferences.preferred_cities",
                            matched_opt=matched_city,
                        )
                    return None
                return _done(emp.preferred_cities[0], "employment_preferences.preferred_cities")

        # Location
        if re.search(r"\b(postal\s*code|zip\s*code|pin\s*code|pincode)\b", low):
            return _done(ident.postal_code, "identity.postal_code")
        if re.search(r"\b(city|current\s*city|current\s*location|location)\b", low):
            if not re.search(r"\b(relocate|preferred)\b", low):
                if opts and emp.preferred_cities:
                    matched_city = match_city_option([ident.city, *emp.preferred_cities], opts)
                    if matched_city:
                        return _done(matched_city, "identity.city", matched_opt=matched_city)
                return _done(ident.city, "identity.city")
        if re.search(r"\b(state|province)\b", low):
            return _done(ident.state, "identity.state")
        if re.search(r"\b(country)\b", low) and not re.search(r"\b(code|citizen|sponsorship)\b", low):
            return _done(ident.country, "identity.country")

        # Education
        if re.search(r"\b(university|college|institute|school|institution)\b", low):
            return _done(edu.university, "education.university")
        if re.search(r"\b(degree|highest\s*qualification|qualification)\b", low):
            return _done(edu.degree, "education.degree")
        if re.search(r"\b(major|branch|field\s*of\s*study|specialization|stream|discipline)\b", low):
            return _done(edu.major, "education.major")
        if re.search(r"\b(graduation\s*date|expected\s*graduation\s*date)\b", low):
            if str(edu.graduation_year or "").strip():
                raw_grad = f"{str(edu.graduation_year).strip()}-05-31"
                return _done(
                    format_date_string(raw_grad, infer_date_format(field)),
                    "education.graduation_year",
                )
            return None
        if re.search(r"\b(graduation\s*year|year\s*of\s*(passing|graduation)|passout\s*year|graduating\s*year)\b", low):
            return _done(str(edu.graduation_year), "education.graduation_year")
        if re.search(r"\b(cgpa|gpa|grade\s*point)\b", low):
            return _done(str(edu.cgpa), "education.cgpa")

        # Current Company / Organization (Lever org input)
        if (
            re.search(r"\b(current\s*(company|organization|organisation|employer)|present\s*employer)\b", low)
            or (field.name and field.name.strip().casefold() == "org")
        ):
            return _done(emp.current_company, "employment_preferences.current_company")

        # Experience (Split Months/Years & Combined)
        if re.search(r"\b(experience\s*-\s*months|months?\s*of\s*experience|workexperience\.months)\b", low) or (
            field.name and "month" in field.name.casefold() and "experience" in field.name.casefold()
        ):
            months_val = emp.resolved_experience_months
            matched = _match_numeric_option(months_val, opts, unit="months") if opts else None
            return _done(str(months_val), "employment_preferences.experience_months", matched_opt=matched)

        if re.search(
            r"\b(experience\s*-\s*years|years?\s*of\s*(total\s*|relevant\s*|work\s*)?experience|total\s*experience(\s*\(\s*years?\s*\))?|work\s*experience|experience\s*\(\s*(in\s*)?years?\s*\))\b",
            low,
        ):
            yrs_val = emp.resolved_experience_years
            matched = _match_numeric_option(yrs_val, opts, unit="years") if opts else None
            return _done(str(yrs_val), "employment_preferences.experience_years", matched_opt=matched)

        # Compensation (Split Currency / Frequency / Amount & Combined)
        if (
            re.search(r"\b((salary|ctc|compensation|pay)\s*-\s*currency|salary\s*currency)\b", low)
            or low in ("inr", "usd", "eur", "gbp")
            or (field.name and "currency" in field.name.casefold())
        ):
            return _done(emp.salary_currency, "employment_preferences.salary_currency")

        if re.search(r"\b((salary|ctc|compensation|pay)\s*-\s*frequency|(salary|ctc)\s*(frequency|period|cycle))\b", low):
            return _done("Annual", "employment_preferences.salary_frequency")

        if re.search(r"\b(stipend)\b", low):
            return _done(emp.resolved_expected_stipend, "employment_preferences.expected_stipend_inr")

        if re.search(r"\b(current\s*(annual\s*|monthly\s*)?(ctc|salary|compensation|package))\b", low):
            raw_cur = emp.resolved_current_ctc
            val = _inr_to_lpa(raw_cur) if re.search(r"\b(lpa|lakhs?)\b", low) else raw_cur
            return _done(val, "employment_preferences.current_ctc_inr")

        if re.search(r"\b(expected\s*(annual\s*|monthly\s*)?(ctc|salary|compensation|package)|salary\s*expectation)\b", low):
            is_intern = "intern" in f"{job.job_title} {job.matched_track}".casefold()
            if is_intern and "monthly" in low and emp.resolved_expected_stipend:
                raw_exp = emp.resolved_expected_stipend
            else:
                raw_exp = emp.resolved_expected_ctc
            val = _inr_to_lpa(raw_exp) if re.search(r"\b(lpa|lakhs?)\b", low) else raw_exp
            return _done(val, "employment_preferences.expected_ctc_inr")

        # Notice period & Availability to join
        if re.search(r"\b(serving\s*(a\s*)?notice\s*period|currently\s*on\s*notice)\b", low):
            serving = emp.resolved_notice_days > 0
            matched = _match_bool_option(serving, opts)
            return _done("Yes" if serving else "No", "employment_preferences.notice_period_days", matched_opt=matched)

        if re.search(r"\b(immediate\s*joiner|join\s*immediately|available\s*immediately)\b", low):
            matched = _match_bool_option(emp.immediate_joiner, opts)
            return _done("Yes" if emp.immediate_joiner else "No", "employment_preferences.immediate_joiner", matched_opt=matched)

        if re.search(
            r"\b(notice\s*period|available\s*to\s*join(\s*\(\s*in\s*days\s*\))?|joining\s*time|how\s*soon\s*can\s*you\s*join|earliest\s*(start|by\s*when\s*you\s*can\s*join|date\s*(to\s*)?join))\b",
            low,
        ):
            days = emp.resolved_notice_days
            if opts:
                matched = _match_numeric_option(days, opts, unit="days")
                return _done(str(days), "employment_preferences.notice_period_days", matched_opt=matched)
            return _done(str(days), "employment_preferences.notice_period_days")

        # Relocation
        if re.search(r"\b(willing\s*to\s*relocate|open\s*to\s*relocat|relocation)\b", low):
            if field.field_type in (FieldType.RADIO_GROUP, FieldType.SELECT_NATIVE, FieldType.COMBOBOX_CUSTOM, FieldType.CHECKBOX_SINGLE) or re.search(r"\b(willing|open|are\s*you)\b", low):
                matched = _match_bool_option(emp.willing_to_relocate, opts)
                return _done("Yes" if emp.willing_to_relocate else "No", "employment_preferences.willing_to_relocate", matched_opt=matched)

        # Work authorization & visa sponsorship (country-aware with backward compatibility)
        if re.search(r"\b(us|u\.s\.|united\s*states|eu|europe|h-?1b|uk|united\s*kingdom)\b", low) and re.search(
            r"\b(sponsor|sponsorship|visa)\b", low
        ):
            target_tokens: set[str] = set()
            if re.search(r"\b(us|u\.s\.|united\s*states|h-?1b)\b", low):
                target_tokens |= _country_tokens("united states")
            if re.search(r"\b(eu|europe)\b", low):
                target_tokens |= _country_tokens("eu")
            if re.search(r"\b(uk|united\s*kingdom)\b", low):
                target_tokens |= _country_tokens("uk")

            sponsorship_val: bool | None = None
            source_key = "employment_preferences.requires_sponsorship_countries"
            if emp.requires_sponsorship_countries:
                sponsorship_val = _country_list_matches(emp.requires_sponsorship_countries, target_tokens)
            elif emp.requires_sponsorship_us_eu is not None:
                sponsorship_val = emp.requires_sponsorship_us_eu
                source_key = "employment_preferences.requires_sponsorship_us_eu"
            elif emp.work_authorized_countries:
                sponsorship_val = not _country_list_matches(emp.work_authorized_countries, target_tokens)
                source_key = "employment_preferences.work_authorized_countries"

            if sponsorship_val is not None:
                matched = _match_bool_option(sponsorship_val, opts)
                return _done(
                    "Yes" if sponsorship_val else "No",
                    source_key,
                    matched_opt=matched,
                )
            return None

        if re.search(r"\b(sponsor|sponsorship|require\s*visa)\b", low):
            country_tokens = _country_tokens(ident.country) if ident.country.strip() else set()
            if "india" in low:
                country_tokens |= _country_tokens("india")
            if emp.requires_sponsorship_countries:
                sponsorship_val = (
                    _country_list_matches(emp.requires_sponsorship_countries, country_tokens)
                    if country_tokens
                    else False
                )
                matched = _match_bool_option(sponsorship_val, opts)
                return _done(
                    "Yes" if sponsorship_val else "No",
                    "employment_preferences.requires_sponsorship_countries",
                    matched_opt=matched,
                )
            if emp.requires_sponsorship_india is not None and (
                "india" in low or not ident.country.strip() or ident.country.strip().casefold() == "india"
            ):
                matched = _match_bool_option(emp.requires_sponsorship_india, opts)
                return _done(
                    "Yes" if emp.requires_sponsorship_india else "No",
                    "employment_preferences.requires_sponsorship_india",
                    matched_opt=matched,
                )
            if emp.work_authorized_countries and country_tokens:
                sponsorship_val = not _country_list_matches(emp.work_authorized_countries, country_tokens)
                matched = _match_bool_option(sponsorship_val, opts)
                return _done(
                    "Yes" if sponsorship_val else "No",
                    "employment_preferences.work_authorized_countries",
                    matched_opt=matched,
                )
            return None

        if re.search(r"\b(authorized\s*to\s*work|legally\s*eligible\s*to\s*work|work\s*authorization|right\s*to\s*work)\b", low):
            target_tokens = set()
            if re.search(r"\b(us|u\.s\.|united\s*states)\b", low):
                target_tokens |= _country_tokens("united states")
            elif re.search(r"\b(eu|europe)\b", low):
                target_tokens |= _country_tokens("eu")
            elif re.search(r"\b(uk|united\s*kingdom)\b", low):
                target_tokens |= _country_tokens("uk")
            elif re.search(r"\bcanada\b", low):
                target_tokens |= _country_tokens("canada")
            elif re.search(r"\bindia\b", low):
                target_tokens |= _country_tokens("india")
            elif ident.country.strip():
                target_tokens |= _country_tokens(ident.country)

            if emp.work_authorized_countries:
                if target_tokens:
                    authorized = _country_list_matches(emp.work_authorized_countries, target_tokens)
                    matched = _match_bool_option(authorized, opts)
                    return _done(
                        "Yes" if authorized else "No",
                        "employment_preferences.work_authorized_countries",
                        matched_opt=matched,
                    )
                return None

            if re.search(r"\b(us|u\.s\.|united\s*states)\b", low):
                return None

            if emp.india_work_authorized is not None and (
                "india" in low or not ident.country.strip() or ident.country.strip().casefold() == "india"
            ):
                matched = _match_bool_option(emp.india_work_authorized, opts)
                return _done(
                    "Yes" if emp.india_work_authorized else "No",
                    "employment_preferences.india_work_authorized",
                    matched_opt=matched,
                )
            return None

        # Privacy notice acknowledgment checkbox (e.g. SmartRecruiters / GDPR notices)
        if field.field_type == FieldType.CHECKBOX_SINGLE and re.search(
            r"\b(privacy\s*(policy|notice|statement)|data\s*(protection|privacy)|gdpr|acknowledge.*privacy)\b",
            low,
        ):
            if not re.search(
                r"\b(non[- ]?compete|bond|arbitration|criminal|felony|waiver)\b", low
            ):
                return _done(True, "policies.privacy_notice")

        # EEO opt-out
        if pol.auto_fill_eeo == "decline_to_answer" and re.search(
            r"\b(gender|sex|sexual\s*orientation|transgender|race|ethnicity|veteran|disability|disabled|pronouns|hispanic|latino)\b",
            low,
        ):
            matched = _match_eeo_decline(opts)
            if matched:
                return _done(matched, "policies.auto_fill_eeo", matched_opt=matched)

        return None

    def _resolve_tier2_answer_bank(
        self, field: FormField, job: CandidateJob
    ) -> FieldResolution | None:
        if self.state_db is None:
            return None
        entry = self.state_db.lookup_answer(field.label, company_name=job.company_name)
        if entry is None:
            return None

        matched_opt: str | None = None
        if field.options and field.field_type in (
            FieldType.SELECT_NATIVE,
            FieldType.COMBOBOX_CUSTOM,
            FieldType.RADIO_GROUP,
        ):
            matched_opt = match_best_option(entry.answer_value, field.options)
            if not matched_opt:
                return None

        return FieldResolution(
            field_id=field.field_id,
            field_label=field.label,
            field_type=field.field_type,
            value=matched_opt or entry.answer_value,
            matched_option=matched_opt,
            tier=ResolutionTier.ANSWER_BANK,
            confidence=1.0,
            needs_human=False,
            reasoning=f"Matched {entry.scope} answer_bank entry (id={entry.id})",
            source_key=f"answer_bank:{entry.scope}",
        )

    async def _resolve_tier3_ollama(
        self,
        field: FormField,
        job: CandidateJob,
        *,
        http_client: httpx.AsyncClient | None = None,
    ) -> FieldResolution:
        if self._ollama_offline:
            return FieldResolution(
                field_id=field.field_id,
                field_label=field.label,
                field_type=field.field_type,
                value=None,
                matched_option=None,
                tier=ResolutionTier.UNFILLED,
                confidence=0.0,
                needs_human=True,
                reasoning="Local Ollama offline (circuit breaker active)",
            )
        if self._llm_calls_made >= self.max_llm_calls:
            return FieldResolution(
                field_id=field.field_id,
                field_label=field.label,
                field_type=field.field_type,
                value=None,
                matched_option=None,
                tier=ResolutionTier.UNFILLED,
                confidence=0.0,
                needs_human=bool(field.required),
                reasoning=f"Skipped Tier 3 LLM after reaching max_llm_calls={self.max_llm_calls}",
            )
        self._llm_calls_made += 1
        threshold = float(self.profile.policies.llm_confidence_threshold)
        profile_summary = {
            "identity": {
                "city": self.profile.identity.city,
                "state": self.profile.identity.state,
                "country": self.profile.identity.country,
            },
            "education": self.profile.education.model_dump(),
            "employment_preferences": self.profile.employment_preferences.model_dump(),
            "work_experience": [w.model_dump() for w in self.profile.work_experience],
            "project_highlights": self.profile.project_highlights,
        }
        system_prompt = (
            "You are filling a job application form strictly using the provided candidate profile "
            "and job context. Never invent credentials, IDs, companies, metrics, or legal attestations. "
            "If options are provided, choose the closest exact option string into 'matched_option' and 'value'. "
            "If the candidate profile does not support a confident answer or the question asks for sensitive/unconfigured "
            "data, set needs_human=true and confidence <= 0.5."
        )
        user_payload = {
            "field": {
                "label": field.label,
                "field_type": field.field_type.value,
                "required": field.required,
                "options": field.options,
                "placeholder": field.placeholder,
            },
            "job": {
                "company_name": job.company_name,
                "job_title": job.job_title,
                "matched_track": job.matched_track,
                "location": job.location,
                "description_excerpt": (job.description or "")[:1500],
            },
            "candidate_profile": profile_summary,
        }
        request_body: dict[str, Any] = {
            "model": self.ollama_model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": json.dumps(user_payload, ensure_ascii=False)},
            ],
            "stream": False,
            "think": False,
            "options": {"temperature": 0},
            "format": FieldResolutionLLM.model_json_schema(),
        }

        try:
            if http_client is not None:
                resp = await http_client.post(
                    f"{self.ollama_endpoint}/api/chat",
                    json=request_body,
                    timeout=self.ollama_timeout_sec,
                )
            else:
                async with httpx.AsyncClient(timeout=self.ollama_timeout_sec) as client:
                    resp = await client.post(
                        f"{self.ollama_endpoint}/api/chat",
                        json=request_body,
                    )
            resp.raise_for_status()
            data = resp.json()
            content = data.get("message", {}).get("content", "")
            parsed = FieldResolutionLLM.model_validate_json(content)
        except (httpx.ConnectError, httpx.TimeoutException) as exc:
            self._ollama_offline = True
            return FieldResolution(
                field_id=field.field_id,
                field_label=field.label,
                field_type=field.field_type,
                value=None,
                matched_option=None,
                tier=ResolutionTier.UNFILLED,
                confidence=0.0,
                needs_human=True,
                reasoning=f"Local Ollama unavailable or timed out: {exc}",
            )
        except Exception as exc:
            return FieldResolution(
                field_id=field.field_id,
                field_label=field.label,
                field_type=field.field_type,
                value=None,
                matched_option=None,
                tier=ResolutionTier.UNFILLED,
                confidence=0.0,
                needs_human=True,
                reasoning=f"Local Ollama unavailable or invalid response: {exc}",
            )

        matched_opt = parsed.matched_option
        if field.options and field.field_type in (
            FieldType.SELECT_NATIVE,
            FieldType.COMBOBOX_CUSTOM,
            FieldType.RADIO_GROUP,
        ):
            candidate_str = matched_opt or parsed.value
            best = match_best_option(candidate_str, field.options) if candidate_str else None
            if not best:
                return FieldResolution(
                    field_id=field.field_id,
                    field_label=field.label,
                    field_type=field.field_type,
                    value=parsed.value,
                    matched_option=None,
                    tier=ResolutionTier.LLM,
                    confidence=min(parsed.confidence, threshold - 0.01),
                    needs_human=True,
                    reasoning=f"No option matched cleanly ({parsed.reasoning})".strip(),
                )
            matched_opt = best

        needs_human = bool(parsed.needs_human or parsed.confidence < threshold)
        effective = matched_opt or parsed.value
        if not str(effective or "").strip():
            needs_human = True

        return FieldResolution(
            field_id=field.field_id,
            field_label=field.label,
            field_type=field.field_type,
            value=effective,
            matched_option=matched_opt,
            tier=ResolutionTier.LLM,
            confidence=parsed.confidence,
            needs_human=needs_human,
            reasoning=parsed.reasoning,
        )
