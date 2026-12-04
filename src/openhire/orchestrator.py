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
from datetime import datetime
from pathlib import Path
from typing import Any, Awaitable, Callable, Iterable, Mapping, Sequence

from .application_links import ApplicationLinkVerifier
from .board_validator import BoardValidationResult, BoardValidator
from .database import POLLABLE_BOARD_STATUSES, Database
from .discovery import SUPPORTED_PLATFORMS, is_valid_board_identifier
from .excel_exporter import DEFAULT_FILENAME_PATTERN, ExcelExporter
from .harvesting import HarvestReport, harvest_all, load_settings
from .matching import MatchingEngine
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
        return tuple(SUPPORTED_PLATFORMS)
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
            f"V1 supports {', '.join(SUPPORTED_PLATFORMS)}."
        )
    return selected or tuple(SUPPORTED_PLATFORMS)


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
    profile: SearchProfile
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

    @property
    def duration_seconds(self) -> float:
        return max(0.0, (self.completed_at - self.started_at).total_seconds())

    def to_dict(self) -> dict[str, Any]:
        return {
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

        def _is_local_seed(candidate: CandidateBoard) -> bool:
            src = candidate.metadata.get("seed_source")
            return isinstance(src, str) and not src.startswith(
                ("http://", "https://")
            )

        local_first = [c for c in unvalidated if _is_local_seed(c)]
        other_unvalidated = [c for c in unvalidated if not _is_local_seed(c)]

        # Round-robin across platforms so a bounded --limit validates Lever,
        # Greenhouse, and Ashby evenly rather than exhausting on one platform.
        by_platform: dict[str, list[CandidateBoard]] = {}
        for candidate in other_unvalidated:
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

        ordered = [*local_first, *interleaved, *already_validated]
        return ordered[: max(0, limit)]

    def _settings_with_prefix_cursor(self) -> dict[str, Any]:
        """Inject persisted prefix-bucket cursors from the latest harvest run."""

        runtime_settings = dict(self.settings)
        latest = self.database.get_latest_search_run("harvest")
        prev_cursor = (
            latest.summary.get("next_prefix_cursor")
            if latest is not None and isinstance(latest.summary, Mapping)
            else None
        )
        if not isinstance(prev_cursor, Mapping):
            return runtime_settings

        discovery = dict(_section(runtime_settings, "discovery"))
        for source_key in ("common_crawl", "wayback"):
            cursor_val = prev_cursor.get(source_key)
            if isinstance(cursor_val, int):
                source_cfg = dict(_section(discovery, source_key))
                source_cfg.setdefault("prefix_cursor", cursor_val)
                discovery[source_key] = source_cfg
        runtime_settings["discovery"] = discovery
        return runtime_settings

    async def harvest(
        self,
        *,
        platforms: Iterable[str] | str | None = None,
        limit: int | None = None,
    ) -> HarvestRunResult:
        """Harvest candidates, validate live boards, and persist a run."""

        selected_platforms = _normalize_platforms(platforms)
        sources = self._discovery_sources()
        started_at = utc_now()

        report = await self.harvest_runner(
            platforms=selected_platforms,
            sources=sources,
            settings=self._settings_with_prefix_cursor(),
        )

        # Filter out invalid slugs before persisting or hitting live APIs, and
        # persist every valid deduplicated candidate so provenance survives even
        # when a bounded validation sample is used.
        valid_candidates = [
            candidate
            for candidate in report.candidates
            if is_valid_board_identifier(candidate.board_identifier)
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

    # ------------------------------------------------------------------
    # Mode C: poll
    # ------------------------------------------------------------------

    async def poll(
        self,
        *,
        platforms: Iterable[str] | str | None = None,
        limit: int | None = None,
        force: bool = False,
    ) -> PollRunResult:
        """Poll due boards (or all pollable boards when ``force`` is set)."""

        selected_platforms = _normalize_platforms(platforms)
        started_at = utc_now()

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
        )

    # ------------------------------------------------------------------
    # Mode B/C: search, verify, export
    # ------------------------------------------------------------------

    async def search(
        self,
        profile: SearchProfile,
        *,
        platforms: Iterable[str] | str | None = None,
        verify_links: bool = True,
        poll_due: bool = False,
        output_path: str | Path | None = None,
        limit: int | None = None,
    ) -> SearchRunResult:
        """Match registered jobs, verify links, persist, and export Excel."""

        selected_platforms = _normalize_platforms(platforms)
        started_at = utc_now()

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

        match_counts: Counter[str] = Counter(
            {category.value: 0 for category in MatchCategory}
        )
        matches: list[tuple[NormalizedJob, MatchResult]] = []
        match_updates: list[tuple[int, MatchResult]] = []
        for job in jobs:
            result = self.matching_engine.match(job, profile)
            if job.id is not None:
                match_updates.append((job.id, result))
            job.match_score = result.score
            job.match_category = result.category
            job.match_reason = result.reason
            match_counts[result.category.value] += 1
            matches.append((job, result))
        if match_updates:
            self.database.update_job_matches_batch(match_updates)

        minimum_rank = _CATEGORY_RANK[self.minimum_category]
        relevant = [
            (job, result)
            for job, result in matches
            if _CATEGORY_RANK[result.category] >= minimum_rank
        ]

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

        summary = {
            "profile": profile.model_dump(mode="json"),
            "platforms": list(selected_platforms),
            "boards_considered": len(board_map),
            "jobs_considered": len(jobs),
            "match_counts": dict(match_counts),
            "relevant_jobs_found": len(relevant),
            "minimum_export_category": self.minimum_category.value,
            "application_links_checked": len(link_pairs) if verify_links else 0,
            "application_link_status_counts": dict(link_status_counts),
            "unresolved_links": unresolved_links,
            "failed_requests": failed_requests,
            "output_path": str(output),
            "poll": poll_result.to_dict() if poll_result else None,
        }

        run_id = self.database.record_search_run(
            SearchRun(
                search_type="search",
                search_profile=profile,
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
        if isinstance(self.exporter, ExcelExporter) and limit is None:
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
