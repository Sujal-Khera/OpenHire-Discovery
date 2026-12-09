"""Keka public careers embed API adapter."""

from __future__ import annotations

import re
from typing import Any, Mapping
from urllib.parse import quote

import httpx

from ..board_validator import BoardValidationResult
from ..models import BoardStatus, CandidateBoard, NormalizedJob, utc_now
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

_EMBED_PATH_UUID_RE = re.compile(
    r"(?:/ats/documents/|embedjobs/(?:default/active/|active/)?)"
    r"([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})",
    re.IGNORECASE,
)
_ANY_UUID_RE = re.compile(
    r"\b([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})\b",
    re.IGNORECASE,
)
_HEADER_LOC_FIELD_RE = re.compile(
    r"\bLocation\s*:\s*([A-Za-z][A-Za-z\s,./()-]{1,50}?)(?=\s*(?:\n|\||Employment\s+Type|Experience|Job\s+Type|About|$))",
    re.IGNORECASE,
)
_MIDDOT_CITY_RE = re.compile(
    r"·\s*(Bengaluru|Bangalore|Hyderabad|Pune|Chennai|Gurugram|Gurgaon|Noida|Mumbai|Navi Mumbai|Kolkata|Ahmedabad|Jaipur|Kochi|Coimbatore|Indore|Chandigarh|Remote(?:\s*-\s*India)?|India)\s*(?:·|$)",
    re.IGNORECASE,
)


def extract_keka_company_uuid(html_text: str) -> str | None:
    """Extract Keka's embedded career portal company UUID from careers HTML."""

    if not html_text:
        return None
    targeted = _EMBED_PATH_UUID_RE.search(html_text)
    if targeted:
        return targeted.group(1)
    fallback = _ANY_UUID_RE.search(html_text)
    return fallback.group(1) if fallback else None


class KekaAdapter(BaseATSAdapter):
    """Adapter for ``https://{slug}.keka.com/careers`` and ``embedjobs`` JSON API."""

    platform = "keka"
    display_name = "Keka"
    board_url_template = "https://{identifier}.keka.com/careers"
    jobs_api_url_template = "https://{identifier}.keka.com/careers"
    embed_api_url_template = (
        "https://{identifier}.keka.com/careers/api/embedjobs/default/active/{company_uuid}"
    )
    fallback_api_url_template = (
        "https://{identifier}.keka.com/careers/api/jobs/default/active"
    )

    def build_embed_url(self, identifier: str, company_uuid: str) -> str:
        return self.embed_api_url_template.format(
            identifier=quote(identifier, safe=""),
            company_uuid=quote(company_uuid, safe=""),
        )

    def build_fallback_jobs_url(self, identifier: str) -> str:
        return self.fallback_api_url_template.format(
            identifier=quote(identifier, safe="")
        )

    def _extract_raw_jobs(self, payload: Any) -> list[dict[str, Any]]:
        if not isinstance(payload, list):
            raise ATSAdapterError(
                "Keka embedjobs response is not a JSON array",
                http_status=200,
                board_status=BoardStatus.UNSUPPORTED,
            )
        return [job for job in payload if isinstance(job, dict)]

    async def _discover_uuid_and_fetch(
        self, candidate: CandidateBoard, client: httpx.AsyncClient
    ) -> tuple[list[dict[str, Any]], int, str, str | None]:
        cached_fallback = as_str(candidate.metadata.get("fallback_endpoint"))
        if cached_fallback:
            payload, http_status = await self._request_json(cached_fallback, client=client)
            return self._extract_raw_jobs(payload), http_status, cached_fallback, None

        company_uuid = as_str(candidate.metadata.get("company_uuid"))
        careers_url = self.build_jobs_url(candidate)
        if not company_uuid:
            html_text, html_status = await self._request_text(
                careers_url, client=client
            )
            company_uuid = extract_keka_company_uuid(html_text)
            if not company_uuid:
                fallback_url = self.build_fallback_jobs_url(candidate.board_identifier)
                try:
                    payload, fb_status = await self._request_json(
                        fallback_url, client=client
                    )
                    raw_jobs = self._extract_raw_jobs(payload)
                    return raw_jobs, fb_status, fallback_url, None
                except ATSAdapterError:
                    raise ATSAdapterError(
                        "Keka careers page has no embedded company UUID",
                        http_status=html_status,
                        board_status=BoardStatus.UNSUPPORTED,
                    )

        embed_url = self.build_embed_url(candidate.board_identifier, company_uuid)
        payload, http_status = await self._request_json(embed_url, client=client)
        raw_jobs = self._extract_raw_jobs(payload)
        return raw_jobs, http_status, embed_url, company_uuid

    async def _validate_board(
        self, candidate: CandidateBoard, client: httpx.AsyncClient
    ) -> BoardValidationResult:
        try:
            raw_jobs, http_status, embed_url, company_uuid = (
                await self._discover_uuid_and_fetch(candidate, client)
            )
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

        status = BoardStatus.ACTIVE if raw_jobs else BoardStatus.EMPTY
        meta: dict[str, Any] = {
            "validation_endpoint": embed_url,
            "job_count": len(raw_jobs),
        }
        if company_uuid:
            meta["company_uuid"] = company_uuid
        else:
            meta["fallback_endpoint"] = embed_url
        return BoardValidationResult(
            candidate=candidate,
            board_status=status,
            validated_at=utc_now(),
            board_url=candidate.candidate_url,
            http_status=http_status,
            job_count=len(raw_jobs),
            metadata=meta,
        )

    async def _fetch_jobs(
        self, candidate: CandidateBoard, client: httpx.AsyncClient
    ) -> FetchJobsResult:
        careers_url = self.build_jobs_url(candidate)
        try:
            raw_jobs, http_status, embed_url, company_uuid = (
                await self._discover_uuid_and_fetch(candidate, client)
            )
        except ATSAdapterError as exc:
            return FetchJobsResult(
                http_status=exc.http_status,
                endpoint=careers_url,
                error=str(exc),
                error_status=exc.board_status
                or BoardStatus.TEMPORARILY_UNAVAILABLE,
            )
        except Exception as exc:  # noqa: BLE001
            return FetchJobsResult(
                endpoint=careers_url,
                error=f"{type(exc).__name__}: {exc}",
                error_status=BoardStatus.TEMPORARILY_UNAVAILABLE,
            )

        jobs: list[NormalizedJob] = []
        skipped = 0
        for raw_job in raw_jobs:
            try:
                jobs.append(self.normalize_job(raw_job, board=candidate))
            except Exception:  # noqa: BLE001
                skipped += 1

        if raw_jobs and not jobs and skipped:
            return FetchJobsResult(
                http_status=http_status,
                endpoint=embed_url,
                error="All job records failed normalization",
                error_status=BoardStatus.UNSUPPORTED,
                raw_count=len(raw_jobs),
                skipped_count=skipped,
            )

        meta = {"company_uuid": company_uuid} if company_uuid else {"fallback_endpoint": embed_url}
        return FetchJobsResult(
            jobs=jobs,
            http_status=http_status,
            endpoint=embed_url,
            raw_count=len(raw_jobs),
            skipped_count=skipped,
            metadata=meta,
        )

    def normalize_job(
        self,
        raw_job: Mapping[str, Any],
        *,
        board: CandidateBoard | None = None,
    ) -> NormalizedJob:
        title = as_str(raw_job.get("title"))
        if title is None:
            raise ValueError("Keka posting has no title")

        external_id = as_identifier(raw_job.get("id"))
        locations = self._extract_locations(raw_job)
        description = html_to_text(raw_job.get("description"))
        summary = extract_job_summary(description, title=title) or as_str(
            raw_job.get("excerpt")
        )

        raw_skill_names = [
            s
            for s in (
                as_str(item)
                for item in (
                    raw_job.get("skillNames")
                    if isinstance(raw_job.get("skillNames"), list)
                    else []
                )
            )
            if s
        ]
        skills = dedupe_strings(
            [*extract_job_skills(title, description, extra_skills=raw_skill_names)]
        )

        posting_url = None
        apply_url = None
        if board is not None and external_id:
            ident = quote(board.board_identifier, safe="")
            posting_url = f"https://{ident}.keka.com/careers/jobdetails/{external_id}"
            apply_url = f"https://{ident}.keka.com/careers/applyjob/{external_id}"

        return NormalizedJob(
            external_job_id=external_id,
            job_title=title,
            normalized_title=normalize_title(title),
            description=description,
            summary=summary,
            locations=locations,
            skills=skills,
            experience_level=as_str(raw_job.get("experience")),
            job_posting_url=posting_url,
            application_url=apply_url,
            date_posted=parse_iso_datetime(raw_job.get("publishedOn")),
            extraction_method="keka_api",
            raw_data=dict(raw_job),
        )

    @staticmethod
    def _format_location_item(item: Any) -> str | None:
        if isinstance(item, str):
            return as_str(item)
        if not isinstance(item, Mapping):
            return None
        parts = [
            as_str(item.get("city"))
            or as_str(item.get("locationName"))
            or as_str(item.get("name")),
            as_str(item.get("state")) or as_str(item.get("stateName")),
            as_str(item.get("countryName")) or as_str(item.get("country")),
        ]
        joined = ", ".join(dict.fromkeys(p for p in parts if p))
        if joined:
            return joined
        return (
            as_str(item.get("fullAddress"))
            or as_str(item.get("address"))
            or as_str(item.get("label"))
        )

    @classmethod
    def _extract_locations(cls, raw_job: Mapping[str, Any]) -> list[str]:
        candidates: list[str | None] = []
        for list_key in ("jobLocations", "locations"):
            raw_locs = raw_job.get(list_key)
            if isinstance(raw_locs, list):
                for item in raw_locs:
                    formatted = cls._format_location_item(item)
                    if formatted:
                        candidates.append(formatted)

        for single_key in ("location", "workLocation", "locationName"):
            single = raw_job.get(single_key)
            formatted = cls._format_location_item(single)
            if formatted:
                candidates.append(formatted)

        if not candidates:
            top_parts = [
                as_str(raw_job.get("city")),
                as_str(raw_job.get("state")) or as_str(raw_job.get("stateName")),
                as_str(raw_job.get("countryName")) or as_str(raw_job.get("country")),
            ]
            top_joined = ", ".join(dict.fromkeys(p for p in top_parts if p))
            if top_joined:
                candidates.append(top_joined)

        if not candidates:
            preview = " ".join(
                p
                for p in (
                    as_str(raw_job.get("excerpt")),
                    html_to_text(raw_job.get("description")),
                )
                if p
            )[:600]
            if preview:
                field_match = _HEADER_LOC_FIELD_RE.search(preview)
                if field_match:
                    candidates.append(field_match.group(1).strip(" ,.;|-"))
                else:
                    middot_match = _MIDDOT_CITY_RE.search(preview)
                    if middot_match:
                        candidates.append(middot_match.group(1).strip())

        return dedupe_strings(candidates)

    def extract_application_url(
        self, raw_job: Mapping[str, Any]
    ) -> str | None:
        return None
