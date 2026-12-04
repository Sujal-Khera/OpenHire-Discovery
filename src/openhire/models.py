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
from typing import Any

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
    employment_types: list[str] = Field(default_factory=list)
    excluded_keywords: list[str] = Field(default_factory=list)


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
