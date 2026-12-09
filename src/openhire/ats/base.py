"""Common ATS adapter contract used by the polling engine.

Adapters are the only place that know an ATS response format. The orchestrator
works with normalized :class:`~openhire.models.NormalizedJob` records and never
parses provider payloads itself.

All adapters share the same retry/backoff policy and polite HTTP behaviour. The
polling engine supplies a shared ``httpx.AsyncClient`` and enforces concurrency
limits; adapters only make the request for one board inventory.
"""

from __future__ import annotations

import asyncio
import html
import random
import re
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Any, ClassVar, Iterable, Mapping
from urllib.parse import quote, urlsplit

import httpx
from bs4 import BeautifulSoup

from ..board_validator import BoardValidationResult
from ..discovery import candidate_board_from_url, extract_company_name_from_payload
from ..models import (
    BoardStatus,
    CandidateBoard,
    CompanyBoard,
    NormalizedJob,
    utc_now,
)

UTC = timezone.utc

DEFAULT_USER_AGENT = "OpenHireDiscovery/0.1 (+https://github.com/openhire-discovery)"


class ATSAdapterError(RuntimeError):
    """A provider/board error that the polling engine can classify safely."""

    def __init__(
        self,
        message: str,
        *,
        http_status: int | None = None,
        board_status: BoardStatus | None = None,
    ) -> None:
        super().__init__(message)
        self.http_status = http_status
        self.board_status = board_status


@dataclass
class FetchJobsResult:
    """Normalized inventory plus diagnostics for one board request.

    A transport or payload error is returned instead of raised so that one board
    can never terminate a polling run.
    """

    jobs: list[NormalizedJob] = field(default_factory=list)
    http_status: int | None = None
    endpoint: str | None = None
    company_name: str | None = None
    error: str | None = None
    error_status: BoardStatus | None = None
    raw_count: int = 0
    skipped_count: int = 0
    metadata: dict[str, Any] = field(default_factory=dict)


def as_str(value: Any) -> str | None:
    """Return a stripped string or ``None`` without inventing values."""

    if isinstance(value, str):
        stripped = value.strip()
        return stripped or None
    return None


def as_identifier(value: Any) -> str | None:
    """Return a stable identifier string for string/int provider IDs."""

    if isinstance(value, bool):
        return None
    if isinstance(value, (str, int)):
        stripped = str(value).strip()
        return stripped or None
    return None


def dedupe_strings(values: Iterable[Any]) -> list[str]:
    """Collect non-empty strings in their original order."""

    seen: set[str] = set()
    result: list[str] = []
    for value in values:
        text = as_str(value)
        if text is None or text in seen:
            continue
        seen.add(text)
        result.append(text)
    return result


def parse_epoch_millis(value: Any) -> datetime | None:
    """Parse Lever's millisecond epoch timestamps (also accepts seconds)."""

    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            number = float(text)
        except ValueError:
            return None
    elif isinstance(value, (int, float)):
        number = float(value)
    else:
        return None

    if number <= 0:
        return None
    if number >= 100_000_000_000:
        number /= 1000.0
    try:
        return datetime.fromtimestamp(number, tz=UTC)
    except (OverflowError, OSError, ValueError):
        return None


def parse_iso_datetime(value: Any) -> datetime | None:
    """Parse an ISO-8601 timestamp returned by an ATS."""

    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str) and value.strip():
        text = value.strip()
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        elif text.endswith(" UTC"):
            text = text[:-4] + "+00:00"
        try:
            parsed = datetime.fromisoformat(text)
        except ValueError:
            return None
    else:
        return None

    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def normalize_title(value: Any) -> str | None:
    """Return a stable, case-folded title for matching and de-duplication.

    This is deliberately conservative: it only normalizes whitespace and
    punctuation. It never rewrites the original title, which is retained in
    ``job_title``.
    """

    text = as_str(value)
    if text is None:
        return None
    cleaned = "".join(
        character if character.isalnum() else " " for character in text.casefold()
    )
    normalized = " ".join(cleaned.split())
    return normalized or None


def html_to_text(value: Any) -> str | None:
    """Convert ATS HTML into readable plain text.

    Greenhouse can return HTML-escaped content (``&lt;p&gt;``), so entities are
    unescaped before parsing. Headings, paragraphs, list items, and line breaks
    are retained as separate lines; all qualifications and responsibilities are
    kept. No semantic sections are dropped.
    """

    if not isinstance(value, str) or not value.strip():
        return None

    soup = BeautifulSoup(html.unescape(value), "html.parser")
    for tag in soup.find_all(["script", "style"]):
        tag.decompose()
    for br in soup.find_all("br"):
        br.replace_with("\n")
    for item in soup.find_all("li"):
        item.insert(0, "• ")
    for block in soup.find_all(
        ["p", "div", "h1", "h2", "h3", "h4", "h5", "h6", "ul", "ol", "tr"]
    ):
        block.insert_after("\n")

    lines = [line.strip() for line in soup.get_text("\n").splitlines()]
    cleaned: list[str] = []
    for line in lines:
        if not line:
            continue
        if cleaned and line == cleaned[-1] and line in {"•", "-"}:
            continue
        cleaned.append(line)
    return "\n".join(cleaned) or None


def as_str_list(value: Any) -> list[str]:
    """Normalize a provider list of strings or ``{"name": ...}`` objects."""

    if not isinstance(value, list):
        return []
    texts: list[str] = []
    for item in value:
        if isinstance(item, str):
            texts.append(item)
        elif isinstance(item, Mapping):
            for key in ("location", "name", "label"):
                nested = item.get(key)
                if isinstance(nested, str) and nested.strip():
                    texts.append(nested)
                    break
                if isinstance(nested, Mapping):
                    for nested_key in ("name", "label", "location"):
                        label = nested.get(nested_key)
                        if isinstance(label, str) and label.strip():
                            texts.append(label)
                            break
                    break
    return dedupe_strings(texts)


_SUMMARY_BOILERPLATE_HEADINGS = frozenset(
    {
        "about us",
        "about the company",
        "about the team",
        "about the role",
        "about this role",
        "company overview",
        "who we are",
        "the role",
        "role overview",
        "role summary",
        "job description",
        "job summary",
        "overview",
        "description",
        "responsibilities",
        "key responsibilities",
        "qualifications",
        "requirements",
        "minimum qualifications",
        "preferred qualifications",
        "what you'll do",
        "what you will do",
        "what we're looking for",
        "what you bring",
        "why join us",
        "benefits",
        "perks",
        "compensation",
    }
)
_SUMMARY_EEO_MARKERS = (
    "equal opportunity employer",
    "without regard to race",
    "we are an equal opportunity",
    "diverse workforce",
    "reasonable accommodation",
    "e-verify",
    "beware of recruitment fraud",
)
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+")

_CANONICAL_SKILL_SPECS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("Python", ("python",)),
    ("FastAPI", ("fastapi", "fast api")),
    ("Django", ("django",)),
    ("Flask", ("flask",)),
    ("SQL", ("sql", "structured query language")),
    ("PostgreSQL", ("postgresql", "postgres", "psql")),
    ("MySQL", ("mysql",)),
    ("SQLite", ("sqlite",)),
    ("REST APIs", ("rest apis", "rest api", "restful apis", "restful api")),
    ("GraphQL", ("graphql",)),
    ("gRPC", ("grpc",)),
    ("Git", ("git", "github", "gitlab")),
    ("Docker", ("docker",)),
    ("Kubernetes", ("kubernetes", "k8s")),
    ("Pandas", ("pandas",)),
    ("NumPy", ("numpy",)),
    ("PyTorch", ("pytorch",)),
    ("TensorFlow", ("tensorflow",)),
    ("Scikit-learn", ("scikit-learn", "scikit learn", "sklearn")),
    ("Playwright", ("playwright",)),
    ("ETL", ("etl", "extract transform load")),
    ("Airflow", ("airflow", "apache airflow")),
    ("Spark", ("apache spark", "pyspark", "spark")),
    ("Kafka", ("kafka", "apache kafka")),
    ("Redis", ("redis",)),
    ("AWS", ("aws", "amazon web services")),
    ("GCP", ("gcp", "google cloud", "google cloud platform")),
    ("Azure", ("azure", "microsoft azure")),
    ("Linux", ("linux", "unix")),
    ("CI/CD", ("ci/cd", "cicd", "ci cd")),
    ("Java", ("java",)),
    ("Go", ("golang",)),
    ("TypeScript", ("typescript",)),
    ("JavaScript", ("javascript",)),
    ("React", ("react", "react.js", "reactjs")),
    ("Node.js", ("node.js", "nodejs", "node js")),
    ("C++", ("c++", "cpp")),
    ("C#", ("c#", "csharp", "c sharp")),
    ("Terraform", ("terraform",)),
)
_SKILL_COMPILED: tuple[tuple[str, re.Pattern[str]], ...] = tuple(
    (
        canonical,
        re.compile(
            r"(?<![a-z0-9])(?:"
            + "|".join(re.escape(alias.casefold()) for alias in aliases)
            + r")(?![a-z0-9+#])",
            re.IGNORECASE,
        ),
    )
    for canonical, aliases in _CANONICAL_SKILL_SPECS
)


def extract_job_summary(
    description: str | None,
    *,
    title: str | None = None,
    max_chars: int = 300,
) -> str | None:
    """Extract 1-2 clean plain-text sentences summarizing a job description."""

    if not description or not description.strip():
        return None

    title_folded = " ".join((title or "").casefold().split())
    sentences: list[str] = []

    for raw_line in description.splitlines():
        line = raw_line.strip().lstrip("•-*").strip()
        if not line:
            continue
        collapsed = " ".join(line.split())
        folded = collapsed.casefold().rstrip(":")
        if not folded:
            continue
        if folded in _SUMMARY_BOILERPLATE_HEADINGS or folded == title_folded:
            continue
        if any(marker in folded for marker in _SUMMARY_EEO_MARKERS):
            continue
        # Skip pure section headers (short lines without sentence punctuation).
        if collapsed.endswith(":") and len(collapsed) < 80:
            continue
        if len(collapsed) < 25 and not collapsed.endswith((".", "!", "?")):
            continue

        for sentence in _SENTENCE_SPLIT_RE.split(collapsed):
            cleaned = sentence.strip()
            if not cleaned:
                continue
            cleaned_folded = cleaned.casefold()
            if cleaned_folded.rstrip(":") in _SUMMARY_BOILERPLATE_HEADINGS:
                continue
            if any(marker in cleaned_folded for marker in _SUMMARY_EEO_MARKERS):
                continue
            sentences.append(cleaned)
            if len(sentences) >= 2 or sum(len(s) for s in sentences) >= max_chars:
                break
        if len(sentences) >= 2 or sum(len(s) for s in sentences) >= max_chars:
            break

    if not sentences:
        return None

    combined = sentences[0]
    if len(sentences) > 1 and len(combined) < max_chars - 20:
        candidate = f"{combined} {sentences[1]}"
        if len(candidate) <= max_chars:
            combined = candidate

    if len(combined) > max_chars:
        clipped = combined[: max(1, max_chars - 3)].rsplit(" ", 1)[0].rstrip(",;:-")
        combined = f"{clipped or combined[: max(1, max_chars - 3)]}..."
    return combined or None


def extract_job_skills(
    title: str | None,
    description: str | None,
    *,
    extra_skills: Iterable[str] = (),
) -> list[str]:
    """Extract technical skill names mentioned in job title or description."""

    haystack = " ".join(part for part in (title or "", description or "") if part).strip()
    if not haystack:
        return []

    found: list[str] = []
    seen_lower: set[str] = set()
    for canonical, pattern in _SKILL_COMPILED:
        if pattern.search(haystack) is not None:
            found.append(canonical)
            seen_lower.add(canonical.casefold())

    for skill in extra_skills:
        cleaned = as_str(skill)
        if not cleaned or cleaned.casefold() in seen_lower:
            continue
        pattern = re.compile(
            rf"(?<![a-z0-9]){re.escape(cleaned)}(?![a-z0-9+#])",
            re.IGNORECASE,
        )
        if pattern.search(haystack) is not None:
            found.append(cleaned)
            seen_lower.add(cleaned.casefold())

    return found


class BaseATSAdapter(ABC):
    """Shared contract from masterplan Section 6.5."""

    platform: ClassVar[str]
    display_name: ClassVar[str]
    board_url_template: ClassVar[str]
    jobs_api_url_template: ClassVar[str]

    def __init__(
        self,
        *,
        timeout: float = 20.0,
        max_retries: int = 2,
        backoff_base: float = 1.0,
        backoff_max: float = 30.0,
        jitter: float = 0.25,
        user_agent: str = DEFAULT_USER_AGENT,
        follow_redirects: bool = True,
        priority_regions: Iterable[str] | None = None,
        lazy_detail_threshold: int = 25,
    ) -> None:
        self.timeout = timeout
        self.max_retries = max(0, max_retries)
        self.backoff_base = max(0.0, backoff_base)
        self.backoff_max = max(0.0, backoff_max)
        self.jitter = max(0.0, jitter)
        self.user_agent = user_agent
        self.follow_redirects = follow_redirects
        self.priority_regions: tuple[str, ...] = tuple(
            str(region).strip()
            for region in (priority_regions or ())
            if isinstance(region, str) and region.strip()
        )
        self.lazy_detail_threshold = max(0, int(lazy_detail_threshold))
        self._priority_profile_cache: Any = None

    def _job_matches_priority_regions(self, job: NormalizedJob) -> bool:
        """Return True if ``job`` matches configured ``priority_regions``."""

        if not self.priority_regions:
            return True
        if self._priority_profile_cache is None:
            from ..models import SearchProfile

            self._priority_profile_cache = SearchProfile(
                role="priority_region",
                locations=list(self.priority_regions),
            )
        from ..matching import _evaluate_location

        return bool(_evaluate_location(job, self._priority_profile_cache).matched)

    async def _fetch_details_lazily(
        self,
        raw_jobs: list[dict[str, Any]],
        candidate: CandidateBoard,
        detail_url_fn: Any,
        client: httpx.AsyncClient,
        *,
        detail_concurrency: int = 2,
    ) -> list[dict[str, Any]]:
        """Enrich full payloads for small boards or priority-region postings."""

        if not raw_jobs:
            return raw_jobs

        fetch_all = len(raw_jobs) <= self.lazy_detail_threshold
        target_indices: list[int] = []
        for idx, raw_job in enumerate(raw_jobs):
            if fetch_all:
                target_indices.append(idx)
                continue
            try:
                prelim = self.normalize_job(raw_job, board=candidate)
            except Exception:  # noqa: BLE001
                continue
            if self._job_matches_priority_regions(prelim):
                target_indices.append(idx)

        if not target_indices:
            if not fetch_all:
                return [{**item, "_openhire_lazy_list_only": True} for item in raw_jobs]
            return raw_jobs

        target_set = set(target_indices)
        enriched = [
            dict(item)
            if (fetch_all or idx in target_set)
            else {**item, "_openhire_lazy_list_only": True}
            for idx, item in enumerate(raw_jobs)
        ]
        semaphore = asyncio.Semaphore(max(1, detail_concurrency))

        async def enrich_one(index: int) -> None:
            url = detail_url_fn(candidate, enriched[index])
            if not url:
                return
            async with semaphore:
                try:
                    detail_payload, _ = await self._request_json(url, client=client)
                except Exception:  # noqa: BLE001 - preserve list record on detail error
                    return
            if isinstance(detail_payload, Mapping):
                merged = dict(enriched[index])
                merged.update(detail_payload)
                enriched[index] = merged

        await asyncio.gather(*(enrich_one(idx) for idx in target_indices))
        return enriched

    # ------------------------------------------------------------------
    # Identity and URLs
    # ------------------------------------------------------------------

    def identify_board(
        self, candidate: CandidateBoard | CompanyBoard | str
    ) -> CandidateBoard | None:
        """Return a normalized candidate when it belongs to this platform."""

        if isinstance(candidate, CandidateBoard):
            if candidate.ats_platform.strip().lower() != self.platform:
                return None
            if not candidate.board_identifier.strip():
                return None
            return candidate.model_copy(update={"ats_platform": self.platform})

        if isinstance(candidate, CompanyBoard):
            if candidate.ats_platform.strip().lower() != self.platform:
                return None
            if not candidate.board_identifier.strip():
                return None
            return CandidateBoard(
                ats_platform=self.platform,
                board_identifier=candidate.board_identifier,
                candidate_url=candidate.board_url,
                discovery_source=candidate.discovery_source or "adapter",
                source_url=candidate.source_url,
                source_timestamp=candidate.source_timestamp,
                discovered_at=candidate.first_discovered_at,
                metadata=dict(candidate.metadata),
            )

        if isinstance(candidate, str):
            parsed = candidate_board_from_url(
                candidate, discovery_source="adapter"
            )
            if parsed is None or parsed.ats_platform != self.platform:
                return None
            return parsed

        return None

    def _candidate_for_result(
        self, board: CandidateBoard | CompanyBoard | str
    ) -> CandidateBoard:
        identified = self.identify_board(board)
        if identified is not None:
            return identified
        if isinstance(board, CandidateBoard):
            return board
        if isinstance(board, CompanyBoard):
            return CandidateBoard(
                ats_platform=board.ats_platform,
                board_identifier=board.board_identifier,
                candidate_url=board.board_url,
                discovery_source=board.discovery_source or "adapter",
                source_url=board.source_url,
                source_timestamp=board.source_timestamp,
                discovered_at=board.first_discovered_at,
                metadata=dict(board.metadata),
            )
        return CandidateBoard(
            ats_platform=self.platform,
            board_identifier="",
            candidate_url=str(board),
            discovery_source="adapter",
        )

    def build_board_url(self, identifier: str) -> str:
        return self.board_url_template.format(
            identifier=quote(identifier, safe="")
        )

    def build_jobs_url(self, board: CandidateBoard | CompanyBoard | str) -> str:
        candidate = self.identify_board(board)
        if candidate is None:
            raise ValueError(
                f"Board does not belong to the {self.platform} adapter"
            )
        return self.jobs_api_url_template.format(
            identifier=quote(candidate.board_identifier, safe="")
        )

    def endpoint_host(self, board: CandidateBoard | CompanyBoard | str) -> str:
        return urlsplit(self.build_jobs_url(board)).hostname or self.platform

    # ------------------------------------------------------------------
    # Network policy
    # ------------------------------------------------------------------

    async def _request_response(
        self,
        url: str,
        *,
        client: httpx.AsyncClient,
    ) -> tuple[httpx.Response, int]:
        """Execute GET with bounded retries, backoff, jitter, and HTTP classification."""

        for attempt in range(self.max_retries + 1):
            try:
                response = await client.get(url, timeout=self.timeout)
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                if attempt >= self.max_retries:
                    raise ATSAdapterError(
                        f"Network error: {type(exc).__name__}: {exc}",
                        board_status=BoardStatus.TEMPORARILY_UNAVAILABLE,
                    ) from exc
                await asyncio.sleep(self._retry_delay(attempt))
                continue

            status = response.status_code

            if status == 429:
                if attempt >= self.max_retries:
                    raise ATSAdapterError(
                        "HTTP 429 rate limited",
                        http_status=status,
                        board_status=BoardStatus.RATE_LIMITED,
                    )
                await asyncio.sleep(
                    self._retry_delay(
                        attempt, retry_after=self._retry_after_seconds(response)
                    )
                )
                continue

            if status >= 500:
                if attempt >= self.max_retries:
                    raise ATSAdapterError(
                        f"HTTP {status}",
                        http_status=status,
                        board_status=BoardStatus.TEMPORARILY_UNAVAILABLE,
                    )
                await asyncio.sleep(self._retry_delay(attempt))
                continue

            if status in (400, 404, 410):
                raise ATSAdapterError(
                    f"HTTP {status}",
                    http_status=status,
                    board_status=BoardStatus.INVALID,
                )

            if status in (401, 403):
                raise ATSAdapterError(
                    f"HTTP {status} prevented inventory retrieval",
                    http_status=status,
                    board_status=BoardStatus.TEMPORARILY_UNAVAILABLE,
                )

            if status != 200:
                raise ATSAdapterError(
                    f"Unexpected HTTP {status}",
                    http_status=status,
                    board_status=BoardStatus.UNSUPPORTED,
                )

            return response, status

        raise ATSAdapterError(
            "Request failed",
            board_status=BoardStatus.TEMPORARILY_UNAVAILABLE,
        )

    async def _request_text(
        self,
        url: str,
        *,
        client: httpx.AsyncClient,
    ) -> tuple[str, int]:
        """Request plain text/HTML using the shared retry and error policy."""

        response, status = await self._request_response(url, client=client)
        return response.text, status

    async def _request_json(
        self,
        url: str,
        *,
        client: httpx.AsyncClient,
    ) -> tuple[Any, int]:
        """Request JSON with bounded retries, backoff, jitter, and 429 handling."""

        response, status = await self._request_response(url, client=client)
        try:
            return response.json(), status
        except ValueError as exc:
            raise ATSAdapterError(
                "Response body is not valid JSON",
                http_status=status,
                board_status=BoardStatus.UNSUPPORTED,
            ) from exc

    def _retry_delay(
        self, attempt: int, *, retry_after: float | None = None
    ) -> float:
        delay = min(self.backoff_max, self.backoff_base * (2**attempt))
        if retry_after is not None:
            delay = max(delay, retry_after)
        delay = min(self.backoff_max, delay)
        if self.jitter > 0:
            delay += random.uniform(0, self.jitter)
        return max(0.0, delay)

    @staticmethod
    def _retry_after_seconds(response: httpx.Response) -> float | None:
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

    # ------------------------------------------------------------------
    # Validation
    # ------------------------------------------------------------------

    async def validate_board(
        self,
        board: CandidateBoard | CompanyBoard | str,
        *,
        client: httpx.AsyncClient | None = None,
    ) -> BoardValidationResult:
        candidate = self._candidate_for_result(board)
        if self.identify_board(candidate) is None:
            return BoardValidationResult(
                candidate=candidate,
                board_status=BoardStatus.UNSUPPORTED,
                validated_at=utc_now(),
                board_url=candidate.candidate_url,
                error=f"Unsupported ATS platform: {candidate.ats_platform}",
            )

        if client is not None:
            return await self._validate_board(candidate, client)

        async with httpx.AsyncClient(
            follow_redirects=self.follow_redirects,
            headers={"User-Agent": self.user_agent},
        ) as owned_client:
            return await self._validate_board(candidate, owned_client)

    async def _validate_board(
        self, candidate: CandidateBoard, client: httpx.AsyncClient
    ) -> BoardValidationResult:
        endpoint = self.build_jobs_url(candidate)
        try:
            payload, http_status = await self._request_json(
                endpoint, client=client
            )
            raw_jobs = self._extract_raw_jobs(payload)
        except ATSAdapterError as exc:
            return BoardValidationResult(
                candidate=candidate,
                board_status=exc.board_status
                or BoardStatus.TEMPORARILY_UNAVAILABLE,
                validated_at=utc_now(),
                board_url=candidate.candidate_url,
                http_status=exc.http_status,
                error=str(exc),
            )
        except Exception as exc:  # noqa: BLE001 - validation must classify safely
            return BoardValidationResult(
                candidate=candidate,
                board_status=BoardStatus.TEMPORARILY_UNAVAILABLE,
                validated_at=utc_now(),
                board_url=candidate.candidate_url,
                error=f"{type(exc).__name__}: {exc}",
            )

        status = BoardStatus.ACTIVE if raw_jobs else BoardStatus.EMPTY
        return BoardValidationResult(
            candidate=candidate,
            board_status=status,
            validated_at=utc_now(),
            board_url=candidate.candidate_url,
            http_status=http_status,
            job_count=len(raw_jobs),
            company_name=self.extract_company_name(payload),
            metadata={
                "validation_endpoint": endpoint,
                "job_count": len(raw_jobs),
            },
        )

    # ------------------------------------------------------------------
    # Inventory retrieval
    # ------------------------------------------------------------------

    async def fetch_jobs(
        self,
        board: CandidateBoard | CompanyBoard | str,
        *,
        client: httpx.AsyncClient | None = None,
    ) -> FetchJobsResult:
        candidate = self.identify_board(board)
        if candidate is None:
            return FetchJobsResult(
                error=f"Board does not belong to the {self.platform} adapter",
                error_status=BoardStatus.UNSUPPORTED,
            )

        if client is not None:
            return await self._fetch_jobs(candidate, client)

        async with httpx.AsyncClient(
            follow_redirects=self.follow_redirects,
            headers={"User-Agent": self.user_agent},
        ) as owned_client:
            return await self._fetch_jobs(candidate, owned_client)

    async def _fetch_jobs(
        self, candidate: CandidateBoard, client: httpx.AsyncClient
    ) -> FetchJobsResult:
        endpoint = self.build_jobs_url(candidate)
        try:
            payload, http_status = await self._request_json(
                endpoint, client=client
            )
            raw_jobs = self._extract_raw_jobs(payload)
        except ATSAdapterError as exc:
            return FetchJobsResult(
                http_status=exc.http_status,
                endpoint=endpoint,
                error=str(exc),
                error_status=exc.board_status
                or BoardStatus.TEMPORARILY_UNAVAILABLE,
            )
        except Exception as exc:  # noqa: BLE001 - board failure is isolated
            return FetchJobsResult(
                endpoint=endpoint,
                error=f"{type(exc).__name__}: {exc}",
                error_status=BoardStatus.TEMPORARILY_UNAVAILABLE,
            )

        jobs: list[NormalizedJob] = []
        skipped = 0
        for raw_job in raw_jobs:
            try:
                normalized = self.normalize_job(raw_job, board=candidate)
            except Exception:  # noqa: BLE001 - one bad record is isolated
                skipped += 1
                continue
            jobs.append(normalized)

        company_name = self.extract_company_name(payload)
        if raw_jobs and not jobs and skipped:
            return FetchJobsResult(
                http_status=http_status,
                endpoint=endpoint,
                company_name=company_name,
                error="All job records failed normalization",
                error_status=BoardStatus.UNSUPPORTED,
                raw_count=len(raw_jobs),
                skipped_count=skipped,
            )

        return FetchJobsResult(
            jobs=jobs,
            http_status=http_status,
            endpoint=endpoint,
            company_name=company_name,
            raw_count=len(raw_jobs),
            skipped_count=skipped,
        )

    # ------------------------------------------------------------------
    # Provider-specific normalization
    # ------------------------------------------------------------------

    @abstractmethod
    def _extract_raw_jobs(self, payload: Any) -> list[dict[str, Any]]:
        """Validate the payload shape and return raw job dictionaries."""

    @abstractmethod
    def normalize_job(
        self,
        raw_job: Mapping[str, Any],
        *,
        board: CandidateBoard | None = None,
    ) -> NormalizedJob:
        """Convert one provider job into a normalized job record."""

    @abstractmethod
    def extract_application_url(
        self, raw_job: Mapping[str, Any]
    ) -> str | None:
        """Return the provider's application destination, if one is exposed."""

    def extract_company_name(self, payload: Any) -> str | None:
        """Extract a company name when the provider payload exposes one."""

        return extract_company_name_from_payload(payload)
