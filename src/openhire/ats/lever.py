"""Lever public postings adapter (masterplan Section 6.1)."""

from __future__ import annotations

from typing import Any, Mapping
from urllib.parse import quote

import httpx

from ..models import BoardStatus, CandidateBoard, CompanyBoard, NormalizedJob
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
    eu_api_base_url = "https://api.eu.lever.co"

    def build_jobs_url(self, board: CandidateBoard | CompanyBoard | str) -> str:
        candidate = self.identify_board(board)
        if candidate is None:
            raise ValueError(
                f"Board does not belong to the {self.platform} adapter"
            )
        identifier = quote(candidate.board_identifier, safe="")
        api_base = candidate.metadata.get("api_base_url")
        if isinstance(api_base, str) and api_base.strip():
            return f"{api_base.strip().rstrip('/')}/v0/postings/{identifier}?mode=json"
        if candidate.metadata.get("region") == "eu":
            return f"{self.eu_api_base_url}/v0/postings/{identifier}?mode=json"
        return self.jobs_api_url_template.format(identifier=identifier)

    async def _fetch_jobs(
        self, candidate: CandidateBoard, client: httpx.AsyncClient
    ) -> FetchJobsResult:
        result = await super()._fetch_jobs(candidate, client)
        if (
            result.error is not None
            and result.http_status == 404
            and result.endpoint
            and "api.lever.co" in result.endpoint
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
            summary=extract_job_summary(description, title=title),
            locations=locations,
            skills=extract_job_skills(title, description),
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
        """Keep Lever's description, opening, additional text, and list sections.

        Lever can split a posting across ``descriptionPlain``/``description``,
        ``descriptionBodyPlain``/``descriptionBody``, ``openingPlain``/``opening``,
        ``additionalPlain``/``additional``, and the ``lists`` array. When the
        primary description is empty, ``lists[]`` and ``additional`` still
        supply the full normalized description.
        """

        sections: list[str] = []
        primary = (
            as_str(raw_job.get("descriptionPlain"))
            or html_to_text(raw_job.get("description"))
            or as_str(raw_job.get("descriptionBodyPlain"))
            or html_to_text(raw_job.get("descriptionBody"))
        )
        if primary:
            sections.append(primary)

        opening = as_str(raw_job.get("openingPlain")) or html_to_text(
            raw_job.get("opening")
        )
        if opening and (not primary or opening not in primary):
            sections.append(opening)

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

        additional = as_str(raw_job.get("additionalPlain")) or html_to_text(
            raw_job.get("additional")
        )
        if additional:
            sections.append(additional)

        return "\n\n".join(sections) if sections else None

    def extract_application_url(
        self, raw_job: Mapping[str, Any]
    ) -> str | None:
        return as_str(raw_job.get("applyUrl"))
