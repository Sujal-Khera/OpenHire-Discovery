"""Workable public widget API adapter (masterplan Section 6.4)."""

from __future__ import annotations

from typing import Any, Mapping

from ..models import BoardStatus, CandidateBoard, NormalizedJob
from .base import (
    ATSAdapterError,
    BaseATSAdapter,
    as_identifier,
    as_str,
    dedupe_strings,
    extract_job_skills,
    extract_job_summary,
    html_to_text,
    normalize_title,
    parse_iso_datetime,
)


class WorkableAdapter(BaseATSAdapter):
    """Adapter for ``GET https://apply.workable.com/api/v1/widget/accounts/{slug}?details=true``."""

    platform = "workable"
    display_name = "Workable"
    board_url_template = "https://apply.workable.com/{identifier}"
    jobs_api_url_template = (
        "https://apply.workable.com/api/v1/widget/accounts/{identifier}?details=true"
    )

    def _extract_raw_jobs(self, payload: Any) -> list[dict[str, Any]]:
        if not isinstance(payload, dict) or not isinstance(payload.get("jobs"), list):
            raise ATSAdapterError(
                "Workable response has no jobs array",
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
            raise ValueError("Workable posting has no title")

        locations = self._extract_locations(raw_job)
        description = html_to_text(raw_job.get("description"))
        work_mode = "remote" if raw_job.get("telecommuting") is True else None
        posting_url = as_str(raw_job.get("url")) or as_str(raw_job.get("shortlink"))
        apply_url = as_str(raw_job.get("application_url"))

        return NormalizedJob(
            external_job_id=(
                as_identifier(raw_job.get("shortcode"))
                or as_identifier(raw_job.get("code"))
                or as_identifier(raw_job.get("id"))
            ),
            job_title=title,
            normalized_title=normalize_title(title),
            description=description,
            summary=extract_job_summary(description, title=title),
            locations=locations,
            skills=extract_job_skills(title, description),
            employment_type=as_str(raw_job.get("employment_type")),
            work_mode=work_mode,
            job_posting_url=posting_url,
            application_url=apply_url,
            date_posted=(
                parse_iso_datetime(raw_job.get("published_on"))
                or parse_iso_datetime(raw_job.get("created_at"))
            ),
            extraction_method="workable_api",
            raw_data=dict(raw_job),
        )

    @staticmethod
    def _extract_locations(raw_job: Mapping[str, Any]) -> list[str]:
        candidates: list[str | None] = []
        raw_locations = raw_job.get("locations")
        if isinstance(raw_locations, list):
            for item in raw_locations:
                if isinstance(item, str):
                    candidates.append(item)
                elif isinstance(item, Mapping):
                    parts = [
                        as_str(item.get("city")),
                        as_str(item.get("region")) or as_str(item.get("state")),
                        as_str(item.get("country")),
                    ]
                    joined = ", ".join(part for part in parts if part)
                    if joined:
                        candidates.append(joined)
        if not any(candidates):
            top_parts = [
                as_str(raw_job.get("city")),
                as_str(raw_job.get("state")),
                as_str(raw_job.get("country")),
            ]
            top_joined = ", ".join(part for part in top_parts if part)
            if top_joined:
                candidates.append(top_joined)
        return dedupe_strings(candidates)

    def extract_application_url(
        self, raw_job: Mapping[str, Any]
    ) -> str | None:
        return as_str(raw_job.get("application_url"))
