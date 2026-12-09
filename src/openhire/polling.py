"""Recurring ATS polling and incremental job detection.

The engine operates on the persistent board registry, not on freshly harvested
candidates. It retrieves each board's public job inventory through the matching
V1 adapter, upserts normalized jobs without creating duplicates, preserves
``first_discovered_at``, records ``last_seen_at``, and tracks jobs that disappear
from an inventory without immediately closing them.

This module implements masterplan Sections 6.5, 7.1-7.5 and prototypes 17.4-17.5.
"""

from __future__ import annotations

import asyncio
import random
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Iterable, Mapping

import httpx

from .ats import ADAPTER_CLASSES, BaseATSAdapter
from .database import Database
from .matching import _evaluate_location
from .models import (
    BoardStatus,
    CompanyBoard,
    NormalizedJob,
    SearchProfile,
    SearchRun,
    utc_now,
)

UTC = timezone.utc

DEFAULT_USER_AGENT = "OpenHireDiscovery/0.1 (+https://github.com/openhire-discovery)"
DEFAULT_PRIORITY_REGIONS: tuple[str, ...] = (
    "India",
    "Bengaluru",
    "Bangalore",
    "Hyderabad",
    "Pune",
    "Chennai",
    "Gurugram",
    "Gurgaon",
    "Noida",
    "Mumbai",
    "Kolkata",
    "APAC",
    "Remote India",
    "Remote Global",
)


def _float_option(
    explicit: float | None, source: Mapping[str, Any], key: str, default: float
) -> float:
    if explicit is not None:
        return float(explicit)
    value = source.get(key, default)
    try:
        return float(value)
    except (TypeError, ValueError):
        return float(default)


def _int_option(
    explicit: int | None, source: Mapping[str, Any], key: str, default: int
) -> int:
    if explicit is not None:
        return int(explicit)
    value = source.get(key, default)
    try:
        return int(value)
    except (TypeError, ValueError):
        return int(default)


@dataclass
class BoardPollResult:
    """Outcome of polling one company board."""

    board_id: int
    ats_platform: str
    board_identifier: str
    board_status: BoardStatus
    http_status: int | None = None
    jobs_retrieved: int = 0
    new_jobs: int = 0
    updated_jobs: int = 0
    unchanged_jobs: int = 0
    unobserved_jobs: int = 0
    error: str | None = None
    started_at: datetime | None = None
    completed_at: datetime | None = None
    next_poll_at: datetime | None = None
    poll_tier: str | None = None

    @property
    def succeeded(self) -> bool:
        return self.error is None

    def to_dict(self) -> dict[str, Any]:
        payload = {
            "board_id": self.board_id,
            "ats_platform": self.ats_platform,
            "board_identifier": self.board_identifier,
            "board_status": self.board_status.value,
            "http_status": self.http_status,
            "jobs_retrieved": self.jobs_retrieved,
            "new_jobs": self.new_jobs,
            "updated_jobs": self.updated_jobs,
            "unchanged_jobs": self.unchanged_jobs,
            "unobserved_jobs": self.unobserved_jobs,
            "error": self.error,
            "started_at": self.started_at.isoformat()
            if self.started_at is not None
            else None,
            "completed_at": self.completed_at.isoformat()
            if self.completed_at is not None
            else None,
            "next_poll_at": self.next_poll_at.isoformat()
            if self.next_poll_at is not None
            else None,
        }
        if self.poll_tier is not None:
            payload["poll_tier"] = self.poll_tier
        return payload


@dataclass
class PollRunReport:
    """Aggregate outcome of one polling run, persisted as a ``search_runs`` row."""

    started_at: datetime
    completed_at: datetime
    results: list[BoardPollResult] = field(default_factory=list)
    search_run_id: int | None = None

    @property
    def boards_polled(self) -> int:
        return len(self.results)

    @property
    def boards_succeeded(self) -> int:
        return sum(1 for result in self.results if result.succeeded)

    @property
    def boards_failed(self) -> int:
        return self.boards_polled - self.boards_succeeded

    @property
    def jobs_retrieved(self) -> int:
        return sum(result.jobs_retrieved for result in self.results)

    @property
    def new_jobs(self) -> int:
        return sum(result.new_jobs for result in self.results)

    @property
    def updated_jobs(self) -> int:
        return sum(result.updated_jobs for result in self.results)

    @property
    def unchanged_jobs(self) -> int:
        return sum(result.unchanged_jobs for result in self.results)

    @property
    def unobserved_jobs(self) -> int:
        return sum(result.unobserved_jobs for result in self.results)

    @property
    def tier_counts(self) -> dict[str, int]:
        counts = Counter(
            result.poll_tier
            for result in self.results
            if result.poll_tier is not None
        )
        return dict(counts)

    def to_dict(self) -> dict[str, Any]:
        payload = {
            "started_at": self.started_at.isoformat(),
            "completed_at": self.completed_at.isoformat(),
            "search_run_id": self.search_run_id,
            "boards_polled": self.boards_polled,
            "boards_succeeded": self.boards_succeeded,
            "boards_failed": self.boards_failed,
            "jobs_retrieved": self.jobs_retrieved,
            "new_jobs": self.new_jobs,
            "updated_jobs": self.updated_jobs,
            "unchanged_jobs": self.unchanged_jobs,
            "unobserved_jobs": self.unobserved_jobs,
            "results": [result.to_dict() for result in self.results],
        }
        if self.tier_counts:
            payload["tier_counts"] = self.tier_counts
        return payload


class PollingEngine:
    """Poll registered boards and maintain incremental job state."""

    def __init__(
        self,
        database: Database,
        *,
        adapters: Mapping[str, BaseATSAdapter] | None = None,
        settings: Mapping[str, Any] | None = None,
        timeout: float | None = None,
        max_concurrency: int | None = None,
        per_host_concurrency: int | None = None,
        max_retries: int | None = None,
        backoff_base: float | None = None,
        backoff_max: float | None = None,
        jitter: float | None = None,
        user_agent: str | None = None,
        follow_redirects: bool | None = None,
        max_boards_per_run: int | None = None,
        active_interval_hours: float | None = None,
        normal_interval_hours: float | None = None,
        non_priority_interval_hours: float | None = None,
        empty_interval_hours: float | None = None,
        failure_backoff_base_hours: float | None = None,
        failure_backoff_max_hours: float | None = None,
        failure_jitter_hours: float = 0.0,
        priority_regions: Iterable[str] | None = None,
    ) -> None:
        self.database = database
        self.settings: dict[str, Any] = dict(settings or {})
        http_settings = self.settings.get("http", {})
        polling_settings = self.settings.get("polling", {})
        if not isinstance(http_settings, Mapping):
            http_settings = {}
        if not isinstance(polling_settings, Mapping):
            polling_settings = {}

        self.timeout = _float_option(
            timeout, http_settings, "timeout_seconds", 20.0
        )
        self.max_concurrency = max(
            1,
            _int_option(max_concurrency, http_settings, "max_connections", 8),
        )
        self.per_host_concurrency = max(
            1,
            _int_option(
                per_host_concurrency,
                polling_settings,
                "per_host_concurrency",
                _int_option(None, http_settings, "max_connections_per_host", 2),
            ),
        )
        self.max_retries = max(
            0, _int_option(max_retries, http_settings, "max_retries", 2)
        )
        self.backoff_base = max(
            0.0,
            _float_option(
                backoff_base, http_settings, "backoff_base_seconds", 1.0
            ),
        )
        self.backoff_max = max(
            0.0,
            _float_option(backoff_max, http_settings, "backoff_max_seconds", 30.0),
        )
        self.jitter = max(
            0.0, _float_option(jitter, http_settings, "jitter_seconds", 0.25)
        )
        self.user_agent = (
            user_agent
            or str(http_settings.get("user_agent") or DEFAULT_USER_AGENT)
        )
        self.follow_redirects = (
            bool(http_settings.get("follow_redirects", True))
            if follow_redirects is None
            else bool(follow_redirects)
        )

        self.max_boards_per_run = max(
            1,
            _int_option(
                max_boards_per_run,
                polling_settings,
                "max_boards_per_run",
                500,
            ),
        )
        self.active_interval_hours = _float_option(
            active_interval_hours,
            polling_settings,
            "active_interval_hours",
            12.0,
        )
        self.normal_interval_hours = _float_option(
            normal_interval_hours,
            polling_settings,
            "normal_interval_hours",
            24.0,
        )
        self.non_priority_interval_hours = _float_option(
            non_priority_interval_hours,
            polling_settings,
            "non_priority_interval_hours",
            168.0,
        )
        self.empty_interval_hours = _float_option(
            empty_interval_hours,
            polling_settings,
            "empty_interval_hours",
            60.0,
        )
        configured_regions = (
            list(priority_regions)
            if priority_regions is not None
            else polling_settings.get("priority_regions")
        )
        if isinstance(configured_regions, list) and configured_regions:
            self.priority_regions = tuple(
                str(region).strip()
                for region in configured_regions
                if isinstance(region, str) and region.strip()
            )
        else:
            self.priority_regions = DEFAULT_PRIORITY_REGIONS
        self._priority_profile = SearchProfile(
            role="priority_region",
            locations=list(self.priority_regions),
        )
        self.failure_backoff_base_hours = _float_option(
            failure_backoff_base_hours,
            polling_settings,
            "failure_backoff_base_hours",
            6.0,
        )
        self.failure_backoff_max_hours = _float_option(
            failure_backoff_max_hours,
            polling_settings,
            "failure_backoff_max_hours",
            168.0,
        )
        self.failure_jitter_hours = max(0.0, failure_jitter_hours)

        if adapters is None:
            self.adapters: dict[str, BaseATSAdapter] = {
                platform: adapter_class(
                    timeout=self.timeout,
                    max_retries=self.max_retries,
                    backoff_base=self.backoff_base,
                    backoff_max=self.backoff_max,
                    jitter=self.jitter,
                    user_agent=self.user_agent,
                    follow_redirects=self.follow_redirects,
                    priority_regions=self.priority_regions,
                )
                for platform, adapter_class in ADAPTER_CLASSES.items()
            }
        else:
            self.adapters = {
                platform.lower(): adapter
                for platform, adapter in adapters.items()
            }

    # ------------------------------------------------------------------
    # Public polling entry points
    # ------------------------------------------------------------------

    async def poll_due_boards(
        self,
        *,
        now: datetime | None = None,
        limit: int | None = None,
        client: httpx.AsyncClient | None = None,
    ) -> PollRunReport:
        """Select boards due for polling from the registry and poll them."""

        effective_limit = (
            self.max_boards_per_run if limit is None else limit
        )
        effective_limit = max(0, min(effective_limit, self.max_boards_per_run))
        boards = self.database.select_boards_due_for_polling(
            now=now,
            limit=effective_limit,
        )
        return await self.poll_boards(boards, now=now, client=client)

    async def poll_board(
        self,
        board: CompanyBoard,
        *,
        now: datetime | None = None,
        client: httpx.AsyncClient | None = None,
    ) -> BoardPollResult:
        """Poll a single board and record the run in ``search_runs``."""

        report = await self.poll_boards([board], now=now, client=client)
        if not report.results:  # pragma: no cover - one board is always returned
            raise RuntimeError("poll run produced no board result")
        return report.results[0]

    async def poll_boards(
        self,
        boards: Iterable[CompanyBoard],
        *,
        now: datetime | None = None,
        client: httpx.AsyncClient | None = None,
    ) -> PollRunReport:
        """Poll an explicit list of boards and persist one ``search_runs`` row."""

        board_list = list(boards)
        if len(board_list) > self.max_boards_per_run:
            raise ValueError(
                f"refusing to poll {len(board_list)} boards; "
                f"maximum per run is {self.max_boards_per_run}"
            )

        started_at = utc_now()
        observed_at = now or started_at
        global_semaphore = asyncio.Semaphore(self.max_concurrency)
        host_semaphores: dict[str, asyncio.Semaphore] = {}

        if not board_list:
            results: list[BoardPollResult] = []
        elif client is not None:
            results = await self._run_board_tasks(
                board_list,
                client,
                global_semaphore,
                host_semaphores,
                observed_at,
            )
        else:
            async with httpx.AsyncClient(
                follow_redirects=self.follow_redirects,
                headers={"User-Agent": self.user_agent},
                limits=httpx.Limits(
                    max_connections=max(self.max_concurrency * 2, 10),
                    max_keepalive_connections=max(self.max_concurrency, 5),
                ),
            ) as owned_client:
                results = await self._run_board_tasks(
                    board_list,
                    owned_client,
                    global_semaphore,
                    host_semaphores,
                    observed_at,
                )

        completed_at = utc_now()
        report = PollRunReport(
            started_at=started_at,
            completed_at=completed_at,
            results=results,
        )
        report.search_run_id = self._record_run(report)
        return report

    # ------------------------------------------------------------------
    # Internal orchestration
    # ------------------------------------------------------------------

    async def _run_board_tasks(
        self,
        boards: list[CompanyBoard],
        client: httpx.AsyncClient,
        global_semaphore: asyncio.Semaphore,
        host_semaphores: dict[str, asyncio.Semaphore],
        observed_at: datetime,
    ) -> list[BoardPollResult]:
        tasks = [
            self._poll_board_safely(
                board,
                client,
                global_semaphore,
                host_semaphores,
                observed_at,
            )
            for board in boards
        ]
        return list(await asyncio.gather(*tasks))

    async def _poll_board_safely(
        self,
        board: CompanyBoard,
        client: httpx.AsyncClient,
        global_semaphore: asyncio.Semaphore,
        host_semaphores: dict[str, asyncio.Semaphore],
        observed_at: datetime,
    ) -> BoardPollResult:
        try:
            return await self._poll_board(
                board,
                client,
                global_semaphore,
                host_semaphores,
                observed_at,
            )
        except Exception as exc:  # noqa: BLE001 - a board may never abort a run
            # The database update is best-effort here; the original failure is
            # still reported and the remaining boards continue.
            return self._record_failure(
                board,
                BoardStatus.TEMPORARILY_UNAVAILABLE,
                http_status=None,
                error=f"{type(exc).__name__}: {exc}",
                observed_at=observed_at,
            )

    async def _poll_board(
        self,
        board: CompanyBoard,
        client: httpx.AsyncClient,
        global_semaphore: asyncio.Semaphore,
        host_semaphores: dict[str, asyncio.Semaphore],
        observed_at: datetime,
    ) -> BoardPollResult:
        adapter = self.adapters.get(board.ats_platform.lower())
        if adapter is None:
            return self._record_failure(
                board,
                BoardStatus.UNSUPPORTED,
                http_status=None,
                error=f"Unsupported ATS platform: {board.ats_platform}",
                observed_at=observed_at,
            )

        host = adapter.endpoint_host(board)
        host_semaphore = host_semaphores.setdefault(
            host, asyncio.Semaphore(self.per_host_concurrency)
        )

        async with global_semaphore:
            async with host_semaphore:
                fetched = await adapter.fetch_jobs(board, client=client)

        if fetched.error is not None:
            return self._record_failure(
                board,
                fetched.error_status or BoardStatus.TEMPORARILY_UNAVAILABLE,
                http_status=fetched.http_status,
                error=fetched.error,
                observed_at=observed_at,
            )

        board_status = (
            BoardStatus.ACTIVE if fetched.raw_count > 0 else BoardStatus.EMPTY
        )

        existing_jobs = self.database.list_jobs(company_board_id=board.id)
        existing_by_identity = {
            Database.job_identity(job): job for job in existing_jobs
        }

        new_jobs = 0
        updated_jobs = 0
        unchanged_jobs = 0
        observed_identities: set[str] = set()

        for job in fetched.jobs:
            identity = Database.job_identity(job)
            if identity in observed_identities:
                # A provider must not return the same posting twice. If it
                # does, only one row is written and the duplicate is ignored.
                continue
            observed_identities.add(identity)

            existing = existing_by_identity.get(identity)
            if existing is None:
                new_jobs += 1
            elif self._job_changed(existing, job):
                updated_jobs += 1
            else:
                unchanged_jobs += 1

            prepared = self._prepare_observed_job(
                job, existing=existing, observed_at=observed_at
            )
            self.database.upsert_job(
                prepared,
                company_board_id=board.id,
                seen_at=observed_at,
            )

        unobserved_jobs = 0
        for identity, existing in existing_by_identity.items():
            if identity in observed_identities:
                continue
            if existing.id is None:  # pragma: no cover - rows always have ids
                continue
            # A single missed poll never closes a job. It records the miss and
            # the next scheduled board poll rechecks it.
            self.database.record_job_unobserved(
                existing.id, observed_at=observed_at
            )
            unobserved_jobs += 1

        if board_status is BoardStatus.EMPTY:
            poll_tier = "empty"
            has_priority_region: bool | None = None
        else:
            has_priority_region = self._board_has_priority_region(fetched.jobs)
            poll_tier = "target_region" if has_priority_region else "other_region"

        updated_metadata = dict(board.metadata)
        if fetched.metadata:
            updated_metadata.update(fetched.metadata)
        updated_metadata["poll_tier"] = poll_tier

        next_poll_at = self._success_schedule(
            board_status,
            new_jobs=new_jobs,
            has_priority_region=has_priority_region,
            observed_at=observed_at,
        )
        self.database.update_board_polling_state(
            board.id,
            status=board_status,
            company_name=fetched.company_name
            if fetched.company_name and fetched.company_name != board.company_name
            else None,
            last_polled_at=observed_at,
            next_poll_at=next_poll_at,
            metadata=updated_metadata,
            reset_failures=True,
        )

        return BoardPollResult(
            board_id=board.id or 0,
            ats_platform=board.ats_platform,
            board_identifier=board.board_identifier,
            board_status=board_status,
            http_status=fetched.http_status,
            jobs_retrieved=len(fetched.jobs),
            new_jobs=new_jobs,
            updated_jobs=updated_jobs,
            unchanged_jobs=unchanged_jobs,
            unobserved_jobs=unobserved_jobs,
            started_at=observed_at,
            completed_at=utc_now(),
            next_poll_at=next_poll_at,
            poll_tier=poll_tier,
        )

    def _record_failure(
        self,
        board: CompanyBoard,
        status: BoardStatus,
        *,
        http_status: int | None,
        error: str,
        observed_at: datetime,
    ) -> BoardPollResult:
        next_poll_at = self._failure_schedule(board, observed_at=observed_at)
        try:
            self.database.update_board_polling_state(
                board.id,
                status=status,
                last_polled_at=observed_at,
                next_poll_at=next_poll_at,
                increment_failures=True,
                reset_failures=False,
            )
        except ValueError:
            # A board removed between selection and persistence is reported as a
            # failure but must not abort the poll run.
            pass

        return BoardPollResult(
            board_id=board.id or 0,
            ats_platform=board.ats_platform,
            board_identifier=board.board_identifier,
            board_status=status,
            http_status=http_status,
            error=error,
            started_at=observed_at,
            completed_at=utc_now(),
            next_poll_at=next_poll_at,
        )

    def _board_has_priority_region(
        self, jobs: Iterable[NormalizedJob]
    ) -> bool:
        """Return True if at least one observed job matches ``priority_regions``."""

        if not self.priority_regions:
            return True
        for job in jobs:
            if _evaluate_location(job, self._priority_profile).matched:
                return True
        return False

    # ------------------------------------------------------------------
    # Scheduling
    # ------------------------------------------------------------------

    def _success_schedule(
        self,
        status: BoardStatus,
        *,
        new_jobs: int,
        has_priority_region: bool | None = None,
        observed_at: datetime,
    ) -> datetime:
        if status is BoardStatus.EMPTY:
            hours = self.empty_interval_hours
        elif has_priority_region is False:
            hours = self.non_priority_interval_hours
        elif new_jobs > 0:
            hours = self.active_interval_hours
        else:
            hours = self.normal_interval_hours
        return observed_at + timedelta(hours=max(0.0, hours))

    def _failure_schedule(
        self, board: CompanyBoard, *, observed_at: datetime
    ) -> datetime:
        failure_number = max(1, board.consecutive_failures + 1)
        hours = min(
            self.failure_backoff_max_hours,
            self.failure_backoff_base_hours * (2 ** (failure_number - 1)),
        )
        if self.failure_jitter_hours > 0:
            hours += random.uniform(0, self.failure_jitter_hours)
        return observed_at + timedelta(hours=max(0.0, hours))

    # ------------------------------------------------------------------
    # Incremental comparison helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _job_changed(existing: NormalizedJob, new: NormalizedJob) -> bool:
        """Return whether an observed job carries changed normalized data.

        ``None`` means the provider omitted a field; it never erases a known
        value. Lists are compared as-is because locations can legitimately be
        cleared or reordered by a provider.
        """

        if existing.job_title != new.job_title:
            return True
        if new.normalized_title is not None and (
            existing.normalized_title != new.normalized_title
        ):
            return True
        if new.description is not None and existing.description != new.description:
            return True
        if existing.locations != new.locations:
            return True
        for field_name in (
            "employment_type",
            "work_mode",
            "job_posting_url",
            "application_url",
        ):
            new_value = getattr(new, field_name)
            if new_value is not None and getattr(existing, field_name) != new_value:
                return True
        if new.application_status.value != "unresolved" and (
            existing.application_status != new.application_status
        ):
            return True
        if new.date_posted is not None and not PollingEngine._same_datetime(
            existing.date_posted, new.date_posted
        ):
            return True
        return False

    @staticmethod
    def _same_datetime(
        left: datetime | None, right: datetime | None
    ) -> bool:
        """Compare timestamps at the precision stored by the V1 schema.

        ``database._to_iso`` writes whole seconds. ATS timestamps often include
        milliseconds, so comparing raw ``datetime`` values would falsely report
        every job as changed on every poll.
        """

        if left is None or right is None:
            return left is right
        left_utc = (
            left.replace(tzinfo=UTC) if left.tzinfo is None else left.astimezone(UTC)
        )
        right_utc = (
            right.replace(tzinfo=UTC)
            if right.tzinfo is None
            else right.astimezone(UTC)
        )
        return left_utc.replace(microsecond=0) == right_utc.replace(microsecond=0)

    @staticmethod
    def _prepare_observed_job(
        job: NormalizedJob,
        *,
        existing: NormalizedJob | None,
        observed_at: datetime,
    ) -> NormalizedJob:
        """Reset unobserved counters while preserving the ATS raw payload."""

        raw_data = dict(job.raw_data) if isinstance(job.raw_data, dict) else {}
        state: dict[str, Any] = {}
        if existing is not None and isinstance(existing.raw_data, dict):
            previous = existing.raw_data.get("_openhire_poll")
            if isinstance(previous, dict):
                state = dict(previous)

        missed = state.get("missed_polls")
        if not isinstance(missed, int) or missed < 0:
            missed = 0
        if missed > 0:
            state["reappeared_at"] = observed_at.isoformat()
        state["missed_polls"] = 0
        state["last_observed_at"] = observed_at.isoformat()
        state.pop("first_unobserved_at", None)
        raw_data["_openhire_poll"] = state

        return job.model_copy(
            update={"raw_data": raw_data, "job_status": "active"}
        )

    # ------------------------------------------------------------------
    # Search-run history
    # ------------------------------------------------------------------

    def _record_run(self, report: PollRunReport) -> int:
        status_counts = Counter(
            result.board_status.value for result in report.results
        )
        platform_counts = Counter(
            result.ats_platform for result in report.results
        )
        failures = [
            {
                "board_id": result.board_id,
                "ats_platform": result.ats_platform,
                "board_identifier": result.board_identifier,
                "status": result.board_status.value,
                "http_status": result.http_status,
                "error": result.error,
            }
            for result in report.results
            if result.error is not None
        ]
        errors = [failure["error"] for failure in failures if failure["error"]]
        status = "completed" if not failures else "completed_with_errors"

        return self.database.record_search_run(
            SearchRun(
                search_type="polling",
                discovery_source="board_registry",
                ats_platform=",".join(sorted(platform_counts)) or None,
                started_at=report.started_at,
                completed_at=report.completed_at,
                boards_polled=report.boards_polled,
                jobs_retrieved=report.jobs_retrieved,
                new_jobs_found=report.new_jobs,
                failed_requests=len(failures),
                status=status,
                summary={
                    "boards_succeeded": report.boards_succeeded,
                    "boards_failed": report.boards_failed,
                    "updated_jobs": report.updated_jobs,
                    "unchanged_jobs": report.unchanged_jobs,
                    "unobserved_jobs": report.unobserved_jobs,
                    "boards_by_platform": dict(platform_counts),
                    "tier_counts": report.tier_counts,
                    "status_counts": dict(status_counts),
                    "failures": failures,
                    "results": [result.to_dict() for result in report.results],
                },
                error_summary="; ".join(errors)[:2000] if errors else None,
            )
        )
