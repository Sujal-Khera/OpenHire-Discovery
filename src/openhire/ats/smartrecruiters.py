"""SmartRecruiters public postings API adapter (masterplan Section 6.4)."""

from __future__ import annotations

from typing import Any, Mapping
from urllib.parse import quote

import httpx

from ..discovery import (
    extract_company_name_from_payload,
    extract_smartrecruiters_company_identifier,
)
from ..models import BoardStatus, CandidateBoard, NormalizedJob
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

_PAGE_LIMIT = 100
_MAX_LIST_PAGES = 200


class SmartRecruitersAdapter(BaseATSAdapter):
    """Adapter for SmartRecruiters' public postings API with lazy detail fetching."""

    platform = "smartrecruiters"
    display_name = "SmartRecruiters"
    board_url_template = "https://jobs.smartrecruiters.com/{identifier}"
    jobs_api_url_template = (
        "https://api.smartrecruiters.com/v1/companies/{identifier}"
        "/postings?limit=100&offset=0"
    )
    detail_api_url_template = (
        "https://api.smartrecruiters.com/v1/companies/{identifier}/postings/{job_id}"
    )

    def build_detail_url(
        self, candidate: CandidateBoard, raw_job: Mapping[str, Any]
    ) -> str | None:
        job_id = as_identifier(raw_job.get("id"))
        if not job_id:
            return None
        return self.detail_api_url_template.format(
            identifier=quote(candidate.board_identifier, safe=""),
            job_id=quote(job_id, safe=""),
        )

    def _extract_raw_jobs(self, payload: Any) -> list[dict[str, Any]]:
        if not isinstance(payload, dict) or not isinstance(payload.get("content"), list):
            raise ATSAdapterError(
                "SmartRecruiters response has no content array",
                http_status=200,
                board_status=BoardStatus.UNSUPPORTED,
            )
        return [job for job in payload["content"] if isinstance(job, dict)]

    async def _fetch_jobs(
        self, candidate: CandidateBoard, client: httpx.AsyncClient
    ) -> FetchJobsResult:
        raw_jobs: list[dict[str, Any]] = []
        first_endpoint = self.build_jobs_url(candidate)
        http_status: int | None = None
        company_name: str | None = None
        canonical_identifier: str | None = None
        offset = 0

        try:
            for _ in range(_MAX_LIST_PAGES):
                page_url = (
                    "https://api.smartrecruiters.com/v1/companies/"
                    f"{quote(candidate.board_identifier, safe='')}"
                    f"/postings?limit={_PAGE_LIMIT}&offset={offset}"
                )
                payload, page_status = await self._request_json(page_url, client=client)
                if http_status is None:
                    http_status = page_status
                page_items = self._extract_raw_jobs(payload)
                if company_name is None:
                    company_name = self.extract_company_name(payload)
                if canonical_identifier is None:
                    canonical_identifier = extract_smartrecruiters_company_identifier(payload)
                raw_jobs.extend(page_items)

                total_found = payload.get("totalFound") if isinstance(payload, Mapping) else None
                offset += len(page_items)
                if not page_items or len(page_items) < _PAGE_LIMIT:
                    break
                if isinstance(total_found, int) and offset >= total_found:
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

        extra_meta: dict[str, Any] = {}
        if (
            canonical_identifier
            and canonical_identifier.casefold() == candidate.board_identifier.casefold()
        ):
            extra_meta["canonical_board_identifier"] = canonical_identifier

        return FetchJobsResult(
            jobs=jobs,
            http_status=http_status,
            endpoint=first_endpoint,
            company_name=company_name,
            raw_count=len(raw_jobs),
            skipped_count=skipped,
            metadata=extra_meta,
        )

    def normalize_job(
        self,
        raw_job: Mapping[str, Any],
        *,
        board: CandidateBoard | None = None,
    ) -> NormalizedJob:
        title = as_str(raw_job.get("name")) or as_str(raw_job.get("title"))
        if title is None:
            raise ValueError("SmartRecruiters posting has no title")

        loc_raw = raw_job.get("location")
        loc_map = loc_raw if isinstance(loc_raw, Mapping) else {}
        locations = self._extract_locations(loc_map)
        work_mode = self._extract_work_mode(loc_map)

        emp_raw = raw_job.get("typeOfEmployment")
        employment_type = (
            as_str(emp_raw.get("label"))
            if isinstance(emp_raw, Mapping)
            else as_str(emp_raw)
        )

        external_id = (
            as_identifier(raw_job.get("id"))
            or as_identifier(raw_job.get("uuid"))
        )
        description = self._build_description(raw_job)
        posting_url = as_str(raw_job.get("postingUrl"))
        if posting_url is None and board is not None and external_id:
            posting_url = (
                "https://jobs.smartrecruiters.com/"
                f"{quote(board.board_identifier, safe='')}/{quote(external_id, safe='')}"
            )
        apply_url = as_str(raw_job.get("applyUrl"))
        is_lazy = bool(raw_job.get("_openhire_lazy_list_only"))

        return NormalizedJob(
            external_job_id=external_id,
            job_title=title,
            normalized_title=normalize_title(title),
            description=description,
            summary=extract_job_summary(description, title=title),
            locations=locations,
            skills=extract_job_skills(title, description),
            employment_type=employment_type,
            work_mode=work_mode,
            job_posting_url=posting_url,
            application_url=apply_url,
            date_posted=parse_iso_datetime(raw_job.get("releasedDate")),
            extraction_method="lazy_list_only" if is_lazy else "smartrecruiters_api",
            raw_data=dict(raw_job),
        )

    @staticmethod
    def _extract_locations(loc_map: Mapping[str, Any]) -> list[str]:
        candidates: list[str | None] = []
        raw_full = as_str(loc_map.get("fullLocation"))
        if raw_full:
            cleaned_full = ", ".join(
                part.strip() for part in raw_full.split(",") if part.strip()
            )
            if cleaned_full:
                candidates.append(cleaned_full)
        parts = [
            as_str(loc_map.get("city")),
            as_str(loc_map.get("region")),
            as_str(loc_map.get("country")),
        ]
        joined = ", ".join(p for p in parts if p)
        if joined and not candidates:
            candidates.append(joined)
        return dedupe_strings(candidates)

    @staticmethod
    def _extract_work_mode(loc_map: Mapping[str, Any]) -> str | None:
        if loc_map.get("remote") is True:
            return "remote"
        if loc_map.get("hybrid") is True:
            return "hybrid"
        if loc_map.get("remote") is False and loc_map.get("hybrid") is False:
            return "onsite"
        return None

    @staticmethod
    def _build_description(raw_job: Mapping[str, Any]) -> str | None:
        job_ad = raw_job.get("jobAd")
        if not isinstance(job_ad, Mapping):
            return None
        sections = job_ad.get("sections")
        if not isinstance(sections, Mapping):
            return None

        ordered_keys = (
            "companyDescription",
            "jobDescription",
            "qualifications",
            "additionalInformation",
        )
        seen: set[str] = set()
        parts: list[str] = []
        for key in [*ordered_keys, *sections.keys()]:
            if key in seen:
                continue
            seen.add(key)
            section = sections.get(key)
            if not isinstance(section, Mapping):
                continue
            body = html_to_text(section.get("text"))
            if not body:
                continue
            heading = as_str(section.get("title"))
            parts.append(f"{heading}\n{body}" if heading else body)
        return "\n\n".join(parts) if parts else None

    def extract_company_name(self, payload: Any) -> str | None:
        return extract_company_name_from_payload(payload)

    def extract_application_url(
        self, raw_job: Mapping[str, Any]
    ) -> str | None:
        return as_str(raw_job.get("applyUrl"))
