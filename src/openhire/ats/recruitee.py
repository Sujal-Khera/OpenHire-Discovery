"""Recruitee public careers offers adapter (masterplan Section 6.4)."""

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


class RecruiteeAdapter(BaseATSAdapter):
    """Adapter for ``GET https://{slug}.recruitee.com/api/offers/``."""

    platform = "recruitee"
    display_name = "Recruitee"
    board_url_template = "https://{identifier}.recruitee.com"
    jobs_api_url_template = "https://{identifier}.recruitee.com/api/offers/"

    def _extract_raw_jobs(self, payload: Any) -> list[dict[str, Any]]:
        if not isinstance(payload, dict) or not isinstance(payload.get("offers"), list):
            raise ATSAdapterError(
                "Recruitee response has no offers array",
                http_status=200,
                board_status=BoardStatus.UNSUPPORTED,
            )
        return [offer for offer in payload["offers"] if isinstance(offer, dict)]

    def normalize_job(
        self,
        raw_job: Mapping[str, Any],
        *,
        board: CandidateBoard | None = None,
    ) -> NormalizedJob:
        title = as_str(raw_job.get("title"))
        if title is None:
            raise ValueError("Recruitee offer has no title")

        locations = self._extract_locations(raw_job)
        description = self._build_description(raw_job)
        work_mode = self._extract_work_mode(raw_job)
        employment_type = as_str(raw_job.get("employment_type_code"))
        if employment_type:
            employment_type = employment_type.replace("_", " ")

        posting_url = as_str(raw_job.get("careers_url"))
        apply_url = as_str(raw_job.get("careers_apply_url"))

        return NormalizedJob(
            external_job_id=(
                as_identifier(raw_job.get("id"))
                or as_identifier(raw_job.get("slug"))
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
            application_url=apply_url,
            date_posted=(
                parse_iso_datetime(raw_job.get("published_at"))
                or parse_iso_datetime(raw_job.get("created_at"))
            ),
            extraction_method="recruitee_api",
            raw_data=dict(raw_job),
        )

    @staticmethod
    def _extract_locations(raw_job: Mapping[str, Any]) -> list[str]:
        candidates: list[str | None] = [as_str(raw_job.get("location"))]
        raw_locations = raw_job.get("locations")
        if isinstance(raw_locations, list):
            for item in raw_locations:
                if isinstance(item, str):
                    candidates.append(item)
                elif isinstance(item, Mapping):
                    parts = [
                        as_str(item.get("name")) or as_str(item.get("city")),
                        as_str(item.get("state")),
                        as_str(item.get("country")),
                    ]
                    joined = ", ".join(dict.fromkeys(p for p in parts if p))
                    if joined:
                        candidates.append(joined)
        if not any(candidates):
            fallback_parts = [
                as_str(raw_job.get("city")),
                as_str(raw_job.get("state_name")),
                as_str(raw_job.get("country")),
            ]
            fallback_joined = ", ".join(p for p in fallback_parts if p)
            if fallback_joined:
                candidates.append(fallback_joined)
        return dedupe_strings(candidates)

    @staticmethod
    def _extract_work_mode(raw_job: Mapping[str, Any]) -> str | None:
        if raw_job.get("remote") is True:
            return "remote"
        if raw_job.get("hybrid") is True:
            return "hybrid"
        if raw_job.get("on_site") is True:
            return "onsite"
        return None

    @staticmethod
    def _build_description(raw_job: Mapping[str, Any]) -> str | None:
        sections: list[str] = []
        desc = html_to_text(raw_job.get("description"))
        if desc:
            sections.append(desc)
        reqs = html_to_text(raw_job.get("requirements"))
        if reqs and reqs != desc:
            sections.append(f"Requirements\n{reqs}")
        return "\n\n".join(sections) if sections else None

    def extract_application_url(
        self, raw_job: Mapping[str, Any]
    ) -> str | None:
        return as_str(raw_job.get("careers_apply_url"))
