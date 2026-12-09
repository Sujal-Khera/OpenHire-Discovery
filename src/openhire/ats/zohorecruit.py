"""Zoho Recruit public career-site HTML/JSON adapter."""

from __future__ import annotations

import asyncio
import json
import re
from typing import Any, Mapping
from urllib.parse import urlsplit

import httpx
from bs4 import BeautifulSoup

from ..board_validator import BoardValidationResult
from ..models import (
    ApplicationLinkStatus,
    BoardStatus,
    CandidateBoard,
    CompanyBoard,
    NormalizedJob,
    utc_now,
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
)


def _portal_host(board: CandidateBoard | CompanyBoard | str, identifier: str) -> str:
    url = ""
    if isinstance(board, CandidateBoard):
        url = board.candidate_url
    elif isinstance(board, CompanyBoard):
        url = board.board_url
    elif isinstance(board, str):
        url = board
    host = (urlsplit(url).hostname or "").lower()
    if host.endswith(".zohorecruit.com"):
        return f"{identifier}.zohorecruit.com"
    return f"{identifier}.zohorecruit.in"


_JS_JSON_PARSE_RE = re.compile(
    r"var\s+jobs\s*=\s*JSON\.parse\('((?:\\.|[^'])*)'\)"
)


def decode_zohorecruit_js_string(raw: str) -> str:
    """Decode Zoho Recruit single-quoted JS string literals before JSON parsing."""

    def repl(match: re.Match[str]) -> str:
        if match.group(1):
            return chr(int(match.group(1), 16))
        if match.group(2):
            return chr(int(match.group(2), 16))
        return match.group(3)

    return re.sub(r"\\(?:x([0-9a-fA-F]{2})|u([0-9a-fA-F]{4})|(.))", repl, raw)


def parse_zohorecruit_detail_html(html_text: str) -> str | None:
    """Extract job description from Zoho Recruit detail page script JSON or HTML."""

    match = _JS_JSON_PARSE_RE.search(html_text or "")
    if match:
        try:
            decoded = decode_zohorecruit_js_string(match.group(1))
            parsed = json.loads(decoded)
            if isinstance(parsed, list) and parsed and isinstance(parsed[0], Mapping):
                raw_desc = parsed[0].get("Job_Description")
                if isinstance(raw_desc, str) and raw_desc.strip():
                    return html_to_text(raw_desc) if "<" in raw_desc else as_str(raw_desc)
        except (ValueError, TypeError):
            pass

    soup = BeautifulSoup(html_text or "", "html.parser")
    for selector in (
        "#spandesc",
        ".cw-jobdescription",
        "[itemprop='description']",
        "#job_description",
        ".job-description",
    ):
        el = soup.select_one(selector)
        if el is not None:
            text = html_to_text(str(el))
            if text:
                return text

    for meta_attrs in ({"name": "description"}, {"property": "og:description"}):
        meta = soup.find("meta", meta_attrs)
        if meta is not None:
            content = as_str(meta.get("content"))
            if content:
                return content
    return None


def parse_zohorecruit_html(
    html_text: str,
) -> tuple[list[dict[str, Any]], str | None, str | None]:
    """Extract embedded ``input#jobs`` list and ``input#meta`` org details."""

    soup = BeautifulSoup(html_text or "", "html.parser")
    jobs_el = soup.find("input", {"id": "jobs"})
    if jobs_el is None:
        raise ATSAdapterError(
            "Zoho Recruit page has no embedded input#jobs payload",
            http_status=200,
            board_status=BoardStatus.UNSUPPORTED,
        )

    raw_value = jobs_el.get("value") or "[]"
    try:
        parsed_jobs = json.loads(raw_value)
    except (TypeError, ValueError) as exc:
        raise ATSAdapterError(
            "Zoho Recruit input#jobs payload is not valid JSON",
            http_status=200,
            board_status=BoardStatus.UNSUPPORTED,
        ) from exc

    if not isinstance(parsed_jobs, list):
        raise ATSAdapterError(
            "Zoho Recruit input#jobs payload is not a JSON array",
            http_status=200,
            board_status=BoardStatus.UNSUPPORTED,
        )

    company_name: str | None = None
    company_website: str | None = None
    meta_el = soup.find("input", {"id": "meta"})
    if meta_el is not None and meta_el.get("value"):
        try:
            meta = json.loads(str(meta_el["value"]))
        except (TypeError, ValueError):
            meta = None
        if isinstance(meta, Mapping):
            org_info = meta.get("org_info")
            if isinstance(org_info, Mapping):
                company_name = as_str(org_info.get("company_name"))
                company_website = as_str(org_info.get("website"))

    jobs = [job for job in parsed_jobs if isinstance(job, dict)]
    return jobs, company_name, company_website


class ZohoRecruitAdapter(BaseATSAdapter):
    """Adapter for public Zoho Recruit career portals (``.zohorecruit.in`` / ``.com``)."""

    platform = "zohorecruit"
    display_name = "Zoho Recruit"
    board_url_template = "https://{identifier}.zohorecruit.in/jobs/Careers"
    jobs_api_url_template = "https://{identifier}.zohorecruit.in/jobs/Careers"

    def build_board_url(self, identifier: str) -> str:
        return f"https://{identifier}.zohorecruit.in/jobs/Careers"

    def build_jobs_url(self, board: CandidateBoard | CompanyBoard | str) -> str:
        candidate = self.identify_board(board)
        if candidate is None:
            raise ValueError(
                f"Board does not belong to the {self.platform} adapter"
            )
        host = _portal_host(board, candidate.board_identifier)
        return f"https://{host}/jobs/Careers"

    def _extract_raw_jobs(self, payload: Any) -> list[dict[str, Any]]:
        if not isinstance(payload, list):
            raise ATSAdapterError(
                "Zoho Recruit response is not a jobs list",
                http_status=200,
                board_status=BoardStatus.UNSUPPORTED,
            )
        return [job for job in payload if isinstance(job, dict)]

    async def _validate_board(
        self, candidate: CandidateBoard, client: httpx.AsyncClient
    ) -> BoardValidationResult:
        endpoint = self.build_jobs_url(candidate)
        try:
            html_text, http_status = await self._request_text(
                endpoint, client=client
            )
            raw_jobs, company_name, company_website = parse_zohorecruit_html(
                html_text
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
        return BoardValidationResult(
            candidate=candidate,
            board_status=status,
            validated_at=utc_now(),
            board_url=candidate.candidate_url,
            http_status=http_status,
            job_count=len(raw_jobs),
            company_name=company_name,
            metadata={
                "validation_endpoint": endpoint,
                "job_count": len(raw_jobs),
                **(
                    {"company_website": company_website}
                    if company_website
                    else {}
                ),
            },
        )

    async def _fetch_jobs(
        self, candidate: CandidateBoard, client: httpx.AsyncClient
    ) -> FetchJobsResult:
        endpoint = self.build_jobs_url(candidate)
        try:
            html_text, http_status = await self._request_text(
                endpoint, client=client
            )
            raw_jobs, company_name, _ = parse_zohorecruit_html(html_text)
        except ATSAdapterError as exc:
            return FetchJobsResult(
                http_status=exc.http_status,
                endpoint=endpoint,
                error=str(exc),
                error_status=exc.board_status
                or BoardStatus.TEMPORARILY_UNAVAILABLE,
            )
        except Exception as exc:  # noqa: BLE001
            return FetchJobsResult(
                endpoint=endpoint,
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
                endpoint=endpoint,
                company_name=company_name,
                error="All job records failed normalization",
                error_status=BoardStatus.UNSUPPORTED,
                raw_count=len(raw_jobs),
                skipped_count=skipped,
            )

        await self._enrich_missing_descriptions(raw_jobs, jobs, candidate, client)

        return FetchJobsResult(
            jobs=jobs,
            http_status=http_status,
            endpoint=endpoint,
            company_name=company_name,
            raw_count=len(raw_jobs),
            skipped_count=skipped,
        )

    @staticmethod
    def _needs_detail_fetch(description: str | None) -> bool:
        text = (description or "").strip()
        return not text or len(text) < 300 or text.endswith("...")

    async def _enrich_missing_descriptions(
        self,
        raw_jobs: list[dict[str, Any]],
        jobs: list[NormalizedJob],
        candidate: CandidateBoard,
        client: httpx.AsyncClient,
        *,
        detail_concurrency: int = 2,
    ) -> None:
        """Lazily fetch detail HTML for priority-region or small-board items lacking full descriptions."""

        fetch_all = len(jobs) <= self.lazy_detail_threshold
        target_indices: list[int] = []
        for idx, job in enumerate(jobs):
            if not self._needs_detail_fetch(job.description):
                continue
            in_scope = fetch_all or self._job_matches_priority_regions(job)
            if in_scope and (job.job_posting_url or "").strip():
                target_indices.append(idx)
            elif not in_scope and not (job.description or "").strip():
                job.extraction_method = "lazy_list_only"

        if not target_indices:
            return

        semaphore = asyncio.Semaphore(max(1, detail_concurrency))

        async def enrich_one(idx: int) -> None:
            job = jobs[idx]
            detail_url = job.job_posting_url
            if not detail_url:
                return
            async with semaphore:
                try:
                    html_text, _ = await self._request_text(detail_url, client=client)
                except Exception:  # noqa: BLE001
                    return
            detail_desc = parse_zohorecruit_detail_html(html_text)
            if not detail_desc:
                return
            existing_len = len((job.description or "").strip())
            if existing_len == 0 or len(detail_desc) > existing_len:
                job.description = detail_desc
                job.summary = extract_job_summary(detail_desc, title=job.job_title)
            extracted_skills = extract_job_skills(job.job_title, detail_desc)
            if extracted_skills:
                job.skills = dedupe_strings([*job.skills, *extracted_skills])

        await asyncio.gather(*(enrich_one(i) for i in target_indices))

    def normalize_job(
        self,
        raw_job: Mapping[str, Any],
        *,
        board: CandidateBoard | None = None,
    ) -> NormalizedJob:
        title = as_str(raw_job.get("Posting_Title")) or as_str(
            raw_job.get("Job_Opening_Name")
        )
        if title is None:
            raise ValueError("Zoho Recruit posting has no title")

        external_id = as_identifier(raw_job.get("id"))
        raw_desc = raw_job.get("Job_Description")
        if isinstance(raw_desc, str) and "<" in raw_desc and ">" in raw_desc:
            description = html_to_text(raw_desc)
        else:
            description = as_str(raw_desc)

        loc_parts = [
            as_str(raw_job.get("City")),
            as_str(raw_job.get("State")),
            as_str(raw_job.get("Country")),
        ]
        joined_loc = ", ".join(p for p in loc_parts if p)
        locations = dedupe_strings([joined_loc] if joined_loc else [])

        work_mode = "remote" if raw_job.get("Remote_Job") is True else None
        posting_url = None
        if board is not None and external_id:
            host = _portal_host(board, board.board_identifier)
            posting_url = f"https://{host}/jobs/Careers/{external_id}"

        application_url = posting_url
        application_status = (
            ApplicationLinkStatus.SAME_PAGE_APPLICATION
            if application_url
            else ApplicationLinkStatus.UNRESOLVED
        )

        return NormalizedJob(
            external_job_id=external_id,
            job_title=title,
            normalized_title=normalize_title(title),
            description=description,
            summary=extract_job_summary(description, title=title),
            locations=locations,
            skills=extract_job_skills(title, description),
            employment_type=as_str(raw_job.get("Job_Type")),
            experience_level=as_str(raw_job.get("Work_Experience")),
            work_mode=work_mode,
            job_posting_url=posting_url,
            application_url=application_url,
            application_status=application_status,
            extraction_method="zohorecruit_html",
            raw_data=dict(raw_job),
        )

    def extract_application_url(
        self, raw_job: Mapping[str, Any]
    ) -> str | None:
        return None
