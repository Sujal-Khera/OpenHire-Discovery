"""Greenhouse public job-board adapter (masterplan Section 6.2)."""

from __future__ import annotations

from typing import Any, Mapping

from ..models import (
    ApplicationLinkStatus,
    BoardStatus,
    CandidateBoard,
    NormalizedJob,
)
from .base import (
    ATSAdapterError,
    BaseATSAdapter,
    as_identifier,
    as_str,
    as_str_list,
    dedupe_strings,
    html_to_text,
    normalize_title,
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

        return NormalizedJob(
            external_job_id=as_identifier(raw_job.get("id")),
            job_title=title,
            normalized_title=normalize_title(title),
            description=html_to_text(raw_job.get("content")),
            locations=locations,
            job_posting_url=absolute_url,
            application_url=application_url,
            application_status=application_status,
            date_posted=None,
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
