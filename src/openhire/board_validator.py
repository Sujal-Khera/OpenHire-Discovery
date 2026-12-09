"""Live validation of harvested ATS company boards.

Validation is intentionally API-first. Each candidate is checked against the
documented public board endpoint for Lever, Greenhouse, or Ashby. The validator
uses ``httpx`` asynchronously with bounded global/per-host concurrency, request
timeouts, retries with exponential backoff and jitter, and explicit HTTP 429
handling.

A successful response containing an empty job list is a valid board and is
classified as ``empty``. It is never conflated with an invalid board.
"""

from __future__ import annotations

import asyncio
import random
from dataclasses import dataclass, field
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Any, Iterable
from urllib.parse import quote, urlsplit

import httpx

from .discovery import (
    SUPPORTED_PLATFORMS,
    extract_company_name_from_payload,
    extract_smartrecruiters_company_identifier,
)
from .models import BoardStatus, CandidateBoard, CompanyBoard, utc_now

UTC = timezone.utc

ATS_API_URL_TEMPLATES: dict[str, str] = {
    "lever": "https://api.lever.co/v0/postings/{identifier}?mode=json",
    "greenhouse": (
        "https://boards-api.greenhouse.io/v1/boards/"
        "{identifier}/jobs?content=true"
    ),
    "ashby": "https://api.ashbyhq.com/posting-api/job-board/{identifier}",
    "workable": (
        "https://apply.workable.com/api/v1/widget/accounts/{identifier}?details=true"
    ),
    "smartrecruiters": (
        "https://api.smartrecruiters.com/v1/companies/{identifier}/postings?limit=100&offset=0"
    ),
    "rippling": "https://ats.rippling.com/api/v2/board/{identifier}/jobs?page=0",
    "recruitee": "https://{identifier}.recruitee.com/api/offers/",
    "zohorecruit": "https://{identifier}.zohorecruit.in/jobs/Careers",
    "keka": "https://{identifier}.keka.com/careers",
    "startup_jobs": "https://startup.jobs/feeds/jobs?role={identifier}",
}

_EU_API_BASE_URLS: dict[str, str] = {
    "greenhouse": "https://boards-api.eu.greenhouse.io",
    "lever": "https://api.eu.lever.co",
}

DEFAULT_USER_AGENT = "OpenHireDiscovery/0.1 (+https://github.com/openhire-discovery)"


@dataclass(frozen=True)
class BoardValidationResult:
    """Outcome of validating one candidate board."""

    candidate: CandidateBoard
    board_status: BoardStatus
    validated_at: datetime
    board_url: str
    http_status: int | None = None
    job_count: int | None = None
    company_name: str | None = None
    error: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)

    @property
    def ats_platform(self) -> str:
        return self.candidate.ats_platform

    @property
    def board_identifier(self) -> str:
        return self.candidate.board_identifier

    @property
    def is_valid(self) -> bool:
        return self.board_status in (BoardStatus.ACTIVE, BoardStatus.EMPTY)

    def as_company_board(self) -> CompanyBoard:
        """Convert the result to a registry model for persistence."""

        metadata = dict(self.candidate.metadata)
        metadata.update(self.metadata)
        return CompanyBoard(
            ats_platform=self.candidate.ats_platform,
            board_identifier=self.candidate.board_identifier,
            board_url=self.board_url,
            company_name=self.company_name,
            discovery_source=self.candidate.discovery_source,
            source_url=self.candidate.source_url,
            source_timestamp=self.candidate.source_timestamp,
            board_status=self.board_status,
            first_discovered_at=self.candidate.discovered_at,
            last_validated_at=self.validated_at,
            consecutive_failures=1
            if self.board_status is BoardStatus.TEMPORARILY_UNAVAILABLE
            else 0,
            metadata=metadata,
        )


class BoardValidator:
    """Async validator for Lever, Greenhouse, and Ashby company boards."""

    def __init__(
        self,
        *,
        timeout: float = 20.0,
        max_concurrency: int = 8,
        per_host_concurrency: int = 2,
        max_retries: int = 2,
        backoff_base: float = 1.0,
        backoff_max: float = 30.0,
        jitter: float = 0.25,
        user_agent: str = DEFAULT_USER_AGENT,
        follow_redirects: bool = True,
    ) -> None:
        self.timeout = timeout
        self.max_concurrency = max(1, max_concurrency)
        self.per_host_concurrency = max(1, per_host_concurrency)
        self.max_retries = max(0, max_retries)
        self.backoff_base = max(0.0, backoff_base)
        self.backoff_max = max(0.0, backoff_max)
        self.jitter = max(0.0, jitter)
        self.user_agent = user_agent
        self.follow_redirects = follow_redirects

    async def validate_candidates(
        self,
        candidates: Iterable[CandidateBoard],
        *,
        client: httpx.AsyncClient | None = None,
    ) -> list[BoardValidationResult]:
        """Validate an iterable of candidates with bounded concurrency."""

        candidate_list = list(candidates)
        global_semaphore = asyncio.Semaphore(self.max_concurrency)
        host_semaphores: dict[str, asyncio.Semaphore] = {}

        if client is not None:
            return await self._run_validation(
                candidate_list,
                client,
                global_semaphore,
                host_semaphores,
            )

        async with httpx.AsyncClient(
            follow_redirects=self.follow_redirects,
            headers={"User-Agent": self.user_agent},
            limits=httpx.Limits(
                max_connections=max(self.max_concurrency * 2, 10),
                max_keepalive_connections=max(self.max_concurrency, 5),
            ),
        ) as owned_client:
            return await self._run_validation(
                candidate_list,
                owned_client,
                global_semaphore,
                host_semaphores,
            )

    async def validate_candidate(
        self,
        candidate: CandidateBoard,
        *,
        client: httpx.AsyncClient | None = None,
    ) -> BoardValidationResult:
        results = await self.validate_candidates([candidate], client=client)
        return results[0]

    async def _run_validation(
        self,
        candidates: list[CandidateBoard],
        client: httpx.AsyncClient,
        global_semaphore: asyncio.Semaphore,
        host_semaphores: dict[str, asyncio.Semaphore],
    ) -> list[BoardValidationResult]:
        async def run(candidate: CandidateBoard) -> BoardValidationResult:
            try:
                return await self._validate_one(
                    candidate,
                    client,
                    global_semaphore,
                    host_semaphores,
                )
            except Exception as exc:  # noqa: BLE001 - one candidate cannot stop others
                return BoardValidationResult(
                    candidate=candidate,
                    board_status=BoardStatus.TEMPORARILY_UNAVAILABLE,
                    validated_at=utc_now(),
                    board_url=candidate.candidate_url,
                    error=f"{type(exc).__name__}: {exc}",
                )

        return list(await asyncio.gather(*(run(candidate) for candidate in candidates)))

    async def _validate_one(
        self,
        candidate: CandidateBoard,
        client: httpx.AsyncClient,
        global_semaphore: asyncio.Semaphore,
        host_semaphores: dict[str, asyncio.Semaphore],
    ) -> BoardValidationResult:
        platform = candidate.ats_platform.lower()
        board_url = candidate.candidate_url

        if platform not in SUPPORTED_PLATFORMS:
            return BoardValidationResult(
                candidate=candidate,
                board_status=BoardStatus.UNSUPPORTED,
                validated_at=utc_now(),
                board_url=board_url,
                error=f"Unsupported ATS platform: {candidate.ats_platform}",
            )

        if platform in {"zohorecruit", "keka", "startup_jobs"}:
            from .ats import ADAPTER_CLASSES

            adapter_cls = ADAPTER_CLASSES[platform]
            adapter = adapter_cls(
                timeout=self.timeout,
                max_retries=self.max_retries,
                backoff_base=self.backoff_base,
                backoff_max=self.backoff_max,
                jitter=self.jitter,
                user_agent=self.user_agent,
            )
            endpoint = adapter.build_jobs_url(candidate)
            host = urlsplit(endpoint).hostname or platform
            host_semaphore = host_semaphores.setdefault(
                host, asyncio.Semaphore(self.per_host_concurrency)
            )
            async with global_semaphore:
                async with host_semaphore:
                    return await adapter.validate_board(candidate, client=client)

        endpoint = self.build_validation_url(candidate)
        host = urlsplit(endpoint).hostname or platform
        host_semaphore = host_semaphores.setdefault(
            host, asyncio.Semaphore(self.per_host_concurrency)
        )

        async with global_semaphore:
            async with host_semaphore:
                return await self._request_and_classify(
                    candidate,
                    endpoint,
                    client,
                )

    @staticmethod
    def build_validation_url(candidate: CandidateBoard) -> str:
        platform = candidate.ats_platform.lower()
        if platform == "zohorecruit":
            host = (urlsplit(candidate.candidate_url).hostname or "").lower()
            domain = (
                "zohorecruit.com"
                if host.endswith(".zohorecruit.com")
                else "zohorecruit.in"
            )
            return f"https://{quote(candidate.board_identifier, safe='')}.{domain}/jobs/Careers"
        template = ATS_API_URL_TEMPLATES.get(platform)
        if template is None:
            raise ValueError(f"Unsupported ATS platform: {candidate.ats_platform}")
        identifier = quote(candidate.board_identifier, safe="")
        return template.format(identifier=identifier)

    @staticmethod
    def _build_eu_validation_url(platform: str, identifier: str) -> str | None:
        encoded = quote(identifier, safe="")
        eu_base = _EU_API_BASE_URLS.get(platform)
        if not eu_base:
            return None
        if platform == "greenhouse":
            return f"{eu_base}/v1/boards/{encoded}/jobs?content=true"
        if platform == "lever":
            return f"{eu_base}/v0/postings/{encoded}?mode=json"
        return None

    async def _request_and_classify(
        self,
        candidate: CandidateBoard,
        endpoint: str,
        client: httpx.AsyncClient,
    ) -> BoardValidationResult:
        last_http_status: int | None = None
        last_error: str | None = None

        for attempt in range(self.max_retries + 1):
            try:
                response = await client.get(endpoint, timeout=self.timeout)
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                last_error = f"{type(exc).__name__}: {exc}"
                if attempt >= self.max_retries:
                    break
                await asyncio.sleep(self._retry_delay(attempt))
                continue

            last_http_status = response.status_code

            if response.status_code == 429:
                last_error = "HTTP 429 rate limited"
                if attempt >= self.max_retries:
                    return self._result(
                        candidate,
                        BoardStatus.RATE_LIMITED,
                        http_status=response.status_code,
                        error=last_error,
                    )
                await asyncio.sleep(
                    self._retry_delay(
                        attempt,
                        retry_after=self._retry_after_seconds(response),
                    )
                )
                continue

            if response.status_code >= 500:
                last_error = f"HTTP {response.status_code}"
                if attempt >= self.max_retries:
                    return self._result(
                        candidate,
                        BoardStatus.TEMPORARILY_UNAVAILABLE,
                        http_status=response.status_code,
                        error=last_error,
                    )
                await asyncio.sleep(self._retry_delay(attempt))
                continue

            if response.status_code == 200:
                return self._classify_success(candidate, response)

            if response.status_code == 404:
                platform = candidate.ats_platform.lower()
                eu_url = self._build_eu_validation_url(
                    platform, candidate.board_identifier
                )
                if eu_url and eu_url != endpoint:
                    try:
                        eu_response = await client.get(eu_url, timeout=self.timeout)
                    except (httpx.TimeoutException, httpx.TransportError, AssertionError):
                        eu_response = None
                    if eu_response is not None and eu_response.status_code == 200:
                        return self._classify_success(
                            candidate,
                            eu_response,
                            validation_endpoint=eu_url,
                            extra_metadata={
                                "api_base_url": _EU_API_BASE_URLS[platform],
                                "region": "eu",
                            },
                        )

            if response.status_code in (400, 404, 410):
                return self._result(
                    candidate,
                    BoardStatus.INVALID,
                    http_status=response.status_code,
                    error=f"HTTP {response.status_code}",
                )

            if response.status_code in (401, 403):
                return self._result(
                    candidate,
                    BoardStatus.TEMPORARILY_UNAVAILABLE,
                    http_status=response.status_code,
                    error=f"HTTP {response.status_code} prevented validation",
                )

            return self._result(
                candidate,
                BoardStatus.TEMPORARILY_UNAVAILABLE,
                http_status=response.status_code,
                error=f"Unexpected HTTP {response.status_code}",
            )

        return self._result(
            candidate,
            BoardStatus.TEMPORARILY_UNAVAILABLE,
            http_status=last_http_status,
            error=last_error or "Validation request failed",
        )

    def _classify_success(
        self,
        candidate: CandidateBoard,
        response: httpx.Response,
        *,
        validation_endpoint: str | None = None,
        extra_metadata: dict[str, Any] | None = None,
    ) -> BoardValidationResult:
        platform = candidate.ats_platform.lower()
        try:
            payload = response.json()
        except ValueError:
            return self._result(
                candidate,
                BoardStatus.UNSUPPORTED,
                http_status=response.status_code,
                error="Response body is not valid JSON",
            )

        company_name = self._extract_company_name(payload)

        if platform == "lever":
            if not isinstance(payload, list):
                return self._result(
                    candidate,
                    BoardStatus.UNSUPPORTED,
                    http_status=response.status_code,
                    error="Lever response is not a JSON array",
                )
            job_count = len(payload)
        elif platform in {"greenhouse", "ashby", "workable"}:
            if not isinstance(payload, dict) or not isinstance(
                payload.get("jobs"), list
            ):
                return self._result(
                    candidate,
                    BoardStatus.UNSUPPORTED,
                    http_status=response.status_code,
                    error=f"{platform.title()} response has no jobs array",
                )
            job_count = len(payload["jobs"])
        elif platform == "smartrecruiters":
            if not isinstance(payload, dict) or not isinstance(
                payload.get("content"), list
            ):
                return self._result(
                    candidate,
                    BoardStatus.UNSUPPORTED,
                    http_status=response.status_code,
                    error="SmartRecruiters response has no content array",
                )
            total_found = payload.get("totalFound")
            job_count = (
                total_found
                if isinstance(total_found, int) and total_found >= 0
                else len(payload["content"])
            )
        elif platform == "rippling":
            if not isinstance(payload, dict) or not isinstance(
                payload.get("items"), list
            ):
                return self._result(
                    candidate,
                    BoardStatus.UNSUPPORTED,
                    http_status=response.status_code,
                    error="Rippling response has no items array",
                )
            total_items = payload.get("totalItems")
            job_count = (
                total_items
                if isinstance(total_items, int) and total_items >= 0
                else len(payload["items"])
            )
        elif platform == "recruitee":
            if not isinstance(payload, dict) or not isinstance(
                payload.get("offers"), list
            ):
                return self._result(
                    candidate,
                    BoardStatus.UNSUPPORTED,
                    http_status=response.status_code,
                    error="Recruitee response has no offers array",
                )
            job_count = len(payload["offers"])
        else:  # pragma: no cover - guarded before the request
            return self._result(
                candidate,
                BoardStatus.UNSUPPORTED,
                http_status=response.status_code,
                error=f"Unsupported ATS platform: {platform}",
            )

        status = BoardStatus.ACTIVE if job_count > 0 else BoardStatus.EMPTY
        canonical_candidate = candidate
        metadata: dict[str, Any] = {
            "validation_endpoint": validation_endpoint
            or self.build_validation_url(candidate),
            "job_count": job_count,
        }
        if platform == "smartrecruiters":
            canonical_id = extract_smartrecruiters_company_identifier(payload)
            if (
                canonical_id
                and canonical_id.casefold() == candidate.board_identifier.casefold()
            ):
                metadata["canonical_board_identifier"] = canonical_id
                if canonical_id != candidate.board_identifier:
                    canonical_candidate = candidate.model_copy(
                        update={
                            "board_identifier": canonical_id,
                            "candidate_url": f"https://jobs.smartrecruiters.com/{canonical_id}",
                        }
                    )
        if extra_metadata:
            metadata.update(extra_metadata)
        return self._result(
            canonical_candidate,
            status,
            http_status=response.status_code,
            job_count=job_count,
            company_name=company_name,
            metadata=metadata,
        )

    @staticmethod
    def _extract_company_name(payload: Any) -> str | None:
        return extract_company_name_from_payload(payload)

    def _retry_after_seconds(self, response: httpx.Response) -> float | None:
        value = response.headers.get("Retry-After")
        if not value:
            return None
        try:
            return max(0.0, float(value))
        except ValueError:
            try:
                parsed = parsedate_to_datetime(value)
            except (TypeError, ValueError):
                return None
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=UTC)
            return max(0.0, (parsed - utc_now()).total_seconds())
        return None

    def _retry_delay(
        self,
        attempt: int,
        *,
        retry_after: float | None = None,
    ) -> float:
        delay = min(self.backoff_max, self.backoff_base * (2**attempt))
        if retry_after is not None:
            delay = max(delay, retry_after)
        delay = min(self.backoff_max, delay)
        if self.jitter > 0:
            delay += random.uniform(0, self.jitter)
        return max(0.0, delay)

    def _result(
        self,
        candidate: CandidateBoard,
        status: BoardStatus,
        *,
        http_status: int | None = None,
        job_count: int | None = None,
        company_name: str | None = None,
        error: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> BoardValidationResult:
        return BoardValidationResult(
            candidate=candidate,
            board_status=status,
            validated_at=utc_now(),
            board_url=candidate.candidate_url,
            http_status=http_status,
            job_count=job_count,
            company_name=company_name,
            error=error,
            metadata=dict(metadata or {}),
        )
