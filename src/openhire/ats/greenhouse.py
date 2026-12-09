"""Greenhouse public job-board adapter (masterplan Section 6.2)."""

from __future__ import annotations

from typing import Any, Mapping
from urllib.parse import quote

import httpx

from ..models import (
    ApplicationLinkStatus,
    BoardStatus,
    CandidateBoard,
    CompanyBoard,
    NormalizedJob,
)
from .base import (
    ATSAdapterError,
    BaseATSAdapter,
    FetchJobsResult,
    as_identifier,
    as_str,
    as_str_list,
    dedupe_strings,
    extract_job_skills,
    extract_job_summary,
    html_to_text,
    normalize_title,
    parse_iso_datetime,
)


class GreenhouseAdapter(BaseATSAdapter):
    """Adapter for Greenhouse's public board API."""

    platform = "greenhouse"
    display_name = "Greenhouse"
    board_url_template = "https://boards.greenhouse.io/{identifier}"
    jobs_api_url_template = (
        "https://boards-api.greenhouse.io/v1/boards/"
        "{identifier}/jobs?content=true"
    )
    eu_api_base_url = "https://boards-api.eu.greenhouse.io"

    def build_jobs_url(self, board: CandidateBoard | CompanyBoard | str) -> str:
        candidate = self.identify_board(board)
        if candidate is None:
            raise ValueError(
                f"Board does not belong to the {self.platform} adapter"
            )
        identifier = quote(candidate.board_identifier, safe="")
        api_base = candidate.metadata.get("api_base_url")
        if isinstance(api_base, str) and api_base.strip():
            return f"{api_base.strip().rstrip('/')}/v1/boards/{identifier}/jobs?content=true"
        if candidate.metadata.get("region") == "eu":
            return f"{self.eu_api_base_url}/v1/boards/{identifier}/jobs?content=true"
        return self.jobs_api_url_template.format(identifier=identifier)

    async def _fetch_jobs(
        self, candidate: CandidateBoard, client: httpx.AsyncClient
    ) -> FetchJobsResult:
        result = await super()._fetch_jobs(candidate, client)
        if (
            result.error is not None
            and result.http_status == 404
            and result.endpoint
            and "boards-api.greenhouse.io" in result.endpoint
        ):
            eu_candidate = candidate.model_copy(
                update={
                    "metadata": {
                        **candidate.metadata,
                        "api_base_url": self.eu_api_base_url,
                        "region": "eu",
                    }
                }
            )
            eu_result = await super()._fetch_jobs(eu_candidate, client)
            if eu_result.error is None:
                eu_result.metadata.update(
                    {
                        "api_base_url": self.eu_api_base_url,
                        "region": "eu",
                    }
                )
                return eu_result
        return result

    def _extract_raw_jobs(self, payload: Any) -> list[dict[str, Any]]:
        if not isinstance(payload, dict) or not isinstance(
            payload.get("jobs"), list
        ):
            raise ATSAdapterError(
                "Greenhouse response has no jobs array",
                http_status=200,
                board_status=BoardStatus.UNSUPPORTED,
            )
        return [job for job in payload["jobs"] if isinstance(job, dict)]

    def normalize_job(
        self,
        raw_job: Mapping[str, Any],
        *,
        board: CandidateBoard | None = None,
    ) -> NormalizedJob:
        title = as_str(raw_job.get("title"))
        if title is None:
            raise ValueError("Greenhouse job has no title")

        location = raw_job.get("location")
        location_name: str | None = None
        if isinstance(location, Mapping):
            location_name = as_str(location.get("name"))
        else:
            location_name = as_str(location)

        offices = raw_job.get("offices")
        office_names = as_str_list(offices)
        locations = dedupe_strings([location_name, *office_names])

        absolute_url = as_str(raw_job.get("absolute_url"))

        # Greenhouse's absolute_url is the hosted job page. Section 6.2 says not
        # to invent a separate application URL; when that hosted page is the
        # application destination it is classified as a same-page application.
        application_url = absolute_url
        application_status = (
            ApplicationLinkStatus.SAME_PAGE_APPLICATION
            if application_url
            else ApplicationLinkStatus.UNRESOLVED
        )

        description = html_to_text(raw_job.get("content"))
        date_posted = parse_iso_datetime(
            raw_job.get("first_published")
        ) or parse_iso_datetime(raw_job.get("updated_at"))

        return NormalizedJob(
            external_job_id=as_identifier(raw_job.get("id")),
            job_title=title,
            normalized_title=normalize_title(title),
            description=description,
            summary=extract_job_summary(description, title=title),
            locations=locations,
            skills=extract_job_skills(title, description),
            job_posting_url=absolute_url,
            application_url=application_url,
            application_status=application_status,
            date_posted=date_posted,
            extraction_method="greenhouse_api",
            raw_data=dict(raw_job),
        )

    def extract_application_url(
        self, raw_job: Mapping[str, Any]
    ) -> str | None:
        # Greenhouse does not expose a separate apply URL in the public board
        # payload. Returning absolute_url is not fabrication; it is the same
        # hosted destination and is classified as a same-page application.
        return as_str(raw_job.get("absolute_url"))
