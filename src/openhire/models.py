"""Pydantic v2 models shared across the OpenHire Discovery pipeline.

The models mirror the V1 SQLite schema defined in ``masterplan.md`` Section 10
while exposing convenient Python fields for lists and dictionaries. The
database layer is responsible for translating ``locations``/``skills`` and
other structured values to and from JSON columns.

Only the status vocabularies required by the specification are defined here:

* Board statuses: masterplan Section 5.2.
* Application-link statuses: masterplan Section 9.3.
* Application URL types: masterplan Section 9.2.
"""

from __future__ import annotations

from datetime import datetime, timezone
from enum import StrEnum
from pathlib import Path
from typing import Any

import yaml
from pydantic import AliasChoices, BaseModel, ConfigDict, Field


def utc_now() -> datetime:
    """Return the current time as a timezone-aware UTC datetime."""

    return datetime.now(timezone.utc)


class _OpenHireModel(BaseModel):
    """Shared configuration for all OpenHire models."""

    model_config = ConfigDict(
        extra="ignore",
        populate_by_name=True,
        str_strip_whitespace=True,
    )


class BoardStatus(StrEnum):
    """Exact company-board statuses from masterplan Section 5.2."""

    ACTIVE = "active"
    EMPTY = "empty"
    TEMPORARILY_UNAVAILABLE = "temporarily_unavailable"
    RATE_LIMITED = "rate_limited"
    INVALID = "invalid"
    UNSUPPORTED = "unsupported"
    PENDING_VALIDATION = "pending_validation"


class ApplicationLinkStatus(StrEnum):
    """Exact application-link statuses from masterplan Section 9.3."""

    VERIFIED = "verified"
    SAME_PAGE_APPLICATION = "same_page_application"
    LOGIN_REQUIRED = "login_required"
    EXTERNAL_PORTAL = "external_portal"
    CLOSED = "closed"
    UNAVAILABLE = "unavailable"
    RATE_LIMITED = "rate_limited"
    INCONCLUSIVE = "inconclusive"
    UNRESOLVED = "unresolved"


class ApplicationUrlType(StrEnum):
    """Application URL types from masterplan Section 9.2."""

    DIRECT = "direct"
    SAME_PAGE = "same_page"
    EXTERNAL = "external"
    UNRESOLVED = "unresolved"


class MatchCategory(StrEnum):
    """Relevance classifications from masterplan Section 8.2."""

    STRONG_MATCH = "strong_match"
    POSSIBLE_MATCH = "possible_match"
    WEAK_MATCH = "weak_match"
    NOT_RELEVANT = "not_relevant"


class CandidateBoard(_OpenHireModel):
    """A harvested board identifier that has not necessarily been validated yet.

    This is an input/discovery model, not a row in ``company_boards``. The
    database repository converts it into a pending board record while preserving
    its discovery provenance.
    """

    ats_platform: str
    board_identifier: str
    candidate_url: str = Field(validation_alias=AliasChoices("candidate_url", "board_url"))
    discovery_source: str
    source_url: str | None = None
    source_timestamp: datetime | None = None
    discovered_at: datetime | None = None
    metadata: dict[str, Any] = Field(
        default_factory=dict,
        validation_alias=AliasChoices("metadata", "metadata_json"),
    )


class CompanyBoard(_OpenHireModel):
    """A persistent company-board registry record (``company_boards``)."""

    id: int | None = None
    ats_platform: str
    board_identifier: str
    board_url: str
    company_name: str | None = None
    company_website: str | None = None
    discovery_source: str | None = None
    source_url: str | None = None
    source_timestamp: datetime | None = None
    board_status: BoardStatus = BoardStatus.PENDING_VALIDATION
    first_discovered_at: datetime | None = None
    last_validated_at: datetime | None = None
    last_polled_at: datetime | None = None
    next_poll_at: datetime | None = None
    consecutive_failures: int = 0
    metadata: dict[str, Any] = Field(
        default_factory=dict,
        validation_alias=AliasChoices("metadata", "metadata_json"),
    )


class NormalizedJob(_OpenHireModel):
    """A normalized job vacancy destined for the ``jobs`` table."""

    id: int | None = None
    company_board_id: int | None = None
    external_job_id: str | None = None
    job_title: str = Field(validation_alias=AliasChoices("job_title", "title"))
    normalized_title: str | None = None
    description: str | None = None
    summary: str | None = None
    locations: list[str] = Field(
        default_factory=list,
        validation_alias=AliasChoices("locations", "locations_json"),
    )
    skills: list[str] = Field(
        default_factory=list,
        validation_alias=AliasChoices("skills", "skills_json"),
    )
    employment_type: str | None = None
    experience_level: str | None = None
    work_mode: str | None = None
    job_posting_url: str | None = None
    application_url: str | None = None
    application_status: ApplicationLinkStatus = ApplicationLinkStatus.UNRESOLVED
    verification_status: str = "unverified"
    http_status: int | None = None
    final_application_url: str | None = None
    match_score: float | None = None
    match_category: MatchCategory | None = None
    match_reason: str | None = None
    job_status: str = "unknown"
    date_posted: datetime | None = None
    first_discovered_at: datetime | None = None
    last_seen_at: datetime | None = None
    last_verified_at: datetime | None = None
    extraction_method: str | None = None
    raw_data: dict[str, Any] | None = Field(
        default=None,
        validation_alias=AliasChoices("raw_data", "raw_data_json"),
    )


class SearchProfile(_OpenHireModel):
    """A user-defined job search profile from masterplan Section 8.1."""

    role: str
    alternative_titles: list[str] = Field(default_factory=list)
    locations: list[str] = Field(default_factory=list)
    skills: list[str] = Field(default_factory=list)
    core_skills: list[str] = Field(default_factory=list)
    bonus_skills: list[str] = Field(default_factory=list)
    employment_types: list[str] = Field(default_factory=list)
    excluded_keywords: list[str] = Field(default_factory=list)
    title_excluded_keywords: list[str] = Field(default_factory=list)
    open_to_similar_roles: bool = False
    track_name: str | None = None
    max_age_days: int | None = None


class SharedSkills(_OpenHireModel):
    """Core and secondary skill groups shared across profile tracks."""

    core: list[str] = Field(default_factory=list)
    secondary: list[str] = Field(default_factory=list)


class GlobalExclusions(_OpenHireModel):
    """Global title-only and description-phrase exclusion rules."""

    title_only: list[str] = Field(default_factory=list)
    description_phrases: list[str] = Field(default_factory=list)


class TrackProfile(_OpenHireModel):
    """A named target role track inside ``config/user_profile.yaml``."""

    name: str
    role: str
    alternative_titles: list[str] = Field(default_factory=list)
    skills: list[str] = Field(default_factory=list)
    core_skills: list[str] = Field(default_factory=list)
    bonus_skills: list[str] = Field(default_factory=list)
    employment_types: list[str] = Field(default_factory=list)
    open_to_similar_roles: bool = True
    enabled: bool = True
    max_age_days: int | None = None


class UserProfileConfig(_OpenHireModel):
    """Multi-track user profile loaded from YAML."""

    locations: list[str] = Field(default_factory=list)
    shared_skills: SharedSkills = Field(default_factory=SharedSkills)
    global_exclusions: GlobalExclusions = Field(default_factory=GlobalExclusions)
    max_age_days: int | None = None
    ignored_urls_file: str | None = None
    tracks: dict[str, TrackProfile] = Field(default_factory=dict)

    @property
    def all_shared_skills(self) -> list[str]:
        """Return deduplicated core + secondary shared skills."""

        return list(dict.fromkeys([*self.shared_skills.core, *self.shared_skills.secondary]))


def load_user_profile(path: str | Path) -> UserProfileConfig:
    """Load and validate a multi-track YAML user profile."""

    profile_path = Path(path).expanduser()
    if not profile_path.exists():
        raise FileNotFoundError(
            f"User profile file not found: {profile_path}. "
            "Copy config/user_profile.example.yaml (or a template from config/presets/) "
            "to config/user_profile.yaml and customize your tracks."
        )
    payload = yaml.safe_load(profile_path.read_text(encoding="utf-8"))
    if payload is None:
        payload = {}
    if not isinstance(payload, dict):
        raise ValueError(f"User profile YAML must be a mapping: {profile_path}")
    return UserProfileConfig.model_validate(payload)


def build_search_profiles(
    config: UserProfileConfig,
    *,
    track: str | None = None,
) -> list[tuple[str, SearchProfile]]:
    """Expand enabled tracks from a ``UserProfileConfig`` into ``SearchProfile`` instances."""

    if not config.tracks:
        raise ValueError("User profile defines no tracks.")

    requested_tokens: list[str] = []
    if track:
        requested_tokens = [
            item.strip() for item in track.split(",") if item and item.strip()
        ]

    if requested_tokens:
        selected_keys: list[str] = []
        key_by_lower = {k.lower(): k for k in config.tracks}
        key_by_name = {v.name.strip().lower(): k for k, v in config.tracks.items()}
        for token in requested_tokens:
            lowered = token.lower()
            matched_key = key_by_lower.get(lowered) or key_by_name.get(lowered)
            if matched_key is None:
                available = ", ".join(config.tracks.keys())
                raise ValueError(
                    f"Unknown track '{token}'. Available tracks: {available}."
                )
            if matched_key not in selected_keys:
                selected_keys.append(matched_key)
    else:
        selected_keys = [
            key for key, item in config.tracks.items() if item.enabled
        ]

    if not selected_keys:
        raise ValueError("User profile has no enabled tracks.")

    profiles: list[tuple[str, SearchProfile]] = []
    for key in selected_keys:
        item = config.tracks[key]
        if item.core_skills or item.bonus_skills:
            core_skills = list(item.core_skills)
            bonus_skills = list(item.bonus_skills)
            skills = list(dict.fromkeys([*core_skills, *bonus_skills, *item.skills]))
        else:
            core_skills = []
            bonus_skills = []
            skills = list(item.skills) if item.skills else list(config.shared_skills.core)
        profiles.append(
            (
                key,
                SearchProfile(
                    role=item.role,
                    alternative_titles=list(item.alternative_titles),
                    locations=list(config.locations),
                    skills=skills,
                    core_skills=core_skills,
                    bonus_skills=bonus_skills,
                    employment_types=list(item.employment_types),
                    excluded_keywords=list(config.global_exclusions.description_phrases),
                    title_excluded_keywords=list(config.global_exclusions.title_only),
                    open_to_similar_roles=item.open_to_similar_roles,
                    track_name=item.name,
                    max_age_days=(
                        item.max_age_days
                        if item.max_age_days is not None
                        else config.max_age_days
                    ),
                ),
            )
        )
    return profiles


class MatchResult(_OpenHireModel):
    """Deterministic relevance result for one job against one search profile."""

    category: MatchCategory = Field(
        validation_alias=AliasChoices("category", "match_category")
    )
    reason: str = Field(
        default="",
        validation_alias=AliasChoices("reason", "match_reason"),
    )
    score: float | None = Field(
        default=None,
        validation_alias=AliasChoices("score", "match_score"),
    )
    matched_skills: list[str] = Field(default_factory=list)
    missing_skills: list[str] = Field(default_factory=list)

    @property
    def match_category(self) -> MatchCategory:
        """Database-style alias for :attr:`category`."""

        return self.category

    @property
    def match_score(self) -> float | None:
        """Database-style alias for :attr:`score`."""

        return self.score

    @property
    def match_reason(self) -> str:
        """Database-style alias for :attr:`reason`."""

        return self.reason


class ApplicationLinkCheck(_OpenHireModel):
    """HTTP verification result for a job's application destination."""

    job_posting_url: str | None = None
    application_url: str | None = None
    application_status: ApplicationLinkStatus = Field(
        default=ApplicationLinkStatus.UNRESOLVED,
        validation_alias=AliasChoices("application_status", "status"),
    )
    application_url_type: ApplicationUrlType = Field(
        default=ApplicationUrlType.UNRESOLVED,
        validation_alias=AliasChoices("application_url_type", "url_type"),
    )
    verification_method: str | None = "httpx"
    verification_status: str = "unverified"
    http_status: int | None = None
    final_url: str | None = Field(
        default=None,
        validation_alias=AliasChoices("final_url", "final_application_url"),
    )
    verified_at: datetime | None = None
    notes: str | None = None

    @property
    def final_application_url(self) -> str | None:
        """Database-style alias for :attr:`final_url`."""

        return self.final_url


class SearchRun(_OpenHireModel):
    """Execution/discovery history record (``search_runs``)."""

    id: int | None = None
    search_type: str
    search_profile: SearchProfile | dict[str, Any] | None = Field(
        default=None,
        validation_alias=AliasChoices("search_profile", "search_profile_json"),
    )
    discovery_source: str | None = None
    ats_platform: str | None = None
    started_at: datetime | None = None
    completed_at: datetime | None = None
    candidate_boards_found: int = 0
    boards_validated: int = 0
    boards_polled: int = 0
    jobs_retrieved: int = 0
    new_jobs_found: int = 0
    relevant_jobs_found: int = 0
    application_links_verified: int = 0
    unresolved_links: int = 0
    failed_requests: int = 0
    status: str | None = None
    summary: dict[str, Any] | None = Field(
        default=None,
        validation_alias=AliasChoices("summary", "summary_json"),
    )
    error_summary: str | None = None


def normalize_ignored_url(url: str | None) -> str | None:
    """Normalize a URL for applied/ignored matching."""

    if not url or not isinstance(url, str):
        return None
    cleaned = url.strip().split("#", 1)[0].rstrip("/").casefold()
    return cleaned or None


def load_ignored_urls(path: str | Path | None) -> set[str]:
    """Load ignored/applied job URLs from ``path``, returning an empty set if absent."""

    if not path:
        return set()
    file_path = Path(path).expanduser()
    if not file_path.is_file():
        return set()
    urls: set[str] = set()
    for raw_line in file_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        # Allow inline comments only after whitespace ("url  # applied 2026-05")
        url_part = line.split(" #", 1)[0].strip()
        norm = normalize_ignored_url(url_part)
        if norm:
            urls.add(norm)
    return urls
