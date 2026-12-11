"""Pydantic v2 data models for OpenHire Apply."""

from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


def utc_now() -> datetime:
    """Return a timezone-aware UTC timestamp."""
    return datetime.now(timezone.utc)


class _ApplyModel(BaseModel):
    model_config = ConfigDict(extra="ignore", populate_by_name=True)


class RunMode(str, Enum):
    """Supported execution modes for OpenHire Apply."""

    INSPECT = "inspect"
    DRY_RUN = "dry-run"
    ASSISTED = "assisted"
    AUTO_SUBMIT = "auto-submit"


class AttemptStatus(str, Enum):
    """Lifecycle status values for ``application_attempts``."""

    QUEUED = "queued"
    DRY_RUN_PASSED = "dry_run_passed"
    DRY_RUN_INCOMPLETE = "dry_run_incomplete"
    PAUSED_NEEDS_HUMAN = "paused_needs_human"
    PAUSED_NEEDS_VERIFICATION = "paused_needs_verification"
    CLOSED_OR_FILLED = "closed_or_filled"
    SKIPPED_BY_USER = "skipped_by_user"
    SUBMITTED = "submitted"
    FAILED = "failed"


class FieldType(str, Enum):
    """Normalized form control types extracted from DOM/ARIA."""

    TEXT = "text"
    EMAIL = "email"
    TEL = "tel"
    NUMBER = "number"
    URL = "url"
    TEXTAREA = "textarea"
    FILE = "file"
    DATE = "date"
    SELECT_NATIVE = "select_native"
    COMBOBOX_CUSTOM = "combobox_custom"
    RADIO_GROUP = "radio_group"
    CHECKBOX_SINGLE = "checkbox_single"
    CHECKBOX_GROUP = "checkbox_group"


class ResolutionTier(str, Enum):
    """3-tier answer resolution source."""

    PROFILE = "profile"
    ANSWER_BANK = "answer_bank"
    LLM = "llm"
    UNFILLED = "unfilled"


class FormField(_ApplyModel):
    """Normalized representation of an interactive DOM form field."""

    field_id: str
    selector: str
    label: str
    field_type: FieldType
    required: bool = False
    current_value: str | list[str] | bool | None = None
    options: list[str] = Field(default_factory=list)
    is_visible: bool = True
    placeholder: str | None = None
    name: str | None = None
    is_readonly: bool = False
    date_format: str | None = None
    raw_input_type: str | None = None

    def is_filled(self) -> bool:
        """Return True if the field currently holds a meaningful non-empty value."""
        val = self.current_value
        if val is None:
            return False
        if isinstance(val, bool):
            return val
        if isinstance(val, (int, float)):
            return True
        if isinstance(val, list):
            return any(str(item).strip() for item in val)
        return bool(str(val).strip())


class FieldResolutionLLM(_ApplyModel):
    """Strict structured JSON schema expected from local Ollama Tier-3 calls."""

    value: str = ""
    matched_option: str | None = None
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    needs_human: bool = True
    reasoning: str = ""


class FieldResolution(_ApplyModel):
    """Resolved answer produced by the 3-tier waterfall."""

    field_id: str
    field_label: str
    field_type: FieldType
    value: str | list[str] | bool | None = None
    matched_option: str | None = None
    tier: ResolutionTier = ResolutionTier.UNFILLED
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    needs_human: bool = False
    reasoning: str = ""
    source_key: str | None = None

    @property
    def effective_value(self) -> str | list[str] | bool | None:
        if self.matched_option is not None and str(self.matched_option).strip() != "":
            return self.matched_option
        return self.value


class FieldAuditEntry(_ApplyModel):
    """Audit record for a single field interaction in an application attempt."""

    attempt_id: int | None = None
    step_index: int = 0
    field_id: str = ""
    field_label: str
    field_type: FieldType
    required: bool = False
    options: list[str] = Field(default_factory=list)
    filled_value: str | None = None
    resolution_tier: ResolutionTier = ResolutionTier.UNFILLED
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    needs_human: bool = False
    reasoning: str = ""
    was_auto_parsed: bool = False


class AnswerBankEntry(_ApplyModel):
    """Stored question-answer mapping from ``answer_bank``."""

    id: int | None = None
    question_hash: str
    normalized_question: str
    scope: str = "global"
    company_key: str = ""
    answer_value: str
    field_type: str = "text"
    verified_by_human: bool = True
    updated_at: datetime = Field(default_factory=utc_now)


class CandidateJob(_ApplyModel):
    """Normalized job lead queued from OpenHire Discovery or direct URL."""

    job_url: str
    application_url: str
    ats_platform: str = "generic"
    company_name: str = ""
    job_title: str = ""
    matched_track: str = ""
    match_score: float | None = None
    match_category: str | None = None
    description: str = ""
    location: str = ""


def parse_date_string(raw: str) -> datetime | None:
    """Parse common ISO, DMY, MDY, and named-month date strings into a datetime."""
    cleaned = (raw or "").strip()
    if not cleaned:
        return None
    for pattern in (
        "%Y-%m-%d",
        "%d/%m/%Y",
        "%d-%m-%Y",
        "%m/%d/%Y",
        "%m-%d-%Y",
        "%d %b %Y",
        "%d %B %Y",
    ):
        try:
            return datetime.strptime(cleaned, pattern)
        except ValueError:
            continue
    return None


def format_date_string(raw: str, fmt: str = "iso") -> str:
    """Format a date string into ``iso``, ``dmy``, ``dmy_dash``, ``mdy``, ``mdy_dash``, or ``d_mmm_yyyy``."""
    dt = parse_date_string(raw)
    if dt is None:
        return (raw or "").strip()
    mapping = {
        "iso": "%Y-%m-%d",
        "dmy": "%d/%m/%Y",
        "dmy_dash": "%d-%m-%Y",
        "mdy": "%m/%d/%Y",
        "mdy_dash": "%m-%d-%Y",
        "d_mmm_yyyy": "%d %b %Y",
    }
    return dt.strftime(mapping.get(fmt, "%Y-%m-%d"))


class IdentityConfig(_ApplyModel):
    first_name: str = ""
    last_name: str = ""
    full_name: str = ""
    email: str = ""
    phone: str = ""
    country_code: str = ""
    city: str = ""
    state: str = ""
    country: str = ""
    postal_code: str = ""
    gender: str = ""
    date_of_birth: str = ""

    def format_dob(self, fmt: str = "iso") -> str:
        """Format ``date_of_birth`` into the requested format (default ISO ``YYYY-MM-DD``)."""
        raw = (self.date_of_birth or "").strip()
        if not raw:
            return ""
        return format_date_string(raw, fmt)


class LinksConfig(_ApplyModel):
    linkedin: str = ""
    github: str = ""
    portfolio: str = ""


class EducationConfig(_ApplyModel):
    degree: str = ""
    major: str = ""
    university: str = ""
    graduation_year: int | str = ""
    cgpa: str = ""
    cgpa_scale: str = ""


class EmploymentPreferences(_ApplyModel):
    years_of_experience: float | int = 0
    experience_years: int | None = None
    experience_months: int = Field(default=0, ge=0, le=11)
    current_company: str = ""
    salary_currency: str = ""
    current_compensation: str | int | None = None
    expected_compensation: str | int | None = None
    expected_stipend: str | int | None = None
    current_ctc_inr: str | int = ""
    expected_ctc_inr: str | int = ""
    expected_stipend_inr: str | int = ""
    notice_period_days: int = 0
    available_to_join_days: int | None = None
    immediate_joiner: bool = True
    willing_to_relocate: bool = True
    preferred_cities: list[str] = Field(default_factory=list)
    work_authorized_countries: list[str] = Field(default_factory=list)
    requires_sponsorship_countries: list[str] = Field(default_factory=list)
    india_work_authorized: bool | None = None
    requires_sponsorship_india: bool | None = None
    requires_sponsorship_us_eu: bool | None = None

    @property
    def resolved_experience_years(self) -> int:
        if self.experience_years is not None:
            return int(self.experience_years)
        return int(float(self.years_of_experience))

    @property
    def resolved_experience_months(self) -> int:
        if self.experience_months:
            return int(self.experience_months)
        frac = float(self.years_of_experience) - int(float(self.years_of_experience))
        if frac > 0:
            return min(11, max(0, int(round(frac * 12))))
        return 0

    @property
    def resolved_notice_days(self) -> int:
        if self.notice_period_days > 0:
            return int(self.notice_period_days)
        if self.available_to_join_days is not None:
            return int(self.available_to_join_days)
        return int(self.notice_period_days)

    @property
    def resolved_current_ctc(self) -> str:
        if self.current_compensation is not None and str(self.current_compensation) != "":
            return str(self.current_compensation)
        if self.current_ctc_inr is not None and str(self.current_ctc_inr) != "":
            return str(self.current_ctc_inr)
        return ""

    @property
    def resolved_expected_ctc(self) -> str:
        if self.expected_compensation is not None and str(self.expected_compensation) != "":
            return str(self.expected_compensation)
        if self.expected_ctc_inr is not None and str(self.expected_ctc_inr) != "":
            return str(self.expected_ctc_inr)
        return ""

    @property
    def resolved_expected_stipend(self) -> str:
        if self.expected_stipend is not None and str(self.expected_stipend) != "":
            return str(self.expected_stipend)
        if self.expected_stipend_inr is not None and str(self.expected_stipend_inr) != "":
            return str(self.expected_stipend_inr)
        return ""


class PoliciesConfig(_ApplyModel):
    auto_fill_eeo: str = "decline_to_answer"
    max_applications_per_run: int = 10
    min_delay_between_submits_sec: int = 20
    llm_confidence_threshold: float = 0.85
    ollama_endpoint: str = ""
    ollama_model: str = ""


class WorkExperienceEntry(_ApplyModel):
    company: str = ""
    role: str = ""
    start_date: str = ""
    end_date: str = ""
    highlights: list[str] = Field(default_factory=list)


class CandidateProfile(_ApplyModel):
    """Validated candidate configuration from ``candidate_profile.yaml``."""

    identity: IdentityConfig = Field(default_factory=IdentityConfig)
    links: LinksConfig = Field(default_factory=LinksConfig)
    education: EducationConfig = Field(default_factory=EducationConfig)
    employment_preferences: EmploymentPreferences = Field(default_factory=EmploymentPreferences)
    resumes: dict[str, str] = Field(default_factory=dict)
    work_experience: list[WorkExperienceEntry] = Field(default_factory=list)
    project_highlights: list[str] = Field(default_factory=list)
    policies: PoliciesConfig = Field(default_factory=PoliciesConfig)

    def resolve_resume_path(
        self,
        matched_track: str | None = None,
        *,
        base_dir: Path | None = None,
    ) -> Path | None:
        """Return the configured resume Path for ``matched_track``, falling back to ``default``."""
        candidates: list[str] = []
        if matched_track:
            norm = matched_track.strip().lower().replace(" ", "_").replace("-", "_")
            for key, val in self.resumes.items():
                key_norm = key.strip().lower().replace(" ", "_").replace("-", "_")
                if key_norm == norm or key_norm in norm or norm in key_norm:
                    candidates.append(val)
                    break
        if "default" in self.resumes:
            candidates.append(self.resumes["default"])
        for val in self.resumes.values():
            if val not in candidates:
                candidates.append(val)

        for raw_path in candidates:
            if not raw_path:
                continue
            p = Path(raw_path)
            if not p.is_absolute() and base_dir is not None:
                candidate = (base_dir / p).resolve()
                if candidate.exists():
                    return candidate
            if p.exists():
                return p.resolve()
        # Return first configured path even if not yet on disk so caller can validate
        if candidates:
            p = Path(candidates[0])
            if not p.is_absolute() and base_dir is not None:
                return (base_dir / p).resolve()
            return p
        return None


class SafetyGateResult(_ApplyModel):
    """Outcome of a single pre-flight safety gate check."""

    gate_name: str
    passed: bool
    reason: str
    details: dict[str, Any] = Field(default_factory=dict)


class SafetyGateReport(_ApplyModel):
    """Aggregate result of all 5 mandatory pre-flight safety gates."""

    all_passed: bool
    gates: list[SafetyGateResult] = Field(default_factory=list)

    @property
    def blocking_reasons(self) -> list[str]:
        return [g.reason for g in self.gates if not g.passed]


class ApplyContext(_ApplyModel):
    """Execution context passed through adapters, driver, and safety guards."""

    model_config = ConfigDict(extra="ignore", arbitrary_types_allowed=True)

    mode: RunMode = RunMode.DRY_RUN
    allow_live_submit: bool = False
    profile: CandidateProfile = Field(default_factory=CandidateProfile)
    candidate_job: CandidateJob
    attempt_id: int | None = None
    resume_path: Path | None = None
    artifacts_dir: Path = Path("artifacts")
    applied_jobs_path: Path = Path("data/applied_jobs.txt")
    jitter_min_ms: int = 50
    jitter_max_ms: int = 180
    resume_settle_ms: int = 8000
    headless: bool = False
    pause_for_review: bool = False


class AttemptAudit(_ApplyModel):
    """Full audit record rendered to HTML and JSON for an application attempt."""

    attempt_id: int | None = None
    job: CandidateJob
    mode: RunMode
    status: AttemptStatus
    fields: list[FieldAuditEntry] = Field(default_factory=list)
    gate_report: SafetyGateReport | None = None
    captcha_detected: bool = False
    submit_button_found: bool = False
    submit_clicked: bool = False
    screenshot_path: str | None = None
    screenshots: list[str] = Field(default_factory=list)
    audit_html_path: str | None = None
    audit_json_path: str | None = None
    confirmation_text: str | None = None
    error_message: str | None = None
    user_quit: bool = False
    created_at: datetime = Field(default_factory=utc_now)
    completed_at: datetime | None = None
