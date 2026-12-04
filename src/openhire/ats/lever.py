"""Lever public postings adapter (masterplan Section 6.1)."""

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
    html_to_text,
    normalize_title,
    parse_epoch_millis,
)


class LeverAdapter(BaseATSAdapter):
    """Adapter for ``GET https://api.lever.co/v0/postings/{site}?mode=json``."""

    platform = "lever"
    display_name = "Lever"
    board_url_template = "https://jobs.lever.co/{identifier}"
    jobs_api_url_template = (
        "https://api.lever.co/v0/postings/{identifier}?mode=json"
    )

    def _extract_raw_jobs(self, payload: Any) -> list[dict[str, Any]]:
        if not isinstance(payload, list):
            raise ATSAdapterError(
                "Lever response is not a JSON array",
                http_status=200,
                board_status=BoardStatus.UNSUPPORTED,
            )
        return [job for job in payload if isinstance(job, dict)]

    def normalize_job(
        self,
        raw_job: Mapping[str, Any],
        *,
        board: CandidateBoard | None = None,
    ) -> NormalizedJob:
        title = as_str(raw_job.get("text")) or as_str(raw_job.get("title"))
        if title is None:
            raise ValueError("Lever posting has no title")

        categories = raw_job.get("categories")
        if not isinstance(categories, Mapping):
            categories = {}

        locations = dedupe_strings(
            [
                as_str(categories.get("location")),
                *as_str_list(categories.get("allLocations")),
            ]
        )

        description = self._build_description(raw_job)
        hosted_url = as_str(raw_job.get("hostedUrl"))
        apply_url = as_str(raw_job.get("applyUrl"))

        return NormalizedJob(
            external_job_id=as_identifier(raw_job.get("id")),
            job_title=title,
            normalized_title=normalize_title(title),
            description=description,
            locations=locations,
            employment_type=as_str(categories.get("commitment")),
            work_mode=as_str(raw_job.get("workplaceType")),
            job_posting_url=hosted_url,
            application_url=apply_url,
            date_posted=parse_epoch_millis(raw_job.get("createdAt")),
            extraction_method="lever_api",
            raw_data=dict(raw_job),
        )

    @staticmethod
    def _build_description(raw_job: Mapping[str, Any]) -> str | None:
        """Keep Lever's description, additional text, and list sections.

        Lever can split a posting across ``descriptionPlain``,
        ``additionalPlain`` and the ``lists`` array. The normalized description
        retains all of those sections rather than silently dropping content.
        """

        sections: list[str] = []
        primary = as_str(raw_job.get("descriptionPlain")) or html_to_text(
            raw_job.get("description")
        )
        if primary:
            sections.append(primary)

        additional = as_str(raw_job.get("additionalPlain")) or html_to_text(
            raw_job.get("additional")
        )
        if additional:
            sections.append(additional)

        lists = raw_job.get("lists")
        if isinstance(lists, list):
            for item in lists:
                if not isinstance(item, Mapping):
                    continue
                heading = as_str(item.get("text"))
                content = as_str(item.get("contentPlain")) or html_to_text(
                    item.get("content")
                )
                if heading and content:
                    sections.append(f"{heading}\n{content}")
                elif heading:
                    sections.append(heading)
                elif content:
                    sections.append(content)

        return "\n\n".join(sections) if sections else None

    def extract_application_url(
        self, raw_job: Mapping[str, Any]
    ) -> str | None:
        return as_str(raw_job.get("applyUrl"))
