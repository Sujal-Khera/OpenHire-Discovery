"""Execution orchestration for the three V1 modes.

``masterplan.md`` Section 14 defines board discovery, polling, and searching as
separate operations. This module ties the existing discovery, validation,
polling, matching, application-link, persistence, and export components together
without introducing another database or any browser automation.

All reported statistics are measured from the actual execution and SQLite
state. Nothing is estimated or extrapolated.
"""

from __future__ import annotations

import asyncio
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Awaitable, Callable, Iterable, Mapping, Sequence

from .application_links import ApplicationLinkVerifier
from .ats.base import extract_job_skills, extract_job_summary
from .board_validator import BoardValidationResult, BoardValidator
from .database import POLLABLE_BOARD_STATUSES, Database
from .discovery import DEFAULT_PLATFORMS, SUPPORTED_PLATFORMS, is_valid_board_identifier
from .excel_exporter import DEFAULT_FILENAME_PATTERN, ExcelExporter
from .harvesting import HarvestReport, harvest_all, load_settings
from .llm_judge import (
    CACHE_RAW_DATA_KEY,
    LLMJudgeReport,
    LLMJudgeSettings,
    OllamaJudge,
)
from .matching import (
    INDIA_CITY_GROUPS,
    MatchingEngine,
    _location_groups,
    detect_foreign_currency_region,
)
from .models import (
    ApplicationLinkCheck,
    ApplicationLinkStatus,
    BoardStatus,
    CandidateBoard,
    MatchCategory,
    MatchResult,
    NormalizedJob,
    SearchProfile,
    SearchRun,
    UserProfileConfig,
    build_search_profiles,
    load_ignored_urls,
    normalize_ignored_url,
    utc_now,
)
from .polling import PollRunReport, PollingEngine

DEFAULT_USER_AGENT = "OpenHireDiscovery/0.1 (+https://github.com/openhire-discovery)"

_CATEGORY_RANK: dict[MatchCategory, int] = {
    MatchCategory.STRONG_MATCH: 3,
    MatchCategory.POSSIBLE_MATCH: 2,
    MatchCategory.WEAK_MATCH: 1,
    MatchCategory.NOT_RELEVANT: 0,
}

_FAILED_LINK_STATUSES: frozenset[ApplicationLinkStatus] = frozenset(
    {
        ApplicationLinkStatus.UNAVAILABLE,
        ApplicationLinkStatus.RATE_LIMITED,
        ApplicationLinkStatus.INCONCLUSIVE,
    }
)


def _section(settings: Mapping[str, Any], key: str) -> Mapping[str, Any]:
    value = settings.get(key)
    return value if isinstance(value, Mapping) else {}


def _int_option(
    section: Mapping[str, Any], key: str, default: int
) -> int:
    value = section.get(key, default)
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _float_option(
    section: Mapping[str, Any], key: str, default: float
) -> float:
    value = section.get(key, default)
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _bool_option(
    section: Mapping[str, Any], key: str, default: bool
) -> bool:
    value = section.get(key, default)
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "on"}
    return bool(value)


def _normalize_platforms(
    platforms: Iterable[str] | str | None,
) -> tuple[str, ...]:
    if platforms is None:
        return tuple(DEFAULT_PLATFORMS)
    if isinstance(platforms, str):
        raw: Iterable[str] = platforms.split(",")
    else:
        raw = platforms
    selected = tuple(
        dict.fromkeys(
            platform.strip().lower()
            for platform in raw
            if platform and platform.strip()
        )
    )
    unknown = [
        platform for platform in selected if platform not in SUPPORTED_PLATFORMS
    ]
    if unknown:
        raise ValueError(
            f"Unsupported ATS platform(s): {', '.join(unknown)}. "
            f"Supported ATS platforms: {', '.join(SUPPORTED_PLATFORMS)}."
        )
    return selected or tuple(DEFAULT_PLATFORMS)


def _coerce_category(value: MatchCategory | str | None) -> MatchCategory | None:
    if value is None:
        return None
    if isinstance(value, MatchCategory):
        return value
    try:
        return MatchCategory(str(value))
    except ValueError:
        return None


@dataclass
class HarvestRunResult:
    """Measured outcome of one harvest/discovery run."""

    run_id: int
    started_at: datetime
    completed_at: datetime
    platforms: tuple[str, ...]
    sources: tuple[str, ...]
    candidates_found: int
    candidates_persisted: int
    candidates_validated: int
    validation_status_counts: dict[str, int]
    source_candidates: dict[str, int]
    source_records: dict[str, int]
    errors: dict[str, str]
    registry_boards: int
    registry_active_boards: int
    registry_empty_boards: int
    status: str
    prefixes_used: dict[str, list[str]] = field(default_factory=dict)
    next_prefix_cursor: dict[str, int] = field(default_factory=dict)

    @property
    def duration_seconds(self) -> float:
        return max(0.0, (self.completed_at - self.started_at).total_seconds())

    def to_dict(self) -> dict[str, Any]:
        payload = {
            "mode": "harvest",
            "run_id": self.run_id,
            "started_at": self.started_at.isoformat(),
            "completed_at": self.completed_at.isoformat(),
            "duration_seconds": round(self.duration_seconds, 3),
            "platforms": list(self.platforms),
            "sources": list(self.sources),
            "candidates_found": self.candidates_found,
            "candidates_persisted": self.candidates_persisted,
            "candidates_validated": self.candidates_validated,
            "validation_status_counts": dict(self.validation_status_counts),
            "source_candidates": dict(self.source_candidates),
            "source_records": dict(self.source_records),
            "errors": dict(self.errors),
            "registry_boards": self.registry_boards,
            "registry_active_boards": self.registry_active_boards,
            "registry_empty_boards": self.registry_empty_boards,
            "status": self.status,
        }
        if self.prefixes_used:
            payload["prefixes_used"] = dict(self.prefixes_used)
        if self.next_prefix_cursor:
            payload["next_prefix_cursor"] = dict(self.next_prefix_cursor)
        return payload


@dataclass
class PollRunResult:
    """Measured outcome of one poll run."""

    report: PollRunReport
    selected_boards: int
    platforms: tuple[str, ...]
    force: bool
    status: str
    tier: str = "all"

    @property
    def run_id(self) -> int | None:
        return self.report.search_run_id

    @property
    def duration_seconds(self) -> float:
        return max(
            0.0,
            (self.report.completed_at - self.report.started_at).total_seconds(),
        )

    def to_dict(self) -> dict[str, Any]:
        payload = self.report.to_dict()
        payload.update(
            {
                "mode": "poll",
                "selected_boards": self.selected_boards,
                "platforms": list(self.platforms),
                "force": self.force,
                "tier": self.tier,
                "status": self.status,
                "duration_seconds": round(self.duration_seconds, 3),
            }
        )
        return payload


@dataclass
class SearchRunResult:
    """Measured outcome of one search, verification, and export run."""

    run_id: int
    started_at: datetime
    completed_at: datetime
    profile: SearchProfile | UserProfileConfig
    platforms: tuple[str, ...]
    boards_considered: int
    jobs_considered: int
    match_counts: dict[str, int]
    relevant_jobs: int
    minimum_export_category: str
    application_links_checked: int
    application_link_status_counts: dict[str, int]
    unresolved_links: int
    failed_requests: int
    output_path: str
    status: str
    poll_report: dict[str, Any] | None = None
    matched_by_track: dict[str, int] = field(default_factory=dict)
    llm_judge: dict[str, Any] | None = None

    @property
    def duration_seconds(self) -> float:
        return max(0.0, (self.completed_at - self.started_at).total_seconds())

    def to_dict(self) -> dict[str, Any]:
        payload = {
            "mode": "search",
            "run_id": self.run_id,
            "started_at": self.started_at.isoformat(),
            "completed_at": self.completed_at.isoformat(),
            "duration_seconds": round(self.duration_seconds, 3),
            "profile": self.profile.model_dump(mode="json"),
            "platforms": list(self.platforms),
            "boards_considered": self.boards_considered,
            "jobs_considered": self.jobs_considered,
            "match_counts": dict(self.match_counts),
            "relevant_jobs": self.relevant_jobs,
            "minimum_export_category": self.minimum_export_category,
            "application_links_checked": self.application_links_checked,
            "application_link_status_counts": dict(
                self.application_link_status_counts
            ),
            "unresolved_links": self.unresolved_links,
            "failed_requests": self.failed_requests,
            "output_path": self.output_path,
            "status": self.status,
            "poll_report": self.poll_report,
        }
        if self.matched_by_track:
            payload["matched_by_track"] = dict(self.matched_by_track)
        if self.llm_judge is not None:
            payload["llm_judge"] = dict(self.llm_judge)
        return payload


class Orchestrator:
    """Coordinate discovery, polling, matching, verification, and export."""

    def __init__(
        self,
        database: Database,
        settings: Mapping[str, Any] | None = None,
        *,
        settings_path: str | Path | None = None,
        harvest_runner: Callable[..., Awaitable[HarvestReport]] | None = None,
        board_validator: BoardValidator | None = None,
        polling_engine: PollingEngine | None = None,
        matching_engine: MatchingEngine | None = None,
        link_verifier: ApplicationLinkVerifier | None = None,
        exporter: ExcelExporter | None = None,
    ) -> None:
        if settings is None and settings_path is not None:
            settings = load_settings(settings_path)
        self.database = database
        self.settings: dict[str, Any] = dict(settings or {})
        self.harvest_runner = harvest_runner or harvest_all
        self.board_validator = board_validator or self._build_validator()
        self.polling_engine = polling_engine or PollingEngine(
            database, settings=self.settings
        )
        self.matching_engine = matching_engine or self._build_matching_engine()
        self.link_verifier = link_verifier or self._build_link_verifier()
        self.minimum_category = self._read_minimum_category()
        self.exporter = exporter or self._build_exporter()

    # ------------------------------------------------------------------
    # Settings-derived defaults
    # ------------------------------------------------------------------

    def _user_agent(self) -> str:
        http_settings = _section(self.settings, "http")
        return str(http_settings.get("user_agent") or DEFAULT_USER_AGENT)

    def _build_validator(self) -> BoardValidator:
        validation = _section(self.settings, "validation")
        http_settings = _section(self.settings, "http")
        return BoardValidator(
            timeout=_float_option(validation, "timeout_seconds", 20.0),
            max_concurrency=_int_option(validation, "max_concurrency", 8),
            per_host_concurrency=_int_option(
                validation, "per_host_concurrency", 2
            ),
            max_retries=_int_option(validation, "max_retries", 2),
            backoff_base=_float_option(validation, "backoff_base_seconds", 1.0),
            backoff_max=_float_option(validation, "backoff_max_seconds", 30.0),
            jitter=_float_option(validation, "jitter_seconds", 0.25),
            user_agent=str(http_settings.get("user_agent") or DEFAULT_USER_AGENT),
            follow_redirects=_bool_option(
                validation, "follow_redirects", True
            ),
        )

    def _build_matching_engine(self) -> MatchingEngine:
        matching = _section(self.settings, "matching")
        return MatchingEngine(
            strong_threshold=_float_option(matching, "strong_threshold", 0.75),
            possible_threshold=_float_option(
                matching, "possible_threshold", 0.60
            ),
            weak_threshold=_float_option(matching, "weak_threshold", 0.30),
        )

    def _build_link_verifier(self) -> ApplicationLinkVerifier:
        links = _section(self.settings, "application_links")
        http_settings = _section(self.settings, "http")
        return ApplicationLinkVerifier(
            timeout=_float_option(links, "timeout_seconds", 20.0),
            max_concurrency=_int_option(http_settings, "max_connections", 8),
            per_host_concurrency=_int_option(
                http_settings, "max_connections_per_host", 2
            ),
            max_retries=_int_option(links, "max_retries", 2),
            backoff_base=_float_option(
                http_settings, "backoff_base_seconds", 1.0
            ),
            backoff_max=_float_option(
                http_settings, "backoff_max_seconds", 30.0
            ),
            jitter=_float_option(http_settings, "jitter_seconds", 0.25),
            user_agent=self._user_agent(),
            follow_redirects=_bool_option(links, "follow_redirects", True),
        )

    def _read_minimum_category(self) -> MatchCategory:
        matching = _section(self.settings, "matching")
        raw = matching.get("minimum_export_category", MatchCategory.POSSIBLE_MATCH)
        category = _coerce_category(raw)
        if category is None:
            raise ValueError(f"Unknown minimum export category: {raw!r}")
        return category

    def _build_exporter(self) -> ExcelExporter:
        export = _section(self.settings, "export")
        return ExcelExporter(
            self.database,
            minimum_category=self.minimum_category,
            output_dir=str(export.get("output_dir") or "output"),
            filename_pattern=str(
                export.get("filename_pattern") or DEFAULT_FILENAME_PATTERN
            ),
        )

    def _discovery_sources(self) -> tuple[str, ...]:
        discovery = _section(self.settings, "discovery")
        configured = discovery.get("sources")
        if isinstance(configured, Mapping):
            return tuple(
                source
                for source in ("common_crawl", "wayback", "github")
                if _bool_option(configured, source, False)
            )
        return ("common_crawl", "wayback", "github")

    # ------------------------------------------------------------------
    # Mode A: harvest
    # ------------------------------------------------------------------

    @staticmethod
    def _interleave_candidates(
        candidates: Sequence[CandidateBoard],
    ) -> list[CandidateBoard]:
        """Prioritize local seeds first, then round-robin evenly by ATS platform."""

        def _is_local_seed(candidate: CandidateBoard) -> bool:
            src = candidate.metadata.get("seed_source")
            return isinstance(src, str) and not src.startswith(
                ("http://", "https://")
            )

        local_first = [c for c in candidates if _is_local_seed(c)]
        others = [c for c in candidates if not _is_local_seed(c)]

        by_platform: dict[str, list[CandidateBoard]] = {}
        for candidate in others:
            by_platform.setdefault(candidate.ats_platform.lower(), []).append(
                candidate
            )
        interleaved: list[CandidateBoard] = []
        platform_queues = list(by_platform.values())
        index = 0
        while True:
            added = False
            for queue in platform_queues:
                if index < len(queue):
                    interleaved.append(queue[index])
                    added = True
            if not added:
                break
            index += 1
        return [*local_first, *interleaved]

    def _select_candidates_for_validation(
        self,
        valid_candidates: Sequence[CandidateBoard],
        limit: int | None,
    ) -> list[CandidateBoard]:
        """Prioritize unvalidated boards across platforms without re-spending budget."""

        if limit is None:
            return list(valid_candidates)
        if limit <= 0:
            return []

        pending_keys = {
            (board.ats_platform.lower(), board.board_identifier)
            for board in self.database.list_boards(
                status=BoardStatus.PENDING_VALIDATION
            )
        }
        unvalidated = [
            c
            for c in valid_candidates
            if (c.ats_platform.lower(), c.board_identifier) in pending_keys
        ]
        already_validated = [
            c
            for c in valid_candidates
            if (c.ats_platform.lower(), c.board_identifier) not in pending_keys
        ]

        ordered = [
            *self._interleave_candidates(unvalidated),
            *already_validated,
        ]
        return ordered[: max(0, limit)]

    def _select_pending_backlog(
        self,
        platforms: Sequence[str],
        limit: int | None,
    ) -> tuple[int, list[CandidateBoard]]:
        """Select already-persisted ``pending_validation`` rows stratified across a-z."""

        platform_set = set(platforms)
        all_pending = [
            board
            for board in self.database.list_boards_stratified(
                status=BoardStatus.PENDING_VALIDATION,
                platforms=platform_set,
            )
            if is_valid_board_identifier(board.board_identifier)
        ]
        total_pending = len(all_pending)
        if limit is not None and limit <= 0:
            return total_pending, []

        selected = all_pending[: max(0, limit)] if limit is not None else all_pending
        candidates = [
            CandidateBoard(
                ats_platform=board.ats_platform,
                board_identifier=board.board_identifier,
                candidate_url=board.board_url,
                discovery_source=board.discovery_source or "sqlite_backlog",
                source_url=board.source_url,
                source_timestamp=board.source_timestamp,
                discovered_at=board.first_discovered_at,
                metadata=dict(board.metadata),
            )
            for board in selected
        ]
        return total_pending, candidates

    def _settings_with_prefix_cursor(self) -> dict[str, Any]:
        """Inject persisted prefix-bucket cursors & Wayback resumeKeys from latest harvest."""

        runtime_settings = dict(self.settings)
        latest = self.database.get_latest_search_run("harvest")
        latest_summary = (
            latest.summary
            if latest is not None and isinstance(latest.summary, Mapping)
            else None
        )
        if latest_summary is None:
            return runtime_settings

        discovery = dict(_section(runtime_settings, "discovery"))
        prev_cursor = latest_summary.get("next_prefix_cursor")
        if isinstance(prev_cursor, Mapping):
            for source_key in ("common_crawl", "wayback"):
                cursor_val = prev_cursor.get(source_key)
                if isinstance(cursor_val, int):
                    source_cfg = dict(_section(discovery, source_key))
                    source_cfg.setdefault("prefix_cursor", cursor_val)
                    discovery[source_key] = source_cfg

        prev_resume_keys = latest_summary.get("wayback_resume_keys")
        if isinstance(prev_resume_keys, Mapping):
            wb_cfg = dict(_section(discovery, "wayback"))
            merged_resume = dict(wb_cfg.get("resume_keys") or {})
            for pat, token in prev_resume_keys.items():
                if isinstance(pat, str) and isinstance(token, str) and token:
                    merged_resume.setdefault(pat, token)
            wb_cfg["resume_keys"] = merged_resume
            discovery["wayback"] = wb_cfg

        runtime_settings["discovery"] = discovery
        return runtime_settings

    async def harvest(
        self,
        *,
        platforms: Iterable[str] | str | None = None,
        limit: int | None = None,
        validate_pending_only: bool = False,
    ) -> HarvestRunResult:
        """Harvest candidates, validate live boards, and persist a run."""

        selected_platforms = _normalize_platforms(platforms)
        started_at = utc_now()

        if "startup_jobs" in selected_platforms:
            self._ensure_startup_jobs_board()

        if validate_pending_only:
            sources: tuple[str, ...] = ("sqlite_backlog",)
            total_pending, selected_candidates = self._select_pending_backlog(
                selected_platforms, limit
            )
            validation_results = await self.board_validator.validate_candidates(
                selected_candidates
            )
            for result in validation_results:
                self._persist_validation_result(result)

            completed_at = utc_now()
            status_counts = Counter(
                result.board_status.value for result in validation_results
            )
            summary = {
                "platforms": list(selected_platforms),
                "sources": list(sources),
                "validate_pending_only": True,
                "candidates_found": total_pending,
                "candidates_persisted": 0,
                "candidates_validated": len(validation_results),
                "validation_status_counts": dict(status_counts),
                "source_candidates": {"sqlite_backlog": total_pending},
                "source_records": {"sqlite_backlog": total_pending},
                "errors": {},
            }
            run_id = self.database.record_search_run(
                SearchRun(
                    search_type="harvest",
                    discovery_source="sqlite_backlog",
                    ats_platform=",".join(selected_platforms),
                    started_at=started_at,
                    completed_at=completed_at,
                    candidate_boards_found=total_pending,
                    boards_validated=len(validation_results),
                    failed_requests=0,
                    status="completed",
                    summary=summary,
                )
            )
            return HarvestRunResult(
                run_id=run_id,
                started_at=started_at,
                completed_at=completed_at,
                platforms=selected_platforms,
                sources=sources,
                candidates_found=total_pending,
                candidates_persisted=0,
                candidates_validated=len(validation_results),
                validation_status_counts=dict(status_counts),
                source_candidates={"sqlite_backlog": total_pending},
                source_records={"sqlite_backlog": total_pending},
                errors={},
                registry_boards=self.database.count_boards(),
                registry_active_boards=self.database.count_boards(
                    status="active"
                ),
                registry_empty_boards=self.database.count_boards(
                    status="empty"
                ),
                status="completed",
            )

        sources = self._discovery_sources()

        report = await self.harvest_runner(
            platforms=selected_platforms,
            sources=sources,
            settings=self._settings_with_prefix_cursor(),
        )

        # Filter out invalid slugs and platforms outside --ats before persisting
        # or hitting live APIs, and persist every valid deduplicated candidate so
        # provenance survives even when a bounded validation sample is used.
        selected_platform_set = set(selected_platforms)
        valid_candidates = [
            candidate
            for candidate in report.candidates
            if candidate.ats_platform.lower() in selected_platform_set
            and is_valid_board_identifier(candidate.board_identifier)
        ]
        persisted: set[tuple[str, str]] = set()
        for candidate in valid_candidates:
            self.database.upsert_candidate_board(candidate)
            persisted.add(
                (candidate.ats_platform.lower(), candidate.board_identifier)
            )

        selected_candidates = self._select_candidates_for_validation(
            valid_candidates, limit
        )

        validation_results = await self.board_validator.validate_candidates(
            selected_candidates
        )
        for result in validation_results:
            self._persist_validation_result(result)

        completed_at = utc_now()
        status_counts = Counter(
            result.board_status.value for result in validation_results
        )
        status = "completed" if not report.errors else "completed_with_errors"

        prefixes_used = dict(getattr(report, "prefixes_by_source", {}) or {})
        next_prefix_cursor = dict(getattr(report, "next_prefix_cursor", {}) or {})
        wayback_resume_keys = dict(getattr(report, "wayback_resume_keys", {}) or {})

        summary = {
            "platforms": list(selected_platforms),
            "sources": list(sources),
            "candidates_found": report.candidate_count,
            "candidates_persisted": len(persisted),
            "candidates_validated": len(validation_results),
            "validation_status_counts": dict(status_counts),
            "source_candidates": report.candidates_by_source,
            "source_records": report.records_by_source,
            "prefixes_used": prefixes_used,
            "next_prefix_cursor": next_prefix_cursor,
            "wayback_resume_keys": wayback_resume_keys,
            "errors": report.errors,
        }
        run_id = self.database.record_search_run(
            SearchRun(
                search_type="harvest",
                discovery_source="+".join(report.candidates_by_source) or None,
                ats_platform=",".join(selected_platforms),
                started_at=report.started_at,
                completed_at=completed_at,
                candidate_boards_found=report.candidate_count,
                boards_validated=len(validation_results),
                failed_requests=len(report.errors),
                status=status,
                summary=summary,
                error_summary="; ".join(
                    f"{source}: {error}"
                    for source, error in report.errors.items()
                )
                or None,
            )
        )

        return HarvestRunResult(
            run_id=run_id,
            started_at=report.started_at,
            completed_at=completed_at,
            platforms=selected_platforms,
            sources=sources,
            candidates_found=report.candidate_count,
            candidates_persisted=len(persisted),
            candidates_validated=len(validation_results),
            validation_status_counts=dict(status_counts),
            source_candidates=report.candidates_by_source,
            source_records=report.records_by_source,
            errors=report.errors,
            registry_boards=self.database.count_boards(),
            registry_active_boards=self.database.count_boards(
                status="active"
            ),
            registry_empty_boards=self.database.count_boards(status="empty"),
            status=status,
            prefixes_used=prefixes_used,
            next_prefix_cursor=next_prefix_cursor,
        )

    def _ensure_startup_jobs_board(self) -> None:
        """Register the virtual ``startup_jobs`` engineering feed board if absent."""

        existing = self.database.list_boards(ats_platform="startup_jobs", limit=1)
        if existing:
            return
        self.database.upsert_candidate_board(
            CandidateBoard(
                ats_platform="startup_jobs",
                board_identifier="engineering",
                candidate_url="https://startup.jobs/feeds/jobs?role=engineering",
                discovery_source="direct_feed",
            )
        )

    def _persist_validation_result(
        self, result: BoardValidationResult
    ) -> None:
        board_id = self.database.upsert_candidate_board(result.candidate)
        metadata = dict(result.candidate.metadata)
        metadata.update(result.metadata)
        if result.http_status is not None:
            metadata["http_status"] = result.http_status
        if result.job_count is not None:
            metadata["job_count"] = result.job_count
        if result.error:
            metadata["error"] = result.error
        metadata["validation_status"] = result.board_status.value
        self.database.update_board_validation(
            board_id,
            result.board_status,
            company_name=result.company_name,
            metadata=metadata,
            validated_at=result.validated_at,
        )
        if result.candidate.ats_platform.lower() == "smartrecruiters" and metadata.get(
            "canonical_board_identifier"
        ):
            self.database.merge_case_duplicate_boards()

    # ------------------------------------------------------------------
    # Mode C: poll
    # ------------------------------------------------------------------

    async def poll(
        self,
        *,
        platforms: Iterable[str] | str | None = None,
        limit: int | None = None,
        force: bool = False,
        tier: str = "all",
    ) -> PollRunResult:
        """Poll due boards (or all pollable boards when ``force`` is set)."""

        normalized_tier = (tier or "all").strip().lower()
        if normalized_tier not in {"all", "target"}:
            raise ValueError(
                f"Unsupported poll tier {tier!r}. Expected 'target' or 'all'."
            )

        selected_platforms = _normalize_platforms(platforms)
        started_at = utc_now()

        if "startup_jobs" in selected_platforms:
            self._ensure_startup_jobs_board()

        if force:
            candidates = self.database.list_boards(
                status=POLLABLE_BOARD_STATUSES
            )
        else:
            candidates = self.database.select_boards_due_for_polling(
                now=started_at
            )

        platform_set = set(selected_platforms)
        candidates = [
            board
            for board in candidates
            if board.ats_platform.lower() in platform_set
        ]

        if normalized_tier == "target":
            candidates = [
                board
                for board in candidates
                if board.metadata.get("poll_tier") in {"target_region", None}
            ]

        max_boards = max(
            1, int(getattr(self.polling_engine, "max_boards_per_run", 500))
        )
        cap = max_boards if limit is None else min(max(0, limit), max_boards)
        selected_boards = candidates[:cap] if cap else []

        report = await self.polling_engine.poll_boards(selected_boards)
        status = (
            "completed" if report.boards_failed == 0 else "completed_with_errors"
        )
        return PollRunResult(
            report=report,
            selected_boards=len(selected_boards),
            platforms=selected_platforms,
            force=force,
            status=status,
            tier=normalized_tier,
        )

    # ------------------------------------------------------------------
    # Mode B/C: search, verify, export
    # ------------------------------------------------------------------

    async def search(
        self,
        profile: SearchProfile | UserProfileConfig,
        *,
        platforms: Iterable[str] | str | None = None,
        verify_links: bool = True,
        poll_due: bool = False,
        output_path: str | Path | None = None,
        limit: int | None = None,
        track: str | None = None,
        include_pending_boards: bool = False,
        llm_judge: bool | None = None,
        llm_model: str | None = None,
        only_new: bool = False,
        since_days: int | None = None,
        ignored_urls_file: str | Path | None = None,
    ) -> SearchRunResult:
        """Match registered jobs, verify links, persist, and export Excel."""

        selected_platforms = _normalize_platforms(platforms)
        started_at = utc_now()

        if isinstance(profile, UserProfileConfig):
            track_profiles = build_search_profiles(profile, track=track)
            all_profile_skills = tuple(
                dict.fromkeys(
                    [
                        *profile.all_shared_skills,
                        *(s for _, tp in track_profiles for s in tp.skills),
                    ]
                )
            )
            multi_track_mode = True
        else:
            track_profiles = [(profile.track_name or profile.role, profile)]
            all_profile_skills = tuple(profile.skills)
            multi_track_mode = False

        poll_result: PollRunResult | None = None
        if poll_due:
            poll_result = await self.poll(platforms=selected_platforms)

        board_map = self._select_boards(selected_platforms)
        jobs = [
            job
            for job in self.database.list_jobs(include_raw_data=False)
            if job.company_board_id in board_map
        ]
        if limit is not None:
            jobs = jobs[: max(0, limit)]

        ignored_path = ignored_urls_file or (
            profile.ignored_urls_file if isinstance(profile, UserProfileConfig) else None
        )
        ignored_urls = load_ignored_urls(ignored_path)

        match_counts: Counter[str] = Counter(
            {category.value: 0 for category in MatchCategory}
        )
        minimum_rank = _CATEGORY_RANK[self.minimum_category]
        matches: list[tuple[NormalizedJob, MatchResult]] = []
        match_updates: list[tuple[int, MatchResult]] = []
        enrichment_updates: list[tuple[int, str | None, list[str] | None]] = []
        matched_by_track: Counter[str] = Counter()

        multi_track_results = (
            self.matching_engine.match_jobs_tracks(jobs, track_profiles)
            if multi_track_mode
            else None
        )

        prelim_results: list[tuple[NormalizedJob, MatchResult, str]] = []
        for index, job in enumerate(jobs):
            is_ignored = False
            if ignored_urls:
                job_urls = {
                    normalize_ignored_url(url)
                    for url in (
                        job.job_posting_url,
                        job.application_url,
                        job.final_application_url,
                    )
                }
                if job_urls & ignored_urls:
                    is_ignored = True

            if is_ignored:
                track_label = (
                    profile.track_name or profile.role
                    if not multi_track_mode
                    else "Ignored"
                )
                result = MatchResult(
                    category=MatchCategory.NOT_RELEVANT,
                    score=0.0,
                    reason="Not relevant: URL is listed in ignored_urls_file",
                )
            elif multi_track_results is not None:
                best_key, best_track_profile, best_result = multi_track_results[index]
                track_label = best_track_profile.track_name or best_key
                result = best_result.model_copy(
                    update={"reason": f"[Track: {track_label}] {best_result.reason}"}
                )
            else:
                track_label = profile.track_name or profile.role
                result = self.matching_engine.match(job, profile)
                if profile.track_name:
                    result = result.model_copy(
                        update={"reason": f"[Track: {profile.track_name}] {result.reason}"}
                    )
            prelim_results.append((job, result, track_label))

        raw_data_by_id: dict[int, dict[str, Any] | None] = {}
        judge_report: LLMJudgeReport | None = None
        judge_settings = LLMJudgeSettings.from_settings(
            self.settings,
            enabled_override=llm_judge,
            model_override=llm_model,
        )

        # Load raw_data only for relevant + high-potential rescue candidates so
        # structured compensation currency traps (e.g. GBP-only Remote) are caught
        # deterministically even with --no-llm-judge, and passed to Stage 2.5.
        rescue_floor = judge_settings.rescue_min_score
        primary_candidates = [
            (job, res)
            for job, res, _ in prelim_results
            if job.id is not None
            and res.category in (MatchCategory.STRONG_MATCH, MatchCategory.POSSIBLE_MATCH)
        ]
        rescue_candidates = [
            (job, res)
            for job, res, _ in prelim_results
            if job.id is not None
            and res.category is MatchCategory.WEAK_MATCH
            and (res.score or 0.0) >= rescue_floor
        ]
        primary_candidates.sort(key=lambda item: item[1].score or 0.0, reverse=True)
        rescue_candidates.sort(key=lambda item: item[1].score or 0.0, reverse=True)
        candidate_cap = max(judge_settings.max_candidates, 300)
        combined_candidates = [*primary_candidates, *rescue_candidates][:candidate_cap]
        candidate_ids = [job.id for job, _ in combined_candidates if job.id is not None]
        if candidate_ids:
            raw_data_by_id = self.database.get_jobs_raw_data(candidate_ids)

            profile_loc_groups = set().union(
                *(_location_groups(" ".join(tp.locations)) for _, tp in track_profiles)
            )
            profile_targets_india = bool(
                profile_loc_groups & ({"india", "apac"} | INDIA_CITY_GROUPS)
            )
            if profile_targets_india:
                foreign_rejected_ids: set[int] = set()
                for job, _ in combined_candidates:
                    if job.id is None:
                        continue
                    region = detect_foreign_currency_region(
                        job, raw_data_by_id.get(job.id)
                    )
                    if region is not None and region not in profile_loc_groups:
                        foreign_rejected_ids.add(job.id)
                if foreign_rejected_ids:
                    prelim_results = [
                        (
                            job,
                            MatchResult(
                                category=MatchCategory.NOT_RELEVANT,
                                score=0.0,
                                reason=(
                                    "Not relevant: foreign-currency compensation without "
                                    "India or Global eligibility"
                                ),
                                matched_skills=res.matched_skills,
                                missing_skills=res.missing_skills,
                            )
                            if job.id in foreign_rejected_ids
                            else res,
                            track_label,
                        )
                        for job, res, track_label in prelim_results
                    ]
                    combined_candidates = [
                        (job, res)
                        for job, res in combined_candidates
                        if job.id not in foreign_rejected_ids
                    ]

        if judge_settings.enabled and judge_settings.max_candidates > 0 and combined_candidates:
            shortlist_candidates = combined_candidates[: judge_settings.max_candidates]
            matches_by_id = {
                job.id: res
                for job, res, _ in prelim_results
                if job.id is not None
            }
            board_names = {
                bid: (b.company_name or b.board_identifier)
                for bid, b in board_map.items()
            }
            judge_report = await OllamaJudge(judge_settings).evaluate_shortlist(
                [job for job, _ in shortlist_candidates],
                matches_by_id,
                target=profile,
                raw_data_by_job_id=raw_data_by_id,
                company_names_by_board_id=board_names,
            )
            if judge_report.cache_updates:
                self.database.update_job_raw_metadata_batch(
                    CACHE_RAW_DATA_KEY, judge_report.cache_updates
                )
                for jid, verdict_payload in judge_report.cache_updates.items():
                    existing_raw = dict(raw_data_by_id.get(jid) or {})
                    existing_raw[CACHE_RAW_DATA_KEY] = verdict_payload
                    raw_data_by_id[jid] = existing_raw
            prelim_results = [
                (
                    job,
                    matches_by_id.get(job.id, res) if job.id is not None else res,
                    track_label,
                )
                for job, res, track_label in prelim_results
            ]

        for job, result, track_label in prelim_results:
            if result.category is not MatchCategory.NOT_RELEVANT:
                new_summary: str | None = None
                new_skills: list[str] | None = None
                if not (job.summary or "").strip():
                    extracted_summary = extract_job_summary(
                        job.description, title=job.job_title
                    )
                    if extracted_summary:
                        job.summary = extracted_summary
                        new_summary = extracted_summary
                if not job.skills:
                    extracted_skills = extract_job_skills(
                        job.job_title,
                        job.description,
                        extra_skills=all_profile_skills,
                    )
                    if extracted_skills:
                        job.skills = extracted_skills
                        new_skills = extracted_skills
                if (new_summary is not None or new_skills is not None) and job.id is not None:
                    enrichment_updates.append((job.id, new_summary, new_skills))

            if _CATEGORY_RANK[result.category] >= minimum_rank:
                matched_by_track[track_label] += 1

            prev_category = _coerce_category(job.match_category)
            changed = (
                job.match_score != result.score
                or prev_category is not result.category
                or job.match_reason != result.reason
            )
            if job.id is not None and changed:
                match_updates.append((job.id, result))
            job.match_score = result.score
            job.match_category = result.category
            job.match_reason = result.reason
            match_counts[result.category.value] += 1
            matches.append((job, result))

        if match_updates:
            self.database.update_job_matches_batch(match_updates)
        if enrichment_updates:
            self.database.update_job_enrichments_batch(enrichment_updates)

        cutoff: datetime | None = None
        if since_days is not None or only_new:
            window = since_days if since_days is not None else 7
            cutoff = started_at - timedelta(days=max(0, window))

        relevant: list[tuple[NormalizedJob, MatchResult]] = []
        for job, result in matches:
            if _CATEGORY_RANK[result.category] < minimum_rank:
                continue
            if cutoff is not None:
                ref_dt = job.first_discovered_at or job.date_posted
                if ref_dt is None:
                    continue
                if ref_dt.tzinfo is None:
                    ref_dt = ref_dt.replace(tzinfo=started_at.tzinfo)
                if ref_dt < cutoff:
                    continue
            relevant.append((job, result))

        link_pairs: list[tuple[NormalizedJob, ApplicationLinkCheck]] = []
        if verify_links and relevant:
            link_pairs = await self._verify_jobs(
                [job for job, _ in relevant], board_map
            )

        link_status_counts: Counter[str] = Counter()
        if verify_links:
            checked_ids = {id(job) for job, _ in link_pairs}
            for job, check in link_pairs:
                link_status_counts[check.application_status.value] += 1
            for job, _ in relevant:
                if id(job) not in checked_ids:
                    link_status_counts[job.application_status.value] += 1
        else:
            for job, _ in relevant:
                link_status_counts[job.application_status.value] += 1

        unresolved_links = link_status_counts.get(
            ApplicationLinkStatus.UNRESOLVED.value, 0
        )
        if verify_links:
            checked_failed = sum(
                1
                for _, check in link_pairs
                if check.application_status in _FAILED_LINK_STATUSES
            )
        else:
            checked_failed = 0

        completed_at = utc_now()
        output = self.exporter.resolve_output_path(
            output_path, profile=profile
        )
        failed_requests = checked_failed + (
            poll_result.report.boards_failed if poll_result else 0
        )
        status = (
            "completed" if failed_requests == 0 else "completed_with_errors"
        )

        profile_dump = profile.model_dump(mode="json")
        summary = {
            "profile": profile_dump,
            "platforms": list(selected_platforms),
            "boards_considered": len(board_map),
            "jobs_considered": len(jobs),
            "match_counts": dict(match_counts),
            "relevant_jobs_found": len(relevant),
            "matched_by_track": dict(matched_by_track),
            "minimum_export_category": self.minimum_category.value,
            "application_links_checked": len(link_pairs) if verify_links else 0,
            "application_link_status_counts": dict(link_status_counts),
            "unresolved_links": unresolved_links,
            "failed_requests": failed_requests,
            "output_path": str(output),
            "poll": poll_result.to_dict() if poll_result else None,
            "llm_judge": judge_report.to_dict() if judge_report else None,
        }

        run_profile_record: SearchProfile | dict[str, Any] = (
            profile if isinstance(profile, SearchProfile) else profile_dump
        )
        run_id = self.database.record_search_run(
            SearchRun(
                search_type="search",
                search_profile=run_profile_record,
                discovery_source=(
                    "sqlite_registry" if poll_result is None else "poll+sqlite"
                ),
                ats_platform=",".join(selected_platforms),
                started_at=started_at,
                completed_at=completed_at,
                candidate_boards_found=0,
                boards_validated=0,
                boards_polled=(
                    poll_result.report.boards_polled if poll_result else 0
                ),
                jobs_retrieved=len(jobs),
                new_jobs_found=(
                    poll_result.report.new_jobs if poll_result else 0
                ),
                relevant_jobs_found=len(relevant),
                application_links_verified=len(link_pairs) if verify_links else 0,
                unresolved_links=unresolved_links,
                failed_requests=failed_requests,
                status=status,
                summary=summary,
            )
        )

        export_kwargs: dict[str, Any] = {}
        if isinstance(self.exporter, ExcelExporter):
            export_kwargs["include_pending_boards"] = include_pending_boards
            if only_new:
                export_kwargs["only_new"] = True
            if since_days is not None:
                export_kwargs["since_days"] = since_days
            if ignored_urls:
                export_kwargs["ignored_urls"] = ignored_urls
            if raw_data_by_id:
                export_kwargs["_raw_data_by_id"] = raw_data_by_id
            if limit is None:
                export_kwargs["_board_map"] = board_map
                if not verify_links:
                    export_kwargs["_jobs"] = jobs

        written = self.exporter.export(
            profile=profile,
            output_path=output,
            platforms=selected_platforms,
            **export_kwargs,
        )
        completed_at = utc_now()

        return SearchRunResult(
            run_id=run_id,
            started_at=started_at,
            completed_at=completed_at,
            profile=profile,
            platforms=selected_platforms,
            boards_considered=len(board_map),
            jobs_considered=len(jobs),
            match_counts=dict(match_counts),
            relevant_jobs=len(relevant),
            minimum_export_category=self.minimum_category.value,
            application_links_checked=len(link_pairs) if verify_links else 0,
            application_link_status_counts=dict(link_status_counts),
            unresolved_links=unresolved_links,
            failed_requests=failed_requests,
            output_path=str(written),
            status=status,
            poll_report=poll_result.to_dict() if poll_result else None,
            matched_by_track=dict(matched_by_track),
            llm_judge=judge_report.to_dict() if judge_report else None,
        )

    def _select_boards(
        self, platforms: Sequence[str]
    ) -> dict[int, Any]:
        platform_set = set(platforms)
        return {
            board.id: board
            for board in self.database.list_boards()
            if board.id is not None
            and board.ats_platform.lower() in platform_set
        }

    async def _verify_jobs(
        self,
        jobs: Sequence[NormalizedJob],
        board_map: Mapping[int, Any],
    ) -> list[tuple[NormalizedJob, ApplicationLinkCheck]]:
        """Verify jobs in platform groups while isolating group failures."""

        raw_data_by_id = self.database.get_jobs_raw_data(
            job.id for job in jobs if job.id is not None and job.raw_data is None
        )
        groups: dict[str | None, list[NormalizedJob]] = defaultdict(list)
        for job in jobs:
            board = board_map.get(job.company_board_id)
            platform = board.ats_platform.lower() if board is not None else None
            groups[platform].append(job)

        async def verify_group(
            platform: str | None, group: list[NormalizedJob]
        ) -> list[ApplicationLinkCheck]:
            try:
                return await self.link_verifier.verify_jobs(
                    group,
                    ats_platform=platform,
                    raw_jobs=[
                        job.raw_data
                        if job.raw_data is not None
                        else raw_data_by_id.get(job.id)
                        for job in group
                    ],
                )
            except Exception as exc:  # noqa: BLE001 - one group cannot abort search
                now = utc_now()
                return [
                    ApplicationLinkCheck(
                        job_posting_url=job.job_posting_url,
                        application_url=job.application_url,
                        application_status=ApplicationLinkStatus.INCONCLUSIVE,
                        verification_status="inconclusive",
                        verification_method="httpx",
                        verified_at=now,
                        notes=f"{type(exc).__name__}: {exc}",
                    )
                    for job in group
                ]

        group_items = list(groups.items())
        outcomes = await asyncio.gather(
            *(verify_group(platform, group) for platform, group in group_items)
        )

        pairs: list[tuple[NormalizedJob, ApplicationLinkCheck]] = []
        for (_, group), checks in zip(group_items, outcomes):
            for job, check in zip(group, checks):
                if job.id is not None:
                    self.database.update_job_application_check(job.id, check)
                pairs.append((job, check))
        return pairs


__all__ = [
    "HarvestRunResult",
    "Orchestrator",
    "PollRunResult",
    "SearchRunResult",
]
