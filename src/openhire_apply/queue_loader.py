"""Read-only queue loader from OpenHire Excel exports, openhire.db, or direct URLs."""

from __future__ import annotations

import json
import re
import sqlite3
from pathlib import Path
from typing import Iterable
from urllib.parse import urlparse

from openpyxl import load_workbook

from .models import CandidateJob
from .state_db import ApplyStateDB

_TRACK_PREFIX_RE = re.compile(r"^\[Track:\s*([^\]]+)\]\s*")

_ATS_HOST_PATTERNS: tuple[tuple[str, str], ...] = (
    ("keka.com", "keka"),
    ("zohorecruit", "zohorecruit"),
    ("greenhouse.io", "greenhouse"),
    ("ashbyhq.com", "ashby"),
    ("lever.co", "lever"),
    ("smartrecruiters.com", "smartrecruiters"),
    ("workable.com", "workable"),
    ("rippling.com", "rippling"),
    ("recruitee.com", "recruitee"),
)


def infer_ats_from_url(url: str) -> str:
    """Infer ATS platform key from a job or application URL."""
    lowered = (url or "").casefold()
    for token, ats in _ATS_HOST_PATTERNS:
        if token in lowered:
            return ats
    if "gh_jid=" in lowered:
        return "greenhouse"
    return "generic"


def _normalize_track(value: str | None) -> str:
    if not value:
        return ""
    return re.sub(r"[^a-z0-9]+", "_", value.casefold()).strip("_")


def _extract_track_from_reason(reason: str | None) -> str:
    if not reason:
        return ""
    m = _TRACK_PREFIX_RE.match(reason.strip())
    return m.group(1).strip() if m else ""


def _filter_and_limit_jobs(
    jobs: Iterable[CandidateJob],
    *,
    ats: Iterable[str] | None = None,
    track: str | None = None,
    min_score: float | None = None,
    limit: int | None = None,
    per_ats_limit: int | None = None,
    state_db: ApplyStateDB | None = None,
    applied_jobs_path: str | Path | None = None,
    skip_applied: bool = True,
) -> list[CandidateJob]:
    ats_filter = {item.strip().casefold() for item in ats if item and item.strip()} if ats else None
    track_norm = _normalize_track(track) if track else ""

    filtered: list[CandidateJob] = []
    for job in jobs:
        if ats_filter is not None and job.ats_platform.casefold() not in ats_filter:
            continue
        if track_norm:
            job_track_norm = _normalize_track(job.matched_track)
            if job_track_norm != track_norm and track_norm not in job_track_norm:
                continue
        if min_score is not None:
            if job.match_score is None or float(job.match_score) < float(min_score):
                continue
        if skip_applied and state_db is not None:
            if state_db.is_duplicate_submission(
                job.job_url,
                job.application_url,
                job.company_name,
                job.job_title,
                applied_jobs_path=applied_jobs_path,
            ):
                continue
        filtered.append(job)

    filtered.sort(
        key=lambda j: (float(j.match_score) if j.match_score is not None else -1.0),
        reverse=True,
    )
    if per_ats_limit is not None and per_ats_limit >= 0:
        counts: dict[str, int] = {}
        per_ats_selected: list[CandidateJob] = []
        for job in filtered:
            key = job.ats_platform.casefold()
            seen = counts.get(key, 0)
            if seen < per_ats_limit:
                per_ats_selected.append(job)
                counts[key] = seen + 1
        filtered = per_ats_selected
    if limit is not None and limit >= 0:
        return filtered[:limit]
    return filtered


def load_from_url(
    url: str,
    *,
    ats: str | None = None,
    company_name: str = "",
    job_title: str = "",
    matched_track: str = "",
) -> list[CandidateJob]:
    """Create a single-item queue from a direct job or mock-form URL."""
    resolved_ats = ats.strip().casefold() if ats else infer_ats_from_url(url)
    return [
        CandidateJob(
            job_url=url,
            application_url=url,
            ats_platform=resolved_ats,
            company_name=company_name,
            job_title=job_title,
            matched_track=matched_track,
        )
    ]


def load_from_excel(
    xlsx_path: str | Path,
    *,
    ats: Iterable[str] | None = None,
    track: str | None = None,
    min_score: float | None = None,
    limit: int | None = None,
    per_ats_limit: int | None = None,
    state_db: ApplyStateDB | None = None,
    applied_jobs_path: str | Path | None = None,
    skip_applied: bool = True,
) -> list[CandidateJob]:
    """Load candidate jobs from OpenHire Discovery's ``Relevant Jobs`` Excel worksheet."""
    path = Path(xlsx_path)
    if not path.is_file():
        raise FileNotFoundError(f"Excel export not found: {path}")

    wb = load_workbook(path, read_only=True, data_only=True)
    try:
        if "Relevant Jobs" not in wb.sheetnames:
            raise ValueError(f"Workbook {path} does not contain a 'Relevant Jobs' sheet")
        ws = wb["Relevant Jobs"]
        rows_iter = ws.iter_rows(values_only=True)
        try:
            raw_headers = next(rows_iter)
        except StopIteration:
            return []

        header_idx = {
            str(h).strip(): idx
            for idx, h in enumerate(raw_headers)
            if h is not None and str(h).strip()
        }

        def _cell(row: tuple[object, ...], col: str) -> str:
            idx = header_idx.get(col)
            if idx is None or idx >= len(row) or row[idx] is None:
                return ""
            return str(row[idx]).strip()

        def _float_cell(row: tuple[object, ...], col: str) -> float | None:
            raw = _cell(row, col)
            if not raw:
                return None
            try:
                return float(raw)
            except ValueError:
                return None

        parsed: list[CandidateJob] = []
        for row in rows_iter:
            job_url = _cell(row, "Job Posting URL")
            app_url = _cell(row, "Application URL") or job_url
            if not app_url and not job_url:
                continue
            if not job_url:
                job_url = app_url
            ats_platform = (_cell(row, "ATS Platform") or infer_ats_from_url(app_url)).casefold()
            matched_track = _cell(row, "Matched Track") or _extract_track_from_reason(
                _cell(row, "Match Reason")
            )
            description = _cell(row, "Full Job Description") or _cell(row, "Job Summary")
            parsed.append(
                CandidateJob(
                    job_url=job_url,
                    application_url=app_url,
                    ats_platform=ats_platform,
                    company_name=_cell(row, "Company Name"),
                    job_title=_cell(row, "Job Title"),
                    matched_track=matched_track,
                    match_score=_float_cell(row, "Match Score"),
                    match_category=_cell(row, "Match Category") or None,
                    description=description,
                    location=_cell(row, "Job Location"),
                )
            )
    finally:
        wb.close()

    return _filter_and_limit_jobs(
        parsed,
        ats=ats,
        track=track,
        min_score=min_score,
        limit=limit,
        per_ats_limit=per_ats_limit,
        state_db=state_db,
        applied_jobs_path=applied_jobs_path,
        skip_applied=skip_applied,
    )


def load_from_openhire_db(
    db_path: str | Path,
    *,
    ats: Iterable[str] | None = None,
    track: str | None = None,
    min_score: float | None = None,
    limit: int | None = None,
    per_ats_limit: int | None = None,
    state_db: ApplyStateDB | None = None,
    applied_jobs_path: str | Path | None = None,
    skip_applied: bool = True,
) -> list[CandidateJob]:
    """Load candidate jobs strictly read-only (``?mode=ro``) from OpenHire Discovery's SQLite DB."""
    path = Path(db_path).resolve()
    if not path.is_file():
        raise FileNotFoundError(f"OpenHire Discovery DB not found: {path}")

    uri = f"{path.as_uri()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            """
            SELECT
                cb.ats_platform AS ats_platform,
                cb.company_name AS company_name,
                j.job_title AS job_title,
                j.description AS description,
                j.summary AS summary,
                j.locations_json AS locations_json,
                j.job_posting_url AS job_posting_url,
                j.application_url AS application_url,
                j.final_application_url AS final_application_url,
                j.match_score AS match_score,
                j.match_category AS match_category,
                j.match_reason AS match_reason,
                j.job_status AS job_status,
                j.raw_data_json AS raw_data_json
            FROM jobs j
            JOIN company_boards cb ON j.company_board_id = cb.id
            WHERE COALESCE(j.job_status, '') != 'closed'
              AND COALESCE(j.match_category, '') != 'not_relevant'
            """
        ).fetchall()
    finally:
        conn.close()

    parsed: list[CandidateJob] = []
    for row in rows:
        job_url = str(row["job_posting_url"] or "").strip()
        app_url = (
            str(row["final_application_url"] or "").strip()
            or str(row["application_url"] or "").strip()
            or job_url
        )
        if not app_url and not job_url:
            continue
        if not job_url:
            job_url = app_url

        matched_track = _extract_track_from_reason(row["match_reason"])
        if not matched_track and row["raw_data_json"]:
            try:
                raw_meta = json.loads(str(row["raw_data_json"]))
                if isinstance(raw_meta, dict):
                    match_meta = raw_meta.get("_openhire_match") or {}
                    if isinstance(match_meta, dict) and match_meta.get("matched_track"):
                        matched_track = str(match_meta["matched_track"]).strip()
            except (json.JSONDecodeError, TypeError):
                pass

        location = ""
        if row["locations_json"]:
            try:
                locs = json.loads(str(row["locations_json"]))
                if isinstance(locs, list):
                    location = ", ".join(str(x) for x in locs if x)
            except (json.JSONDecodeError, TypeError):
                location = ""

        score_val = float(row["match_score"]) if row["match_score"] is not None else None
        parsed.append(
            CandidateJob(
                job_url=job_url,
                application_url=app_url,
                ats_platform=str(row["ats_platform"] or infer_ats_from_url(app_url)).casefold(),
                company_name=str(row["company_name"] or ""),
                job_title=str(row["job_title"] or ""),
                matched_track=matched_track,
                match_score=score_val,
                match_category=str(row["match_category"]) if row["match_category"] else None,
                description=str(row["description"] or row["summary"] or ""),
                location=location,
            )
        )

    return _filter_and_limit_jobs(
        parsed,
        ats=ats,
        track=track,
        min_score=min_score,
        limit=limit,
        per_ats_limit=per_ats_limit,
        state_db=state_db,
        applied_jobs_path=applied_jobs_path,
        skip_applied=skip_applied,
    )


def load_queue(
    source: str,
    *,
    ats: Iterable[str] | None = None,
    track: str | None = None,
    min_score: float | None = None,
    limit: int | None = None,
    per_ats_limit: int | None = None,
    state_db: ApplyStateDB | None = None,
    applied_jobs_path: str | Path | None = None,
    skip_applied: bool = True,
) -> list[CandidateJob]:
    """Load candidate jobs from an ``.xlsx`` export, ``openhire.db``, or direct URL."""
    parsed_url = urlparse(source)
    if parsed_url.scheme in ("http", "https", "file"):
        jobs = load_from_url(source, ats=next(iter(ats), None) if ats else None, matched_track=track or "")
        return _filter_and_limit_jobs(
            jobs,
            ats=ats,
            track=track,
            min_score=min_score,
            limit=limit,
            per_ats_limit=per_ats_limit,
            state_db=state_db,
            applied_jobs_path=applied_jobs_path,
            skip_applied=skip_applied,
        )

    path = Path(source)
    suffix = path.suffix.casefold()
    if suffix in (".xlsx", ".xlsm"):
        return load_from_excel(
            path,
            ats=ats,
            track=track,
            min_score=min_score,
            limit=limit,
            per_ats_limit=per_ats_limit,
            state_db=state_db,
            applied_jobs_path=applied_jobs_path,
            skip_applied=skip_applied,
        )
    if suffix in (".db", ".sqlite", ".sqlite3"):
        return load_from_openhire_db(
            path,
            ats=ats,
            track=track,
            min_score=min_score,
            limit=limit,
            per_ats_limit=per_ats_limit,
            state_db=state_db,
            applied_jobs_path=applied_jobs_path,
            skip_applied=skip_applied,
        )
    if path.is_file() and suffix in (".html", ".htm"):
        return load_queue(
            path.resolve().as_uri(),
            ats=ats,
            track=track,
            min_score=min_score,
            limit=limit,
            per_ats_limit=per_ats_limit,
            state_db=state_db,
            applied_jobs_path=applied_jobs_path,
            skip_applied=skip_applied,
        )
    raise ValueError(
        f"Unsupported queue source {source!r}. Expected .xlsx, .db/.sqlite, or http(s)/file URL."
    )
