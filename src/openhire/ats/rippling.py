"""Rippling ATS public board API adapter (masterplan Section 6.4)."""

from __future__ import annotations

from typing import Any, Mapping
from urllib.parse import quote

import httpx

from ..models import (
    ApplicationLinkStatus,
    BoardStatus,
    CandidateBoard,
    NormalizedJob,
)
from .base import (
    ATSAdapterError,
    BaseATSAdapter,
    FetchJobsResult,
    as_identifier,
    as_str,
    dedupe_strings,
    extract_job_skills,
    extract_job_summary,
    html_to_text,
    normalize_title,
    parse_iso_datetime,
)

_MAX_LIST_PAGES = 200
_WORKPLACE_MAP = {
    "ON_SITE": "onsite",
    "ONSITE": "onsite",
    "REMOTE": "remote",
    "HYBRID": "hybrid",
}


class RipplingAdapter(BaseATSAdapter):
    """Adapter for Rippling public job boards with lazy detail fetching."""

    platform = "rippling"
    display_name = "Rippling"
    board_url_template = "https://ats.rippling.com/{identifier}/jobs"
    jobs_api_url_template = (
        "https://ats.rippling.com/api/v2/board/{identifier}/jobs?page=0"
    )
    detail_api_url_template = (
        "https://api.rippling.com/platform/api/ats/v2/board/{identifier}/jobs/{job_id}"
    )

    def build_detail_url(
        self, candidate: CandidateBoard, raw_job: Mapping[str, Any]
    ) -> str | None:
        job_id = as_identifier(raw_job.get("id")) or as_identifier(raw_job.get("uuid"))
        if not job_id:
            return None
        return self.detail_api_url_template.format(
            identifier=quote(candidate.board_identifier, safe=""),
            job_id=quote(job_id, safe=""),
        )

    def _extract_raw_jobs(self, payload: Any) -> list[dict[str, Any]]:
        if not isinstance(payload, dict) or not isinstance(payload.get("items"), list):
            raise ATSAdapterError(
                "Rippling response has no items array",
                http_status=200,
                board_status=BoardStatus.UNSUPPORTED,
            )
        return [job for job in payload["items"] if isinstance(job, dict)]

    async def _fetch_jobs(
        self, candidate: CandidateBoard, client: httpx.AsyncClient
    ) -> FetchJobsResult:
        raw_jobs: list[dict[str, Any]] = []
        first_endpoint = self.build_jobs_url(candidate)
        http_status: int | None = None
        company_name: str | None = None

        try:
            for page in range(_MAX_LIST_PAGES):
                page_url = (
                    "https://ats.rippling.com/api/v2/board/"
                    f"{quote(candidate.board_identifier, safe='')}/jobs?page={page}"
                )
                payload, page_status = await self._request_json(page_url, client=client)
                if http_status is None:
                    http_status = page_status
                page_items = self._extract_raw_jobs(payload)
                if company_name is None:
                    company_name = self.extract_company_name(payload)
                raw_jobs.extend(page_items)

                total_pages = payload.get("totalPages") if isinstance(payload, Mapping) else None
                if not page_items:
                    break
                if isinstance(total_pages, int) and page + 1 >= total_pages:
                    break
        except ATSAdapterError as exc:
            return FetchJobsResult(
                http_status=exc.http_status,
                endpoint=first_endpoint,
                error=str(exc),
                error_status=exc.board_status or BoardStatus.TEMPORARILY_UNAVAILABLE,
            )
        except Exception as exc:  # noqa: BLE001 - board failure is isolated
            return FetchJobsResult(
                endpoint=first_endpoint,
                error=f"{type(exc).__name__}: {exc}",
                error_status=BoardStatus.TEMPORARILY_UNAVAILABLE,
            )

        raw_jobs = await self._fetch_details_lazily(
            raw_jobs, candidate, self.build_detail_url, client
        )

        if company_name is None:
            for item in raw_jobs:
                company_name = as_str(item.get("companyName")) or (
                    as_str(item["board"].get("companyName"))
                    if isinstance(item.get("board"), Mapping)
                    else None
                )
                if company_name:
                    break

        jobs: list[NormalizedJob] = []
        skipped = 0
        for raw_job in raw_jobs:
            try:
                normalized = self.normalize_job(raw_job, board=candidate)
            except Exception:  # noqa: BLE001
                skipped += 1
                continue
            jobs.append(normalized)

        if raw_jobs and not jobs and skipped:
            return FetchJobsResult(
                http_status=http_status,
                endpoint=first_endpoint,
                company_name=company_name,
                error="All job records failed normalization",
                error_status=BoardStatus.UNSUPPORTED,
                raw_count=len(raw_jobs),
                skipped_count=skipped,
            )

        return FetchJobsResult(
            jobs=jobs,
            http_status=http_status,
            endpoint=first_endpoint,
            company_name=company_name,
            raw_count=len(raw_jobs),
            skipped_count=skipped,
        )

    def normalize_job(
        self,
        raw_job: Mapping[str, Any],
        *,
        board: CandidateBoard | None = None,
    ) -> NormalizedJob:
        title = as_str(raw_job.get("name")) or as_str(raw_job.get("title"))
        if title is None:
            raise ValueError("Rippling posting has no title")

        locations, work_mode = self._extract_locations_and_work_mode(raw_job)
        description = self._build_description(raw_job)

        emp_raw = raw_job.get("employmentType")
        if isinstance(emp_raw, Mapping):
            employment_type = as_str(emp_raw.get("id")) or as_str(emp_raw.get("label"))
        else:
            employment_type = as_str(emp_raw)

        posting_url = as_str(raw_job.get("url"))
        application_url = posting_url
        application_status = (
            ApplicationLinkStatus.SAME_PAGE_APPLICATION
            if application_url
            else ApplicationLinkStatus.UNRESOLVED
        )

        is_lazy = bool(raw_job.get("_openhire_lazy_list_only"))

        return NormalizedJob(
            external_job_id=(
                as_identifier(raw_job.get("id"))
                or as_identifier(raw_job.get("uuid"))
            ),
            job_title=title,
            normalized_title=normalize_title(title),
            description=description,
            summary=extract_job_summary(description, title=title),
            locations=locations,
            skills=extract_job_skills(title, description),
            employment_type=employment_type,
            work_mode=work_mode,
            job_posting_url=posting_url,
            application_url=application_url,
            application_status=application_status,
            date_posted=parse_iso_datetime(raw_job.get("createdOn")),
            extraction_method="lazy_list_only" if is_lazy else "rippling_api",
            raw_data=dict(raw_job),
        )

    @staticmethod
    def _extract_locations_and_work_mode(
        raw_job: Mapping[str, Any],
    ) -> tuple[list[str], str | None]:
        candidates: list[str | None] = []
        work_modes: list[str] = []

        raw_locations = raw_job.get("locations")
        if isinstance(raw_locations, list):
            for item in raw_locations:
                if isinstance(item, str):
                    candidates.append(item)
                elif isinstance(item, Mapping):
                    name = as_str(item.get("name"))
                    if name:
                        candidates.append(name)
                    else:
                        parts = [
                            as_str(item.get("city")),
                            as_str(item.get("state")),
                            as_str(item.get("country")),
                        ]
                        joined = ", ".join(p for p in parts if p)
                        if joined:
                            candidates.append(joined)
                    wt = as_str(item.get("workplaceType"))
                    if wt:
                        mapped = _WORKPLACE_MAP.get(wt.upper(), wt.lower())
                        work_modes.append(mapped)

        work_locations = raw_job.get("workLocations")
        if isinstance(work_locations, list):
            for wl in work_locations:
                if isinstance(wl, str):
                    candidates.append(wl)

        work_mode = None
        for mode in ("remote", "hybrid", "onsite"):
            if mode in work_modes:
                work_mode = mode
                break
        if work_mode is None and work_modes:
            work_mode = work_modes[0]

        return dedupe_strings(candidates), work_mode

    @staticmethod
    def _build_description(raw_job: Mapping[str, Any]) -> str | None:
        raw_desc = raw_job.get("description")
        if isinstance(raw_desc, str):
            return html_to_text(raw_desc)
        if not isinstance(raw_desc, Mapping):
            return None

        parts: list[str] = []
        seen: set[str] = set()
        for key in ("company", "role", *raw_desc.keys()):
            if key in seen:
                continue
            seen.add(key)
            cleaned = html_to_text(raw_desc.get(key))
            if cleaned:
                parts.append(cleaned)
        return "\n\n".join(parts) if parts else None

    def extract_application_url(
        self, raw_job: Mapping[str, Any]
    ) -> str | None:
        return as_str(raw_job.get("url"))
