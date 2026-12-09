"""Ashby public job-board adapter (masterplan Section 6.3)."""

from __future__ import annotations

from typing import Any, Mapping

from ..models import BoardStatus, CandidateBoard, NormalizedJob
from .base import (
    ATSAdapterError,
    BaseATSAdapter,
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


class AshbyAdapter(BaseATSAdapter):
    """Adapter for ``GET https://api.ashbyhq.com/posting-api/job-board/{board}``."""

    platform = "ashby"
    display_name = "Ashby"
    board_url_template = "https://jobs.ashbyhq.com/{identifier}"
    jobs_api_url_template = (
        "https://api.ashbyhq.com/posting-api/job-board/{identifier}?includeCompensation=true"
    )

    def _extract_raw_jobs(self, payload: Any) -> list[dict[str, Any]]:
        if not isinstance(payload, dict) or not isinstance(
            payload.get("jobs"), list
        ):
            raise ATSAdapterError(
                "Ashby response has no jobs array",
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
            raise ValueError("Ashby job has no title")

        secondary = raw_job.get("secondaryLocations")
        secondary_locations = as_str_list(secondary)
        locations = dedupe_strings(
            [as_str(raw_job.get("location")), *secondary_locations]
        )

        description = as_str(raw_job.get("descriptionPlain")) or html_to_text(
            raw_job.get("descriptionHtml")
        )

        # Ashby explicitly exposes jobUrl and applyUrl; keep both untouched.
        job_url = as_str(raw_job.get("jobUrl"))
        apply_url = as_str(raw_job.get("applyUrl"))

        return NormalizedJob(
            external_job_id=as_identifier(raw_job.get("id")),
            job_title=title,
            normalized_title=normalize_title(title),
            description=description,
            summary=extract_job_summary(description, title=title),
            locations=locations,
            skills=extract_job_skills(title, description),
            employment_type=as_str(raw_job.get("employmentType")),
            work_mode=as_str(raw_job.get("workplaceType")),
            job_posting_url=job_url,
            application_url=apply_url,
            date_posted=parse_iso_datetime(raw_job.get("publishedAt")),
            extraction_method="ashby_api",
            raw_data=dict(raw_job),
        )

    def extract_application_url(
        self, raw_job: Mapping[str, Any]
    ) -> str | None:
        return as_str(raw_job.get("applyUrl"))
