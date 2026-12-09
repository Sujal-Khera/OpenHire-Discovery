"""Direct public job-feed adapters preserving OpenHire's 3-table SQLite schema."""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from email.utils import parsedate_to_datetime
from typing import Any, Mapping
from urllib.parse import quote, urlsplit

import httpx

from ..board_validator import BoardValidationResult
from ..matching import (
    INDIA_CITY_GROUPS,
    NON_INDIA_LOCATION_GROUPS,
    _location_groups,
    detect_foreign_currency_region,
)
from ..models import (
    ApplicationLinkStatus,
    BoardStatus,
    CandidateBoard,
    NormalizedJob,
    utc_now,
)
from .base import (
    ATSAdapterError,
    BaseATSAdapter,
    FetchJobsResult,
    as_str,
    dedupe_strings,
    extract_job_skills,
    extract_job_summary,
    normalize_title,
)

_AT_SPLIT_RE = re.compile(r"\s+at\s+(?P<company>.+?)\s*$", re.IGNORECASE)
_LOC_SALARY_SPLIT_RE = re.compile(r"\s+·\s+")


def _strip_utm(url: str | None) -> str | None:
    if not url:
        return None
    parts = urlsplit(url.strip())
    if not parts.scheme or not parts.netloc:
        return None
    if "utm_source=" in parts.query:
        return f"{parts.scheme}://{parts.netloc}{parts.path}"
    return url.strip()


def _is_india_or_global_feed_job(job: NormalizedJob) -> bool:
    groups = _location_groups(" ".join(job.locations))
    if groups & ({"india", "apac", "global"} | INDIA_CITY_GROUPS):
        return True
    if groups & NON_INDIA_LOCATION_GROUPS:
        return False
    if detect_foreign_currency_region(job) is not None:
        return False
    return bool("remote" in groups or not job.locations)


def parse_startup_jobs_rss(xml_text: str) -> list[dict[str, Any]]:
    """Parse ``startup.jobs`` RSS 2.0 XML into raw item dicts."""

    try:
        root = ET.fromstring(xml_text or "")
    except ET.ParseError as exc:
        raise ATSAdapterError(
            f"startup.jobs RSS response is not valid XML: {exc}",
            http_status=200,
            board_status=BoardStatus.UNSUPPORTED,
        ) from exc

    items: list[dict[str, Any]] = []
    for node in root.findall("./channel/item"):
        title = as_str(node.findtext("title"))
        link = as_str(node.findtext("link"))
        guid = as_str(node.findtext("guid"))
        pub_date = as_str(node.findtext("pubDate"))
        description = as_str(node.findtext("description"))
        category = as_str(node.findtext("category"))
        if not title:
            continue
        items.append(
            {
                "title": title,
                "link": link,
                "guid": guid,
                "pubDate": pub_date,
                "description": description or "",
                "category": category,
            }
        )
    return items


class StartupJobsFeedAdapter(BaseATSAdapter):
    """Adapter for ``https://startup.jobs/feeds/jobs?role={identifier}`` RSS feeds."""

    platform = "startup_jobs"
    display_name = "Startup Jobs RSS"
    board_url_template = "https://startup.jobs/roles/{identifier}"
    jobs_api_url_template = "https://startup.jobs/feeds/jobs?role={identifier}"

    def _extract_raw_jobs(self, payload: Any) -> list[dict[str, Any]]:
        if not isinstance(payload, list):
            raise ATSAdapterError(
                "startup.jobs RSS items payload is not a list",
                http_status=200,
                board_status=BoardStatus.UNSUPPORTED,
            )
        return [item for item in payload if isinstance(item, dict)]

    async def _validate_board(
        self, candidate: CandidateBoard, client: httpx.AsyncClient
    ) -> BoardValidationResult:
        endpoint = self.build_jobs_url(candidate)
        try:
            xml_text, http_status = await self._request_text(
                endpoint, client=client
            )
            raw_items = parse_startup_jobs_rss(xml_text)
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
        except Exception as exc:  # noqa: BLE001
            return BoardValidationResult(
                candidate=candidate,
                board_status=BoardStatus.TEMPORARILY_UNAVAILABLE,
                validated_at=utc_now(),
                board_url=candidate.candidate_url,
                error=f"{type(exc).__name__}: {exc}",
            )

        eligible = 0
        for item in raw_items:
            try:
                job = self.normalize_job(item, board=candidate)
                if _is_india_or_global_feed_job(job):
                    eligible += 1
            except Exception:  # noqa: BLE001
                continue

        status = BoardStatus.ACTIVE if eligible > 0 or raw_items else BoardStatus.EMPTY
        return BoardValidationResult(
            candidate=candidate,
            board_status=status,
            validated_at=utc_now(),
            board_url=candidate.candidate_url,
            http_status=http_status,
            job_count=len(raw_items),
            company_name=f"Startup Jobs ({candidate.board_identifier.title()} Feed)",
            metadata={
                "validation_endpoint": endpoint,
                "feed_total_items": len(raw_items),
                "india_or_remote_items": eligible,
            },
        )

    async def _fetch_jobs(
        self, candidate: CandidateBoard, client: httpx.AsyncClient
    ) -> FetchJobsResult:
        endpoint = self.build_jobs_url(candidate)
        try:
            xml_text, http_status = await self._request_text(
                endpoint, client=client
            )
            raw_items = parse_startup_jobs_rss(xml_text)
        except ATSAdapterError as exc:
            return FetchJobsResult(
                http_status=exc.http_status,
                endpoint=endpoint,
                error=str(exc),
                error_status=exc.board_status
                or BoardStatus.TEMPORARILY_UNAVAILABLE,
            )
        except Exception as exc:  # noqa: BLE001
            return FetchJobsResult(
                endpoint=endpoint,
                error=f"{type(exc).__name__}: {exc}",
                error_status=BoardStatus.TEMPORARILY_UNAVAILABLE,
            )

        jobs: list[NormalizedJob] = []
        skipped = 0
        for item in raw_items:
            try:
                normalized = self.normalize_job(item, board=candidate)
            except Exception:  # noqa: BLE001
                skipped += 1
                continue
            if _is_india_or_global_feed_job(normalized):
                jobs.append(normalized)

        return FetchJobsResult(
            jobs=jobs,
            http_status=http_status,
            endpoint=endpoint,
            company_name=f"Startup Jobs ({candidate.board_identifier.title()} Feed)",
            raw_count=len(raw_items),
            skipped_count=skipped,
        )

    def normalize_job(
        self,
        raw_job: Mapping[str, Any],
        *,
        board: CandidateBoard | None = None,
    ) -> NormalizedJob:
        raw_title = as_str(raw_job.get("title"))
        if raw_title is None:
            raise ValueError("startup.jobs item has no title")

        company: str | None = None
        title = raw_title
        split_match = _AT_SPLIT_RE.search(raw_title)
        if split_match:
            company = as_str(split_match.group("company"))
            title = raw_title[: split_match.start()].strip() or raw_title

        raw_desc = as_str(raw_job.get("description")) or ""
        lines = [line.strip() for line in raw_desc.splitlines() if line.strip()]
        locations: list[str] = []
        salary: str | None = None
        if lines and len(lines) >= 2:
            tail = lines[-1]
            if "·" in tail:
                segments = [s.strip() for s in _LOC_SALARY_SPLIT_RE.split(tail) if s.strip()]
                if segments:
                    locations.append(segments[0])
                if len(segments) > 1:
                    salary = segments[1]
            elif len(tail) <= 60:
                locations.append(tail)

        posting_url = _strip_utm(as_str(raw_job.get("guid"))) or _strip_utm(
            as_str(raw_job.get("link"))
        )
        external_id = None
        if posting_url:
            path_tail = urlsplit(posting_url).path.rstrip("/").rsplit("/", 1)[-1]
            external_id = path_tail or quote(raw_title, safe="")

        posted_at = None
        pub_raw = as_str(raw_job.get("pubDate"))
        if pub_raw:
            try:
                parsed = parsedate_to_datetime(pub_raw)
                if parsed.tzinfo is None:
                    parsed = parsed.replace(tzinfo=utc_now().tzinfo)
                posted_at = parsed
            except (TypeError, ValueError):
                posted_at = None

        raw_copy = dict(raw_job)
        if company:
            raw_copy["company"] = company
        if salary:
            raw_copy["salary"] = salary

        description = (
            f"Company: {company}\n{raw_desc}".strip() if company and company not in raw_desc else raw_desc
        )
        return NormalizedJob(
            external_job_id=external_id,
            job_title=title,
            normalized_title=normalize_title(title),
            description=description or None,
            summary=extract_job_summary(description, title=title),
            locations=dedupe_strings(locations),
            skills=extract_job_skills(title, description),
            work_mode="remote" if any("remote" in loc.casefold() for loc in locations) else None,
            job_posting_url=posting_url,
            application_url=posting_url,
            application_status=(
                ApplicationLinkStatus.SAME_PAGE_APPLICATION
                if posting_url
                else ApplicationLinkStatus.UNRESOLVED
            ),
            date_posted=posted_at,
            extraction_method="startup_jobs_rss",
            raw_data=raw_copy,
        )

    def extract_application_url(
        self, raw_job: Mapping[str, Any]
    ) -> str | None:
        return _strip_utm(as_str(raw_job.get("guid"))) or _strip_utm(
            as_str(raw_job.get("link"))
        )
